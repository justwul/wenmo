"""分类管理：打标词表（lexicon）与正负词库（wordlist）共用一套。

两边的分类都从词表的 category 字段推导不出来——空分类会消失、改名要扫
全表、排序无处可存。所以单开 `category` 表存分类名与排序，词表只记名字。

scope:
  lex  → 打标词表 lexicon，词字段 word
  word → 正负词库 wordlist，词字段 text（唯一键是 text+kind）

未分类（UNCLASSIFIED）是个特殊分类：素材里手动打过的标签，词表里没有的
会自动落到这里，等人工整理。它永远排在最后。
"""

UNCLASSIFIED = "未分类"

# scope → (表名, 词字段)
SCOPES = {
    "lex": ("lexicon", "word"),
    "word": ("wordlist", "text"),
}


def _meta(scope):
    return SCOPES[scope]


def ensure_tables(conn):
    """把数据里已经出现过的分类补进 category 表（幂等，不动已有排序）。"""
    for scope, (table, _) in SCOPES.items():
        rows = conn.execute(
            f"SELECT DISTINCT category FROM {table} WHERE category<>''"
        ).fetchall()
        for r in rows:
            name = r[0]
            if not name:
                continue
            exists = conn.execute(
                "SELECT 1 FROM category WHERE scope=? AND name=?",
                (scope, name)).fetchone()
            if exists:
                continue
            nxt = conn.execute(
                "SELECT COALESCE(MAX(sort),0)+1 c FROM category WHERE scope=?",
                (scope,)).fetchone()[0]
            conn.execute(
                "INSERT OR IGNORE INTO category (scope,name,sort) VALUES (?,?,?)",
                (scope, name, nxt))
    conn.commit()


def list_cats(conn, scope):
    """按 sort 排好的分类名列表，未分类永远垫底。"""
    rows = conn.execute(
        "SELECT name FROM category WHERE scope=? ORDER BY sort, name",
        (scope,)).fetchall()
    names = [r[0] for r in rows if r[0] != UNCLASSIFIED]
    has_unc = conn.execute(
        "SELECT 1 FROM category WHERE scope=? AND name=?",
        (scope, UNCLASSIFIED)).fetchone()
    if has_unc:
        names.append(UNCLASSIFIED)
    return names


def bucket(conn, scope):
    """返回 [(分类名, [词行...]), ...]，按分类顺序，空分类也保留。"""
    table, field = _meta(scope)
    rows = conn.execute(
        f"SELECT * FROM {table} ORDER BY id").fetchall()
    grouped = {}
    for r in rows:
        grouped.setdefault(r["category"] or "其他", []).append(dict(r))
    out = []
    for name in list_cats(conn, scope):
        out.append((name, grouped.pop(name, [])))
    # 数据里有、category 表里还没有的（极端情况：外部直接改库）
    for name, items in grouped.items():
        out.append((name, items))
    return out


def add_cat(conn, scope, name, sort=None):
    name = (name or "").strip()
    if not name:
        raise ValueError("分类名不能为空")
    if name == UNCLASSIFIED:
        raise ValueError("「未分类」是系统分类，不能手动建")
    if conn.execute("SELECT 1 FROM category WHERE scope=? AND name=?",
                    (scope, name)).fetchone():
        raise ValueError(f"分类「{name}」已存在")
    if sort is None:
        sort = conn.execute(
            "SELECT COALESCE(MAX(sort),0)+1 c FROM category WHERE scope=?",
            (scope,)).fetchone()[0]
    conn.execute("INSERT INTO category (scope,name,sort) VALUES (?,?,?)",
                 (scope, name, int(sort)))
    conn.commit()
    return sort


def update_cat(conn, scope, name, new_name=None, sort=None):
    name = (name or "").strip()
    table, field = _meta(scope)
    row = conn.execute("SELECT * FROM category WHERE scope=? AND name=?",
                       (scope, name)).fetchone()
    if not row:
        raise ValueError(f"分类「{name}」不存在")
    if name == UNCLASSIFIED and new_name is not None:
        raise ValueError("「未分类」不能改名")

    if new_name is not None:
        new_name = new_name.strip()
        if not new_name:
            raise ValueError("分类名不能为空")
        if new_name != name:
            if conn.execute("SELECT 1 FROM category WHERE scope=? AND name=?",
                            (scope, new_name)).fetchone():
                raise ValueError(f"分类「{new_name}」已存在，用「合并」合并它们")
            conn.execute(
                f"UPDATE {table} SET category=? WHERE category=?",
                (new_name, name))
            conn.execute(
                "UPDATE category SET name=? WHERE scope=? AND name=?",
                (new_name, scope, name))
            name = new_name

    if sort is not None:
        conn.execute("UPDATE category SET sort=? WHERE scope=? AND name=?",
                     (int(sort), scope, name))
    conn.commit()
    return name


def merge_cat(conn, scope, src, dst):
    """把 src 里的词全部并到 dst，再删掉 src。重复的自动去重。"""
    src = (src or "").strip()
    dst = (dst or "").strip()
    if not src or not dst:
        raise ValueError("分类名不能为空")
    if src == dst:
        raise ValueError("源分类和目标分类不能是同一个")
    table, _ = _meta(scope)
    for n in (src, dst):
        if not conn.execute("SELECT 1 FROM category WHERE scope=? AND name=?",
                            (scope, n)).fetchone():
            raise ValueError(f"分类「{n}」不存在")

    if scope == "lex":
        moved = conn.execute(
            """INSERT OR IGNORE INTO lexicon
               (category, word, enabled, note, hit_count)
               SELECT ?, word, enabled, note, hit_count FROM lexicon
               WHERE category=?""", (dst, src)).rowcount
        conn.execute("DELETE FROM lexicon WHERE category=?", (src,))
    else:
        moved = conn.execute(
            """INSERT OR IGNORE INTO wordlist
               (text, kind, category, variants, note, enabled, hit_count)
               SELECT text, kind, ?, variants, note, enabled, hit_count
               FROM wordlist WHERE category=?""", (dst, src)).rowcount
        conn.execute("DELETE FROM wordlist WHERE category=?", (src,))

    conn.execute("DELETE FROM category WHERE scope=? AND name=?", (scope, src))
    conn.commit()
    return moved


def delete_cat(conn, scope, name):
    """删空分类。分类里还有词就拒绝——先合并或删词。"""
    name = (name or "").strip()
    table, _ = _meta(scope)
    if name == UNCLASSIFIED:
        raise ValueError("「未分类」不能删除")
    n = conn.execute(f"SELECT COUNT(*) c FROM {table} WHERE category=?",
                     (name,)).fetchone()[0]
    if n:
        raise ValueError(f"分类「{name}」下还有 {n} 个词，先合并到别的分类再删")
    conn.execute("DELETE FROM category WHERE scope=? AND name=?", (scope, name))
    conn.commit()


def sync_orphan_tags(conn, limit=500):
    """把素材里手动打过、但词表里没有的标签，收进「未分类」。

    用 tag.promoted 记住「已经收过一次」，所以你在词表里删掉它之后
    不会又被拉回来——删就是删。
    """
    if not conn.execute("SELECT 1 FROM category WHERE scope='lex' AND name=?",
                        (UNCLASSIFIED,)).fetchone():
        nxt = conn.execute(
            "SELECT COALESCE(MAX(sort),0)+1 c FROM category WHERE scope='lex'"
        ).fetchone()[0]
        conn.execute(
            "INSERT OR IGNORE INTO category (scope,name,sort) VALUES ('lex',?,?)",
            (UNCLASSIFIED, nxt))

    rows = conn.execute(
        """SELECT t.id, t.name FROM tag t
           WHERE t.promoted=0
             AND NOT EXISTS (SELECT 1 FROM lexicon l WHERE l.word=t.name)
           LIMIT ?""", (limit,)).fetchall()
    added = 0
    for r in rows:
        conn.execute(
            "INSERT OR IGNORE INTO lexicon (category, word) VALUES (?,?)",
            (UNCLASSIFIED, r["name"]))
        added += 1
    # 无论有没有插进去，都标记已处理，避免反复扫
    conn.execute(
        """UPDATE tag SET promoted=1 WHERE promoted=0 AND (
             EXISTS (SELECT 1 FROM lexicon l WHERE l.word=tag.name)
           )""")
    conn.commit()
    return added
