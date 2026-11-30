"""Local, append-only Beta measurements without document or contact content.

This ledger describes observed activity. A located physical PDF page is not a
verified citation, a browser click is not payment, and manual receipts are not
recurring revenue. Existing users have no invented registration date.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path


_OWNER = re.compile(r"[a-f0-9]{32}\Z", re.ASCII)
_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,200}\Z", re.ASCII)
_PLAN = re.compile(r"[a-z][a-z0-9_-]{0,39}\Z", re.ASCII)
_CITATION = re.compile(r"[A-Za-z0-9_.:-]{1,80}\Z", re.ASCII)
_COMMON = {"market", "locale"}
_FIELDS = {
    "page_view": set(),
    "registered": set(),
    "workspace_opened": set(),
    "pdf_uploaded": set(),
    "lookup_completed": {"found", "exact", "printed_confirmed"},
    "quota_exhausted": {"resource"},
    "subscription_requested": {"plan_id", "order_id", "price_fen", "currency"},
    "subscription_activated": {"plan_id", "order_id", "price_fen", "currency", "is_renewal"},
    "report_exported": {"format"},
    "quote_copied": set(),
    "subscription_clicked": set(),
}
_CLIENT = {"quote_copied", "subscription_clicked"}
_ACTIVITY = {"workspace_opened", "pdf_uploaded", "lookup_completed", "report_exported"}
_FEEDBACK = {"page_incorrect", "quote_mismatch", "feature_request"}


def _now():
    return datetime.now(timezone.utc)


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("指标时间必须包含时区。")
    return value.astimezone(timezone.utc)


def _stamp(value):
    return _utc(value).isoformat(timespec="microseconds")


def _owner(value):
    if not isinstance(value, str) or not _OWNER.fullmatch(value):
        raise ValueError("指标账户编号无效。")
    return value


def _properties(event, properties):
    if properties is None:
        properties = {}
    if not isinstance(properties, dict) or set(properties) - (_FIELDS[event] | _COMMON):
        raise ValueError("指标属性不在允许清单内。")
    properties = dict(properties)
    choices = {
        "market": {"cn", "global", "overseas"},
        "locale": {"zh-CN", "zh-TW", "en", "en-US", "en-GB"},
        "resource": {"task", "pdf_upload", "page_lookup"},
        "currency": {"CNY"},
        "format": {"html", "json", "csv"},
    }
    for key, allowed in choices.items():
        if key in properties and (not isinstance(properties[key], str) or properties[key] not in allowed):
            raise ValueError("指标枚举属性无效。")
    for key in ("found", "exact", "printed_confirmed", "is_renewal"):
        if key in properties and type(properties[key]) is not bool:
            raise ValueError("指标状态必须为布尔值。")
    if "price_fen" in properties and (type(properties["price_fen"]) is not int
            or not 1 <= properties["price_fen"] <= 1_000_000):
        raise ValueError("指标金额必须为正整数分。")
    if "plan_id" in properties and (not isinstance(properties["plan_id"], str)
            or not _PLAN.fullmatch(properties["plan_id"])):
        raise ValueError("指标套餐编号无效。")
    if "order_id" in properties:
        _owner(properties["order_id"])
    required = {
        "lookup_completed": {"found", "exact", "printed_confirmed"},
        "quota_exhausted": {"resource"},
        "subscription_activated": {"order_id", "price_fen", "currency", "is_renewal"},
    }.get(event, set())
    if required - set(properties):
        raise ValueError("缺少必要的指标属性。")
    if event == "lookup_completed" and not properties["found"] and (
            properties["exact"] or properties["printed_confirmed"]):
        raise ValueError("未定位原文的记录不能声称精确或已确认书页。")
    return properties


class Metrics:
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS beta_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    happened_at TEXT NOT NULL,
                    event TEXT NOT NULL,
                    owner_id TEXT,
                    event_key TEXT,
                    dedupe_scope TEXT NOT NULL,
                    client_reported INTEGER NOT NULL CHECK(client_reported IN (0,1)),
                    properties_json TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS beta_event_dedupe
                    ON beta_events(event, dedupe_scope, event_key) WHERE event_key IS NOT NULL;
                CREATE INDEX IF NOT EXISTS beta_event_owner_time ON beta_events(owner_id, happened_at);
                CREATE TABLE IF NOT EXISTS beta_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    happened_at TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    job_id TEXT NOT NULL DEFAULT '',
                    citation_id TEXT NOT NULL DEFAULT '',
                    UNIQUE(owner_id, category, job_id, citation_id)
                );
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def record(self, event, owner_id=None, event_key=None, properties=None):
        """Record a server-observed event; UI route must separately restrict clients.

        Keys deduplicate within owner and event, except that an activation is
        globally deduplicated by order ID. Return the original ID on retries.
        """
        if not isinstance(event, str) or event not in _FIELDS:
            raise ValueError("未知指标事件。")
        if owner_id is not None:
            _owner(owner_id)
        elif event != "page_view":
            raise ValueError("此指标事件需要账户编号。")
        properties = _properties(event, properties)
        if event_key is not None and (not isinstance(event_key, str) or not _KEY.fullmatch(event_key)):
            raise ValueError("指标去重编号无效。")
        scope = owner_id or ""
        if event == "registered":
            event_key = "registered"
        if event == "subscription_activated":
            scope, event_key = "", properties["order_id"]
        if event == "subscription_requested" and "order_id" in properties:
            event_key = properties["order_id"]
        with self._connect() as db:
            cursor = db.execute("""INSERT OR IGNORE INTO beta_events
                (happened_at,event,owner_id,event_key,dedupe_scope,client_reported,properties_json)
                VALUES(?,?,?,?,?,?,?)""", (_stamp(_now()), event, owner_id, event_key, scope,
                    int(event in _CLIENT), json.dumps(properties, ensure_ascii=False, sort_keys=True)))
            if cursor.rowcount:
                return {"recorded": True, "event_id": cursor.lastrowid}
            row = db.execute("SELECT id FROM beta_events WHERE event=? AND dedupe_scope=? AND event_key=?",
                             (event, scope, event_key)).fetchone()
            return {"recorded": False, "event_id": row["id"]}

    def feedback(self, owner_id, category, job_id=None, citation_id=None):
        """Structured, deduplicated feedback only; authorization belongs to caller."""
        _owner(owner_id)
        if not isinstance(category, str) or category not in _FEEDBACK:
            raise ValueError("反馈类别无效。")
        if job_id is not None and (not isinstance(job_id, str)
                or not re.fullmatch(r"[a-f0-9]{16}", job_id, flags=re.ASCII)):
            raise ValueError("反馈任务编号无效。")
        if citation_id is not None and (job_id is None or not isinstance(citation_id, str)
                or not _CITATION.fullmatch(citation_id)):
            raise ValueError("反馈引文编号无效。")
        if category in {"page_incorrect", "quote_mismatch"} and (not job_id or not citation_id):
            raise ValueError("页码或引文反馈需要指定任务与引文。")
        with self._connect() as db:
            cursor = db.execute("""INSERT OR IGNORE INTO beta_feedback
                (happened_at,owner_id,category,job_id,citation_id) VALUES(?,?,?,?,?)""",
                (_stamp(_now()), owner_id, category, job_id or "", citation_id or ""))
            if cursor.rowcount:
                return {"recorded": True, "feedback_id": cursor.lastrowid}
            row = db.execute("""SELECT id FROM beta_feedback WHERE owner_id=? AND category=?
                AND job_id=? AND citation_id=?""", (owner_id, category, job_id or "", citation_id or "")).fetchone()
            return {"recorded": False, "feedback_id": row["id"]}

    def report(self, now=None):
        now = _utc(now or _now())
        with self._connect() as db:
            rows = db.execute("SELECT * FROM beta_events WHERE happened_at<=? ORDER BY happened_at,id",
                              (_stamp(now),)).fetchall()
            feedback = db.execute("SELECT * FROM beta_feedback WHERE happened_at<=? ORDER BY happened_at,id",
                                  (_stamp(now),)).fetchall()
        events = [{**dict(row), "properties": json.loads(row["properties_json"]),
                   "time": datetime.fromisoformat(row["happened_at"])} for row in rows]
        grouped = {event: [r for r in events if r["event"] == event] for event in _FIELDS}
        grouped["lookup_success"] = [r for r in grouped["lookup_completed"] if r["properties"]["found"]]

        def users(selected):
            return {r["owner_id"] for r in selected if r["owner_id"]}

        def rate(numerator, denominator):
            return numerator / denominator if denominator else None

        funnel = {name: {"events": len(selected), "users": len(users(selected)),
                         "client_reported": name in _CLIENT}
                  for name, selected in grouped.items() if name != "page_view"}
        registered = {r["owner_id"]: r["time"] for r in grouped["registered"]}
        activity = [r for r in events if r["event"] in _ACTIVITY]
        retention = {}
        for day in (7, 30):
            eligible = {owner: start for owner, start in registered.items()
                        if now >= start + timedelta(days=day + 1)}
            retained = {owner for owner, start in eligible.items() if any(
                r["owner_id"] == owner and start + timedelta(days=day) <= r["time"]
                < start + timedelta(days=day + 1) for r in activity)}
            retention[f"day{day}"] = {"eligible_users": len(eligible), "retained_users": len(retained),
                "rate": rate(len(retained), len(eligible)), "window_days": [day, day + 1],
                "definition": f"注册后第{day}至{day + 1}天的24小时内主动打开工作台、上传PDF、完成定位或导出报告；完整观察窗结束才入分母。工作台仅记录页面打开，不记录任务状态轮询。"}

        first_exhausted = {}
        for r in grouped["quota_exhausted"]:
            first_exhausted.setdefault(r["owner_id"], r)
        payments = grouped["subscription_activated"]

        def after(payment, exhausted):
            return (payment["time"], payment["id"]) > (exhausted["time"], exhausted["id"])

        # This cohort measures first-time free-to-paid conversion, not paid
        # subscribers running out of a later allowance. Do not leave previous
        # payers in the denominator as apparent free-user non-conversions.
        first_payment = {}
        for payment in payments:
            first_payment.setdefault(payment["owner_id"], payment)
        previous_payers = {owner for owner, exhausted in first_exhausted.items()
                           if owner in first_payment and not after(first_payment[owner], exhausted)}
        first_exhausted = {owner: exhausted for owner, exhausted in first_exhausted.items()
                           if owner not in previous_payers}
        mature = {owner: r for owner, r in first_exhausted.items()
                  if now >= r["time"] + timedelta(days=30)}
        converted = {owner for owner, exhausted in mature.items() if any(
            p["owner_id"] == owner and after(p, exhausted)
            and p["time"] < exhausted["time"] + timedelta(days=30) for p in payments)}
        observed_converted = {owner for owner, exhausted in first_exhausted.items()
                              if any(p["owner_id"] == owner and after(p, exhausted) for p in payments)}
        beta_payments = [p for p in payments if p["properties"].get("plan_id") == "cn_beta30"]
        first_beta_payment = {}
        for payment in beta_payments:
            first_beta_payment.setdefault(payment["owner_id"], payment)
        renewal_eligible = {owner: first for owner, first in first_beta_payment.items()
                            if now >= first["time"] + timedelta(days=37)}
        renewed = {owner for owner, first in renewal_eligible.items() if any(
            payment["owner_id"] == owner and after(payment, first)
            and payment["time"] < first["time"] + timedelta(days=37)
            for payment in beta_payments)}
        lookup = grouped["lookup_completed"]
        found = grouped["lookup_success"]
        exact = [r for r in lookup if r["properties"]["exact"]]
        printed = [r for r in lookup if r["properties"]["printed_confirmed"]]
        corrective_feedback = [r for r in feedback if r["category"] in {"page_incorrect", "quote_mismatch"}]
        lookup_owners = users(lookup)
        correcting_owners = users(corrective_feedback) & lookup_owners
        pdf_users = users(grouped["pdf_uploaded"])
        return {
            "schema_version": 1,
            "generated_at": _stamp(now),
            "data_since": events[0]["happened_at"] if events else None,
            "counts": {"events": len(events), "identified_users": len(users(events)),
                "page_views": len(grouped["page_view"]), "unique_visitors": None,
                "unique_visitors_note": "匿名页面访问只计事件，不推算独立访客。"},
            "funnel": funnel,
            "funnel_note": "各步骤为观测到的去重账户数，包含旧账户，不能直接当作严格依次转化漏斗；注册和留存仅包含启用记录后真实注册的账户。",
            "retention": retention,
            "paid_retention_30d": {"eligible_users": len(renewal_eligible),
                "renewed_users": len(renewed), "rate": rate(len(renewed), len(renewal_eligible)),
                "observation_days": 37,
                "definition": "仅统计cn_beta30套餐：首次该套餐确认到账满37天（30天周期加7天观察期）才入分母。首次到账后、满37天前再次确认该套餐到账算续开，允许提前续开；按实际到账时间与事件顺序判定，不是自动订阅留存率。"},
            "exhausted_to_paid": {"window_days": 30, "eligible_users": len(mature),
                "converted_users": len(converted), "rate": rate(len(converted), len(mature)),
                "observed_exhausted_users": len(first_exhausted),
                "observed_converted_users": len(observed_converted),
                "excluded_previously_paid_users": len(previous_payers),
                "definition": "首次免费额度耗尽后30天内实际确认收款；主比例只含已观察满30天的账户。首次耗尽前已有确认收款的账户从成熟与全期观测分母中全部剔除。观测人数包含尚未成熟账户，不提供混合转化率。"},
            "revenue": {"currency": "CNY", "confirmed_receipts_fen": sum(r["properties"]["price_fen"] for r in payments),
                "payments": len(payments), "paying_users": len(users(payments)),
                "renewal_payments": sum(r["properties"]["is_renewal"] for r in payments),
                "mrr_fen": None, "mrr_note": "仅统计人工确认到账的累计毛收款，未扣退款、税费与成本；未自动续费，不把累计收款当作MRR。"},
            "lookup_quality": {"attempts": len(lookup), "found": len(found), "exact": len(exact),
                "printed_confirmed": len(printed), "physical_page_found_rate": rate(len(found), len(lookup)),
                "definition": "成功指找到PDF物理页，含近似或多处匹配；不表示书页已确认、语义一致或引文已核。"},
            "uploads": {"pdf_events": len(grouped["pdf_uploaded"]), "uploading_users": len(pdf_users),
                "average_per_uploading_user": rate(len(grouped["pdf_uploaded"]), len(pdf_users)),
                "definition": "同一账户同一文件内容哈希只记一次；平均数的分母是有上传记录的账户。"},
            "feedback": {"events": len(feedback), "users": len(users(feedback)),
                "by_category": {category: sum(r["category"] == category for r in feedback) for category in sorted(_FEEDBACK)},
                "lookup_users_reporting_corrections": len(correcting_owners),
                "lookup_user_correction_rate": rate(len(correcting_owners), len(lookup_owners)),
                "definition": "纠错率为有定位记录的账户中提交过页码或引文问题的比例，是用户反馈信号，不是已确认的系统错误率。"},
            "model_cost": {"amount": None, "currency": None, "status": "not_integrated",
                "note": "尚未接入模型成本账本，不能把未知成本显示为0。"},
        }
