"""Legacy parity replay: v0.6 (replica) against v0.5 (reference).

The v0.5 dual-instance harness (core/orders/subs/roles) is reused unchanged
except for its hard-coded roots and artifact directory. Both instances run on
isolated data directories; every difference must be classified as an expected
v0.6 addition or a regression.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

V05_ROOT = Path(os.environ.get("ZHIJU_V05_ROOT", r"D:\CodexWork\Zhiju-Qoder-v05"))
V06_ROOT = Path(os.environ.get("ZHIJU_V06_ROOT", r"D:\CodexWork\Zhiju-Qoder-v06"))
WORK = Path(os.environ.get("ZHIJU_PARITY_WORK", r"D:\CodexWork\tmp\zhiju-v06-test\legacy-parity"))
HARNESS = WORK / "harness"
ARTIFACTS = WORK / "artifacts"
V06_PYTHON = str(V06_ROOT / ".venv" / "Scripts" / "python.exe")
SOURCES = ("replay_lib.py", "replay_core.py", "replay_orders.py", "replay_roles.py", "replay_subs.py")


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def patch(text, replacements):
    for old, new in replacements:
        if old not in text:
            raise RuntimeError(f"patch target missing: {old}")
        text = text.replace(old, new)
    return text


def prepare_harness():
    if HARNESS.exists():
        shutil.rmtree(HARNESS)
    HARNESS.mkdir(parents=True)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    for name in SOURCES:
        shutil.copy2(V05_ROOT / "local" / name, HARNESS / name)

    (HARNESS / "replay_lib.py").write_text(patch((HARNESS / "replay_lib.py").read_text(encoding="utf-8"),
        [(r'ARTIFACTS = Path(r"D:\CodexWork\Zhiju-Qoder-v05\artifacts\replay")',
          f'ARTIFACTS = Path(r"{ARTIFACTS}")')]), encoding="utf-8")

    core_replacements = [
        (r'REPLICA_ROOT = Path(r"D:\CodexWork\Zhiju-Qoder-v05")', f'REPLICA_ROOT = Path(r"{V06_ROOT}")'),
        (r'REFERENCE_ROOT = Path(r"D:\CodexWork\tmp\zhiju-v05-test\reference-src")', f'REFERENCE_ROOT = Path(r"{V05_ROOT}")'),
        (r'REPLICA_DATA = REPLICA_ROOT / "runtime" / "website"', 'REPLICA_DATA = Path(r"%s")' % (WORK / "core-v06-data")),
        (r'REFERENCE_DATA = Path(r"D:\CodexWork\tmp\zhiju-v05-test\ref-data")', 'REFERENCE_DATA = Path(r"%s")' % (WORK / "core-v05-data")),
        (r'PYTHON = str(REPLICA_ROOT / ".venv" / "Scripts" / "python.exe")', f'PYTHON = r"{V06_PYTHON}"'),
    ]
    (HARNESS / "replay_core.py").write_text(patch((HARNESS / "replay_core.py").read_text(encoding="utf-8"),
        core_replacements), encoding="utf-8")

    subs_replacements = [
        (r'REPLICA_ROOT = Path(r"D:\CodexWork\Zhiju-Qoder-v05")', f'REPLICA_ROOT = Path(r"{V06_ROOT}")'),
        (r'REFERENCE_ROOT = Path(r"D:\CodexWork\tmp\zhiju-v05-test\reference-src")', f'REFERENCE_ROOT = Path(r"{V05_ROOT}")'),
        ('DATA = {"replica": Path(r"D:\\CodexWork\\tmp\\zhiju-v05-test\\sub-replica-data"),\n        "reference": Path(r"D:\\CodexWork\\tmp\\zhiju-v05-test\\sub-ref-data")}',
         'DATA = {"replica": Path(r"%s"),\n        "reference": Path(r"%s")}' % (WORK / "subs-v06-data", WORK / "subs-v05-data")),
        (r'PYTHON = str(REPLICA_ROOT / ".venv" / "Scripts" / "python.exe")', f'PYTHON = r"{V06_PYTHON}"'),
    ]
    (HARNESS / "replay_subs.py").write_text(patch((HARNESS / "replay_subs.py").read_text(encoding="utf-8"),
        subs_replacements), encoding="utf-8")

    roles_replacements = [
        (r'REPLICA_ROOT = Path(r"D:\CodexWork\Zhiju-Qoder-v05")', f'REPLICA_ROOT = Path(r"{V06_ROOT}")'),
        (r'REFERENCE_ROOT = Path(r"D:\CodexWork\tmp\zhiju-v05-test\reference-src")', f'REFERENCE_ROOT = Path(r"{V05_ROOT}")'),
        ('DATA = {"replica": Path(r"D:\\CodexWork\\tmp\\zhiju-v05-test\\sub-replica-data"),\n        "reference": Path(r"D:\\CodexWork\\tmp\\zhiju-v05-test\\sub-ref-data")}',
         'DATA = {"replica": Path(r"%s"),\n        "reference": Path(r"%s")}' % (WORK / "subs-v06-data", WORK / "subs-v05-data")),
        (r'PYTHON = str(REPLICA_ROOT / ".venv" / "Scripts" / "python.exe")', f'PYTHON = r"{V06_PYTHON}"'),
    ]
    (HARNESS / "replay_roles.py").write_text(patch((HARNESS / "replay_roles.py").read_text(encoding="utf-8"),
        roles_replacements), encoding="utf-8")


class Instance:
    def __init__(self, label, root, data_dir, subscriptions):
        self.label = label
        self.root = root
        self.data_dir = Path(data_dir)
        self.subscriptions = subscriptions
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.stop_file = WORK / f"{label}.stop"
        self.process = None
        self.log = (WORK / f"{label}.log").open("ab")

    def start(self):
        self.stop_file.unlink(missing_ok=True)
        env = {**os.environ, "SITE_BASE_URL": self.url, "SITE_DATA_DIR": str(self.data_dir),
               "SITE_STOP_FILE": str(self.stop_file), "SITE_NOTES_AI_ENABLED": "false",
               "SITE_SUBSCRIPTIONS_ENABLED": "true" if self.subscriptions else "false",
               "SITE_SUBSCRIPTION_CATALOG": str(self.root / "deploy" / "subscription-plans.example.json"),
               "SITE_MANUAL_PAYMENT_CONTACT": "beta-support@example.com",
               "SITE_MANUAL_PAYMENT_INSTRUCTIONS": "合成测试收款说明：请勿真实付款。FAKE-RECEIPT-* 均为假凭证。",
               "SITE_CROSSREF_SNAPSHOT_DIR": str(V06_ROOT / "snapshots" / "crossref"),
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
               "TEMP": str(WORK), "TMP": str(WORK)}
        self.process = subprocess.Popen([V06_PYTHON, "-m", "website.serve", "--host", "127.0.0.1",
                                         "--port", str(self.port)], cwd=self.root, env=env,
                                        stdout=self.log, stderr=self.log,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(f"{self.label} exited early; see {self.log.name}")
            try:
                with urllib.request.urlopen(self.url + "/api/health", timeout=2) as response:
                    if json.load(response).get("ok"):
                        return
            except (OSError, ValueError):
                time.sleep(0.2)
        raise RuntimeError(f"{self.label} readiness timed out")

    def stop(self):
        if self.process is not None and self.process.poll() is None:
            self.stop_file.touch()
            try:
                self.process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.log.close()


def run_driver(name, replica, reference):
    command = [V06_PYTHON, str(HARNESS / name), "--replica", replica, "--reference", reference]
    completed = subprocess.run(command, cwd=HARNESS, capture_output=True, text=True, encoding="utf-8",
                               env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
                                    "TEMP": str(WORK), "TMP": str(WORK)})
    return {"script": name, "exit_code": completed.returncode,
            "stdout": completed.stdout[-6000:], "stderr": completed.stderr[-3000:]}


def main():
    WORK.mkdir(parents=True, exist_ok=True)
    prepare_harness()
    wanted = set(sys.argv[1].split(",")) if len(sys.argv) > 1 else {"core", "orders", "subs", "roles"}
    instances = [
        Instance("core-v06", V06_ROOT, WORK / "core-v06-data", False),
        Instance("core-v05", V05_ROOT, WORK / "core-v05-data", False),
        Instance("subs-v06", V06_ROOT, WORK / "subs-v06-data", True),
        Instance("subs-v05", V05_ROOT, WORK / "subs-v05-data", True),
    ]
    if wanted & {"core", "orders"}:
        for instance in instances[:2]:
            shutil.rmtree(instance.data_dir, ignore_errors=True)
    if wanted & {"subs", "roles"}:
        for instance in instances[2:]:
            shutil.rmtree(instance.data_dir, ignore_errors=True)
    results = []
    try:
        for instance in instances:
            if instance.label.startswith("core") and not wanted & {"core", "orders"}:
                continue
            if instance.label.startswith("subs") and not wanted & {"subs", "roles"}:
                continue
            instance.start()
            print(f"started {instance.label} on {instance.url}", flush=True)
        if "core" in wanted:
            results.append(run_driver("replay_core.py", instances[0].url, instances[1].url))
            print("core done", flush=True)
        if "orders" in wanted:
            results.append(run_driver("replay_orders.py", instances[0].url, instances[1].url))
            print("orders done", flush=True)
        if "subs" in wanted:
            results.append(run_driver("replay_subs.py", instances[2].url, instances[3].url))
            print("subs done", flush=True)
        if "roles" in wanted:
            results.append(run_driver("replay_roles.py", instances[2].url, instances[3].url))
            print("roles done", flush=True)
    finally:
        for instance in instances:
            instance.stop()
    summary = {"replica": "v0.6", "reference": "v0.5", "results": results,
               "artifacts": str(ARTIFACTS)}
    (WORK / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    for item in results:
        head = item["stdout"].strip().splitlines()
        print(item["script"], "exit", item["exit_code"])
        for line in head[:3]:
            print("   ", line[:400])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
