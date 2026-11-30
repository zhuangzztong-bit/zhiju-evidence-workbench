"""Independent package verification: unpack the source zip and check it.

Steps
  1. read dist/zhiju-website-v06.zip and verify MANIFEST.json against its entries
  2. check that excluded runtime data, credentials and caches are absent from the zip
  3. extract into an isolated directory
  4. start the unpacked copy on a free loopback port and probe it
     (delegated to local/verify_unpack.py)
  5. run the unpacked offline demo

Usage: python local/verify_package.py [--unpack <dir>] [--out <dir>]
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "dist" / "zhiju-website-v06.zip"
FORBIDDEN_PARTS = ("runtime/", "artifacts/", ".venv/", "local/run/", "local/logs/", "__pycache__/")
FORBIDDEN_SUFFIXES = (".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".pyc", ".log", ".env")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_package(unpacked):
    with zipfile.ZipFile(PACKAGE) as archive:
        names = [name.replace("\\", "/") for name in archive.namelist()]
        manifest = json.loads(archive.read("MANIFEST.json").decode("utf-8"))
    listed = {entry["path"]: entry["sha256"] for entry in manifest["files"]}
    packaged = {name for name in names if name != "MANIFEST.json"}
    missing = sorted(set(listed) - packaged)
    extra = sorted(packaged - set(listed))
    mismatches = []
    for name, sha in listed.items():
        target = unpacked / name
        if target.is_file() and digest(target) != sha:
            mismatches.append(name)
    excluded = sorted({name for name in packaged
                       if any(part in name + "/" for part in FORBIDDEN_PARTS)
                       or name.lower().endswith(FORBIDDEN_SUFFIXES)})
    return {"manifest_files": len(listed), "packaged_files": len(packaged),
            "hash_mismatches": mismatches, "missing_files": missing, "extra_files": extra,
            "excluded_entries": excluded}


def run(cmd, cwd):
    completed = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    return completed.returncode, completed.stdout, completed.stderr


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--unpack", default=r"D:\CodexWork\tmp\zhiju-v06-unpack")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    if not PACKAGE.is_file():
        raise SystemExit(f"package not found: {PACKAGE}")
    unpacked = Path(args.unpack)
    unpacked.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(PACKAGE) as archive:
        archive.extractall(unpacked)

    result = {"package": str(PACKAGE), "sha256": digest(PACKAGE), "unpacked_root": str(unpacked)}
    result.update(check_package(unpacked))

    python = unpacked / ".venv" / "Scripts" / "python.exe"
    if not python.is_file():
        raise SystemExit("unpacked copy has no virtual environment; create .venv and install requirements first")
    code, stdout, stderr = run([str(python), str(unpacked / "local" / "verify_unpack.py"), str(unpacked)], unpacked)
    result["unpacked_check_exit_code"] = code
    result["unpacked_checks"] = json.loads((unpacked / "verify-result.json").read_text(encoding="utf-8"))
    demo_out = unpacked / "artifacts" / "offline-demo"
    code, stdout, stderr = run([str(python), str(unpacked / "local" / "offline_demo.py"), "--out", str(demo_out)], unpacked)
    result["unpacked_offline_demo_exit_code"] = code
    result["unpacked_offline_demo"] = json.loads((demo_out / "summary.json").read_text(encoding="utf-8"))
    if stdout.strip():
        result["unpacked_offline_demo_output"] = stdout.strip()[-2000:]

    out = Path(args.out) if args.out else ROOT / "artifacts" / "package-verify"
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.copy2(PACKAGE.with_suffix(".zip.sha256"), out / PACKAGE.with_suffix(".zip.sha256").name)
    print(json.dumps({k: result[k] for k in
                      ("sha256", "manifest_files", "packaged_files", "hash_mismatches", "missing_files",
                       "extra_files", "excluded_entries", "unpacked_check_exit_code",
                       "unpacked_offline_demo_exit_code")}, ensure_ascii=False, indent=2))
    print("record:", out)
    failed = (result["hash_mismatches"] or result["missing_files"] or result["extra_files"]
              or result["excluded_entries"] or result["unpacked_check_exit_code"] != 0
              or result["unpacked_offline_demo_exit_code"] != 0)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
