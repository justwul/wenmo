"""正负词库：词表数据 + 审校引擎。

两类词，两种处理：
- **正词（pos）**：正确写法基准。用途是「防写错」——正文里出现该词的
  缺字/多字/错字变体时告警。变体来自 `variants` 字段（人工维护的常见错法），
  外加自动生成的字序、漏字候选（见 `_fuzzy_variants`）。
- **负词（neg）**：出现即高亮。落马官员姓名、已废止提法等。

为什么不用 Aho-Corasick：词表规模在千级、文本是单篇公文（万字内），
纯 Python 的 str.find 循环完全够快，且能精确定位、便于返回上下文。
引入额外依赖不值得。
"""
import json

# 正确简称/别名白名单：这些写法虽不是全称，但公文里通用、不算错写。
# 加这张表的原因：靠「漏字检测」会把「某中心」当成
# 「某某中心」的全称漏字，大量误报（实测）。
#
# 这里只放**跨地区通用**的简称。你自己的本地简称（具体场馆名、
# 本地赛事简称等）写进 <数据目录>/config.json 的 "alias_ok" 数组，
# 不要往这份代码里加——它是一个会公开发布的通用工具。
ALIAS_OK_BASE = {
    # 省市两级机关的通用简称
    "省体育局", "市体育局", "省教育厅", "市教育局", "省财政厅", "市财政局",
    "市足协", "市体彩中心", "群体中心", "竞赛中心", "场馆中心", "奥体中心",
    # 会议届次写法
    "十五届全运会", "十四届全运会", "十六届全运会", "十三届全运会",
    "十二届全运会", "十一届全运会", "十届全运会",
    "省运会", "全运会",
    # 处室通用简称（真实公文里 100% 这么写，不是错字）
    "计财处", "法宣处", "群体处", "竞体处", "竞技处", "青少处",
    "产业处", "人事处", "办公室", "机关党委",
    # 常见短语的正确简写
    "政绩观", "教育强国", "人才强国",
}


def _load_alias():
    """通用白名单 + 配置文件里的本地简称。"""
    try:
        import paths
        local = paths.setting("alias_ok") or []
    except Exception:
        local = []
    extra = set()
    for x in local:
        if isinstance(x, str) and x.strip():
            extra.add(x.strip())
    return ALIAS_OK_BASE | extra


ALIAS_OK = _load_alias()

# ══════════════════════════════════════════════════════════
# 校验引擎
# ══════════════════════════════════════════════════════════

# 形近 / 音近混淆字表：公文错别字的高发区。
# 只收「替换后必然不成词」的组合，避免把正确写法当错字报出来。
# 例如 州/洲：把地名里的「州」写成「洲」是典型错法，替换结果都是非词，
# 而 黄埔/黄浦 两个都是真实地名，只做提示不拦截。
CONFUSE = {
    "州": "洲", "洲": "州",
    "禺": "禹", "禹": "禺",
    "湾": "弯", "弯": "湾",
    "埔": "浦", "浦": "埔",
    "荔": "莉", "珠": "朱", "朱": "珠",
    "沙": "砂", "砂": "沙",
    "增": "赠", "赠": "增",
    "从": "丛", "丛": "从",
    "花": "华", "华": "花",
    "番": "翻", "翻": "番",
    "秀": "绣", "绣": "秀",
    "都": "嘟",
    "局": "届", "届": "局",
    "运": "云", "云": "运",
    "赛": "塞", "塞": "赛",
    "会": "汇", "汇": "会",
    "委": "尾",
    "体": "休", "休": "体",
    "强": "疆",
    "健": "建", "建": "健",
}

# 这些替换结果本身是真实地名/单位，不能一律报错，只作低置信提示后放过。
SUBST_OK = {"黄浦区", "黄浦江", "华都", "云运"}


def _subst_variants(word):
    """生成「错字替换」变体：把词中每个字换成形近/音近字。

    只对 ≥4 字的词生成，且每个位置最多产出一个候选——
    这是公文里最常见的错误类型（广洲市体育局、番禹区、荔弯区），
    漏字/易位检测完全抓不到（2026-12-01 补）。
    """
    out = set()
    if len(word) < 4:
        return out
    for i, ch in enumerate(word):
        alt = CONFUSE.get(ch)
        if not alt:
            continue
        cand = word[:i] + alt + word[i + 1:]
        if cand != word and cand not in SUBST_OK:
            out.add(cand)
    return out


def _fuzzy_variants(word):
    """自动生成常见错写候选，返回 (需卡边界的, 无需卡边界的)。

    「需卡边界」= 漏字与易位变体：它们比原词短或等长但字符全在，
    可能正好是另一个词的片段（「体育市」之于「体育市场」）。
    「无需卡边界」= 形近替换变体：等长且替换字是罕见组合，
    整串不可能偶然出现，必须允许紧邻汉字
    （「广洲市体育局召开会议」是真实错法，卡边界会漏检）。
    """
    out = set()
    free = set()
    n = len(word)
    # 只有 5 字以上的词才自动生成漏字/易位变体。
    # 4 字词（如「体育强市」）删一字会得到「体育市」这种片段，
    # 而「体育市场」里恰好包含它，必然误报（2026-12-01 实测）。
    if n >= 5:
        # 漏字：删掉每个非首尾字
        for i in range(1, n - 1):
            cand = word[:i] + word[i + 1:]
            if len(cand) >= 4:
                out.add(cand)
        # 相邻易位
        for i in range(n - 1):
            out.add(word[:i] + word[i + 1] + word[i] + word[i + 2:])
    # 形近替换：不受 5 字限制（4 字地名/单位名正是高发区）
    free = _subst_variants(word)
    out |= free
    return out, free


def check(text, words, include_fuzzy=True):
    """扫描正文，返回命中列表。

    words: [{'id','text','kind','category','variants','note'}, ...]
    返回: [{'start','end','hit','word','kind','category','why','note'}, ...]
    按位置排序，且区间不重叠（长词优先）。
    """
    if not text or not words:
        return []

    hits = []

    # 1. 负词：精确 + 变体，命中即报
    for w in words:
        if w["kind"] != "neg":
            continue
        forms = [w["text"]] + _load_list(w.get("variants"))
        for f in forms:
            if not f:
                continue
            for m in _find_all(text, f):
                hits.append({
                    "start": m, "end": m + len(f), "hit": f,
                    "word": w["text"], "kind": "neg",
                    "category": w["category"], "why": "禁用表述",
                    "note": w.get("note") or "",
                })

    # 2. 正词变体：手工维护的 + 自动生成的
    pos_words = [w for w in words if w["kind"] == "pos"]
    # 先收集所有正词的正确写法位置，用于排除「变体恰好是另一个正确词」的误报
    correct_spans = []
    for w in pos_words:
        for m in _find_all(text, w["text"]):
            correct_spans.append((m, m + len(w["text"])))

    for w in pos_words:
        manual = _load_list(w.get("variants"))
        auto, free_set = [], set()
        if include_fuzzy:
            known = {x["text"] for x in pos_words}
            raw, free = _fuzzy_variants(w["text"])
            free_set = {c for c in free if c not in known}
            auto = [c for c in raw if c not in known]
        forms = manual + auto
        manual_set = set(manual)
        seen = set()
        for f in forms:
            if not f or f in seen or f == w["text"]:
                continue
            if f in ALIAS_OK:          # 正确简称，不报
                continue
            seen.add(f)
            # 只有「自动生成的漏字/易位变体」才卡词边界——
            # 它们太短容易撞上别词（如「体育市」之于「体育市场」）。
            # 手工维护的变体是明确的错写，后面紧跟汉字也要抓
            # （「习近平关于体育重要论述精神」正是典型场景）。
            use_bound = f not in manual_set and f not in free_set
            for m in _find_all(text, f, bounded=use_bound):
                # 若该位置已被某个「不短于变体」的正确写法覆盖，跳过。
                # 加长度条件的原因：正词里有「习近平」这种短词，
                # 它会遮蔽「习近平关于体育重要论述」这种长变体的命中
                # （2026-12-01 实测：漏「的」的错写因此漏检）。
                if any(s <= m < e and (e - s) >= len(f)
                       for s, e in correct_spans):
                    continue
                hits.append({
                    "start": m, "end": m + len(f), "hit": f,
                    "word": w["text"], "kind": "pos_bad",
                    "category": w["category"],
                    "why": _why(w["text"], f),
                    "note": w.get("note") or "",
                })

    # 纠正目标校正：同一处命中可能同时匹配到多个正词的变体，
    # 取字数最接近的那个作为「应为」——「习近平关于体育重要论述」
    # 更接近「习近平关于体育的重要论述」而非含「总书记」的全称。
    import difflib as _dl
    for h in hits:
        if h["kind"] != "pos_bad":
            continue
        # 用字符相似度而非字长差：
        # 两个只差一个字的写法相似度高（正确），
        # 字长接近但毫无关系的两个词相似度低（修正）
        best, score = h["word"], -1.0
        for w in pos_words:
            sc = _dl.SequenceMatcher(None, h["hit"], w["text"]).ratio()
            if sc > score:
                best, score = w["text"], sc
        # 相似度过低说明只是巧合命中，剔除
        if score < 0.5:
            h["_drop"] = True
            continue
        h["word"] = best
        h["why"] = _why(best, h["hit"])
    hits = [h for h in hits if not h.get("_drop")]

    # 排序 + 去重叠（长的优先）
    hits.sort(key=lambda h: (h["start"], -(h["end"] - h["start"])))
    out, last_end = [], -1
    for h in hits:
        if h["start"] >= last_end:
            out.append(h)
            last_end = h["end"]
    return out


def _why(correct, wrong):
    """给一句人话解释错在哪。"""
    if len(wrong) < len(correct):
        return f"疑似漏字（应为「{correct}」，共 {len(correct)} 字）"
    if len(wrong) > len(correct):
        return f"疑似多字（应为「{correct}」，共 {len(correct)} 字）"
    # 同长度：找不同位置
    diff = [i for i in range(min(len(correct), len(wrong)))
            if correct[i] != wrong[i]]
    if len(diff) == 2 and diff[1] == diff[0] + 1:
        return f"疑似字序颠倒（应为「{correct}」）"
    if diff:
        i = diff[0]
        return f"疑似错字：第 {i+1} 字「{wrong[i]}」应为「{correct[i]}」"
    return f"应为「{correct}」"


def _is_hanzi(ch):
    return ch and '\u4e00' <= ch <= '\u9fa5'


def _find_all(text, sub, bounded=None):
    """找出 sub 在 text 中的所有起始位置。

    bounded=True 时要求命中片段两侧不能紧邻汉字——
    自动生成的漏字变体（如「体育市」之于「体育强市」）必须卡边界，
    否则会在「体育市场」里误报。
    """
    out, start = [], 0
    while True:
        i = text.find(sub, start)
        if i < 0:
            return out
        if bounded:
            before = text[i - 1] if i > 0 else ''
            after = text[i + len(sub)] if i + len(sub) < len(text) else ''
            if _is_hanzi(before) or _is_hanzi(after):
                start = i + 1
                continue
        out.append(i)
        start = i + 1


def _load_list(v):
    if not v:
        return []
    if isinstance(v, list):
        return [x for x in v if x]
    try:
        d = json.loads(v)
        return [str(x) for x in d if x]
    except (ValueError, TypeError):
        return [x.strip() for x in str(v).split(",") if x.strip()]
