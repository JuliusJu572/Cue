"""Run this checkout on loopback using only the standard library for bootstrap."""

import hashlib
import os
import socket
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import venv
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
LOCK = ROOT / "requirements.lock"


def launch():
    if sys.version_info < (3, 11):
        sys.exit("需要 Python 3.11 或更高版本。")
    port = int(os.environ.get("CUE_PORT", "8766"))
    if not 1 <= port <= 65535:
        sys.exit("CUE_PORT 必须在 1 至 65535 之间。")
    base = f"http://{HOST}:{port}"
    url = base + "/#library/movie"
    http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def ready():
        try:
            with http.open(base + "/static/quark-deck.js", timeout=1) as response:
                return b"createCueDeck" in response.read(512)
        except (urllib.error.URLError, OSError):
            return False

    def show():
        print(url, flush=True)
        if os.environ.get("CUE_OPEN_BROWSER", "1") == "1":
            webbrowser.open(url)

    with socket.socket() as sock:
        if sock.connect_ex((HOST, port)) == 0:
            if ready():
                return show()
            sys.exit(f"端口 {port} 已占用。请先退出正在使用此端口的应用。")

    folder = ROOT / ".venv-quark"
    python = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    stamp = folder / ".cue-installed"
    identity = hashlib.sha256(LOCK.read_bytes()).hexdigest() + "-" + sys.implementation.cache_tag
    if not python.is_file() or not stamp.exists() or stamp.read_text() != identity:
        print("正在本项目的独立环境中安装 Cue 依赖…", flush=True)
        venv.EnvBuilder(with_pip=True).create(folder)
        subprocess.run([str(python), "-m", "pip", "install", "-r", str(LOCK)], cwd=ROOT, check=True)
        stamp.write_text(identity)

    end = threading.Event()

    def wait_ready():
        for _ in range(100):
            if end.wait(0.15):
                return
            if ready():
                show()
                return
        print(f"浏览器没有自动打开时，请访问 {url}", flush=True)

    threading.Thread(target=wait_ready, daemon=True).start()
    print("请保留此终端，按 Ctrl+C 停止服务。", flush=True)
    try:
        return subprocess.call(
            [str(python), "-m", "cinebridge", "serve", "--host", HOST, "--port", str(port)], cwd=ROOT
        )
    except KeyboardInterrupt:
        return 130
    finally:
        end.set()


if __name__ == "__main__":
    sys.exit(launch())
