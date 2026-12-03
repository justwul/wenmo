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


# 整行包裹判定（顺序要紧：*** 先于 **）
FULL_ITAL_BOLD = re.compile(r"^\*\*\*(?!\*)(.+?)(?<!\*)\*\*\*$")
FULL_BOLD = re.compile(r"^\*\*(?!\*)(.+?)(?<!\*)\*\*$")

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
            blocks.append({"type": "h%d" % lvl, "text": m.group(2).strip(),
                           "marker": "#" * lvl})
            continue
        # 整行被加粗/加粗+倾斜包住 → 二级 / 三级标题
        # 判据：整行只有一层包裹，且包裹内不再有 ** 或 ***
        st = line.strip()
        mb = FULL_BOLD.match(st)
        if mb and "**" not in mb.group(1):
            blocks.append({"type": "h_bold", "text": mb.group(1).strip(),
                           "marker": "**"})
            continue
        mi = FULL_ITAL_BOLD.match(st)
        if mi and "**" not in mi.group(1):
            blocks.append({"type": "h_bold_ital", "text": mi.group(1).strip(),
                           "marker": "***"})
            continue
        m = QUOTE_RE.match(line)
        if m:
            inner = m.group(1).strip()
            # > **文字** → 副标题（引用+加粗；Markdown 没有下划线语法）
            if FULL_BOLD.match(inner):
                blocks.append({"type": "subtitle",
                               "text": FULL_BOLD.match(inner).group(1).strip(),
                               "marker": "> **"})
                continue
            blocks.append({"type": "quote", "text": inner})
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


def _is_salutation(text):
    """判断是不是抬头（主送单位）。

    公文抬头形如「各有关单位：」「市政府：」，顶格写、以冒号结尾、
    一般不超过 30 字。这类行首行不缩进。
    """
    t = (text or "").strip()
    if not t or len(t) > 30:
        return False
    if not t.endswith(("：", ":")):
        return False
    # 「一、总体要求：」这种是标题，不是抬头
    if re.match(r"^[一二三四五六七八九十]+、", t):
        return False
    return True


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

# 导出格式默认值。设置页可整体覆盖，存在 config.json 的 docx 段。
DEFAULT_FORMAT = {
    # 字体
    "font_title": F_H1,        # 主标题（#）
    "font_subtitle": F_H3,     # 副标题（紧跟在主标题后的 # 或首行 ##）
    "font_h1": F_H2,           # 一级小标题（##）
    "font_h2": F_H3,           # 二级小标题（###）
    "font_h3": F_BODY,         # 三级小标题（####，默认正文加粗）
    "font_body": F_BODY,       # 正文
    "font_num": F_NUM,         # 数字与字母
    # 字号（磅）
    "size_title": SIZE_TITLE,
    "size_subtitle": SIZE_BODY,
    "size_h1": SIZE_BODY,
    "size_h2": SIZE_BODY,
    "size_h3": SIZE_BODY,
    "size_body": SIZE_BODY,
    # 行距（磅，固定值）
    "line_title": 34,
    "line_subtitle": LINE,
    "line_h1": LINE,
    "line_h2": LINE,
    "line_h3": LINE,
    "line_body": LINE,
    # 首行缩进（字符数），1 字符 = 半个字号
    "indent_chars": 2,
    # 页边距（毫米），导出时换算成磅：1mm = 72/25.4 pt
    "margin_top_mm": 25,
    "margin_bottom_mm": 25,
    "margin_left_mm": 28,
    "margin_right_mm": 28,
    # 页面尺寸（磅）
    "page_width": 595,
    "page_height": 842,
    # 加粗（每级独立）
    "bold_title": False,
    "bold_subtitle": True,      # 副标题默认加粗
    "bold_h1": False,
    "bold_h2": False,
    "bold_h3": False,
    # 对齐：center / justify / left / right
    "align_title": "center",
    "align_subtitle": "center",
    "align_h1": "justify",     # 一级标题：两端对齐
    "align_h2": "justify",
    "align_h3": "justify",
    "align_body": "justify",
    # 下划线
    "underline_subtitle": True,
    # 页码
    "page_number": True,
    "page_number_size": 14,
}


def normalize_format(raw):
    """把外部传入的格式配置整理成完整、类型正确的字典。"""
    fmt = dict(DEFAULT_FORMAT)
    if not isinstance(raw, dict):
        raw = {}
    for k, default in DEFAULT_FORMAT.items():
        if k not in raw:
            continue
        v = raw[k]
        if isinstance(default, bool):
            fmt[k] = v in (True, "true", "1", 1, "on", "是") if not isinstance(v, bool) else v
        elif isinstance(default, int):
            try:
                fmt[k] = int(float(v))
            except (TypeError, ValueError):
                pass
        elif isinstance(default, str):
            v = (v or "").strip()
            if v:
                fmt[k] = v
    # 夹到合理区间，防止 0 行距把文档排成一坨
    # 页边距：mm → 磅（1mm = 72/25.4 pt ≈ 2.8346）
    for side in ("top", "bottom", "left", "right"):
        k_mm = f"margin_{side}_mm"
        old_k = f"margin_{side}"
        # 兼容旧配置（存的是磅）
        if old_k in raw and k_mm not in raw:
            try:
                fmt[k_mm] = round(float(raw[old_k]) / 2.8346, 1)
            except (TypeError, ValueError):
                pass
        fmt[old_k] = round(fmt[k_mm] * 2.8346, 1)

    # 首行缩进按字符换算成磅：1 字符 = 半个正文字号。
    # indent 是派生值（不进 DEFAULT_FORMAT），先给个底座。
    fmt.setdefault("indent", 0)
    if "indent" in raw and "indent_chars" not in raw:
        # 兼容旧配置（存的是磅）
        try:
            fmt["indent_chars"] = round(float(raw["indent"]) / (fmt["size_body"] / 2), 1)
        except (TypeError, ValueError):
            pass
    fmt["indent"] = round(fmt["indent_chars"] * fmt["size_body"] / 2, 1)   # 派生，导出时用
    # 这些 *_pt / indent 是内部派生的，前端不该看到，输出前摘掉

    for k in ("align_title", "align_subtitle", "align_h1", "align_h2",
              "align_h3", "align_body"):
        if fmt[k] not in ("center", "justify", "left", "right"):
            fmt[k] = "left"
    for k, lo, hi in (("size_body", 6, 72), ("size_title", 8, 96),
                      ("size_h1", 6, 72), ("size_h2", 6, 72),
                      ("size_h3", 6, 72), ("size_body", 6, 72),
                      ("line_title", 6, 120), ("line_h1", 6, 120),
                      ("line_h2", 6, 120), ("line_h3", 6, 120),
                      ("line_body", 6, 120), ("indent", 0, 200),
                      ("indent_chars", 0, 10),
                      ("margin_top_mm", 0, 100), ("margin_bottom_mm", 0, 100),
                      ("margin_left_mm", 0, 100), ("margin_right_mm", 0, 100)):
        fmt[k] = max(lo, min(hi, fmt[k]))
    return fmt


DERIVED_KEYS = ("margin_top", "margin_bottom", "margin_left", "margin_right",
                "indent")


def public_format(fmt):
    """给前端看的配置：去掉换算出来的磅值，只留用户可改的键。"""
    return {k: v for k, v in (fmt or {}).items() if k not in DERIVED_KEYS}


def to_docx(title, body, page_number=None, fmt=None):
    """按公文规格生成 docx，理解 md 结构。返回 bytes。

    fmt 为 normalize_format() 整理过的格式配置；不传用默认值。
    page_number 显式传入时覆盖 fmt 里的设置（兼容老调用）。
    """
    import io
    import zipfile

    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
    from docx.oxml.ns import qn
    from docx.shared import Pt

    F = normalize_format(fmt)
    if page_number is not None:
        F["page_number"] = bool(page_number)

    doc = Document()
    sec = doc.sections[0]
    sec.page_width = Pt(F["page_width"])
    sec.page_height = Pt(F["page_height"])
    sec.top_margin = Pt(F["margin_top"])
    sec.bottom_margin = Pt(F["margin_bottom"])
    sec.left_margin = Pt(F["margin_left"])
    sec.right_margin = Pt(F["margin_right"])

    blocks = parse_blocks(body)

    # 层级映射（按约定）：
    #   #    → 主标题（居中）
    #   紧随主标题的 # 或 ## → 副标题（居中、加粗、下划线）
    #   ##   → 一级标题
    #   ###  → 二级标题（加粗+倾斜）
    #   #### → 三级标题（加粗）
    # 注意 parse_blocks 的 type 是 h1/h2/h3 对应 # / ## / ###，
    # 这里按「第几个标题」重排，避免记号与公文层级错位。
    if title:
        _para_title(doc, title, F)

    # 找出正文里的标题块序号
    # 副标题在 Markdown 里写成「引用 + 加粗」：> **文字**
    # （Markdown 本身没有下划线语法，<u> 在多数渲染器里会被当纯文本）
    subtitle_at = None
    for i, b in enumerate(blocks):
        if b["type"] == "subtitle":
            subtitle_at = i
            break

    started = False
    for i, b in enumerate(blocks):
        # 传了 title 时跳过正文首个 h1（它就是标题本身，重复会出两行）
        if title and i == 0 and blocks and blocks[0]["type"] == "h1":
            continue
        t = b["type"]
        if t == "hr":
            _para_blank(doc, F)
            continue
        if t == "subtitle" or i == subtitle_at:
            _para_subtitle(doc, b["text"], F)
        elif t == "h1":
            _para_title(doc, b["text"], F)
        elif t == "h2":
            # ## → 一级标题
            _para_heading(doc, b["text"], F["font_h1"], F, "h1")
        elif t == "h_bold":
            # 整行 **加粗** → 二级标题
            _para_heading(doc, b["text"], F["font_h2"], F, "h2")
        elif t == "h_bold_ital":
            # 整行 ***加粗+倾斜*** → 三级标题
            _para_heading(doc, b["text"], F["font_h3"], F, "h3")
        elif t in ("h3", "h4", "h5", "h6"):
            _para_heading(doc, b["text"], F["font_h3"], F, "h3")
        elif t == "ul":
            _para_body(doc, b["text"], F, prefix="· ", indent_first=0,
                       indent_left=2)
        elif t == "ol":
            _para_body(doc, b["text"], F, prefix=f'{b.get("num", "1")}. ',
                       indent_first=0, indent_left=2)
        elif t == "quote":
            _para_body(doc, b["text"], F, font=F["font_h2"])
        else:
            # 抬头（主送单位）顶格，不首行缩进
            if _is_salutation(b["text"]):
                _para_body(doc, b["text"], F, indent_first=0)
            else:
                _para_body(doc, b["text"], F)
        started = True

    if F["page_number"]:
        _add_page_number(sec, F)

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    data = buf.read()
    return _clean_fonts(data)


def _add_run(para, text, font, size=SIZE_BODY, bold=False, italic=False,
             underline=False):
    from docx.oxml.ns import qn
    from docx.shared import Pt
    r = para.add_run(text)
    r.font.name = font
    r.font.size = Pt(size)
    r.bold = bold
    r.italic = italic
    if underline:
        r.underline = True
    r._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), font)
    return r


def _add_inline(para, text, font, size=SIZE_BODY, base_bold=False,
                num_font=None, base_italic=False):
    """按行内样式拆 run，数字与字母绑数字字体（默认 Times New Roman）。"""
    num_font = num_font or F_NUM
    num_re = re.compile(r"[0-9A-Za-z%．.\-—%]+")
    for seg, style in inline_runs(text):
        bold = base_bold or ("bold" in style)
        italic = base_italic or ("italic" in style)
        use_font = "Courier New" if "code" in style else font
        pos = 0
        for m in num_re.finditer(seg):
            if m.start() > pos:
                _add_run(para, seg[pos:m.start()], use_font, size, bold, italic)
            _add_run(para, m.group(0), num_font, size, bold, italic)
            pos = m.end()
        if pos < len(seg):
            _add_run(para, seg[pos:], use_font, size, bold, italic)


def _fmt(para, line=LINE, first_indent=None, left=None, align=None,
         char_size=SIZE_BODY):
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
    from docx.shared import Pt
    pf = para.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    pf.line_spacing = Pt(line)
    if first_indent is not None:
        # 首行缩进按半个字号算：2 字符 = 1 个字宽
        pf.first_line_indent = Pt(first_indent)
    if left is not None:
        pf.left_indent = Pt(left * char_size / 2)
    if align is not None:
        para.alignment = align


ALIGN_MAP = {
    "center": "CENTER", "justify": "JUSTIFY",
    "left": "LEFT", "right": "RIGHT",
}


def _align(name):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    return getattr(WD_ALIGN_PARAGRAPH, ALIGN_MAP.get(name, "LEFT"))


def _para_title(doc, text, F):
    """主标题：# → 居中，按配置决定加粗。"""
    p = doc.add_paragraph()
    _fmt(p, line=F["line_title"], align=_align(F["align_title"]),
         char_size=F["size_title"])
    _add_run(p, strip_inline(text), F["font_title"], F["size_title"],
             bold=F["bold_title"])


def _para_subtitle(doc, text, F):
    """副标题：居中 + 加粗 + 下划线。"""
    p = doc.add_paragraph()
    _fmt(p, line=F["line_subtitle"], align=_align(F["align_subtitle"]),
         char_size=F["size_subtitle"])
    _add_run(p, strip_inline(text), F["font_subtitle"], F["size_subtitle"],
             bold=F["bold_subtitle"], underline=F["underline_subtitle"])


def _para_heading(doc, text, font, F, level, bold=None):
    """二三级标题：# / ## 映射过来，按配置加粗、倾斜、对齐。"""
    if bold is None:
        bold = F["bold_" + level]
    p = doc.add_paragraph()
    _fmt(p, line=F["line_" + level], first_indent=F["indent"],
         align=_align(F["align_" + level]), char_size=F["size_" + level])
    # 二级=加粗、三级=加粗+倾斜；一级不带装饰。
    # 这两条的「加粗/倾斜」来自 Markdown 语法本身，配置只控制字体字号行距对齐。
    _add_inline(p, text, font, F["size_" + level],
                base_bold=(level in ("h2", "h3")),
                num_font=F["font_num"],
                base_italic=(level == "h3"))


def _para_body(doc, text, F=None, font=None, prefix="", indent_first=None,
               indent_left=None):
    F = F or normalize_format(None)
    font = font or F["font_body"]
    if indent_first is None:
        indent_first = F["indent"]
    p = doc.add_paragraph()
    _fmt(p, line=F["line_body"], first_indent=indent_first, left=indent_left,
         char_size=F["size_body"], align=_align(F.get("align_body", "justify")))
    if prefix:
        _add_run(p, prefix, font, F["size_body"])
    _add_inline(p, text, font, F["size_body"], num_font=F["font_num"])


def _para_blank(doc, F=None):
    F = F or normalize_format(None)
    p = doc.add_paragraph()
    _fmt(p, line=F["line_body"], first_indent=0, char_size=F["size_body"])
    _add_run(p, "", F["font_body"], F["size_body"])


def _add_page_number(sec, F=None):
    """页脚居中页码（域）。"""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt

    F = F or normalize_format(None)
    p = sec.footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run()
    r.font.name = F["font_num"]
    r.font.size = Pt(F["page_number_size"])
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
