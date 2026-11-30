"""Email verification HTTP adapter. Documents never enter the mail channel."""
from __future__ import annotations

import asyncio
import logging
import secrets

from fastapi import BackgroundTasks, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from .email_security import EmailSecurity, RateLimitError, normalize_email


def install_account_routes(app, service, session, read_values, root, cookie, secure, mailer):
    security = EmailSecurity(service.accounts)
    app.state.email_security = security
    app.state.mailer = mailer
    mail_slots = asyncio.Semaphore(2)
    password_slots = asyncio.Semaphore(2)

    def require_mail():
        if not mailer.enabled:
            raise HTTPException(503, "邮箱验证暂未开通，请稍后再试。")

    def limit(request, category, identity, limit=12):
        ip = request.client.host if request.client else "unknown"
        service.throttle(("email-ip", category, ip), limit, 900)
        service.throttle(("email-identity", category, identity), limit, 900)

    def public_receipt(delivery, message):
        return {"message": message, "challenge_id": delivery["challenge_id"] if delivery else secrets.token_urlsafe(32),
                "retry_after": 60, "expires_in": 600}

    async def send(delivery, purpose):
        async with mail_slots:
            try:
                await run_in_threadpool(mailer.send_code, delivery["recipient"], delivery["code"], purpose)
            except Exception:
                await run_in_threadpool(security.mark_delivery, delivery["challenge_id"], False)
                logging.getLogger(__name__).warning("Verification mail delivery failed; code invalidated.")
                return False
            return await run_in_threadpool(security.mark_delivery, delivery["challenge_id"], True)

    async def authenticated_request(request, purpose):
        actor = session(request, True)["user"]
        require_mail()
        values = await read_values(request)
        limit(request, "send", actor["id"])
        service.throttle(("email-global", "send"), 100, 900)
        async with password_slots:
            try:
                if purpose == "bind":
                    delivery = await run_in_threadpool(security.request_email_binding, actor["id"],
                                                      values.get("current_password", ""), values.get("email", ""))
                else:
                    delivery = await run_in_threadpool(security.request_password_change, actor["id"], values.get("current_password", ""))
            except RateLimitError as exc:
                raise HTTPException(429, str(exc), headers={"Retry-After": str(exc.retry_after)}) from None
        if not await send(delivery, purpose):
            raise HTTPException(503, "验证码暂时未能发送，请稍后重试。")
        return public_receipt(delivery, "验证码已提交发送，请查收邮箱（含垃圾邮件）。")

    def password_changed():
        response = JSONResponse({"message": "密码已更新，所有设备需要重新登录。"})
        response.delete_cookie(cookie, path="/", secure=secure, httponly=True, samesite="strict")
        return response

    @app.get("/api/auth/capabilities")
    def capabilities():
        return {"email_enabled": bool(mailer.enabled)}

    @app.get("/account", response_class=HTMLResponse)
    def account_page(request: Request):
        if not service.accounts.get_session(request.cookies.get(cookie, "")):
            return RedirectResponse("/login", status_code=303)
        return (root / "website" / "pages" / "account.html").read_text(encoding="utf-8")

    @app.post("/api/account/email/request")
    async def request_binding(request: Request):
        return await authenticated_request(request, "bind")

    @app.post("/api/account/email/confirm")
    async def confirm_binding(request: Request):
        actor = session(request, True)["user"]
        values = await read_values(request)
        limit(request, "confirm", actor["id"], 20)
        async with password_slots:
            user = await run_in_threadpool(security.confirm_email_binding, actor["id"], values.get("current_password", ""),
                                           values.get("email", ""), values.get("challenge_id", ""), values.get("code", ""))
        return {"message": "邮箱已绑定并验证。", "user": user}

    @app.post("/api/account/password/request")
    async def request_change(request: Request):
        return await authenticated_request(request, "change")

    @app.post("/api/account/password/confirm")
    async def confirm_change(request: Request):
        actor = session(request, True)["user"]
        values = await read_values(request)
        limit(request, "confirm", actor["id"], 20)
        async with password_slots:
            await run_in_threadpool(security.confirm_password_change, actor["id"], values.get("current_password", ""),
                                    values.get("challenge_id", ""), values.get("code", ""), values.get("new_password", ""))
        return password_changed()

    @app.post("/api/auth/password/request")
    async def request_reset(request: Request, background_tasks: BackgroundTasks):
        require_mail()
        values = await read_values(request)
        email = normalize_email(values.get("email", ""))
        limit(request, "send", email)
        service.throttle(("email-global", "send"), 100, 900)
        try:
            delivery = await run_in_threadpool(security.request_password_reset, email)
        except RateLimitError:
            # A known and unknown address get the same public receipt, including
            # when the private per-account cooldown blocks a new delivery.
            delivery = None
        if delivery:
            # SMTP is after the HTTP response, so provider latency does not
            # disclose whether this email belongs to an account.
            background_tasks.add_task(send, delivery, "reset")
        return public_receipt(delivery, "如果该邮箱已绑定账户，系统会尝试发送验证码。请查收邮箱或稍后重试。")

    @app.post("/api/auth/password/reset")
    async def confirm_reset(request: Request):
        values = await read_values(request)
        email = normalize_email(values.get("email", ""))
        limit(request, "reset", email, 20)
        async with password_slots:
            await run_in_threadpool(security.reset_password, email, values.get("challenge_id", ""),
                                    values.get("code", ""), values.get("new_password", ""))
        return password_changed()

