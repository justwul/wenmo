"""路径解析：应用与数据分离。

应用目录（这份代码）和数据目录（你的稿件、词库、备份、Key）分开存放，
发布到 GitHub 的只有应用目录，数据目录永远在版本库之外。

数据目录按下列优先级确定：

1. 环境变量 `GONGWEN_DATA_DIR`
2. 应用目录下的 `data/`——**只有当里面已经有 station.db 时才用**
   （兼容早期布局，不打断已经在跑的安装）
3. `~/.gongwen-station`（全新安装的默认位置）

机器相关的配置写在 `<数据目录>/config.json`，不进版本库：

    {
      "port": 7801,
      "legacy_root": "/path/to/你的旧稿根目录",
      "skill_dir": "/path/to/写作技法参考资料"
    }

`legacy_root` 与 `skill_dir` 留空就跳过对应功能，不会报错。
"""
import json
import os

VERSION = "1.0.1"
APP_NAME = "文墨"
APP_SUB = "公文写作台"
REPO_URL = "https://github.com/justwul/wenmo"

APP_DIR = os.path.dirname(os.path.abspath(__file__))

ENV_DATA = "GONGWEN_DATA_DIR"


def _pick_data_dir():
    env = (os.environ.get(ENV_DATA) or "").strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    legacy = os.path.join(APP_DIR, "data")
    if os.path.isfile(os.path.join(legacy, "station.db")):
        return legacy
    return os.path.join(os.path.expanduser("~"), ".gongwen-station")


DATA_DIR = _pick_data_dir()
DB_PATH = os.path.join(DATA_DIR, "station.db")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
LOG_PATH = os.path.join(DATA_DIR, "server.log")
AI_JSON = os.path.join(DATA_DIR, "ai.json")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
SEED_DIR = os.path.join(DATA_DIR, "seed")

# 应用内的静态资源
WEB_DIR = os.path.join(APP_DIR, "web")
BUILTIN_SKILL_DIR = os.path.join(APP_DIR, "skills", "gongwen")
SCRIPTS_DIR = os.path.join(APP_DIR, "scripts")


def ensure_data_dir():
    """首次运行时把数据目录建起来。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(BACKUP_DIR, exist_ok=True)
    return DATA_DIR


_config_cache = {"mtime": None, "data": {}}


def config():
    """读 config.json（带 mtime 缓存，改了文件不用重启）。"""
    try:
        st = os.stat(CONFIG_PATH)
    except OSError:
        _config_cache["data"] = {}
        _config_cache["mtime"] = None
        return {}
    if _config_cache["mtime"] == st.st_mtime and _config_cache["data"]:
        return _config_cache["data"]
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    _config_cache["data"] = data
    _config_cache["mtime"] = st.st_mtime
    return data


def clear_cache():
    """改过 config.json 之后调用，让下一次读取拿到新值。"""
    _config_cache["data"] = {}
    _config_cache["mtime"] = None


def setting(key, default=None):
    v = config().get(key)
    if v is None or v == "":
        return default
    return v


def legacy_root():
    """旧稿根目录。没配就返回空字符串，索引功能自动跳过。"""
    v = os.environ.get("GONGWEN_LEGACY_ROOT") or setting("legacy_root") or ""
    return os.path.abspath(os.path.expanduser(v)) if v else ""


def skill_dir():
    """写作技法参考资料目录（可选）。"""
    v = os.environ.get("GONGWEN_SKILL_DIR") or setting("skill_dir") or ""
    return os.path.abspath(os.path.expanduser(v)) if v else ""


def user_skill_dir():
    """用户自己的技法目录，放在数据目录里，不进版本库。"""
    return os.path.join(DATA_DIR, "skills")


def _scan_skill_dir(d, scope):
    out = []
    if not os.path.isdir(d):
        return out
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".md"):
            continue
        try:
            text = open(os.path.join(d, fn), encoding="utf-8").read()
        except OSError:
            continue
        title = fn[:-3]
        for line in text.split("\n"):
            if line.startswith("# "):
                title = line[2:].strip()
                break
        out.append({"file": fn, "title": title, "chars": len(text),
                    "scope": scope})
    return out


def user_skills():
    """用户自己加的技法。"""
    return _scan_skill_dir(user_skill_dir(), "user")


def skills_disabled():
    """被停用的技法文件名集合（存在 config.json 的 skills.disabled）。

    只认同实际存在的文件——删掉的技法不该继续在名单里占位，
    否则「已启用 N」会永远少一个，看着像 bug。
    """
    cfg = setting("skills") or {}
    if not isinstance(cfg, dict):
        return set()
    v = cfg.get("disabled") or []
    known = ({i["file"] for i in builtin_skills()}
             | {i["file"] for i in user_skills()})
    return {str(x) for x in v if str(x).strip() and str(x) in known}


def skills_all(include_disabled=True):
    """内置 + 用户，按启用状态标注。用户的排在前面。"""
    off = skills_disabled()
    builtin = builtin_skills()
    for it in builtin:
        it.setdefault("scope", "builtin")
    items = user_skills() + builtin
    for it in items:
        it["enabled"] = it["file"] not in off
    return items if include_disabled else [i for i in items if i["enabled"]]


def read_any_skill(name):
    """先找用户的，再找内置的。"""
    text = read_user_skill(name)
    return text or read_builtin_skill(name)


def read_user_skill(name):
    if not name or "/" in name or "\\" in name or not name.endswith(".md"):
        return ""
    p = os.path.join(user_skill_dir(), name)
    if not os.path.isfile(p):
        return ""
    try:
        return open(p, encoding="utf-8").read()
    except OSError:
        return ""


def builtin_skills():
    """应用自带的技法库：[(文件名, 标题, 字数)]，读不到返回空。"""
    d = BUILTIN_SKILL_DIR
    if not os.path.isdir(d):
        return []
    out = []
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".md"):
            continue
        try:
            text = open(os.path.join(d, fn), encoding="utf-8").read()
        except OSError:
            continue
        title = fn[:-3]
        for line in text.split("\n"):
            if line.startswith("# "):
                title = line[2:].strip()
                break
        out.append({"file": fn, "title": title, "chars": len(text)})
    return out


def read_builtin_skill(name):
    """按文件名读一份内置技法，读不到返回空串。"""
    if not name or "/" in name or "\\" in name or not name.endswith(".md"):
        return ""
    p = os.path.join(BUILTIN_SKILL_DIR, name)
    if not os.path.isfile(p):
        return ""
    try:
        return open(p, encoding="utf-8").read()
    except OSError:
        return ""


def port():
    try:
        return int(os.environ.get("PORT") or setting("port") or 7801)
    except (TypeError, ValueError):
        return 7801


def describe():
    """给 /api/meta 和启动日志用的一句话摘要。"""
    return {
        "app_dir": APP_DIR,
        "data_dir": DATA_DIR,
        "db": DB_PATH,
        "config": CONFIG_PATH,
        "legacy_root": legacy_root(),
        "skill_dir": skill_dir(),
    }
