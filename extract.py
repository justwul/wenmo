"""文档提取：把 docx / doc / wps / txt / md 统一转成纯文本。

陷阱（来自 gov-doc-revision 技能记录）：
- 部分 WPS 保存的 .docx 实际是 OLE 二进制 .doc，python-docx 打不开
  → 用 `file` 判断，回落 textutil
- .wps 同理，textutil 多数能吃，失败再试 soffice
- .doc 老格式：textutil 优先，soffice 兜底
"""
import os
import re
import subprocess
import sys
import tempfile

TEXT_EXT = {".txt", ".md", ".markdown"}
DOCX_EXT = {".docx"}
OLD_EXT = {".doc", ".wps", ".rtf", ".et"}
PDF_EXT = {".pdf"}
SKIP_EXT = {
    ".xlsx", ".xls", ".png", ".jpg", ".jpeg", ".gif", ".zip",
    ".mp3", ".mp4", ".ofd", ".py", ".json", ".db",
}


def _run(cmd, timeout=60):
    try:
        r = subprocess.run(
            cmd, capture_output=True, timeout=timeout, text=True, errors="ignore"
        )
        return r.returncode, r.stdout, r.stderr
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
        return 1, "", str(e)


def is_binary_doc(path):
    """检测后缀是 .docx 但实为 OLE 二进制的文件。"""
    code, out, _ = _run(["file", "-b", path])
    if code == 0 and "Composite Document File" in out:
        return True
    return False


def _from_docx(path):
    try:
        from docx import Document
        d = Document(path)
        lines = []
        for p in d.paragraphs:
            t = p.text.strip()
            if t:
                lines.append(t)
        # 表格也抽（素材常放表格里）
        for tb in d.tables:
            for row in tb.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    lines.append(" | ".join(cells))
        return "\n".join(lines)
    except Exception:
        return None


def _from_textutil(path):
    """macOS 自带的 textutil。其它系统上没有这个命令，直接跳过。"""
    if sys.platform != "darwin":
        return None
    fd, tmp = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    try:
        code, _, _ = _run(
            ["textutil", "-convert", "txt", "-output", tmp, path], timeout=90
        )
        if code == 0 and os.path.exists(tmp):
            with open(tmp, encoding="utf-8", errors="ignore") as f:
                return f.read()
        return None
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _from_soffice(path):
    tmpdir = tempfile.mkdtemp()
    try:
        code, _, _ = _run(
            ["soffice", "--headless", "--convert-to", "txt:Text (encoded):UTF8",
             "--outdir", tmpdir, path],
            timeout=180,
        )
        if code != 0:
            return None
        base = os.path.splitext(os.path.basename(path))[0] + ".txt"
        out = os.path.join(tmpdir, base)
        if os.path.exists(out):
            with open(out, encoding="utf-8", errors="ignore") as f:
                return f.read()
        return None
    finally:
        for f in os.listdir(tmpdir):
            try:
                os.unlink(os.path.join(tmpdir, f))
            except OSError:
                pass
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass


def _clean(text):
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_text(path):
    """提取正文。返回 (text, method)。失败返回 ("", "fail")。"""
    if not os.path.isfile(path):
        return "", "missing"
    ext = os.path.splitext(path)[1].lower()

    if ext in TEXT_EXT:
        for enc in ("utf-8", "utf-8-sig", "gbk", "gb18030"):
            try:
                with open(path, encoding=enc) as f:
                    return _clean(f.read()), "text"
            except (UnicodeDecodeError, LookupError):
                continue
        return "", "fail"

    if ext in DOCX_EXT:
        if is_binary_doc(path):
            t = _from_textutil(path) or _from_soffice(path)
            return _clean(t or ""), "textutil-docx" if t else "fail"
        t = _from_docx(path)
        if t:
            return _clean(t), "python-docx"
        t = _from_textutil(path) or _from_soffice(path)
        return _clean(t or ""), "textutil-fallback" if t else "fail"

    if ext in OLD_EXT:
        t = _from_textutil(path)
        if t:
            return _clean(t), "textutil"
        t = _from_soffice(path)
        return _clean(t or ""), "soffice" if t else "fail"

    if ext in PDF_EXT:
        code, out, _ = _run(["pdftotext", "-layout", path, "-"], timeout=120)
        if code == 0 and out.strip() and len(out.strip()) > 30:
            return _clean(out), "pdftotext"
        # 正文太少 → 判为扫描件，走 OCR（若可用）
        try:
            import ocr
            if ocr.available():
                t, m = ocr.ocr_pdf(path)
                if t.strip():
                    return _clean(t), m
        except Exception:
            pass
        if code == 0 and out.strip():
            return _clean(out), "pdftotext-thin"
        return "", "pdf-no-text"

    return "", "skip"


def is_skippable(path):
    return os.path.splitext(path)[1].lower() in SKIP_EXT


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        t, m = extract_text(p)
        print(f"--- {os.path.basename(p)} [{m}] {len(t)}字 ---")
        print(t[:200])
