"""读取宿主机已安装的字体名，供设置页下拉选择。

三个平台各有各的办法，按可用性依次尝试：

1. `fc-list`（fontconfig）——macOS 装了 Homebrew 的 fontconfig 会有，
   Linux 一般自带，Windows 通常没有
2. Windows：PowerShell 读注册表 `HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Fonts`
3. macOS：System/Library/Fonts、/Library/Fonts、~/Library/Fonts 下的字体文件，
   用 PIL 读 family 名（不依赖 fontconfig）
4. Linux 兜底：扫 /usr/share/fonts 等目录，同样用 PIL 读

结果按名称去重排序，缓存 10 分钟——字体不会中途变化，没必要每次点开都扫一遍。
"""
import os
import shutil
import subprocess
import sys
import time

_CACHE = {"t": 0, "names": []}
_TTL = 600

# 公文常用字体，宿主没装也建议出现在列表里（用户可能就是照着这几款配的）
COMMON_CN = [
    "仿宋_GB2312", "仿宋", "FangSong", "方正小标宋简体", "方正小标宋",
    "黑体", "SimHei", "楷体_GB2312", "楷体", "KaiTi", "宋体", "SimSun",
    "微软雅黑", "Microsoft YaHei", "思源宋体", "Source Han Serif SC",
    "思源黑体", "Source Han Sans SC", "Times New Roman", "Arial",
]


def _from_fc_list():
    exe = shutil.which("fc-list")
    if not exe:
        return []
    try:
        out = subprocess.run([exe, ":", "family"], capture_output=True,
                             text=True, timeout=20).stdout
    except Exception:                                       # noqa: BLE001
        return []
    names = []
    for line in out.splitlines():
        # 输出形如 "FangSong,仿宋_GB2312:style=Regular"
        for part in line.split(":")[0].split(","):
            part = part.strip()
            if part:
                names.append(part)
    return names


def _from_windows_registry():
    if sys.platform != "win32":
        return []
    ps = (
        "Add-Type -AssemblyName System.Drawing;"
        "(New-Object System.Drawing.Text.InstalledFontCollection).Families"
        " | ForEach-Object { $_.Name }"
    )
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=30).stdout
    except Exception:                                       # noqa: BLE001
        return []
    return [l.strip() for l in out.splitlines() if l.strip()]


def _font_dirs():
    if sys.platform == "darwin":
        return ["/System/Library/Fonts", "/System/Library/Fonts/Supplemental",
                "/Library/Fonts", os.path.expanduser("~/Library/Fonts")]
    if sys.platform == "win32":
        win = os.environ.get("WINDIR", r"C:\Windows")
        return [os.path.join(win, "Fonts"),
                os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Fonts")]
    return ["/usr/share/fonts", "/usr/local/share/fonts",
            os.path.expanduser("~/.fonts"), os.path.expanduser("~/.local/share/fonts")]


def _from_files():
    """扫字体文件，用 PIL 读 family 名。最多读 600 个，避免拖慢。"""
    try:
        from PIL import ImageFont
    except Exception:                                       # noqa: BLE001
        return []
    names, seen, budget = [], set(), 600
    for d in _font_dirs():
        if not os.path.isdir(d):
            continue
        for root, _, files in os.walk(d):
            for fn in files:
                if budget <= 0:
                    break
                if not fn.lower().endswith((".ttf", ".ttc", ".otf")):
                    continue
                p = os.path.join(root, fn)
                if p in seen:
                    continue
                seen.add(p)
                budget -= 1
                try:
                    # ttc 里有多套字，先取第 0 套
                    f = ImageFont.truetype(p, 12, index=0)
                    fam = f.getname()[0]
                    if fam:
                        names.append(fam)
                except Exception:                           # noqa: BLE001
                    continue
    return names


def font_names(force=False):
    """返回宿主机可用字体名（去重、排序）。"""
    now = time.time()
    if not force and _CACHE["names"] and now - _CACHE["t"] < _TTL:
        return _CACHE["names"]

    names = []
    names += _from_fc_list()
    if not names:
        names += _from_windows_registry()
    if not names:
        names += _from_files()

    # 清掉修饰词与空名，保留可辨识的家族名
    cleaned = set()
    for n in names:
        n = n.strip()
        # fc-list 会把 "宋体\-简" 这种转义原样吐出来，反斜杠去掉
        n = n.replace("\\-", "-").replace("\\", "")
        if not n or len(n) > 60:
            continue
        if n.startswith((".", "#")):
            continue
        cleaned.add(n)

    result = sorted(cleaned, key=lambda s: (_is_cn(s), s.lower()))
    # 集合里没有但公文常用的，也放进去，方便直接选
    have = {r.lower() for r in result}
    for c in COMMON_CN:
        if c.lower() not in have:
            result.append(c)

    _CACHE["names"] = result
    _CACHE["t"] = now
    return result


def _is_jpkr(s):
    """日文假名 / 韩文谚文。macOS 上一堆以假名命名的日文字体，
    它们同样落在 CJK 区，不能当成中文字体。"""
    return any("\u3040" <= ch <= "\u30ff" or "\uac00" <= ch <= "\ud7af"
               for ch in s)


def _is_cjk(s):
    """真·简体中文名：有汉字，且不含假名谚文。"""
    return any("\u4e00" <= ch <= "\u9fff" for ch in s) and not _is_jpkr(s)


def _is_cn(s):
    """排序档位：中文字体 0 < 其他拉丁 1 < 日韩 2。"""
    if _is_cjk(s):
        return 0
    return 2 if _is_jpkr(s) else 1


def installed(name):
    """这个字体名宿主机上有没有（用于校验用户配的字体是否可用）。"""
    if not name:
        return False
    low = name.lower()
    return any(n.lower() == low for n in font_names())
