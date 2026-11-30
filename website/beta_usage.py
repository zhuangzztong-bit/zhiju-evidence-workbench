"""Account-scoped metering around the shared local evidence engine."""
from __future__ import annotations

import hashlib
import json
import logging

from .beta_metrics import Metrics
from .subscriptions import QuotaExceeded


class _UnusableLookup(Exception):
    pass


class BetaUsage:
    def __init__(self, service):
        self.service = service
        self.metrics = Metrics(service.root / "beta-metrics.sqlite3")
        self.dropped_events = 0

    def record(self, event, owner_id=None, event_key=None, properties=None):
        # Analytics failure must not roll back an already-saved customer action.
        try:
            return self.metrics.record(event, owner_id=owner_id, event_key=event_key,
                                       properties={"market": "cn", "locale": "zh-CN", **(properties or {})})
        except Exception:
            self.dropped_events += 1
            logging.getLogger(__name__).warning("Beta usage event could not be recorded: %s", event)

    def exhausted(self, owner_id, resource):
        try:
            if not any(order["status"] == "confirmed" for order in self.service.subscriptions.list_orders(owner_id)):
                self.record("quota_exhausted", owner_id, properties={"resource": resource})
        except Exception:
            self.dropped_events += 1
            logging.getLogger(__name__).warning("Beta quota event could not be recorded")

    def locate(self, owner_id, job, citation, source, page_cache):
        from locate_quotes import locate
        from pdf_core import normalize
        fingerprint = hashlib.sha256(json.dumps(
            [job["id"], citation["id"], source["file_sha256"], normalize(citation["excerpt"])],
            ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        result = None
        try:
            with self.service.subscriptions.reserve_resource(owner_id, "page_lookup", fingerprint):
                result = locate(source, citation["excerpt"], citation.get("cited_page"), page_cache=page_cache)
                # Missing text or changed source is not a completed search.
                if result.get("locate_status") not in {"exact", "multiple", "approximate", "not_found"}:
                    raise _UnusableLookup()
        except _UnusableLookup:
            return result
        except QuotaExceeded:
            self.exhausted(owner_id, "page_lookup")
            return {"locate_status": "quota_exhausted", "page_status": "not_run", "matches": [],
                    "message": "引文查找额度已用完；本条尚未执行查找，不能据此判断原文不存在。"}
        self.record("lookup_completed", owner_id, fingerprint, {
            "found": bool(result.get("matches")),
            "exact": result.get("locate_status") == "exact",
            "printed_confirmed": result.get("page_status") == "match",
        })
        return result

