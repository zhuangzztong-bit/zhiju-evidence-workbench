"""First-party beta feedback and operator-only measurement endpoints."""
from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool


def install_beta_routes(app, service, session, read_values, root):
    def operator(request):
        actor = session(request)["user"]
        if actor.get("role") != "operator":
            raise HTTPException(403, "只有运营者可查看 Beta 数据。")
        return actor

    def citation_for(actor, values):
        store = service.store(actor)
        job = store.view(values.get("job_id"))
        citation = next((item for item in job["citations"] if item["id"] == values.get("citation_id")), None)
        if citation is None:
            raise KeyError("引文不存在。")
        return citation

    @app.post("/api/beta/events")
    async def browser_event(request: Request):
        actor = session(request, True)["user"]
        service.throttle(("beta-event", actor["id"]), 120, 900)
        values = await read_values(request)
        event = values.get("event")
        if event == "subscription_clicked" and set(values) == {"event"}:
            service.beta.record(event, actor["id"])
        elif event == "quote_copied" and set(values) == {"event", "job_id", "citation_id"}:
            citation = await run_in_threadpool(citation_for, actor, values)
            if not citation.get("location", {}).get("matches"):
                raise ValueError("尚未定位到可复制的原文。")
            service.beta.record(event, actor["id"])
        else:
            raise ValueError("不支持的使用事件。")
        return {"ok": True, "measurement": "client_reported"}

    @app.post("/api/beta/feedback")
    async def feedback(request: Request):
        actor = session(request, True)["user"]
        service.throttle(("beta-feedback", actor["id"]), 30, 900)
        values = await read_values(request)
        if set(values) != {"category", "job_id", "citation_id"}:
            raise ValueError("反馈只接受分类和本账户的引文标识。")
        await run_in_threadpool(citation_for, actor, values)
        await run_in_threadpool(service.beta.metrics.feedback, actor["id"], values["category"],
                               values["job_id"], values["citation_id"])
        return {"ok": True, "message": "反馈已记录；尚未据此判定定位错误。"}

    @app.get("/api/operator/beta/metrics")
    def metrics(request: Request):
        operator(request)
        report = service.beta.metrics.report()
        # Receipt totals come from the authoritative ledger, not browser events.
        paid = [o for o in service.subscriptions.list_orders() if o["status"] == "confirmed"]
        report["receipt_ledger"] = {"currency": "CNY", "confirmed_receipts_fen": sum(o["received_amount_fen"] for o in paid),
                                    "payments": len(paid), "mrr_fen": None,
                                    "note": "人工确认到账的累计总额；未减线下退款，不等于 MRR 或利润。"}
        report["dropped_events_this_process"] = service.beta.dropped_events
        return report

    @app.get("/operator/beta", response_class=HTMLResponse)
    def metrics_page(request: Request):
        if not service.accounts.get_session(request.cookies.get("zhiju_session", "")):
            return RedirectResponse("/login", status_code=303)
        operator(request)
        return (root / "website" / "pages" / "beta.html").read_text(encoding="utf-8")

