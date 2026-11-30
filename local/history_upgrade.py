"""Open a v0.5-created project inside v0.6 (history upgrade check).

The v0.5 replay data directory is copied, never modified. v0.6 must show the
legacy paper, notes and citations unchanged, an empty research area, and must
keep a first research save across a restart.
"""
import http.cookiejar
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

V05_DATA = Path(os.environ.get("ZHIJU_V05_DATA", r"D:\CodexWork\tmp\zhiju-v06-test\legacy-parity\core-v05-data"))
WORK = Path(os.environ.get("ZHIJU_UPGRADE_WORK", r"D:\CodexWork\tmp\zhiju-v06-test\history-upgrade"))
V06_ROOT = Path(os.environ.get("ZHIJU_V06_ROOT", r"D:\CodexWork\Zhiju-Qoder-v06"))
PYTHON = str(V06_ROOT / ".venv" / "Scripts" / "python.exe")
PASSWORD = "Test-Passw0rd-2026"


JAR = http.cookiejar.CookieJar()
OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(JAR))


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Server:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.stop_file = WORK / "upgrade.stop"
        self.process = None

    def start(self):
        self.stop_file.unlink(missing_ok=True)
        env = {**os.environ, "SITE_BASE_URL": self.url, "SITE_DATA_DIR": str(self.data_dir),
               "SITE_STOP_FILE": str(self.stop_file), "SITE_NOTES_AI_ENABLED": "false",
               "SITE_SUBSCRIPTIONS_ENABLED": "false",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
               "TEMP": str(WORK), "TMP": str(WORK)}
        self.process = subprocess.Popen([PYTHON, "-m", "website.serve", "--host", "127.0.0.1",
                                         "--port", str(self.port)], cwd=V06_ROOT, env=env,
                                        stdout=(WORK / "server.log").open("ab"),
                                        stderr=(WORK / "server.log").open("ab"),
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(self.url + "/api/health", timeout=2) as response:
                    if json.load(response).get("ok"):
                        return
            except (OSError, ValueError):
                time.sleep(0.2)
        raise RuntimeError("v0.6 instance readiness timed out")

    def stop(self):
        if self.process is not None and self.process.poll() is None:
            self.stop_file.touch()
            try:
                self.process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                self.process.kill()


def main():
    if not V05_DATA.exists():
        raise SystemExit(f"missing v0.5 data directory: {V05_DATA}")
    WORK.mkdir(parents=True, exist_ok=True)
    upgraded = WORK / "upgraded-data"
    shutil.rmtree(upgraded, ignore_errors=True)
    shutil.copytree(V05_DATA, upgraded)

    checks = []
    server = Server(upgraded)
    server.start()
    try:
        def post(path, payload, csrf=None):
            body = json.dumps(payload).encode("utf-8")
            headers = {"Content-Type": "application/json", "Origin": server.url}
            if csrf:
                headers["X-CSRF-Token"] = csrf
            request = urllib.request.Request(server.url + path, data=body, headers=headers, method="POST")
            try:
                with OPENER.open(request, timeout=30) as response:
                    return response.status, json.loads(response.read() or b'{}')
            except urllib.error.HTTPError as error:
                return error.code, json.loads(error.read() or b'{}')

        def get(path):
            with OPENER.open(server.url + path, timeout=30) as response:
                return response.status, json.loads(response.read() or b'{}')

        status, payload = post("/api/auth/login", {"username": "test_cust1", "password": PASSWORD})
        checks.append(("v0.5 account can log in inside v0.6", status == 200, {"status": status}))
        csrf = payload.get("csrf_token")

        status, payload = get("/api/jobs")
        jobs = payload.get("jobs") or []
        checks.append(("legacy job list readable", status == 200 and len(jobs) >= 1,
                       {"status": status, "jobs": len(jobs)}))
        jid = jobs[0]["id"]

        status, payload = get(f"/api/jobs/{jid}")
        job = payload.get("job") or {}
        notes = job.get("source_notes") or {}
        checks.append(("legacy sources, notes and citations readable",
                       status == 200 and len(job.get("sources") or []) >= 1
                       and len(job.get("citations") or []) >= 1 and len(notes) >= 1,
                       {"sources": len(job.get("sources") or []), "citations": len(job.get("citations") or []),
                        "notes": len(notes)}))
        checks.append(("legacy review state readable",
                       any(c.get("verdict") or c.get("status") for c in (job.get("citations") or [])),
                       {"citation_statuses": sorted({str(c.get("status")) for c in (job.get("citations") or [])})}))

        status, payload = get(f"/api/jobs/{jid}/research/overview")
        overview = payload
        checks.append(("research area starts empty for a legacy project",
                       status == 200 and not overview.get("works") and not overview.get("evidence")
                       and not overview.get("claims") and not overview.get("relations"),
                       {"status": status, "works": len(overview.get("works") or []),
                        "evidence": len(overview.get("evidence") or []),
                        "claims": len(overview.get("claims") or [])}))

        status, payload = post(f"/api/jobs/{jid}/research/claims",
                               {"text": "升级后首次保存的合成论点。"}, csrf)
        claim = payload.get("claim") or {}
        checks.append(("first research save accepted in the upgraded project",
                       status in (200, 201) and bool(claim.get("id")), {"status": status}))

        status, payload = post(f"/api/jobs/{jid}/research/works",
                               {"title": "升级后登记的合成题录"}, csrf)
        work = payload.get("work") or {}
        checks.append(("legacy work registration accepted", status in (200, 201) and bool(work.get("id")),
                       {"status": status}))
    finally:
        server.stop()

    server = Server(upgraded)
    server.start()
    try:
        def get2(path):
            with OPENER.open(server.url + path, timeout=30) as response:
                return response.status, json.loads(response.read() or b'{}')
        request = urllib.request.Request(server.url + "/api/auth/login",
                                         data=json.dumps({"username": "test_cust1", "password": PASSWORD}).encode("utf-8"),
                                         headers={"Content-Type": "application/json", "Origin": server.url}, method="POST")
        with OPENER.open(request, timeout=30) as response:
            post_login = json.loads(response.read() or b'{}')
        status, payload = get2(f"/api/jobs/{jid}/research/overview")
        overview = payload
        checks.append(("first research save survives a restart of the upgraded project",
                       status == 200 and len(overview.get("claims") or []) == 1
                       and len(overview.get("works") or []) == 1,
                       {"claims": len(overview.get("claims") or []),
                        "works": len(overview.get("works") or [])}))
        status, payload = get2(f"/api/jobs/{jid}")
        job = payload.get("job") or {}
        checks.append(("legacy data still readable after the research save",
                       len(job.get("citations") or []) >= 1 and len(job.get("source_notes") or {}) >= 1,
                       {"citations": len(job.get("citations") or []),
                        "notes": len(job.get("source_notes") or {})}))
    finally:
        server.stop()

    result = {"status": "passed" if all(item[1] for item in checks) else "failed",
              "source_data_dir": str(V05_DATA), "upgraded_data_dir": str(upgraded),
              "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in checks]}
    (WORK / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
