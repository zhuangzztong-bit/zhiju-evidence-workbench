"""Windows deployment data operations. No package installs or task registration here."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
import uuid


ROLES = ("website", "caddy")


def safe_path(value: str | Path) -> Path:
    """Reject every existing junction/symlink ancestor before resolving a path."""
    path = Path(value).absolute()
    for part in (path, *path.parents):
        if part.is_symlink() or (part.exists() and
                getattr(part.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"Reparse points/symlinks are not allowed: {part}")
    return path.resolve()


def overlaps(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def deployment_directory(value: str | Path) -> Path:
    """Never treat OS/profile roots as a dedicated application/data directory."""
    directory = safe_path(value)
    if directory == Path(directory.anchor):
        raise ValueError("A drive root cannot be a deployment directory")
    for key in ("SystemRoot", "WINDIR", "USERPROFILE", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "PUBLIC"):
        if os.environ.get(key):
            protected = safe_path(os.environ[key])
            if directory == protected or directory in protected.parents:
                raise ValueError(f"Protected OS/profile root cannot be a deployment directory: {directory}")
    windows = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if windows and safe_path(windows) in directory.parents:
        raise ValueError("Deployment directories must not be inside Windows")
    return directory


def load_config(filename: str | Path) -> dict:
    filename = safe_path(filename)
    config = json.loads(filename.read_text(encoding="utf-8-sig"))
    if config.get("schema") != 1:
        raise ValueError("Unsupported configuration schema")
    root = deployment_directory(config["project_root"])
    state = deployment_directory(config["instance_root"])
    if state == Path(state.anchor) or overlaps(root, state):
        raise ValueError("Instance data must be separate from the project directory")
    if filename != state / "instance.json":
        raise ValueError("Configuration must remain in its original instance directory")
    safe_path(config["caddy_path"])
    env = config["environment"]
    parsed = urlsplit(env["SITE_BASE_URL"])
    hostname = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.netloc != hostname or parsed.path or parsed.query
            or parsed.fragment or not re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,63}", hostname)
            or hostname == "example.com" or hostname.endswith(".example.com")):
        raise ValueError("SITE_BASE_URL must be a real HTTPS DNS hostname without a path/port")
    if env.get("SITE_TRUSTED_PROXY_IPS") != "127.0.0.1,::1":
        raise ValueError("Trust only the local Caddy proxy: 127.0.0.1,::1")
    if safe_path(env["SITE_DATA_DIR"]) != state / "data":
        raise ValueError("SITE_DATA_DIR must be the instance data directory")
    if not all(isinstance(key, str) and key.startswith("SITE_") and isinstance(value, str)
               for key, value in env.items()):
        raise ValueError("Environment entries must be SITE_* string values")
    for role in ROLES:
        safe_path(state / "control" / (role + ".lock"))
    return config


def configure(project: Path, state: Path, caddy: Path, base_url: str) -> Path:
    project, state = map(deployment_directory, (project, state))
    caddy = safe_path(caddy)
    filename = state / "instance.json"
    if state.exists() and any(state.iterdir()):
        raise ValueError("Instance directory must be empty; existing configuration/data is preserved")
    state.mkdir(parents=True, exist_ok=True)
    config = {"schema": 1, "project_root": str(project), "instance_root": str(state),
              "caddy_path": str(caddy), "environment": {
                  "SITE_BASE_URL": base_url, "SITE_DATA_DIR": str(state / "data"),
                  "SITE_REGISTRATION_OPEN": "false", "SITE_MAX_ACCOUNTS": "50",
                  "SITE_STORAGE_GB": "10", "SITE_SUBSCRIPTIONS_ENABLED": "true",
                  "SITE_MAX_SAVED_JOBS": "200", "SITE_MANUAL_PAYMENT_CONTACT": "",
                  "SITE_MANUAL_PAYMENT_INSTRUCTIONS": "", "SITE_SUBSCRIPTION_CATALOG": "",
                  "SITE_NOTES_AI_ENABLED": "false", "SITE_NOTES_API_BASE": "https://api.deepseek.com",
                  "SITE_NOTES_API_KEY": "", "SITE_NOTES_MODEL": "deepseek-flash",
                  "SITE_NOTES_MAX_PAGES": "24", "SITE_NOTES_MAX_CHARS": "20000",
                  "SITE_NOTES_MAX_EVIDENCE": "18", "SITE_NOTES_TIMEOUT": "45",
                  "SITE_NOTES_DAILY_AI_LIMIT": "10", "SITE_NOTES_SITE_DAILY_AI_LIMIT": "100",
                  "SITE_TRUSTED_PROXY_IPS": "127.0.0.1,::1"}}
    filename.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        load_config(filename)
    except Exception:
        filename.unlink()  # Only the file this invocation just created.
        raise
    for name in ("data", "logs", "control", "caddy-data", "caddy-config"):
        (state / name).mkdir()
    shutil.copyfile(project / "deploy" / "windows" / "Caddyfile", state / "Caddyfile")
    return filename


class InstanceLock:
    """Cross-process exclusive lock. A crashed process releases it automatically."""

    def __init__(self, filename: Path):
        self.filename = safe_path(filename)
        self.file = None

    def __enter__(self):
        self.file = self.filename.open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                self.file.seek(0)
                if not self.file.read(1):
                    self.file.write(b"0")
                    self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            self.file = None
            raise RuntimeError(f"Instance is active or locked: {self.filename}") from None
        return self

    def __exit__(self, *_):
        if self.file:
            self.file.close()


def active(config: dict, role: str) -> bool:
    try:
        with InstanceLock(Path(config["instance_root"]) / "control" / (role + ".lock")):
            return False
    except RuntimeError:
        return True


def stop(config: dict, timeout: int = 120) -> None:
    state = Path(config["instance_root"])
    # Keep these flags after shutdown so a scheduled retry cannot resurrect a stopped instance.
    for role in ROLES:
        (state / "control" / (role + ".stop")).touch()
    deadline = time.monotonic() + timeout
    while any(active(config, role) for role in ROLES):
        if time.monotonic() >= deadline:
            raise RuntimeError("Graceful stop timed out. Backup refused; inspect logs. No process was killed.")
        time.sleep(0.5)


def files_under(directory: Path):
    safe_path(directory)
    for current, directories, files in os.walk(directory, followlinks=False):
        for name in directories:
            safe_path(Path(current) / name)
        for name in sorted(files):
            filename = safe_path(Path(current) / name)
            if not filename.is_file():
                raise ValueError(f"Not a regular file: {filename}")
            yield filename


def digest(filename: Path) -> str:
    with filename.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def backup(config_path: Path, destination: Path) -> Path:
    config = load_config(config_path)
    state = Path(config["instance_root"])
    destination = safe_path(destination)
    if overlaps(destination, state) or overlaps(destination, Path(config["project_root"])):
        raise ValueError("Backup destination must be outside both data and code directories")
    if not destination.is_dir():
        raise ValueError("Create a private backup directory first")
    # Hold both supervisor locks throughout copying. Start cannot race with the snapshot.
    with InstanceLock(state / "control" / "website.lock"), InstanceLock(state / "control" / "caddy.lock"):
        if not all((state / "control" / (role + ".stop")).exists() for role in ROLES):
            raise RuntimeError("Stop both roles before backup")
        name = "zhiju-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
        temporary = destination / (name + ".incomplete")
        temporary.mkdir()
        for item in ("data", "caddy-data", "caddy-config"):
            source = state / item
            (temporary / item).mkdir()
            for filename in files_under(source):
                target = temporary / item / filename.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(filename, target)
        for item in ("instance.json", "Caddyfile"):
            shutil.copy2(safe_path(state / item), temporary / item)
        entries = [{"path": f.relative_to(temporary).as_posix(), "size": f.stat().st_size,
                    "sha256": digest(f)} for f in files_under(temporary)]
        (temporary / "MANIFEST.json").write_text(json.dumps({"schema": 1, "files": entries}, indent=2), encoding="utf-8")
        final = destination / name
        temporary.rename(final)
        return final


def restore(snapshot: Path, target: Path, config_path: Path) -> Path:
    config = load_config(config_path)
    snapshot, target = safe_path(snapshot), safe_path(target)
    protected = (snapshot, Path(config["instance_root"]), Path(config["project_root"]))
    if target.exists() or not target.parent.is_dir() or any(overlaps(target, p) for p in protected):
        raise ValueError("Restore requires a NEW directory outside the snapshot, live data and code")
    manifest = json.loads(safe_path(snapshot / "MANIFEST.json").read_text(encoding="utf-8"))
    if manifest.get("schema") != 1 or not isinstance(manifest.get("files"), list):
        raise ValueError("Invalid backup manifest")
    validated = []
    seen = set()
    for record in manifest["files"]:
        relative = PurePosixPath(record["path"])
        if (relative.is_absolute() or ".." in relative.parts or "\\" in record["path"]
                or ":" in record["path"] or not relative.parts or record["path"] in seen
                or relative.parts[0] not in {"data", "caddy-data", "caddy-config", "instance.json", "Caddyfile"}):
            raise ValueError("Unsafe or duplicate backup path")
        seen.add(record["path"])
        source = safe_path(snapshot.joinpath(*relative.parts))
        if not source.is_file() or source.stat().st_size != record["size"] or digest(source) != record["sha256"]:
            raise ValueError(f"Backup checksum mismatch: {relative}")
        validated.append((source, relative))
    actual = {p.relative_to(snapshot).as_posix() for p in files_under(snapshot)} - {"MANIFEST.json"}
    if actual != seen or not {"instance.json", "Caddyfile"}.issubset(seen):
        raise ValueError("Backup manifest does not match snapshot files")
    # No existing data is removed, renamed or overwritten, even when a copy fails.
    target.mkdir()
    for item in ("data", "caddy-data", "caddy-config"):
        (target / item).mkdir()
    for source, relative in validated:
        output = target.joinpath(*relative.parts)
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, output)
        if digest(output) != digest(source):
            raise RuntimeError(f"Restored copy failed verification: {relative}")
    shutil.copy2(snapshot / "MANIFEST.json", target / "MANIFEST.json")
    return target


def health(config: dict, public: bool = False) -> dict:
    base = config["environment"]["SITE_BASE_URL"]
    url = base + "/api/health" if public else "http://127.0.0.1:8767/api/health"
    request = Request(url, headers={"Host": urlsplit(base).netloc})
    with build_opener(ProxyHandler({})).open(request, timeout=8) as response:
        result = json.load(response)
    if result.get("ok") is not True or result.get("app") != "zhiju-website":
        raise RuntimeError("Unexpected website health response")
    return {"url": url, "ok": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("configure", "validate", "status", "stop", "prepare-start", "backup", "restore", "health"))
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--caddy", type=Path)
    parser.add_argument("--base-url")
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--public", action="store_true")
    args = parser.parse_args()
    if args.command == "configure":
        print(configure(args.project, args.config.parent, args.caddy, args.base_url))
        return
    config = load_config(args.config)
    if args.command == "validate":
        print("Configuration valid; no secrets displayed.")
    elif args.command == "status":
        print(json.dumps({role: active(config, role) for role in ROLES}))
    elif args.command == "stop":
        stop(config)
        print("Both supervisors stopped.")
    elif args.command == "prepare-start":
        state = Path(config["instance_root"])
        with InstanceLock(state / "control" / "website.lock"), InstanceLock(state / "control" / "caddy.lock"):
            for role in ROLES:
                (state / "control" / (role + ".stop")).unlink(missing_ok=True)
    elif args.command == "backup":
        print(backup(args.config, args.destination))
    elif args.command == "restore":
        print(restore(args.snapshot, args.destination, args.config))
    elif args.command == "health":
        print(json.dumps(health(config, args.public)))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
