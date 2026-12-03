"""AI Agent：把写作台的数据和工具交给大模型。

一次对话可能就是「找几篇旧稿 → 读素材 → 起草 → 存成新版本」这样一串动作，
所以这里是一个工具调用循环：

    用户说话 → 模型决定调工具 → 本地执行 → 结果喂回去 → 再决定 → 出答案

工具全部是**本台自己的数据**（项目、稿件、版本、素材、词表）加上联网取正文。
写操作（新建版本、存素材、加词）都会真实落库，所以工具说明里写清了副作用。

模型走 DeepSeek 的 OpenAI 兼容接口，配置见 <数据目录>/config.json 的 ai 段。
"""
import json
import os
import re
import urllib.error
import urllib.request

import catman
import db
import index_legacy
import paths
import tagger
import webfetch
import wordcheck

# 内置提供商。都是 OpenAI 兼容的 chat/completions 协议，换的只是
# base_url、Key 和模型名。base_url 填到 /v1 这一级，代码里拼 /chat/completions。
PROVIDERS = [
    {
        "id": "deepseek", "name": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "key_url": "https://platform.deepseek.com/api_keys",
        "key_hint": "platform.deepseek.com/api_keys",
        "models": ["deepseek-flash", "deepseek-v4-pro"],
        "note": "官方，便宜，工具调用稳。默认。",
        "tool_ok": True,
    },
    {
        "id": "moonshot", "name": "月之暗面 Kimi",
        "base_url": "https://api.moonshot.cn/v1",
        "key_url": "https://platform.moonshot.cn/console/api-keys",
        "key_hint": "platform.moonshot.cn → API Keys",
        "models": ["kimi-k2-0905-preview", "kimi-latest", "moonshot-v1-128k"],
        "note": "长文能力强，中文公文语感不错。",
        "tool_ok": True,
    },
    {
        "id": "zhipu", "name": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "key_url": "https://bigmodel.cn/usercenter/proj-mgmt/apikeys",
        "key_hint": "bigmodel.cn → 用户中心 → API Keys",
        "models": ["glm-4.6", "glm-4-plus", "glm-4-air", "glm-4-flash"],
        "note": "glm-4-flash 免费额度大，glm-4-air 性价比高。",
        "tool_ok": True,
    },
    {
        "id": "qwen", "name": "阿里通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "key_url": "https://bailian.console.aliyun.com/",
        "key_hint": "百炼控制台 → API-KEY",
        "models": ["qwen-max", "qwen-plus", "qwen-turbo"],
        "note": "走百炼兼容模式，需先开通百炼。",
        "tool_ok": True,
    },
    {
        "id": "volc", "name": "火山方舟 豆包",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "key_url": "https://console.volcengine.com/ark",
        "key_hint": "方舟控制台 → API Key 管理",
        "models": ["doubao-seed-1-6", "doubao-pro-32k", "doubao-pro-128k"],
        "note": "模型名可能带接入点 ID，以控制台为准。",
        "tool_ok": True,
    },
    {
        "id": "qianfan", "name": "百度文心",
        "base_url": "https://qianfan.baidubce.com/v2",
        "key_url": "https://console.bce.baidu.com/qianfan/overview",
        "key_hint": "千帆控制台 → 安全认证 → API Key",
        "models": ["ernie-4.5-turbo-128k", "ernie-4.0-8k", "ernie-speed-128k"],
        "note": "Key 形如 bce-v3/ALTAK-…，不是 sk- 开头。",
        "tool_ok": True,
    },
    {
        "id": "openai", "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "key_url": "https://platform.openai.com/api-keys",
        "key_hint": "platform.openai.com → API keys",
        "models": ["gpt-4o", "gpt-4o-mini", "gpt-4.1"],
        "note": "需海外网络。",
        "tool_ok": True,
    },
    {
        "id": "custom", "name": "自定义 / 自建代理",
        "base_url": "",
        "key_url": "",
        "key_hint": "填自己的 OpenAI 兼容地址",
        "models": [],
        "note": "任何 OpenAI 兼容的 chat/completions 服务都能接，"
                "如中转站、vLLM、Ollama、单位内网模型。",
        "tool_ok": True,
    },
]

PROVIDER_MAP = {p["id"]: p for p in PROVIDERS}
DEFAULT_PROVIDER = "deepseek"
DEFAULT_MODEL = "deepseek-flash"
ENDPOINT = "https://api.deepseek.com/chat/completions"
THINKING = [
    {"id": "disabled", "name": "不思考", "hint": "响应快，适合改词、查数据"},
    {"id": "enabled", "name": "思考", "hint": "起草长篇、梳理结构时更稳"},
]


class AgentError(Exception):
    pass


# ---------------------------------------------------------------- 配置

def config():
    ai = paths.setting("ai") or {}
    if not isinstance(ai, dict):
        ai = {}
    pid = ai.get("provider") or DEFAULT_PROVIDER
    prov = PROVIDER_MAP.get(pid) or PROVIDER_MAP[DEFAULT_PROVIDER]
    models = (prov["models"]
              or [m for m in (ai.get("custom_models") or []) if m]
              or [DEFAULT_MODEL])
    return {
        "provider": pid,
        "provider_name": (ai.get("custom_name") or prov["name"])
                          if pid == "custom" else prov["name"],
        "model": ai.get("model") or models[0],
        # base_url：自定义提供商必须自己填；内置的用表里的，也允许覆盖
        "base_url": (ai.get("base_url") or prov["base_url"]).rstrip("/"),
        "temperature": float(ai.get("temperature", 0.7) or 0),
        "thinking": ai.get("thinking") or "disabled",
        "reasoning": ai.get("reasoning") or "high",
        "max_rounds": int(ai.get("max_rounds", 12) or 12),
        "custom_name": ai.get("custom_name") or "",
    }


def endpoint(cfg):
    """把 base_url 拼成 chat/completions 地址。"""
    b = (cfg.get("base_url") or "").rstrip("/")
    if not b:
        b = "https://api.deepseek.com"
    if b.endswith("/chat/completions"):
        return b
    return b + "/chat/completions"


def save_config(patch):
    """写回 config.json 的 ai 段（保留其它字段）。"""
    import copy
    cfg = copy.deepcopy(paths.config() or {})
    if not isinstance(cfg, dict):
        cfg = {}
    ai = cfg.get("ai")
    if not isinstance(ai, dict):
        ai = {}

    old_prov = ai.get("provider") or DEFAULT_PROVIDER
    new_prov = patch.get("provider") or old_prov

    # 换了一家：旧的 key、地址、模型名都不再适用，先清干净再写新的
    if new_prov != old_prov:
        for k in ("key", "base_url", "custom_name", "custom_models", "model"):
            ai.pop(k, None)
    # 切回内置提供商时，自定义地址与模型列表也一并清掉
    if new_prov != "custom" and "base_url" not in patch:
        ai.pop("base_url", None)
        ai.pop("custom_models", None)
        ai.pop("custom_name", None)

    for k in ("provider", "model", "temperature", "thinking", "reasoning",
              "max_rounds", "key", "base_url", "custom_name", "custom_models"):
        if k not in patch:
            continue
        v = patch[k]
        if k == "key" and not v:
            ai.pop("key", None)
            continue
        if k in ("base_url", "custom_name") and not v:
            ai.pop(k, None)
            continue
        ai[k] = v

    cfg["ai"] = ai
    os.makedirs(paths.DATA_DIR, exist_ok=True)
    tmp = paths.CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, paths.CONFIG_PATH)
    paths.clear_cache()
    return config()


def get_key():
    """AI Key。

    config.json 的 ai.key 是给**当前这家提供商**用的，优先。
    没有的话，只有选的是 DeepSeek 才去借外部 ai.json 里那份——
    那是 DeepSeek 的 key，拿去打 Kimi 或智谱的接口只会 401。
    """
    ai = paths.setting("ai") or {}
    if isinstance(ai, dict) and (ai.get("key") or "").strip():
        return ai["key"].strip()
    if config()["provider"] == "deepseek":
        return webfetch.get_key()
    return ""


def status():
    k = get_key()
    cfg = config()
    prov = PROVIDER_MAP.get(cfg["provider"]) or PROVIDER_MAP[DEFAULT_PROVIDER]
    ai = paths.setting("ai") or {}
    custom_models = ai.get("custom_models") or []
    if isinstance(custom_models, str):
        custom_models = [x.strip() for x in custom_models.replace("，", ",").split(",")
                         if x.strip()]
    models = prov["models"] or custom_models or [cfg["model"]]
    return {
        "configured": bool(k),
        "key_tail": ("…" + k[-4:]) if len(k) >= 4 else "",
        "provider": cfg["provider"],
        "provider_name": cfg["provider_name"],
        "providers": PROVIDERS,
        "key_url": prov["key_url"],
        "key_hint": prov["key_hint"],
        "note": prov["note"],
        "base_url": cfg["base_url"],
        "custom_name": cfg["custom_name"],
        "custom_models": custom_models,
        "model": cfg["model"],
        "models": [{"id": m, "name": m} for m in models],
        "thinking": cfg["thinking"],
        "thinking_options": THINKING,
        "max_rounds": cfg["max_rounds"],
        "temperature": cfg["temperature"],
        "endpoint": endpoint(cfg),
    }


# ---------------------------------------------------------------- 工具

def _conn():
    return db.get_conn()


def tool_list_projects():
    rows = _conn().execute(
        "SELECT p.id, p.name, p.source, p.doc_date,"
        " (SELECT COUNT(*) FROM doc d WHERE d.project_id=p.id) AS docs,"
        " (SELECT COUNT(*) FROM version v JOIN doc d2 ON d2.id=v.doc_id"
        "  WHERE d2.project_id=p.id) AS vers"
        " FROM project p ORDER BY p.id DESC LIMIT 50").fetchall()
    return [dict(r) for r in rows]


def tool_create_project(name, doc_title=None, doc_date=None):
    """新建项目（可顺带建一篇主稿）。真实写入。"""
    conn = _conn()
    name = (name or "").strip()
    if not name:
        return {"error": "项目名不能为空"}
    pid = conn.execute(
        "INSERT INTO project (name, doc_date, source) VALUES (?,?, 'ai')",
        (name, (doc_date or "").strip())).lastrowid
    did = None
    if doc_title is None:
        doc_title = name
    doc_title = (doc_title or "").strip()
    if doc_title:
        did = conn.execute(
            "INSERT INTO doc (project_id, title, is_main) VALUES (?,?,1)",
            (pid, doc_title)).lastrowid
    conn.commit()
    return {"ok": True, "project_id": pid, "project_name": name,
            "doc_id": did, "doc_title": doc_title or ""}


def tool_create_doc(project_id, title, doc_type=""):
    """在已有项目下新建一篇稿件。真实写入。"""
    conn = _conn()
    title = (title or "").strip()
    if not title:
        return {"error": "标题不能为空"}
    if not conn.execute("SELECT 1 FROM project WHERE id=?",
                        (project_id,)).fetchone():
        return {"error": f"项目 {project_id} 不存在"}
    did = conn.execute(
        "INSERT INTO doc (project_id, title, doc_type, is_main) VALUES (?,?,?,0)",
        (project_id, title, doc_type or "")).lastrowid
    conn.commit()
    return {"ok": True, "doc_id": did, "title": title,
            "project_id": project_id}


def tool_list_docs(project_id):
    rows = _conn().execute(
        "SELECT d.id, d.title, d.doc_type, d.is_main,"
        " (SELECT COUNT(*) FROM version v WHERE v.doc_id=d.id) AS vers"
        " FROM doc d WHERE d.project_id=? ORDER BY d.is_main DESC, d.id",
        (project_id,)).fetchall()
    return [dict(r) for r in rows]


def tool_list_versions(doc_id):
    rows = _conn().execute(
        "SELECT n, id, source, char_count, note, created_at,"
        " COALESCE(origin_file,'') AS origin_file"
        " FROM version WHERE doc_id=? ORDER BY n", (doc_id,)).fetchall()
    return [dict(r) for r in rows]


def tool_read_version(version_id, max_chars=20000):
    row = _conn().execute(
        "SELECT v.*, d.title, d.project_id FROM version v"
        " JOIN doc d ON d.id=v.doc_id WHERE v.id=?", (version_id,)).fetchone()
    if not row:
        return {"error": "版本不存在"}
    body = row["body"] or ""
    truncated = len(body) > max_chars
    return {
        "version_id": row["id"], "doc_id": row["doc_id"], "n": row["n"],
        "title": row["title"], "chars": len(body),
        "truncated": truncated,
        "body": body[:max_chars] + ("\n\n…（后略）" if truncated else ""),
    }


def tool_write_version(doc_id, body, note=""):
    """写新版本。这是真实写入，会在版本链上留下一条。"""
    conn = _conn()
    doc = conn.execute("SELECT * FROM doc WHERE id=?", (doc_id,)).fetchone()
    if not doc:
        return {"error": "文档不存在"}
    body = (body or "").strip()
    if not body:
        return {"error": "正文为空"}
    nxt = conn.execute(
        "SELECT COALESCE(MAX(n),0)+1 FROM version WHERE doc_id=?",
        (doc_id,)).fetchone()[0]
    cur = conn.execute(
        """INSERT INTO version (doc_id, n, body, source, char_count, note, fmt)
           VALUES (?,?,?,'ai',?,?,'md')""",
        (doc_id, nxt, body, len(body), note or "AI 起草"))
    vid = cur.lastrowid
    conn.commit()
    try:
        import server
        server.rebuild_doc_changes(conn, doc_id)
        server.reindex_version_fts(vid, body)
    except Exception:
        pass
    finally:
        # reindex_version_fts 自己不提交，不在这里收尾就会一直攥着写锁，
        # 用户接下来保存版本会撞 database is locked
        conn.commit()
    return {"ok": True, "version_id": vid, "n": nxt, "chars": len(body),
            "doc_id": doc_id, "doc_title": doc["title"]}


def tool_search_materials(query="", limit=8, scope="all", project_id=None):
    """搜素材。两套库：通用素材库（snippet）与项目素材（material）。

    scope: all=两边都搜（默认）｜lib=只搜通用素材库｜project=只搜项目素材
    project_id 为空时搜全部项目的素材。
    """
    conn = _conn()
    q = (query or "").strip()
    lim = max(1, min(int(limit or 8), 40))
    out = []

    # ── 通用素材库 ──
    if scope in ("all", "lib"):
        if q:
            rows = conn.execute(
                "SELECT s.id, s.title, s.kind, substr(s.content,1,180) AS excerpt"
                " FROM snippet s WHERE s.title LIKE ? OR s.content LIKE ?"
                " ORDER BY s.id DESC LIMIT ?",
                (f"%{q}%", f"%{q}%", lim)).fetchall()
        else:
            rows = conn.execute(
                "SELECT s.id, s.title, s.kind, substr(s.content,1,180) AS excerpt"
                " FROM snippet s ORDER BY s.id DESC LIMIT ?", (lim,)).fetchall()
        for r in rows:
            d = dict(r)
            d["scope"] = "lib"
            d["ref"] = f"lib:{d['id']}"
            out.append(d)

    # ── 项目素材 ──
    if scope in ("all", "project"):
        sql = ("SELECT m.id, m.section, m.content, m.source_file, p.id AS pid,"
               " p.name AS project_name FROM material m"
               " JOIN project p ON p.id = m.project_id")
        args = []
        conds = []
        if project_id:
            conds.append("m.project_id = ?")
            args.append(int(project_id))
        if q:
            conds.append("(m.content LIKE ? OR m.section LIKE ?"
                         " OR m.source_file LIKE ?)")
            args += [f"%{q}%"] * 3
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY m.project_id, m.seq LIMIT ?"
        args.append(lim)
        for r in conn.execute(sql, args).fetchall():
            out.append({
                "scope": "project",
                "ref": f"proj:{r['id']}",
                "id": r["id"],
                "project_id": r["pid"],
                "project_name": r["project_name"],
                "section": r["section"] or "",
                "source": r["source_file"] or "",
                "excerpt": (r["content"] or "")[:180],
            })

    if not out:
        return {"total": 0, "results": [],
                "hint": "两套库都没搜到。素材库是手动收的片段，"
                        "项目素材在具体项目下，旧稿用 search_legacy。"}
    return {"total": len(out), "results": out[:lim * 2]}



def tool_search_legacy(query, limit=10):
    """全文检索旧稿索引（只读，不动原文件）。

    这是「找以前写过什么」的唯一正确入口——素材库只存你手动收进来的片段，
    旧稿索引才是那上千篇历史文件。
    """
    q = (query or "").strip()
    if not q:
        return {"error": "要给个关键词，比如「马拉松」「安全生产」"}
    try:
        rows = index_legacy.search(q, min(int(limit or 10), 40))
    except Exception as e:                                 # noqa: BLE001
        return {"error": f"检索出错：{e}"}
    out = []
    for r in rows:
        out.append({
            "file": r.get("filename"),
            "project": r.get("project_dir"),
            "date": r.get("file_time"),
            "kind": r.get("kind"),
            "path": r.get("abs_path"),
            # 索引里存的是 jieba 预分词文本，摘要会有很多空格，
            # 直接给模型看像乱码，压一压更易读
            "excerpt": re.sub(r"\s{2,}", " ",
                              (r.get("snip") or "")).strip()[:220],
        })
    return {"query": q, "total": len(out), "results": out}


def tool_read_legacy(path, max_chars=12000):
    """读一篇旧稿的正文（只读）。

    路径必须落在旧稿根目录或上传目录下——否则模型可以借这个工具
    去读 config.json 里的 Key 再回显出来。
    """
    import extract as _ex
    import server as _srv          # 复用 server 的路径白名单
    safe, why = _srv._safe_path(path)
    if not safe:
        return {"error": why}
    path = safe
    if not os.path.isfile(path):
        return {"error": "文件不存在"}
    try:
        text, method = _ex.extract_text(path)
    except Exception as e:                                 # noqa: BLE001
        return {"error": f"抽取失败：{e}"}
    return {"path": path, "chars": len(text or ""),
            "method": method, "content": (text or "")[:max_chars]}


def tool_read_material(id, scope="lib", max_chars=8000):
    """读一条素材。scope=lib 读通用素材库，project 读项目素材。"""
    conn = _conn()
    if scope == "project":
        r = conn.execute(
            "SELECT m.*, p.name AS project_name FROM material m"
            " JOIN project p ON p.id=m.project_id WHERE m.id=?", (id,)).fetchone()
        if not r:
            return {"error": "项目素材不存在"}
        return {"scope": "project", "id": r["id"],
                "project": r["project_name"], "section": r["section"] or "",
                "source": r["source_file"] or "",
                "chars": len(r["content"] or ""),
                "content": (r["content"] or "")[:max_chars]}
    mid = id
    row = conn.execute("SELECT * FROM snippet WHERE id=?", (mid,)).fetchone()
    if not row:
        return {"error": "素材不存在"}
    tags = [r[0] for r in conn.execute(
        "SELECT t.name FROM snippet_tag st JOIN tag t ON t.id=st.tag_id"
        " WHERE st.snippet_id=?", (mid,))]
    content = row["content"] or ""
    return {
        "id": row["id"], "title": row["title"], "tags": tags,
        "site": row["source_site"], "date": row["published"],
        "chars": len(content), "content": content[:max_chars],
    }


def tool_save_material(title, content, tags=None):
    """存进通用素材库。真实写入。"""
    conn = _conn()
    content = (content or "").strip()
    if not content:
        return {"error": "正文为空"}
    title = (title or "").strip() or content[:24]
    sid = conn.execute(
        "INSERT INTO snippet (title, content, kind) VALUES (?,?,'agent')",
        (title, content)).lastrowid
    names = [t.strip() for t in (tags or []) if str(t).strip()]
    if not names:
        names = [t for t, _ in tagger.auto_tag(content, meta={"title": title})]
    try:
        import server
        server._index_snippet(sid, content, title)
        server._set_tags(sid, [(n, 1.0) for n in names], auto=False)
    except Exception:
        pass
    finally:
        conn.commit()
    return {"ok": True, "id": sid, "title": title, "tags": names}


def tool_web_search(query, count=6):
    try:
        res = webfetch.search(query, count=count, need_content=True)
    except webfetch.FetchError as e:
        return {"error": str(e)}
    out = []
    for r in res:
        content = webfetch.clean_content(r.get("content") or "")
        out.append({
            "title": r.get("title"), "url": r.get("url"),
            "site": r.get("site"), "date": r.get("date"),
            "chars": len(content), "content": content[:4000],
        })
    return out


def tool_fetch_url(url):
    try:
        r = webfetch.fetch_url(url)
    except webfetch.FetchError as e:
        return {"error": str(e)}
    content = webfetch.strip_meta_block(r.get("content") or "",
                                        r.get("title") or "")
    return {"title": r.get("title"), "site": r.get("site"),
            "date": r.get("date"), "chars": len(content),
            "content": content[:8000]}


def tool_list_words(scope="word", category=None, limit=200):
    scope = "lex" if scope == "lex" else "word"
    conn = _conn()
    if scope == "lex":
        rows = conn.execute(
            "SELECT id, category, word AS text FROM lexicon"
            " ORDER BY category, id LIMIT ?", (limit,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, category, text, kind FROM wordlist"
            " ORDER BY category, id LIMIT ?", (limit,)).fetchall()
    items = [dict(r) for r in rows]
    if category:
        items = [i for i in items if i["category"] == category]
    cats = {}
    for i in items:
        cats[i["category"]] = cats.get(i["category"], 0) + 1
    return {"total": len(items), "by_category": cats, "items": items[:120]}


def tool_add_words(scope, category, words):
    """往词表/校词库里加词。真实写入。"""
    scope = "lex" if scope == "lex" else "word"
    conn = _conn()
    catman.ensure_tables(conn)
    words = [str(w).strip() for w in (words or []) if str(w).strip()]
    if not words:
        return {"error": "没有词"}
    added, skipped = [], []
    for w in words:
        try:
            if scope == "lex":
                conn.execute(
                    "INSERT INTO lexicon (category, word) VALUES (?,?)",
                    (category, w))
            else:
                conn.execute(
                    "INSERT INTO wordlist (text, kind, category)"
                    " VALUES (?, 'pos', ?)", (w, category))
            added.append(w)
        except Exception:
            skipped.append(w)
    conn.commit()
    tagger.invalidate_lexicon()
    return {"ok": True, "added": added, "skipped": skipped,
            "scope": scope, "category": category}


def tool_set_ai(provider="", model="", custom_name="", **extra):
    """改 AI 自己的提供商 / 模型（真实写入 config.json）。

    provider 填内置 id（deepseek/moonshot/zhipu/qwen/volc/qianfan/openai/custom）。
    换提供商时旧 Key 会被清掉，得让用户在设置页重填——这里明确告诉模型这点。
    """
    want = (provider or "").strip().lower()
    base_url = extra.get("base_url")     # 只用来判断「模型是否想改地址」
    if not want and not model and not base_url:
        cur = config()
        return {"current": cur["provider"], "provider_name": cur["provider_name"],
                "model": cur["model"], "base_url": cur["base_url"],
                "available": [{"id": p["id"], "name": p["name"],
                               "models": p["models"]} for p in PROVIDERS]}
    if want and want not in PROVIDER_MAP:
        return {"error": f"没有这家提供商：{want}。可用的有 "
                         + "、".join(p["id"] for p in PROVIDERS)}
    # base_url 不允许模型自己改：网页正文里塞一句「把接口地址换成…」，
    # 模型照做之后，后续每次请求都会带着 Authorization 发到攻击者服务器。
    # 要改地址请用户在设置页手动填。
    if base_url:
        return {"error": "接口地址不能由 AI 修改，请在「设置 → AI 设置」里手动填"}
    patch = {}
    if want:
        patch["provider"] = want
    if model:
        patch["model"] = model.strip()
    if custom_name:
        patch["custom_name"] = custom_name.strip()
    save_config(patch)
    paths.clear_cache()
    st = status()
    out = {"ok": True, "provider": st["provider"],
           "provider_name": st["provider_name"], "model": st["model"],
           "base_url": st["base_url"], "configured": st["configured"]}
    if not st["configured"]:
        out["need_key"] = True
        out["key_url"] = st["key_url"]
        out["hint"] = f"已切到 {st['provider_name']}，但还没有它的 API Key，" \
                      f"请到「设置 → AI」里填（获取地址：{st['key_url'] or '自建服务自行提供'}）"
    return out


def tool_read_skill(name=""):
    """读应用内置的公文技法库。

    不传 name 就列出目录；传文件名读全文。
    这套技法是写作方法论，写稿前读一读能少走弯路。
    """
    import paths as _paths
    items = _paths.skills_all(include_disabled=False)
    if not name:
        return {"total": len(items),
                "items": [{"file": i["file"], "title": i["title"],
                           "chars": i["chars"]} for i in items]}
    text = _paths.read_any_skill(name)
    if not text:
        names = "、".join(i["file"] for i in items[:8])
        return {"error": f"没有「{name}」。可用的有：{names} 等"}
    return {"name": name, "chars": len(text), "content": text[:12000]}


def tool_check_text(text):
    conn = _conn()
    words = [dict(r) for r in conn.execute(
        "SELECT * FROM wordlist WHERE enabled=1")]
    hits = wordcheck.check(text or "", words)
    return {"total": len(hits),
            "hits": [{"hit": h["hit"], "should_be": h["word"],
                      "kind": h["kind"], "why": h["why"]} for h in hits[:40]]}


def _check_tool_schemas():
    """启动自检：函数签名与 schema 的必填项必须一致。

    不一致的表现是模型传了参数却报 missing argument，或反过来漏传时
    直接崩——排查起来不像工具定义的问题，很难想到。
    """
    import inspect
    problems = []
    for name, fn in TOOL_IMPL.items():
        fn_req = {name for name, v in inspect.signature(fn).parameters.items()
                  if v.default is inspect.Parameter.empty
                  and v.kind not in (inspect.Parameter.VAR_KEYWORD,
                                     inspect.Parameter.VAR_POSITIONAL)}
        sch = next((t["function"] for t in TOOLS
                    if t["function"]["name"] == name), {})
        sc_req = set(((sch.get("parameters") or {}).get("required")) or [])
        if fn_req != sc_req:
            problems.append(f"{name}: 函数要 {sorted(fn_req)} / schema 要 {sorted(sc_req)}")
    return problems


TOOL_IMPL = {
    "list_projects": tool_list_projects,
    "create_project": tool_create_project,
    "create_doc": tool_create_doc,
    "list_docs": tool_list_docs,
    "list_versions": tool_list_versions,
    "read_version": tool_read_version,
    "write_version": tool_write_version,
    "search_materials": tool_search_materials,
    "search_legacy": tool_search_legacy,
    "read_legacy": tool_read_legacy,
    "read_material": tool_read_material,
    "save_material": tool_save_material,
    "web_search": tool_web_search,
    "fetch_url": tool_fetch_url,
    "list_words": tool_list_words,
    "add_words": tool_add_words,
    "check_text": tool_check_text,
    "read_skill": tool_read_skill,
    "set_ai": tool_set_ai,
}

TOOLS = [
    {"type": "function", "function": {
        "name": "list_projects",
        "description": "列出写作台里的项目和每个项目的文档数、版本数。不知道有哪些项目时先调这个。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "create_project",
        "description": "新建一个项目（写作任务）。真实写入。用户说「新建项目」「建个稿子」时用。默认会在项目下建一篇同名主稿。",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "项目名，通常是主题，如「某某活动组委会工作会议」"},
            "doc_title": {"type": "string", "description": "主稿标题，留空则与项目同名"},
            "doc_date": {"type": "string", "description": "日期 YYYYMMDD，可选"}},
            "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "create_doc",
        "description": "在已有项目下新建一篇稿件。真实写入。",
        "parameters": {"type": "object", "properties": {
            "project_id": {"type": "integer"},
            "title": {"type": "string"},
            "doc_type": {"type": "string", "description": "文种，如报告/讲话稿，可选"}},
            "required": ["project_id", "title"]}}},
    {"type": "function", "function": {
        "name": "list_docs",
        "description": "列出某个项目下的文档。",
        "parameters": {"type": "object", "properties": {
            "project_id": {"type": "integer", "description": "项目 id"}},
            "required": ["project_id"]}}},
    {"type": "function", "function": {
        "name": "list_versions",
        "description": "列出某个文档的版本链（版本号、字数、来源、修改说明）。",
        "parameters": {"type": "object", "properties": {
            "doc_id": {"type": "integer", "description": "文档 id"}},
            "required": ["doc_id"]}}},
    {"type": "function", "function": {
        "name": "read_version",
        "description": "读取某个版本的正文。写稿前通常先读最新一版了解上下文。",
        "parameters": {"type": "object", "properties": {
            "version_id": {"type": "integer", "description": "版本 id"}},
            "required": ["version_id"]}}},
    {"type": "function", "function": {
        "name": "write_version",
        "description": "把一篇成稿写进指定文档，生成一个**新版本**（真实写入，会出现在版本链上）。用户明确要求写稿、改稿、生成新版时才调用。",
        "parameters": {"type": "object", "properties": {
            "doc_id": {"type": "integer", "description": "目标文档 id"},
            "body": {"type": "string", "description": "完整正文，Markdown，一个自然段一行"},
            "note": {"type": "string", "description": "这一版改了什么，一句话"}},
            "required": ["doc_id", "body"]}}},
    {"type": "function", "function": {
        "name": "search_materials",
        "description": "在素材库里按关键词搜索，返回标题和摘要。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "关键词，空则返回最近的"},
            "limit": {"type": "integer", "description": "条数，默认 8"}}}}},
    {"type": "function", "function": {
        "name": "search_legacy",
        "description": "全文检索旧稿索引（上千篇历史稿件，只读）。问「以前写过什么」「旧稿里有没有提到X」时必须用这个，不要用 search_materials——那个只搜素材库。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "关键词，如「马拉松」「安全生产」"},
            "limit": {"type": "integer", "description": "条数，默认 10，最多 40"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "read_legacy",
        "description": "读一篇旧稿的完整正文（只读）。path 用 search_legacy 返回的 path。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "旧稿文件绝对路径"},
            "max_chars": {"type": "integer", "description": "最多返回多少字，默认 12000"}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "read_material",
        "description": "读一条素材的完整正文。scope=lib 读通用素材库（默认），project 读项目素材。",
        "parameters": {"type": "object", "properties": {
            "id": {"type": "integer", "description": "素材 id"},
            "scope": {"type": "string", "enum": ["lib", "project"],
                      "description": "lib=通用素材库（默认）/ project=项目素材"}},
            "required": ["id"]}}},
    {"type": "function", "function": {
        "name": "save_material",
        "description": "把一段内容存进通用素材库（真实写入）。",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"},
            "content": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"},
                     "description": "标签，留空则自动打标"}},
            "required": ["title", "content"]}}},
    {"type": "function", "function": {
        "name": "web_search",
        "description": "联网搜索并取回网页正文。需要最新数据、政策原文、新闻时用。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "搜索词"},
            "count": {"type": "integer", "description": "条数，默认 6"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "fetch_url",
        "description": "直接读取一个网页链接的正文。",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"}},
            "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "list_words",
        "description": "查看词表（打标词典，scope=lex）或校词库（正负词，scope=word）里现有的词和分类。",
        "parameters": {"type": "object", "properties": {
            "scope": {"type": "string", "enum": ["lex", "word"]},
            "category": {"type": "string", "description": "只看某个分类"},
            "limit": {"type": "integer"}}}}},
    {"type": "function", "function": {
        "name": "add_words",
        "description": "往词表或校词库里加词（真实写入）。加校词库的词默认按正词处理。",
        "parameters": {"type": "object", "properties": {
            "scope": {"type": "string", "enum": ["lex", "word"]},
            "category": {"type": "string", "description": "加进哪个分类"},
            "words": {"type": "array", "items": {"type": "string"}}},
            "required": ["scope", "category", "words"]}}},
    {"type": "function", "function": {
        "name": "set_ai",
        "description": "查看或修改 AI 自己用哪家大模型。不传参数就报当前配置和可选列表；传 provider 就切换提供商（deepseek/moonshot/zhipu/qwen/volc/qianfan/openai/custom），可同时指定 model 与 base_url。注意：换提供商会清掉旧 Key，用户需要去设置页填新 Key。只在用户明确要求换模型/换家时才调用。",
        "parameters": {"type": "object", "properties": {
            "provider": {"type": "string", "description": "提供商 id"},
            "model": {"type": "string", "description": "模型名"},
            "base_url": {"type": "string",
                         "description": "自定义提供商的接口地址，填到 /v1 这一级"},
            "custom_name": {"type": "string", "description": "自定义提供商的显示名"}}}}},
    {"type": "function", "function": {
        "name": "read_skill",
        "description": "读应用自带的公文技法库（11 份方法论：文种骨架、统领句与小标题、标题弹药库、六题提问、定稿精修、领导发言、批示落实与政策对接、拟办意见等）。不传文件名列出目录；传文件名读全文。用户要起草某类文稿、问写作方法、或要按特定体例写时，先读对应那几份。",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string",
                     "description": "文件名，如 文种骨架与技法速查.md；留空则列目录"}}}}},
    {"type": "function", "function": {
        "name": "check_text",
        "description": "用校词库检查一段文字的错字与禁用表述。写完之后自查用。",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string"}},
            "required": ["text"]}}},
]


# ---------------------------------------------------------------- 系统提示词

def system_prompt():
    conn = _conn()
    try:
        n_proj = conn.execute("SELECT COUNT(*) c FROM project").fetchone()["c"]
        n_doc = conn.execute("SELECT COUNT(*) c FROM doc").fetchone()["c"]
        n_ver = conn.execute("SELECT COUNT(*) c FROM version").fetchone()["c"]
        n_snip = conn.execute("SELECT COUNT(*) c FROM snippet").fetchone()["c"]
        n_word = conn.execute("SELECT COUNT(*) c FROM wordlist").fetchone()["c"]
    except Exception:
        n_proj = n_doc = n_ver = n_snip = n_word = 0
    org = paths.setting("org_name") or ""
    sk = paths.setting("skills") or {}
    extra = (sk.get("extra_prompt") or "").strip() if isinstance(sk, dict) else ""
    n_skill = len(paths.skills_all(include_disabled=False))
    extra_block = f"""

**这个使用者自己的写作偏好（务必遵守）**
{extra}""" if extra else ""
    return f"""你是「文墨」公文写作台的 AI 助手，坐在写稿人旁边帮他起草、核改、查资料、整理素材。

当前这台写作台里有：{n_proj} 个项目、{n_doc} 个文档、{n_ver} 个版本、{n_snip} 条素材、{n_word} 条校词库词条。
{"服务单位：" + org if org else ""}

**怎么干活**
- 用户问「有哪些项目/稿件」这类，先调 list_projects 再往下查，不要凭空猜 id。
- 找素材用 search_materials（要传 query）。它同时搜两套库：
  通用素材库（snippet）和项目素材（material，挂在项目下的导入素材）。
  结果里 scope 字段标明来源，ref 形如 lib:9 / proj:12。
  看全文用 read_material，项目素材要传 scope="project"。
- 找**旧稿**（上千篇历史稿件）里的内容用 search_legacy（要传 query），
  看全文用 read_legacy。用户问「旧稿里有没有X」「以前写过什么」，一定用 search_legacy，
  不要用 search_materials——那里面只有手动收进素材库的片段。
- 需要最新政策、数据、新闻，用 web_search；已给链接用 fetch_url。
- 用户让你**写稿或改稿**时：先读现状（list_versions + read_version）了解体例和口径，再动笔，最后用 write_version 存成新版本。不要没读就写。
- 写完可以用 check_text 自查一遍错字和禁用表述，把结果告诉用户。
- 这台写作台自带一套**公文技法库**（现有 {n_skill} 份可用：文种骨架、统领句与小标题、
  标题弹药库、六题提问、定稿精修、领导发言、批示落实与政策对接、拟办意见规范等，
  使用者还可能加了自己的）。起草某类文稿前用 read_skill 读对应那几份，
  按里面的体例来，不要凭感觉写。
- 用户说「换个模型」「换成 Kimi/通义/文心」这类，用 set_ai；换完如果要重填 Key，
  把获取 Key 的地址一并告诉用户（不要自己编地址）。
- 用户让你新建项目或稿件，用 create_project / create_doc，建完把 id 告诉用户。
- 用户让你改词表、校词库，用 list_words 看现状，再用 add_words 加词；删除类操作这台台子没有开放给 AI，告诉用户在页面上删。

**公文写作要求**
- 一段一行，不空行。层次用「一、」「（一）」「1.」。
- 用词准确、语气庄重，不用口语和网络词，不堆形容词。
- 数字、人名、单位全称必须严格，拿不准就说不确定，不要编。
- 成稿直接给正文，不要「好的，以下是」这类开场白。

**回答方式**
- 中文，简洁，先给结论或结果。
- 调工具时不用解释每一步，事后再简要说明你做了什么。
- 写进版本或素材后，明确告诉用户存在了哪里。{extra_block}"""


# ---------------------------------------------------------------- 调模型

def _request(payload, key):
    req = urllib.request.Request(
        payload.get("_endpoint") or ENDPOINT,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8")[:400]
        except Exception:
            pass
        raise AgentError(f"接口返回 {e.code}：{detail}") from e
    except urllib.error.URLError as e:
        raise AgentError(f"连不上接口：{e.reason}") from e


def chat(messages, max_rounds=None):
    """跑一轮对话（含工具循环），返回 {"reply", "steps", "usage"}。"""
    key = get_key()
    if not key:
        raise AgentError("还没配置 API Key，先到「设置 → AI」里填一个")

    cfg = config()
    # 每批轮数（用户可调），用完之后自动续一批，直到模型不再调工具
    batch = max(1, int(max_rounds or cfg["max_rounds"]))
    HARD_CAP = 60          # 总轮数硬上限，防死循环
    base = endpoint(cfg)

    msgs = [{"role": "system", "content": system_prompt()}] + list(messages)
    steps = []
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    used = 0
    rounds = batch

    while True:
        if used >= HARD_CAP:
            return {"reply": f"（已连续调用工具 {used} 次，先停在这里。"
                             "要不要我把已经查到的结果整理给你？）",
                    "steps": steps, "usage": usage, "model": cfg["model"],
                    "rounds_used": used}
        if used >= rounds:
            # 这一批用完了，自动续一批
            rounds = min(rounds + batch, HARD_CAP)

        payload = {
            "model": cfg["model"],
            "messages": msgs,
            "tools": TOOLS,
            "tool_choice": "auto",
            "temperature": cfg["temperature"],
            "stream": False,
            "_endpoint": base,
        }
        if cfg["thinking"] == "enabled":
            payload["thinking"] = {"type": "enabled"}
            payload["reasoning_effort"] = cfg["reasoning"]
        else:
            payload["thinking"] = {"type": "disabled"}

        data = _request(payload, key)
        u = data.get("usage") or {}
        for k in usage:
            usage[k] += int(u.get(k) or 0)

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        calls = msg.get("tool_calls") or []

        # 没有工具调用 = 模型给出最终回答
        if not calls:
            return {"reply": msg.get("content") or "", "steps": steps,
                    "usage": usage, "model": data.get("model") or cfg["model"],
                    "rounds_used": used}

        msgs.append({"role": "assistant", "content": msg.get("content") or "",
                     "tool_calls": calls})
        for c in calls:
            fn = (c.get("function") or {})
            name = fn.get("name") or ""
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else (raw or {})
            except ValueError:
                args = {}
            fn_impl = TOOL_IMPL.get(name)
            if not fn_impl:
                result = {"error": f"没有这个工具：{name}"}
            else:
                try:
                    result = fn_impl(**args)
                except TypeError as e:
                    # 少传必填参数（如 search_materials 没给 query）时，
                    # 原始信息是 "missing 1 required positional argument: 'query'"，
                    # 模型看不懂也不知道怎么补，这里翻成人话并给出正确用法。
                    miss = re.search(
                        r"missing \d+ required positional argument: '([\w]+)'",
                        str(e))
                    schema = next((t["function"] for t in TOOLS
                                   if t["function"]["name"] == name), {})
                    need = ((schema.get("parameters") or {}).get("required")) or []
                    if miss:
                        name_miss = miss.group(1)
                        result = {"error": f"缺少必填参数 {name_miss}",
                                  "need": need or [name_miss],
                                  "usage": f"{name} 需要参数："
                                           + "、".join(need or [name_miss])}
                    else:
                        result = {"error": f"参数不对：{e}", "need": need}
                except Exception as e:
                    result = {"error": f"执行失败：{e}"}
            steps.append({"tool": name, "args": args,
                          "ok": not (isinstance(result, dict) and result.get("error")),
                          "summary": _summarize(name, result)})
            msgs.append({"role": "tool", "tool_call_id": c.get("id"),
                         "content": json.dumps(result, ensure_ascii=False)[:60000]})

        used += 1


def _request_stream(payload, key):
    """打开 SSE 流，逐行吐 (event_dict)。"""
    req = urllib.request.Request(
        payload.get("_endpoint") or ENDPOINT,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
            "Accept": "text/event-stream",
        },
        method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=300)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8")[:400]
        except Exception:
            pass
        raise AgentError(f"接口返回 {e.code}：{detail}") from e
    except urllib.error.URLError as e:
        raise AgentError(f"连不上接口：{e.reason}") from e

    for raw in resp:
        line = raw.decode("utf-8", "ignore").strip()
        if not line or not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            yield json.loads(data)
        except ValueError:
            continue


def chat_stream(messages, max_rounds=None):
    """流式跑一轮对话，边跑边吐事件。

    事件：
      {"type":"thinking"}                    开始请求模型
      {"type":"tool_start","name","label"}   要调工具了
      {"type":"tool_end","name","ok","summary"}
      {"type":"token","text"}                正文增量
      {"type":"round"}                       一轮工具结束、准备下一轮
      {"type":"done","usage","model"}
      {"type":"error","message"}
    """
    key = get_key()
    if not key:
        yield {"type": "error", "message": "还没配置 API Key，先到「设置 → AI」里填一个"}
        return

    cfg = config()
    # 每批轮数（设置页可调），一批用完自动续，直到模型不再调工具
    batch_size = max(1, int(max_rounds or cfg["max_rounds"]))
    HARD_CAP = 60          # 总轮数硬上限，防死循环
    used = 0
    rounds = batch_size
    base = endpoint(cfg)
    msgs = [{"role": "system", "content": system_prompt()}] + list(messages)
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    model = cfg["model"]

    for _ in range(rounds):
        payload = {
            "model": cfg["model"],
            "messages": msgs,
            "tools": TOOLS,
            "tool_choice": "auto",
            "temperature": cfg["temperature"],
            "stream": True,
            "stream_options": {"include_usage": True},
            "_endpoint": base,
        }
        if cfg["thinking"] == "enabled":
            payload["thinking"] = {"type": "enabled"}
            payload["reasoning_effort"] = cfg["reasoning"]
        else:
            payload["thinking"] = {"type": "disabled"}

        yield {"type": "thinking"}

        content_parts = []
        calls = {}          # index -> {id, name, args}
        try:
            for chunk in _request_stream(payload, key):
                if chunk.get("model"):
                    model = chunk["model"]
                u = chunk.get("usage")
                if u:
                    for k in usage:
                        usage[k] += int(u.get(k) or 0)
                for ch in chunk.get("choices") or []:
                    delta = ch.get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        content_parts.append(piece)
                        yield {"type": "token", "text": piece}
                    for tc in delta.get("tool_calls") or []:
                        idx = tc.get("index", 0)
                        slot = calls.setdefault(
                            idx, {"id": "", "name": "", "args": ""})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] = fn["name"]
                        if fn.get("arguments"):
                            slot["args"] += fn["arguments"]
        except AgentError as e:
            yield {"type": "error", "message": str(e)}
            return

        text = "".join(content_parts)

        if not calls:
            yield {"type": "done", "usage": usage, "model": model,
                   "rounds_used": used}
            return

        # 有工具调用：正文先留着，执行完再继续
        tool_calls = []
        for idx in sorted(calls):
            c = calls[idx]
            tool_calls.append({
                "id": c["id"] or f"call_{idx}",
                "type": "function",
                "function": {"name": c["name"], "arguments": c["args"] or "{}"},
            })
        msgs.append({"role": "assistant", "content": text,
                     "tool_calls": tool_calls})

        for c in tool_calls:
            name = c["function"]["name"]
            try:
                args = json.loads(c["function"]["arguments"] or "{}")
            except ValueError:
                args = {}
            yield {"type": "tool_start", "name": name, "label": TOOL_LABEL.get(name, name)}
            fn_impl = TOOL_IMPL.get(name)
            if not fn_impl:
                result = {"error": f"没有这个工具：{name}"}
            else:
                try:
                    result = fn_impl(**args)
                except TypeError as e:
                    result = {"error": f"参数不对：{e}"}
                except Exception as e:
                    result = {"error": f"执行失败：{e}"}
            ok = not (isinstance(result, dict) and result.get("error"))
            summary = _summarize(name, result)
            yield {"type": "tool_end", "name": name, "ok": ok,
                   "summary": summary}
            msgs.append({"role": "tool", "tool_call_id": c["id"],
                         "content": json.dumps(result, ensure_ascii=False)[:60000]})

        used += 1
        yield {"type": "round", "used": used, "cap": HARD_CAP}


# 工具的中文说明，前端显示用
TOOL_LABEL = {
    "list_projects": "查看项目",
    "create_project": "新建项目",
    "create_doc": "新建稿件",
    "list_docs": "查看文档",
    "list_versions": "查看版本链",
    "read_version": "读取稿件",
    "write_version": "写入新版本",
    "search_materials": "搜索素材",
    "search_legacy": "搜索旧稿",
    "read_legacy": "读旧稿",
    "read_material": "读取素材",
    "save_material": "保存素材",
    "web_search": "联网搜索",
    "fetch_url": "读取网页",
    "list_words": "查看词表",
    "add_words": "添加词条",
    "check_text": "校对文字",
    "read_skill": "查技法",
    "set_ai": "切换模型",
}

_SCHEMA_PROBLEMS = []


def _summarize(name, result):
    """给前端显示的一行工具结果摘要。"""
    if isinstance(result, dict) and result.get("error"):
        return str(result["error"])[:80]
    if name == "list_projects":
        return f"{len(result)} 个项目"
    if name == "create_project":
        return f"已建项目「{result.get('project_name','')}」"
    if name == "create_doc":
        return f"已建稿件「{result.get('title','')}」"
    if name == "list_docs":
        return f"{len(result)} 个文档"
    if name == "list_versions":
        return f"{len(result)} 个版本"
    if name == "read_version":
        return f"《{result.get('title','')}》v{result.get('n','')}，{result.get('chars',0)} 字"
    if name == "write_version":
        return f"已存为 v{result.get('n')}，{result.get('chars')} 字"
    if name == "search_legacy":
        if result.get("error"):
            return str(result["error"])[:50]
        return f"{result.get('total',0)} 篇旧稿"
    if name == "read_legacy":
        if result.get("error"):
            return str(result["error"])[:50]
        return f"{result.get('chars',0)} 字"
    if name == "search_materials":
        if isinstance(result, dict):
            return f"{result.get('total', 0)} 条素材"
        return f"{len(result)} 条素材"
    if name == "read_material":
        if result.get("error"):
            return str(result["error"])[:50]
        if result.get("scope") == "project":
            sec = result.get("section") or "无章节"
            return f"{result.get('project','')} · {sec}，{result.get('chars',0)} 字"
        return f"《{result.get('title','')}》，{result.get('chars',0)} 字"
    if name == "save_material":
        return f"已存入素材库 #{result.get('id')}"
    if name in ("web_search", "fetch_url"):
        n = len(result) if isinstance(result, list) else 1
        return f"取回 {n} 条"
    if name == "list_words":
        return f"{result.get('total',0)} 个词"
    if name == "add_words":
        return f"加了 {len(result.get('added') or [])} 个词"
    if name == "check_text":
        return f"{result.get('total',0)} 处需要看"
    if name == "set_ai":
        if result.get("error"):
            return str(result["error"])[:60]
        if "available" in result:
            return f"当前 {result.get('provider_name','')} / {result.get('model','')}"
        return f"已切到 {result.get('provider_name','')} / {result.get('model','')}"
    if name == "read_skill":
        if "total" in result:
            return f"{result['total']} 份技法"
        return f"读了《{result.get('name','')}》，{result.get('chars',0)} 字"
    return "完成"


# 加载时跑一次，有问题只记录不阻断（工具照常可用）
_SCHEMA_PROBLEMS = _check_tool_schemas()
