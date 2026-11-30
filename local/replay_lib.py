"""Dual-instance replay helpers: HTTP client personas, log normalization, diff.

Business fields are preserved verbatim. Only timestamps, random entity IDs and
session tokens are normalized, by order of first appearance, so the same
scripted sequence produces comparable logs on both instances.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from test_paths import ARTIFACTS as _ARTIFACTS, MATERIALS

ARTIFACTS = _ARTIFACTS / 'replay'

_TS = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:\+00:00|Z)?$")
_HEX_ID = re.compile(r"^[a-f0-9]{16}$|^[a-f0-9]{32}$")
_HEX_IN_PATH = re.compile(r"(?<![a-f0-9])[a-f0-9]{16}(?![a-f0-9])|(?<![a-f0-9])[a-f0-9]{32}(?![a-f0-9])")
_ID_KEYS = {"id", "job_id", "review_job_id", "owner_id", "assignee_id", "actor_id",
            "challenge_id", "order_id", "user_id", "parent_id", "event_key", "sid",
            "request_id", "operator_id"}
# Internal write counter; background note completion makes its exact value
# timing-dependent. Business state is carried by status/events, not revision.
_COUNTER_KEYS = {"revision"}
_TOKEN_KEYS = {"csrf_token", "token", "session_token"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class Client:
    def __init__(self, base_url, label):
        self.base = base_url.rstrip("/")
        self.label = label
        self.personas = {}
        self.log = []

    def persona(self, name):
        return self.personas.setdefault(name, {"cookie": None, "csrf": None})

    def request(self, step, method, path, persona="anon", body=None, raw=None,
                content_type=None, extra_headers=None, record=True):
        p = self.persona(persona)
        url = self.base + path
        data = None
        headers = {"Origin": self.base, "Sec-Fetch-Site": "same-origin"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif raw is not None:
            data = raw
            headers["Content-Type"] = content_type or "application/octet-stream"
        if p["cookie"]:
            headers["Cookie"] = p["cookie"]
        if p["csrf"] and method != "GET":
            headers["X-CSRF-Token"] = p["csrf"]
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            try:
                resp = _OPENER.open(req, timeout=120)
                status, rheaders, payload = resp.status, resp.headers, resp.read()
            except urllib.error.HTTPError as exc:
                status, rheaders, payload = exc.code, exc.headers, exc.read()
        except OSError:
            # Server rejected an oversized body before the client finished sending.
            entry = {"step": step, "method": method, "path": path, "persona": persona,
                     "status": 0, "transport_error": True}
            if record:
                self.log.append(entry)
            return entry
        set_cookie = rheaders.get("Set-Cookie", "")
        if "zhiju_session=" in set_cookie:
            token = set_cookie.split("zhiju_session=", 1)[1].split(";", 1)[0]
            p["cookie"] = "zhiju_session=" + token if token else None
        ctype = rheaders.get("Content-Type", "")
        entry = {"step": step, "method": method, "path": path, "persona": persona,
                 "status": status, "content_type": ctype}
        disposition = rheaders.get("Content-Disposition")
        if disposition:
            entry["content_disposition"] = disposition
        location = rheaders.get("Location")
        if location:
            entry["location"] = location
        if "application/json" in ctype:
            parsed = json.loads(payload.decode("utf-8"))
            if isinstance(parsed, dict) and parsed.get("csrf_token"):
                p["csrf"] = parsed["csrf_token"]
            entry["json"] = parsed
        else:
            entry["body_sha256"] = hashlib.sha256(payload).hexdigest()
            entry["body_size"] = len(payload)
            if ctype.startswith("text/") or "markdown" in ctype or "csv" in ctype or "javascript" in ctype:
                entry["body_text"] = payload.decode("utf-8-sig")
        if record:
            self.log.append(entry)
        return entry

    def get(self, step, path, **kw):
        return self.request(step, "GET", path, **kw)

    def post(self, step, path, body=None, **kw):
        return self.request(step, "POST", path, body=body if body is not None else {}, **kw)

    def upload(self, step, path, filename, kind, as_name=None, **kw):
        data = (MATERIALS / filename).read_bytes()
        name = as_name or filename
        sep = "&" if "?" in path else "?"
        return self.request(step, "POST", f"{path}{sep}kind={kind}&name={urllib.request.quote(name)}",
                            raw=data, **kw)

    def poll_job(self, jid, persona="cust1", prefix="/api/jobs", timeout=180):
        deadline = time.time() + timeout
        while time.time() < deadline:
            entry = self.request("poll", "GET", f"{prefix}/{jid}", persona=persona, record=False)
            job = entry["json"]["job"]
            if job["status"] not in {"running", "queued"}:
                return job
            time.sleep(0.4)
        raise TimeoutError(f"job {jid} did not finish")

    def poll_notes(self, jid, sid, persona="cust1", prefix="/api/jobs", timeout=180):
        deadline = time.time() + timeout
        while time.time() < deadline:
            entry = self.request("poll-notes", "GET", f"{prefix}/{jid}", persona=persona, record=False)
            job = entry["json"]["job"]
            note = (job.get("source_notes") or {}).get(sid, {})
            if note.get("status") not in {"queued", "running"}:
                return job
            time.sleep(0.4)
        raise TimeoutError(f"notes for {sid} did not finish")

    def save(self, scenario):
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        path = ARTIFACTS / f"{scenario}-{self.label}.json"
        path.write_text(json.dumps(self.log, ensure_ascii=False, indent=1), encoding="utf-8")
        return path


_TS_INLINE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:\+00:00|Z)?")
_HEX32_INLINE = re.compile(r"(?<![a-f0-9])[a-f0-9]{32}(?![a-f0-9])")


def normalize(value, ids=None, path=""):
    """Replace timestamps and random IDs; keep every business field."""
    if ids is None:
        ids = {}
    if isinstance(value, dict):
        out = {}
        has_text = "body_text" in value
        if value.get("step") == "upload oversize":
            # The server rejects the declared length before the body finishes;
            # whether the client sees 413 or a connection reset is timing-only.
            rejected = value.get("transport_error") or value.get("status") == 413
            return {"step": "upload oversize", "rejected_oversize": rejected}
        for key, item in value.items():
            if key in _COUNTER_KEYS and isinstance(item, int):
                out[key] = 0 if item == 0 else "<COUNTER>"
                continue
            if key == "body_sha256" and has_text:
                continue
            if key == "body_text" and isinstance(item, str):
                text = _TS_INLINE.sub("<TS>", item)
                def sub_id(match):
                    token = match.group()
                    if token not in ids:
                        ids[token] = f"<ID{len(ids) + 1}:text>"
                    return ids[token]
                out[key] = _HEX32_INLINE.sub(sub_id, text)
                continue
            if key == "files" and isinstance(item, list) and "/deliveries" in path:
                # Delivery bodies embed the random order id and generation time,
                # so cross-instance hashes differ by design. Self-consistency
                # (downloaded bytes == manifest sha) is checked per instance.
                out[key] = [{**f, "sha256": f"<DELIVERY_SHA:{f.get('format')}>" }
                            if isinstance(f, dict) else f for f in item]
                continue
            if key == "source_stat" and isinstance(item, list) and len(item) == 2:
                out[key] = [item[0], "<MTIME_NS>"]
                continue
            if key == "source_notes" and isinstance(item, dict):
                out[key] = {}
                for sid, note in item.items():
                    if isinstance(note, dict) and note.get("status") in {"queued", "running"}:
                        out[key][sid] = {"status": "<IN_FLIGHT>"}
                    else:
                        out[key][sid] = normalize(note, ids, path + "/source_notes/" + sid)
                continue
            if key == "path" and isinstance(item, str):
                def sub(match):
                    token = match.group()
                    if token not in ids:
                        ids[token] = f"<ID{len(ids) + 1}:path>"
                    return ids[token]
                out[key] = _HEX_IN_PATH.sub(sub, item)
                continue
            out[key] = normalize(item, ids, path + "/" + key)
        return out
    if isinstance(value, list):
        return [normalize(item, ids, path + "[]") for item in value]
    if isinstance(value, str):
        key = path.rsplit("/", 1)[-1]
        if key in _TOKEN_KEYS:
            return "<TOKEN>"
        if _TS.match(value):
            return "<TS>"
        if key in _ID_KEYS and _HEX_ID.match(value):
            if value not in ids:
                ids[value] = f"<ID{len(ids) + 1}:{key}>"
            return ids[value]
        if "sha256" in key or "hash" in key:
            return value
    return value


def delivery_consistency(log, label):
    """Within one instance, downloaded delivery bytes must match the manifest."""
    manifests = {}
    problems = []
    for entry in log:
        order = (entry.get("json") or {}).get("order")
        if isinstance(order, dict):
            for delivery in order.get("deliveries", []):
                for f in delivery.get("files", []):
                    manifests[(order["id"], delivery["version"], f["format"])] = f["sha256"]
        path = entry.get("path", "")
        if "/deliveries/" in path and entry.get("body_sha256"):
            parts = path.split("?")[0].rstrip("/").split("/")
            try:
                i = parts.index("deliveries")
                oid, version, fmt = parts[i - 1], int(parts[i + 1]), parts[i + 2]
            except (ValueError, IndexError):
                continue
            expected = manifests.get((oid, version, fmt))
            if expected and expected != entry["body_sha256"]:
                problems.append({"label": label, "path": path,
                                 "manifest_sha256": expected, "downloaded_sha256": entry["body_sha256"]})
    return problems


def compare(scenario, replica_log, reference_log):
    def settle_uploads(log):
        # At the instant an upload responds, its note may be queued, running or
        # already terminal depending on thread timing. Full note state is
        # compared at the settled checkpoints ("job after uploads", polls).
        out = []
        for entry in log:
            if str(entry.get("step", "")).startswith("upload "):
                entry = json.loads(json.dumps(entry))
                job = (entry.get("json") or {}).get("job")
                if isinstance(job, dict) and "source_notes" in job:
                    job["source_notes"] = "<ASYNC_AT_UPLOAD>"
            out.append(entry)
        return out
    a = normalize(settle_uploads(replica_log))
    b = normalize(settle_uploads(reference_log))
    diffs = []
    if len(a) != len(b):
        diffs.append({"issue": "log length", "replica": len(a), "reference": len(b)})
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            keys = {k for k in set(x) | set(y) if x.get(k) != y.get(k)}
            detail = {"index": i, "step": x.get("step"), "path": x.get("path"), "fields": sorted(keys)}
            for k in sorted(keys):
                xv, yv = x.get(k), y.get(k)
                if isinstance(xv, (dict, list)) or isinstance(yv, (dict, list)):
                    detail[k] = {"replica": _first_diff(xv, yv), "reference": None}
                else:
                    detail[k] = {"replica": xv, "reference": yv}
            diffs.append(detail)
    consistency = (delivery_consistency(replica_log, "replica")
                   + delivery_consistency(reference_log, "reference"))
    report = {"scenario": scenario, "entries": len(a), "diff_count": len(diffs), "diffs": diffs,
              "delivery_consistency_problems": consistency,
              "pass": not diffs and not consistency}
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    (ARTIFACTS / f"{scenario}-compare.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report


def _first_diff(x, y, path=""):
    if isinstance(x, dict) and isinstance(y, dict):
        for k in sorted(set(x) | set(y)):
            if x.get(k) != y.get(k):
                return _first_diff(x.get(k), y.get(k), path + "/" + k)
        return None
    if isinstance(x, list) and isinstance(y, list):
        if len(x) != len(y):
            return {"at": path, "replica_len": len(x), "reference_len": len(y)}
        for i, (xi, yi) in enumerate(zip(x, y)):
            if xi != yi:
                return _first_diff(xi, yi, f"{path}[{i}]")
        return None
    return {"at": path, "replica": _short(x), "reference": _short(y)}


def _short(value):
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 400 else text[:400] + "…"