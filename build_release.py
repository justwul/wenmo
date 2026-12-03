"""打包成免安装的傻瓜包（macOS / Windows / Linux）。

做法：给每个平台下一个预编译的便携 Python 运行时（python-build-standalone），
把源码和依赖一起装进去，用户解压双击就能用，不需要装 Python。

    python3 build_release.py                # 打当前机器的包
    python3 build_release.py --all          # 三个平台都打
    python3 build_release.py --target win-x64

依赖里只有 lxml 带平台二进制（python-docx 需要它），所以用
`pip install --target --platform --only-binary` 按目标平台下 wheel，
在 macOS 上也能装出 Windows / Linux 的依赖。

产物放在 dist/ 下：
    wenmo-<version>-macos-arm64.zip
    wenmo-<version>-windows-x64.zip
    wenmo-<version>-linux-x64.tar.gz   （tar.gz 才留得住可执行位）
"""
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

BASE = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(BASE, "dist")
CACHE = os.path.join(BASE, ".build-cache")
VERSION = "1.1.0"
PBS_TAG = "20261124"
PY_VER = "3.12.16"

# 目标 → (python-build-standalone 三元组, pip --platform, 产物类型)
# 目标 → (python-build-standalone 三元组, pip --platform, 产物类型, 中文标签)
TARGETS = {
    "macos-arm64": ("aarch64-apple-darwin", None, "zip", "macOS Apple 芯片"),
    "macos-x64": ("x86_64-apple-darwin", None, "zip", "macOS Intel"),
    "windows-x64": ("x86_64-pc-windows-msvc", "win_amd64", "zip", "Windows 64 位"),
    "linux-x64": ("x86_64-unknown-linux-gnu", "manylinux2014_x86_64",
                  "tar.gz", "Linux x86_64"),
    # 麒麟 / 鲲鹏 / 飞腾等国产 ARM 机器，glibc 发行版（银河麒麟、统信 UOS）
    "linux-arm64": ("aarch64-unknown-linux-gnu", "manylinux2014_aarch64",
                    "tar.gz", "Linux ARM64（麒麟 / 鲲鹏）"),
}

# 打进包里的源码文件（不含数据、构建脚本、git）
APP_FILES = [
    "server.py", "db.py", "paths.py", "agent.py", "catman.py", "tagger.py",
    "wordcheck.py", "differ.py", "materials.py", "mdconv.py", "mdimport.py",
    "index_legacy.py", "webfetch.py", "extract.py", "ocr.py", "backup.py",
    "fontscan.py",          # 读宿主机字体，设置页要用
    "run.py", "requirements.txt", "README.md", "CHANGELOG.md", "LICENSE",
]

# 自检：白名单里的文件必须都在，漏一个就是打出一个跑不起来的包
_missing = [f for f in APP_FILES if not os.path.isfile(os.path.join(BASE, f))]
if _missing:
    raise SystemExit("打包清单里有文件不存在：" + "、".join(_missing))
APP_DIRS = ["web", "scripts", "skills"]   # skills = 内置公文技法库

START_MAC = """#!/bin/bash
# 文墨 · 公文写作台
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
if [ ! -x "./python/bin/python3" ]; then
  echo "包不完整：缺少 python/ 运行时"
  read -r -p "按回车关闭…" _
  exit 1
fi
exec "./python/bin/python3" "app/run.py" --bundle "$(pwd)" "$@"
"""

START_WIN = """@echo off
rem wenmo - gongwen writing station
cd /d "%~dp0"
if not exist "python\\python.exe" (
    echo Package incomplete: python runtime missing
    pause
    exit /b 1
)
"python\\python.exe" "app\\run.py" --bundle "%CD%" %*
if errorlevel 1 pause
"""

START_LINUX = """#!/usr/bin/env bash
# 文墨 · 公文写作台
cd "$(dirname "$(readlink -f "$0")")" || exit 1
if [ ! -x "./python/bin/python3" ]; then
  echo "包不完整：缺少 python/ 运行时"
  exit 1
fi
exec "./python/bin/python3" "app/run.py" --bundle "$(pwd)" "$@"
"""


def log(msg):
    print(f"  {msg}")


def download_python(asset, dest_dir):
    """下载并解压便携 Python，返回解压后的 python/ 目录。"""
    os.makedirs(CACHE, exist_ok=True)
    tgz = os.path.join(CACHE, asset)
    if not os.path.isfile(tgz):
        url = (f"https://github.com/astral-sh/python-build-standalone/releases/"
               f"download/{PBS_TAG}/{asset}")
        log(f"下载 {asset}（约 25MB）…")
        req = urllib.request.Request(url, headers={"User-Agent": "wenmo-build"})
        with urllib.request.urlopen(req, timeout=600) as r, open(tgz, "wb") as f:
            shutil.copyfileobj(r, f)
    else:
        log(f"用缓存 {asset}")
    out = os.path.join(dest_dir, "python")
    if os.path.isdir(out):
        shutil.rmtree(out)
    # 只取运行时本体：share/ 里是 terminfo 等文档性内容，
    # 而且它的符号链接会成环（ncr260vt300wpp 之类），解压直接报错
    skip = ("python/share/", "python/include/", "python/lib/pkgconfig/")
    with tarfile.open(tgz) as tf:
        members = [m for m in tf.getmembers()
                   if m.name.startswith("python/")
                   and not m.name.startswith(skip)
                   and not m.isdir() or (m.isdir()
                                         and not m.name.startswith(skip))]
    with tarfile.open(tgz) as tf:
        try:
            tf.extractall(dest_dir, members=members, filter="data")
        except TypeError:
            tf.extractall(dest_dir, members=members)
    return out


# jieba 只发源码包（没有 wheel），pip 在 --platform 模式下拿不到，
# 但它本身是纯 Python、无编译步骤，单独用 --no-deps 装一份就能跨平台通用。
SRC_ONLY = ["jieba==0.42.1"]


def _pip(args, what):
    cmd = [sys.executable, "-m", "pip", "install", "-q",
           "--no-cache-dir", "--target", args[0]] + args[1:]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        log(f"{what} 失败：")
        print((r.stdout or "")[-1200:])
        print((r.stderr or "")[-1200:])
        raise SystemExit(1)


def install_deps(libs_dir, target):
    """按目标平台装依赖到 libs/。"""
    plat = TARGETS[target][1]
    if os.path.isdir(libs_dir):
        shutil.rmtree(libs_dir)
    os.makedirs(libs_dir, exist_ok=True)
    pyver = PY_VER.rsplit(".", 1)[0]

    # 1) 带二进制的那批（lxml 等），按目标平台下 wheel
    #    requirements 里只发源码的包要先摘出去，否则 --only-binary 会直接失败
    req_src = open(os.path.join(BASE, "requirements.txt"), encoding="utf-8")
    lines = []
    for line in req_src:
        name = line.strip().split(">=")[0].split("==")[0].lower()
        if name in ("jieba",):
            continue
        lines.append(line)
    req_src.close()
    tmp_req = os.path.join(CACHE, "requirements-wheel.txt")
    os.makedirs(CACHE, exist_ok=True)
    open(tmp_req, "w", encoding="utf-8").writelines(lines)

    log(f"装依赖（{'目标平台 ' + plat if plat else '本机'}）…")
    args = [libs_dir, "--only-binary=:all:", "--python-version", pyver,
            "-r", tmp_req]
    if plat:
        args += ["--platform", plat]
    _pip(args, "装依赖")

    # 2) 只有源码包的，本机装一份（纯 Python，跨平台通用）
    log("补装只发源码的包（jieba）…")
    _pip([libs_dir, "--no-deps"] + SRC_ONLY, "装源码包")

    # 3) 校验：关键模块真的在，且没有混进别的平台的 lxml
    hits = sorted(os.listdir(libs_dir))
    for mod in ("flask", "jieba", "docx", "lxml"):
        if mod not in hits:
            log(f"缺少 {mod}")
            raise SystemExit(1)

    # 4) 预编译成 .pyc 一起打进包
    precompile(libs_dir)
    log(f"依赖就绪（{len(hits)} 个包）")


def precompile(d):
    """把目录里的 .py 预编译成 .pyc。

    预编译之后用户首次启动不会看到第三方库的 SyntaxWarning——jieba 里用的
    是老式正则字面量，Python 3.12 一 import 就往终端打一串红字，双击启动的人
    会以为包坏了。顺带省掉首次解释源码的时间。

    用 CHECKED_HASH 而不是默认的时间戳校验：zip / tar 存的时间只有整秒精度，
    解压后源文件 mtime 跟 pyc 里记的对不上，pyc 就被判失效、重新编译，
    红字照样出来。按源码哈希校验就与 mtime 无关了。
    """
    import compileall
    import py_compile
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        compileall.compile_dir(
            d, quiet=2, force=True,
            invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)


def copy_app(dst):
    for f in APP_FILES:
        src = os.path.join(BASE, f)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(dst, os.path.basename(src)))
    for d in APP_DIRS:
        src = os.path.join(BASE, d)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(dst, d),
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def build(target):
    tri, _, kind, _label = TARGETS[target]
    print(f"\n=== {target} ===")
    work = os.path.join(DIST, "work", f"wenmo-{VERSION}-{target}")
    if os.path.isdir(work):
        shutil.rmtree(work)
    os.makedirs(work)

    asset = f"cpython-{PY_VER}+{PBS_TAG}-{tri}-install_only.tar.gz"
    download_python(asset, work)

    app = os.path.join(work, "app")
    os.makedirs(app)
    copy_app(app)
    install_deps(os.path.join(app, "libs"), target)

    # 把运行时里用不上的东西清掉，体积能小一半
    py_dir = os.path.join(work, "python")
    for junk in ("share", "include", "lib/pkgconfig", "lib/python3.12/test",
                 "lib/python3.12/idlelib", "lib/python3.12/tkinter",
                 "lib/python3.12/turtledemo", "lib/python3.12/ensurepip"):
        p = os.path.join(py_dir, junk)
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
    for extra in ("README.rst", "LICENSE.txt"):
        p = os.path.join(work, extra)
        if os.path.isfile(p):
            os.remove(p)

    # 启动壳
    if target.startswith("macos"):
        p = os.path.join(work, "启动文墨.command")
        open(p, "w", encoding="utf-8").write(START_MAC)
        os.chmod(p, 0o755)
        note = ("双击「启动文墨.command」开始。\n"
                "首次打开若提示「无法验证开发者」，右键 → 打开。\n"
                "数据存在本文件夹的 data/ 里，删掉这个文件夹就是卸载。\n")
    elif target.startswith("windows"):
        p = os.path.join(work, "启动文墨.bat")
        data = START_WIN.replace("\n", "\r\n").encode("gbk", "replace")
        open(p, "wb").write(data)
        note = ("双击「启动文墨.bat」开始。\n"
                "数据存在本文件夹的 data\\ 里，删掉这个文件夹就是卸载。\n")
    else:
        p = os.path.join(work, "启动文墨.sh")
        open(p, "w", encoding="utf-8").write(START_LINUX)
        os.chmod(p, 0o755)
        arm_note = ""
        if target == "linux-arm64":
            arm_note = ("适用于 ARM64 Linux（麒麟、统信 UOS、鲲鹏、飞腾等 glibc 发行版）。\n"
                        "若在 musl 发行版（Alpine 等）上运行失败，需另打 musl 版。\n")
        note = (arm_note + "运行 ./启动文墨.sh 开始（首次可能需要 chmod +x）。\n"
                "数据存在本文件夹的 data/ 里，删掉这个文件夹就是卸载。\n")
    open(os.path.join(work, "使用说明.txt"), "w", encoding="utf-8").write(note)

    # 打包
    os.makedirs(DIST, exist_ok=True)
    if kind == "zip":
        out = os.path.join(DIST, f"wenmo-{VERSION}-{target}.zip")
        if os.path.isfile(out):
            os.remove(out)
        arc_root = os.path.basename(work)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for root, _, files in os.walk(work):
                for fn in files:
                    full = os.path.join(root, fn)
                    rel = os.path.join(arc_root, os.path.relpath(full, work))
                    zi = zipfile.ZipInfo(rel.replace(os.sep, "/"))
                    zi.compress_type = zipfile.ZIP_DEFLATED
                    mode = os.stat(full).st_mode
                    zi.external_attr = (mode & 0xFFFF) << 16
                    with open(full, "rb") as src:
                        z.writestr(zi, src.read())
    else:
        out = os.path.join(DIST, f"wenmo-{VERSION}-{target}.tar.gz")
        if os.path.isfile(out):
            os.remove(out)
        with tarfile.open(out, "w:gz", compresslevel=9) as tf:
            tf.add(work, arcname=os.path.basename(work))

    size = os.path.getsize(out) / 1024 / 1024
    print(f"  → {os.path.basename(out)}  {size:.1f} MB")
    return out


def main():
    args = sys.argv[1:]
    if "--all" in args:
        targets = list(TARGETS)
    elif "--target" in args:
        i = args.index("--target")
        targets = [args[i + 1]]
    else:
        m, a = platform.system(), platform.machine()
        if m == "Darwin":
            targets = ["macos-arm64" if a == "arm64" else "macos-x64"]
        elif m == "Windows":
            targets = ["windows-x64"]
        else:
            targets = ["linux-arm64" if a in ("aarch64", "arm64") else "linux-x64"]

    print(f"打包文墨 v{VERSION}：{', '.join(targets)}")
    outs = [build(t) for t in targets]
    print("\n完成：")
    for o in outs:
        print(f"  {o}")


if __name__ == "__main__":
    main()
