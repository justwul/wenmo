"""自动打标：从素材正文里抽标签。

三层策略，逐层递进：
1. 词典层 —— 用你的业务域词汇表精确命中（最准，且标签可读）
   域词表来自实际文稿：体育业务、赛事品牌、上级单位、文种类型
2. 统计层 —— jieba TF-IDF 抽未登录词，过滤纯数字/量词/停用词
3. 结构层 —— 网页来源带站点/年份/文种，直接生成结构化标签

不做「AI 打标」默认开启：先跑规则，速度可控；需要更多标签时再按钮触发
AI 补标（用 DeepSeek chat），避免每条素材都花一次调用。
"""
import re

import jieba
import jieba.analyse

# ============ 业务词典 ============
# 按类目组织，命中即打该类标签。词表可持续扩充——写在这里比藏进数据库更好改。
# 打标词典的兜底表。**发布版这里是空的**——词表完全由你自己建，
# 在「词表」页面加，或者把 JSON 放到 <数据目录>/seed/words.json 再跑
# scripts/init_words.py。
# 这个字典只在数据库整个连不上时用作内存兜底，平时不写库。
LEXICON = {
    "业务": [],
    "赛事": [],
    "主体": [],
    "领导": [],
    "文种": [],
    "场景": [],
}

# 不配进标签的数字/量词/泛词
STOPWORDS = set("""
的 了 和 与 及 等 是 在 有 为 对 从 到 以 把 被 让 给 向 于 就 都 也 还 又 而 但 或
年 月 日 个 次 场 项 家 支 名 人 元 万元 亿元 万人次 小时 天 届 季度 上半年 下半年
以上 以下 左右 余 多 超 约 达 共 累计 同比 增长 完成 实现 推进 加强 开展 落实 做好
工作 情况 有关 相关 进一步 不断 持续 全面 扎实 有效 积极 认真 切实
一 二 三 四 五 六 七 八 九 十 是 否 无 未 不
vs 中国 国家 全国 全省 全市 本市 全省性
""".split())

NUM_RE = re.compile(r"^[\d\.%,，]+$")
MIN_LEN = 2
MAX_TAGS = 8


def _hit_lexicon(text):
    """词典命中，返回 [(tag, score)]。长词优先，避免「体育」盖过「群众体育」。

    词表从数据库读（可视化维护），首次调用时若无数据则用内置 LEXICON 播种。
    这样改词不用动代码，界面里加一个词下一次打标就生效。
    """
    hits = []
    taken = []           # 已被更长词覆盖的位置区间
    items = load_lexicon()
    items.sort(key=lambda x: -len(x[0]))

    for word, cat in items:
        start = 0
        count = 0
        while True:
            i = text.find(word, start)
            if i < 0:
                break
            # 若该位置已被更长的词占用，跳过
            overlapped = any(s <= i < e or s < i + len(word) <= e
                             for s, e in taken)
            if not overlapped:
                taken.append((i, i + len(word)))
                count += 1
            start = i + len(word)
        if count:
            # 同一词出现多次加权，但封顶
            hits.append((word, round(min(1.0, 0.55 + 0.15 * count), 2)))
            _bump_hit(cat, word)
    hits.sort(key=lambda x: -x[1])
    return hits


# ---------------- 词表加载（数据库优先，内置兜底） ----------------
_LEX_CACHE = {"data": None, "ts": 0}
_LEX_TTL = 5.0          # 秒，界面改词后最多 5 秒生效


def load_lexicon(force=False):
    """返回 [(word, category)]，只含启用项。"""
    import time as _t
    now = _t.time()
    if (not force and _LEX_CACHE["data"] is not None
            and now - _LEX_CACHE["ts"] < _LEX_TTL):
        return _LEX_CACHE["data"]
    try:
        import db as _db
        conn = _db.get_conn()
        rows = conn.execute(
            "SELECT category, word FROM lexicon WHERE enabled=1").fetchall()
        data = [(r["word"], r["category"]) for r in rows]
        # 表空就是空：你删光了词就该是空，绝不自动补回来。
    except Exception:
        # 只有数据库连不上时才退回内存表，保证打标不瘫痪
        data = [(w, c) for c, ws in LEXICON.items() for w in ws]
    _LEX_CACHE["data"] = data
    _LEX_CACHE["ts"] = now
    return data


def invalidate_lexicon():
    """界面改词后调用，让缓存立刻失效。"""
    _LEX_CACHE["data"] = None
    _LEX_CACHE["ts"] = 0


# 说明：词表由用户在「词表」页面维护，程序不再播种任何词。
# LEXICON 字典只作为数据库不可用时的兜底，不写回数据库。


def _bump_hit(category, word):
    """累计命中次数（发现死词用）。

    关键：打标是高频读操作，绝不能在此时开写事务——否则会持住 SQLite 写锁，
    导致并发请求报 database is locked（2026-12-01 实测踩过）。
    改为内存累加，由 flush_hits() 在写入路径（或定时）统一落库。
    """
    _HITS[(category, word)] = _HITS.get((category, word), 0) + 1


_HITS = {}


def flush_hits(conn=None):
    """把内存里的命中计数刷进数据库。在写请求里顺手调用。"""
    if not _HITS:
        return 0
    own = conn is None
    if own:
        import db as _db
        conn = _db.get_conn()
    n = 0
    try:
        for (cat, word), c in list(_HITS.items()):
            conn.execute(
                "UPDATE lexicon SET hit_count=hit_count+? "
                "WHERE category=? AND word=?", (c, cat, word))
            n += 1
        if own:
            conn.commit()
        _HITS.clear()
    except Exception:
        # 落库失败不影响打标，下次再刷
        pass
    return n


def _extract_keywords(text, topk=12):
    """TF-IDF 抽词，过滤数字与停用词。

    短文本上 TF-IDF 噪声极大（「余名」「周年」「其中」「举办」都会冒出来），
    所以设两道闸：
    · 正文短于 240 字时只用词典层，统计层一律不出手
    · 长文本里也要 score 过阈值才收，宁缺毋滥
    """
    if len(text or "") < 240:
        return []

    out = []
    for w, score in jieba.analyse.extract_tags(text, topK=topk * 3,
                                               withWeight=True):
        w = w.strip()
        if len(w) < MIN_LEN or len(w) > 12:
            continue
        if NUM_RE.match(w) or w.isdigit():
            continue
        if w in STOPWORDS:
            continue
        if re.fullmatch(r"\d{4}", w):        # 纯年份
            continue
        if score < 0.08:                      # 长文本里的低分噪声
            continue
        # 词尾是量词/泛动词的碎片不要
        if w.endswith(("余名", "余人", "余支", "周年", "其中", "举办",
                       "现场", "成立", "人次", "队伍")):
            continue
        out.append((w, round(min(0.8, score * 3), 2)))
        if len(out) >= topk:
            break
    return out


def _struct_tags(meta):
    """结构性标签：站点、年份、来源类型。"""
    tags = []
    site = (meta.get("source_site") or "").strip()
    if site:
        if site.endswith("gov.cn"):
            tags.append("政府网站")
            # 具体机关
            if "tyj" in site or "体育" in (meta.get("source_title") or ""):
                tags.append("体育局官网")
        elif "people.com.cn" in site or "xinhuanet" in site:
            tags.append("权威媒体")
        else:
            tags.append("网络来源")
    published = (meta.get("published") or "") + " " + (meta.get("content") or "")
    years = re.findall(r"(20\d{2})\s*年", published)
    if years:
        y = max(set(years), key=years.count)
        if 2020 <= int(y) <= 2035:
            tags.append(y + "年")
    return tags


def auto_tag(content, meta=None, extra_text=""):
    """给一条素材打标签，返回 [(tag, score)]。

    meta 可含 source_site / source_title / published / title。
    """
    meta = meta or {}
    text = " ".join(filter(None, [
        meta.get("title") or "",
        meta.get("source_title") or "",
        content or "",
        extra_text or "",
    ]))

    scored = {}

    # 1. 词典
    for tag, score in _hit_lexicon(text):
        scored[tag] = max(scored.get(tag, 0), score + 0.25)

    # 2. 统计
    for tag, score in _extract_keywords(content):
        if tag in scored:
            continue
        # 词典里同类已知的不要重复进（如已有「群众体育」，不再进「体育」）
        if any(tag in t and tag != t for t in scored):
            continue
        scored[tag] = score

    # 3. 结构
    for tag in _struct_tags(meta):
        scored[tag] = max(scored.get(tag, 0), 0.9)

    # 排序取前 N，词典命中优先
    ordered = sorted(scored.items(), key=lambda kv: -kv[1])
    result = []
    seen_norm = set()
    for tag, score in ordered:
        norm = tag.lower()
        if norm in seen_norm:
            continue
        seen_norm.add(norm)
        result.append((tag, round(score, 2)))
        if len(result) >= MAX_TAGS:
            break
    return result


def suggest_title(content, limit=28):
    """从正文首句/首行生成标题候选。"""
    if not content:
        return ""
    for line in content.split("\n"):
        s = line.strip().lstrip("#").strip()
        if len(s) >= 6 and not NUM_RE.match(s):
            return s[:limit]
    return content.strip()[:limit]


if __name__ == "__main__":
    import sys
    txt = sys.stdin.read() if len(sys.argv) < 2 else open(sys.argv[1], encoding="utf-8").read()
    for t, s in auto_tag(txt):
        print(f"  {t}  {s}")
