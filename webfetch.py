"""网页获取：走 DeepSeek 的 /v1/tools/search，need_content=true 直接带回正文。

为什么用这个接口而不是自己抓 HTML：
- 一站拿到「标题 + 站点 + 发布时间 + 权威分 + 正文」，省掉正文提取与反爬
- authority（0~4）与 rerank_score 可以直接用来排序、过滤低质来源
- 与 gov-doc-revision 技能里「政府网站优先」的取向一致

key 复用工作台的 data/ai.json（providers.deepseek.key），也支持本机环境变量
STATION_DS_KEY 覆盖。key 只在服务端使用，不回传前端。
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import paths

ENDPOINT = "https://api.deepseek.com/v1/tools/search"
TIMEOUT = 45

# 可选的「外部 AI 配置」路径：如果你的机器上已经有一份 ai.json
# 想复用它的 key，在 config.json 里写 "ai_json": "/path/to/ai.json"。
# 留空就用本台自己的 <数据目录>/ai.json。
BASE_DIR = paths.APP_DIR
LOCAL_AI = paths.AI_JSON


def _external_ai():
    return paths.setting("ai_json") or ""


class FetchError(Exception):
    pass


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def get_key():
    """取 DeepSeek key：环境变量 > 本台配置 > 工作台配置。"""
    k = os.environ.get("STATION_DS_KEY", "").strip()
    if k:
        return k
    for path in (LOCAL_AI, _external_ai()):
        d = _read_json(path)
        prov = (d.get("providers") or {}).get("deepseek") or {}
        if prov.get("key"):
            return str(prov["key"]).strip()
        sec = d.get("search") or {}
        if sec.get("key"):
            return str(sec["key"]).strip()
    return ""


def set_key(key):
    """写入/清除本台 DeepSeek key，落到 data/ai.json（权限 600）。

    key 为空表示清除，清除后自动回落到工作台配置或环境变量。
    """
    key = (key or "").strip()
    d = _read_json(LOCAL_AI) or {}
    prov = d.get("providers")
    if not isinstance(prov, dict):
        prov = d["providers"] = {}
    ds = prov.get("deepseek")
    if not isinstance(ds, dict):
        ds = prov["deepseek"] = {}
    if key:
        ds["key"] = key
    else:
        ds.pop("key", None)
        if not ds:
            prov.pop("deepseek", None)
    os.makedirs(os.path.dirname(LOCAL_AI), exist_ok=True)
    tmp = LOCAL_AI + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, LOCAL_AI)
    return status()


def status():
    k = get_key()
    return {
        "configured": bool(k),
        "key_tail": ("…" + k[-4:]) if len(k) >= 4 else "",
        "endpoint": ENDPOINT,
        "source": ("env" if os.environ.get("STATION_DS_KEY")
                   else "local" if _read_json(LOCAL_AI).get("providers")
                   else "config" if _external_ai() and _read_json(_external_ai()).get("providers")
                   else "none"),
    }


def search(query, count=6, need_content=True):
    """搜一次，返回 [{title,url,site,date,content,snippet,authority,score}]。"""
    key = get_key()
    if not key:
        raise FetchError("还没配置 DeepSeek Key，网页获取不可用。"
                         "可在工作台的「设置 · AI」里配，或设环境变量 STATION_DS_KEY。")

    q = (query or "").strip()
    if not q:
        raise FetchError("搜索词不能为空")

    n = max(1, min(int(count or 6), 20))
    body = json.dumps({
        "query": q, "count": n, "need_content": bool(need_content),
    }).encode("utf-8")

    req = urllib.request.Request(
        ENDPOINT, data=body,
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        if exc.code == 401:
            raise FetchError("DeepSeek Key 不对或已失效（401）")
        if exc.code == 429:
            raise FetchError("调用太频繁或额度用完（429），稍后再试")
        raise FetchError("网页获取失败（HTTP %s）：%s" % (exc.code, detail))
    except urllib.error.URLError as exc:
        raise FetchError("连不上 DeepSeek 服务：%s" % exc.reason)
    except Exception as exc:
        raise FetchError("网页获取出错：%s" % exc)

    return _normalize(data, q)


def _normalize(data, query):
    raw = data.get("results") or data.get("organic") or []
    out = []
    for it in raw:
        url = str(it.get("url") or it.get("link") or "")
        content = (it.get("content") or "").strip()
        snippet = (it.get("snippet") or it.get("summary") or "").strip()
        title = _clean_title(it.get("title") or "")
        out.append({
            "title": title,
            "url": url,
            "site": _site_of(url),
            "date": _pick_date(it, content),
            "content": content,
            "snippet": snippet or content[:180],
            "authority": _int(it.get("authority")),
            "score": _float(it.get("rerank_score") or it.get("score")),
            "query": query,
        })
    # 权威分高的排前面，同分看相关度
    out.sort(key=lambda x: (-(x["authority"] or 0), -(x["score"] or 0)))
    return out


def _clean_title(t):
    """去掉搜索页常见的标题噪声（「- 高级搜索」之类）。"""
    t = re.sub(r"\s*[-_—|]\s*(高级搜索|搜索|首页)\s*$", "", str(t)).strip()
    return t[:200]


def _site_of(url):
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _pick_date(it, content):
    for k in ("date", "published", "publish_time", "time"):
        v = it.get(k)
        if v:
            return str(v)[:32]
    # 正文里常见「发布时间：2026-06-04」
    m = re.search(r"(?:发布时间|发布日期|成文日期)[：:]\s*(\d{4}[-年]\d{1,2}[-月]\d{1,2})",
                  content or "")
    return m.group(1) if m else ""


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _float(v):
    try:
        return round(float(v), 3)
    except (TypeError, ValueError):
        return None


def clean_content(text):
    """清理网页正文：去导航残渣、压缩空行、去零宽字符。"""
    if not text:
        return ""
    t = text.replace("\u200b", "").replace("\xa0", " ")
    t = re.sub(r"\r\n?", "\n", t)
    # 去掉明显的导航/工具栏
    drop = ("高级搜索", "搜索位置", "排序方式", "按相关度", "展开", "收起",
            "打印本页", "关闭窗口", "分享到", "扫一扫")
    lines = []
    for ln in t.split("\n"):
        s = ln.strip()
        if not s:
            continue
        if any(d == s for d in drop):
            continue
        lines.append(s)
    t = "\n".join(lines)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


# 政府网站公文页顶部的元信息块（索引号/文号/发布机构…），整段剥掉
META_BLOCK_RE = re.compile(
    r"(?m)^\s*(?:规章|下载文字版|下载图片版|索引号|分类|发布机构|成文日期|"
    r"名称|文号|发布日期|发布日|主题词|有效性|废止日期|统一编号|"
    r"公开方式|公开时限|责任部门|来源|浏览)\s*[:：]?\s*.*$")


def strip_meta_block(text, title=""):
    """剥掉正文前部的公文元信息行；保护正文首段不被误删。"""
    if not text:
        return ""
    lines = text.split("\n")

    # 公文页常见的预览行：纯数字编号、日期、打印/分享/字号
    PREVIEW_RE = re.compile(
        r"^[0-9A-Za-z\-/]{8,}$|"                                  # 11440100…/2026-00062
        r"^\d{4}[-年/.]\d{1,2}[-月/.]\d{1,2}日?$|"                # 2026-03-30
        r"^【[^】]{1,8}】$|"                                       # 【打印】【字体：大 中 小】
        r"^(?:分享到|分享|关闭|返回顶部)[：:]?.*$|"
        r"^(?:字体|字号)[：:].*$|"
        r"^(?:大|中|小)\s*(?:大|中|小)?$")

    limit = min(len(lines), 26)
    out, seen_body = [], False
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        if i < limit and not seen_body:
            if META_BLOCK_RE.match(ln) or PREVIEW_RE.match(s):
                continue
            # 重复的标题行（页面标题在正文里再出现一次）
            if title and s == title.strip():
                continue
        if not seen_body and len(s) >= 40:
            seen_body = True
        out.append(ln)

    res = "\n".join(out).strip()
    return res


def _is_url(s):
    """判断字符串是否像个网址。"""
    s = (s or "").strip()
    return bool(re.match(r"^https?://", s, re.I)) or bool(
        re.match(r"^[\w\-]+(\.[\w\-]+)+(/.*)?$", s))


def _normalize_url(u):
    u = (u or "").strip()
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    return u


UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36")


# ============ SSRF 防护 ============
# 网页正文 → 模型上下文 → 模型调 fetch_url → 本机内部服务。
# 不拦的话能把 127.0.0.1 上的 DSH、云元数据 169.254.169.254、
# 内网台账全抓下来回显给用户。
MAX_BYTES = 5 * 1024 * 1024          # 响应体上限 5MB


def _is_private_host(host):
    import ipaddress
    import socket
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            ip = ipaddress.ip_address(socket.gethostbyname(host))
        except Exception:                                  # noqa: BLE001
            return True            # 解析不了就当危险
    return (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def _guard_url(url):
    """拒绝内网地址。返回 (url, 错误信息)。"""
    from urllib.parse import urlparse
    u = _normalize_url(url)
    p = urlparse(u)
    if p.scheme not in ("http", "https"):
        return None, "只支持 http/https"
    host = (p.hostname or "").lower()
    if not host:
        return None, "地址缺少主机名"
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return None, "不允许访问本机或局域网地址"
    if _is_private_host(host):
        return None, "不允许访问内网 / 保留地址"
    return u, ""


def _read_capped(resp, cap=MAX_BYTES):
    """按块读，超上限就截断，避免一个超大响应把内存吃满。"""
    buf = bytearray()
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        buf += chunk
        if len(buf) >= cap:
            buf = buf[:cap]
            break
    return bytes(buf)


def _http_get(url, timeout=25):
    """直接抓网页 HTML。内网地址一律拒绝。"""
    url, why = _guard_url(url)
    if not url:
        raise FetchError(why)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = _read_capped(resp)
            ctype = (resp.headers.get("Content-Type") or "").lower()
            final_url = resp.geturl()
    except urllib.error.HTTPError as exc:
        raise FetchError("目标站点返回 HTTP %s" % exc.code)
    except urllib.error.URLError as exc:
        raise FetchError("连不上这个地址：%s" % exc.reason)
    except Exception as exc:
        raise FetchError("抓取失败：%s" % exc)

    if "pdf" in ctype or raw[:4] == b"%PDF":
        raise FetchError("这是个 PDF，暂不支持直接取链接；可下载后用文件导入")

    charset = "utf-8"
    m = re.search(rb'charset=["\']?([\w\-]+)', raw[:3000], re.I)
    if m:
        charset = m.group(1).decode("ascii", "ignore")
    for enc in (charset, "utf-8", "gb18030"):
        try:
            return raw.decode(enc), final_url, ctype
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "ignore"), final_url, ctype


# 正文容器关键词：出现在 class / id 里即视为候选
CONTENT_HINTS = [
    "content_article", "article-content", "article_content", "articlecon",
    "TRS_Editor", "UCAP-CONTENT", "pages_content", "rich_media_content",
    "post-content", "entry-content", "main-content", "detail-content",
    "article", "content", "zoom", "detail", "text", "view",
]

META_TITLE = [
    r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)',
    r'<meta[^>]+name=["\']title["\'][^>]+content=["\']([^"\']+)',
    r"<title[^>]*>(.*?)</title>",
]
META_DATE = [
    r'<meta[^>]+property=["\']article:published_time["\'][^>]+content=["\']([^"\']+)',
    r'<meta[^>]+name=["\'](?:publishdate|pubdate|date|PubDate)["\'][^>]+content=["\']([^"\']+)',
    r"(?:发布时间|发布日期|成文日期|时间)[：:]\s*(\d{4}[-年/]\d{1,2}[-月/]\d{1,2}[^<\s]{0,8})",
]
META_AUTHOR = [
    r'<meta[^>]+name=["\'](?:author|source|media)["\'][^>]+content=["\']([^"\']+)',
    r"(?:来源|作者|发布机构)[：:]\s*([^<\n]{2,40})",
]


def _strip_tags(html):
    """HTML 转纯文本，保留段落结构。"""
    h = re.sub(r"(?is)<(script|style|noscript|iframe|svg)[^>]*>.*?</\1>", " ", html)
    h = re.sub(r"(?is)<!--.*?-->", " ", h)
    # 块级标签换行
    h = re.sub(r"(?i)</?(p|div|br|li|tr|h[1-6]|section|article|blockquote)[^>]*>",
               "\n", h)
    h = re.sub(r"(?s)<[^>]+>", "", h)
    h = (h.replace("&nbsp;", " ").replace("&amp;", "&")
          .replace("&lt;", "<").replace("&gt;", ">")
          .replace("&quot;", '"').replace("&#39;", "'")
          .replace("&ldquo;", "\u201c").replace("&rdquo;", "\u201d"))
    h = re.sub(r"&#(\d+);", lambda m: chr(int(m.group(1))), h)
    h = re.sub(r"[ \t\u3000]+", " ", h)
    h = re.sub(r"\n{3,}", "\n\n", h)
    return h.strip()


def _blocks(html):
    """把页面切成块级片段：[(开标签, 内容)]，用栈匹配同名闭合标签。"""
    out = []
    for m in re.finditer(r"(?is)<(div|article|section|td|main|span|p)\b([^>]*)>", html):
        tag, attrs = m.group(1).lower(), m.group(2)
        start = m.end()
        # 找匹配闭合
        depth, pos = 1, start
        pat = re.compile(rf"(?is)</?{tag}\b[^>]*>")
        while depth > 0:
            mm = pat.search(html, pos)
            if not mm:
                break
            if html[mm.start():mm.start()+2].lower() == "</":
                depth -= 1
            else:
                depth += 1
            pos = mm.end()
        if depth == 0:
            out.append((attrs, html[start:pos - len(tag) - 3]))
    return out


def _text_score(txt):
    """评估一段文本像不像正文：汉字多、段落多、导航词少。"""
    if not txt:
        return 0
    han = len(re.findall(r"[\u4e00-\u9fa5]", txt))
    if han < 80:
        return 0
    nav = sum(txt.count(w) for w in (
        "首页", "政务公开", "政务服务", "互动交流", "走进", "搜索", "当前位置",
        "打印本页", "关闭窗口", "分享到", "扫一扫", "字号", "无障碍"))
    paras = len([l for l in txt.split("\n") if len(l.strip()) >= 20])
    return han + paras * 30 - nav * 45


def _pick_content(html):
    """挑正文：先按 class/id 关键词命中，命中不足再全局评优。"""
    best, best_s = "", 0

    for attrs, inner in _blocks(html):
        a = attrs.lower()
        if not any(h in a for h in CONTENT_HINTS):
            continue
        txt = _strip_tags(inner)
        s = _text_score(txt)
        if s > best_s:
            best, best_s = txt, s

    if best_s >= 150:
        return best

    # 兜底：整页块级评优
    for attrs, inner in _blocks(html):
        txt = _strip_tags(inner)
        s = _text_score(txt)
        if s > best_s:
            best, best_s = txt, s
    if best_s >= 150:
        return best

    # 最后兜底：整页转文本
    return _strip_tags(html)


def _meta(html, pats):
    for p in pats:
        m = re.search(p, html, re.I)
        if m:
            return re.sub(r"\s+", " ", m.group(1)).strip()
    return ""


def fetch_url(url, use_search_fallback=True):
    """直取一个链接的正文。

    先自己抓 HTML 抽正文（快、准）；被反爬或抽不出东西时，
    再退回 DeepSeek 搜索接口按 URL 反查。
    """
    if not url:
        raise FetchError("链接不能为空")
    u = _normalize_url(url)

    try:
        html, final_url, ctype = _http_get(u)
        title = _meta(html, META_TITLE)
        content = strip_meta_block(clean_content(_pick_content(html)), title)
        if len(content) >= 100:
            return {
                "title": _clean_title(title),
                "url": final_url,
                "site": _site_of(final_url),
                "date": _meta(html, META_DATE)[:32],
                "author": _meta(html, META_AUTHOR)[:40],
                "content": content,
                "snippet": content[:180],
                "authority": None,
                "score": None,
                "query": "",
                "via": "direct",
            }
        err = "页面正文太短（%d 字），可能是脚本渲染或需要登录" % len(content)
    except FetchError as e:
        err = str(e)

    if use_search_fallback and get_key():
        try:
            host = _site_of(u)
            results = search(u, count=8, need_content=True)
            for r in results:
                if r["url"].rstrip("/") == u.rstrip("/") and r["content"]:
                    r["via"] = "search"
                    return r
            for r in results:
                if host and host in r["url"] and r["content"]:
                    r["via"] = "search"
                    return r
        except FetchError:
            pass
    raise FetchError(err)


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        for r in search(" ".join(sys.argv[1:]), count=3):
            print(f"[a{r['authority']}] {r['title'][:60]}")
            print(f"   {r['url'][:90]}")
            print(f"   {len(r['content'])}字  {r['site']}  {r['date']}")
    else:
        print(json.dumps(status(), ensure_ascii=False, indent=2))
