// Deterministic reimbursement extraction from positioned PDF text.
import fs from "node:fs/promises";
import path from "node:path";
import { createHash, randomUUID } from "node:crypto";
import ExcelJS from "exceljs";
import { fileURLToPath } from "node:url";
import { getDocument } from "pdfjs-dist/legacy/build/pdf.mjs";

const pdfjsPath = import.meta.resolve("pdfjs-dist/legacy/build/pdf.mjs");
const standardFontDataUrl = fileURLToPath(new URL("../../standard_fonts/", pdfjsPath));
const normalize = (value) => String(value ?? "").normalize("NFKC").replace(/\s+/g, "");
const money = /^(?:[:：])?(?:CNY|RMB|¥)?(-?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})(?![\d.,])/i;
const totalLabel = /(?:价税合计(?:\(小写\))?|\(小写\)|实付金额|实收金额|应付金额|含税总额|AmountPaid|TotalPayable|GrandTotal)/i;
const netLabel = /(?:不含税金额|未税金额|不含税合计|Subtotal)/i;
const taxLabel = /(?:合计税额|税额合计|税额|TaxAmount)/i;
const taxable = /增值税|数电|电子发票|\bInvoice\b/i;
const tripTitle = /行程单|行程确认单|TripItinerary/i;

function cents(value) {
  const [whole, fraction] = value.replaceAll(",", "").split(".");
  const amount = Number(whole) * 100 + (value.startsWith("-") ? -1 : 1) * Number(fraction);
  return Number.isSafeInteger(amount) && Math.abs(amount) <= 99999999999999 ? amount : null;
}

async function pdfRows(content) {
  const task = getDocument({ data: new Uint8Array(content), isEvalSupported: false, useSystemFonts: false, stopAtErrors: true, standardFontDataUrl });
  try {
    const doc = await task.promise;
    if (doc.numPages > 12) throw new Error("PDF 超过 12 页");
    const rows = [];
    for (let page = 1; page <= doc.numPages; page++) {
      const pdfPage = await doc.getPage(page);
      const { items } = await pdfPage.getTextContent();
      const lines = [];
      for (const item of items.filter((item) => item.str?.trim()).sort((a, b) => b.transform[5] - a.transform[5])) {
        const y = item.transform[5];
        const last = lines.at(-1);
        if (!last || Math.abs(last.y - y) > 3) lines.push({ y, items: [item] });
        else last.items.push(item);
      }
      for (const line of lines) {
        line.items.sort((a, b) => a.transform[4] - b.transform[4]);
        const cells = line.items.map((item) => ({ x: Math.round(item.transform[4]), text: normalize(item.str) }));
        rows.push({ page, y: Math.round(line.y), text: cells.map((cell) => cell.text).join(""), cells });
      }
      pdfPage.cleanup();
    }
    return rows;
  } finally {
    await task.destroy();
  }
}

function field(text, expression) {
  return [...new Set([...text.matchAll(expression)].map((match) => match[1].toUpperCase()))];
}

function amounts(rows, labelPattern) {
  const found = [];
  const pattern = new RegExp(labelPattern.source, "gi");
  for (const row of rows) {
    for (const label of row.text.matchAll(pattern)) {
      const valueStart = label.index + label[0].length;
      const number = row.text.slice(valueStart).match(money);
      if (!number) continue;
      const value = cents(number[1]);
      if (value === null) continue;
      let remaining = valueStart + (number[0].startsWith(":") ? 1 : 0);
      const cell = row.cells.find((item) => {
        remaining -= item.text.length;
        return remaining < 0;
      });
      found.push({ value, evidence: `P${row.page} X≈${cell?.x ?? "?"} Y=${row.y} ${label[0]} ${number[0]}` });
    }
  }
  return found;
}

const uniqueAmounts = (candidates) => [...new Set(candidates.map(({ value }) => value))];

function parseRows(rows) {
  const text = rows.map((row) => row.text).join("\n");
  const invoiceNumbers = field(text, /(?:发票号码|InvoiceNo\.?)[:：]?([0-9]{8,24})(?![0-9])/gi);
  const orderIds = [
    ...field(text, /(?:订单号(?:码)?|订票单号|OrderNo\.?)[:：]?([A-Z0-9-]{6,32})(?![A-Z0-9-])/gi).map((id) => `订单 ${id}`),
    ...field(text, /(?:电子客票号(?:码)?|客票号(?:码)?|TicketNo\.?)[:：]?([A-Z0-9-]{6,32})(?![A-Z0-9-])/gi).map((id) => `票号 ${id}`)
  ];
  const dates = field(text, /(?:开票日期|InvoiceDate)[:：]?(\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2})/gi);
  const date = dates.length === 1 ? dates[0].split(/[-/.年月]/).map((part) => part.padStart(2, "0")).join("-") : "";
  const type = tripTitle.test(rows.slice(0, 8).map((row) => row.text).join("\n")) ? "行程单"
    : taxable.test(text.replace(/Invoice(?:No|Date)/gi, "")) ? "发票" : "待识别";
  const candidates = amounts(rows, totalLabel);
  const values = uniqueAmounts(candidates);
  const net = uniqueAmounts(amounts(rows, netLabel));
  const tax = uniqueAmounts(amounts(rows, taxLabel));
  const mismatch = net.length === 1 && tax.length === 1 && net[0] + tax[0] !== values[0];
  const foreign = /(?:USD|EUR|HKD|JPY|GBP|AUD|CAD|SGD|CHF|美元|欧元|港币|日元|英镑)/i.test(text);
  const currency = foreign ? "" : /(?:¥|CNY|RMB|人民币)/i.test(text) ? "CNY" : "";
  const invoiceNumber = invoiceNumbers.length === 1 ? invoiceNumbers[0] : "";
  const reason = type === "待识别" ? "版式待识别"
    : type === "行程单" ? ""
    : foreign || !currency ? "币种待复核"
    : values.length !== 1 ? (values.length ? "总金额字段冲突" : "未定位到明确的总金额")
    : mismatch ? "不含税金额与税额之和不等于总额"
    : !invoiceNumber ? "发票号码缺失或冲突" : "";
  return {
    type, invoiceNumber, invoiceNumbers, orderIds, date, currency,
    net: type === "发票" && net.length === 1 ? net[0] / 100 : null,
    tax: type === "发票" && tax.length === 1 ? tax[0] / 100 : null,
    amount: type === "发票" && !reason ? values[0] : null,
    evidence: candidates.map(({ evidence }) => evidence).join(" / "),
    reason
  };
}

async function inspect(item) {
  const extension = path.extname(item.filename).toLowerCase();
  const hash = createHash("sha256").update(item.content).digest("hex");
  const base = { ...item, extension, hash, originalName: item.filename, type: "待识别", invoiceNumbers: [], orderIds: [] };
  if (extension !== ".pdf") return { ...base, reason: "此格式需人工核对金额" };
  try {
    const rows = await pdfRows(item.content);
    return { ...base, ...parseRows(rows) };
  } catch {
    return { ...base, reason: "PDF 无法解析，请人工核对" };
  }
}

function correlate(rows) {
  const invoices = rows.filter((row) => row.type === "发票");
  const counts = new Map();
  for (const row of invoices) {
    if (row.invoiceNumber) counts.set(row.invoiceNumber, (counts.get(row.invoiceNumber) ?? 0) + 1);
  }
  for (const row of invoices) {
    if (counts.get(row.invoiceNumber) > 1) {
      row.amount = null;
      row.reason = "同一发票号码对应多份不同文件";
    }
  }
  for (const trip of rows.filter((row) => row.type === "行程单")) {
    const matches = invoices.filter((invoice) =>
      trip.invoiceNumbers.length <= 1 && (trip.invoiceNumbers.length || trip.orderIds.length) &&
      (!trip.invoiceNumbers.length || trip.invoiceNumbers.includes(invoice.invoiceNumber)) &&
      (!trip.orderIds.length || trip.orderIds.some((id) => invoice.orderIds.includes(id)) ||
        (trip.invoiceNumbers.length === 1 && !invoice.orderIds.length)));
    if (matches.length === 1) trip.invoice = matches[0];
    else trip.reason = matches.length ? "有多张候选发票" : "缺少可核对的关联编号或编号冲突";
  }
}

const columns = [
  ["状态", "status", 16], ["类型", "type", 12], ["开票日期", "date", 14],
  ["发票号码", "invoiceNumber", 25], ["订单或票号", "orderIds", 26],
  ["币种", "currency", 10], ["票据总额", "total", 14], ["金额定位", "evidence", 36],
  ["关联文件", "related", 40], ["归档文件", "filename", 48], ["附件原名", "originalName", 28],
  ["来源邮件", "source", 36], ["邮件主题", "subject", 32], ["复核说明", "reason", 36],
  ["不含税金额", "net", 14], ["税额", "tax", 14]
];

const dateForName = (date) => invoiceDate(date) ? date : "日期待核";
const safePart = (value) => String(value ?? "").normalize("NFKC").replace(/[^\p{L}\p{N}._-]+/gu, "_").slice(0, 80);

function archiveName(row, template) {
  const invoice = row.invoice ?? row;
  const values = {
    date: dateForName(invoice.date),
    type: row.type,
    number: invoice.invoiceNumber || "编号待核",
    amount: invoice.amount == null ? "金额待核" : (invoice.amount / 100).toFixed(2),
    original: path.parse(row.originalName).name
  };
  const stem = template.replace(/\{(date|type|number|amount|original)\}/g, (_, key) => safePart(values[key]));
  return `${safePart(stem)}_${row.hash.slice(0, 16)}${row.extension}`;
}

export async function reimbursementWorkbook({ outputDir, attachments, issues = [], template = false, nameTemplate = "{date}_{type}_{number}_{amount}" }) {
  if (!nameTemplate.trim() || /[{}]/.test(nameTemplate.replace(/\{(?:date|type|number|amount|original)\}/g, ""))) {
    throw new Error("文件名模板只接受 {date} {type} {number} {amount} {original}");
  }
  const rows = [];
  const seen = new Map();
  for (const attachment of attachments) {
    const row = await inspect(attachment);
    const previous = seen.get(row.hash);
    if (previous) {
      previous.source = [...new Set([previous.source, row.source].filter(Boolean))].join("\n");
      continue;
    }
    seen.set(row.hash, row);
    rows.push(row);
  }
  correlate(rows);

  for (const row of rows) {
    row.filename = archiveName(row, nameTemplate);
    const file = path.join(outputDir, row.filename);
    try {
      await fs.writeFile(file, row.content, { flag: "wx" });
    } catch (error) {
      if (error.code !== "EEXIST") throw error;
      const stat = await fs.lstat(file);
      if (!stat.isFile() || stat.size !== row.content.length || !(await fs.readFile(file)).equals(row.content)) {
        throw new Error(`归档文件名冲突: ${row.filename}`);
      }
    }
  }

  const workbook = new ExcelJS.Workbook();
  const summary = workbook.addWorksheet("汇总");
  summary.columns = [{ header: "项目", width: 30 }, { header: "值", width: 22 }];
  const amountCents = rows.reduce((sum, row) => sum + (row.amount ?? 0), 0);
  const flagged = rows.filter((row) => row.reason).length + issues.length;
  const ledger = workbook.addWorksheet("票据台账");
  ledger.columns = columns.map(([header, key, width]) => ({ header, key, width }));
  for (const key of ["total", "net", "tax"]) ledger.getColumn(key).numFmt = "0.00";
  ledger.views = [{ state: "frozen", ySplit: 1 }];
  for (const row of rows) {
    ledger.addRow({
      ...row,
      status: row.reason ? "待复核" : row.type === "行程单" ? "已关联" : "已提取",
      orderIds: row.orderIds.join(" / "),
      total: row.amount == null ? null : row.amount / 100,
      related: row.invoice?.filename ?? rows.filter((trip) => trip.invoice === row).map((trip) => trip.filename).join("\n")
    });
  }
  for (const issue of issues) ledger.addRow({ ...issue, status: "待复核" });
  const end = Math.max(ledger.rowCount, 2);
  ledger.autoFilter = { from: "A1", to: `P${end}` };
  const totals = summary.addRow(["已提取票据总额（CNY）", {
    formula: `SUMIFS('票据台账'!G:G,'票据台账'!A:A,"已提取",'票据台账'!F:F,"CNY")`, result: amountCents / 100
  }]);
  totals.getCell(2).numFmt = "0.00";
  summary.addRow(["发票附件数", rows.filter((row) => row.type === "发票").length]);
  summary.addRow(["已关联行程单数", rows.filter((row) => row.invoice).length]);
  summary.addRow(["待复核项", flagged]);
  summary.addRow(["统计口径", "票据显示的总额。实际支付、可报销额请按凭证另行核对。"]);
  for (const sheet of [summary, ledger]) {
    sheet.getRow(1).font = { bold: true, color: { argb: "FFFFFFFF" } };
    sheet.getRow(1).fill = { type: "pattern", pattern: "solid", fgColor: { argb: "FF17465B" } };
  }
  const id = randomUUID();
  const file = path.join(outputDir, template ? "发票汇总模板.xlsx" : `发票汇总_${new Date().toISOString().slice(0, 10)}_${id.slice(0, 8)}.xlsx`);
  const temp = path.join(outputDir, `.${id}.xlsx`);
  try {
    await workbook.xlsx.writeFile(temp);
    await fs.link(temp, file).catch(async (error) => {
      if (!template || error.code !== "EEXIST" || !(await fs.lstat(file)).isFile()) throw error;
    });
  } finally {
    await fs.rm(temp, { force: true });
  }
  return { file, archived: rows.length, flagged, amountCny: amountCents / 100, linkedTrips: rows.filter((row) => row.invoice).length };
}

export function invoiceDate(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value ?? "")) return null;
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value ? date : null;
}

/** Resolve each component before creating it so output cannot follow symlinks. */
export async function invoiceDirectory(workDir, outputDir) {
  const root = await fs.realpath(workDir);
  const relative = path.relative(path.resolve(workDir), path.resolve(workDir, outputDir));
  if (relative === ".." || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) {
    throw new Error("归档目录必须位于 workDir 内");
  }
  let directory = root;
  for (const component of relative.split(path.sep).filter(Boolean)) {
    directory = path.join(directory, component);
    await fs.mkdir(directory).catch((error) => { if (error.code !== "EEXIST") throw error; });
    if (!(await fs.lstat(directory)).isDirectory()) throw new Error("归档目录包含符号链接或非目录");
  }
  return directory;
}

export async function localInvoices(workDir, files, maxBytes) {
  const root = await fs.realpath(workDir);
  const attachments = [];
  let bytes = 0;
  for (const input of files) {
    const file = await fs.realpath(path.resolve(workDir, input));
    const stat = await fs.stat(file);
    if (!file.startsWith(root.endsWith(path.sep) ? root : root + path.sep) || !stat.isFile()) {
      throw new Error("输入必须是 workDir 内的普通文件");
    }
    if (path.extname(file).toLowerCase() !== path.extname(input).toLowerCase() || !/\.(pdf|ofd|xml)$/i.test(file) || stat.size > maxBytes || bytes + stat.size > 100 * 1024 * 1024) {
      throw new Error("文件格式或大小不符合本次归档要求");
    }
    bytes += stat.size;
    attachments.push({ filename: path.basename(input), content: await fs.readFile(file) });
  }
  return attachments;
}
