"""Markdown 处理：面向公文的解析、纯文本化、DOCX 生成。

为什么自己写而不引入 markdown 库：
- 公文只需要有限的几种块（标题、列表、引用、分割线、粗体斜体），
  完整 CommonMark 反而带来一堆用不上的行内规则和转换歧义
- 一份解析规则同时供「前端渲染」与「后端出 docx」参考，语义一致
- 不增加依赖，venv 里已经够干净

块类型：
  h1..h4 / p / ul / ol / quote / hr
行内：**粗体**  *斜体*  `代码`  ~~删除~~
"""
import re

INLINE_BOLD = re.compile(r"\*\*(.+?)\*\*")
INLINE_ITAL = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
INLINE_CODE = re.compile(r"`([^`\n]+)`")
INLINE_DEL = re.compile(r"~~([^~\n]+)~~")

HEAD_RE = re.compile(r"^(#{1,6})\s+(.*)$")
UL_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
OL_RE = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")
QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")
HR_RE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")


def parse_blocks(text):
    """切成块。每行一块——公文里一个自然段就是一行，不做软换行合并。"""
    blocks = []
    if not text:
        return blocks
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            continue
        if HR_RE.match(line):
            blocks.append({"type": "hr", "text": ""})
            continue
        m = HEAD_RE.match(line)
        if m:
            lvl = min(len(m.group(1)), 4)
            blocks.append({"type": "h%d" % lvl, "text": m.group(2).strip()})
            continue
        m = QUOTE_RE.match(line)
        if m:
            blocks.append({"type": "quote", "text": m.group(1).strip()})
            continue
        m = UL_RE.match(line)
        if m:
            blocks.append({"type": "ul", "text": m.group(1).strip()})
            continue
        m = OL_RE.match(line)
        if m:
            blocks.append({"type": "ol", "text": m.group(2).strip(),
                           "num": m.group(1)})
            continue
        blocks.append({"type": "p", "text": line.strip()})
    return blocks


def strip_inline(s):
    """去掉行内标记，留纯文字。"""
    s = INLINE_CODE.sub(r"\1", s)
    s = INLINE_BOLD.sub(r"\1", s)
    s = INLINE_ITAL.sub(r"\1", s)
    s = INLINE_DEL.sub(r"\1", s)
    return s


def inline_runs(s):
    """切成 [(文字, 样式)]，样式为 bold/italic/code/del/normal 的组合。"""
    runs = []

    def walk(seg, style):
        if not seg:
            return
        # 按优先级依次处理，命中后递归处理内部
        for pat, name in ((INLINE_CODE, "code"), (INLINE_BOLD, "bold"),
                          (INLINE_DEL, "del"), (INLINE_ITAL, "italic")):
            m = pat.search(seg)
            if not m:
                continue
            walk(seg[:m.start()], style)
            nxt = f"{style}+{name}" if style else name
            walk(m.group(1), nxt)
            walk(seg[m.end():], style)
            return
        runs.append((seg, style))

    walk(s, "")
    return [(t, st) for t, st in runs if t]


def strip_md(text):
    """md → 纯文本。用于字数统计、素材抽取、docx 兜底。"""
    if not text:
        return ""
    out = []
    for b in parse_blocks(text):
        t = b["text"]
        if b["type"] == "hr":
            continue
        if b["type"] == "ul":
            t = "· " + t
        elif b["type"] == "ol":
            t = f'{b.get("num", "1")}. {t}'
        out.append(strip_inline(t))
    return "\n".join(out)


def outline(text):
    """抽标题结构，供大纲面板/目录页用。"""
    return [{"type": b["type"], "text": strip_inline(b["text"]),
             "level": int(b["type"][1]) if b["type"].startswith("h") else 0}
            for b in parse_blocks(text) if b["type"].startswith("h")]


# ============================================================
# DOCX 生成（公文规格）
# ============================================================

# 公文用字体（与 gongwen-docx-build 技能一致）
F_BODY = "仿宋_GB2312"
F_H1 = "方正小标宋简体"
F_H2 = "黑体"
F_H3 = "楷体_GB2312"
F_NUM = "Times New Roman"

SIZE_BODY = 16      # 三号
SIZE_TITLE = 22     # 二号
LINE = 30           # 固定行距 30 磅
INDENT = 32         # 首行缩进 2 字符


def to_docx(title, body, page_number=True):
    """按公文规格生成 docx，理解 md 结构。返回 bytes。"""
    import io
    import zipfile

    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
    from docx.oxml.ns import qn
    from docx.shared import Pt

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Pt(595), Pt(842)      # A4
    sec.top_margin = sec.bottom_margin = Pt(72)
    sec.left_margin = sec.right_margin = Pt(80)

    blocks = parse_blocks(body)

    # 文档标题：传入 title 时用它，并跳过正文首个 h1——
    # 公文里 h1 通常就是标题本身，重复输出会出现两行标题。
    if title:
        _para_title(doc, title)
    skip_first_h1 = bool(title and blocks and blocks[0]["type"] == "h1")

    started = False
    for i, b in enumerate(blocks):
        if skip_first_h1 and i == 0:
            continue
        t = b["type"]
        if t == "hr":
            _para_blank(doc)
            continue
        if t == "h1":
            _para_title(doc, b["text"])
        elif t == "h2":
            _para_heading(doc, b["text"], F_H2, bold=False)
        elif t == "h3":
            _para_heading(doc, b["text"], F_H3, bold=False)
        elif t in ("h4", "h5", "h6"):
            _para_heading(doc, b["text"], F_BODY, bold=True)
        elif t == "ul":
            _para_body(doc, b["text"], prefix="· ", indent_first=0,
                       indent_left=2)
        elif t == "ol":
            _para_body(doc, b["text"], prefix=f'{b.get("num", "1")}. ',
                       indent_first=0, indent_left=2)
        elif t == "quote":
            _para_body(doc, b["text"], font=F_H3, indent_first=2)
        else:
            _para_body(doc, b["text"])
        started = True

    if page_number:
        _add_page_number(sec)

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    data = buf.read()
    return _clean_fonts(data)


def _add_run(para, text, font, size=SIZE_BODY, bold=False, italic=False):
    from docx.oxml.ns import qn
    from docx.shared import Pt
    r = para.add_run(text)
    r.font.name = font
    r.font.size = Pt(size)
    r.bold = bold
    r.italic = italic
    r._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), font)
    return r


def _add_inline(para, text, font, size=SIZE_BODY, base_bold=False):
    """按行内样式拆 run，数字与字母绑 Times New Roman。"""
    num_re = re.compile(r"[0-9A-Za-z%．.\-—%]+")
    for seg, style in inline_runs(text):
        bold = base_bold or ("bold" in style)
        italic = "italic" in style
        use_font = "Courier New" if "code" in style else font
        pos = 0
        for m in num_re.finditer(seg):
            if m.start() > pos:
                _add_run(para, seg[pos:m.start()], use_font, size, bold, italic)
            _add_run(para, m.group(0), F_NUM, size, bold, italic)
            pos = m.end()
        if pos < len(seg):
            _add_run(para, seg[pos:], use_font, size, bold, italic)


def _fmt(para, line=LINE, first_indent=None, left=None, align=None):
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
    from docx.shared import Pt
    pf = para.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    pf.line_spacing = Pt(line)
    if first_indent is not None:
        pf.first_line_indent = Pt(first_indent)
    if left is not None:
        pf.left_indent = Pt(left * SIZE_BODY / 2)
    if align is not None:
        para.alignment = align


def _para_title(doc, text):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    p = doc.add_paragraph()
    _fmt(p, line=34, align=WD_ALIGN_PARAGRAPH.CENTER)
    _add_run(p, strip_inline(text), F_H1, SIZE_TITLE)


def _para_heading(doc, text, font, bold=False):
    p = doc.add_paragraph()
    _fmt(p, first_indent=INDENT)
    _add_inline(p, text, font, SIZE_BODY, base_bold=bold)


def _para_body(doc, text, font=F_BODY, prefix="", indent_first=INDENT,
               indent_left=None):
    p = doc.add_paragraph()
    _fmt(p, first_indent=indent_first, left=indent_left)
    if prefix:
        _add_run(p, prefix, font, SIZE_BODY)
    _add_inline(p, text, font)


def _para_blank(doc):
    p = doc.add_paragraph()
    _fmt(p, first_indent=0)
    _add_run(p, "", F_BODY)


def _add_page_number(sec):
    """页脚居中页码（域）。"""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt

    p = sec.footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run()
    r.font.name = F_NUM
    r.font.size = Pt(14)
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), "PAGE")
    r._element.addnext(fld)


def _clean_fonts(data):
    """清 python-docx 模板自带的多余字体声明（消除 WPS 缺失字体误报）。"""
    import io
    import zipfile
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.namelist():
            content = src.read(item)
            if item == "word/styles.xml":
                txt = content.decode("utf-8")
                txt = re.sub(r'w:ascii="Cambria[^"]*"',
                             'w:ascii="Times New Roman"', txt)
                txt = re.sub(r'w:hAnsi="Cambria[^"]*"',
                             'w:hAnsi="Times New Roman"', txt)
                txt = re.sub(r'w:eastAsia="宋体"',
                             'w:eastAsia="仿宋_GB2312"', txt)
                content = txt.encode("utf-8")
            dst.writestr(item, content)
    out.seek(0)
    return out.read()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        t = open(sys.argv[1], encoding="utf-8").read()
        for b in parse_blocks(t):
            print(f'{b["type"]:6s} {b.get("num",""):3s} {b["text"][:52]}')
    else:
        demo = """# 关于2026年工作总结的报告
## 一、总体情况
2026年，在市委、市政府**坚强领导**下，我局扎实推进各项工作。
- 举办省级以上活动 152 场
- 国际级 15 场
### （一）群众体育
> 全民健身设施覆盖率 100%
---
下一步计划。
"""
        print("=== blocks ===")
        for b in parse_blocks(demo):
            print(f'{b["type"]:6s} {b["text"][:50]}')
        print("\n=== 纯文本 ===")
        print(strip_md(demo))
