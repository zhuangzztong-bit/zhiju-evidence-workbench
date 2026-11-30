"""Single-process beta website. Private library paths are never mounted or imported."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import threading
import time
from urllib.parse import quote, urlsplit

import pymupdf
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from .accounts import Accounts
from .account_routes import install_account_routes
from .mail import MailSettings, SMTPMailer
from .order_service import OrderWorkflow
from .subscriptions import Subscriptions, QuotaExceeded
from .beta_usage import BetaUsage
from .beta_routes import install_beta_routes
from .subscription_routes import install_subscription_routes
from .proxy import proxy_client
from .note_service import NoteService

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import cite_style  # noqa: E402
from workbench import Workbench  # noqa: E402

COOKIE = "zhiju_session"
MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_ACCOUNT_BYTES = 1024 * 1024 * 1024
MAX_JOBS = 20
MAX_QUEUE = 8


class Service:
    """Own account data, enforce quotas, and queue work through the existing engine."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.accounts = Accounts(self.root / "accounts.sqlite3")
        self.subscriptions = Subscriptions(
            self.root / "subscriptions.sqlite3",
            enabled=os.environ.get("SITE_SUBSCRIPTIONS_ENABLED", "false").lower() == "true",
            catalog_path=os.environ.get("SITE_SUBSCRIPTION_CATALOG") or None,
        )
        self.beta = BetaUsage(self)
        self.max_jobs = int(os.environ.get("SITE_MAX_SAVED_JOBS", "200")) if self.subscriptions.enabled else MAX_JOBS
        if not 1 <= self.max_jobs <= 10000:
            raise ValueError("保存任务上限必须在 1–10000 之间。")
        self.stores = {}
        self.lock = threading.RLock()
        self.worker = threading.Semaphore(1)
        self.attempts = {}
        self.max_accounts = int(os.environ.get("SITE_MAX_ACCOUNTS", "50"))
        self.storage_limit = int(float(os.environ.get("SITE_STORAGE_GB", "10")) * 1024 ** 3)
        if self.max_accounts < 1 or self.storage_limit < 1024 ** 2:
            raise ValueError("网站账户与容量限制必须大于零。")
        self.orders = OrderWorkflow(self)
        self.notes = NoteService(self)

    def ensure_capacity(self, incoming=0):
        used = sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())
        if used + incoming > self.storage_limit or shutil.disk_usage(self.root).free < incoming + 64 * 1024 ** 2:
            raise ValueError("网站资料空间不足，请联系运营者处理后再上传。")

    def register(self, username, password, display_name):
        with self.lock:
            if len(self.accounts.list_users()) >= self.max_accounts:
                raise ValueError("本轮试用名额已满，请联系运营者。")
            user = self.accounts.register(username, password, display_name)
            self.beta.record("registered", user["id"], event_key=user["id"])
            return user

    def store(self, user):
        with self.lock:
            uid = user["id"]  # Only identifiers returned by the account database.
            if uid not in self.stores:
                store = Workbench(self.root / "users" / uid / "jobs")
                store.worker = self.worker
                store.owner_id = uid
                store.location_runner = lambda job, citation, source, cache: self.beta.locate(uid, job, citation, source, cache)
                self.notes.recover(store)
                self.stores[uid] = store
            return self.stores[uid]

    def throttle(self, key, limit, window):
        with self.lock:
            current = time.monotonic()
            self.attempts = {k: [t for t in times if t > current - 900]
                             for k, times in self.attempts.items() if times[-1] > current - 900}
            times = self.attempts.setdefault(key, [])
            if sum(t > current - window for t in times) >= limit:
                raise HTTPException(429, "操作过于频繁，请稍后重试。")
            times.append(current)

    def create(self, store, values):
        with self.lock, store.lock:
            if len(store.jobs) >= self.max_jobs:
                raise ValueError(f"每个账户最多保存 {self.max_jobs} 个任务，请联系运营者处理已结束任务。")
            try:
                with self.subscriptions.reserve_task(store.owner_id, existing_count=len(store.jobs)):
                    return store.create(values.get("title", ""), values.get("topic", ""), values.get("requirements", ""))
            except QuotaExceeded:
                self.beta.exhausted(store.owner_id, "task")
                raise

    def pdf_limit(self, owner_id):
        if not self.subscriptions.enabled:
            return MAX_FILE_BYTES
        current = self.subscriptions.resources_summary(owner_id)["pdf_upload"]
        return MAX_FILE_BYTES if current["unlimited"] else 30 * 1024 * 1024

    def upload(self, store, jid, kind, name, data):
        result = self._upload(store, jid, kind, name, data)
        if kind == "pdf":
            digest = hashlib.sha256(data).hexdigest()
            source = next(s for s in result["sources"] if s["file_sha256"] == digest)
            return self.notes.enqueue(store, jid, source["id"])
        return result

    def _upload(self, store, jid, kind, name, data):
        with self.lock, store.lock:
            job = store._job(jid)
            if kind == "pdf" and getattr(store, "owner_id", None) and len(data) > self.pdf_limit(store.owner_id):
                raise ValueError("中国区 Beta 单篇 PDF 不超过 30 MB。")
            digest = hashlib.sha256(data).hexdigest()
            if not any(f["sha256"] == digest for f in job["files"]):
                self.ensure_capacity(len(data))
                owner_id = getattr(store, "owner_id", None)
                if owner_id:
                    folders = [self.root / "users" / owner_id]
                    folders.extend(self.root / "reviews" / order["review_job_id"]
                                   for order in self.orders.records.list(owner_id=owner_id))
                    used = sum(path.stat().st_size for folder in folders for path in folder.rglob("*")
                               if path.is_file() and path.suffix in {".pdf", ".docx"})
                else:
                    used = sum(f.get("size", 0) for j in store.jobs.values() for f in j["files"])
                if used + len(data) > MAX_ACCOUNT_BYTES:
                    raise ValueError("试用账户文件总量上限为 1 GB，请联系运营者处理已结束任务。")
            if kind != "pdf" or not getattr(store, "owner_id", None):
                return store.upload(jid, kind, name, data)
            try:
                with self.subscriptions.reserve_resource(store.owner_id, "pdf_upload", digest):
                    result = store.upload(jid, kind, name, data)
            except QuotaExceeded:
                self.beta.exhausted(store.owner_id, "pdf_upload")
                raise
            self.beta.record("pdf_uploaded", store.owner_id, event_key=digest)
            return result

    def mutate(self, store, operation, *args, queued=False):
        with self.lock:
            if queued:
                running = sum(j["status"] == "running" for s in self.stores.values()
                              for j in s.list_jobs())
                if running >= MAX_QUEUE:
                    raise HTTPException(429, "当前等待核验的任务较多，请稍后再试。")
            return getattr(store, operation)(*args)


async def read_bytes(request, limit):
    length = request.headers.get("content-length")
    if length:
        try:
            if not 0 <= int(length) <= limit:
                raise HTTPException(413, "上传内容超过当前限制。")
        except ValueError:
            raise HTTPException(400, "请求长度无效。")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise HTTPException(413, "上传内容超过当前限制。")
        data.extend(chunk)
    return bytes(data)


async def read_values(request):
    try:
        values = json.loads(await read_bytes(request, 100_000) or b"{}")
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "请求内容不是有效的 JSON。")
    if not isinstance(values, dict):
        raise HTTPException(400, "请求内容必须为对象。")
    for key in ("source_confirmed", "page_image_checked", "scope_confirmed", "edition_confirmed"):
        if key in values and not isinstance(values[key], bool):
            raise HTTPException(400, "确认项必须为勾选或未勾选，不能使用文字代替。")
    return values


def create_app(data_dir=None, base_url=None, registration_open=None, mailer=None):
    base_url = (base_url or os.environ.get("SITE_BASE_URL", "http://127.0.0.1:8767")).rstrip("/")
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username:
        raise ValueError("SITE_BASE_URL 必须是无路径的完整网站地址。")
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "testserver"}:
        raise ValueError("公开网站必须使用 HTTPS 地址。")
    registration_open = (os.environ.get("SITE_REGISTRATION_OPEN", "true").lower() == "true"
                         if registration_open is None else registration_open)
    service = Service(data_dir or os.environ.get("SITE_DATA_DIR", str(ROOT / "runtime" / "website")))
    uploads = asyncio.Semaphore(2)
    password_checks = asyncio.Semaphore(4)
    @asynccontextmanager
    async def lifespan(app):
        yield
        await run_in_threadpool(service.notes.close)

    app = FastAPI(title="知据 · 论文引文核验", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.service = service
    app.state.base_url = base_url
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[parsed.hostname])
    secure = parsed.scheme == "https"

    @app.middleware("http")
    async def browser_boundary(request, call_next):
        request.scope["client"] = proxy_client(request.scope, os.environ.get("SITE_TRUSTED_PROXY_IPS", ""))
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if request.headers.get("origin") != base_url or request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"error": "请从本站页面提交请求。"}, status_code=403)
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'",
        })
        if secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def input_error(request, exc):
        return JSONResponse({"error": "提交字段或页码无效。"}, status_code=400)

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({"error": "任务或来源不存在。"}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(PermissionError)
    async def forbidden(request, exc):
        return JSONResponse({"error": str(exc)}, status_code=403)

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        # No request payloads, local paths, or document text in public errors.
        return JSONResponse({"error": "处理失败，请稍后重试；已保存的任务可重新打开。"}, status_code=500)

    def session(request, mutation=False):
        result = service.accounts.get_session(request.cookies.get(COOKIE, ""))
        if not result:
            raise HTTPException(401, "请先登录。")
        if mutation and not secrets.compare_digest(request.headers.get("x-csrf-token", "").encode("utf-8"), result["csrf_token"].encode("utf-8")):
            raise HTTPException(403, "登录验证已更新，请刷新页面后重试。")
        return result

    def owned_store(request, jid=None, mutation=False):
        account = session(request, mutation)
        oid = request.path_params.get("oid")
        if oid:
            order = service.orders.assigned(oid, account["user"], mutation=mutation)
            if jid and jid != order["review_job_id"]:
                raise KeyError("核验任务不存在。")
            store = service.orders.review_store(order)
        else:
            store = service.store(account["user"])
        if jid is not None:
            store.view(jid)  # Authorize ownership before reading any upload or file.
        return store

    def signed_in(request, user=None, status=200, result=None):
        previous = request.cookies.get(COOKIE, "")
        if previous:
            service.accounts.revoke_session(previous)
        if result is None:
            result = service.accounts.new_session(user["id"])
        response = JSONResponse({"user": result["user"], "csrf_token": result["csrf_token"]}, status_code=status)
        response.set_cookie(COOKIE, result["token"], max_age=604800, httponly=True, secure=secure,
                            samesite="strict", path="/")
        return response

    def auth_limit(request, username):
        ip = request.client.host if request.client else "unknown"
        # Registrations stay restricted; normal sign-ins behind campus NAT have
        # a larger separate budget, while per-account protection is unchanged.
        registration = request.url.path.endswith("/register")
        service.throttle(("register-ip" if registration else "auth-ip", ip), 20 if registration else 120, 900)
        service.throttle(("auth-name", str(username).lower()[:80]), 10, 900)

    @app.get("/api/health")
    def health():
        return {"ok": True, "app": "zhiju-website", "version": "0.5"}

    @app.get("/api/session")
    def get_session(request: Request):
        result = session(request)
        return {"user": result["user"], "csrf_token": result["csrf_token"]}

    @app.get("/api/citation-styles")
    def citation_styles(request: Request):
        session(request)
        return {"styles": cite_style.styles(), "errors": cite_style.style_errors()}

    @app.post("/api/auth/register")
    async def register(request: Request):
        if not registration_open:
            raise HTTPException(403, "目前暂停新账户注册，已有账户可以登录。")
        values = await read_values(request)
        auth_limit(request, values.get("username", ""))
        async with password_checks:
            user = await run_in_threadpool(service.register, values.get("username", ""),
                                          values.get("password", ""), values.get("display_name", ""))
        return signed_in(request, user, 201)

    @app.post("/api/auth/login")
    async def login(request: Request):
        values = await read_values(request)
        auth_limit(request, values.get("username", ""))
        async with password_checks:
            result = await run_in_threadpool(service.accounts.authenticate_session, values.get("username", ""), values.get("password", ""))
        if not result:
            raise HTTPException(401, "用户名或密码不正确。")
        return signed_in(request, result=result)

    @app.post("/api/auth/logout")
    def logout(request: Request):
        session(request, True)
        service.accounts.revoke_session(request.cookies.get(COOKIE, ""))
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/", secure=secure, httponly=True, samesite="strict")
        return response

    @app.get("/api/operator/orders/{oid}/jobs")
    @app.get("/api/jobs")
    def list_jobs(request: Request):
        return {"jobs": owned_store(request).list_jobs()}

    @app.post("/api/jobs", status_code=201)
    async def create_job(request: Request):
        store = owned_store(request, mutation=True)
        values = await read_values(request)
        return {"job": await run_in_threadpool(service.create, store, values)}

    @app.get("/api/operator/orders/{oid}/jobs/{jid}")
    @app.get("/api/jobs/{jid}")
    def get_job(jid: str, request: Request):
        return {"job": service.notes.view(owned_store(request, jid), jid)}

    @app.get("/api/reading-notes/settings")
    def note_settings(request: Request):
        session(request)
        return service.notes.settings.public_status()

    @app.post("/api/operator/orders/{oid}/jobs/{jid}/reading-notes", status_code=202)
    @app.post("/api/jobs/{jid}/reading-notes", status_code=202)
    async def generate_notes(jid: str, request: Request):
        store = owned_store(request, jid, mutation=True)
        values = await read_values(request)
        service.throttle(("reading-notes", store.owner_id), 30, 60)
        sid = values.get("source_id")
        if sid is not None and (not isinstance(sid, str) or len(sid) > 80):
            raise ValueError("文献编号无效。")
        return {"job": await run_in_threadpool(service.notes.enqueue, store, jid, sid, values.get("force", False))}

    @app.post("/api/operator/orders/{oid}/jobs/{jid}/reading-notes/{sid}/personal")
    @app.post("/api/jobs/{jid}/reading-notes/{sid}/personal")
    async def save_personal_note(jid: str, sid: str, request: Request):
        store = owned_store(request, jid, mutation=True)
        values = await read_values(request)
        return {"job": await run_in_threadpool(service.notes.personal, store, jid, sid, values.get("text", ""))}

    @app.get("/api/operator/orders/{oid}/jobs/{jid}/reading-notes/export")
    @app.get("/api/jobs/{jid}/reading-notes/export")
    async def export_reading_notes(jid: str, request: Request):
        store = owned_store(request, jid)
        data = await run_in_threadpool(service.notes.export, store, jid)
        return Response(data, media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=reading-notes.md"})

    @app.post("/api/jobs/{jid}/files")
    async def upload(jid: str, request: Request, kind: str = "", name: str = ""):
        store = owned_store(request, jid, mutation=True)
        async with uploads:
            limit = service.pdf_limit(store.owner_id) if kind == "pdf" else MAX_FILE_BYTES
            data = await read_bytes(request, limit)
            return {"job": await run_in_threadpool(service.upload, store, jid, kind, name, data)}

    @app.post("/api/operator/orders/{oid}/jobs/{jid}/run", status_code=202)
    @app.post("/api/jobs/{jid}/run", status_code=202)
    def start(jid: str, request: Request):
        store = owned_store(request, jid, mutation=True)
        return {"job": service.mutate(store, "start", jid, queued=True)}

    @app.post("/api/operator/orders/{oid}/jobs/{jid}/citations/{cid}")
    @app.post("/api/jobs/{jid}/citations/{cid}")
    async def edit(jid: str, cid: str, request: Request):
        store = owned_store(request, jid, mutation=True)
        values = await read_values(request)
        return {"job": await run_in_threadpool(service.mutate, store, "edit", jid, cid, values, queued=True)}

    @app.post("/api/operator/orders/{oid}/jobs/{jid}/citations/{cid}/review")
    @app.post("/api/jobs/{jid}/citations/{cid}/review")
    async def review(jid: str, cid: str, request: Request):
        store = owned_store(request, jid, mutation=True)
        values = await read_values(request)
        if request.path_params.get("oid"):
            values["reviewer"] = session(request)["user"]["display_name"]
        return {"job": await run_in_threadpool(service.mutate, store, "save_review", jid, cid, values)}

    @app.post("/api/operator/orders/{oid}/jobs/{jid}/sources/{sid}/pages")
    @app.post("/api/jobs/{jid}/sources/{sid}/pages")
    async def confirm_page(jid: str, sid: str, request: Request):
        store = owned_store(request, jid, mutation=True)
        values = await read_values(request)
        return {"job": await run_in_threadpool(service.mutate, store, "confirm_page", jid, sid, values, queued=True)}

    @app.post("/api/operator/orders/{oid}/jobs/{jid}/sources/{sid}")
    @app.post("/api/jobs/{jid}/sources/{sid}")
    async def update_source(jid: str, sid: str, request: Request):
        store = owned_store(request, jid, mutation=True)
        values = await read_values(request)
        return {"job": await run_in_threadpool(service.mutate, store, "update_source", jid, sid, values)}

    @app.get("/api/operator/orders/{oid}/jobs/{jid}/references")
    @app.get("/api/jobs/{jid}/references")
    def references(jid: str, request: Request, style: str = "gbt7714", download: int = 0,
                   include_uncited: int = 0, validate: int = 0):
        store = owned_store(request, jid)
        result = store.references(jid, style, bool(include_uncited), bool(validate))
        if download:
            name = "references-" + style + (".bib" if style == "bibtex" else ".txt")
            return Response(result["text"].encode("utf-8"), media_type="text/plain; charset=utf-8",
                            headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)})
        return result

    @app.get("/api/operator/orders/{oid}/jobs/{jid}/sources/{sid}/pdf")
    @app.get("/api/jobs/{jid}/sources/{sid}/pdf")
    def pdf_file(jid: str, sid: str, request: Request):
        path = owned_store(request, jid).source_path(jid, sid)
        return FileResponse(path, media_type="application/pdf", filename="source.pdf", content_disposition_type="inline")

    def source_page(request, jid, sid, number, image):
        path = owned_store(request, jid).source_path(jid, sid)
        with pymupdf.open(path) as pdf:
            if not 1 <= number <= len(pdf):
                raise ValueError("页码超出范围。")
            page = pdf[number - 1]
            if image:
                scale = min(1.25, 1800 / max(page.rect.width, page.rect.height, 1))
                return Response(page.get_pixmap(matrix=pymupdf.Matrix(scale, scale)).tobytes("png"), media_type="image/png")
            return {"pdf_page": number, "text": page.get_text("text", sort=True)}

    @app.get("/api/operator/orders/{oid}/jobs/{jid}/sources/{sid}/page/{number}.png")
    @app.get("/api/jobs/{jid}/sources/{sid}/page/{number}.png")
    def page_image(jid: str, sid: str, number: int, request: Request):
        return source_page(request, jid, sid, number, True)

    @app.get("/api/operator/orders/{oid}/jobs/{jid}/sources/{sid}/page/{number}/text")
    @app.get("/api/jobs/{jid}/sources/{sid}/page/{number}/text")
    def page_text(jid: str, sid: str, number: int, request: Request):
        return source_page(request, jid, sid, number, False)

    @app.get("/api/operator/orders/{oid}/jobs/{jid}/export")
    @app.get("/api/jobs/{jid}/export")
    def export(jid: str, request: Request, format: str = "html"):
        store = owned_store(request, jid)
        data, mime, name = store.export(jid, format)
        if getattr(store, "owner_id", None):
            service.beta.record("report_exported", store.owner_id)
        return Response(data, media_type=mime, headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)})

    def operator(request, mutation=False):
        actor = session(request, mutation)["user"]
        if actor.get("role") != "operator":
            raise PermissionError("此页面需要运营者账户。")
        return actor

    @app.get("/api/orders")
    def customer_orders(request: Request):
        actor = session(request)["user"]
        return {"orders": service.orders.records.list(owner_id=actor["id"])}

    @app.post("/api/orders", status_code=201)
    async def submit_order(request: Request):
        actor = session(request, True)["user"]
        values = await read_values(request)
        return {"order": await run_in_threadpool(service.orders.submit, actor, values)}

    @app.post("/api/orders/research/preview")
    async def preview_order_research(request: Request):
        actor = session(request, True)["user"]
        values = await read_values(request)
        return {"preview": await run_in_threadpool(service.orders.preview_research, actor, values)}

    @app.get("/api/operator/orders")
    def operator_orders(request: Request):
        operator(request)
        return {"orders": service.orders.records.list()}

    @app.get("/api/operator/orders/{oid}")
    @app.get("/api/orders/{oid}")
    def get_order(oid: str, request: Request):
        actor = operator(request) if request.url.path.startswith("/api/operator/") else session(request)["user"]
        return {"order": service.orders.view(oid, actor)}

    @app.get("/api/orders/{oid}/research")
    def download_order_research(oid: str, request: Request):
        actor = session(request)["user"]
        data, mime, filename = service.orders.research_file(oid, actor)
        return Response(data, media_type=mime, headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename)})

    @app.post("/api/operator/orders/{oid}/action")
    @app.post("/api/orders/{oid}/action")
    async def order_action(oid: str, request: Request):
        actor = operator(request, True) if request.url.path.startswith("/api/operator/") else session(request, True)["user"]
        values = await read_values(request)
        return {"order": await run_in_threadpool(service.orders.action, oid, actor, values)}

    @app.post("/api/orders/{oid}/files")
    async def order_materials(oid: str, request: Request, kind: str = "", name: str = ""):
        actor = session(request, True)["user"]
        order = service.orders.visible(oid, actor)
        if order["owner_id"] != actor["id"] or order["status"] != "awaiting_materials":
            raise PermissionError("当前订单不能补充文件。")
        async with uploads:
            data = await read_bytes(request, MAX_FILE_BYTES)
            return {"order": await run_in_threadpool(service.orders.add_material, oid, actor, kind, name, data)}

    @app.post("/api/operator/orders/{oid}/deliver")
    async def deliver_order(oid: str, request: Request):
        actor = operator(request, True)
        values = await read_values(request)
        return {"order": await run_in_threadpool(service.orders.deliver, oid, actor, values)}

    @app.get("/api/orders/{oid}/deliveries/{version}/{fmt}")
    def download_delivery(oid: str, version: int, fmt: str, request: Request):
        actor = session(request)["user"]
        data, mime, filename = service.orders.delivery_file(oid, actor, version, fmt)
        return Response(data, media_type=mime, headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename)})

    @app.get("/orders", response_class=HTMLResponse)
    @app.get("/operator", response_class=HTMLResponse)
    def orders_page(request: Request):
        account = service.accounts.get_session(request.cookies.get(COOKIE, ""))
        if not account:
            return RedirectResponse("/login", status_code=303)
        if request.url.path == "/operator":
            operator(request)
        return (ROOT / "website" / "pages" / "orders.html").read_text(encoding="utf-8")

    @app.get("/review/{oid}", response_class=HTMLResponse)
    def review_workspace(oid: str, request: Request):
        actor = operator(request)
        service.orders.assigned(oid, actor)
        page = (ROOT / "web" / "workbench.html").read_text(encoding="utf-8")
        # oid came from an existing database row; no caller-provided HTML is used.
        order = service.orders.assigned(oid, actor)
        page = page.replace('<html lang="zh-CN">', f'<html lang="zh-CN" data-reading-notes="true" data-review-order="{oid}" data-order-status="{order["status"]}" data-api-base="/api/operator/orders/{oid}">')
        return page.replace('<script src="/workbench.js"', '<script src="/site/workspace-auth.js"></script>\n  <script src="/workbench.js"')

    @app.get("/", response_class=HTMLResponse)
    def home():
        service.beta.record("page_view")
        return (ROOT / "website" / "pages" / "index.html").read_text(encoding="utf-8")

    @app.get("/login", response_class=HTMLResponse)
    def login_page():
        return (ROOT / "website" / "pages" / "login.html").read_text(encoding="utf-8")

    @app.get("/subscription", response_class=HTMLResponse)
    def subscription_page():
        return (ROOT / "website" / "pages" / "subscription.html").read_text(encoding="utf-8")

    @app.get("/example", response_class=HTMLResponse)
    def example():
        return (ROOT / "website" / "pages" / "example.html").read_text(encoding="utf-8")

    @app.get("/app", response_class=HTMLResponse)
    def workspace(request: Request):
        current = service.accounts.get_session(request.cookies.get(COOKIE, ""))
        if not current:
            return RedirectResponse("/login", status_code=303)
        service.beta.record("workspace_opened", current["user"]["id"])
        page = (ROOT / "web" / "workbench.html").read_text(encoding="utf-8")
        page = page.replace('<html lang="zh-CN">', '<html lang="zh-CN" data-reading-notes="true" data-research="true">')
        page = page.replace('</head>', '<link rel="stylesheet" href="/site/research.css"><script src="/site/research-manuscript.js" defer></script><script src="/site/research-publications.js" defer></script><script src="/site/research-library.js" defer></script><script src="/site/research.js" defer></script></head>')
        return page.replace('<script src="/workbench.js"', '<script src="/site/workspace-auth.js"></script>\n  <script src="/workbench.js"')

    @app.get("/workbench.js")
    def workspace_js():
        return FileResponse(ROOT / "web" / "workbench.js", media_type="text/javascript")

    @app.get("/workbench.css")
    def workspace_css():
        return FileResponse(ROOT / "web" / "workbench.css", media_type="text/css")

    install_account_routes(app, service, session, read_values, ROOT, COOKIE, secure,
                           mailer if mailer is not None else SMTPMailer(MailSettings.from_env()))
    install_subscription_routes(app, service, session, read_values)
    install_beta_routes(app, service, session, read_values, ROOT)
    from .research_routes import install_research_routes
    install_research_routes(app, owned_store, session, read_values, read_bytes)
    app.mount("/site", StaticFiles(directory=ROOT / "website" / "static"), name="site")
    return app
