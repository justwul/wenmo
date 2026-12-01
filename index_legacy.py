"""旧稿索引器：扫描 2.文稿拟写 / 3.文件办理，建只读索引 + 候选版本链。

铁律：原文件一个字节都不动。只做 read。

命名规约（从 810 个真实文件归纳）：
1. 核改稿vN.txt / 初稿xxx（20261126v3）.txt      → version_hint = N
2. 【1117-1637】标题.docx                         → file_date/file_time
3. 【原稿】【核】【定稿】【以此为准】【中台协改】  → kind 标记
"""
import os
import re
import datetime

import db
import extract

import paths

def _root():
    """旧稿根目录由 <数据目录>/config.json 的 legacy_root 决定，没配就返回空。"""
    return paths.legacy_root()
SCAN_DIRS = ["2.文稿拟写", "3.文件办理"]

# 项目目录：YYYYMMDD + 主题
PROJ_RE = re.compile(r"^(\d{8})[_\-\s]*(.+)$")

# 版本号：v1 v12 V3 (v2) （20261126v3）
VER_RE = re.compile(r"[（(]?[vV](\d{1,3})[）)]?")

# 时间戳：【1117-1637】【1127-0950】【1130-1524】
TS_RE = re.compile(r"【(\d{3,4})-(\d{3,4})】")

# 语义标记
KIND_MARKERS = [
    ("final", ["定稿", "以此为准", "已定", "签发"]),
    ("draft", ["原稿", "初稿", "草稿", "待核"]),
    ("revised", ["核", "核改", "改", "修改"]),
    ("material", ["素材", "参考资料", "参阅", "build_input", "构建输入"]),
]


def classify(filename):
    """判定文件角色。"""
    name = os.path.splitext(filename)[0]
    for kind, words in KIND_MARKERS:
        for w in words:
            if w in name:
                return kind
    return "other"


def parse_version(filename):
    stem = os.path.splitext(filename)[0]
    hits = [int(m.group(1)) for m in VER_RE.finditer(stem)]
    return max(hits) if hits else None


def parse_ts(filename):
    """解析【MMDD-HHMM】→ (YYYY?, MM, DD, HHMM)。年份由外层目录补。"""
    m = TS_RE.search(filename)
    if not m:
        return None, None
    a, b = m.group(1), m.group(2)
    if len(a) == 4 and len(b) == 4:
        mm, dd = int(a[:2]), int(a[2:])
        hh, mi = int(b[:2]), int(b[2:])
        if 1 <= mm <= 12 and 1 <= dd <= 31 and 0 <= hh <= 23 and 0 <= mi <= 59:
            return f"{mm:02d}{dd:02d}", f"{hh:02d}{mi:02d}"
    return None, None


def iter_files():
    """遍历两个根目录，产出 (abs_path, rel_path, project_dir, year, month)。"""
    base_root = _root()
    if not base_root or not os.path.isdir(base_root):
        return
    for sub in SCAN_DIRS:
        base = os.path.join(base_root, sub)
        if not os.path.isdir(base):
            continue
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d != "备份"]
            for fn in files:
                if fn.startswith("._") or fn == ".DS_Store":
                    continue
                ap = os.path.join(root, fn)
                if not os.path.isfile(ap):
                    continue
                rel = os.path.relpath(ap, base_root)
                parts = rel.split(os.sep)
                year = month = ""
                for p in parts[:4]:
                    if re.fullmatch(r"20\d{2}", p):
                        year = p
                    elif re.fullmatch(r"(0[1-9]|1[0-2])", p):
                        month = p
                yield ap, rel, root, year, month


def index_all(force=False, verbose=True):
    conn = db.init_db()
    if force:
        conn.execute("DELETE FROM legacy_file")
        conn.execute("DELETE FROM legacy_fts")
        conn.commit()

    known = {
        r["abs_path"]
        for r in conn.execute("SELECT abs_path FROM legacy_file")
    }

    total = new = skipped = failed = 0
    checked = 0
    for ap, rel, proj_dir, year, month in iter_files():
        total += 1
        if ap in known:
            skipped += 1
            continue
        if extract.is_skippable(ap):
            continue

        checked += 1
        fn = os.path.basename(ap)
        ext = os.path.splitext(fn)[1].lower()
        st = os.stat(ap)
        dd, tm = parse_ts(fn)

        text, method = extract.extract_text(ap)
        ok = 1 if text else 0
        if not ok:
            failed += 1

        conn.execute(
            """INSERT OR REPLACE INTO legacy_file
               (abs_path, rel_path, project_dir, filename, ext, size, mtime,
                kind, version_hint, file_date, file_time, text_ok, indexed_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ap, rel, proj_dir, fn, ext, st.st_size,
             datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
             classify(fn), parse_version(fn), dd, tm, ok,
             datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        if ok:
            conn.execute(
                "INSERT INTO legacy_fts (body, abs_path, project_dir) VALUES (?,?,?)",
                (tokenize(text), ap, proj_dir),
            )
            new += 1
        if verbose and checked % 50 == 0:
            print(f"  已索引 {checked} 个（新增 {new}）…")
        if checked % 20 == 0:
            conn.commit()

    conn.commit()
    if verbose:
        print(f"\n总计 {total} 个文件，已存在 {skipped}，新索引 {new}，提取失败 {failed}")
    return {"total": total, "new": new, "failed": failed, "skipped": skipped}


def tokenize(text):
    """jieba 分词 + 中英混排补充。

    FTS5 的 unicode61 会把「AB12」当一个 token，中文分词后接不上，
    所以额外把字母数字串单独再切一遍补进去。
    """
    import jieba
    parts = list(jieba.cut_for_search(text))
    # 补抽字母数字串（U16 / WTA250 / AB12）
    for m in re.finditer(r"[A-Za-z]+[\d]*|\d+[A-Za-z]+", text):
        parts.append(m.group(0))
    return " ".join(p for p in parts if p.strip())


def group_projects():
    """把旧稿按项目目录聚合成候选版本链。"""
    conn = db.init_db()
    rows = conn.execute(
        """SELECT * FROM legacy_file
           WHERE text_ok=1
           ORDER BY project_dir, version_hint, file_time, filename"""
    ).fetchall()

    by_proj = {}
    for r in rows:
        by_proj.setdefault(r["project_dir"], []).append(dict(r))

    projects = []
    for pdir, files in by_proj.items():
        real = [f for f in files if f["kind"] in ("draft", "revised", "final", "other")]
        if not real:
            continue
        base = os.path.basename(pdir)
        m = PROJ_RE.match(base)
        doc_date = m.group(1) if m else ""
        name = m.group(2) if m else base

        ordered = order_chain(real)
        projects.append({
            "dir": pdir,
            "doc_date": doc_date,
            "name": name,
            "files": ordered,
            "count": len(ordered),
        })
    projects.sort(key=lambda p: p["doc_date"], reverse=True)
    return projects


def order_chain(files):
    """在一个项目目录内排出候选版本顺序。

    排序依据优先级：
    1. version_hint（v1..vN）—— 有版本号的最可靠
    2. file_time（【1117-1637】）—— 其次按时间戳
    3. mtime —— 最后兜底
    """
    def key(f):
        vh = f["version_hint"]
        ft = f["file_time"] or ""
        return (
            0 if vh is not None else 1,
            vh if vh is not None else 0,
            ft,
            f["mtime"] or "",
        )

    ordered = sorted(files, key=key)
    for i, f in enumerate(ordered):
        f["chain_pos"] = i + 1
    return ordered


def search(q, limit=30):
    """全文检索旧稿。"""
    conn = db.init_db()
    toks = tokenize(q)
    try:
        rows = conn.execute(
            """SELECT lf.abs_path, lf.rel_path, lf.filename, lf.project_dir,
                      lf.kind, lf.version_hint, lf.file_time,
                      snippet(legacy_fts, 0, '[', ']', '…', 18) AS snip
               FROM legacy_fts f
               JOIN legacy_file lf ON lf.abs_path = f.abs_path
               WHERE legacy_fts MATCH ?
               ORDER BY rank
               LIMIT ?""",
            (" OR ".join(toks.split()), limit),
        ).fetchall()
    except Exception:
        # MATCH 语法出错时退回 LIKE
        rows = conn.execute(
            """SELECT abs_path, rel_path, filename, project_dir, kind,
                      version_hint, file_time, '' AS snip
               FROM legacy_file WHERE filename LIKE ? LIMIT ?""",
            (f"%{q}%", limit),
        ).fetchall()
    return [dict(r) for r in rows]


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "search":
        for r in search(" ".join(sys.argv[2:])):
            print(f"[{r['kind']}] {r['filename']}")
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "projects":
        ps = group_projects()
        print(f"项目 {len(ps)} 个\n")
        for p in ps[:6]:
            print(f"{p['doc_date']} {p['name']}  ({p['count']} 个文件)")
            for f in p["files"]:
                print(f"   {f['chain_pos']}. [{f['kind']:8s}] v{f['version_hint'] or '-'} {f['filename'][:52]}")
            print()
        sys.exit(0)
    index_all(force="--force" in sys.argv)
