import json
import re
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from mailer import ADDRESS, build_batch, ledger, preview, read_sheets, read_targets, send_batch


class App:
    def __init__(self, root):
        self.root = root
        self.busy = False
        self.batch = None
        self.config = None
        self.sheets = {}
        self.columns = []
        self.photos = []
        self.attachments = []
        self.events = queue.Queue()

        root.title("Outlook 批量邮件")
        root.minsize(760, 560)
        root.protocol("WM_DELETE_WINDOW", self.close)
        panel = ttk.Frame(root, padding=14)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(1, weight=1)
        panel.rowconfigure(13, weight=1)
        self.values = {}
        for row, (key, label) in enumerate((
            ("sender", "Outlook 发件邮箱"), ("subject", "邮件主题"), ("source", "正文 Word / HTML"),
            ("sheetfile", "名单 Excel / CSV"), ("sheet", "工作表"), ("name", "姓名列"),
            ("emails", "邮箱列，可多选"), ("prefix", "统一称呼前缀"), ("photos", "页尾图片"),
            ("attachments", "附件"), ("test", "测试收件邮箱"),
        )):
            value = self.values[key] = tk.StringVar()
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="nw", padx=(0, 10), pady=4)
            if key in {"sheet", "name"}:
                field = ttk.Combobox(panel, textvariable=value, state="readonly")
                setattr(self, f"{key}_box", field)
            elif key == "emails":
                field = tk.Listbox(panel, selectmode="multiple", exportselection=False, height=4)
                self.email_box = field
            else:
                readonly = key in {"source", "sheetfile", "photos", "attachments"}
                field = ttk.Entry(panel, textvariable=value, state="readonly" if readonly else "normal")
            field.grid(row=row, column=1, sticky="ew", pady=3)
        self.sheet_box.bind("<<ComboboxSelected>>", lambda _: self.set_columns())

        self.controls = []
        for row, label, command in (
            (2, "选择正文", self.select_source), (3, "选择名单", self.select_sheets),
            (8, "选择图片", lambda: self.select_multiple("photos")),
            (9, "选择附件", lambda: self.select_multiple("attachments")),
        ):
            button = ttk.Button(panel, text=label, command=command)
            button.grid(row=row, column=2, sticky="ew", padx=(8, 0))
            self.controls.append(button)
        for row, key in ((8, "photos"), (9, "attachments")):
            button = ttk.Button(panel, text="清除", command=lambda k=key: self.clear_files(k))
            button.grid(row=row, column=3, padx=(5, 0))
            self.controls.append(button)
        self.status = tk.StringVar(value="选择材料，或打开此前创建的批次继续。")
        ttk.Label(panel, textvariable=self.status, wraplength=720).grid(row=11, columnspan=4, sticky="w", pady=6)
        toolbar = ttk.Frame(panel)
        toolbar.grid(row=12, columnspan=4, sticky="w", pady=(0, 6))
        for label, command in (
            ("创建批次", self.create), ("打开批次", self.open),
            ("预览全部邮件", self.preview), ("查看发送记录", self.status_report),
            ("只发测试邮件", lambda: self.send(True)), ("正式批量发送", lambda: self.send(False)),
        ):
            button = ttk.Button(toolbar, text=label, command=command)
            button.pack(side="left", padx=3)
            self.controls.append(button)
        self.log = tk.Text(panel, height=9, width=95, state="disabled")
        self.log.grid(row=13, columnspan=4, sticky="nsew")
        root.after(100, self.drain)

    def close(self):
        if self.busy:
            messagebox.showinfo("正在工作", "请等当前操作结束。")
            return
        self.root.destroy()

    def select_source(self):
        picked = filedialog.askopenfilename(filetypes=[("Word 或 HTML", "*.docx *.html *.htm")])
        if picked:
            self.values["source"].set(picked)

    def select_sheets(self):
        picked = filedialog.askopenfilename(filetypes=[("Excel 或 CSV UTF-8", "*.xlsx *.xlsm *.csv")])
        if not picked:
            return
        try:
            self.sheets = read_sheets(Path(picked))
            self.values["sheetfile"].set(picked)
            self.sheet_box["values"] = list(self.sheets)
            self.values["sheet"].set(next(iter(self.sheets)))
            self.set_columns()
        except Exception as error:
            messagebox.showerror("读取名单失败", str(error))

    def set_columns(self):
        rows = self.sheets[self.values["sheet"].get()]
        headers = rows[0] if rows else []
        self.columns = [f"{i + 1}. {cell or '未命名'}" for i, cell in enumerate(headers)]
        self.name_box["values"] = self.columns
        self.values["name"].set(self.columns[0] if self.columns else "")
        self.email_box.delete(0, "end")
        for i, column in enumerate(self.columns):
            self.email_box.insert("end", column)
            lower = column.lower()
            if any(key in lower for key in ("姓名", "name")):
                self.values["name"].set(column)
            if any(key in lower for key in ("邮箱", "email", "e-mail")):
                self.email_box.selection_set(i)

    def select_multiple(self, key):
        kinds = [("图片", "*.png *.jpg *.jpeg *.gif")] if key == "photos" else [("所有文件", "*.*")]
        files = filedialog.askopenfilenames(filetypes=kinds)
        if files:
            setattr(self, key, list(map(Path, files)))
            self.values[key].set("；".join(Path(f).name for f in files))

    def clear_files(self, key):
        setattr(self, key, [])
        self.values[key].set("")

    def create(self):
        values = {key: variable.get().strip() for key, variable in self.values.items()}
        try:
            if not ADDRESS.fullmatch(values["sender"]) or not values["subject"] or not values["source"]:
                raise ValueError("请填写有效发件邮箱、主题并选择正文。")
            if not values["sheet"] or values["name"] not in self.columns or not self.email_box.curselection():
                raise ValueError("请选择名单、姓名列和至少一个邮箱列。")
            targets = read_targets(self.sheets[values["sheet"]][1:], self.columns.index(values["name"]),
                                   self.email_box.curselection(), values["prefix"])
        except ValueError as error:
            messagebox.showerror("请检查材料", str(error))
            return
        parent = filedialog.askdirectory(title="选择批次文件夹的存放位置")
        if not parent:
            return
        name = simpledialog.askstring("新建批次", "给这个批次起一个目录名")
        if not name:
            return
        name = name.strip()
        if not name or name in {".", ".."} or re.search(r'[<>:"/\\|?*]', name) or name.endswith("."):
            messagebox.showerror("目录名无效", "请输入一个有效的文件夹名称。")
            return
        directory = Path(parent) / name
        self.run(lambda: (directory, build_batch(directory, values["subject"], values["sender"],
                                                  Path(values["source"]), targets, self.photos, self.attachments)),
                 self.use_batch)

    def use_batch(self, result):
        self.batch, self.config = result
        self.status.set(f"当前批次：{self.batch.name}  |  {self.config['sender']}  |  "
                        f"{len(self.config['targets'])} 封  |  {self.config['subject']}")
        self.write(f"批次目录：{self.batch}")

    def open(self):
        directory = filedialog.askdirectory(title="选择包含 batch.json 的原批次目录")
        if directory:
            try:
                path = Path(directory)
                config = json.loads((path / "batch.json").read_text(encoding="utf-8"))
                self.use_batch((path, config))
            except (OSError, ValueError, KeyError, TypeError) as error:
                messagebox.showerror("打开批次失败", str(error))

    def selected(self):
        if self.batch is None:
            messagebox.showinfo("尚未选择批次", "请先创建批次或打开已有批次。")
            return False
        return True

    def preview(self):
        if self.selected():
            self.run(lambda: preview(self.batch, self.config))

    def status_report(self):
        if not self.selected():
            return
        try:
            with ledger(self.batch) as db:
                rows = db.execute("SELECT email,sender,state,updated FROM results ORDER BY updated,email").fetchall()
            self.write(f"当前批次有 {len(rows)} 条正式发送记录。")
            for address, sender, state, updated in rows:
                self.write(f"{updated} UTC  {state}  {sender} → {address}")
        except Exception as error:
            messagebox.showerror("读取记录失败", str(error))

    def send(self, test):
        if not self.selected():
            return
        address = self.values["test"].get().strip() if test else None
        if test and not ADDRESS.fullmatch(address):
            messagebox.showerror("请检查测试邮箱", "请输入一个有效的测试收件邮箱。")
            return
        sender = self.config["sender"]
        if test:
            prompt = f"从 {sender} 向 {address} 发送一封测试邮件？"
        else:
            prompt = (f"批次：{self.batch.name}\n发件账号：{sender}\n主题：{self.config['subject']}\n"
                      f"名单：{len(self.config['targets'])} 个地址，跳过已有记录。\n\n"
                      "请确认试发的 From、版式、附件和 Sent Items。现在正式发送？")
        if messagebox.askyesno("确认发送", prompt):
            self.run(lambda: send_batch(self.batch, self.config, address,
                                         lambda line: self.events.put(("line", line))),
                     lambda _: self.write("本次操作结束。"))

    def write(self, line):
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def run(self, action, success=None):
        self.busy = True
        for button in self.controls:
            button.configure(state="disabled")

        def worker():
            try:
                result = action()
            except Exception as error:
                self.events.put(("error", str(error)))
            else:
                self.events.put(("done", (success, result)))

        threading.Thread(target=worker, daemon=True).start()

    def drain(self):
        while not self.events.empty():
            kind, payload = self.events.get_nowait()
            if kind == "line":
                self.write(payload)
                continue
            self.busy = False
            for button in self.controls:
                button.configure(state="normal")
            if kind == "error":
                self.write(f"操作中止：{payload}")
                messagebox.showerror("操作中止", payload)
            else:
                callback, result = payload
                if callback:
                    callback(result)
        self.root.after(100, self.drain)


if __name__ == "__main__":

    window = tk.Tk()
    App(window)
    window.mainloop()
