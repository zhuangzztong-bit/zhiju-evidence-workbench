"""Durable manual-payment subscriptions and transactional task creation quotas.

This ledger does not process money. Only an authenticated operator can record an
independently verified receipt; callers must never treat a request as payment.
"""
from __future__ import annotations

import copy
import json
import re
import sqlite3
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path


_ID = re.compile(r"[a-f0-9]{32}\Z", re.ASCII)
_RESOURCE_KEY = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
_PLAN = re.compile(r"[a-z][a-z0-9_-]{0,39}\Z", re.ASCII)
_FREE_RESOURCES = {"pdf_upload": 5, "page_lookup": 10}
_RESOURCE_NAMES = {"pdf_upload": "PDF 上传", "page_lookup": "引文页码核验", "task": "新建任务"}
_DEFAULT_PLANS = [{"id": "cn_beta30", "name": "中国区 Beta 会员", "price_fen": 1990,
                   "duration_days": 30, "task_limit": 10,
                   "resources": {"pdf_upload": 100, "page_lookup": 100}}]


class QuotaExceeded(ValueError):
    """A metered resource was exhausted; never present this as a failed match."""

    def __init__(self, resource):
        self.resource = resource
        message = ("新建任务次数已用完或套餐已到期，请在订阅页面申请套餐；已有任务仍可打开。"
                   if resource == "task" else
                   f"{_RESOURCE_NAMES[resource]}额度已用完或会员已到期，请前往订阅页面；已有资料仍可查看和导出。")
        super().__init__(message)


def _now():
    return datetime.now(timezone.utc)


def _stamp(value):
    return value.isoformat(timespec="microseconds")


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("账户或申请编号无效。")
    return value


def _text(value, label, maximum=1000, required=True, multiline=False):
    if not isinstance(value, str) or len(value) > maximum or any(
        (ord(ch) < 32 and not (multiline and ch in "\r\n\t"))
        or ord(ch) == 127 or 0xD800 <= ord(ch) <= 0xDFFF for ch in value
    ):
        raise ValueError(f"{label}格式无效。")
    value = value.strip()
    if required and not value:
        raise ValueError(f"请填写{label}。")
    return value


def _integer(value, label, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{label}必须为 {minimum}–{maximum} 范围内的整数。")
    return value


class Subscriptions:
    def __init__(self, db_path, enabled=True, catalog_path=None):
        if not isinstance(enabled, bool):
            raise ValueError("订阅开关必须为布尔值。")
        self.enabled = enabled
        self.db_path = Path(db_path)
        plans = copy.deepcopy(_DEFAULT_PLANS)
        if catalog_path:
            path = Path(catalog_path)
            if path.stat().st_size > 100_000:
                raise ValueError("订阅套餐配置文件过大。")
            try:
                catalog = json.loads(path.read_text(encoding="utf-8-sig"))
            except (UnicodeError, ValueError) as exc:
                raise ValueError("订阅套餐配置不是有效的 UTF-8 JSON。") from exc
            if not isinstance(catalog, dict) or set(catalog) != {"plans"}:
                raise ValueError("订阅套餐配置必须只包含 plans。")
            plans = catalog["plans"]
        if not isinstance(plans, list) or not 1 <= len(plans) <= 20:
            raise ValueError("订阅套餐数量必须为 1–20。")
        ids = set()
        for plan in plans:
            required = {"id", "name", "price_fen", "duration_days", "task_limit"}
            if not isinstance(plan, dict) or not required <= set(plan) or set(plan) - required - {"resources"}:
                raise ValueError("订阅套餐字段无效。")
            pid = plan["id"]
            if not isinstance(pid, str) or not _PLAN.fullmatch(pid) or pid == "free" or pid in ids:
                raise ValueError("订阅套餐编号无效或重复。")
            ids.add(pid)
            plan["name"] = _text(plan["name"], "套餐名称", 80)
            _integer(plan["price_fen"], "套餐价格（分）", 1, 1_000_000)
            _integer(plan["duration_days"], "套餐天数", 1, 366)
            _integer(plan["task_limit"], "套餐任务次数", 1, 10_000)
            if "resources" in plan:
                resources = plan["resources"]
                if not isinstance(resources, dict) or set(resources) - set(_FREE_RESOURCES):
                    raise ValueError("订阅套餐资源字段无效。")
                for resource, limit in resources.items():
                    _integer(limit, f"{_RESOURCE_NAMES[resource]}额度", 0, 1_000_000)
        self._plans = {plan["id"]: plan for plan in plans}
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS subscription_accounts (
                    owner_id TEXT PRIMARY KEY,
                    free_used INTEGER NOT NULL CHECK(free_used IN (0, 1)),
                    paid_remaining INTEGER NOT NULL DEFAULT 0 CHECK(paid_remaining >= 0),
                    plan_id TEXT,
                    expires_at TEXT
                );
                CREATE TABLE IF NOT EXISTS subscription_orders (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'confirmed', 'rejected')),
                    receipt_key TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    record TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS subscription_orders_owner
                    ON subscription_orders(owner_id, created_at);
                CREATE UNIQUE INDEX IF NOT EXISTS subscription_pending_plan
                    ON subscription_orders(owner_id, plan_id) WHERE status = 'pending';
                CREATE TABLE IF NOT EXISTS subscription_audit (
                    id TEXT PRIMARY KEY, order_id TEXT NOT NULL, actor_id TEXT NOT NULL,
                    action TEXT NOT NULL, created_at TEXT NOT NULL, record TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS subscription_resources (
                    owner_id TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    free_used INTEGER NOT NULL DEFAULT 0 CHECK(free_used >= 0),
                    paid_remaining INTEGER NOT NULL DEFAULT 0 CHECK(paid_remaining >= 0),
                    unlimited_until TEXT,
                    PRIMARY KEY(owner_id, resource)
                );
                CREATE TABLE IF NOT EXISTS subscription_resource_uses (
                    owner_id TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    use_key TEXT NOT NULL,
                    bucket TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, resource, use_key)
                );
                CREATE TABLE IF NOT EXISTS subscription_migrations (
                    name TEXT PRIMARY KEY
                );
            """)
            # The former ledger had no resource meters. Preserve every existing
            # paid term, including unknown custom plans, without rewriting orders.
            # The marker and seeded rows commit together, so restart is safe.
            db.execute("BEGIN IMMEDIATE")
            migration = "resource-quotas-v1"
            if not db.execute("SELECT 1 FROM subscription_migrations WHERE name = ?", (migration,)).fetchone():
                for resource in _FREE_RESOURCES:
                    db.execute("""INSERT OR IGNORE INTO subscription_resources
                        (owner_id, resource, unlimited_until)
                        SELECT owner_id, ?, expires_at FROM subscription_accounts""", (resource,))
                db.execute("INSERT INTO subscription_migrations(name) VALUES (?)", (migration,))

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.db_path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def plans(self):
        return {"enabled": self.enabled, "currency": "CNY", "auto_renew": False,
                "market": "CN", "locale": "zh-CN", "trial_days": None,
                "payment_mode": "manual_verification",
                "free": {"id": "free", "name": "免费体验", "task_limit": 1,
                         "resources": copy.deepcopy(_FREE_RESOURCES),
                         "trial_days": None, "no_expiry": True},
                "plans": copy.deepcopy(list(self._plans.values()))}

    @staticmethod
    def _account(db, owner_id, existing_count=0):
        _identifier(owner_id)
        _integer(existing_count, "已有任务数量", 0, 1_000_000_000)
        db.execute("INSERT OR IGNORE INTO subscription_accounts(owner_id, free_used) VALUES (?, ?)",
                   (owner_id, int(existing_count > 0)))
        for resource in _FREE_RESOURCES:
            db.execute("INSERT OR IGNORE INTO subscription_resources(owner_id, resource) VALUES (?, ?)",
                       (owner_id, resource))
        if existing_count:
            # Also reconcile jobs created while subscription gating was disabled.
            db.execute("UPDATE subscription_accounts SET free_used = 1 WHERE owner_id = ?", (owner_id,))
        return db.execute("SELECT * FROM subscription_accounts WHERE owner_id = ?", (owner_id,)).fetchone()

    def _summary(self, row, now):
        active = bool(row["expires_at"] and datetime.fromisoformat(row["expires_at"]) > now)
        free = 1 - row["free_used"]
        paid = row["paid_remaining"] if active else 0
        return {"enabled": self.enabled, "active": active,
                "plan_id": row["plan_id"] if active else "free", "expires_at": row["expires_at"],
                "free_remaining_tasks": free, "paid_remaining_tasks": paid,
                "remaining_tasks": free + paid, "auto_renew": False}

    def summary(self, owner_id, existing_count=0):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._account(db, owner_id, existing_count)
            now = _now()
            result = self._summary(row, now)
            result["resources"] = self._resources_summary(db, row, now)
            return result

    @staticmethod
    def _resources_summary(db, account, now):
        active = bool(account["expires_at"] and datetime.fromisoformat(account["expires_at"]) > now)
        result = {}
        for row in db.execute("SELECT * FROM subscription_resources WHERE owner_id = ?", (account["owner_id"],)):
            resource = row["resource"]
            if resource not in _FREE_RESOURCES:
                continue
            free = max(0, _FREE_RESOURCES[resource] - row["free_used"])
            paid = row["paid_remaining"] if active else 0
            unlimited = bool(active and row["unlimited_until"] and datetime.fromisoformat(row["unlimited_until"]) > now)
            result[resource] = {
                "free_limit": _FREE_RESOURCES[resource], "free_remaining": free,
                "paid_remaining": None if unlimited else paid,
                "remaining": None if unlimited else free + paid,
                "paid_limited_remaining": paid, "no_expiry": True,
                "unlimited": unlimited,
                "unlimited_until": row["unlimited_until"] if unlimited else None,
                "expires_at": account["expires_at"],
            }
        return result

    def resources_summary(self, owner_id):
        return self.summary(owner_id)["resources"]

    @contextmanager
    def reserve_resource(self, owner_id, resource, key):
        """Reserve one distinct resource use and commit only on success.

        The caller hashes the resource identity (file bytes, or a citation plus
        source hash and quote). Repeating a successful key never charges again,
        even after renewal. A failed operation raises inside this context to
        roll back both its debit and deduplication entry. This transaction holds
        the SQLite write lock; keep the enclosed operation bounded.
        """
        _identifier(owner_id)
        if not isinstance(resource, str) or resource not in _FREE_RESOURCES:
            raise ValueError("未知的计量资源。")
        if not isinstance(key, str) or not _RESOURCE_KEY.fullmatch(key):
            raise ValueError("资源计量键必须为小写 SHA-256。")
        metadata = {"resource": resource, "key": key, "charged": False}
        if not self.enabled:
            yield {**metadata, "bucket": "disabled"}
            return
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            account = self._account(db, owner_id)
            used = db.execute("SELECT bucket FROM subscription_resource_uses WHERE owner_id = ? AND resource = ? AND use_key = ?",
                              (owner_id, resource, key)).fetchone()
            if used:
                yield {**metadata, "bucket": "duplicate", "original_bucket": used["bucket"]}
                return
            available = self._resources_summary(db, account, _now())[resource]
            if available["free_remaining"]:
                bucket = "free"
                db.execute("UPDATE subscription_resources SET free_used = free_used + 1 WHERE owner_id = ? AND resource = ?",
                           (owner_id, resource))
            elif available["unlimited"]:
                bucket = "legacy_unlimited"
            elif available["paid_remaining"]:
                bucket = "paid"
                db.execute("UPDATE subscription_resources SET paid_remaining = paid_remaining - 1 WHERE owner_id = ? AND resource = ?",
                           (owner_id, resource))
            else:
                raise QuotaExceeded(resource)
            db.execute("INSERT INTO subscription_resource_uses(owner_id, resource, use_key, bucket, created_at) VALUES (?, ?, ?, ?, ?)",
                       (owner_id, resource, key, bucket, _stamp(_now())))
            yield {**metadata, "charged": bucket != "legacy_unlimited", "bucket": bucket}

    @contextmanager
    def reserve_task(self, owner_id, existing_count=0):
        """Consume once only if enclosed creation succeeds; serialize last quota.

        The caller must keep its task-store lock across this context. A thrown
        exception rolls back the debit. Existing jobs are never gated by this.
        The lifetime free task is always used first, including after purchase;
        reconciliation of existing jobs therefore never subtracts paid quota.
        """
        if not self.enabled:
            yield None
            return
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._account(db, owner_id, existing_count)
            available = self._summary(row, _now())
            if available["free_remaining_tasks"]:
                db.execute("UPDATE subscription_accounts SET free_used = 1 WHERE owner_id = ?", (owner_id,))
            elif available["paid_remaining_tasks"]:
                db.execute("UPDATE subscription_accounts SET paid_remaining = paid_remaining - 1 WHERE owner_id = ?", (owner_id,))
            else:
                raise QuotaExceeded("task")
            yield self._summary(self._account(db, owner_id), _now())

    @staticmethod
    def _read(db, order_id):
        if not isinstance(order_id, str) or not _ID.fullmatch(order_id):
            raise KeyError("订阅申请不存在。")
        row = db.execute("SELECT record FROM subscription_orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            raise KeyError("订阅申请不存在。")
        return json.loads(row["record"])

    @staticmethod
    def _event(db, order, actor, action, note, now):
        event = {"id": uuid.uuid4().hex, "actor_id": actor["id"], "actor_role": actor["role"],
                 "action": action, "note": note, "created_at": _stamp(now)}
        order["updated_at"] = event["created_at"]
        order["events"].append(event)
        db.execute("INSERT INTO subscription_audit VALUES (?, ?, ?, ?, ?, ?)",
                   (event["id"], order["id"], actor["id"], action, event["created_at"],
                    json.dumps(event, ensure_ascii=False)))

    @staticmethod
    def _operator(actor):
        if not isinstance(actor, dict) or actor.get("role") != "operator":
            raise PermissionError("只有运营者可以核对到账并处理订阅申请。")
        _identifier(actor.get("id"))

    def create_order(self, owner_id, plan_id):
        _identifier(owner_id)
        if not self.enabled:
            raise ValueError("订阅申请暂未开放。")
        if not isinstance(plan_id, str) or plan_id not in self._plans:
            raise ValueError("请选择有效的订阅套餐。")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT record FROM subscription_orders WHERE owner_id = ? AND plan_id = ? AND status = 'pending'",
                                  (owner_id, plan_id)).fetchone()
            if existing:
                return json.loads(existing["record"])
            now = _now()
            order = {"id": uuid.uuid4().hex, "owner_id": owner_id, "plan": copy.deepcopy(self._plans[plan_id]),
                     "currency": "CNY", "status": "pending", "created_at": _stamp(now),
                     "updated_at": _stamp(now), "payment_reference": None, "received_amount_fen": None,
                     "note": "", "events": []}
            self._event(db, order, {"id": owner_id, "role": "customer"}, "request", "", now)
            db.execute("INSERT INTO subscription_orders(id, owner_id, plan_id, status, created_at, record) VALUES (?, ?, ?, ?, ?, ?)",
                       (order["id"], owner_id, plan_id, "pending", order["created_at"], json.dumps(order, ensure_ascii=False)))
            return order

    def list_orders(self, owner_id=None):
        with self._connect() as db:
            if owner_id is None:
                rows = db.execute("SELECT record FROM subscription_orders ORDER BY created_at DESC, id").fetchall()
            else:
                _identifier(owner_id)
                rows = db.execute("SELECT record FROM subscription_orders WHERE owner_id = ? ORDER BY created_at DESC, id", (owner_id,)).fetchall()
            return [json.loads(row["record"]) for row in rows]

    def get_order(self, order_id):
        with self._connect() as db:
            return self._read(db, order_id)

    def confirm_order(self, order_id, actor, payment_reference, received_amount_fen, note=""):
        self._operator(actor)
        reference = _text(payment_reference, "真实到账凭证编号", 180)
        receipt_key = unicodedata.normalize("NFKC", reference).casefold()
        _integer(received_amount_fen, "实收金额（分）", 1, 1_000_000)
        note = _text(note, "到账备注", required=False, multiline=True)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            order = self._read(db, order_id)
            if received_amount_fen != order["plan"]["price_fen"]:
                raise ValueError("实收金额必须与该申请的套餐金额一致，差额请在线下处理后再确认。")
            if order["status"] == "confirmed":
                if unicodedata.normalize("NFKC", order["payment_reference"]).casefold() != receipt_key:
                    raise ValueError("该申请已使用另一笔到账凭证开通。")
                return order
            if order["status"] != "pending":
                raise ValueError("该申请已结束，不能重复开通。")
            if db.execute("SELECT id FROM subscription_orders WHERE receipt_key = ?", (receipt_key,)).fetchone():
                raise ValueError("该到账凭证已用于其他订阅申请，不能重复开通。")
            now = _now()
            row = self._account(db, order["owner_id"])
            active = self._summary(row, now)["active"]
            start = datetime.fromisoformat(row["expires_at"]) if active else now
            expires = _stamp(start + timedelta(days=order["plan"]["duration_days"]))
            remaining = (row["paid_remaining"] if active else 0) + order["plan"]["task_limit"]
            limits = order["plan"].get("resources", {})
            for resource in _FREE_RESOURCES:
                balance = db.execute("SELECT * FROM subscription_resources WHERE owner_id = ? AND resource = ?",
                                     (order["owner_id"], resource)).fetchone()
                paid = balance["paid_remaining"] if active else 0
                unlimited_until = balance["unlimited_until"] if active else None
                if resource in limits:
                    paid += limits[resource]
                else:
                    # Legacy pending orders and old custom catalogs never had
                    # resource limits. Honor their own snapshot, not today's
                    # catalog. Finite credits already bought are retained too.
                    unlimited_until = expires
                db.execute("UPDATE subscription_resources SET paid_remaining = ?, unlimited_until = ? WHERE owner_id = ? AND resource = ?",
                           (paid, unlimited_until, order["owner_id"], resource))
            db.execute("UPDATE subscription_accounts SET paid_remaining = ?, plan_id = ?, expires_at = ? WHERE owner_id = ?",
                       (remaining, order["plan"]["id"], expires, order["owner_id"]))
            order.update(status="confirmed", payment_reference=reference, received_amount_fen=received_amount_fen,
                         note=note, activated_at=_stamp(now), expires_at=expires)
            self._event(db, order, actor, "confirm_receipt", note, now)
            db.execute("UPDATE subscription_orders SET status = ?, receipt_key = ?, record = ? WHERE id = ?",
                       ("confirmed", receipt_key, json.dumps(order, ensure_ascii=False), order_id))
            return order

    def reject_order(self, order_id, actor, note):
        self._operator(actor)
        note = _text(note, "拒绝原因", multiline=True)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            order = self._read(db, order_id)
            if order["status"] == "rejected":
                return order
            if order["status"] != "pending":
                raise ValueError("只有待处理的申请可以拒绝。")
            order.update(status="rejected", note=note)
            self._event(db, order, actor, "reject", note, _now())
            db.execute("UPDATE subscription_orders SET status = ?, record = ? WHERE id = ?",
                       ("rejected", json.dumps(order, ensure_ascii=False), order_id))
            return order
