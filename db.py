"""数据库层：schema 定义、连接管理、FTS5 中文索引。

设计要点：
- 7 张业务表 + 1 张 FTS5 虚表 + 1 张口径冲突表
- 旧稿只读索引：legacy_file 表只记路径与元数据，绝不写入原文件
- 版本树：doc.parent_version_id 支持「主稿 → 派生稿」分支
"""
import os
import sqlite3
import threading

import paths

BASE = paths.APP_DIR
DB_PATH = paths.DB_PATH

_local = threading.local()

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- ============ 项目：对应 2.文稿拟写/YYYY/MM/YYYYMMDD主题 ============
CREATE TABLE IF NOT EXISTS project (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,              -- 主题
    doc_date    TEXT,                       -- YYYYMMDD
    source      TEXT NOT NULL DEFAULT 'new',-- new | legacy
    origin_path TEXT,                       -- 旧稿目录绝对路径
    note        TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(name, doc_date, origin_path)
);

-- ============ 稿：一个项目下可有多稿（主稿 + 派生稿） ============
CREATE TABLE IF NOT EXISTS doc (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id        INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    title             TEXT NOT NULL,
    doc_type          TEXT,                 -- 报告/讲话稿/复函/汇报稿/请示/总结...
    is_main           INTEGER NOT NULL DEFAULT 1,
    parent_doc_id     INTEGER REFERENCES doc(id) ON DELETE SET NULL,
    parent_version_id INTEGER,              -- 派生自哪一版（建表后补外键约束）
    created_at        TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_doc_project ON doc(project_id);

-- ============ 版本：v1..vN ============
CREATE TABLE IF NOT EXISTS version (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id      INTEGER NOT NULL REFERENCES doc(id) ON DELETE CASCADE,
    n           INTEGER NOT NULL,           -- 版本号 1..N
    body        TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT 'manual',  -- ai|manual|leader|import
    char_count  INTEGER NOT NULL DEFAULT 0,
    note        TEXT,                       -- 这轮改了什么（人工标注）
    origin_file TEXT,                       -- 旧稿导入时的来源文件名
    fmt         TEXT NOT NULL DEFAULT 'md', -- md | text（text = 早期纯文本存量）
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(doc_id, n)
);
CREATE INDEX IF NOT EXISTS idx_ver_doc ON version(doc_id, n);

-- ============ 素材条目：一条一个事实 ============
CREATE TABLE IF NOT EXISTS material (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id    INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    section       TEXT,                     -- 所属小节标题
    content       TEXT NOT NULL,            -- 条目正文
    source_file   TEXT,                     -- 来源文件绝对路径
    source_line   INTEGER,                  -- 原文行号（双视图定位）
    seq           INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_mat_project ON material(project_id);

-- 素材 ↔ 版本 引用关系
CREATE TABLE IF NOT EXISTS material_link (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    material_id INTEGER NOT NULL REFERENCES material(id) ON DELETE CASCADE,
    version_id  INTEGER NOT NULL REFERENCES version(id) ON DELETE CASCADE,
    note        TEXT,
    UNIQUE(material_id, version_id)
);

-- ============ 通用素材：与项目解耦，跨项目复用 ============
-- 与项目素材（material）的区别：这份是长期资产库，靠标签组织与检索，
-- 一条素材可以带多标签，也可以随时挂进某个项目。
CREATE TABLE IF NOT EXISTS snippet (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL DEFAULT '',
    content     TEXT NOT NULL,
    source_url  TEXT,                       -- 网页获取时的原始地址
    source_site TEXT,                       -- 站点名（gz.gov.cn 等）
    source_title TEXT,                      -- 网页原标题
    author      TEXT,                       -- 发文单位/作者
    published   TEXT,                       -- 网页发布时间
    kind        TEXT NOT NULL DEFAULT 'note',   -- note|web|file|manual
    note        TEXT,
    starred     INTEGER NOT NULL DEFAULT 0,
    used_count  INTEGER NOT NULL DEFAULT 0, -- 被引用进稿件的次数
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_snip_kind ON snippet(kind, starred);

-- 标签：单一词表，素材与项目共用
CREATE TABLE IF NOT EXISTS tag (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE,
    color      TEXT,                        -- 可选自定义色
    auto       INTEGER NOT NULL DEFAULT 0,  -- 1 = 自动打标产生
    use_count  INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 素材 ↔ 标签（多对多）
CREATE TABLE IF NOT EXISTS snippet_tag (
    snippet_id INTEGER NOT NULL REFERENCES snippet(id) ON DELETE CASCADE,
    tag_id     INTEGER NOT NULL REFERENCES tag(id) ON DELETE CASCADE,
    confidence REAL,                        -- 自动打标时记分值
    PRIMARY KEY (snippet_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_st_tag ON snippet_tag(tag_id);

-- 通用素材正文 FTS
CREATE VIRTUAL TABLE IF NOT EXISTS snippet_fts USING fts5(
    body,
    snippet_id UNINDEXED,
    tokenize='unicode61'
);

-- 标签词表：自动打标用的业务词典，可视化管理
-- 与 tag 表的分工：lexicon 是「打标规则」，tag 是「已打出的标签实例」
CREATE TABLE IF NOT EXISTS lexicon (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    category   TEXT NOT NULL,               -- 业务|活动|主体|领导|文种|场景|自定义
    word       TEXT NOT NULL,
    enabled    INTEGER NOT NULL DEFAULT 1,
    builtin    INTEGER NOT NULL DEFAULT 0,  -- 1 = 内置词（可停用可删，删了不再自愈）
    hit_count  INTEGER NOT NULL DEFAULT 0,  -- 命中次数，用来发现死词
    note       TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(category, word)
);
CREATE INDEX IF NOT EXISTS idx_lex_cat ON lexicon(category, enabled);

-- 网页获取记录：留痕，便于回查与去重
CREATE TABLE IF NOT EXISTS webfetch_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    query       TEXT,
    url         TEXT,
    title       TEXT,
    site        TEXT,
    authority   INTEGER,
    score       REAL,
    content_len INTEGER,
    ok          INTEGER NOT NULL DEFAULT 1,
    err         TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);


-- ============ 草稿：正在编辑、尚未定版的文字 ============
-- 与 version 的分工：version 是「有意义的节点」（用户主动保存），
-- draft 是「此刻正在打的字」（自动保存，刷新/断电不丢）。
-- 每稿一份草稿，覆盖式写入；保存为正式版本后清空。
CREATE TABLE IF NOT EXISTS draft (
    doc_id     INTEGER PRIMARY KEY REFERENCES doc(id) ON DELETE CASCADE,
    base_ver   INTEGER,            -- 基于哪一版改的（version.n）
    body       TEXT NOT NULL DEFAULT '',
    dirty      INTEGER NOT NULL DEFAULT 0,  -- 1 = 与 base 版内容不同
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ============ 改动点：两版 diff 结果 ============
CREATE TABLE IF NOT EXISTS change (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id      INTEGER NOT NULL REFERENCES version(id) ON DELETE CASCADE,
    from_version_id INTEGER REFERENCES version(id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL DEFAULT 0,
    kind            TEXT NOT NULL,          -- 改词|改句|新增|删除|调序|重写
    old_text        TEXT,
    new_text        TEXT,
    similarity      REAL,
    summary         TEXT
);
CREATE INDEX IF NOT EXISTS idx_chg_ver ON change(version_id);

-- ============ 口径冲突：同一指标多个数值 ============
CREATE TABLE IF NOT EXISTS conflict (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id    INTEGER NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    signature     TEXT NOT NULL,            -- 指标签名（数字已剥离）
    values_json   TEXT NOT NULL,            -- ["21.31亿元","6.94亿元"]
    material_ids  TEXT NOT NULL,            -- 涉及条目 id，逗号分隔
    status        TEXT NOT NULL DEFAULT 'open',  -- open | settled
    chosen        TEXT,                     -- 定夺后采用的数值
    UNIQUE(project_id, signature)
);
CREATE INDEX IF NOT EXISTS idx_cf_project ON conflict(project_id, status);


-- ============ 分类表：给词表与正负词库各自维护分类名与排序 ============
-- scope: lex 打标词表 / word 正负词库
-- 之所以单开一张表：分类要能排序、能建空分类、能改名，光靠词表里的
-- category 字段推导做不到（空分类会消失，改名要扫全表）。
CREATE TABLE IF NOT EXISTS category (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    scope      TEXT NOT NULL DEFAULT 'lex',
    name       TEXT NOT NULL,
    sort       INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(scope, name)
);
CREATE INDEX IF NOT EXISTS idx_cat_scope ON category(scope, sort);


-- ============ 正负词库：审校用词表 ============
-- kind: pos 正词（基准写法，出现变体即告警） / neg 负词（出现即高亮）
-- category: 政治术语 / 单位名称 / 领导姓名 / 活动名称 / 禁用表述
-- variants: 常见错误写法，JSON 数组。正词用它判「多字缺字错字」；
--           neg 词也用它收录同义表述（如某人名带职务的写法）
CREATE TABLE IF NOT EXISTS wordlist (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    text       TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'pos',
    category   TEXT NOT NULL DEFAULT '其他',
    variants   TEXT DEFAULT '[]',
    note       TEXT,
    enabled    INTEGER NOT NULL DEFAULT 1,
    builtin    INTEGER NOT NULL DEFAULT 0,
    hit_count  INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(text, kind)
);
CREATE INDEX IF NOT EXISTS idx_wl_kind ON wordlist(kind, enabled);

-- ============ 旧稿只读索引（原文件不动） ============
CREATE TABLE IF NOT EXISTS legacy_file (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    abs_path     TEXT NOT NULL UNIQUE,
    rel_path     TEXT NOT NULL,
    project_dir  TEXT,                      -- 所属项目目录
    filename     TEXT NOT NULL,
    ext          TEXT,
    size         INTEGER,
    mtime        TEXT,
    kind         TEXT,                      -- material|draft|final|other
    version_hint INTEGER,                   -- 从文件名解析出的版本号
    file_date    TEXT,                      -- 文件名日期 YYYYMMDD
    file_time    TEXT,                      -- 【MMDD-HHMM】里的时间
    text_ok      INTEGER DEFAULT 0,         -- 是否成功提取正文
    indexed_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_legacy_proj ON legacy_file(project_dir);

-- 旧稿正文 FTS（分词后存入）
CREATE VIRTUAL TABLE IF NOT EXISTS legacy_fts USING fts5(
    body,
    abs_path UNINDEXED,
    project_dir UNINDEXED,
    tokenize='unicode61'
);

-- 新稿全文 FTS
CREATE VIRTUAL TABLE IF NOT EXISTS version_fts USING fts5(
    body,
    version_id UNINDEXED,
    doc_id UNINDEXED,
    tokenize='unicode61'
);
"""


def get_conn():
    """每线程一个连接。"""
    conn = getattr(_local, "conn", None)
    if conn is None:
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
    return conn


# 增量迁移：老库可能缺后来加的列，启动时自动补齐。
# 之所以需要：直接用旧备份覆盖数据库后，schema 是旧的，
# 代码却按新列查询，会报 no such column（2026-12-01 踩到）。
MIGRATIONS = [
    ("version", "fmt", "TEXT NOT NULL DEFAULT 'md'"),
    ("lexicon", "hit_count", "INTEGER NOT NULL DEFAULT 0"),
    ("lexicon", "builtin", "INTEGER NOT NULL DEFAULT 0"),
    ("lexicon", "note", "TEXT"),
    ("snippet", "used_count", "INTEGER NOT NULL DEFAULT 0"),
    ("tag", "promoted", "INTEGER NOT NULL DEFAULT 0"),
]


# 术语统一（一次性）：早期版本把活动类词条归在「赛事」下，现在统一叫「活动」。
# 放在建表之后跑，已迁移过的库不受影响。
TERM_MIGRATIONS = [
    ("lexicon", "category", "赛事", "活动"),
    ("category", "name", "赛事", "活动"),
    ("wordlist", "category", "赛事名称", "活动名称"),
    ("category", "name", "赛事名称", "活动名称"),
]


def _migrate_terms(conn):
    fixed = []
    for table, col, old, new in TERM_MIGRATIONS:
        try:
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            if not cols or col not in cols:
                continue
            n = conn.execute(
                f"UPDATE {table} SET {col}=? WHERE {col}=?", (new, old)).rowcount
            if n:
                fixed.append(f"{table}.{col}: {old}→{new} ×{n}")
        except sqlite3.Error:
            pass
    if fixed:
        conn.commit()
    return fixed


def _migrate(conn):
    fixed = []
    for table, col, decl in MIGRATIONS:
        try:
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        except sqlite3.Error:
            continue
        if not cols or col in cols:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            fixed.append(f"{table}.{col}")
        except sqlite3.Error:
            pass
    if fixed:
        conn.commit()
    return fixed


def init_db():
    conn = get_conn()
    conn.executescript(SCHEMA)
    conn.commit()
    fixed = _migrate(conn)
    if fixed:
        print("已补列:", ", ".join(fixed))
    terms = _migrate_terms(conn)
    if terms:
        print("已统一术语:", ", ".join(terms))
    return conn


def close_conn():
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None
