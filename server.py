"""公文写作台 · Flask 后端。

端口 7801（避开工作台 8760–10485 段）。
"""
import io
import json
import os
import re
import sqlite3
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote

from flask import (Flask, Response, jsonify, request, send_file,
                    send_from_directory)

import agent
import backup
import catman
import db
import differ
import extract
import fontscan
import materials as mat
import index_legacy
import tagger
import webfetch
import wordcheck
import mdconv
import mdimport
import paths

BASE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(BASE, "web")

app = Flask(__name__, static_folder=None)
app.config['MAX_CONTENT_LENGTH'] = 60 * 1024 * 1024  # 上传上限 60MB

# 文种不再让用户在新建项目/文稿时选（实际用起来多余），
# 但技法库的按文种映射还需要这套名字，保留在服务端。
DOC_TYPES = [
    "报告", "汇报稿", "讲话稿", "主持词", "主持讲话", "发言", "致辞",
    "总结", "请示", "复函", "函", "材料", "参阅材料", "讲话要点",
    "学习体会", "申办陈述", "工作总结", "情况反馈", "口径", "其他",
]


# ============ 工具 ============
def ok(**kw):
    return jsonify({"ok": True, **kw})


def err(msg, code=400, **kw):
    return jsonify({"ok": False, "error": msg, **kw}), code


def _json_attachment(buf, cn_name, ascii_name):
    """返回 JSON 下载。同时给 ASCII 兜底名和 RFC 5987 中文名，
    免得浏览器把中文吞掉后只剩一串短横。"""
    stamp = time.strftime("%Y%m%d-%H%M")
    cn = f"{cn_name}-{stamp}.json"
    en = f"{ascii_name}-{stamp}.json"
    resp = send_file(buf, mimetype="application/json")
    resp.headers["Content-Disposition"] = (
        f'attachment; filename="{en}"; '
        f"filename*=UTF-8''{quote(cn)}")
    return resp


def row2dict(r):
    return dict(r) if r is not None else None


def open_conflicts(project_id):
    conn = db.get_conn()
    return conn.execute(
        "SELECT * FROM conflict WHERE project_id=? AND status='open'",
        (project_id,),
    ).fetchall()


def reindex_version_fts(version_id, body):
    """重建某版本的全文索引。**注意：本函数不提交事务**，
    调用方要在合适的位置 conn.commit()，否则会一直持有写锁。"""
    conn = db.get_conn()
    conn.execute("DELETE FROM version_fts WHERE version_id=?", (str(version_id),))
    conn.execute(
        "INSERT INTO version_fts (body, version_id, doc_id) VALUES (?,?,?)",
        (index_legacy.tokenize(body), str(version_id), ""),
    )


def rebuild_doc_changes(conn, doc_id):
    """按当前版本顺序，重算某稿件每一版相对上一版的改动。

    幂等：先清空该稿件所有 change，再逐版与前一版对比重建。
    首版（v1）没有前一版，from_version_id 置空、不产生改动记录。
    返回重算的版本数。
    """
    vrows = conn.execute(
        "SELECT id, n, body FROM version WHERE doc_id=? AND deleted_at IS NULL "
        "ORDER BY n", (doc_id,)
    ).fetchall()
    if not vrows:
        return 0

    ids = [v["id"] for v in vrows]
    qs = ",".join("?" * len(ids))
    conn.execute("DELETE FROM change WHERE version_id IN (%s)" % qs, ids)

    n = 0
    for i in range(1, len(vrows)):
        cur, prev = vrows[i], vrows[i - 1]
        changes = differ.diff_versions(prev["body"] or "", cur["body"] or "")
        if not changes:
            continue
        for ch in changes:
            conn.execute(
                """INSERT INTO change
                   (version_id, from_version_id, seq, kind, old_text, new_text,
                    similarity, summary)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (cur["id"], prev["id"], ch["seq"], ch["kind"],
                 ch.get("old_text"), ch.get("new_text"),
                 ch.get("similarity"), ch.get("summary")),
            )
        n += 1
    conn.commit()
    return n


def record_changes(version_id, from_version_id, changes):
    conn = db.get_conn()
    conn.execute("DELETE FROM change WHERE version_id=?", (version_id,))
    for ch in changes:
        conn.execute(
            """INSERT INTO change
               (version_id, from_version_id, seq, kind, old_text, new_text,
                similarity, summary)
               VALUES (?,?,?,?,?,?,?,?)""",
            (version_id, from_version_id, ch["seq"], ch["kind"],
             ch.get("old_text"), ch.get("new_text"),
             ch.get("similarity"), ch.get("summary")),
        )


# ============================================================
# AI Agent
# ============================================================

@app.route("/api/agent/status")
def api_agent_status():
    return ok(**agent.status())


@app.route("/api/agent/chat", methods=["POST"])
def api_agent_chat():
    d = request.get_json(force=True) or {}
    msgs = d.get("messages") or []
    if not isinstance(msgs, list) or not msgs:
        return err("没有对话内容")
    clean = []
    for m in msgs[-40:]:
        role = m.get("role")
        if role in ("user", "assistant") and (m.get("content") or "").strip():
            clean.append({"role": role, "content": str(m["content"])[:40000]})
    if not clean:
        return err("没有有效的对话内容")
    try:
        r = agent.chat(clean)
    except agent.AgentError as e:
        return err(str(e), 502)
    return ok(**r)


@app.route("/api/agent/stream", methods=["POST"])
def api_agent_stream():
    """流式对话：SSE 把思考、工具调用、正文增量一路推给前端。"""
    d = request.get_json(force=True) or {}
    msgs = d.get("messages") or []
    if not isinstance(msgs, list) or not msgs:
        return err("没有对话内容")
    clean = []
    for m in msgs[-40:]:
        role = m.get("role")
        if role in ("user", "assistant") and (m.get("content") or "").strip():
            clean.append({"role": role, "content": str(m["content"])[:40000]})
    if not clean:
        return err("没有有效的对话内容")

    def gen():
        try:
            for ev in agent.chat_stream(clean):
                yield "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n"
        except Exception as e:                        # noqa: BLE001
            yield "data: " + json.dumps(
                {"type": "error", "message": f"服务端异常：{e}"},
                ensure_ascii=False) + "\n\n"
        yield "data: [DONE]\n\n"

    resp = Response(gen(), mimetype="text/event-stream")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


@app.route("/api/agent/config", methods=["POST"])
def api_agent_config():
    d = request.get_json(force=True) or {}
    # 各家 Key 前缀不同（DeepSeek/Kimi/智谱是 sk-，百度是 bce-v3/），
    # 只拦明显不对的短串
    k = str(d.get("key") or "").strip()
    if k and len(k) < 12:
        return err("Key 看起来太短，核对一下")
    agent.save_config(d)
    paths.clear_cache()
    return ok(**agent.status())


# ============================================================
# AI 对话历史
# ============================================================

@app.route("/api/agent/chats")
def api_chats():
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, title, created_at, updated_at,"
        " length(messages) AS size FROM agent_chat"
        " ORDER BY updated_at DESC LIMIT 100").fetchall()
    return ok(items=[dict(r) for r in rows])


@app.route("/api/agent/chats", methods=["POST"])
def api_chat_new():
    conn = db.get_conn()
    d = request.get_json(force=True) or {}
    cid = conn.execute(
        "INSERT INTO agent_chat (title, messages) VALUES (?, '[]')",
        ((d.get("title") or "新对话").strip(),)).lastrowid
    conn.commit()
    return ok(id=cid, title=d.get("title") or "新对话")


@app.route("/api/agent/chats/<int:cid>", methods=["GET", "PUT", "DELETE"])
def api_chat_item(cid):
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM agent_chat WHERE id=?", (cid,)).fetchone()
    if request.method == "DELETE":
        conn.execute("DELETE FROM agent_chat WHERE id=?", (cid,))
        conn.commit()
        return ok()
    if not row:
        return err("对话不存在", 404)
    if request.method == "GET":
        try:
            msgs = json.loads(row["messages"] or "[]")
        except ValueError:
            msgs = []
        return ok(id=row["id"], title=row["title"], messages=msgs,
                  created_at=row["created_at"], updated_at=row["updated_at"])

    d = request.get_json(force=True) or {}
    msgs = d.get("messages")
    if msgs is not None:
        if not isinstance(msgs, list):
            return err("messages 要是数组")
        conn.execute("UPDATE agent_chat SET messages=?,"
                     " updated_at=datetime('now','localtime') WHERE id=?",
                     (json.dumps(msgs, ensure_ascii=False)[:2000000], cid))
    if d.get("title") is not None:
        conn.execute("UPDATE agent_chat SET title=? WHERE id=?",
                     ((d["title"] or "").strip()[:120], cid))
    conn.commit()
    return ok()


# ============================================================
# 设置
# ============================================================

@app.route("/api/settings")
def api_settings():
    cfg = paths.config() or {}
    ai = agent.status()
    return ok(
        basic={
            "org_name": paths.setting("org_name") or "",
            "legacy_root": paths.legacy_root(),
            "skill_dir": paths.skill_dir(),
            "port": paths.port(),
            "data_dir": paths.DATA_DIR,
            "app_dir": paths.APP_DIR,
        },
        ai=ai,
        about={
            "name": paths.APP_NAME,
            "sub": paths.APP_SUB,
            "version": paths.VERSION,
            "repo": paths.REPO_URL,
            "license": "MIT",
        })


@app.route("/api/settings/basic", methods=["POST"])
def api_settings_basic():
    d = request.get_json(force=True) or {}
    cfg = paths.config() or {}
    if not isinstance(cfg, dict):
        cfg = {}
    changed = []
    for k in ("org_name", "legacy_root", "skill_dir"):
        if k in d:
            v = (d.get(k) or "").strip()
            if v:
                cfg[k] = v
            else:
                cfg.pop(k, None)
            changed.append(k)
    if "port" in d:
        try:
            p = int(d["port"])
            if not (1024 <= p <= 65535):
                return err("端口要在 1024–65535 之间")
            cfg["port"] = p
            changed.append("port")
        except (TypeError, ValueError):
            return err("端口要是数字")
    os.makedirs(paths.DATA_DIR, exist_ok=True)
    tmp = paths.CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, paths.CONFIG_PATH)
    paths.clear_cache()
    return ok(changed=changed, port=paths.port())


@app.route("/api/settings/test-ai", methods=["POST"])
def api_settings_test_ai():
    """用当前配置发一次最小请求，验证 Key 和模型通不通。"""
    try:
        r = agent.chat([{"role": "user", "content": "只回复两个字：可以"}],
                       max_rounds=1)
    except agent.AgentError as e:
        return err(str(e), 502)
    return ok(reply=(r.get("reply") or "")[:60],
              model=r.get("model"), usage=r.get("usage"))


# ============ 静态 ============
@app.route("/")
def index():
    return send_from_directory(WEB, "index.html")


@app.route("/<path:fn>")
def static_files(fn):
    return send_from_directory(WEB, fn)


@app.route("/api/meta")
def api_meta():
    conn = db.get_conn()
    n_proj = conn.execute("SELECT COUNT(*) c FROM project WHERE deleted_at IS NULL").fetchone()["c"]
    n_doc = conn.execute("SELECT COUNT(*) c FROM doc WHERE deleted_at IS NULL").fetchone()["c"]
    n_ver = conn.execute("SELECT COUNT(*) c FROM version WHERE deleted_at IS NULL").fetchone()["c"]
    n_legacy = conn.execute(
        "SELECT COUNT(*) c FROM legacy_file WHERE text_ok=1"
    ).fetchone()["c"]
    n_conf = conn.execute(
        "SELECT COUNT(*) c FROM conflict WHERE status='open'"
    ).fetchone()["c"]
    n_snip = conn.execute("SELECT COUNT(*) c FROM snippet").fetchone()["c"]
    n_tag = conn.execute("SELECT COUNT(*) c FROM tag").fetchone()["c"]
    return ok(paths=paths.describe(), org=(paths.setting("org_name") or ""),
              stats={
        "projects": n_proj, "docs": n_doc, "versions": n_ver,
        "legacy": n_legacy, "conflicts": n_conf,
        "snippets": n_snip, "tags": n_tag,
    }, web=webfetch.status())


# ============ 项目 ============
@app.route("/api/projects")
def api_projects():
    conn = db.get_conn()
    rows = conn.execute("""
        SELECT p.*,
               (SELECT COUNT(*) FROM doc d WHERE d.project_id=p.id
                  AND d.deleted_at IS NULL) AS doc_count,
               (SELECT COUNT(*) FROM material m WHERE m.project_id=p.id) AS mat_count,
               (SELECT COUNT(*) FROM conflict c
                 WHERE c.project_id=p.id AND c.status='open') AS conflict_count
        FROM project p WHERE p.deleted_at IS NULL
        ORDER BY p.doc_date DESC, p.id DESC
    """).fetchall()
    return ok(projects=[dict(r) for r in rows])


@app.route("/api/projects", methods=["POST"])
def api_project_create():
    d = request.get_json(force=True)
    name = (d.get("name") or "").strip()
    if not name:
        return err("项目名不能为空")
    doc_date = (d.get("doc_date") or "").strip()
    conn = db.get_conn()
    cur = conn.execute(
        "INSERT INTO project (name, doc_date, source, note) VALUES (?,?,?,?)",
        (name, doc_date, d.get("source", "new"), d.get("note", "")),
    )
    conn.commit()
    return ok(id=cur.lastrowid)


@app.route("/api/projects/<int:pid>")
def api_project(pid):
    conn = db.get_conn()
    p = conn.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
    if not p:
        return err("项目不存在", 404)
    docs = conn.execute(
        """SELECT d.*,
                  (SELECT COUNT(*) FROM version v WHERE v.doc_id=d.id
                     AND v.deleted_at IS NULL) AS ver_count,
                  (SELECT MAX(n) FROM version v WHERE v.doc_id=d.id
                     AND v.deleted_at IS NULL) AS last_n
           FROM doc d WHERE d.project_id=? AND d.deleted_at IS NULL
           ORDER BY d.is_main DESC, d.id""",
        (pid,),
    ).fetchall()
    return ok(project=dict(p), docs=[dict(r) for r in docs])


@app.route("/api/projects/<int:pid>", methods=["DELETE"])
def api_project_delete(pid):
    """移入回收站（软删除），可还原。"""
    conn = db.get_conn()
    conn.execute("UPDATE project SET deleted_at=datetime('now','localtime') "
                 "WHERE id=?", (pid,))
    conn.execute("UPDATE doc SET deleted_at=datetime('now','localtime') "
                 "WHERE project_id=? AND deleted_at IS NULL", (pid,))
    conn.execute(
        "UPDATE version SET deleted_at=datetime('now','localtime') "
        "WHERE doc_id IN (SELECT id FROM doc WHERE project_id=?) "
        "AND deleted_at IS NULL", (pid,))
    conn.commit()
    return ok()


# ============ 稿件 ============
@app.route("/api/docs", methods=["POST"])
def api_doc_create():
    d = request.get_json(force=True)
    pid = d.get("project_id")
    title = (d.get("title") or "").strip()
    if not pid or not title:
        return err("缺少 project_id 或 title")
    conn = db.get_conn()
    cur = conn.execute(
        """INSERT INTO doc (project_id, title, doc_type, is_main, parent_doc_id,
                            parent_version_id)
           VALUES (?,?,?,?,?,?)""",
        (pid, title, d.get("doc_type", ""),
         1 if d.get("is_main", True) else 0,
         d.get("parent_doc_id"), d.get("parent_version_id")),
    )
    doc_id = cur.lastrowid
    # 建空 v1
    conn.execute(
        """INSERT INTO version (doc_id, n, body, source, char_count)
           VALUES (?,?,?,?,?)""",
        (doc_id, 1, d.get("body", ""), d.get("source", "manual"),
         len(d.get("body", ""))),
    )
    conn.commit()
    return ok(id=doc_id)


@app.route("/api/docs/<int:did>", methods=["GET", "DELETE"])
def api_doc(did):
    conn = db.get_conn()
    d = conn.execute("SELECT * FROM doc WHERE id=?", (did,)).fetchone()
    if not d:
        return err("稿件不存在", 404)
    if request.method == "DELETE":
        # 移入回收站：稿件与其下版本一起软删，可还原
        conn.execute("UPDATE doc SET deleted_at=datetime('now','localtime') "
                     "WHERE id=?", (did,))
        conn.execute("UPDATE version SET deleted_at=datetime('now','localtime') "
                     "WHERE doc_id=? AND deleted_at IS NULL", (did,))
        conn.commit()
        return ok(trashed=True)
    versions = conn.execute(
        "SELECT id,n,source,char_count,note,created_at,fmt FROM version "
        "WHERE doc_id=? AND deleted_at IS NULL ORDER BY n", (did,)
    ).fetchall()

    # 自愈：若某版（非首版）没有任何改动记录，说明改动链断了
    # （历史删除遗留、或早期数据迁移导致），就地重算一次。
    if len(versions) > 1:
        ids = [v["id"] for v in versions]
        qs = ",".join("?" * len(ids))
        have = {r["version_id"] for r in conn.execute(
            "SELECT DISTINCT version_id FROM change WHERE version_id IN (%s)" % qs,
            ids)}
        missing = [v for v in versions[1:] if v["id"] not in have]
        if missing:
            rebuild_doc_changes(conn, did)

    return ok(doc=dict(d), versions=[dict(r) for r in versions])


# ============ 草稿：自动保存正在编辑的内容 ============
# 为什么不直接自动生成版本：版本链是「有意义的节点」，每 1.5 秒一条会把链淹掉。
# 草稿是覆盖式的，每稿只留最新一份，用来防刷新/断电丢失。

@app.route("/api/docs/<int:did>/draft", methods=["GET", "POST"])
def api_draft(did):
    conn = db.get_conn()
    doc = conn.execute("SELECT id FROM doc WHERE id=?", (did,)).fetchone()
    if not doc:
        return err("稿件不存在", 404)

    if request.method == "GET":
        d = conn.execute("SELECT * FROM draft WHERE doc_id=?", (did,)).fetchone()
        return ok(draft=dict(d) if d else None)

    data = request.get_json(force=True)
    body = data.get("body", "")
    base = data.get("base_ver")
    conn.execute(
        """INSERT INTO draft (doc_id, base_ver, body, dirty, updated_at)
           VALUES (?,?,?,1,datetime('now','localtime'))
           ON CONFLICT(doc_id) DO UPDATE SET
             base_ver=excluded.base_ver, body=excluded.body,
             dirty=1, updated_at=excluded.updated_at""",
        (did, base, body))
    conn.commit()
    row = conn.execute("SELECT updated_at FROM draft WHERE doc_id=?",
                       (did,)).fetchone()
    return ok(saved_at=row["updated_at"])


@app.route("/api/docs/<int:did>/draft", methods=["DELETE"])
def api_draft_drop(did):
    conn = db.get_conn()
    conn.execute("DELETE FROM draft WHERE doc_id=?", (did,))
    conn.commit()
    return ok()


@app.route("/api/drafts")
def api_drafts():
    """有未定版草稿的稿件列表。"""
    conn = db.get_conn()
    rows = conn.execute(
        """SELECT d.doc_id, d.base_ver, d.updated_at,
                  LENGTH(d.body) AS len, dd.title, dd.project_id
           FROM draft d JOIN doc dd ON dd.id = d.doc_id
           WHERE d.dirty = 1 ORDER BY d.updated_at DESC""").fetchall()
    return ok(drafts=[dict(r) for r in rows])


# ============ 版本 ============
@app.route("/api/versions/<int:vid>")
def api_version(vid):
    conn = db.get_conn()
    v = conn.execute("SELECT * FROM version WHERE id=?", (vid,)).fetchone()
    if not v:
        return err("版本不存在", 404)
    return ok(version=dict(v))


@app.route("/api/docs/<int:did>/versions", methods=["POST"])
def api_version_save(did):
    """保存版本。

    v1 在建稿时已经生成（空正文）。因此首次保存（编辑器有内容、v1 为空）
    应直接填充 v1，而不是再建 v2——否则用户会看到 v1、v2 两版几乎相同。
    """
    d = request.get_json(force=True)
    body = d.get("body", "")
    mode = (d.get("mode") or "").strip()   # 空=改当前版；new=另存为新版本
    conn = db.get_conn()
    last = conn.execute(
        "SELECT * FROM version WHERE doc_id=? AND deleted_at IS NULL "
        "ORDER BY n DESC LIMIT 1", (did,)
    ).fetchone()
    plain_len = len(mdconv.strip_md(body))

    # ① 保存当前版本：原地更新最新一版，再拿它跟上一版重算 diff。
    #    不新建版本节点——这是「保存」，不是「存档」。
    if mode != "new" and last:
        prev = conn.execute(
            "SELECT * FROM version WHERE doc_id=? AND deleted_at IS NULL "
            "AND n < ? ORDER BY n DESC LIMIT 1", (did, last["n"])).fetchone()
        conn.execute(
            """UPDATE version SET body=?, source=?, char_count=?, note=?, fmt='md'
               WHERE id=?""",
            (body, d.get("source", "manual"), plain_len,
             d.get("note", last["note"] or ""), last["id"]),
        )
        reindex_version_fts(last["id"], body)
        changes = []
        if prev and prev["body"]:
            changes = differ.diff_versions(prev["body"], body)
            record_changes(last["id"], prev["id"], changes)
        conn.commit()
        return ok(id=last["id"], n=last["n"], changes=len(changes),
                  stat=differ.summarize(changes) if changes else {},
                  updated=True)

    # 首次保存：只有一版且正文为空/与当前相同 → 原地更新
    if last and last["n"] == 1 and not (last["body"] or "").strip() and body.strip():
        conn.execute(
            """UPDATE version SET body=?, source=?, char_count=?, note=?, fmt='md',
                                  created_at=datetime('now','localtime')
               WHERE id=?""",
            (body, d.get("source", "manual"), plain_len,
             d.get("note", ""), last["id"]),
        )
        reindex_version_fts(last["id"], body)
        conn.commit()
        return ok(id=last["id"], n=1, changes=0, stat={}, updated=True)

    n = (last["n"] + 1) if last else 1
    cur = conn.execute(
        """INSERT INTO version (doc_id, n, body, source, char_count, note, fmt)
           VALUES (?,?,?,?,?,?,'md')""",
        (did, n, body, d.get("source", "manual"), plain_len,
         d.get("note", "")),
    )
    vid = cur.lastrowid

    changes = []
    if last and last["body"]:
        changes = differ.diff_versions(last["body"], body)
        record_changes(vid, last["id"], changes)
    reindex_version_fts(vid, body)
    conn.commit()
    return ok(id=vid, n=n, changes=len(changes),
              stat=differ.summarize(changes) if changes else {})


@app.route("/api/docs/<int:did>/versions/import", methods=["POST"])
def api_version_import(did):
    """把文件导入成版本，可指定插在第几版之后。

    at 为空 = 追加到末尾；at=N = 插到 vN 之后，原来的 vN+1 及以后依次后移，
    版本号与版本链的 diff 关系全部重算。
    """
    conn = db.get_conn()
    doc = conn.execute("SELECT * FROM doc WHERE id=?", (did,)).fetchone()
    if not doc:
        return err("稿件不存在", 404)

    d = request.get_json(force=True) or {}
    raw_items = d.get("items")
    if not raw_items:
        return err("没有可导入的文件")
    at = d.get("at")           # None / 0 = 末尾，N = 插到 vN 之后

    rows = conn.execute(
        "SELECT * FROM version WHERE doc_id=? AND deleted_at IS NULL "
        "ORDER BY n", (did,)).fetchall()
    versions = [dict(r) for r in rows]

    # 目标插入位置：版本列表下标
    if at in (None, "", 0, "0"):
        pos = len(versions)
    else:
        pos = int(at)
        if pos < 0 or pos > len(versions):
            return err("插入位置超出范围")

    imported = []
    for it in raw_items:
        body = (it.get("body") or "").strip()
        if not body:
            continue
        imported.append({
            "body": body,
            "note": (it.get("note") or "").strip(),
            "source": it.get("source") or "import",
            "fmt": it.get("fmt") or "md",
        })
    if not imported:
        return err("这些文件里没有可用正文")

    # 先给被顶开的版本腾地方：从后往前加 n，避免唯一约束冲突
    tail = versions[pos:]
    offset = len(imported)
    for v in reversed(tail):
        conn.execute("UPDATE version SET n=? WHERE id=?", (v["n"] + offset, v["id"]))

    # 插入新版本，n 从 pos+1 开始
    base = (versions[pos - 1]["n"] if pos > 0 else 0)
    new_ids = []
    for i, item in enumerate(imported, 1):
        plain_len = len(mdconv.strip_md(item["body"])) if item["fmt"] == "md" \
            else len(item["body"])
        cur = conn.execute(
            """INSERT INTO version (doc_id, n, body, source, char_count, note, fmt)
               VALUES (?,?,?,?,?,?,?)""",
            (did, base + i, item["body"], item["source"], plain_len,
             item["note"], item["fmt"]))
        new_ids.append(cur.lastrowid)

    # 全部重排成 v1..vN，再整体重建 diff 关系
    all_rows = conn.execute(
        "SELECT id FROM version WHERE doc_id=? ORDER BY n", (did,)).fetchall()
    for idx, r in enumerate(all_rows, 1):
        conn.execute("UPDATE version SET n=? WHERE id=?", (idx, r["id"]))
    rebuild_doc_changes(conn, did)
    conn.commit()

    return ok(imported=len(new_ids), ids=new_ids,
              total=len(all_rows), at=pos)


@app.route("/api/versions/<int:vid>/note", methods=["PUT"])
def api_version_note(vid):
    """版本链上标注「这轮改了什么」。"""
    d = request.get_json(force=True)
    conn = db.get_conn()
    conn.execute("UPDATE version SET note=? WHERE id=?",
                 (d.get("note", ""), vid))
    conn.commit()
    return ok()


@app.route("/api/versions/<int:vid>", methods=["DELETE"])
def api_version_delete(vid):
    """删版本并重排剩余版本号，保证 v1..vN 连续。

    为什么要重排：删掉中间某版后如果直接跳号（如 1,2,4,5），
    版本链看上去像丢了数据，diff 的「上一版」也会错位。
    这里删完立即按顺序重编 n，并把 change 记录的 from_version_id 跟着修正。
    """
    _backup_before("del-version")
    conn = db.get_conn()
    row = conn.execute("SELECT doc_id FROM version WHERE id=?", (vid,)).fetchone()
    if not row:
        return err("版本不存在", 404)
    did = row["doc_id"]

    total = conn.execute(
        "SELECT COUNT(*) c FROM version WHERE doc_id=? AND deleted_at IS NULL",
        (did,)).fetchone()["c"]
    if total <= 1:
        return err("只剩一个版本，不能删；可删整篇稿")

    try:
        conn.execute("BEGIN")
        # 软删除的版本仍占着 UNIQUE(doc_id,n)。先把它的 n 挪到一个
        # 负数区间，既不与在用版本冲突，还原时也能看出来需要重编。
        conn.execute(
            "UPDATE version SET deleted_at=datetime('now','localtime'), "
            "n = -id WHERE id=?", (vid,))
        # 重排：只给未删除的版本按顺序编 1..N
        rows = conn.execute(
            "SELECT id, n FROM version WHERE doc_id=? AND deleted_at IS NULL "
            "ORDER BY n", (did,)).fetchall()
        # 先挪到临时大值，避开 UNIQUE(doc_id,n) 冲突
        for i, r in enumerate(rows):
            conn.execute("UPDATE version SET n=? WHERE id=?",
                         (100000 + i, r["id"]))
        for i, r in enumerate(rows):
            conn.execute("UPDATE version SET n=? WHERE id=?",
                         (i + 1, r["id"]))
        # 已软删的版本保持负数编号（不进版本链、不参与重排），
        # 但要确保它们的 n 不会落在正数区间
        conn.execute(
            "UPDATE version SET n = -id WHERE doc_id=? "
            "AND deleted_at IS NOT NULL AND n > 0", (did,))
        conn.commit()
    except Exception as e:
        conn.rollback()
        return err("删除失败：%s" % e, 500)

    # 全量重算改动链。
    # 为什么不能「已有就跳过」：删掉中间某版后，它后面那一版的
    # from_version_id 指向的是已删除的版本，旧记录虽然是「存在」的，
    # 但基线已经失效；不重算就会出现「编号连续、改动链断裂」——
    # 版本条目上什么都不显示（2026-12-01 实测踩到）。
    n_fixed = rebuild_doc_changes(conn, did)

    total = conn.execute("SELECT COUNT(*) c FROM version WHERE doc_id=?",
                         (did,)).fetchone()["c"]
    return ok(renumbered=total, changes_rebuilt=n_fixed)


@app.route("/api/versions/<int:vid>/changes")
def api_version_changes(vid):
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT * FROM change WHERE version_id=? ORDER BY seq", (vid,)
    ).fetchall()
    stat = {}
    for r in rows:
        stat[r["kind"]] = stat.get(r["kind"], 0) + 1
    stat["合计"] = len(rows)
    return ok(changes=[dict(r) for r in rows], stat=stat)


@app.route("/api/diff")
def api_diff():
    """任意两版对比。"""
    a, b = request.args.get("a"), request.args.get("b")
    if not a or not b:
        return err("需要 a 与 b 两个版本 id")
    conn = db.get_conn()
    va = conn.execute("SELECT * FROM version WHERE id=?", (int(a),)).fetchone()
    vb = conn.execute("SELECT * FROM version WHERE id=?", (int(b),)).fetchone()
    if not va or not vb:
        return err("版本不存在", 404)
    changes = differ.diff_versions(va["body"], vb["body"])
    return ok(changes=changes, stat=differ.summarize(changes),
              from_n=va["n"], to_n=vb["n"])


# ============ 素材 ============
@app.route("/api/projects/<int:pid>/materials")
def api_materials(pid):
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT * FROM material WHERE project_id=? ORDER BY seq, id", (pid,)
    ).fetchall()
    confs = conn.execute(
        "SELECT * FROM conflict WHERE project_id=? ORDER BY status, id", (pid,)
    ).fetchall()
    return ok(materials=[dict(r) for r in rows],
              conflicts=[dict(r) for r in confs])


@app.route("/api/projects/<int:pid>/materials/preview", methods=["POST"])
def api_material_preview(pid):
    """只切分不写库，返回切块预览供用户确认/调整。"""
    d = request.get_json(force=True) or {}
    path = d.get("path") or ""
    text = d.get("text")
    src = path
    if text is None:
        path, why = _safe_path(path)
        if not path:
            return err(why, 403)
        if not os.path.isfile(path):
            return err("文件不存在")
        text, method = extract.extract_text(path)
        if not text:
            return err("无法提取正文")
    else:
        method = "pasted"
    items = mat.split_materials(text, src)
    return ok(items=[{"section": sec, "content": body, "line": ln}
                     for sec, body, ln in items],
              method=method, src=os.path.basename(src) if src else "",
              source_file=src, total=len(items))


@app.route("/api/projects/<int:pid>/materials/commit", methods=["POST"])
def api_material_commit(pid):
    """用户确认过的切块直接入库（可带人工调整与来源标注）。"""
    d = request.get_json(force=True) or {}
    items = d.get("items") or []
    src = d.get("source_file") or ""
    label = (d.get("source_label") or "").strip()
    rows = []
    for it in items:
        body = (it.get("content") or "").strip()
        if not body:
            continue
        rows.append((it.get("section") or "", body, it.get("line") or 0,
                     (it.get("source") or label or src or "")))
    if not rows:
        return err("没有可入库的条目")

    conn = db.get_conn()
    base_seq = conn.execute(
        "SELECT COALESCE(MAX(seq),0) m FROM material WHERE project_id=?", (pid,)
    ).fetchone()["m"]
    for i, (sec, body, ln, source) in enumerate(rows, 1):
        conn.execute(
            """INSERT INTO material
               (project_id, section, content, source_file, source_line, seq)
               VALUES (?,?,?,?,?,?)""",
            (pid, sec, body, source or src, ln, base_seq + i))
    conn.commit()
    n_conf = rebuild_conflicts(pid)
    return ok(imported=len(rows), conflicts=n_conf)


@app.route("/api/projects/<int:pid>/materials/import", methods=["POST"])
def api_material_import(pid):
    """从文件导入素材：自动切分 + 检测口径冲突。"""
    d = request.get_json(force=True)
    path = d.get("path") or ""
    text = d.get("text")
    src = path
    if text is None:
        path, why = _safe_path(path)
        if not path:
            return err(why, 403)
        if not os.path.isfile(path):
            return err("文件不存在")
        text, method = extract.extract_text(path)
        if not text:
            return err("无法提取正文")
    else:
        method = "pasted"

    items = mat.split_materials(text, src)
    if not items:
        return err("未切出素材条目")

    conn = db.get_conn()
    base_seq = conn.execute(
        "SELECT COALESCE(MAX(seq),0) m FROM material WHERE project_id=?", (pid,)
    ).fetchone()["m"]
    for i, (sec, body, ln) in enumerate(items):
        conn.execute(
            """INSERT INTO material
               (project_id, section, content, source_file, source_line, seq)
               VALUES (?,?,?,?,?,?)""",
            (pid, sec, body, src, ln, base_seq + i + 1),
        )
    conn.commit()
    n_conf = rebuild_conflicts(pid)
    return ok(imported=len(items), method=method, conflicts=n_conf)


@app.route("/api/upload", methods=["POST"])
def api_upload():
    """浏览器拖上来的文件：存到临时目录，返回路径交给后续导入流程。

    走 multipart 是因为浏览器拖拽拿到的是 File 对象，
    拿不到本机绝对路径（安全限制）。
    """
    files = request.files.getlist("files")
    if not files:
        return err("没有收到文件")
    up_dir = os.path.join(paths.DATA_DIR, "uploads")
    os.makedirs(up_dir, exist_ok=True)
    saved = []
    for f in files:
        name = os.path.basename(f.filename or "file")
        if not name:
            continue
        safe = re.sub(r"[^\w.\u4e00-\u9fa5\-]+", "_", name)[:120]
        dest = os.path.join(up_dir, safe)
        base, ext = os.path.splitext(dest)
        i = 1
        while os.path.exists(dest):
            dest = f"{base}_{i}{ext}"
            i += 1
        f.save(dest)
        saved.append({"name": name, "path": dest,
                      "size": os.path.getsize(dest)})
    if not saved:
        return err("文件名为空")
    return ok(files=saved)


@app.route("/api/docs/<int:did>/versions/import/upload", methods=["POST"])
def api_version_import_upload(did):
    """拖拽导入版本：接收文件 → 抽正文 → 转 md → 建成版本。

    表单字段：files（多文件）、at（插到第几版之后，空=末尾）、
    each（1=每个文件各成一版，0=全部合成一版）
    """
    files = request.files.getlist("files")
    if not files:
        return err("没有收到文件")
    at = request.form.get("at") or ""
    each = request.form.get("each") == "1"

    tmpdir = tempfile.mkdtemp(prefix="wenmo-ver-")
    items = []
    skipped = []
    try:
        for f in files:
            name = os.path.basename(f.filename or "file")
            dest = os.path.join(tmpdir, name)
            f.save(dest)
            try:
                text, method = extract.extract_text(dest)
            except Exception as e:                     # noqa: BLE001
                skipped.append({"name": name, "why": str(e)[:60]})
                continue
            if not text or not text.strip():
                skipped.append({"name": name, "why": "抽不出正文"})
                continue
            md, stat = mdimport.to_markdown(text)
            items.append({
                "body": md,
                "note": f"从 {name} 导入",
                "source": "import",
                "fmt": "md",
                "name": name,
                "stat": stat,
                "method": method,
            })
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    if not items:
        return err("这些文件都抽不出正文" +
                   ("：" + "；".join(f"{s['name']}（{s['why']}）"
                                    for s in skipped[:3]) if skipped else ""))

    if each:
        payload = [{"body": it["body"], "note": it["note"],
                    "source": it["source"]} for it in items]
    else:
        body = "\n\n".join(it["body"] for it in items)
        note = "从 " + "、".join(it["name"] for it in items[:3])
        if len(items) > 3:
            note += f" 等 {len(items)} 个文件"
        note += " 合并导入"
        payload = [{"body": body, "note": note, "source": "import"}]

    # 复用插入逻辑
    with app.test_request_context(json={"items": payload, "at": at}):
        resp = api_version_import(did)
    data = resp.get_json()
    if data.get("ok"):
        data["files"] = [it["name"] for it in items]
        data["skipped"] = skipped
        data["stat"] = [it["stat"] for it in items]
    return jsonify(data)


@app.route("/api/materials/<int:mid>", methods=["PUT", "DELETE"])
def api_material_edit(mid):
    conn = db.get_conn()
    if request.method == "DELETE":
        conn.execute("DELETE FROM material WHERE id=?", (mid,))
        conn.commit()
        return ok()
    d = request.get_json(force=True)
    conn.execute(
        "UPDATE material SET content=?, section=? WHERE id=?",
        (d.get("content", ""), d.get("section", ""), mid),
    )
    conn.commit()
    p = conn.execute("SELECT project_id FROM material WHERE id=?",
                     (mid,)).fetchone()
    if p:
        rebuild_conflicts(p["project_id"])
    return ok()


@app.route("/api/materials", methods=["POST"])
def api_material_add():
    """手工补一条素材（框选原文存条目）。"""
    d = request.get_json(force=True)
    pid = d.get("project_id")
    content = (d.get("content") or "").strip()
    if not pid or not content:
        return err("缺少 project_id 或 content")
    conn = db.get_conn()
    seq = conn.execute(
        "SELECT COALESCE(MAX(seq),0)+1 s FROM material WHERE project_id=?", (pid,)
    ).fetchone()["s"]
    conn.execute(
        """INSERT INTO material
           (project_id, section, content, source_file, source_line, seq)
           VALUES (?,?,?,?,?,?)""",
        (pid, d.get("section", "手工补充"), content,
         d.get("source_file"), d.get("source_line"), seq),
    )
    conn.commit()
    rebuild_conflicts(pid)
    return ok()


def rebuild_conflicts(pid):
    """重建某项目的口径冲突表。"""
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, content FROM material WHERE project_id=?", (pid,)
    ).fetchall()
    mats = [(r["id"], r["content"]) for r in rows]

    old = {
        r["signature"]: r
        for r in conn.execute(
            "SELECT * FROM conflict WHERE project_id=?", (pid,)
        ).fetchall()
    }
    conn.execute("DELETE FROM conflict WHERE project_id=?", (pid,))

    found = mat.detect_conflicts(mats)
    n = 0
    for c in found:
        prev = old.get(c["signature"])
        status = prev["status"] if prev else "open"
        chosen = prev["chosen"] if prev else None
        conn.execute(
            """INSERT INTO conflict
               (project_id, signature, values_json, material_ids, status, chosen)
               VALUES (?,?,?,?,?,?)""",
            (pid, c["signature"], json.dumps(c["values"], ensure_ascii=False),
             ",".join(str(x) for x in c["material_ids"]), status, chosen),
        )
        if status == "open":
            n += 1
    conn.commit()
    return n


@app.route("/api/conflicts/<int:cid>", methods=["PUT"])
def api_conflict_settle(cid):
    """定夺口径：settled 或退回 open。"""
    d = request.get_json(force=True)
    status = d.get("status", "settled")
    chosen = d.get("chosen")
    if status == "settled" and not chosen:
        return err("定夺口径必须选定一个值")
    conn = db.get_conn()
    conn.execute(
        "UPDATE conflict SET status=?, chosen=? WHERE id=?",
        (status, chosen, cid),
    )
    conn.commit()
    return ok()


# ============ 导出（含刚性拦截） ============
@app.route("/api/versions/<int:vid>/guard")
def api_export_guard(vid):
    """导出前检查：口径冲突是否全部定夺。"""
    conn = db.get_conn()
    v = conn.execute("SELECT * FROM version WHERE id=?", (vid,)).fetchone()
    if not v:
        return err("版本不存在", 404)
    doc = conn.execute("SELECT * FROM doc WHERE id=?", (v["doc_id"],)).fetchone()
    pid = doc["project_id"]

    confs = conn.execute(
        "SELECT * FROM conflict WHERE project_id=? AND status='open'", (pid,)
    ).fetchall()
    blockers = []
    if confs:
        blockers.append({
            "type": "conflict",
            "message": f"{len(confs)} 处口径冲突未定夺",
            "items": [dict(c) for c in confs],
        })
    return ok(passed=not blockers, blockers=blockers)


@app.route("/api/versions/<int:vid>/export/md")
def api_export_md(vid):
    """过程稿导出：Markdown 原样。"""
    conn = db.get_conn()
    v = conn.execute("SELECT * FROM version WHERE id=?", (vid,)).fetchone()
    if not v:
        return err("版本不存在", 404)
    body = v["body"] or ""
    style = request.args.get("quote", "corner")
    if style == "full":
        body = body.replace("「", "\u201c").replace("」", "\u201d")
    doc = conn.execute("SELECT * FROM doc WHERE id=?", (v["doc_id"],)).fetchone()
    title = re.sub(r"[\\/:*?\"<>|]", "_", (doc["title"] if doc else "文稿"))
    buf = io.BytesIO(body.encode("utf-8"))
    buf.seek(0)
    return send_file(buf, mimetype="text/markdown; charset=utf-8",
                     as_attachment=True,
                     download_name=f"{title}-v{v['n']}.md")


@app.route("/api/versions/<int:vid>/export/txt")
def api_export_txt(vid):
    """纯文本导出（去 md 标记），兼容旧习惯。"""
    conn = db.get_conn()
    v = conn.execute("SELECT * FROM version WHERE id=?", (vid,)).fetchone()
    if not v:
        return err("版本不存在", 404)
    body = mdconv.strip_md(v["body"] or "")
    if request.args.get("quote") == "full":
        body = body.replace("「", "\u201c").replace("」", "\u201d")
    buf = io.BytesIO(body.encode("utf-8"))
    buf.seek(0)
    return send_file(buf, mimetype="text/plain; charset=utf-8",
                     as_attachment=True, download_name=f"v{v['n']}.txt")


@app.route("/api/versions/<int:vid>/export/docx")
def api_export_docx(vid):
    conn = db.get_conn()
    v = conn.execute("SELECT * FROM version WHERE id=?", (vid,)).fetchone()
    if not v:
        return err("版本不存在", 404)
    doc = conn.execute("SELECT * FROM doc WHERE id=?", (v["doc_id"],)).fetchone()

    blockers = []
    confs = conn.execute(
        "SELECT * FROM conflict WHERE project_id=? AND status='open'",
        (doc["project_id"],),
    ).fetchall()
    if confs:
        blockers.append(f"{len(confs)} 处口径冲突未定夺")

    if blockers:
        return err("导出被拦截：" + "；".join(blockers), 409)

    try:
        body = v["body"] or ""
        if (v["fmt"] or "md") == "text":
            # 存量纯文本：原样当段落，不解析 md 符号
            body = "\n".join(
                ("# " + ln) if i == 0 else ln
                for i, ln in enumerate(body.split("\n")) if ln.strip())
        fmt = mdconv.normalize_format(paths.setting("docx") or {})
        data = mdconv.to_docx(doc["title"], body, fmt=fmt)
    except Exception as e:
        return err(f"生成 docx 失败：{e}", 500)

    return send_file(
        io.BytesIO(data),
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        as_attachment=True,
        download_name=f"{doc['title']}-v{v['n']}.docx",
    )


# ============ 素材包导出（拿给 DSH 写稿） ============
@app.route("/api/projects/<int:pid>/materialpack/<int:did>")
def api_material_pack(pid, did):
    """按 01_素材包.md 格式导出素材包，供拿去与 DSH 对话写稿。"""
    conn = db.get_conn()
    proj = conn.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
    doc = conn.execute("SELECT * FROM doc WHERE id=?", (did,)).fetchone()
    if not proj or not doc:
        return err("项目或稿件不存在", 404)
    mats = conn.execute(
        "SELECT * FROM material WHERE project_id=? ORDER BY seq", (pid,)
    ).fetchall()
    confs = conn.execute(
        "SELECT * FROM conflict WHERE project_id=? ORDER BY status, id", (pid,)
    ).fetchall()

    L = []
    L.append(f"# {proj['name']}——素材包")
    L.append("")
    L.append(f"> 文种：{doc['doc_type'] or '待定'}　日期：{proj['doc_date'] or '待定'}")
    L.append("")
    L.append("---")
    L.append("")

    # 按 section 分组
    groups = {}
    for m in mats:
        groups.setdefault(m["section"] or "其他", []).append(m)
    for i, (sec, items) in enumerate(groups.items(), 1):
        L.append(f"## {i}. {sec}")
        L.append("")
        for m in items:
            L.append(f"- {m['content']}")
        L.append("")

    open_c = [c for c in confs if c["status"] == "open"]
    if open_c:
        L.append("## 口径存疑项（写稿前必须定夺，不得两说并存）")
        L.append("")
        for c in open_c:
            vals = json.loads(c["values_json"])
            L.append(f"- **{c['signature']}**：{' / '.join(vals)}")
        L.append("")

    body = "\n".join(L)
    buf = io.BytesIO(body.encode("utf-8"))
    buf.seek(0)
    return send_file(buf, mimetype="text/markdown; charset=utf-8",
                     as_attachment=True,
                     download_name=f"素材包-{proj['name']}.md")


# ============ 旧稿 ============
@app.route("/api/legacy/search")
def api_legacy_search():
    q = request.args.get("q", "").strip()
    if not q:
        return ok(results=[])
    return ok(results=index_legacy.search(q, int(request.args.get("limit", 30))))


@app.route("/api/legacy/find-folder", methods=["POST"])
def api_find_folder():
    """浏览器拿不到绝对路径，按文件夹名在常见位置里找。

    搜索顺序：配置的旧稿根目录 → 用户主目录下的常见文稿目录。
    找到多个时优先「名字完全匹配且里面有受支持的文档」那个。
    """
    d = request.get_json(force=True) or {}
    name = (d.get("name") or "").strip()
    sample = (d.get("sample") or "").strip()
    if not name or "/" in name or "\\" in name:
        return err("文件夹名不合法")

    roots = []
    cfg_root = paths.setting("legacy_root") or ""
    if cfg_root and os.path.isdir(cfg_root):
        roots.append(os.path.abspath(os.path.expanduser(cfg_root)))
    home = os.path.expanduser("~")
    for sub in ("Documents", "文档", "Desktop", "桌面", ""):
        p = os.path.join(home, sub) if sub else home
        if os.path.isdir(p) and p not in roots:
            roots.append(p)

    hits, seen = [], set()
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        # 限深度，别把整个主目录扫一遍
        base_depth = root.rstrip("/").count("/")
        for cur, dirs, files in os.walk(root):
            if cur.rstrip("/").count("/") - base_depth > 6:
                dirs[:] = []
                continue
            # 跳过隐藏目录与虚拟环境这类明显无关的
            dirs[:] = [x for x in dirs if not x.startswith(".")
                       and x not in ("node_modules", "Library", "__pycache__")]
            if os.path.basename(cur) != name:
                continue
            supported = [f for f in files
                         if os.path.splitext(f)[1].lower()
                         in (".docx", ".doc", ".wps", ".txt", ".md",
                             ".markdown", ".rtf")]
            if sample:
                # 有样本相对路径时，核对子结构对不对得上
                if not os.path.exists(os.path.join(cur, sample)):
                    continue
            if cur in {h[1] for h in hits}:
                continue
            hits.append((len(supported), cur))
            if len(hits) >= 8:
                break
        if len(hits) >= 8:
            break

    if not hits:
        return ok(path="", guess=name,
                  hint="没找到同名文件夹，请手动填完整路径")

    hits.sort(key=lambda x: -x[0])
    _pick_history.add(os.path.realpath(hits[0][1]))
    return ok(path=hits[0][1],
              candidates=[h[1] for h in hits[:5]])


@app.route("/api/legacy/projects")
def api_legacy_projects():
    ps = index_legacy.group_projects()
    q = request.args.get("q", "").strip()
    if q:
        ps = [p for p in ps if q in p["name"]]
    return ok(projects=ps[:80], total=len(ps))


@app.route("/api/legacy/file")
def api_legacy_file():
    """读旧稿正文（只读）。路径必须在允许范围内。"""
    path, why = _safe_path(request.args.get("path", ""))
    if not path:
        return err(why, 403)
    if not os.path.isfile(path):
        return err("文件不存在", 404)
    text, method = extract.extract_text(path)
    return ok(text=text, method=method,
              filename=os.path.basename(path))


# ============ 旧稿：整文件夹导入 = 一个项目 ============
TEXT_EXT = {".docx", ".doc", ".wps", ".txt", ".md", ".markdown", ".rtf"}
SKIP_DIRS = {"备份", "__MACOSX", "node_modules", ".git", ".venv"}


# ============ 破坏性操作前自动备份 ============
# 删项目是 ON DELETE CASCADE，一次误点全没；词库 replace 先删后插，
# 中途出错就空了。这些操作之前各存一份，出事了能捞回来。
_last_backup = {"t": 0.0}


def _backup_before(tag):
    """做一次备份，同一分钟内同类操作只备一次，避免连删时刷满磁盘。"""
    now = time.time()
    key = tag
    cache = _last_backup.setdefault("tags", {})
    if now - cache.get(key, 0) < 60:
        return ""
    try:
        path = backup.backup(f"pre-{tag}")
        cache[key] = now
        return os.path.basename(path) if path else ""
    except Exception as e:                                  # noqa: BLE001
        print(f"[backup] {tag} 备份失败：{e}")
        return ""


# ============ 路径安全 ============
# 能读哪些目录：旧稿根目录、上传临时目录、本次会话选过的文件夹。
# 不设白名单的话，AI 可以让 read_legacy 去读 config.json 里的 Key 再回显。
_pick_history = set()


def _allow_roots():
    roots = []
    lr = paths.setting("legacy_root") or ""
    if lr and os.path.isdir(lr):
        roots.append(os.path.abspath(os.path.expanduser(lr)))
    up = os.path.join(paths.DATA_DIR, "uploads")
    if os.path.isdir(up):
        roots.append(os.path.abspath(up))
    roots.extend(_pick_history)
    return roots


def _safe_path(path, extra_roots=None):
    """校验路径是否在允许范围内。返回 (绝对路径, 错误信息)。

    规则：真实路径（解析符号链接后）必须落在某个允许根目录之下，
    且不能是配置、密钥这类敏感文件。
    """
    if not path:
        return None, "路径为空"
    try:
        real = os.path.realpath(os.path.abspath(os.path.expanduser(str(path))))
    except (OSError, ValueError):
        return None, "路径不合法"

    # 敏感文件一律拒
    base = os.path.basename(real).lower()
    if base in ("config.json", "ai.json", "station.db", "station.db-wal",
                "station.db-shm") or base.startswith(".env"):
        return None, "不允许读取该文件"
    if os.sep + ".ssh" + os.sep in real or os.sep + ".aws" + os.sep in real:
        return None, "不允许读取该目录"

    roots = _allow_roots() + list(extra_roots or [])
    for r in roots:
        try:
            rr = os.path.realpath(r)
        except (OSError, ValueError):
            continue
        if real == rr or real.startswith(rr + os.sep):
            return real, ""
    return None, "路径不在允许范围内（需在旧稿根目录或上传目录下）"


def _safe_prompt(prompt, default="选择要导入的文件夹"):
    """把传入的提示语净化成安全字符串。

    macOS 走 osascript、Windows 走 PowerShell，两者都是把字符串拼进
    脚本源码里执行。prompt 来自请求体，含 " 或 ' 就能闭合字符串注入命令。
    这里只保留中英文数字空格和少量标点，并限长。
    """
    # 括号也去掉——PowerShell/AppleScript 里 () 能攒出子表达式
    p = re.sub(r"[^\w\u4e00-\u9fff ，。、：\-—！!？?]", "", str(prompt or ""))
    p = p.strip()[:40]
    return p or default


def _pick_folder_native(prompt):
    """各平台弹一次原生目录选择框，返回路径；选不到返回空串。"""
    prompt = _safe_prompt(prompt)
    if sys.platform == "darwin":
        cmd = ["osascript", "-e",
               f'POSIX path of (choose folder with prompt "{prompt}")']
    elif sys.platform == "win32":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
            f"$d.Description='{prompt}';"
            "$d.ShowNewFolderButton=$true;"
            "if($d.ShowDialog() -eq 'OK'){Write-Output $d.SelectedPath}"
        )
        cmd = ["powershell", "-NoProfile", "-Command", ps]
    else:
        # Linux：优先 zenity，其次 kdialog
        if shutil.which("zenity"):
            cmd = ["zenity", "--file-selection", "--directory",
                   f"--title={prompt}"]
        elif shutil.which("kdialog"):
            cmd = ["kdialog", "--getexistingdirectory", ".", "--title", prompt]
        else:
            return ""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""
    if r.returncode != 0:
        return ""
    return (r.stdout or "").strip().rstrip("/\\")


@app.route("/api/pick/folder", methods=["POST"])
def api_pick_folder():
    """弹原生目录选择框；系统不支持时前端退回手填路径。"""
    d = request.get_json(silent=True) or {}
    prompt = d.get("prompt") or "选择要导入的文件夹"
    path = _pick_folder_native(prompt)
    if not path:
        return err("没选到文件夹，直接在输入框里填路径也一样", 501)
    _pick_history.add(os.path.realpath(path))
    return ok(path=path)


def _scan_folder(path):
    """扫一个目录，返回可导入的文件（按修改时间升序）。"""
    files, skipped_dirs, ignored = [], 0, 0
    for root, dirs, names in os.walk(path):
        dirs[:] = [x for x in dirs
                   if not x.startswith(".") and x not in SKIP_DIRS]
        if root != path and os.path.abspath(root) == os.path.abspath(path):
            continue
        for fn in names:
            if (fn.startswith(".") or fn.startswith("._")
                    or fn == ".DS_Store" or ".sync-conflict" in fn
                    or fn.endswith("~")):
                ignored += 1
                continue
            ap = os.path.join(root, fn)
            if not os.path.isfile(ap):
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext not in TEXT_EXT:
                ignored += 1
                continue
            try:
                st = os.stat(ap)
            except OSError:
                continue
            files.append({
                "abs_path": ap,
                "name": fn,
                "rel": os.path.relpath(ap, path),
                "ext": ext.lstrip("."),
                "size": st.st_size,
                "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                "_ts": st.st_mtime,
            })
    files.sort(key=lambda f: (f["_ts"], f["rel"]))
    for f in files:
        f.pop("_ts", None)
    return files, ignored


@app.route("/api/legacy/scan-folder", methods=["POST"])
def api_legacy_scan_folder():
    """预览：这个文件夹里有什么、能导进来几个。"""
    d = request.get_json(force=True) or {}
    path = os.path.abspath(os.path.expanduser((d.get("path") or "").strip()))
    if not path or not os.path.isdir(path):
        return err("路径不存在或不是文件夹")
    files, ignored = _scan_folder(path)
    return ok(path=path, name=os.path.basename(path) or path,
              files=files, total=len(files), ignored=ignored)


@app.route("/api/legacy/import-folder", methods=["POST"])
def api_legacy_import_folder():
    """一个文件夹 = 一个项目。

    mode:
      versions —— 文件夹里的文件按修改时间排成同一篇稿的 v1..vN（默认）
      docs     —— 每个文件单独成一个文档，各为 v1
    """
    d = request.get_json(force=True) or {}
    path = os.path.abspath(os.path.expanduser((d.get("path") or "").strip()))
    if not path or not os.path.isdir(path):
        return err("路径不存在或不是文件夹")
    mode = d.get("mode") or "versions"
    if mode not in ("versions", "docs"):
        return err("mode 只能是 versions 或 docs")
    to_md = bool(d.get("to_md", True))
    prefer = [x for x in (d.get("files") or []) if x]
    proj_name = (d.get("project_name") or "").strip() \
        or os.path.basename(path) or "导入项目"

    files, _ = _scan_folder(path)
    if prefer:
        wanted = set(prefer)
        files = [f for f in files if f["rel"] in wanted or f["abs_path"] in wanted]
    if not files:
        return err("这个文件夹里没有可导入的文档")

    conn = db.get_conn()
    pid = conn.execute(
        "INSERT INTO project (name, source, origin_path) VALUES (?,?,?)",
        (proj_name, "legacy-folder", path)).lastrowid

    made_docs, made_vers, failed = 0, 0, []
    conv = {}

    def _make_doc(title):
        return conn.execute(
            "INSERT INTO doc (project_id, title, doc_type, is_main) VALUES (?,?,?,?)",
            (pid, title, d.get("doc_type") or "",
             1 if made_docs == 0 else 0)).lastrowid

    # 版本链模式下全部进同一个文档；文档模式下每个文件各一份
    single_doc = _make_doc((d.get("doc_title") or proj_name)) \
        if mode == "versions" else None
    if single_doc:
        made_docs = 1

    seq = 0
    for f in files:
        text, _ = extract.extract_text(f["abs_path"])
        if not text or not text.strip():
            failed.append(f["rel"])
            continue
        fmt = "text"
        if to_md:
            text, cstat = mdimport.to_markdown(text)
            fmt = "md"
            for k, v in cstat.items():
                conv[k] = conv.get(k, 0) + v
        chars = len(mdconv.strip_md(text)) if fmt == "md" else len(text)

        if single_doc:
            did, vnum = single_doc, seq + 1
        else:
            did, vnum = _make_doc(os.path.splitext(f["name"])[0]), 1
            made_docs += 1
        seq += 1
        conn.execute(
            """INSERT INTO version (doc_id, n, body, source, char_count,
                                    origin_file, fmt)
               VALUES (?,?,?,'import',?,?,?)""",
            (did, vnum, text, chars, f["rel"], fmt))
        vid = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        reindex_version_fts(vid, text)
        made_vers += 1

    if made_vers and mode == "versions":
        rebuild_doc_changes(conn, single_doc)
    conn.commit()
    if not made_vers:
        return err("这些文件都没抽到正文，原格式可能不受支持")
    return ok(project_id=pid, project_name=proj_name, mode=mode,
              docs=made_docs, versions=made_vers, failed=failed, convert=conv)


@app.route("/api/legacy/adopt", methods=["POST"])
def api_legacy_adopt():
    """把旧稿项目连版本链一并引入台子（只复制正文，不动原文件）。"""
    d = request.get_json(force=True)
    files = d.get("files") or []
    name = (d.get("name") or "").strip()
    doc_date = (d.get("doc_date") or "").strip()
    to_md = bool(d.get("to_md", True))
    conv_stats = []
    if not files:
        return err("没有选中文件")
    conn = db.get_conn()
    cur = conn.execute(
        "INSERT INTO project (name, doc_date, source, origin_path) VALUES (?,?,?,?)",
        (name or "导入项目", doc_date, "legacy", d.get("dir", "")),
    )
    pid = cur.lastrowid
    doc_cur = conn.execute(
        "INSERT INTO doc (project_id, title, doc_type, is_main) VALUES (?,?,?,1)",
        (pid, name or "导入项目", d.get("doc_type", "")),
    )
    did = doc_cur.lastrowid

    # 版本号：前端可指定（勾选+排序的导入界面会带上 vnum）；
    # 未指定则按顺序自动编号。指定值必须唯一且为正整数。
    explicit = [f.get("vnum") for f in files if f.get("vnum") is not None]
    if explicit:
        if any((not isinstance(v, int)) or v < 1 for v in explicit):
            conn.rollback()
            return err("版本号必须是正整数")
        if len(explicit) != len(set(explicit)):
            conn.rollback()
            return err("版本号有重复，请调整后再导入")

    # 按前端给的顺序处理；有 vnum 的按其值落位，没有的补齐空号
    ordered = sorted(
        enumerate(files),
        key=lambda kv: (kv[1].get("vnum") if kv[1].get("vnum") is not None
                        else 10 ** 6 + kv[0]))
    used = {f.get("vnum") for f in files if f.get("vnum") is not None}

    n = 0
    next_auto = 1
    prev_id = None
    for _, f in ordered:
        path = f.get("abs_path") or f.get("path")
        if not path or not os.path.isfile(path):
            continue
        text, _ = extract.extract_text(path)
        if not text:
            continue
        # to_md：把公文层级（一、／（一）／1.）转成 md 标题。
        # 不转则存 fmt='text'，编辑器按纯文本显示、不解析任何标记。
        fmt = "text"
        if to_md:
            text, cstat = mdimport.to_markdown(text)
            fmt = "md"
            conv_stats.append(cstat)
        if f.get("vnum") is not None:
            vnum = f["vnum"]
        else:
            while next_auto in used:
                next_auto += 1
            vnum = next_auto
            used.add(vnum)
            next_auto += 1
        n += 1
        conn.execute(
            """INSERT INTO version (doc_id, n, body, source, char_count,
                                    origin_file, note, fmt)
               VALUES (?,?,?,?,?,?,?,'text')""",
            (did, vnum, text, "import", len(mdconv.strip_md(text))
             if fmt == "md" else len(text),
             os.path.basename(path), f.get("note", "")),
        )
        conn.execute("UPDATE version SET fmt=? WHERE doc_id=? AND n=?",
                     (fmt, did, vnum))
        vid = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        reindex_version_fts(vid, text)

    # 改动链统一按「版本号顺序」重算。
    # 不能在插入循环里顺着 prev_id 算——前端可能给了乱序的版本号
    # （如先 v2 再 v1），那样 v1 会被当成 v2 的下一版，改动链整个错位
    # （2026-12-01 实测）。
    n_chg = rebuild_doc_changes(conn, did)
    conn.commit()
    agg = {}
    for cst in conv_stats:
        for k, v in cst.items():
            agg[k] = agg.get(k, 0) + v
    return ok(project_id=pid, doc_id=did, versions=n,
              fmt=("md" if to_md else "text"), convert=agg)


# ============ 技法片段（挂载 skill 内容） ============
SKILL_DIR = paths.skill_dir()
# 文种 → 技法文件名（默认是一组示例名）。
# 你自己 skill_dir 里如果文件名不同，在 config.json 写 "technique_map" 覆盖，例如：
#   {"technique_map": {"讲话稿": ["我的讲话稿技法.md"]}}
_DEFAULT_TECH = {
    "报告": ["报告统领句与小标题技法.md", "统领句统一规则.md"],
    "汇报稿": ["汇报稿小帽段与标题技法.md", "汇报稿补充铁律.md"],
    "讲话稿": ["讲话稿核改案例示例.md", "讲话代拟稿要诀.md"],
    "主持词": ["主持讲话核改技法.md"],
    "主持讲话": ["主持讲话核改技法.md"],
    "请示": ["请示核改技法.md"],
    "复函": ["复函核改案例_20260610.md"],
    "总结": ["工作总结核改技法.md"],
    "工作总结": ["工作总结核改技法.md"],
    "学习体会": ["心得体会核改技法.md"],
    "申办陈述": ["申办陈述报告核改案例_20260731_苏迪曼杯.md"],
    "讲话要点": ["领导讲话要点准备技法.md"],
    "发言": ["发言稿起草技法.md"],
}
TYPE_TO_REF = {**_DEFAULT_TECH,
               **(paths.setting("technique_map") or {})}


# 文种 → 内置技能里的参考文件（应用自带那套，不需要额外配置）
BUILTIN_REF = {
    "报告": ["文种骨架与技法速查.md", "统领句与小标题技法.md"],
    "汇报稿": ["文种骨架与技法速查.md", "领导发言与汇报材料.md"],
    "汇报提纲": ["领导发言与汇报材料.md", "文种骨架与技法速查.md"],
    "讲话稿": ["文种骨架与技法速查.md", "领导发言与汇报材料.md"],
    "讲话要点": ["领导发言与汇报材料.md"],
    "发言": ["领导发言与汇报材料.md", "文种骨架与技法速查.md"],
    "主持词": ["文种骨架与技法速查.md"],
    "主持讲话": ["文种骨架与技法速查.md"],
    "请示": ["文种骨架与技法速查.md", "写作文种模板.md"],
    "复函": ["文种骨架与技法速查.md", "写作文种模板.md"],
    "函": ["写作文种模板.md"],
    "总结": ["文种骨架与技法速查.md", "写作文种模板.md"],
    "学习体会": ["文种骨架与技法速查.md"],
    "陈述报告": ["文种骨架与技法速查.md"],
    "申办陈述": ["文种骨架与技法速查.md"],
    "拟办意见": ["文种骨架与技法速查.md"],
    "批示落实": ["批示落实与政策对接.md"],
    "政策对接": ["批示落实与政策对接.md"],
    "定稿精修": ["定稿精修与复盘清单.md"],
    "标题": ["标题体系与句式弹药库.md", "统领句与小标题技法.md"],
}


def _save_skills_conf(patch):
    """写回 config.json 的 skills 段。"""
    cfg = paths.config() or {}
    if not isinstance(cfg, dict):
        cfg = {}
    sk = cfg.get("skills")
    if not isinstance(sk, dict):
        sk = {}
    sk.update(patch)
    cfg["skills"] = sk
    os.makedirs(paths.DATA_DIR, exist_ok=True)
    tmp = paths.CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, paths.CONFIG_PATH)
    paths.clear_cache()


# ============ 回收站 ============
TRASH_KINDS = {"project": ("project", "name"), "doc": ("doc", "title"),
               "version": ("version", "n")}


@app.route("/api/trash")
def api_trash():
    """回收站清单：已软删除的项目 / 稿件 / 版本。"""
    conn = db.get_conn()
    out = []
    for r in conn.execute(
            "SELECT id, name, deleted_at FROM project "
            "WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC"):
        out.append({"kind": "project", "id": r["id"], "label": r["name"],
                    "deleted_at": r["deleted_at"]})
    for r in conn.execute(
            "SELECT d.id, d.title, d.deleted_at, p.name AS pname "
            "FROM doc d LEFT JOIN project p ON p.id=d.project_id "
            "WHERE d.deleted_at IS NOT NULL AND p.deleted_at IS NULL "
            "ORDER BY d.deleted_at DESC"):
        out.append({"kind": "doc", "id": r["id"], "label": r["title"],
                    "parent": r["pname"], "deleted_at": r["deleted_at"]})
    for r in conn.execute(
            "SELECT v.id, v.n, v.char_count, v.deleted_at, d.title, d.id AS did "
            "FROM version v JOIN doc d ON d.id=v.doc_id "
            "WHERE v.deleted_at IS NOT NULL AND d.deleted_at IS NULL "
            "ORDER BY v.deleted_at DESC"):
        out.append({"kind": "version", "id": r["id"], "label": f"v{r['n']}",
                    "parent": r["title"], "chars": r["char_count"],
                    "deleted_at": r["deleted_at"]})
    out.sort(key=lambda x: x["deleted_at"] or "", reverse=True)
    return ok(items=out, total=len(out))


@app.route("/api/trash/<kind>/<int:oid>/restore", methods=["POST"])
def api_trash_restore(kind, oid):
    """从回收站还原。"""
    if kind not in TRASH_KINDS:
        return err("不认识的对象类型")
    conn = db.get_conn()
    if kind == "project":
        conn.execute("UPDATE project SET deleted_at=NULL WHERE id=?", (oid,))
        conn.execute("UPDATE doc SET deleted_at=NULL WHERE project_id=?", (oid,))
        conn.execute("UPDATE version SET deleted_at=NULL WHERE doc_id IN "
                     "(SELECT id FROM doc WHERE project_id=?)", (oid,))
        # 项目还原后，手工删过的稿件不该跟着复活——这里只还原项目本身，
        # 稿件/版本按「和项目一起删的」处理，一并恢复更符合直觉
    elif kind == "doc":
        row = conn.execute("SELECT project_id FROM doc WHERE id=?",
                           (oid,)).fetchone()
        if not row:
            return err("稿件不存在", 404)
        pj = conn.execute("SELECT deleted_at FROM project WHERE id=?",
                          (row["project_id"],)).fetchone()
        if pj and pj["deleted_at"]:
            return err("所属项目也在回收站里，先还原项目")
        conn.execute("UPDATE doc SET deleted_at=NULL WHERE id=?", (oid,))
        conn.execute("UPDATE version SET deleted_at=NULL WHERE doc_id=?", (oid,))
    else:
        row = conn.execute("SELECT doc_id FROM version WHERE id=?",
                           (oid,)).fetchone()
        if not row:
            return err("版本不存在", 404)
        dj = conn.execute("SELECT deleted_at FROM doc WHERE id=?",
                          (row["doc_id"],)).fetchone()
        if dj and dj["deleted_at"]:
            return err("所属稿件也在回收站里，先还原稿件")
        # 还原的版本排到末尾：它的旧编号已被后面的版本占用
        mx = conn.execute(
            "SELECT COALESCE(MAX(n),0) m FROM version WHERE doc_id=? "
            "AND deleted_at IS NULL", (row["doc_id"],)).fetchone()["m"]
        conn.execute("UPDATE version SET deleted_at=NULL, n=? WHERE id=?",
                     (mx + 1, oid))
    conn.commit()
    return ok()


@app.route("/api/trash/<kind>/<int:oid>", methods=["DELETE"])
def api_trash_purge(kind, oid):
    """彻底删除（不可恢复）。"""
    if kind not in TRASH_KINDS:
        return err("不认识的对象类型")
    conn = db.get_conn()
    if kind == "project":
        conn.execute("DELETE FROM project WHERE id=?", (oid,))
    elif kind == "doc":
        conn.execute("DELETE FROM doc WHERE id=?", (oid,))
    else:
        conn.execute("DELETE FROM version WHERE id=?", (oid,))
    conn.commit()
    return ok()


@app.route("/api/trash/empty", methods=["POST"])
def api_trash_empty():
    """清空回收站。"""
    conn = db.get_conn()
    n = 0
    for sql, args in (
        ("DELETE FROM version WHERE deleted_at IS NOT NULL", ()),
        ("DELETE FROM doc WHERE deleted_at IS NOT NULL", ()),
        ("DELETE FROM project WHERE deleted_at IS NOT NULL", ()),
    ):
        n += conn.execute(sql, args).rowcount
    conn.commit()
    return ok(purged=n)


# ============ docx 导出格式 ============
@app.route("/api/fonts")
def api_fonts():
    """宿主机已安装的字体名，供设置页下拉选择。"""
    return ok(fonts=fontscan.font_names())


@app.route("/api/docx/format", methods=["GET", "PUT"])
def api_docx_format():
    conn_ok = True
    if request.method == "GET":
        fmt = mdconv.normalize_format(paths.setting("docx") or {})
        return ok(format=mdconv.public_format(fmt),
                  defaults=mdconv.public_format(mdconv.normalize_format(None)))

    d = request.get_json(force=True) or {}
    fmt = mdconv.normalize_format(d.get("format") or d)

    cfg = paths.config() or {}
    if not isinstance(cfg, dict):
        cfg = {}
    cfg["docx"] = fmt
    os.makedirs(paths.DATA_DIR, exist_ok=True)
    tmp = paths.CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, paths.CONFIG_PATH)
    paths.clear_cache()
    return ok(format=mdconv.public_format(fmt))


@app.route("/api/docx/preview", methods=["POST"])
def api_docx_preview():
    """用示例文稿按当前格式生成 docx，直接下载看效果。"""
    from flask import send_file as _send
    d = request.get_json(silent=True) or {}
    fmt = mdconv.normalize_format(d.get("format") or paths.setting("docx") or {})
    sample = d.get("body") or (
        "# 关于近期重点工作安排的通知\n\n"
        "各有关单位：\n\n"
        "为扎实推进年度重点任务，现就有关事项通知如下。\n\n"
        "## 一、提高思想认识\n\n"
        "要充分认识当前工作的重要性，把思想统一到决策部署上来。"
        "全年任务完成率达到 96%，较上年提高 5 个百分点。\n\n"
        "## 二、明确工作重点\n\n"
        "### （一）压实工作责任\n\n"
        "各地区各部门要对照任务清单，逐项明确责任人和完成时限。\n\n"
        "### （二）强化督导检查\n\n"
        "建立定期调度机制，及时发现问题、解决问题。\n\n"
        "#### 1.台账管理\n\n"
        "重点工作全部纳入台账，实行销号管理。\n"
    )
    title = d.get("title") or "关于近期重点工作安排的通知"
    data = mdconv.to_docx(title, sample, fmt=fmt)
    return _send(io.BytesIO(data), as_attachment=True,
                 download_name="格式预览.docx",
                 mimetype="application/vnd.openxmlformats-officedocument."
                          "wordprocessingml.document")


@app.route("/api/skills")
def api_skills():
    """技法清单：内置 + 用户自建，带启用状态。"""
    conf = paths.setting("skills") or {}
    if not isinstance(conf, dict):
        conf = {}
    return ok(items=paths.skills_all(),
              builtin_dir=paths.BUILTIN_SKILL_DIR,
              user_dir=paths.user_skill_dir(),
              extra_prompt=conf.get("extra_prompt") or "")


@app.route("/api/skills/upload", methods=["POST"])
def api_skill_upload():
    """上传一份自己的技法（.md）。存到数据目录，不进仓库。"""
    d = request.get_json(force=True) or {}
    name = (d.get("name") or "").strip()
    content = (d.get("content") or "").strip()
    if not name:
        return err("文件名不能为空")
    if not name.endswith(".md"):
        name += ".md"
    if "/" in name or "\\" in name or name.startswith("."):
        return err("文件名不能带路径")
    if not content:
        return err("内容是空的")
    if len(content) > 400000:
        return err("单份技法不要超过 40 万字")
    d_dir = paths.user_skill_dir()
    os.makedirs(d_dir, exist_ok=True)
    with open(os.path.join(d_dir, name), "w", encoding="utf-8") as f:
        f.write(content)
    return ok(name=name, items=paths.skills_all())


@app.route("/api/skills/delete", methods=["POST"])
def api_skill_delete():
    """删除自己上传的技法（内置的删不掉，只能停用）。"""
    d = request.get_json(force=True) or {}
    name = (d.get("name") or "").strip()
    p = os.path.join(paths.user_skill_dir(), name)
    if not name or "/" in name or "\\" in name or not os.path.isfile(p):
        return err("没有这份自建技法")
    os.remove(p)
    return ok(items=paths.skills_all())


@app.route("/api/skills/toggle", methods=["POST"])
def api_skill_toggle():
    """启用/停用某份技法，以及保存写作偏好。"""
    d = request.get_json(force=True) or {}
    conf = paths.setting("skills") or {}
    if not isinstance(conf, dict):
        conf = {}
    patch = {}

    if "name" in d:
        name = (d["name"] or "").strip()
        known = {i["file"] for i in paths.builtin_skills()} | \
                {i["file"] for i in paths.user_skills()}
        if name not in known:
            return err("没有这份技法")
        off = {str(x) for x in (conf.get("disabled") or [])}
        if d.get("enabled", True):
            off.discard(name)
        else:
            off.add(name)
        patch["disabled"] = sorted(off)

    if "extra_prompt" in d:
        patch["extra_prompt"] = (d["extra_prompt"] or "").strip()[:4000]

    if not patch:
        return err("没有要改的内容")
    _save_skills_conf(patch)
    conf = paths.setting("skills") or {}
    return ok(items=paths.skills_all(),
              extra_prompt=conf.get("extra_prompt") or "")


@app.route("/api/skills/<path:name>")
def api_skill_one(name):
    text = paths.read_any_skill(name)
    if not text:
        return err("没有这份技法", 404)
    return ok(name=name, content=text)


@app.route("/api/technique/<doc_type>")
def api_technique(doc_type):
    refs = TYPE_TO_REF.get(doc_type, [])
    out = []
    for r in refs:
        p = os.path.join(SKILL_DIR, "references", r) if SKILL_DIR else ""
        if p and os.path.isfile(p):
            with open(p, encoding="utf-8", errors="ignore") as f:
                out.append({"name": r, "content": f.read()})
    # 用户没配技法目录、或该文种没对上，就用应用自带的那套
    if not out:
        off = paths.skills_disabled()
        for r in BUILTIN_REF.get(doc_type, []):
            if r in off:
                continue
            text = paths.read_any_skill(r)
            if text:
                out.append({"name": r, "content": text})
    # 通用铁律
    common = os.path.join(SKILL_DIR, "references", "写作铁律.md")
    if os.path.isfile(common):
        with open(common, encoding="utf-8", errors="ignore") as f:
            out.append({"name": "写作铁律.md", "content": f.read()})
    return ok(refs=out)



# ============================================================
# 正负词库
# ============================================================

@app.route("/api/wordlist")
def api_wordlist():
    conn = db.get_conn()
    kind = (request.args.get("kind") or "").strip()
    cat = (request.args.get("category") or "").strip()
    q = (request.args.get("q") or "").strip()

    where, params = [], []
    if kind:
        where.append("kind=?"); params.append(kind)
    if cat:
        where.append("category=?"); params.append(cat)
    if q:
        where.append("(text LIKE ? OR variants LIKE ?)")
        params += [f"%{q}%", f"%{q}%"]
    sql = "SELECT * FROM wordlist"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY kind, category, text"
    rows = conn.execute(sql, params).fetchall()
    items = [dict(r) for r in rows]
    catman.ensure_tables(conn)
    cats, order = {}, []
    if cat:
        cats[cat] = [i for i in items if i["category"] == cat]
        order = [cat]
    else:
        for name, group in catman.bucket(conn, "word"):
            order.append(name)
            cats[name] = [i for i in items if i["category"] == name]
    return ok(items=items, categories=cats, order=order, total=len(items),
              pos=sum(1 for i in items if i["kind"] == "pos"),
              neg=sum(1 for i in items if i["kind"] == "neg"))


@app.route("/api/wordlist", methods=["POST"])
def api_wordlist_add():
    d = request.get_json(force=True)
    kind = d.get("kind", "pos")
    cat = (d.get("category") or "其他").strip()
    raw = d.get("words") or ""
    if isinstance(raw, str):
        words = [w.strip() for w in re.split(r"[\n,，、;；]+", raw) if w.strip()]
    else:
        words = [str(w).strip() for w in raw if str(w).strip()]
    if not words:
        return err("没有可添加的词")
    variants = d.get("variants") or []
    conn = db.get_conn()
    added, skipped = [], []
    for w in words:
        try:
            conn.execute(
                """INSERT INTO wordlist (text, kind, category, variants, note)
                   VALUES (?,?,?,?,?)""",
                (w, kind, cat, json.dumps(variants, ensure_ascii=False),
                 d.get("note", "")))
            added.append(w)
        except Exception:
            skipped.append(w)
    conn.commit()
    return ok(added=added, skipped=skipped)


@app.route("/api/wordlist/<int:wid>", methods=["PUT", "DELETE"])
def api_wordlist_edit(wid):
    conn = db.get_conn()
    if request.method == "DELETE":
        conn.execute("DELETE FROM wordlist WHERE id=?", (wid,))
        conn.commit()
        return ok()
    d = request.get_json(force=True)
    fields, vals = [], []
    for k in ("text", "kind", "category", "note"):
        if k in d:
            fields.append(f"{k}=?")
            vals.append(d[k])
    if "variants" in d:
        v = d["variants"]
        fields.append("variants=?")
        vals.append(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
    if "enabled" in d:
        fields.append("enabled=?")
        vals.append(1 if d["enabled"] else 0)
    if fields:
        try:
            conn.execute(f"UPDATE wordlist SET {','.join(fields)} WHERE id=?",
                         vals + [wid])
        except Exception:
            return err("同类型下这个词已存在")
        conn.commit()
    return ok()


@app.route("/api/wordlist/export")
def api_wordlist_export():
    """导出整个正负词库为 JSON。"""
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT text,kind,category,variants,note,enabled FROM wordlist "
        "ORDER BY kind DESC, category, id").fetchall()
    items = []
    for r in rows:
        items.append({
            "text": r["text"], "kind": r["kind"], "category": r["category"],
            "variants": wordcheck._load_list(r["variants"]),
            "note": r["note"] or "", "enabled": int(r["enabled"]),
        })
    payload = {
        "app": "公文写作台", "kind": "wordlist", "format": 2,
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(items), "items": items,
    }
    buf = io.BytesIO(json.dumps(payload, ensure_ascii=False,
                                indent=2).encode("utf-8"))
    return _json_attachment(buf, "正负词库", "wordlist")


@app.route("/api/wordlist/import", methods=["POST"])
def api_wordlist_import():
    """导入 JSON 备份。mode=merge 合并(只补不删)，replace 先清空再导入。"""
    d = request.get_json(force=True) or {}
    items = d.get("items")
    if not isinstance(items, list):
        return err("文件格式不对：缺少 items 数组")
    mode = d.get("mode") or "merge"
    conn = db.get_conn()
    if mode == "replace":
        conn.execute("DELETE FROM wordlist")
        conn.commit()
    added = updated = skipped = 0
    for it in items:
        if not isinstance(it, dict):
            skipped += 1
            continue
        text = (it.get("text") or "").strip()
        kind = it.get("kind") if it.get("kind") in ("pos", "neg") else "pos"
        if not text:
            skipped += 1
            continue
        cat = (it.get("category") or "其他").strip() or "其他"
        vars_ = it.get("variants") or []
        if isinstance(vars_, str):
            vars_ = [x for x in re.split(r"[,，、;；]", vars_) if x.strip()]
        vars_ = [str(x).strip() for x in vars_ if str(x).strip()]
        note = it.get("note") or ""
        enabled = 1 if it.get("enabled", 1) else 0
        row = conn.execute("SELECT id FROM wordlist WHERE text=? AND kind=?",
                           (text, kind)).fetchone()
        if row:
            conn.execute(
                "UPDATE wordlist SET category=?,variants=?,note=?,enabled=? "
                "WHERE id=?",
                (cat, json.dumps(vars_, ensure_ascii=False), note, enabled,
                 row["id"]))
            updated += 1
        else:
            conn.execute(
                "INSERT INTO wordlist (text,kind,category,variants,note,enabled)"
                " VALUES (?,?,?,?,?,?)",
                (text, kind, cat, json.dumps(vars_, ensure_ascii=False),
                 note, enabled))
            added += 1
    conn.commit()
    total = conn.execute("SELECT COUNT(*) c FROM wordlist").fetchone()["c"]
    return ok(added=added, updated=updated, skipped=skipped, total=total,
              mode=mode)


@app.route("/api/wordcheck", methods=["POST"])
def api_wordcheck():
    """校验一段文本，返回命中位置。"""
    d = request.get_json(force=True)
    text = d.get("text") or ""
    if not text:
        return ok(hits=[], stat={})
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT * FROM wordlist WHERE enabled=1").fetchall()
    words = [dict(r) for r in rows]
    hits = wordcheck.check(text, words, include_fuzzy=d.get("fuzzy", True))
    stat = {"neg": 0, "pos_bad": 0}
    for h in hits:
        stat[h["kind"]] = stat.get(h["kind"], 0) + 1
    stat["total"] = len(hits)
    # 命中计数（异步累加，失败不影响返回）
    try:
        for h in hits:
            conn.execute("UPDATE wordlist SET hit_count=hit_count+1 "
                         "WHERE text=? AND kind IN ('pos','neg')",
                         (h["word"],))
        conn.commit()
    except Exception:
        pass
    return ok(hits=hits, stat=stat)


# ============================================================
# 通用素材库：与项目解耦的长期资产，靠标签组织
# ============================================================

def _tags_of(snippet_ids):
    """批量取标签，返回 {snippet_id: [{id,name,auto}]}"""
    if not snippet_ids:
        return {}
    conn = db.get_conn()
    qs = ",".join("?" * len(snippet_ids))
    rows = conn.execute(
        f"""SELECT st.snippet_id, t.id, t.name, t.auto
            FROM snippet_tag st JOIN tag t ON t.id = st.tag_id
            WHERE st.snippet_id IN ({qs})""",
        list(snippet_ids),
    ).fetchall()
    out = {}
    for r in rows:
        out.setdefault(r["snippet_id"], []).append(
            {"id": r["id"], "name": r["name"], "auto": bool(r["auto"])})
    return out


def _set_tags(snippet_id, names, auto=False):
    """覆盖式设置标签。names 可含 (name, score) 或纯字符串。"""
    conn = db.get_conn()
    conn.execute("DELETE FROM snippet_tag WHERE snippet_id=?", (snippet_id,))
    for item in names:
        if isinstance(item, (tuple, list)):
            name, conf = item[0], item[1]
        else:
            name, conf = item, None
        name = (name or "").strip()
        if not name:
            continue
        row = conn.execute("SELECT id FROM tag WHERE name=?", (name,)).fetchone()
        if row:
            tid = row["id"]
        else:
            cur = conn.execute(
                "INSERT INTO tag (name, auto) VALUES (?,?)",
                (name, 1 if auto else 0))
            tid = cur.lastrowid
        conn.execute(
            """INSERT OR REPLACE INTO snippet_tag
               (snippet_id, tag_id, confidence) VALUES (?,?,?)""",
            (snippet_id, tid, conf))
    conn.execute("""UPDATE tag SET use_count =
                    (SELECT COUNT(*) FROM snippet_tag WHERE tag_id = tag.id)""")


def _index_snippet(sid, content, title=""):
    conn = db.get_conn()
    conn.execute("DELETE FROM snippet_fts WHERE snippet_id=?", (str(sid),))
    conn.execute(
        "INSERT INTO snippet_fts (body, snippet_id) VALUES (?,?)",
        (index_legacy.tokenize((title or "") + "\n" + (content or "")), str(sid)),
    )


@app.route("/api/snippets")
def api_snippets():
    conn = db.get_conn()
    q = (request.args.get("q") or "").strip()
    tag = (request.args.get("tag") or "").strip()
    kind = (request.args.get("kind") or "").strip()
    starred = request.args.get("starred")
    limit = int(request.args.get("limit", 200))

    where, params = [], []
    if kind:
        where.append("s.kind = ?")
        params.append(kind)
    if starred == "1":
        where.append("s.starred = 1")

    ids = None
    if q:
        try:
            rows = conn.execute(
                """SELECT snippet_id FROM snippet_fts WHERE snippet_fts MATCH ?
                   ORDER BY rank LIMIT ?""",
                (index_legacy.tokenize(q), limit)).fetchall()
            ids = [int(r["snippet_id"]) for r in rows]
        except Exception:
            ids = []
        if not ids:
            return ok(snippets=[], tags=_all_tags())

    if ids is not None:
        where.append(f"s.id IN ({','.join('?' * len(ids))})")
        params.extend(ids)

    if tag:
        where.append("""s.id IN (SELECT st.snippet_id FROM snippet_tag st
                        JOIN tag t ON t.id=st.tag_id WHERE t.name = ?)""")
        params.append(tag)

    sql = "SELECT s.* FROM snippet s"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY s.starred DESC, s.id DESC LIMIT ?"
    params.append(limit)

    rows = conn.execute(sql, params).fetchall()
    items = [dict(r) for r in rows]
    tagmap = _tags_of([it["id"] for it in items])
    for it in items:
        it["tags"] = tagmap.get(it["id"], [])
        it["excerpt"] = (it["content"] or "")[:160]
    return ok(snippets=items, tags=_all_tags())


def _all_tags():
    conn = db.get_conn()
    rows = conn.execute(
        """SELECT t.id, t.name, t.auto, t.use_count,
                  (SELECT COUNT(*) FROM snippet_tag st WHERE st.tag_id=t.id) AS n
           FROM tag t WHERE n > 0 OR t.use_count > 0
           ORDER BY n DESC, t.name"""
    ).fetchall()
    return [dict(r) for r in rows]


@app.route("/api/tags")
def api_tags():
    return ok(tags=_all_tags())


@app.route("/api/tags/<int:tid>", methods=["PUT", "DELETE"])
def api_tag_edit(tid):
    conn = db.get_conn()
    if request.method == "DELETE":
        conn.execute("DELETE FROM tag WHERE id=?", (tid,))
        conn.commit()
        return ok()
    d = request.get_json(force=True)
    name = (d.get("name") or "").strip()
    if not name:
        return err("标签名不能为空")
    try:
        conn.execute("UPDATE tag SET name=? WHERE id=?", (name, tid))
    except Exception:
        return err("标签名重复")
    conn.commit()
    return ok()


@app.route("/api/snippets", methods=["POST"])
def api_snippet_create():
    d = request.get_json(force=True)
    content = (d.get("content") or "").strip()
    if not content:
        return err("内容不能为空")
    conn = db.get_conn()
    title = (d.get("title") or "").strip() or tagger.suggest_title(content)
    cur = conn.execute(
        """INSERT INTO snippet
           (title, content, source_url, source_site, source_title, author,
            published, kind, note)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (title, content, d.get("source_url"), d.get("source_site"),
         d.get("source_title"), d.get("author"), d.get("published"),
         d.get("kind", "note"), d.get("note")))
    sid = cur.lastrowid
    _index_snippet(sid, content, title)

    tags = d.get("tags")
    if tags is None:
        tags = tagger.auto_tag(content, meta=d)
        auto = True
    else:
        auto = False
    _set_tags(sid, tags, auto=auto)
    conn.commit()
    return ok(id=sid, title=title, tags=[t[0] if isinstance(t,(list,tuple)) else t
                                         for t in tags])


@app.route("/api/snippets/<int:sid>", methods=["GET", "PUT", "DELETE"])
def api_snippet(sid):
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM snippet WHERE id=?", (sid,)).fetchone()
    if not row:
        return err("素材不存在", 404)
    if request.method == "GET":
        it = dict(row)
        it["tags"] = _tags_of([sid]).get(sid, [])
        return ok(snippet=it)
    if request.method == "DELETE":
        conn.execute("DELETE FROM snippet WHERE id=?", (sid,))
        conn.commit()
        return ok()

    d = request.get_json(force=True)
    fields, vals = [], []
    for k in ("title", "content", "note", "source_url", "kind"):
        if k in d:
            fields.append(f"{k}=?")
            vals.append(d[k])
    if "starred" in d:
        fields.append("starred=?")
        vals.append(1 if d["starred"] else 0)
    if fields:
        fields.append("updated_at=datetime('now','localtime')")
        conn.execute(f"UPDATE snippet SET {','.join(fields)} WHERE id=?",
                     vals + [sid])
    if "content" in d or "title" in d:
        _index_snippet(sid, d.get("content", row["content"]),
                       d.get("title", row["title"]))
    if "tags" in d:
        _set_tags(sid, d["tags"])
    conn.commit()
    return ok()


@app.route("/api/snippets/<int:sid>/tags", methods=["POST"])
def api_snippet_add_tag(sid):
    """加一个标签（自动补全用）。"""
    d = request.get_json(force=True)
    name = (d.get("name") or "").strip()
    if not name:
        return err("标签名不能为空")
    conn = db.get_conn()
    row = conn.execute("SELECT id FROM tag WHERE name=?", (name,)).fetchone()
    if row:
        tid = row["id"]
    else:
        tid = conn.execute("INSERT INTO tag (name) VALUES (?)",
                           (name,)).lastrowid
    conn.execute("INSERT OR IGNORE INTO snippet_tag (snippet_id, tag_id) VALUES (?,?)",
                 (sid, tid))
    conn.execute("""UPDATE tag SET use_count =
                    (SELECT COUNT(*) FROM snippet_tag WHERE tag_id=tag.id)""")
    conn.commit()
    return ok()


@app.route("/api/snippets/<int:sid>/tags/<int:tid>", methods=["DELETE"])
def api_snippet_del_tag(sid, tid):
    conn = db.get_conn()
    conn.execute("DELETE FROM snippet_tag WHERE snippet_id=? AND tag_id=?",
                 (sid, tid))
    conn.execute("""UPDATE tag SET use_count =
                    (SELECT COUNT(*) FROM snippet_tag WHERE tag_id=tag.id)""")
    conn.commit()
    return ok()


@app.route("/api/snippets/<int:sid>/autotag", methods=["POST"])
def api_snippet_autotag(sid):
    """对单条素材重新自动打标。mode=merge 保留手工标签，replace 全换。"""
    d = request.get_json(force=True) if request.data else {}
    mode = d.get("mode", "merge")
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM snippet WHERE id=?", (sid,)).fetchone()
    if not row:
        return err("素材不存在", 404)

    auto = tagger.auto_tag(row["content"] or "", meta=dict(row))
    if mode == "replace":
        _set_tags(sid, auto, auto=True)
    else:
        have = {t["name"] for t in _tags_of([sid]).get(sid, [])}
        _set_tags(sid,
                  [(n, s) for n, s in auto if n not in have] +
                  [(t["name"], None) for t in _tags_of([sid]).get(sid, [])],
                  auto=True)
    conn.commit()
    return ok(tags=[n for n, _ in auto])


@app.route("/api/snippets/autotag", methods=["POST"])
def api_snippets_autotag_bulk():
    """批量补标：给还没标签的素材打标。"""
    conn = db.get_conn()
    rows = conn.execute(
        """SELECT s.* FROM snippet s
           WHERE NOT EXISTS (SELECT 1 FROM snippet_tag st WHERE st.snippet_id=s.id)
           ORDER BY s.id DESC LIMIT 100""").fetchall()
    n = 0
    for r in rows:
        auto = tagger.auto_tag(r["content"] or "", meta=dict(r))
        if auto:
            _set_tags(r["id"], auto, auto=True)
            n += 1
    conn.commit()
    return ok(tagged=n, scanned=len(rows))


# ============================================================
# 网页获取
# ============================================================

@app.route("/api/web/status")
def api_web_status():
    return ok(**webfetch.status())


@app.route("/api/web/key", methods=["POST"])
def api_web_key():
    """设置/清除本台 DeepSeek API Key。key 传空表示清除。"""
    d = request.get_json(force=True) or {}
    k = (d.get("key") or "").strip()
    if k and not k.startswith("sk-"):
        return err("DeepSeek 的 Key 以 sk- 开头，核对一下")
    st = webfetch.set_key(k)
    return ok(**st)


@app.route("/api/web/search")
def api_web_search():
    q = (request.args.get("q") or "").strip()
    if not q:
        return err("搜索词不能为空")
    n = int(request.args.get("n", 6))
    with_content = request.args.get("content", "1") == "1"
    try:
        results = webfetch.search(q, count=n, need_content=with_content)
    except webfetch.FetchError as e:
        return err(str(e), 502)
    for r in results:
        r["content"] = webfetch.clean_content(r["content"])
        r["preview"] = r["content"][:400]
        r["len"] = len(r["content"])
        r["tags"] = [t for t, _ in tagger.auto_tag(
            r["content"], meta={"source_site": r["site"],
                                "source_title": r["title"],
                                "published": r["date"]})]
    return ok(results=results)


@app.route("/api/web/save", methods=["POST"])
def api_web_save():
    """把网页结果存进通用素材库，自动打标。"""
    d = request.get_json(force=True)
    raw = d.get("content") or ""
    # 手动改过就尊重原文，只做最小清理；没改过才走完整清洗
    content = raw.strip() if d.get("edited") else webfetch.clean_content(raw)
    if not content:
        return err("正文为空")
    url = d.get("url") or ""
    conn = db.get_conn()
    # 去重：同 URL 同正文前 200 字视为重复
    if url:
        dup = conn.execute(
            "SELECT id FROM snippet WHERE source_url=? LIMIT 1", (url,)).fetchone()
        if dup:
            return err("这条网页已经在素材库里了", 409, id=dup["id"])

    title = (d.get("title") or "").strip() or tagger.suggest_title(content)
    cur = conn.execute(
        """INSERT INTO snippet
           (title, content, source_url, source_site, source_title, published, kind)
           VALUES (?,?,?,?,?,?,'web')""",
        (title, content, url, d.get("site"), d.get("title"), d.get("date")))
    sid = cur.lastrowid
    _index_snippet(sid, content, title)

    manual = d.get("tags")
    if isinstance(manual, list):
        tags, seen = [], set()
        for t in manual:
            t = (t or "").strip()
            if t and t not in seen:
                seen.add(t)
                tags.append((t, 1.0))
        if not tags:      # 全删光了就按正文重新自动打一遍
            tags = tagger.auto_tag(content, meta={
                "title": title, "source_site": d.get("site") or "",
                "source_title": d.get("title") or "",
                "published": d.get("date") or ""})
        _set_tags(sid, tags, auto=False)
    else:
        tags = tagger.auto_tag(content, meta={
            "title": title, "source_site": d.get("site") or "",
            "source_title": d.get("title") or "",
            "published": d.get("date") or ""})
        _set_tags(sid, tags, auto=True)

    conn.execute(
        """INSERT INTO webfetch_log
           (query, url, title, site, authority, score, content_len, ok)
           VALUES (?,?,?,?,?,?,?,1)""",
        (d.get("query"), url, title, d.get("site"),
         d.get("authority"), d.get("score"), len(content)))
    conn.commit()
    return ok(id=sid, tags=[t for t, _ in tags])


@app.route("/api/web/url")
def api_web_url():
    """按链接直取正文（不经过搜索）。"""
    u = (request.args.get("url") or "").strip()
    if not u:
        return err("链接不能为空")
    try:
        r = webfetch.fetch_url(u)
    except webfetch.FetchError as e:
        return err(str(e), 502)
    r["content"] = webfetch.strip_meta_block(r["content"], r.get("title", ""))
    r["preview"] = r["content"][:400]
    r["len"] = len(r["content"])
    r["tags"] = [t for t, _ in tagger.auto_tag(
        r["content"], meta={"source_site": r["site"],
                            "source_title": r["title"],
                            "published": r.get("date", "")})]
    return ok(result=r)


# ============================================================
# 标签词表（自动打标规则）可视化管理
# ============================================================

@app.route("/api/lexicon")
def api_lexicon():
    conn = db.get_conn()
    try:
        tagger.flush_hits(conn)
        conn.commit()
    except Exception:
        pass
    catman.ensure_tables(conn)
    # 素材里手动打过、词表里还没有的标签，收进「未分类」等人工整理
    try:
        catman.sync_orphan_tags(conn)
    except Exception:
        conn.rollback()
    rows = conn.execute(
        """SELECT * FROM lexicon ORDER BY hit_count DESC, word"""
    ).fetchall()
    items = [dict(r) for r in rows]
    cats, order = {}, []
    for name, group in catman.bucket(conn, "lex"):
        order.append(name)
        cats[name] = group
    if not order:
        order = list(cats.keys())
    return ok(items=items, categories=cats, order=order,
              total=len(items),
              enabled=sum(1 for i in items if i["enabled"]))


# ============================================================
# 分类管理（打标词表 / 正负词库共用）
# ============================================================

CAT_SCOPES = {"lex", "word"}


def _cat_scope(scope):
    if scope not in CAT_SCOPES:
        return None
    return scope


@app.route("/api/cats/<scope>")
def api_cats(scope):
    if not _cat_scope(scope):
        return err("未知的词表类型", 404)
    conn = db.get_conn()
    catman.ensure_tables(conn)
    return ok(order=catman.list_cats(conn, scope))


@app.route("/api/cats/<scope>", methods=["POST"])
def api_cat_add(scope):
    if not _cat_scope(scope):
        return err("未知的词表类型", 404)
    d = request.get_json(force=True) or {}
    conn = db.get_conn()
    catman.ensure_tables(conn)
    try:
        sort = catman.add_cat(conn, scope, d.get("name"), d.get("sort"))
    except ValueError as e:
        return err(str(e))
    tagger.invalidate_lexicon()
    return ok(name=(d.get("name") or "").strip(), sort=sort)


@app.route("/api/cats/<scope>", methods=["PUT"])
def api_cat_edit(scope):
    if not _cat_scope(scope):
        return err("未知的词表类型", 404)
    d = request.get_json(force=True) or {}
    conn = db.get_conn()
    catman.ensure_tables(conn)
    try:
        name = catman.update_cat(conn, scope, d.get("name"),
                                 d.get("new_name"), d.get("sort"))
    except ValueError as e:
        return err(str(e))
    tagger.invalidate_lexicon()
    return ok(name=name)


@app.route("/api/cats/<scope>", methods=["DELETE"])
def api_cat_delete(scope):
    if not _cat_scope(scope):
        return err("未知的词表类型", 404)
    d = request.get_json(silent=True) or {}
    name = d.get("name") or request.args.get("name")
    conn = db.get_conn()
    catman.ensure_tables(conn)
    try:
        catman.delete_cat(conn, scope, name)
    except ValueError as e:
        return err(str(e))
    tagger.invalidate_lexicon()
    return ok()


@app.route("/api/cats/<scope>/order", methods=["PUT"])
def api_cat_order(scope):
    """按前端给的顺序重排分类（上移/下移攒够顺序后一次提交）。"""
    if not _cat_scope(scope):
        return err("未知的词表类型", 404)
    d = request.get_json(force=True) or {}
    order = d.get("order") or []
    if not isinstance(order, list):
        return err("order 要是一个数组")
    conn = db.get_conn()
    catman.ensure_tables(conn)
    for i, name in enumerate(order):
        conn.execute(
            "UPDATE category SET sort=? WHERE scope=? AND name=?",
            (i + 1, scope, str(name)))
    conn.commit()
    tagger.invalidate_lexicon()
    return ok(order=catman.list_cats(conn, scope))


@app.route("/api/cats/<scope>/move", methods=["POST"])
def api_cat_move(scope):
    """把若干词挪到另一个分类。点标签选分类、拖拽都走这里。"""
    if not _cat_scope(scope):
        return err("未知的词表类型", 404)
    d = request.get_json(force=True) or {}
    ids = d.get("ids") or []
    to = (d.get("to") or "").strip()
    if not isinstance(ids, list) or not ids:
        return err("没选要移动的词")
    if not to:
        return err("要移动到的分类为空")
    conn = db.get_conn()
    catman.ensure_tables(conn)
    if not conn.execute("SELECT 1 FROM category WHERE scope=? AND name=?",
                        (scope, to)).fetchone():
        return err(f"分类「{to}」不存在")
    table, field = catman.SCOPES[scope]
    moved, dup, same = [], [], 0
    for wid in ids:
        row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (wid,)).fetchone()
        if not row:
            continue
        if row["category"] == to:
            same += 1
            continue
        try:
            conn.execute(f"UPDATE {table} SET category=? WHERE id=?", (to, wid))
            moved.append(row[field])
        except sqlite3.IntegrityError:
            dup.append(row[field])
    conn.commit()
    tagger.invalidate_lexicon()
    return ok(moved=len(moved), names=moved, dup=dup, same=same, to=to)


@app.route("/api/cats/<scope>/merge", methods=["POST"])
def api_cat_merge(scope):
    if not _cat_scope(scope):
        return err("未知的词表类型", 404)
    d = request.get_json(force=True) or {}
    conn = db.get_conn()
    catman.ensure_tables(conn)
    try:
        moved = catman.merge_cat(conn, scope, d.get("from"), d.get("to"))
    except ValueError as e:
        return err(str(e))
    tagger.invalidate_lexicon()
    return ok(moved=moved)


@app.route("/api/lexicon", methods=["POST"])
def api_lexicon_add():
    d = request.get_json(force=True)
    words = d.get("words") or []
    cat = (d.get("category") or "自定义").strip()
    if isinstance(words, str):
        words = [w for w in re.split(r"[\n,，、;；\s]+", words) if w.strip()]
    words = [w.strip() for w in words if w and w.strip()]
    if not words:
        return err("没有可添加的词")
    conn = db.get_conn()
    added, skipped = [], []
    for w in words:
        try:
            conn.execute(
                "INSERT INTO lexicon (category, word, builtin) VALUES (?,?,0)",
                (cat, w))
            added.append(w)
        except Exception:
            skipped.append(w)
    conn.commit()
    tagger.invalidate_lexicon()
    return ok(added=added, skipped=skipped, category=cat)


@app.route("/api/lexicon/<int:lid>", methods=["PUT", "DELETE"])
def api_lexicon_edit(lid):
    conn = db.get_conn()
    if request.method == "DELETE":
        conn.execute("DELETE FROM lexicon WHERE id=?", (lid,))
        conn.commit()
        tagger.invalidate_lexicon()
        return ok()
    d = request.get_json(force=True)
    fields, vals = [], []
    for k in ("word", "category", "note"):
        if k in d:
            fields.append(f"{k}=?")
            vals.append(d[k])
    if "enabled" in d:
        fields.append("enabled=?")
        vals.append(1 if d["enabled"] else 0)
    if fields:
        try:
            conn.execute(f"UPDATE lexicon SET {','.join(fields)} WHERE id=?",
                         vals + [lid])
        except Exception:
            return err("同分类下这个词已存在")
        conn.commit()
        tagger.invalidate_lexicon()
    return ok()


@app.route("/api/lexicon/export")
def api_lexicon_export():
    """导出整张打标词表为 JSON。"""
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT category,word,note,enabled FROM lexicon "
        "ORDER BY category, id").fetchall()
    items = [{"category": r["category"], "word": r["word"],
              "note": r["note"] or "", "enabled": int(r["enabled"])}
             for r in rows]
    payload = {
        "app": "公文写作台", "kind": "lexicon", "format": 2,
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(items), "items": items,
    }
    buf = io.BytesIO(json.dumps(payload, ensure_ascii=False,
                                indent=2).encode("utf-8"))
    return _json_attachment(buf, "打标词表", "lexicon")


@app.route("/api/lexicon/import", methods=["POST"])
def api_lexicon_import():
    """导入 JSON 备份。mode=merge 合并，replace 先清空再导入。"""
    d = request.get_json(force=True) or {}
    items = d.get("items")
    if not isinstance(items, list):
        return err("文件格式不对：缺少 items 数组")
    mode = d.get("mode") or "merge"
    # replace 是先清空再灌，中途出错库就空了；先把数据落盘校验一遍
    if mode == "replace":
        good = [x for x in items if isinstance(x, dict)
                and (x.get("word") or "").strip()]
        if not good:
            return err("文件里没有可用词条，已取消导入（原词库未动）")
        _backup_before("lexicon-replace")
    conn = db.get_conn()
    if mode == "replace":
        conn.execute("DELETE FROM lexicon")
        conn.commit()
    added = updated = skipped = 0
    for it in items:
        if not isinstance(it, dict):
            skipped += 1
            continue
        word = (it.get("word") or "").strip()
        cat = (it.get("category") or "自定义").strip() or "自定义"
        if not word:
            skipped += 1
            continue
        note = it.get("note") or ""
        enabled = 1 if it.get("enabled", 1) else 0
        row = conn.execute("SELECT id FROM lexicon WHERE category=? AND word=?",
                           (cat, word)).fetchone()
        if row:
            conn.execute("UPDATE lexicon SET note=?,enabled=? WHERE id=?",
                         (note, enabled, row["id"]))
            updated += 1
        else:
            conn.execute(
                "INSERT INTO lexicon (category,word,note,enabled) "
                "VALUES (?,?,?,?)", (cat, word, note, enabled))
            added += 1
    conn.commit()
    tagger.invalidate_lexicon()
    total = conn.execute("SELECT COUNT(*) c FROM lexicon").fetchone()["c"]
    return ok(added=added, updated=updated, skipped=skipped, total=total,
              mode=mode)


@app.route("/api/lexicon/test")
def api_lexicon_test():
    """拿一段文本试打标，看词表改动的效果。"""
    text = (request.args.get("text") or "").strip()
    if not text:
        return err("请输入要试的文本")
    tags = tagger.auto_tag(text)
    return ok(tags=[{"name": t, "score": s} for t, s in tags])


@app.route("/api/webfetch/history")
def api_webfetch_history():
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT * FROM webfetch_log ORDER BY id DESC LIMIT 40").fetchall()
    return ok(history=[dict(r) for r in rows])


# ============================================================
# 项目素材 ⇄ 通用素材 互通
# ============================================================

@app.route("/api/projects/<int:pid>/materials/from-snippets", methods=["POST"])
def api_material_from_snippets(pid):
    """把通用素材挂进项目（复制一份，保留来源链接）。"""
    d = request.get_json(force=True)
    ids = d.get("snippet_ids") or []
    if not ids:
        return err("没有选中素材")
    conn = db.get_conn()
    seq = conn.execute(
        "SELECT COALESCE(MAX(seq),0) s FROM material WHERE project_id=?",
        (pid,)).fetchone()["s"]
    n = 0
    qs = ",".join("?" * len(ids))
    for r in conn.execute(f"SELECT * FROM snippet WHERE id IN ({qs})", ids):
        seq += 1
        conn.execute(
            """INSERT INTO material
               (project_id, section, content, source_file, source_line, seq)
               VALUES (?,?,?,?,?,?)""",
            (pid, "通用素材", r["content"], r["source_url"] or r["title"], None, seq))
        conn.execute("UPDATE snippet SET used_count=used_count+1 WHERE id=?",
                     (r["id"],))
        n += 1
    conn.commit()
    rebuild_conflicts(pid)
    return ok(added=n)


@app.route("/api/snippets/from-material", methods=["POST"])
def api_snippet_from_material():
    """把项目素材存进通用库。"""
    d = request.get_json(force=True)
    ids = d.get("material_ids") or []
    if not ids:
        return err("没有选中素材")
    conn = db.get_conn()
    qs = ",".join("?" * len(ids))
    n = 0
    for r in conn.execute(f"SELECT * FROM material WHERE id IN ({qs})", ids):
        title = tagger.suggest_title(r["content"])
        sid = conn.execute(
            """INSERT INTO snippet (title, content, kind, note)
               VALUES (?,?,'manual',?)""",
            (title, r["content"], r["source_file"] or "")).lastrowid
        _index_snippet(sid, r["content"], title)
        _set_tags(sid, tagger.auto_tag(r["content"]), auto=True)
        n += 1
    conn.commit()
    return ok(added=n)


if __name__ == "__main__":
    paths.ensure_data_dir()
    fresh = not os.path.isfile(paths.DB_PATH)
    db.init_db()
    # 词表完全由你维护：删就是删，改就是改，程序启动不会再往里补任何词
    port = paths.port()
    info = paths.describe()
    print(f"文墨 · 公文写作台    数据目录 {info['data_dir']}")
    if info["legacy_root"]:
        print(f"           旧稿索引 {info['legacy_root']}")
    else:
        print("           旧稿索引未配置（在 config.json 里填 legacy_root 后启用）")
    if fresh:
        print("           新建了空数据库。词表在「词表」「校词库」页面里自己建，"
              "也可以把备份放进 seed/words.json 再跑 scripts/init_words.py")
    print(f"           http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
