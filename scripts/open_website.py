"""User-run Windows shortcut: start the website if needed, then open its home."""
from pathlib import Path
import json
from datetime import datetime
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
URL = "http://127.0.0.1:8767"


def log_event(message):
    # A locked or unwritable diagnostic file must not prevent opening a
    # healthy service, especially when the project lives under OneDrive.
    try:
        folder = ROOT / "runtime" / "website"
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "launcher.log").open("a", encoding="utf-8") as log:
            log.write(f"{datetime.now().isoformat(timespec='seconds')} {message}\n")
    except OSError:
        pass


def ready():
    try:
        with urllib.request.urlopen(URL + "/api/health", timeout=1) as response:
            return json.load(response).get("app") == "zhiju-website"
    except (OSError, ValueError, urllib.error.URLError):
        return False


def main():
    log_event("Launcher started")
    if not ready():
        runtime = ROOT / "runtime" / "website"
        runtime.mkdir(parents=True, exist_ok=True)
        executable = ROOT / ".venv" / "Scripts" / "pythonw.exe"
        if not executable.exists():
            executable = Path(sys.executable)
        with (runtime / "server.log").open("a", encoding="utf-8") as output:
            subprocess.Popen([str(executable), "-X", "utf8", "-m", "website.serve"], cwd=ROOT,
                             stdout=output, stderr=output,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for _ in range(30):
            if ready():
                break
            time.sleep(.3)
    if not ready():
        raise RuntimeError("知据网站未能启动。可将 runtime/website/server.log 中的错误交给我检查。")
    log_event("Website health check passed")
    if not webbrowser.open(URL):
        raise RuntimeError("网站已经运行，但 Windows 没能打开浏览器。请打开 Chrome，将以下地址粘贴到地址栏：\n" + URL)
    log_event("Windows accepted browser launch request (window visibility unverified)")


def entrypoint():
    try:
        main()
        return 0
    except Exception as exc:
        try:
            log_event(traceback.format_exc())
        except OSError:
            pass
        message = str(exc) + "\n\n网站地址：" + URL + "\n启动记录：" + str(ROOT / "runtime" / "website" / "launcher.log")
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, "知据网站启动提示", 0x10)
        else:
            print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(entrypoint())
