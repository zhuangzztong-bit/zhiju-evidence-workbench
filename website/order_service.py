"""Freeze submitted materials and publish versioned reports for order participants."""
from __future__ import annotations

import copy
import hashlib
import html
import json
from pathlib import Path
import uuid

from .orders import Orders
from .order_research import OrderResearch, attachment_body


class OrderWorkflow:
    def __init__(self, service):
        self.service = service
        self.records = Orders(service.root / "orders.sqlite3")
        self.research = OrderResearch(service)

    def visible(self, order_id, actor):
        order = self.records.get(order_id)
        if order["owner_id"] != actor["id"] and actor.get("role") != "operator":
            raise KeyError("订单不存在。")
        return order

    def view(self, order_id, actor):
        """Return the order with the frozen excerpts hidden from operators who do not own the work."""
        order = self.visible(order_id, actor)
        research = order.get("research")
        if not research or research.get("attached") is not True:
            return order
        if actor["id"] == order["owner_id"] or actor["id"] == order.get("assignee_id"):
            return order
        return {**order, "research": {**research, "items": []}}

    def preview_research(self, actor, values):
        """Show the excerpts a submission would freeze, before anything is attached."""
        research = self.research.research_for(actor, values.get("job_id", ""))
        return self.research.preview(research, values)

    def review_store(self, order):
        from workbench import Workbench
        with self.service.lock:
            key = "review:" + order["review_job_id"]
            if key not in self.service.stores:
                store = Workbench(self.service.root / "reviews" / order["review_job_id"])
                store.worker = self.service.worker
                store.owner_id = order["owner_id"]
                self.service.notes.recover(store)
                self.service.stores[key] = store
            return self.service.stores[key]

    def assigned(self, order_id, actor, mutation=False):
        order = self.visible(order_id, actor)
        if actor.get("role") != "operator" or order.get("assignee_id") != actor["id"]:
            raise PermissionError("这份订单只能由接单的运营者处理。")
        if mutation and order["status"] != "in_progress":
            raise ValueError("订单当前不在处理中，请先处理订单状态。")
        return order

    def submit(self, actor, values):
        from workbench import clean_text, now
        from pdf_core import sha256_file
        if values.get("scope_confirmed") is not True:
            raise ValueError("请确认提交范围，并授权运营者查看本次材料。")
        brief = clean_text(values.get("brief", ""), 4000)
        if not brief:
            raise ValueError("请填写希望核验的范围或重点。")
        store = self.service.store(actor)
        jid = clean_text(values.get("job_id", ""), 40)
        with self.service.lock, store.lock:
            for order in self.records.list(owner_id=actor["id"]):
                if order["job_id"] == jid and order["status"] not in {"completed", "cancelled"}:
                    return order
            job = store._job(jid)
            store._idle(job)
            if sum(f["kind"] == "docx" for f in job["files"]) != 1 or not job["sources"]:
                raise ValueError("提交前请上传一份 Word 论文及至少一份来源 PDF。")
            for f in job["files"]:
                if not Path(f["path"]).is_file() or sha256_file(f["path"]) != f["sha256"]:
                    raise ValueError("提交文件已发生变化，请重新上传后再提交。")
            snapshot = copy.deepcopy(job)
            snapshot.update(id=uuid.uuid4().hex[:16], status="draft", citations=[],
                            source_notes={},
                            created_at=now(), progress="订单材料已固定，等待运营者开始核验。", warnings=[],
                            events=[], revision=0, model_api_calls=0, zotero_writes=0)
            for source in snapshot["sources"]:
                source["review"] = {}
                source["page_mapping"] = {"kind": "manual", "confirmed": False, "labels": {}}
                source.pop("error", None)
            # Freeze the research attachment before any order file is written, so a
            # rejected selection leaves no partial order behind.
            selection = values.get("research")
            research = None
            if selection:
                research = self.research.freeze(self.research.research_for(actor, jid), selection)
            manifest = {"files": [{k: f[k] for k in ("name", "sha256", "kind", "size")} for f in job["files"]],
                        "topic": job["topic"], "requirements": job["requirements"],
                        "submitted_at": now(), "scope": brief}
            # Save the isolated work record before publishing the order. Upload bytes
            # are content-addressed and immutable through the customer interface.
            review = self.review_store({"review_job_id": snapshot["id"], "owner_id": actor["id"]})
            with review.lock:
                review.jobs[snapshot["id"]] = snapshot
                review._event(snapshot, "submitted", "客户提交材料；运营者须重新核验。")
                review._save(snapshot)
            return self.records.create(actor["id"], jid, snapshot["id"], job["title"], brief, manifest, research)

    def action(self, order_id, actor, values):
        with self.service.lock:
            order = self.visible(order_id, actor)
            store = self.review_store(order)
            with store.lock:
                store._idle(store._job(order["review_job_id"]))
                return self.records.transition(order_id, actor, values.get("action", ""), values.get("note", ""))

    def add_material(self, order_id, actor, kind, name, data):
        with self.service.lock:
            order = self.visible(order_id, actor)
            if order["owner_id"] != actor["id"] or order["status"] != "awaiting_materials":
                raise PermissionError("仅客户可在待补材料阶段追加来源 PDF。")
            if kind != "pdf":
                raise ValueError("补充材料仅支持 PDF；更换论文请新建订单。")
            store = self.review_store(order)
            job = self.service.upload(store, order["review_job_id"], kind, name, data)
            digest = hashlib.sha256(data).hexdigest()
            uploaded = next(f for f in job["files"] if f["sha256"] == digest)
            return self.records.audit_material(order_id, actor,
                                               {key: uploaded[key] for key in ("name", "sha256", "kind", "size")})

    def deliver(self, order_id, actor, values):
        from workbench import clean_text, now
        if values.get("scope_confirmed") is not True:
            raise ValueError("请确认报告的实际覆盖范围和未解决问题。")
        summary = clean_text(values.get("summary", ""), 4000)
        limitations = clean_text(values.get("limitations", ""), 4000)
        if not summary or not limitations:
            raise ValueError("请填写交付说明和未解决问题；没有未解决项时也请明确说明。")
        with self.service.lock:
            order = self.assigned(order_id, actor, mutation=True)
            store = self.review_store(order)
            jid = order["review_job_id"]
            with store.lock:
                job = store._job(jid)
                if job["status"] != "ready" or not job["citations"]:
                    raise ValueError("请先运行并完成本轮核验，至少产生一条可复核引文。")
                # Export performs hash checks and invalidates stale reviews first.
                store.export(jid, "json")
                view = store.view(jid)
                coverage = {**view["stats"], "limitations": limitations, "operator": actor["display_name"],
                            "generated_at": now(), "meaning": "人工核验结果；待核项不视为已通过"}
                # Require a deliberate decision on every extracted citation, including
                # uncertain decisions, before releasing a report as a service delivery.
                for c in view["citations"]:
                    if not c.get("review", {}).get("reason") or c.get("review", {}).get("verdict") in {None, "pending"}:
                        raise ValueError("仍有引文未填写人工结论和理由，请逐条处理后再交付。")
                bodies = {}
                for fmt in ("html", "csv", "json", "notes"):
                    body, mime, filename = store.export(jid, fmt)
                    bodies[fmt] = (body, mime, filename)
                # A second public JSON wrapper binds the report to its order/version.
                version = len(order["deliveries"]) + 1
                json_doc = {"order_id": order_id, "version": version, "summary": summary,
                            "coverage": coverage, "job": view}
                bodies["json"] = (json.dumps(json_doc, ensure_ascii=False, indent=2).encode("utf-8"), "application/json", "report.json")
                header = ("<section style='padding:24px;border-bottom:2px solid #285c4b'><h1>知据 · 订单核验交付</h1>"
                          f"<p>订单 {html.escape(order_id)} · 第 {version} 版</p>"
                          f"<p>{html.escape(summary)}</p><p>未解决问题与范围：{html.escape(limitations)}</p>"
                          f"<p>提取 {coverage['total']} 条；人工已复核 {coverage['reviewed']} 条；"
                          f"风险 {coverage['risk']} 条；待核 {coverage['pending']} 条。</p></section>")
                data, mime, name = bodies["html"]
                page = data.decode("utf-8")
                anchor = "<body>" if "<body>" in page else "</style>"
                if anchor not in page:
                    raise ValueError("报告模板异常，未执行交付。")
                bodies["html"] = (page.replace(anchor, anchor + header, 1).encode("utf-8"), mime, name)
                self.service.ensure_capacity(sum(len(item[0]) for item in bodies.values()))
                folder = self.service.root / "deliveries" / order_id / uuid.uuid4().hex
                folder.mkdir(parents=True)
                files = []
                for fmt, (body, mime, original) in bodies.items():
                    ext = "md" if fmt == "notes" else fmt
                    name = f"report-v{version}.{ext}"
                    (folder / name).write_bytes(body)
                    files.append({"name": name, "format": fmt, "sha256": hashlib.sha256(body).hexdigest(), "size": len(body)})
                # Only publish a pointer after every immutable artifact was written.
                (folder / "delivery.json").write_text(json.dumps({"version": version, "files": files}), encoding="utf-8")
                delivered = self.records.deliver(order_id, actor, summary, files, coverage)
                return delivered

    def research_file(self, order_id, actor):
        """Return the frozen research attachment; only the customer and the assigned operator may read it."""
        order = self.visible(order_id, actor)
        if actor["id"] != order["owner_id"] and actor["id"] != order.get("assignee_id"):
            raise PermissionError("随单研究摘选仅供客户及本单运营者下载。")
        body = attachment_body(order)
        return body, "application/json", "research-excerpts.json"

    def delivery_file(self, order_id, actor, version, fmt):
        order = self.visible(order_id, actor)
        if actor["id"] != order["owner_id"] and actor["id"] != order.get("assignee_id"):
            raise PermissionError("交付文件仅供客户及本单运营者下载。")
        delivery = next((d for d in order["deliveries"] if d["version"] == version), None)
        if not delivery:
            raise KeyError("交付版本不存在。")
        record = next((f for f in delivery["files"] if f["format"] == fmt), None)
        if not record:
            raise KeyError("交付文件不存在。")
        # Resolve only our own immutable delivery manifests, never a caller path.
        for manifest_path in (self.service.root / "deliveries" / order_id).glob("*/delivery.json"):
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest["version"] != version or manifest["files"] != delivery["files"]:
                continue
            path = manifest_path.parent / record["name"]
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != record["sha256"]:
                raise ValueError("交付文件校验失败，请联系运营者重新交付。")
            return data, {"html": "text/html", "csv": "text/csv", "json": "application/json", "notes": "text/markdown"}[fmt], record["name"]
        raise ValueError("交付文件暂不可用，请联系运营者。")
