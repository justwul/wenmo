"""旧稿转 Markdown：把公文层级识别出来，转成 md 标题/列表。

为什么需要这一步：旧稿是纯文本，`一、` `（一）` `1.` 都是行首普通字符。
直接把它们标成 `fmt='md'` 不但没好处，还会因为正文里恰好有 `-` / `*`
开头的行（实测占 0.30%）被渲染器误判成列表。所以要么不转，要么真转。

转换规则（依据 1335 行真实公文样本的统计）：
    一级  一、二、三、            → ## （公文里这是板块级）
    二级  （一）（二）            → ###
    三级  （1）（2）/ 1. 2.       → #### （仅当整行较短，像小标题时）
    列表  一是…二是… / - 开头     → 保持原样（公文里「一是」是行文习惯，不是列表）
    首行  短、无标点、且后续有正文 → # （当作文档标题）

标记只负责层级，**序号原样留在标题文字里**：`## 一、提高思想认识`，
而不是 `## 提高思想认识`。公文序号本身是内容，剥掉会让人数不出第几点。

安全底线：**只在能明确识别时才加标记**。拿不准就保持原文——
误加 `##` 会把正文变成标题，比不转更糟。
"""
import re

# 行首层级标记
H1 = re.compile(r"^([一二三四五六七八九十]+)、\s*(.*)$")
H2 = re.compile(r"^[（(]([一二三四五六七八九十]+)[）)]\s*(.*)$")
H3_PAREN = re.compile(r"^[（(](\d+)[）)]\s*(.*)$")
H3_DOT = re.compile(r"^(\d{1,2})[.、]\s*(.*)$")

# 已经带 md 标记的行（避免重复转换）
MD_HEAD = re.compile(r"^#{1,6}\s")
MD_LIST = re.compile(r"^\s*[-*+]\s+")

# 小标题判据：整行不超过这个长度且不以句末标点收尾
TITLE_MAX_LEN = 40


def _looks_like_title(text):
    """判断一行像不像小标题（短、不以句号收尾）。"""
    t = text.strip()
    if not t or len(t) > TITLE_MAX_LEN:
        return False
    if t.endswith(("。", "；", "：", "，", "、", "！", "？")):
        return False
    return True


def to_markdown(text):
    """把公文纯文本转成带 md 结构的文本。

    返回 (md_text, stat)。stat 记录各类转换数量，便于自检。
    """
    if not text:
        return "", {}

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # 去掉尾部空白行，保留中间空行（段落分隔）
    while lines and not lines[-1].strip():
        lines.pop()

    out = []
    stat = {"h1": 0, "h2": 0, "h3": 0, "h4": 0, "title": 0, "kept": 0}

    # ── 首行标题识别 ──
    # 公文首行通常是标题：短、无句末标点、且后面有正文
    first_text_idx = None
    for i, ln in enumerate(lines):
        if ln.strip():
            first_text_idx = i
            break
    if first_text_idx is not None:
        head = lines[first_text_idx].strip()
        rest = [l for l in lines[first_text_idx + 1:] if l.strip()]
        if (rest and _looks_like_title(head) and not MD_HEAD.match(head)
                and not H1.match(head) and not H2.match(head)):
            # 公文标题常折成 2~3 行，拼回一行再当标题。
            # 判据：后续行也短、不以标点收尾、且不像正文开头（无「：」）。
            merged, used = head, 0
            for nxt in rest[:2]:
                nx = nxt.strip()
                # 折行标题的续行有明确特征：
                #  · 短（≤30 字）
                #  · 不以标点收尾
                #  · 不是「职务 + 姓名」行（那类含空格或「局长」「书记」等词）
                #  · 不含数字开头的日期行
                if (len(nx) <= 30 and _looks_like_title(nx)
                        # 折行标题不该把「一、」这类板块序号吞进来
                        and not H1.match(nx) and not H2.match(nx)
                        and not nx.endswith(("：", ":", "，", "。"))
                        and not re.search(r"(局长|书记|主任|同志|纪委)", nx)
                        and not re.match(r"^\d{4}\s*年", nx)
                        and len(merged) + len(nx) <= 60):
                    merged += nx
                    used += 1
                else:
                    break
            out.extend(lines[:first_text_idx])
            out.append("# " + merged)
            stat["title"] = 1
            lines = lines[first_text_idx + 1 + used:]

    for ln in lines:
        s = ln.rstrip()
        body = s.strip()

        # 空行原样保留
        if not body:
            out.append("")
            continue

        # 已经是 md，不重复处理
        if MD_HEAD.match(body):
            out.append(s)
            stat["kept"] += 1
            continue

        # 一级：一、二、
        m = H1.match(body)
        if m:
            rest_txt = m.group(2)
            # 「一、」后面若没内容，或内容很长且是段落，仍按标题处理——
            # 公文里「一、」几乎必然是板块标题
            # 序号保留：「一、」是公文层级的一部分，丢了读者对不上文件
            out.append("## " + body)
            stat["h1"] += 1
            continue

        # 二级：（一）（二）
        # 紧跟正文的长段落不是小标题——「（一）监测服务覆盖更广。充分…」
        # 这种是「小标题 + 正文」写在同一行，整行升成 ### 会把正文变标题。
        # 判据：序号后第一个句号之前的部分若超过 24 字，就只当正文。
        m = H2.match(body)
        if m:
            # 判据：序号后到第一个句号为止是小标题本身，不能超过 16 字；
            # 整行若远超标题长度（>40 字）说明后面挂了正文，同样不升标题
            lead = re.split(r"[。；]", m.group(2), maxsplit=1)[0]
            if (len(lead) <= 16 and len(body) <= 40
                    and not re.search(r"\s{2,}", m.group(2))):
                out.append("### " + body)
                stat["h2"] += 1
            else:
                out.append(s)
                stat["kept"] += 1
            continue

        # 三级：（1） 或 1.
        m = H3_PAREN.match(body) or H3_DOT.match(body)
        if m:
            rest_txt = m.group(2)
            # 一行里有多个编号（如「1.办公室    2.法宣处」）是并列清单，
            # 不是小标题——升成 #### 会把清单变成一堆标题（实测踩过）
            multi = len(re.findall(r"(?:^|\s)\d{1,2}[.、]\s", body)) > 1
            has_gap = bool(re.search(r"\s{2,}", rest_txt))
            if _looks_like_title(rest_txt) and not multi and not has_gap:
                out.append("#### " + body)
                stat["h4"] += 1
            else:
                out.append(s)
                stat["kept"] += 1
            continue

        # 其它：原样保留。
        # 特别注意：`一是…二是…` 是公文行文习惯，不能转成列表；
        # `- ` 开头的行在旧稿里可能真是列表，但也可能是破折号——
        # 一律保留原文，让渲染器按「非列表」处理（不带 md 标记就不会被误判）。
        out.append(s)
        stat["kept"] += 1

    result = "\n".join(out)

    # 兜底自检：转换后若出现「孤立的 md 标记」说明出了问题
    if result.count("##") and not re.search(r"^#{1,6}\s", result, re.M):
        return text, {"fallback": 1}

    return result, stat


def to_html_preview(text, limit=2000):
    """给导入预览用：显示转换后的前若干行（不渲染，供人工确认）。"""
    md, _ = to_markdown(text)
    return md[:limit]
