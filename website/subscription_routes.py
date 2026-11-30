"""Session-authenticated adapters for manual subscription requests."""
from __future__ import annotations

import os

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool


def install_subscription_routes(app, service, session, read_values):
    contact = os.environ.get("SITE_MANUAL_PAYMENT_CONTACT", "").strip()
    instructions = os.environ.get("SITE_MANUAL_PAYMENT_INSTRUCTIONS", "").strip()
    if len(contact) > 500 or len(instructions) > 4000:
        raise ValueError("订阅联系信息或说明过长。")

    def operator(request, mutation=False):
        actor = session(request, mutation)["user"]
        if actor.get("role") != "operator":
            raise HTTPException(403, "只有运营者可以核对到账并处理订阅申请。")
        return actor

    def summary(actor):
        with service.lock:
            store = service.store(actor)
            return service.subscriptions.summary(actor["id"], existing_count=len(store.jobs))

    @app.get("/api/subscription/plans")
    def plans():
        result = service.subscriptions.plans()
        result["manual_payment"] = {"configured": bool(contact), "contact": contact, "instructions": instructions}
        result["service_limits"] = {"max_saved_jobs": service.max_jobs, "max_file_mb": 100,
                                    "max_pdf_mb": 30 if service.subscriptions.enabled else 100,
                                    "account_storage_mb": 1024}
        result["available_features"] = {"quote_location": True, "page_images": True,
            "automatic_ai_qa": False, "automatic_citation_styles": False, "topic_evidence_search": False}
        return result

    @app.get("/api/subscription")
    def current(request: Request):
        actor = session(request)["user"]
        return {"subscription": summary(actor), "orders": service.subscriptions.list_orders(actor["id"])}

    @app.post("/api/subscription/orders", status_code=201)
    async def create_order(request: Request):
        actor = session(request, True)["user"]
        if not contact or not service.subscriptions.enabled:
            raise HTTPException(503, "订阅申请暂未开放，请稍后再试。")
        values = await read_values(request)
        if set(values) != {"plan_id"}:
            raise ValueError("申请只接受套餐编号；价格和到账状态由服务器确定。")
        service.throttle(("subscription-request", actor["id"]), 20, 900)
        # Initialize lifetime-free migration before activation can create a row.
        await run_in_threadpool(summary, actor)
        order = await run_in_threadpool(service.subscriptions.create_order, actor["id"], values["plan_id"])
        service.beta.record("subscription_requested", actor["id"], event_key=order["id"])
        return {"order": order}

    @app.get("/api/operator/subscription/orders")
    def all_orders(request: Request):
        operator(request)
        users = {user["id"]: user for user in service.accounts.list_users()}
        orders = service.subscriptions.list_orders()
        for order in orders:
            owner = users.get(order["owner_id"], {})
            order["owner_username"] = owner.get("username", "")
            order["owner_name"] = owner.get("display_name", "")
        return {"orders": orders}

    @app.post("/api/operator/subscription/orders/{oid}/confirm")
    async def confirm(request: Request, oid: str):
        actor = operator(request, True)
        values = await read_values(request)
        if values.get("received_confirmed") is not True:
            raise ValueError("请先独立核对真实到账，并勾选到账确认。")
        if set(values) - {"payment_reference", "received_amount_fen", "note", "received_confirmed"}:
            raise ValueError("到账确认包含不支持的字段。")
        order = await run_in_threadpool(service.subscriptions.confirm_order, oid, actor,
                                       values.get("payment_reference"), values.get("received_amount_fen"), values.get("note", ""))
        previous = service.subscriptions.list_orders(order["owner_id"])
        renewal = any(o["id"] != oid and o["status"] == "confirmed" and o.get("activated_at", "") < order["activated_at"] for o in previous)
        service.beta.record("subscription_activated", order["owner_id"], event_key=oid,
                            properties={"price_fen": order["received_amount_fen"], "currency": "CNY",
                                        "plan_id": order["plan"]["id"], "order_id": oid, "is_renewal": renewal})
        return {"order": order}

    @app.post("/api/operator/subscription/orders/{oid}/reject")
    async def reject(request: Request, oid: str):
        actor = operator(request, True)
        values = await read_values(request)
        if set(values) != {"note"}:
            raise ValueError("请提供拒绝原因。")
        order = await run_in_threadpool(service.subscriptions.reject_order, oid, actor, values["note"])
        return {"order": order}
