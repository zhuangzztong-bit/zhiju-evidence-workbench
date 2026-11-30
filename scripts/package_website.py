"""Create a reproducible source-only deployment ZIP from an explicit allowlist.

Never recurse over the repository or infer extra files from a supplied folder.
Runtime data, PDFs, user databases, local configuration and secrets are omitted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
FILES = (
    ".dockerignore",
    "requirements.txt", "requirements-website.txt",
    "scripts/check_source.py", "scripts/locate_quotes.py", "scripts/pdf_core.py",
    "scripts/parse_footnotes.py", "scripts/workbench.py", "scripts/cite_style.py",
    "scripts/citation_spec.py", "scripts/open_website.py",
    "scripts/package_website.py",
    "web/workbench.html", "web/workbench.css", "web/workbench.js",
    "website/__init__.py", "website/accounts.py", "website/app.py", "website/serve.py",
    "website/manage.py", "website/orders.py", "website/order_service.py",
    "website/order_research.py",
    "website/research_store.py", "website/research_routes.py", "website/research_imports.py",
    "website/research_search.py", "website/research_evidence.py", "website/research_citations.py",
    "website/research_publications.py", "website/research_external.py",
    "website/research_openalex.py", "website/research_ris.py", "website/research_reports.py",
    "website/account_routes.py", "website/email_security.py", "website/mail.py",
    "website/beta_usage.py", "website/beta_routes.py", "website/beta_metrics.py",
    "website/subscriptions.py", "website/subscription_routes.py", "website/proxy.py",
    "website/reading_notes.py", "website/note_service.py",
    "website/Dockerfile", "website/Caddyfile.example", "website/README.md",
    "website/DEPLOYMENT.md",
    "website/EMAIL_SETUP.md",
    "website/READING_NOTES.md",
    "website/SUBSCRIPTIONS.md", "website/WINDOWS_DEPLOYMENT.md",
    "website/pages/index.html", "website/pages/login.html", "website/pages/example.html",
    "website/pages/orders.html",
    "website/pages/account.html",
    "website/pages/subscription.html", "website/pages/beta.html", "website/static/beta.js",
    "docs/PRODUCT_STRATEGY_CN_BETA.md",
    "website/static/site.css", "website/static/site.js", "website/static/auth.js",
    "website/static/workspace-auth.js", "website/static/orders.js", "website/static/orders.css",
    "website/static/account.js",
    "website/static/research.css", "website/static/research.js", "website/static/research-library.js",
    "website/static/research-manuscript.js", "website/static/research-publications.js",
    "website/static/subscription.js", "website/static/subscription.css",
    "deploy/compose.yaml", "deploy/Caddyfile", "deploy/.env.example", "deploy/healthcheck.py",
    "deploy/subscription-plans.example.json",
    "deploy/windows/manage.ps1", "deploy/windows/operations.py", "deploy/windows/supervisor.py", "deploy/windows/Caddyfile",
    # Operator tooling: reviewed demo, drill and PowerShell entry points. No user data, no logs.
    "local/ops.ps1", "local/offline_demo.py", "local/backup_restore_drill.py",
    "local/make_materials.py", "local/test_paths.py", "local/requirements-test.txt",
    "local/verify_unpack.py",
    "交付说明.md", "运维手册.md",
)


def selected_files(root, platform="all"):
    if platform not in {"all", "windows"}:
        raise ValueError("Unsupported deployment platform")
    linux_only = {".dockerignore", "website/Dockerfile", "website/Caddyfile.example", "deploy/compose.yaml", "deploy/Caddyfile", "deploy/.env.example"}
    selected = [name for name in FILES if platform != "windows" or name not in linux_only]
    # Citation standards are data: every specs/*.json ships, including ones the
    # operator added after delivery. Discovered, not listed, so a new school
    # template never needs a packaging change. Resolve against the tree being
    # packaged, not this module's own project.
    specs = Path(root) / "specs"
    if specs.is_dir():
        selected.extend(f"specs/{path.name}" for path in sorted(specs.iterdir()) if path.is_file())
    # Captured public provider responses ship as offline demo material. They are
    # inert unless the operator points SITE_CROSSREF_SNAPSHOT_DIR at this folder.
    snapshots = Path(root) / "snapshots" / "crossref"
    if snapshots.is_dir():
        selected.extend(f"snapshots/crossref/{path.name}" for path in sorted(snapshots.iterdir()) if path.is_file())
    return tuple(selected)


def source_files(root: Path, platform="all") -> dict[str, bytes]:
    root = root.resolve(strict=True)
    selected = {}
    for name in sorted(selected_files(root, platform)):
        path = root / name
        # Reject symlinks and junctions escaping the root, including ancestor folders.
        if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != root and root in p.parents):
            raise ValueError(f"Refusing linked source file: {name}")
        resolved = path.resolve(strict=True)
        if resolved != path or root not in resolved.parents or not resolved.is_file():
            raise ValueError(f"Source is not a regular file inside the project: {name}")
        selected[name] = path.read_bytes()
    return selected


def make_package(root: Path, output: Path, platform="all") -> dict:
    selected = source_files(root, platform)
    manifest = {
        "format": 1,
        "platform": platform,
        "purpose": "zhiju-website source-only deployment; no customer data or credentials",
        "files": [{"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                  for name, data in selected.items()],
    }
    selected["MANIFEST.json"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    output = output.resolve()
    if output in [(root / name).resolve() for name in FILES]:
        raise ValueError("Output cannot replace a source file")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".zhiju-package-", suffix=".zip", dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
        with ZipFile(temporary, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
            for name, data in sorted(selected.items()):
                info = ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
                info.compress_type = ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
        os.replace(temporary, output)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(output.suffix + ".sha256").write_text(f"{digest}  {output.name}\n", encoding="utf-8")
    return {"output": str(output), "sha256": digest, "source_file_count": len(manifest["files"])}


def main():
    parser = argparse.ArgumentParser(description="打包知据网站代码，不包含任何用户资料、文献或密钥")
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "zhiju-website.zip")
    parser.add_argument("--platform", choices=("all", "windows"), default="all")
    args = parser.parse_args()
    result = make_package(ROOT, args.output, args.platform)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
