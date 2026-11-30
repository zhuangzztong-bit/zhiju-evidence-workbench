"""Run one website process; put a TLS reverse proxy in front for internet deployment."""
import argparse
import os
from pathlib import Path
import threading
import uvicorn


def main():
    parser = argparse.ArgumentParser(description="知据网站")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8767)
    args = parser.parse_args()
    if "SITE_BASE_URL" not in os.environ:
        if args.host not in {"localhost", "127.0.0.1"}:
            parser.error("对外监听时必须配置 HTTPS 的 SITE_BASE_URL。")
        os.environ["SITE_BASE_URL"] = f"http://{args.host}:{args.port}"
    config = uvicorn.Config("website.app:create_app", factory=True, host=args.host, port=args.port,
                            workers=1, proxy_headers=False, access_log=False, limit_concurrency=40,
                            timeout_keep_alive=10, timeout_graceful_shutdown=60)
    server = uvicorn.Server(config)
    finished = threading.Event()
    stop_file = os.environ.get("SITE_STOP_FILE")
    watcher = None
    if stop_file:
        def watch_stop():
            while not finished.wait(0.25):
                if Path(stop_file).is_file():
                    server.should_exit = True
                    return
        watcher = threading.Thread(target=watch_stop, name="windows-stop-signal", daemon=True)
        watcher.start()
    try:
        server.run()
    finally:
        finished.set()
        if watcher:
            watcher.join(timeout=2)


if __name__ == "__main__":
    main()
