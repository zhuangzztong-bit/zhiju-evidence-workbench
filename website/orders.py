"""Durable service orders, ownership checks and append-only delivery history.

This module records workflow decisions only. The HTTP adapter authenticates
actors and creates verified report files before committing a delivery here.
Every mutation takes a SQLite write lock, including claiming an order.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


_ID = re.compile(r"[a-f0-9]{32}\Z", re.ASCII)
_JOB = re.compile(r"[a-f0-9]{16}\Z", re.ASCII)
_HASH = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
_FORMATS = {"html", "csv", "json", "notes"}
_CLOSED = {"completed", "cancelled"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _identifier(value: object, pattern=_ID) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ValueError("记录编号无效。")
    return value


def _text(value: object, label: str, maximum: int, required: bool = True) -> str:
    if not isinstance(value, str) or len(value) > maximum or any(
        (ord(ch) < 32 and ch not in "\r\n\t") or ord(ch) == 127 or 0xD800 <= ord(ch) <= 0xDFFF
        for ch in value
    ):
        raise ValueError(f"{label}格式无效或超过 {maximum} 个字符。")
    result = value.strip()
    if required and not result:
        raise ValueError(f"请填写{label}。")
    return result


def _object(value: object, label: str, maximum: int = 250_000) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{label}必须是对象。")
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode("utf-8")) > maximum:
            raise ValueError("too large")
        return json.loads(encoded)
    except (TypeError, ValueError, UnicodeError, OverflowError, RecursionError) as error:
        raise ValueError(f"{label}格式无效或内容过大。") from error


def _actor(value: object) -> dict:
    if not isinstance(value, dict) or value.get("role") not in ("customer", "operator"):
        raise PermissionError("账户无权执行此操作。")
    _identifier(value.get("id"))
    return value


def _files(value: object) -> list[dict]:
    if not isinstance(value, list) or not 1 <= len(value) <= 10:
        raise ValueError("交付需要 1–10 个报告文件。")
    output = []
    names = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != {"name", "sha256", "format", "size"}:
            raise ValueError("报告文件元数据无效。")
        name = _text(item.get("name"), "报告文件名", 180)
        if name in {".", ".."} or name != item["name"] or any(ch in name for ch in '/\\:\r\n\t') or name.lower() in names:
            raise ValueError("报告文件名无效或重复。")
        if item.get("format") not in ("html", "csv", "json", "notes"):
            raise ValueError("报告格式无效。")
        _identifier(item.get("sha256"), _HASH)
        size = item.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= 500 * 1024 * 1024:
            raise ValueError("报告大小无效。")
        names.add(name.lower())
        output.append({"name": name, "sha256": item["sha256"], "format": item["format"], "size": size})
    return output


class Orders:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS service_orders (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    record TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS service_orders_owner ON service_orders(owner_id, created_at);
                CREATE UNIQUE INDEX IF NOT EXISTS service_order_active_job
                    ON service_orders(owner_id, job_id)
                    WHERE status NOT IN ('completed', 'cancelled');
            """)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path, timeout=15)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _read(connection: sqlite3.Connection, order_id: str) -> dict:
        if not isinstance(order_id, str) or _ID.fullmatch(order_id) is None:
            raise KeyError("订单不存在。")
        row = connection.execute("SELECT record FROM service_orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            raise KeyError("订单不存在。")
        return json.loads(row["record"])

    @staticmethod
    def _save(connection: sqlite3.Connection, order: dict) -> None:
        connection.execute(
            "UPDATE service_orders SET status = ?, record = ? WHERE id = ?",
            (order["status"], json.dumps(order, ensure_ascii=False, allow_nan=False), order["id"]),
        )

    @staticmethod
    def _event(order: dict, actor: dict, action: str, note: str, previous: str | None) -> None:
        order["updated_at"] = _now()
        order["events"].append({
            "id": uuid.uuid4().hex, "action": action, "actor_id": actor["id"],
            "actor_role": actor["role"], "note": note, "created_at": order["updated_at"],
            "from_status": previous, "to_status": order["status"],
        })

    def create(self, owner_id: str, job_id: str, review_job_id: str, title: str, brief: str, manifest: dict,
               research: dict | None = None) -> dict:
        owner_id = _identifier(owner_id)
        job_id = _identifier(job_id, _JOB)
        review_job_id = _identifier(review_job_id, _JOB)
        title = _text(title, "订单标题", 200)
        brief = _text(brief, "核验要求", 6000, required=False)
        manifest = _object(manifest, "提交材料清单")
        attachment = None
        if research is not None:
            attachment = _object(research, "随单研究摘选", maximum=4_000_000)
            if attachment.get("attached") is not True or not isinstance(attachment.get("items"), list):
                raise ValueError("随单研究摘选内容无效。")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT record FROM service_orders WHERE owner_id = ? AND job_id = ? AND status NOT IN ('completed', 'cancelled')",
                (owner_id, job_id),
            ).fetchone()
            if existing:
                return json.loads(existing["record"])
            order = {
                "id": uuid.uuid4().hex, "owner_id": owner_id, "job_id": job_id,
                "review_job_id": review_job_id, "title": title, "brief": brief, "manifest": manifest,
                "research": attachment,
                "status": "submitted", "assignee_id": None, "created_at": _now(), "updated_at": None,
                "events": [], "deliveries": [],
            }
            self._event(order, {"id": owner_id, "role": "customer"}, "submit", brief, None)
            connection.execute(
                "INSERT INTO service_orders (id, owner_id, job_id, status, created_at, record) VALUES (?, ?, ?, ?, ?, ?)",
                (order["id"], owner_id, job_id, order["status"], order["created_at"], json.dumps(order, ensure_ascii=False)),
            )
        return order

    def get(self, order_id: str) -> dict:
        with self._connect() as connection:
            return self._read(connection, order_id)

    def list(self, owner_id: str | None = None) -> list[dict]:
        with self._connect() as connection:
            if owner_id is None:
                rows = connection.execute("SELECT record FROM service_orders ORDER BY created_at DESC, id").fetchall()
            else:
                _identifier(owner_id)
                rows = connection.execute("SELECT record FROM service_orders WHERE owner_id = ? ORDER BY created_at DESC, id", (owner_id,)).fetchall()
        return [json.loads(row["record"]) for row in rows]

    @staticmethod
    def _owner(order: dict, actor: dict) -> None:
        if order["owner_id"] != actor["id"]:
            raise KeyError("订单不存在。")

    @staticmethod
    def _operator(order: dict, actor: dict, assigned: bool = True) -> None:
        if actor["role"] != "operator" or (assigned and order["assignee_id"] != actor["id"]):
            raise PermissionError("只有负责此订单的运营者可以执行该操作。")

    def transition(self, order_id: str, actor: dict, action: str, note: str = "") -> dict:
        actor = _actor(actor)
        if action not in ("take", "request_materials", "respond", "request_revision", "accept", "cancel"):
            raise ValueError("订单操作无效。")
        note = _text(note, "说明", 6000, required=action in {"request_materials", "respond", "request_revision"})
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            order = self._read(connection, order_id)
            before = order["status"]
            if action == "take":
                self._operator(order, actor, assigned=False)
                expected, destination = "submitted", "in_progress"
            elif action == "request_materials":
                self._operator(order, actor)
                expected, destination = "in_progress", "awaiting_materials"
            else:
                self._owner(order, actor)
                expected, destination = {
                    "respond": ("awaiting_materials", "in_progress"),
                    "request_revision": ("delivered", "in_progress"),
                    "accept": ("delivered", "completed"),
                    "cancel": ("submitted", "cancelled"),
                }[action]
            if before != expected:
                raise ValueError("订单状态已变化，请刷新后重试。")
            order["status"] = destination
            if action == "take":
                order["assignee_id"] = actor["id"]
            self._event(order, actor, action, note, before)
            self._save(connection, order)
        return order

    def deliver(self, order_id: str, actor: dict, summary: str, deliverables: list, coverage: dict) -> dict:
        actor = _actor(actor)
        summary = _text(summary, "交付说明", 6000)
        files = _files(deliverables)
        coverage = _object(coverage, "核验覆盖情况", maximum=100_000)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            order = self._read(connection, order_id)
            self._operator(order, actor)
            if order["status"] != "in_progress":
                raise ValueError("只有处理中的订单可以交付。")
            order["deliveries"].append({
                "id": uuid.uuid4().hex, "version": len(order["deliveries"]) + 1,
                "summary": summary, "files": files, "coverage": coverage,
                "created_at": _now(), "operator_id": actor["id"],
            })
            order["status"] = "delivered"
            self._event(order, actor, "deliver", summary, "in_progress")
            self._save(connection, order)
        return order

    def audit_material(self, order_id: str, actor: dict, metadata: dict) -> dict:
        """Record a successfully saved supplemental PDF without altering intake."""
        actor = _actor(actor)
        if not isinstance(metadata, dict) or set(metadata) != {"name", "sha256", "kind", "size"}:
            raise ValueError("补充材料元数据无效。")
        if metadata.get("kind") != "pdf":
            raise ValueError("补充材料仅支持 PDF。")
        name = _text(metadata["name"], "材料文件名", 180)
        if name in {".", ".."} or name != metadata["name"] or any(ch in name for ch in '/\\:\r\n\t'):
            raise ValueError("材料文件名无效。")
        _identifier(metadata["sha256"], _HASH)
        size = metadata["size"]
        if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= 500 * 1024 * 1024:
            raise ValueError("材料大小无效。")
        material = {"name": name, "sha256": metadata["sha256"], "size": size, "kind": "pdf"}
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            order = self._read(connection, order_id)
            self._owner(order, actor)
            if order["status"] != "awaiting_materials":
                raise ValueError("仅待补材料的订单可以追加材料记录。")
            if any(event.get("material", {}).get("sha256") == material["sha256"] for event in order["events"]):
                return order
            self._event(order, actor, "upload_material", material["name"], order["status"])
            order["events"][-1]["material"] = material
            self._save(connection, order)
        return order
