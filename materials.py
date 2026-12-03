"""素材切分：把素材包文本切成「一条一个事实」，并做口径冲突检测。

切分规则（按规整度降级）：
1. Markdown 标题 + 列表项（你 01_素材包.md 的格式）
2. 编号段落（「一、」「（一）」「1.」）
3. 按空行分段（build_input.txt 这类）
4. 单句兜底

**编号小标题与其后正文合成一条**：公文里「一、强化资金政策保障」这种
是给下面段落起的名，单拎出来只有十个字，当素材没有意义。
所以编号行若本身很短（像标题），它开启一块，后续正文并进这一块，
直到下一个编号出现。列表项（`- `）仍各自独立。

口径冲突检测：
- 抽取「数字+单位」实体，连同前后 6 字上下文构成指标签名
- 同一签名出现不同数值 → 冲突
- 实测样本：同一活动「经济效益21.31亿元」vs「直接经济影响6.94亿元」
"""
import re

# 数字实体识别：不枚举量词。
# 教训：靠单位白名单永远漏（「多处」「多名顶尖选手」「平方米」等层出不穷），
# 改为数字后紧跟 1~4 个汉字/百分号即视为一个实体，量词原样保留。
NUM_RE = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)\s*"          # 数值（允许千分位与小数）
    r"(%|[\u4e00-\u9fa5]{1,4})?"        # 紧跟的量词（可选，最多 4 个汉字）
)

# 量词截断：只保留语义单位，砍掉后面的描述性文字
UNIT_STOP = re.compile(r"(余|多|的|以|左右|人|场|项|个|家|支|名|次|元|%|米|亩|吨|天|年|届)")


def split_materials(text, filename=""):
    """切成素材条目：[(section, content, line_no)]。"""
    if not text:
        return []
    lines = text.split("\n")
    items = []
    section = ""
    cur = []
    cur_line = 0

    def flush():
        nonlocal cur
        if cur:
            body = " ".join(x.strip() for x in cur if x.strip())
            if body:
                # 去掉列表符号
                body = re.sub(r"^[-*+•]\s*", "", body)
                body = re.sub(r"^\d+[.、)]\s*", "", body)
                if len(body) >= 4:
                    items.append((section, body.strip(), cur_line))
            cur = []

    list_mode = False
    for i, raw in enumerate(lines):
        line = raw.rstrip()
        stripped = line.strip()

        if not stripped:
            if not list_mode:
                flush()
            continue

        # 标题
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            flush()
            if len(m.group(1)) >= 2:      # 一级标题当文档名，不入 section
                section = m.group(2).strip()
                list_mode = False
            continue

        # 分节符号（--- / ___ ）
        if re.match(r"^[-—_]{3,}$", stripped):
            flush()
            continue

        # 引用块（> 口径：xxx）→ 单独成条，归到「设定」
        if stripped.startswith(">"):
            flush()
            body = stripped.lstrip("> ").strip()
            if len(body) >= 4:
                items.append(("设定", body, i))
            continue

        # 列表项 → 每条独立
        if re.match(r"^[-*+•]\s+", stripped):
            flush()
            list_mode = True
            cur = [stripped]
            cur_line = i
            flush()
            continue

        # 编号段落
        if re.match(r"^(\d+[.、)]|[（(][一二三四五六七八九十]+[）)]|[一二三四五六七八九十]+、)",
                    stripped):
            flush()
            list_mode = True
            cur = [stripped]
            cur_line = i
            # 短编号行是「小标题」，让后面的正文并进来，别切出一个十名单块。
            # 长编号行（自带大段正文的「一是…二是…」）仍单独成条。
            if not _is_heading_line(stripped):
                flush()
            continue

        # 正文行：累积
        if not cur:
            cur_line = i
        cur.append(stripped)
        list_mode = False

    flush()

    # 过滤：Markdown 表格行、分隔线、过短的标记行都不算素材
    cleaned = []
    for sec, body, ln in items:
        if _is_table_junk(sec, body):
            continue
        cleaned.append((sec, body, ln))
    items = cleaned

    # 兜底：整篇没切出东西就按句子切
    if not items:
        for i, ln in enumerate(lines):
            ln = ln.strip()
            if not ln:
                continue
            for s in re.split(r"(?<=[。！？；])", ln):
                s = s.strip()
                if len(s) >= 8:
                    items.append(("", s, i))
    return items


HEADING_MAX = 40      # 短于此且无句末标点的编号行，当小标题


def _is_heading_line(line):
    """编号行是不是「小标题」而不是「带正文的完整条目」。

    「一、强化资金政策保障」            → 是（10 字，无句号）
    「一是规范落实现行扶持资金拨付。严…」 → 不是（长且有句号）
    """
    t = line.strip()
    # 去掉编号本身
    core = re.sub(r"^(\d+[.、)]|[（(][一二三四五六七八九十\d]+[）)]|[一二三四五六七八九十]+、)\s*",
                  "", t)
    if not core:
        return False
    if len(core) > HEADING_MAX:
        return False
    # 出现句末标点说明后面已经带正文了
    if re.search(r"[。；！？]", core):
        return False
    # 「一是…二是…」这种排比句不是标题
    if re.match(r"^(是|要|应|需)", core):
        return False
    return True


def _is_table_junk(section, body):
    """判定是否为表格残留行。"""
    if not body:
        return True
    # Markdown 表格：以 | 开头、含多个 |、或分隔行
    if body.count("|") >= 2:
        return True
    if re.match(r"^[-=|\s:]+$", body):
        return True
    # 纯标记碎片（如「原因」两个字配一个数字）
    if len(body) <= 6 and not re.search(r"[\u4e00-\u9fa5]{4,}", body):
        return True
    return False


def _norm_unit(raw):
    """规范化量词：截到第一个完整单位为止。

    「多处」→「多处」　「多名顶尖选手」→「多名」　「亿元」→「亿元」
    纯年份/日期（年、月、日）判为空，不参与指标比对。
    """
    if not raw:
        return ""
    raw = raw.strip()
    if raw in ("年", "月", "日", "届"):
        return ""
    # 以「年/月/日」开头的量词视为日期残片
    if raw[0] in "年月日":
        return ""
    m = UNIT_STOP.search(raw)
    if m:
        cut = m.end()
        tail = raw[cut:]
        for core in ("人次", "小时", "平方米", "公里", "人", "场", "项",
                     "个", "家", "支", "名", "次", "元", "米", "亩",
                     "吨", "天", "座", "所", "条"):
            if tail.startswith(core):
                cut += len(core)
                break
        return raw[:cut]
    return raw


def _iter_nums(text):
    """产出 (数值, 量词, 位置)。跳过年份、序号与无量词数字。"""
    for m in NUM_RE.finditer(text):
        val = m.group(1).replace(",", "")
        # 1900–2100 的四位整数一律视为年份，不算指标
        if re.fullmatch(r"\d{4}", val) and 1900 <= int(val) <= 2100:
            continue
        unit = _norm_unit(m.group(2) or "")
        if not unit:
            continue
        yield val, unit, m.start()


def find_numbers(text):
    """抽取数字实体：[(value_str, unit, context)]。

    单位不依赖白名单，取数字后紧跟的 1~4 个汉字再规范化。
    年份与序号（2025年、第36届）会被 _norm_unit 判空并整体跳过。
    """
    out = []
    for m in NUM_RE.finditer(text):
        val = m.group(1).replace(",", "")
        unit = _norm_unit(m.group(2) or "")
        if not unit:
            continue                      # 纯年份/无单位，不算指标
        start = max(0, m.start() - 8)
        ctx = text[start:m.end() + 5]
        out.append((val, unit, ctx))
    return out


# ============ 显式存疑标记（第一优先级） ============
# 你素材包里本来就写着这些，算法如实抽取即可，不必自己猜
AMBIGUITY_MARKERS = [
    "需确认", "待确认", "需核实", "待核实", "需核定", "待定",
    "另有材料", "另有口径", "另一版本", "另有说法", "两种口径",
    "存在两说", "不得两说并存", "注意区分口径", "口径不同",
    "存疑", "以定稿为准", "以最新为准", "尚待明确", "按最新确认",
]
AMBIG_RE = re.compile("|".join(AMBIGUITY_MARKERS))

# 备选数值：「另有材料写"700多名顶尖选手"」「另一版本写 2400 多处」
ALT_VALUE_RE = re.compile(
    r"(?:另有材料写|另有口径|另一版本写|另有说法|究竟是|还是)\s*"
    r"[“\"「]?\s*([0-9][0-9,.]*\s*[^，。；、）)”\"」\s]{0,8})"
)


def find_ambiguity(content):
    """检测条目里的显式存疑标记。返回 None 或 {markers, values, note}。"""
    if not content:
        return None
    hits = AMBIG_RE.findall(content)
    if not hits:
        return None
    values = [v + u for v, u, _ in find_numbers(content)]
    for m in ALT_VALUE_RE.finditer(content):
        alt = m.group(1).strip().strip("“”\"「」")
        if alt and not any(alt in v for v in values):
            values.append(alt)
    seen, uniq = set(), []
    for v in values:
        if v not in seen:
            seen.add(v)
            uniq.append(v)
    return {"markers": sorted(set(hits)), "values": uniq, "note": content}


def _metric_anchor(content, pos):
    """取数字前最近的实义名词短语作指标锚点。

    剥掉年份/序数，并在标点处断开，避免得到半截词。
    「…记录被打破，活动经济效益 21.31 亿元」→「活动经济效益」
    """
    start = max(0, pos - 24)
    ctx = content[start:pos]
    # 在最近的分句边界处断开，保证锚点是完整短语
    ctx = re.split(r"[，。；：、\s（）()]", ctx)[-1]
    ctx = re.sub(r"[^\u4e00-\u9fa5A-Za-z]", "", ctx)
    ctx = re.sub(r"(?:19|20)\d{2}年?", "", ctx)
    ctx = re.sub(r"[一二三四五六七八九十百]+(?:届|周年|年|月|日)", "", ctx)
    ctx = re.sub(r"^(?:年|月|日|个|场|支|名|人|次|项|家|所)+", "", ctx)
    return ctx[-12:]


def _year_tag(content, pos):
    """取数字附近最近出现的年份，作为口径区分维度。

    锚点会被 16 字窗口截断，年份可能落在窗口外，所以单独向前搜索。
    """
    head = content[:pos]
    years = re.findall(r"(?:19|20)\d{2}", head)
    return years[-1] if years else ""


def conflict_signature(text):
    """指标签名 = 年份 + 锚点 + 占位符 + 单位。

    年份进签名是关键：2025 年某指标 10 万与 2026 年同名指标 11 万
    是不同口径，不该判为冲突。
    """
    out = []
    for m in NUM_RE.finditer(text):
        anchor = _metric_anchor(text, m.start())
        year = _year_tag(text, m.start())
        sig = f"{year}|{anchor or '▢'}▢{m.group(2)}"
        # 数值与单位跟着签名一起给出，避免再和 find_numbers 的结果 zip 对齐
        out.append((sig, m.group(1), m.group(2) or ""))
    return out


def _brief_signature(content, limit=24):
    head = re.split(r"[：:，。；]", (content or "").strip())[0]
    return re.sub(r"\s+", "", head)[:limit] or (content or "")[:limit]


def detect_conflicts(materials):
    """materials: [(id, content)] → 冲突列表。

    三层判定，可靠性降序：
    1. explicit —— 条目里写明「需确认口径」等标记（你亲手标注，最可信）
       关键：一条素材里可能有多组备选值（如「1600多处…另一版本写2400多处」
       与「争取中央专项资金1157.5万元」同条），必须逐指标拆开，不能整条一锅端。
    2. same     —— 指标锚点与单位完全相同但数值不同（硬冲突）
    3. 不做跨年度猜测 —— 2025 与 2026 同类指标本就不同，猜了只会制造噪声
    """
    conflicts = []
    explicit_ids = set()

    for mid, content in materials:
        amb = find_ambiguity(content)
        if not amb:
            continue
        explicit_ids.add(mid)
        for g in _split_ambiguity_groups(content):
            conflicts.append({
                "signature": g["label"],
                "values": g["values"],
                "material_ids": [mid],
                "kind": "explicit",
                "markers": amb["markers"],
            })

    sig_map = {}
    for mid, content in materials:
        if mid in explicit_ids:
            continue
        sigs = conflict_signature(content)
        # 原来要求与 find_numbers 等长，但那边过滤年份、这边不过滤，
        # 公文素材几乎必带年份 → 永远不等 → 整条跳过，冲突检测形同虚设。
        # 现在签名自带数值与单位，直接遍历即可。
        if not sigs:
            continue
        for sig, val, unit in sigs:
            anchor = sig.split("|")[-1].split("▢")[0]
            if len(anchor) < 3:      # 锚点太弱，不参与比对，避免噪声
                continue
            sig_map.setdefault(sig, []).append((val + unit, mid))

    for sig, hits in sig_map.items():
        vals = {v for v, _ in hits}
        if len(vals) > 1:
            conflicts.append({
                "signature": sig,
                "values": sorted(vals),
                "material_ids": sorted({mid for _, mid in hits}),
                "kind": "same",
                "markers": [],
            })
    return conflicts


def _split_ambiguity_groups(content):
    """把一条含存疑标记的素材拆成「独立可定夺」的指标组。

    设计取舍（已实测多轮，教训记在此）：
    靠单位或子句位置自动判定「哪两个数字是同一指标的口径分歧」不可靠。
    - 「1500名」vs「700多名顶尖选手」：量词写法不同
    - 「1600多处」与「2400多处」：中间隔着分号与别的指标
    因此在同一小句内配对，且不对量词做任何改写（改写会造出假值）。

    规则：
    1. 以标点切小句；只有含存疑标记的小句参与。
    2. 主值取该小句内、标记之前的数字；备选值取标记之后 / 括号内的数字。
    3. 主值缺失时，向前借最近的小句（同一指标常写在冒号前面）。
    4. 数值一律按原文形态保留，不补不换量词。
    """
    clauses = [c for c in re.split(r"[；;。\n]", content) if c.strip()]
    groups = []
    used = set()

    for idx, cl in enumerate(clauses):
        if not AMBIG_RE.search(cl):
            continue
        note_m = re.search(r"[（(]([^）)]*)[）)]", cl)
        main_part = re.sub(r"[（(][^）)]*[）)]", "", cl)
        note_part = note_m.group(1) if note_m else ""

        def nums_of(txt):
            """统一走 find_numbers，年份与序号已被自动滤掉。"""
            return [(v + u, ctx_pos)
                    for v, u, ctx_pos in _iter_nums(txt)]

        main_nums = nums_of(main_part)
        note_nums = nums_of(note_part)

        values = [v for v, _ in main_nums]
        # 备选值：括号/标记之后出现的数字
        for v, _ in note_nums:
            if v not in values:
                values.append(v)
        # 「另有口径 1246.8 万元」这类无括号写法：标记之后的数字
        tail = cl[cl.find(next((mk for mk in AMBIGUITY_MARKERS if mk in cl), cl)):]
        for v, _ in nums_of(tail):
            if v not in values:
                values.append(v)

        # 主值为空 → 向前借最近小句的数字（同指标常写在冒号前）
        if not main_nums and idx > 0:
            prev = re.sub(r"[（(][^）)]*[）)]", "", clauses[idx - 1])
            prev_nums = nums_of(prev)
            if prev_nums:
                values = [v for v, _ in prev_nums] + [
                    v for v in values if v not in {x for x, _ in prev_nums}
                ]
                used.add(idx - 1)

        # 锚点
        base_txt = main_part if main_nums else (
            re.sub(r"[（(][^）)]*[）)]", "", clauses[idx - 1]) if idx > 0 else cl)
        first = NUM_RE.search(base_txt)
        anchor = _metric_anchor(base_txt, first.start()) if first else ""
        if not anchor or re.fullmatch(r"\d*年?", anchor):
            anchor = re.sub(r"^[\d\s年月日：:，,、]+", "", base_txt)
            anchor = re.split(r"[，。；、（）()]", anchor)[0][:18]
        label = anchor or _brief_signature(cl, 18)

        # 去重（紧凑比较）
        seen, uniq = set(), []
        for v in values:
            k = re.sub(r"\s+", "", v)
            if k not in seen:
                seen.add(k)
                uniq.append(v)
        # 标签过短或全是数字碎片，说明这不是一个可辨识的指标，跳过
        if len(re.sub(r"[^\u4e00-\u9fa5]", "", label)) < 4:
            continue
        if len(uniq) > 1:
            groups.append({"label": label, "values": uniq})

    return groups


def extract_metric_name(signature):
    """从签名反推指标名，去掉占位符。"""
    return signature.replace("▢", "").strip()


if __name__ == "__main__":
    import sys
    p = sys.argv[1]
    t = open(p, encoding="utf-8").read()
    items = split_materials(t, p)
    print(f"切出 {len(items)} 条素材")
    for sec, body, ln in items[:8]:
        print(f"  [行{ln}] {sec} | {body[:50]}")
    mats = [(i, b) for i, (s, b, l) in enumerate(items)]
    cf = detect_conflicts(mats)
    print(f"\n口径冲突 {len(cf)} 处:")
    for c in cf:
        print(f"  {c['signature']} → {c['values']}")
