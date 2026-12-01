"""文墨 · 跨平台启动器。

Windows / macOS / Linux 同一个入口，负责：

  1. 建虚拟环境（没有就建）
  2. 装依赖（requirements.txt）
  3. 找空闲端口（默认 7801，被占就往后找）
  4. 起服务并打开浏览器

用法：
    python run.py              正常启动
    python run.py --no-browser 只起服务
    python run.py --port 8080  指定端口

三个双击壳（启动写作台.command / .bat / .sh）最后都是调这个文件。
"""
import os
import socket
import subprocess
import sys
import time
import webbrowser

BASE = os.path.dirname(os.path.abspath(__file__))
VENV = os.path.join(BASE, ".venv")
IS_WIN = sys.platform == "win32"


def venv_python():
    if IS_WIN:
        return os.path.join(VENV, "Scripts", "python.exe")
    return os.path.join(VENV, "bin", "python")


def ensure_venv():
    py = venv_python()
    if os.path.isfile(py):
        return py
    print("没找到虚拟环境，正在创建…")
    subprocess.check_call([sys.executable, "-m", "venv", VENV])
    print("装依赖…")
    subprocess.check_call([py, "-m", "pip", "install", "-q", "--upgrade", "pip"])
    subprocess.check_call([py, "-m", "pip", "install", "-q", "-r",
                           os.path.join(BASE, "requirements.txt")])
    print("依赖装好了")
    return py


def port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def pick_port(preferred):
    if port_free(preferred):
        return preferred
    for p in range(preferred + 1, preferred + 40):
        if port_free(p):
            print(f"端口 {preferred} 被占用，改用 {p}")
            return p
    raise SystemExit(f"{preferred} 往后 40 个端口都占着，先腾一个出来")


def bundle_root(args):
    """便携包模式：--bundle <根目录>，里面有 python/ 和 app/libs/。"""
    if "--bundle" not in args:
        return None
    i = args.index("--bundle")
    if i + 1 >= len(args):
        return None
    root = os.path.abspath(args[i + 1])
    return root if os.path.isdir(root) else None


def main():
    args = sys.argv[1:]
    no_browser = "--no-browser" in args
    port_arg = None
    if "--port" in args:
        i = args.index("--port")
        if i + 1 < len(args):
            port_arg = args[i + 1]

    root = bundle_root(args)
    if root:
        # 便携包：解释器就在包里，依赖在 app/libs，不动系统也不建 venv。
        # 数据也放在包旁边，这样整个文件夹拷到 U 盘就能带走。
        os.environ.setdefault("GONGWEN_DATA_DIR", os.path.join(root, "data"))
        libs = os.path.join(BASE, "libs")
        if os.path.isdir(libs) and libs not in sys.path:
            sys.path.insert(0, libs)
        py = sys.executable
    else:
        py = ensure_venv()

    # 数据目录与端口交给 paths.py 决定，这里只做端口占用兜底
    sys.path.insert(0, BASE)
    try:
        import paths
        paths.ensure_data_dir()
        data_dir = paths.DATA_DIR
        preferred = int(port_arg) if port_arg else paths.port()
    except Exception as e:                       # noqa: BLE001
        print("读配置失败：", e)
        data_dir = os.path.join(BASE, "data")
        preferred = int(port_arg) if port_arg else 7801

    port = pick_port(preferred)
    url = f"http://127.0.0.1:{port}"

    print()
    print("  文墨 · 公文写作台")
    print(f"  代码：{BASE}")
    print(f"  数据：{data_dir}")
    print(f"  地址：{url}")
    print("  按 Ctrl+C 停止")
    print()

    env = dict(os.environ, PORT=str(port))
    if root:
        # 子进程不继承 sys.path，依赖目录得靠 PYTHONPATH 传下去
        libs = os.path.join(BASE, "libs")
        old_pp = env.get("PYTHONPATH") or ""
        env["PYTHONPATH"] = libs + (os.pathsep + old_pp if old_pp else "")
    proc = subprocess.Popen([py, os.path.join(BASE, "server.py")], env=env)

    if not no_browser:
        # 等服务起来再开浏览器，别开出一个空页面
        for _ in range(80):
            if port_free(port) is False:
                break
            time.sleep(0.25)
        time.sleep(0.4)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    try:
        proc.wait()
    except KeyboardInterrupt:
        print("\n已停止")
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    main()
