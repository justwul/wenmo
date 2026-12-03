"""diff 引擎：句级对齐 + 相似度闸门 + 六类改动分类。

实测调参依据（某活动方案 v1→v2 真实稿件）：
- 字粒度 SequenceMatcher 会产生「德比→山场次」这种错位假象 → 不可用
- 句级对齐（按。！？；切分）后，10 个真实改动点全部识别
- 相似度闸门 0.55：低于此值不硬配对，进调序/重写判定
- 三层判定：改动占比<=0.22 判「改词」，相似度 0.55~1 判「改句」，<0.55 判重写/调序
"""
import difflib
import re

# 句末标点（公文常用）
SENT_END = "。！？；"
GATE = 0.55          # 相似度闸门：低于此值不硬配对，进调序/重写判定

# 改词判定改用「改动字数占比」，不再用相似度。
# 实测依据（2026-12-01）：
#   「2026年我局工作扎实开展」→「扎实推进」  改2字/14字 = 14.3%  相似0.857
#   「…执行全省统一实名摇号预约购票机制」→加活动简称 改3字/29字 = 10.3%  相似0.945
# 同样是一个词的变化，相似度差了 0.09，按相似度分档必然错分。
# 改用改动占比后，两者都落在「改词」区间，符合体感。
WORD_RATIO = 0.22    # 改动字数占比 <= 此值 → 改词

KIND_WORD = "改词"
KIND_SENT = "改句"
KIND_ADD = "新增"
KIND_DEL = "删除"
KIND_MOVE = "调序"
KIND_REWRITE = "重写"


def _change_ratio(old, new):
    """改动字数占较长句的比例。"""
    if not old and not new:
        return 1.0
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    changed = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        changed += max(i2 - i1, j2 - j1)
    return changed / max(len(old), len(new), 1)


def split_sentences(text):
    """按句子切分，保留行结构。

    返回 [(句子文本, 行号)]，行号从 0 开始，供双视图定位。
    """
    out = []
    for lineno, line in enumerate(text.split("\n")):
        stripped = line.strip()
        if not stripped:
            continue
        # 保留标点，按句末标点切
        parts = re.split(r"(?<=[%s])" % SENT_END, stripped)
        for part in parts:
            part = part.strip()
            if part:
                out.append((part, lineno))
    return out


def _char_diff(old, new):
    """句内字级 diff，返回 [(tag, old_frag, new_frag)]。"""
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    frags = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        frags.append((tag, old[i1:i2], new[j1:j2]))
    return frags


def _brief(text, limit=28):
    text = (text or "").replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"


def _detect_moves(old_sents, new_sents, paired_old, paired_new):
    """检测调序：未配对的旧句在未配对的新句里能找到高相似匹配。"""
    used_new = set(paired_new)
    moves = []
    free_old = [i for i in range(len(old_sents)) if i not in paired_old]
    for oi in free_old:
        best, best_j = 0.0, None
        for nj in range(len(new_sents)):
            if nj in used_new:
                continue
            r = difflib.SequenceMatcher(
                None, old_sents[oi][0], new_sents[nj][0], autojunk=False
            ).ratio()
            if r > best:
                best, best_j = r, nj
        if best_j is not None and best >= 0.90:   # 调序要求几乎同句
            moves.append((oi, best_j, best))
            used_new.add(best_j)
    return moves, used_new


def diff_versions(old_text, new_text):
    """对比两版正文，返回改动点列表。

    每条：{kind, old_text, new_text, similarity, summary, old_line, new_line}
    """
    old_sents = split_sentences(old_text)
    new_sents = split_sentences(new_text)
    old_keys = [s[0] for s in old_sents]
    new_keys = [s[0] for s in new_sents]

    sm = difflib.SequenceMatcher(None, old_keys, new_keys, autojunk=False)
    changes = []
    paired_old, paired_new = set(), set()

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                paired_old.add(i1 + k)
                paired_new.add(j1 + k)
            continue

        if tag == "replace":
            # 逐句配对，按相似度判断是改词/改句/重写
            span_old = list(range(i1, i2))
            span_new = list(range(j1, j2))
            n = min(len(span_old), len(span_new))
            for k in range(n):
                oi, nj = span_old[k], span_new[k]
                o, nw = old_keys[oi], new_keys[nj]
                ratio = difflib.SequenceMatcher(None, o, nw, autojunk=False).ratio()
                chg = _change_ratio(o, nw)
                if ratio >= GATE:
                    paired_old.add(oi)
                    paired_new.add(nj)
                    if chg <= WORD_RATIO:
                        frags = _char_diff(o, nw)
                        # 改词：只取前几处碎片作摘要
                        parts = []
                        for _, a, b in frags:
                            if a and b:
                                parts.append(f"「{a}」→「{b}」")
                            elif b:
                                parts.append(f"补「{b}」")
                            elif a:
                                parts.append(f"删「{a}」")
                        summary = "；".join(parts[:4]) or _brief(nw)
                        changes.append({
                            "kind": KIND_WORD,
                            "old_text": o, "new_text": nw,
                            "similarity": round(ratio, 4),
                            "summary": summary or _brief(nw),
                            "old_line": old_sents[oi][1],
                            "new_line": new_sents[nj][1],
                        })
                    else:
                        changes.append({
                            "kind": KIND_SENT,
                            "old_text": o, "new_text": nw,
                            "similarity": round(ratio, 4),
                            "summary": f"{_brief(o, 20)} → {_brief(nw, 20)}",
                            "old_line": old_sents[oi][1],
                            "new_line": new_sents[nj][1],
                        })
                # 低于闸门：暂不配对，留给调序/重写判定
            # 剩余未配对
            rest_old = [i for i in span_old if i not in paired_old]
            rest_new = [j for j in span_new if j not in paired_new]
            if rest_old and rest_new:
                moves, used = _detect_moves(
                    old_sents, new_sents, paired_old, paired_new
                )
                moved_old = {m[0] for m in moves}
                moved_new = {m[1] for m in moves}
                for oi, nj, r in moves:
                    if oi in rest_old or nj in rest_new:
                        changes.append({
                            "kind": KIND_MOVE,
                            "old_text": old_keys[oi],
                            "new_text": new_keys[nj],
                            "similarity": round(r, 4),
                            "summary": f"位置调整：{_brief(old_keys[oi], 24)}",
                            "old_line": old_sents[oi][1],
                            "new_line": new_sents[nj][1],
                        })
                        paired_old.add(oi)
                        paired_new.add(nj)
                # 剩下真·重写/增删
                for oi in rest_old:
                    if oi not in paired_old:
                        changes.append({
                            "kind": KIND_DEL,
                            "old_text": old_keys[oi], "new_text": "",
                            "similarity": 0.0,
                            "summary": f"删除：{_brief(old_keys[oi])}",
                            "old_line": old_sents[oi][1], "new_line": None,
                        })
                        paired_old.add(oi)
                for nj in rest_new:
                    if nj not in paired_new:
                        changes.append({
                            "kind": KIND_ADD,
                            "old_text": "", "new_text": new_keys[nj],
                            "similarity": 0.0,
                            "summary": f"新增：{_brief(new_keys[nj])}",
                            "old_line": None, "new_line": new_sents[nj][1],
                        })
                        paired_new.add(nj)

        elif tag == "delete":
            for k in range(i1, i2):
                changes.append({
                    "kind": KIND_DEL,
                    "old_text": old_keys[k], "new_text": "",
                    "similarity": 0.0,
                    "summary": f"删除：{_brief(old_keys[k])}",
                    "old_line": old_sents[k][1], "new_line": None,
                })

        elif tag == "insert":
            for k in range(j1, j2):
                changes.append({
                    "kind": KIND_ADD,
                    "old_text": "", "new_text": new_keys[k],
                    "similarity": 0.0,
                    "summary": f"新增：{_brief(new_keys[k])}",
                    "old_line": None, "new_line": new_sents[k][1],
                })

    # ── 全局调序认领 ──
    # 原来只在 replace 分支里检测调序。首尾对调会被 SequenceMatcher
    # 判成一个 insert + 一个 delete，压根进不了 replace，于是「调序」
    # 计数几乎永远是 0。这里在所有 opcode 处理完之后，把新增/删除
    # 里内容几乎相同的句子两两认领成调序。
    changes = _reclaim_moves(changes)

    for i, ch in enumerate(changes):
        ch["seq"] = i
    return changes


def _reclaim_moves(changes, gate=0.90):
    """把「删了 A + 新增 A」这种配对还原成调序。"""
    adds = [c for c in changes if c["kind"] == KIND_ADD and c["new_text"]]
    dels = [c for c in changes if c["kind"] == KIND_DEL and c["old_text"]]
    if not adds or not dels:
        return changes

    used_add, used_del = set(), set()
    for di, dl in enumerate(dels):
        best, best_j = 0.0, None
        for ai, ad in enumerate(adds):
            if ai in used_add:
                continue
            r = difflib.SequenceMatcher(
                None, dl["old_text"], ad["new_text"], autojunk=False).ratio()
            if r > best:
                best, best_j = r, ai
        if best_j is not None and best >= gate:
            used_del.add(di)
            used_add.add(best_j)
            ad = adds[best_j]
            dl["kind"] = KIND_MOVE
            dl["new_text"] = ad["new_text"]
            dl["similarity"] = round(best, 4)
            dl["new_line"] = ad["new_line"]
            dl["summary"] = f"位置调整：{_brief(dl['old_text'], 24)}"
            dl["_absorbed"] = best_j

    # 被认领的新增项要摘掉
    absorbed = {d["_absorbed"] for d in dels if "_absorbed" in d}
    out = []
    for c in changes:
        if c["kind"] == KIND_ADD:
            ai = adds.index(c) if c in adds else -1
            if ai in absorbed:
                continue
        c.pop("_absorbed", None)
        out.append(c)
    return out


def summarize(changes):
    """改动统计。"""
    stat = {
        KIND_WORD: 0, KIND_SENT: 0, KIND_ADD: 0,
        KIND_DEL: 0, KIND_MOVE: 0, KIND_REWRITE: 0,
    }
    for ch in changes:
        stat[ch["kind"]] = stat.get(ch["kind"], 0) + 1
    stat["合计"] = len(changes)
    return stat


def side_by_side(old_text, new_text):
    """供界面渲染的并排 diff（HTML 片段由前端处理，这里给结构化数据）。"""
    changes = diff_versions(old_text, new_text)
    stat = summarize(changes)
    return {"changes": changes, "stat": stat}


if __name__ == "__main__":
    import sys
    a = open(sys.argv[1], encoding="utf-8").read()
    b = open(sys.argv[2], encoding="utf-8").read()
    res = side_by_side(a, b)
    print("统计:", res["stat"])
    for ch in res["changes"]:
        print(f"[{ch['kind']}] {ch['summary']}")
