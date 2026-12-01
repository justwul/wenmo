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

VERSION = "1.0.0"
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
