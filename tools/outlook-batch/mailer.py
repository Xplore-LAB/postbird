import csv
import html
import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import webbrowser
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ADDRESS = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.I | re.ASCII)
PLACEHOLDER = re.compile(r"{{\s*(name|salutation)\s*}}", re.I)
IMAGE_SOURCE = re.compile(r'''(?is)(<img\b[^>]*?\s+src\s*=\s*)(?:"([^"]*)"|'([^']*)'|([^\s>]+))''')
SCRIPT = Path(__file__).resolve().with_name("outlook.ps1")


def office(request):
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(SCRIPT)],
        input=json.dumps(request), encoding="utf-8", errors="replace", capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Office 操作失败。")


def read_sheets(path):
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            return {path.stem: list(csv.reader(stream))}
    try:
        from openpyxl import load_workbook
    except ImportError as error:
        raise ValueError("读取 Excel 需要 openpyxl。请运行“安装Excel支持.bat”，或将表格另存为 CSV UTF-8。") from error
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        return {sheet.title: list(sheet.values) for sheet in book}
    finally:
        book.close()


def read_targets(rows, name_index, email_indexes, prefix):
    targets = []
    seen = {}
    errors = []
    for number, row in enumerate(rows, 2):
        if not any(value is not None and str(value).strip() for value in row):
            continue
        name = str(row[name_index] or "").strip() if name_index < len(row) else ""
        cells = [str(row[index] or "").strip() for index in email_indexes if index < len(row)]
        addresses = [a for cell in cells for a in re.split(r"[\s;,；，、]+|(?<=\s)/(?=\s)", cell) if a and a != "/"]
        if not name or not addresses:
            errors.append(f"第 {number} 行缺少姓名或邮箱")
            continue
        for address in addresses:
            key = address.lower()
            if not ADDRESS.fullmatch(address):
                errors.append(f"第 {number} 行邮箱格式有误：{address}")
                continue
            if key in seen:
                errors.append(f"第 {number} 行与第 {seen[key]} 行邮箱重复：{address}")
                continue
            seen[key] = number
            targets.append({"name": name, "salutation": " ".join(filter(None, (prefix, name))),
                            "email": address})
    if errors:
        raise ValueError("\n".join(errors))
    if not targets:
        raise ValueError("名单为空。")
    return targets


def prepare_body(source, directory, photos):
    input_html = source
    if source.suffix.lower() == ".docx":
        input_html = directory / "word-export.html"
        office({"action": "convert", "source": str(source), "destination": str(input_html)})
    body = input_html.read_text(encoding="utf-8-sig")
    # Filtered Word HTML may wrap a placeholder in several formatting spans.
    body = re.sub(r"\{(?:\s|<[^<>]+>)*\{((?:[a-zA-Z\s]|<[^<>]+>)+)\}(?:\s|<[^<>]+>)*\}",
                  lambda match: "{{" + re.sub(r"<[^<>]+>", "", match[1]).strip() + "}}", body)
    images = []

    def copy_image(path):
        if not path.is_file():
            raise ValueError(f"找不到正文图片：{path.name}")
        cid = f"image-{len(images) + 1}@local"
        relative = f"images/{len(images) + 1}{path.suffix.lower()}"
        (directory / relative).parent.mkdir(exist_ok=True)
        shutil.copyfile(path, directory / relative)
        images.append({"cid": cid, "file": relative})
        return "cid:" + cid

    def embed(match):
        src = html.unescape(next(value for value in match.groups()[1:] if value is not None))
        url = urlsplit(src)
        if url.scheme or url.netloc or src.startswith(("/", "\\")):
            raise ValueError("正文图片必须是 Word 内嵌图片或 HTML 同目录下的相对路径图片。")
        path = (input_html.parent / unquote(url.path).replace("\\", "/")).resolve()
        if not path.is_relative_to(input_html.parent.resolve()):
            raise ValueError("正文图片路径超出模板目录。")
        return match[1] + '"' + copy_image(path) + '"'

    body = IMAGE_SOURCE.sub(embed, body)
    if photos:
        end = "".join(f'<p><img src="{copy_image(path)}" width="720" '
                      f'style="max-width:100%;height:auto" alt="{html.escape(path.stem)}"></p>'
                      for path in photos)
        closing = re.search(r"</body\s*>", body, re.I)
        index = closing.start() if closing else len(body)
        body = body[:index] + end + body[index:]
    if input_html != source:
        input_html.unlink()
        for child in directory.iterdir():
            if child.is_dir() and child.name != "images":
                shutil.rmtree(child)
    return body, images


def build_batch(directory, subject, sender, source, targets, photos, attachments):
    if directory.exists():
        raise ValueError("该批次目录已存在，请用“打开批次”续发，或另取一个目录名。")
    with tempfile.TemporaryDirectory(dir=directory.parent, prefix=".mail-batch-") as temp:
        staging = Path(temp) / "batch"
        staging.mkdir()
        body, images = prepare_body(source, staging, photos)
        saved = []
        for index, path in enumerate(attachments, 1):
            relative = f"attachments/{index}/{path.name}"
            copy = staging / relative
            copy.parent.mkdir(parents=True)
            shutil.copyfile(path, copy)
            saved.append(relative)
        config = {"subject": subject, "sender": sender, "targets": targets,
                  "images": images, "attachments": saved}
        (staging / "letter.html").write_text(body, encoding="utf-8")
        (staging / "batch.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        staging.rename(directory)
    return config


def render(template, target):
    return PLACEHOLDER.sub(lambda m: html.escape(target[m[1].lower()]), template)


def preview(directory, config):
    template = (directory / "letter.html").read_text(encoding="utf-8")
    for image in config["images"]:
        template = template.replace("cid:" + image["cid"], quote(image["file"]))
    options = "\n".join(f'<option>{html.escape(str(i) + ". " + t["name"] + " <" + t["email"] + ">")}</option>'
                        for i, t in enumerate(config["targets"], 1))
    bodies = json.dumps([render(template, t) for t in config["targets"]]).replace("<", "\\u003c")
    attachments = " ".join(f'<a target="_blank" href="{quote(path)}">{html.escape(Path(path).name)}</a>'
                           for path in config["attachments"])
    path = directory / "邮件预览.html"
    path.write_text(f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>邮件预览</title><body style="font:16px system-ui;max-width:1060px;margin:24px auto">
<h1>邮件预览</h1><p>发件人　{html.escape(config['sender'])}</p>
<p>主题　{html.escape(config['subject'])}</p><p>附件　{attachments or '无'}</p>
<label>收件人 <select id="recipient">{options}</select></label>
<p><iframe id="body" sandbox title="邮件正文" style="width:100%;height:74vh"></iframe></p>
<script>
const bodies = {bodies};
const recipient = document.getElementById('recipient');
const frame = document.getElementById('body');
function show() {{ frame.srcdoc = bodies[recipient.selectedIndex]; }}
recipient.addEventListener('change', show);
show();
</script></body></html>""", encoding="utf-8")
    webbrowser.open(path.as_uri())


def ledger(directory):
    connection = sqlite3.connect(directory / "发送记录.sqlite3")
    connection.execute("CREATE TABLE IF NOT EXISTS results "
                       "(email TEXT PRIMARY KEY, sender TEXT, state TEXT, updated TEXT DEFAULT CURRENT_TIMESTAMP)")
    return connection


def send_batch(directory, config, test_address, report):
    sender = config["sender"]
    template = (directory / "letter.html").read_text(encoding="utf-8")
    office({"action": "check", "sender": sender})
    targets = config["targets"]
    if test_address:
        targets = [{**targets[0], "email": test_address}]
    with ledger(directory) as connection:
        for i, target in enumerate(targets, 1):
            key = target["email"].lower()
            if not test_address:
                reserved = connection.execute(
                    "INSERT OR IGNORE INTO results(email,sender,state) VALUES (?,?,'待核对')", (key, sender)
                )
                connection.commit()
                if not reserved.rowcount:
                    report(f"{i}/{len(targets)} 跳过已有记录 {key}")
                    continue
            report(f"{i}/{len(targets)} 正在提交 {key}")
            office({"action": "send", "sender": sender, "recipient": target["email"],
                    "subject": config["subject"], "body": render(template, target),
                    "attachments": [str(directory / file) for file in config["attachments"]],
                    "images": [{"cid": img["cid"], "path": str(directory / img["file"])}
                               for img in config["images"]]})
            if not test_address:
                connection.execute("UPDATE results SET state='已提交 Outlook', updated=CURRENT_TIMESTAMP "
                                   "WHERE email=?", (key,))
                connection.commit()
            report(f"{i}/{len(targets)} 已提交 Outlook {key}")
            if i < len(targets):
                time.sleep(2)
