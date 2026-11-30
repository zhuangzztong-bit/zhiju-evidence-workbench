"""Local, human-reviewed citation workbench. No external model calls or Zotero writes."""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import html
import io
import json
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import pymupdf
from rapidfuzz.fuzz import partial_ratio

import cite_style
from check_source import build_source
from locate_quotes import locate
from pdf_core import normalize, sha256_file

ROOT = Path(__file__).resolve().parents[1]
MAX_UPLOAD = 180 * 1024 * 1024
MAX_FILES = 80
MAX_JOB_BYTES = 2 * 1024 * 1024 * 1024
LOCATIONS = {"exact": "精确匹配", "multiple": "多处命中，待选择", "approximate": "近似匹配，待逐字确认",
             "not_found": "当前可提取文本中未找到", "needs_ocr": "需要 OCR", "hash_mismatch": "来源文件发生变化",
             "quota_exhausted": "引文查找额度已用完，尚未执行本次查找", "source_unavailable": "来源文件不可用，尚未执行查找"}
PAGES = {"match": "与所引页一致", "mismatch": "页码不符", "edition_uncertain": "页码不同，版本待核",
         "unmapped": "纸本页码待确认", "not_cited": "脚注页码缺失", "not_found": "未定位", "not_run": "未执行本次查找"}


def now():
    return datetime.now(timezone.utc).isoformat()


def clean_text(value, limit=20000):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError("文字字段类型不正确或超过长度限制。")
    return value.strip()


def safe_name(name):
    name = clean_text(name, 255)
    if not name or any(x in name for x in ('/', '\\', ':', '\x00')) or name in {'.', '..'}:
        raise ValueError("文件名不能包含路径。")
    return name


def public_source(source):
    return {k: v for k, v in source.items() if k not in {"file_path", "pages", "pdf_metadata"}}


def candidate_score(note, title):
    note, title = normalize(note), normalize(title)
    if len(title) < 5:
        return 0.0
    if title in note:
        return 1.0
    words = re.findall(r"[a-z]{3,}|[\u3400-\u9fff]{2,}", title)
    overlap = sum(word in note for word in words) / max(1, len(words))
    similarity = partial_ratio(title, note) / 100 if note else 0
    return round(min(0.94, overlap * .55 + similarity * .45), 3)


class Workbench:
    def __init__(self, root=None):
        self.root = Path(root or ROOT / "runtime" / "workbench").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.jobs = {}
        self.worker = threading.Semaphore(1)
        self.location_runner = None
        for path in self.root.glob("*/job.json"):
            try:
                job = json.loads(path.read_text(encoding="utf-8"))
                if path.parent.name != job["id"] or not re.fullmatch(r"[a-f0-9]{16}", job["id"]):
                    continue
                if job.get("status") == "running":
                    job.update(status="error", progress="上次任务中断，可以重新运行。")
                self.jobs[job["id"]] = job
            except (ValueError, KeyError, OSError):
                continue

    def _job(self, job_id):
        if job_id not in self.jobs:
            raise KeyError("任务不存在。")
        return self.jobs[job_id]

    def _save(self, job):
        # Every writer, including background note completion, shares this lock.
        with self.lock:
            self._save_locked(job)

    def _save_locked(self, job):
        job["updated_at"] = now()
        job["revision"] = job.get("revision", 0) + 1
        folder = self.root / job["id"]
        folder.mkdir(exist_ok=True)
        temporary = folder / "job.json.tmp"
        temporary.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        # Windows preview/indexing and OneDrive can briefly hold a read handle.
        # Keep the previous valid JSON until an atomic replacement succeeds.
        for attempt in range(12):
            try:
                temporary.replace(folder / "job.json")
                break
            except PermissionError:
                if attempt == 11:
                    raise
                time.sleep(min(.025 * 2 ** attempt, .5))

    def _event(self, job, kind, detail):
        job.setdefault("events", []).append({"at": now(), "kind": kind, "detail": detail})

    def create(self, title, topic="", requirements=""):
        with self.lock:
            job = {"id": uuid.uuid4().hex[:16], "title": clean_text(title, 200) or "未命名论文核验",
                   "topic": clean_text(topic, 2000), "requirements": clean_text(requirements, 4000),
                   "created_at": now(), "status": "draft", "progress": "上传 Word 和 PDF 后开始核验。",
                   "files": [], "sources": [], "citations": [], "warnings": [], "events": [],
                   "model_api_calls": 0, "zotero_writes": 0, "version": "workbench-0.1"}
            self._event(job, "created", "创建本地任务")
            self._save(job)
            self.jobs[job["id"]] = job
            return self.view(job["id"])

    def view(self, job_id):
        with self.lock:
            result = copy.deepcopy(self._job(job_id))
            result["sources"] = [public_source(s) for s in result["sources"]]
            for f in result["files"]:
                f.pop("path", None)
            counts = {state: sum(c.get("status") == state for c in result["citations"])
                      for state in ("risk", "pending", "reviewed")}
            result["stats"] = {"total": len(result["citations"]), **counts}
            return result

    def list_jobs(self):
        with self.lock:
            return [{"id": j["id"], "title": j["title"], "status": j["status"], "created_at": j["created_at"],
                     "source_note_count": sum(n.get("status") == "ready" for n in j.get("source_notes", {}).values()),
                     "source_note_pending": sum(n.get("status") in {"queued", "running"} for n in j.get("source_notes", {}).values()),
                     "citation_count": len(j["citations"]), "source_count": len(j["sources"]), "progress": j["progress"]}
                    for j in sorted(self.jobs.values(), key=lambda j: j["created_at"], reverse=True)]

    def _idle(self, job):
        if job["status"] == "running":
            raise ValueError("任务正在处理，请等待完成后修改。")

    def upload(self, job_id, kind, name, data):
        name = safe_name(name)
        if kind not in {"docx", "pdf"} or Path(name).suffix.lower() != "." + kind:
            raise ValueError("请上传 .docx 论文或 .pdf 来源文件。")
        if not data or len(data) > MAX_UPLOAD:
            raise ValueError("单个文件须非空且不超过 180 MB。")
        if kind == "pdf" and b"%PDF-" not in data[:1024]:
            raise ValueError("文件不是有效的 PDF。")
        if kind == "docx" and data[:2] != b"PK":
            raise ValueError("文件不是有效的 Word DOCX。")
        digest = hashlib.sha256(data).hexdigest()
        with self.lock:
            job = copy.deepcopy(self._job(job_id))
            self._idle(job)
            if any(f["sha256"] == digest for f in job["files"]):
                return self.view(job_id)
            if kind == "docx" and any(f["kind"] == "docx" for f in job["files"]):
                raise ValueError("每个任务对应一份论文；新版本请新建任务。")
            if len(job["files"]) >= MAX_FILES or sum(f.get("size", 0) for f in job["files"]) + len(data) > MAX_JOB_BYTES:
                raise ValueError("一个任务最多 80 个文件、2 GB，请分批核验。")
            # A failed MuPDF file open can retain a Windows file handle. Validate
            # untrusted bytes before creating a file, and never expose its path.
            if kind == "pdf":
                try:
                    with pymupdf.open(stream=data, filetype="pdf") as doc:
                        if doc.needs_pass or not 0 < doc.page_count <= 5000:
                            raise ValueError("Unsupported PDF")
                except Exception as exc:
                    raise ValueError("无法读取 PDF：文件可能损坏、受密码保护、为空或超过 5000 页。") from exc
            folder = self.root / job_id / "uploads"
            folder.mkdir(exist_ok=True)
            path = folder / (digest[:20] + "." + kind)
            path.write_bytes(data)
            # Parse uploads before publishing them into a job. A rejected file never appears as accepted.
            try:
                if kind == "docx":
                    from parse_footnotes import parse_docx
                    parse_docx(path)
            except Exception as exc:
                path.unlink(missing_ok=True)
                raise ValueError("无法读取 Word：请确认这是有效的 .docx 文件。") from exc
            job["files"].append({"id": digest[:20], "name": name, "kind": kind, "path": str(path),
                                 "sha256": digest, "size": len(data)})
            if kind == "pdf":
                self._add_source(job, path, digest, title=Path(name).stem, filename=name)
            job.update(status="draft", progress="资料已保存，点击开始核验。")
            self._event(job, "upload", name)
            self._save(job)
            self.jobs[job_id] = job
            return self.view(job_id)

    def _add_source(self, job, path, digest, title, filename=None, **metadata):
        if any(s["file_sha256"] == digest for s in job["sources"]):
            return
        try:
            with pymupdf.open(path) as pdf:
                page_count = len(pdf)
        except Exception:
            page_count = None
        job["sources"].append({"id": "s" + digest[:16], "source_id": "s" + digest[:16],
            "file_path": str(path), "file_sha256": digest, "title": title,
            "filename": filename or Path(path).name, "page_count": page_count, "text_origin": "unknown",
            "page_mapping": {"kind": "manual", "confirmed": False, "labels": {}},
            "review": {}, "completeness": "unknown",
            # Reference-list fields stay blank until a human or Zotero supplies
            # them; nothing is inferred from the PDF text.
            "authors": [], "year": "", "publisher": "", "place": "",
            "journal": "", "volume": "", "issue": "", "edition": "",
            **metadata})

    def start(self, job_id, operation="run", citation_id=None):
        with self.lock:
            job = self._job(job_id)
            self._idle(job)
            job.update(status="running", progress="任务排队中…")
            self._save(job)
        thread = threading.Thread(target=self._worker, args=(job_id, operation, citation_id), daemon=True)
        thread.start()
        return self.view(job_id)

    def _worker(self, job_id, operation, citation_id):
        with self.worker:
            try:
                if operation == "zotero":
                    self.import_zotero(job_id)
                else:
                    self.process(job_id, citation_id)
            except Exception as exc:
                with self.lock:
                    job = self._job(job_id)
                    job.update(status="error", progress="处理未完成：" + str(exc))
                    self._event(job, "error", str(exc))
                    self._save(job)

    def _progress(self, job, message):
        with self.lock:
            job["progress"] = message
            self._save(job)

    def import_zotero(self, job_id):
        from zotero_read import read_snapshot
        job = self._job(job_id)
        self._progress(job, "只读连接本机 Zotero，读取题录和附件…")
        snapshot = read_snapshot()
        with self.lock:
            for item in snapshot["items"]:
                for attachment in item.get("attachments", []):
                    if attachment.get("available"):
                        path = Path(attachment["path"])
                        self._add_source(job, path, sha256_file(path), title=item["title"] or path.stem,
                            zotero_key=item["key"], provenance="zotero_readonly", authors=item.get("creators", []),
                            year=item.get("date", ""))
            job["zotero_snapshot_at"] = snapshot["snapshot_at"]
            job.update(status="draft", progress=f"已只读连接 Zotero，当前任务有 {len(job['sources'])} 份去重来源。点击开始核验。")
            self._event(job, "zotero_read", job["progress"])
            self._save(job)

    def process(self, job_id, citation_id=None):
        from parse_footnotes import parse_docx
        job = self._job(job_id)
        with self.lock:
            job["status"] = "running"
            self._save(job)
        papers = [f for f in job["files"] if f["kind"] == "docx"]
        if not papers:
            raise ValueError("请先上传一份 Word 论文（.docx）。")
        paper = papers[0]
        if sha256_file(paper["path"]) != paper["sha256"]:
            raise ValueError("论文文件发生变化，请新建任务重新上传。")
        if not job["citations"]:
            self._progress(job, "正在读取 Word 正文、脚注和锚点…")
            parsed = parse_docx(paper["path"])
            with self.lock:
                job["warnings"] = parsed["warnings"]
                job["citations"] = [{**c, "source_id": None, "source_confirmed": False,
                    "candidates": [], "location": {}, "review": {"verdict": "pending"}, "status": "pending",
                    "issues": [], "reading_note": "", "note_is_manual": False} for c in parsed["citations"]]
                self._save(job)
        selected = [c for c in job["citations"] if citation_id is None or c["id"] == citation_id]
        for citation in selected:
            candidates = sorted([{"source_id": s["id"], "title": s["title"],
                "score": candidate_score(citation["note_text"], s["title"])} for s in job["sources"]],
                key=lambda c: c["score"], reverse=True)
            citation["candidates"] = candidates[:5]
            if not citation.get("source_id") and candidates and candidates[0]["score"] >= .72:
                if len(candidates) == 1 or candidates[0]["score"] - candidates[1]["score"] >= .10:
                    citation["source_id"] = candidates[0]["source_id"]
        # No text extraction is needed for a paraphrase that has no original-language
        # key sentence yet. Its PDF can already be read in the page inspector.
        needed_ids = {c.get("source_id") for c in selected if c.get("excerpt")}
        needed_sources = [s for s in job["sources"] if s["id"] in needed_ids]
        for index, source in enumerate(needed_sources, 1):
            path = Path(source["file_path"])
            self._progress(job, f"检查匹配来源 {index}/{len(needed_sources)}：{source['title'][:60]}")
            try:
                if not path.is_file() or sha256_file(path) != source["file_sha256"]:
                    raise ValueError("来源文件缺失或已改变，请建立新任务重新绑定。")
                if not source.get("inspected_at"):
                    metadata = {k: source[k] for k in ("title", "authors", "year", "edition", "volume", "language", "completeness") if k in source}
                    card = build_source(str(path), source["id"], metadata)
                    card.pop("pages", None)
                    card.pop("pdf_metadata", None)
                    # Embedded labels remain suggestions, never treated as confirmed printed pages.
                    card["page_label_candidates"] = card["page_mapping"].get("labels", {})
                    card["page_mapping"] = source["page_mapping"]
                    card["review"] = source.get("review", {})
                    source.update(card)
                source.pop("error", None)
            except Exception as exc:
                source["error"] = str(exc)
        page_cache = {}
        for index, citation in enumerate(selected, 1):
            self._progress(job, f"核验引用 {index}/{len(selected)} · {citation['id']}")
            source = next((s for s in job["sources"] if s["id"] == citation.get("source_id")), None)
            citation["location"] = {}
            if source and not source.get("error") and citation.get("excerpt"):
                citation["location"] = (self.location_runner(job, citation, source, page_cache)
                    if self.location_runner else locate(source, citation["excerpt"], citation.get("cited_page"), page_cache=page_cache))
            if not citation.get("note_is_manual"):
                citation["reading_note"] = self.note_draft(job, citation, source)
            self._status(citation, source)
        with self.lock:
            job.update(status="ready", progress=f"自动定位完成：{len(job['citations'])} 条引用。请确认来源、页码和语义。")
            blocked = sum(c.get("location", {}).get("locate_status") == "quota_exhausted" for c in selected)
            if blocked:
                job["progress"] = f"本批 {blocked} 条引用因查找额度不足尚未定位；已完成结果可继续查看。"
            self._event(job, "processed", f"处理 {len(selected)} 条引用；未调用外部模型。")
            self._save(job)
        return self.view(job_id)

    def _binding(self, citation, source):
        value = {k: citation.get(k) for k in ("sentence", "excerpt", "cited_page", "source_id", "source_confirmed", "location")}
        value["source"] = {k: source.get(k) for k in ("file_sha256", "page_mapping", "review")} if source else None
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def _status(self, c, s):
        issues = list(c.get("warnings", []))
        loc, review = c.get("location", {}), c.get("review", {})
        if not s:
            issues.append("请匹配此脚注的来源 PDF。")
        elif s.get("error"):
            issues.append(s["error"])
        if not c.get("source_confirmed"):
            issues.append("来源候选尚未人工确认。")
        if not c.get("excerpt"):
            issues.append("请从原文选取逐字关键句；中文译述不能直接在英文原文中匹配。")
        if not c.get("cited_page"):
            issues.append("脚注未识别出页码，需人工检查。")
        if loc:
            issues.extend(loc.get("warnings", []))
            if loc.get("locate_status") != "exact":
                issues.append(LOCATIONS.get(loc.get("locate_status"), "定位待核"))
            if loc.get("page_status") != "match":
                issues.append(PAGES.get(loc.get("page_status"), "页码待核"))
        issues.append("本版未自动判定语义，须人工对照论文句子与原文上下文。")
        agrees = (review.get("verdict") == "agree" and review.get("binding") == self._binding(c, s)
                  and review.get("reviewer") and review.get("reason") and review.get("page_image_checked")
                  and review.get("scope_confirmed") and c.get("source_confirmed") and s and not s.get("error")
                  and s.get("review", {}).get("edition_confirmed") is True
                  and loc.get("locate_status") == "exact" and loc.get("page_status") == "match")
        if agrees:
            c["status"] = "reviewed"
            issues = ["人工已复核所选来源及该注范围；该状态不等于论文整体通过审核。"]
        elif review.get("verdict") in {"partial", "disagree"} or loc.get("locate_status") in {"not_found", "hash_mismatch"} or loc.get("page_status") == "mismatch":
            c["status"] = "risk"
        else:
            c["status"] = "pending"
        c["issues"] = list(dict.fromkeys(issues))

    def note_draft(self, job, c, s):
        matches = c.get("location", {}).get("matches", [])
        lines = ["# 证据阅读笔记（摘录草稿，待人工补写）", "", "## 文献", s["title"] if s else "来源待匹配",
                 "", "## 跳读", "写作目的／核心问题：待阅读补写", "作者结论及限定：待阅读补写",
                 "论证过程：待阅读补写", "是否值得细读：待判断", "", "## 问读",
                 "问题：这份材料如何支持下面的论文表述？", c.get("sentence", ""), "", "原文证据："]
        if matches:
            for m in matches[:5]:
                lines += ["> " + m["raw_excerpt"].replace("\n", "\n> "),
                          "位置：PDF " + ", ".join(map(str, m["pdf_pages"])) + "；纸本页 " + ", ".join(str(p) if p is not None else "待核" for p in m["printed_pages"])]
        else:
            lines.append("尚未定位，不生成文献结论。")
        lines += ["", "## 与论文主题的关系（分析区，待补写）", job.get("topic") or "研究主题待填写",
                  "", "## 个人理解", "", "状态：只完成引文定位，不表示已读完全文。"]
        return "\n".join(lines)

    def edit(self, job_id, citation_id, values):
        with self.lock:
            job = self._job(job_id)
            self._idle(job)
            c = self._citation(job, citation_id)
            sid = values.get("source_id", c.get("source_id")) or None
            if sid and not any(s["id"] == sid for s in job["sources"]):
                raise ValueError("来源不属于此任务。")
            if c.get("review", {}).get("verdict") != "pending":
                self._event(job, "review_invalidated", {"citation": citation_id, "previous": c["review"]})
            c.update(source_id=sid, source_confirmed=values.get("source_confirmed") is True,
                     excerpt=clean_text(values.get("excerpt", c.get("excerpt", "")), 10000),
                     sentence=clean_text(values.get("sentence", c.get("sentence", ""))),
                     cited_page=clean_text(values.get("cited_page") or "", 100) or None,
                     review={"verdict": "pending"}, location={}, status="pending")
            self._save(job)
        return self.start(job_id, citation_id=citation_id)

    def _citation(self, job, citation_id):
        for c in job["citations"]:
            if c["id"] == citation_id:
                return c
        raise KeyError("引用不存在。")

    def _paper_unchanged(self, job):
        papers = [f for f in job["files"] if f["kind"] == "docx"]
        if not papers:
            return True
        paper = papers[0]
        unchanged = Path(paper["path"]).is_file() and sha256_file(paper["path"]) == paper["sha256"]
        if not unchanged:
            issue = "论文文件缺失或已改变，全部旧复核失效；请新建任务重新上传。"
            if issue not in job["warnings"]:
                job["warnings"].append(issue)
            for c in job["citations"]:
                c.update(review={"verdict": "pending"}, status="risk")
                if issue not in c["issues"]:
                    c["issues"].append(issue)
            self._event(job, "paper_changed", issue)
            self._save(job)
        return unchanged

    def save_review(self, job_id, citation_id, values):
        with self.lock:
            job = self._job(job_id)
            self._idle(job)
            if not self._paper_unchanged(job):
                raise ValueError("论文文件已改变，全部旧复核失效。")
            c = self._citation(job, citation_id)
            s = next((s for s in job["sources"] if s["id"] == c.get("source_id")), None)
            verdict = values.get("verdict", "pending")
            if verdict not in {"pending", "agree", "partial", "disagree", "uncertain"}:
                raise ValueError("复核结论无效。")
            reviewer = clean_text(values.get("reviewer", ""), 100)
            reason = clean_text(values.get("reason", ""), 4000)
            if verdict != "pending" and (not reviewer or not reason):
                raise ValueError("请填写复核人和判断依据。")
            if s and (not Path(s["file_path"]).is_file() or sha256_file(s["file_path"]) != s["file_sha256"]):
                s["error"] = "来源文件已改变，旧定位与确认失效。"
                c.update(location={}, status="risk", review={"verdict": "pending"})
                self._save(job)
                raise ValueError(s["error"])
            review = {"verdict": verdict, "reason": reason, "reviewer": reviewer, "at": now(),
                      "page_image_checked": values.get("page_image_checked") is True,
                      "scope_confirmed": values.get("scope_confirmed") is True,
                      "binding": self._binding(c, s), "kind": "human_review"}
            c["review"] = review
            if "reading_note" in values:
                c["reading_note"] = clean_text(values["reading_note"], 40000)
                c["note_is_manual"] = True
            self._status(c, s)
            self._event(job, "human_review", {"citation": citation_id, "review": review})
            self._save(job)
            return self.view(job_id)

    def confirm_page(self, job_id, source_id, values):
        with self.lock:
            job = self._job(job_id)
            self._idle(job)
            s = self.source(job_id, source_id)
            number = values.get("pdf_page")
            if type(number) is not int or not 1 <= number <= (s.get("page_count") or 0):
                raise ValueError("PDF 页码超出范围。")
            label = clean_text(values.get("printed_page", ""), 40)
            if not label:
                raise ValueError("请填写原页图中实际印刷的页码。")
            s["page_mapping"].update(kind="manual", confirmed=True, provenance="human_page_image")
            s["page_mapping"].setdefault("labels", {})[str(number)] = label
            s.setdefault("review", {})["edition_confirmed"] = values.get("edition_confirmed") is True
            for c in job["citations"]:
                if c.get("source_id") == source_id:
                    self._event(job, "review_invalidated", {"citation": c["id"], "previous": c["review"]})
                    c.update(review={"verdict": "pending"}, status="pending", location={})
            self._event(job, "page_confirmed", {"source": source_id, "pdf_page": number, "printed_page": label})
            self._save(job)
            if not any(f["kind"] == "docx" for f in job["files"]):
                return self.view(job_id)
        return self.start(job_id)

    def source(self, job_id, source_id):
        for s in self._job(job_id)["sources"]:
            if s["id"] == source_id:
                return s
        raise KeyError("来源不存在。")

    def source_path(self, job_id, source_id):
        s = self.source(job_id, source_id)
        path = Path(s["file_path"])
        if not path.is_file() or sha256_file(path) != s["file_sha256"]:
            raise ValueError("来源缺失或已改变，请重新核验。")
        return path

    def update_source(self, job_id, source_id, values):
        """Record bibliographic fields for the reference list.

        These fields are outside the review binding: correcting a publisher must
        not invalidate a completed citation review.
        """
        with self.lock:
            job = self._job(job_id)
            self._idle(job)
            source = self.source(job_id, source_id)
            updates = cite_style.normalize_metadata(values)
            if not updates:
                raise ValueError("没有可更新的著录信息。")
            if "title" in updates and not updates["title"]:
                raise ValueError("题名不能为空；没有题名请填写文献原名。")
            source.update(updates)
            self._event(job, "source_metadata", {"source": source_id, "fields": sorted(updates)})
            self._save(job)
            return self.view(job_id)

    def references(self, job_id, style="gbt7714", include_uncited=False, validated=False):
        """Render the reference list without touching verification state."""
        if not isinstance(include_uncited, bool) or not isinstance(validated, bool):
            raise ValueError("导出范围选项必须为布尔值。")
        with self.lock:
            job = copy.deepcopy(self._job(job_id))
            job["sources"] = [public_source(source) for source in job["sources"]]
        result = {"style": style, "text": cite_style.reference_list(job, style, include_uncited),
                  "summary": cite_style.summary(job)}
        if validated:
            result["validation"] = cite_style.validate_list(job, style, include_uncited)
        return result

    def citation_styles(self):
        """Standards available on disk; a broken spec file is reported, not hidden."""
        return {"styles": cite_style.styles(), "errors": cite_style.style_errors()}

    def export(self, job_id, fmt):
        # Recheck original files at delivery time, not just at the earlier review click.
        with self.lock:
            job = self._job(job_id)
            self._idle(job)
            self._paper_unchanged(job)
            for s in job["sources"]:
                try:
                    self.source_path(job_id, s["id"])
                except ValueError as exc:
                    s["error"] = str(exc)
                    for c in job["citations"]:
                        if c.get("source_id") == s["id"]:
                            c.update(review={"verdict": "pending"}, location={}, status="risk")
                            self._status(c, s)
            self._save(job)
            data = self.view(job_id)
        citations = sorted(data["citations"], key=lambda c: {"risk": 0, "pending": 1, "reviewed": 2}[c["status"]])
        if fmt == "json":
            return json.dumps(data, ensure_ascii=False, indent=2).encode(), "application/json; charset=utf-8", "audit.json"
        if fmt == "notes":
            text = "# " + data["title"] + " · 证据阅读笔记\n\n这些是引文摘录与人工笔记，不代表全篇精读或自动语义通过。\n\n"
            text += "\n\n---\n\n".join("## " + c["id"] + "\n\n" + c["reading_note"] for c in citations)
            return text.encode(), "text/markdown; charset=utf-8", "reading-notes.md"
        if fmt == "csv":
            buffer = io.StringIO(newline="")
            writer = csv.writer(buffer)
            writer.writerow(["注号", "状态", "论文句子", "脚注", "所标页", "定位", "PDF页", "书页", "原文", "问题", "人工结论", "依据"])
            for c in citations:
                loc = c["location"]
                cells = [c["id"], c["status"], c["sentence"], c["note_text"], c.get("cited_page") or "",
                         LOCATIONS.get(loc.get("locate_status"), "未定位"),
                         "; ".join(str(m["pdf_pages"]) for m in loc.get("matches", [])),
                         "; ".join(str(m["printed_pages"]) for m in loc.get("matches", [])), c.get("excerpt", ""),
                         "；".join(c["issues"]), c["review"].get("verdict", "pending"), c["review"].get("reason", "")]
                writer.writerow(["'" + str(v) if str(v).lstrip().startswith(("=", "+", "-", "@")) else v for v in cells])
            return ("\ufeff" + buffer.getvalue()).encode(), "text/csv; charset=utf-8", "audit.csv"
        if fmt != "html":
            raise ValueError("导出格式不支持。")
        esc = lambda v: html.escape(str(v or ""))
        sections = []
        for c in citations:
            matches = c["location"].get("matches", [])
            evidence = "".join("<blockquote>" + esc(m["raw_excerpt"]) + "</blockquote><p>PDF 页 " + esc(m["pdf_pages"]) +
                " · 纸本页 " + esc([p if p is not None else "待核" for p in m["printed_pages"]]) + "</p>" for m in matches)
            label = {"reviewed": "人工已复核", "risk": "需要处理", "pending": "待复核"}[c["status"]]
            sections.append(f'<article class="{c["status"]}"><h2>{esc(c["id"])} · {label}</h2><h3>论文表述</h3><p>{esc(c["sentence"])}</p><h3>脚注</h3><p>{esc(c["note_text"])}</p><h3>原文证据</h3>{evidence or "<p>尚未定位原文。</p>"}<h3>待处理事项</h3><ul>' +
                ''.join('<li>' + esc(i) + '</li>' for i in c["issues"]) + '</ul><h3>人工判断</h3><p>' + esc(c["review"].get("verdict")) + ' · ' + esc(c["review"].get("reason")) + '</p><p>复核人：' + esc(c["review"].get("reviewer")) + '</p></article>')
        page = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>' + esc(data["title"]) + '</title><style>body{font:16px/1.75 system-ui;background:#f5f4ef;color:#172c2b;max-width:1080px;margin:auto;padding:36px}article{background:white;padding:28px;margin:24px 0;border-left:5px solid #ba8523;border-radius:8px}.risk{border-color:#bb5144}.reviewed{border-color:#247763}blockquote{white-space:pre-wrap;background:#eef4f1;padding:20px}p,li{overflow-wrap:anywhere}h1{font-size:32px}h3{font-size:15px;color:#50615f}@media print{body{padding:0}article{break-inside:avoid}}</style><h1>' + esc(data["title"]) + ' · 引用核验报告</h1><p>本地核验报告 · ' + esc(now()) + '</p><p>共 ' + str(data["stats"]["total"]) + ' 条；待处理 ' + str(data["stats"]["risk"]) + '；待复核 ' + str(data["stats"]["pending"]) + '；人工已复核 ' + str(data["stats"]["reviewed"]) + '</p><p>查找结论仅针对本次提供的 PDF；未找到不等于引文编造。未调用外部模型，语义由人工复核。纸本页须逐页确认。学校格式要求保存于任务，尚未自动检查格式。</p>' + ''.join(sections) + '</html>'
        return page.encode(), "text/html; charset=utf-8", "audit.html"


class Server(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, address, store):
        self.store = store
        self.token = secrets.token_urlsafe(32)
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, fmt, *args):
        # Do not log filenames, research content, or the bootstrap token.
        pass

    def send(self, status, body, content_type="application/json; charset=utf-8", extra=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.route()

    def do_POST(self):
        self.route()

    def route(self):
        try:
            port = self.server.server_port
            host = self.headers.get("Host", "")
            if host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
                return self.send(403, {"error": "只允许本机访问。"})
            origin = self.headers.get("Origin")
            if origin and origin != "http://" + host:
                return self.send(403, {"error": "拒绝跨站请求。"})
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                return self.send(403, {"error": "拒绝跨站请求。"})
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            cookie = SimpleCookie()
            cookie.load(self.headers.get("Cookie", ""))
            auth = cookie.get("lit_session")
            valid = auth is not None and secrets.compare_digest(auth.value, self.server.token)
            if self.command == "GET" and url.path == "/" and secrets.compare_digest(query.get("token", [""])[0], self.server.token):
                return self.send(303, b"", extra={"Location": "/", "Set-Cookie": f"lit_session={self.server.token}; HttpOnly; SameSite=Strict; Path=/"})
            if url.path == "/api/health" and self.command == "GET":
                return self.send(200, {"ok": True, "app": "lit-workbench", "version": "0.1"})
            if not valid:
                return self.send(403, {"error": "请通过“打开引用核验工作台”启动入口访问。"})
            if self.command == "GET" and url.path in {"/", "/workbench.css", "/workbench.js"}:
                filename = "workbench.html" if url.path == "/" else url.path[1:]
                mime = {"html": "text/html", "js": "text/javascript", "css": "text/css"}[filename.rsplit('.', 1)[1]]
                return self.send(200, (ROOT / "web" / filename).read_bytes(), mime + "; charset=utf-8")
            data = {}
            raw = None
            if self.command == "POST":
                length = int(self.headers.get("Content-Length", "-1"))
                limit = MAX_UPLOAD if url.path.endswith("/files") else 100000
                if length < 0 or length > limit:
                    return self.send(413, {"error": "请求内容超过限制或没有长度。"})
                self.connection.settimeout(90)
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("上传未完成，请重试。")
                if not url.path.endswith("/files"):
                    data = json.loads(raw or b"{}")
                    if not isinstance(data, dict):
                        raise ValueError("请求必须为对象。")
            store = self.server.store
            path = url.path.strip('/').split('/')
            if path == ["api", "jobs"]:
                if self.command == "GET":
                    return self.send(200, {"jobs": store.list_jobs()})
                return self.send(201, {"job": store.create(data.get("title", ""), data.get("topic", ""), data.get("requirements", ""))})
            if path == ["api", "citation-styles"] and self.command == "GET":
                return self.send(200, store.citation_styles())
            if len(path) < 3 or path[:2] != ["api", "jobs"]:
                raise KeyError("入口不存在。")
            job_id = path[2]
            if len(path) == 3 and self.command == "GET":
                return self.send(200, {"job": store.view(job_id)})
            if len(path) == 4 and self.command == "POST":
                if path[3] == "files":
                    job = store.upload(job_id, query.get("kind", [""])[0], query.get("name", [""])[0], raw)
                elif path[3] in {"run", "zotero"}:
                    job = store.start(job_id, path[3])
                else:
                    raise KeyError("入口不存在。")
                return self.send(200, {"job": job})
            if path[3:] == ["export"] and self.command == "GET":
                body, mime, name = store.export(job_id, query.get("format", ["html"])[0])
                return self.send(200, body, mime, {"Content-Disposition": 'attachment; filename="' + name + '"'})
            if path[3:] == ["references"] and self.command == "GET":
                result = store.references(job_id, query.get("style", ["gbt7714"])[0],
                                          query.get("include_uncited", ["false"])[0].lower() == "true",
                                          query.get("validate", ["false"])[0].lower() == "true")
                if query.get("download", [""])[0]:
                    name = "references-" + result["style"] + (".bib" if result["style"] == "bibtex" else ".txt")
                    return self.send(200, result["text"].encode(), "text/plain; charset=utf-8",
                                     {"Content-Disposition": 'attachment; filename="' + name + '"'})
                return self.send(200, result)
            if len(path) == 5 and path[3] == "sources" and self.command == "POST":
                return self.send(200, {"job": store.update_source(job_id, path[4], data)})
            if len(path) >= 5 and path[3] == "citations" and self.command == "POST":
                if path[5:] == ["review"]:
                    job = store.save_review(job_id, path[4], data)
                elif len(path) == 5:
                    job = store.edit(job_id, path[4], data)
                else:
                    raise KeyError("入口不存在。")
                return self.send(200, {"job": job})
            if len(path) >= 6 and path[3] == "sources":
                sid = path[4]
                if path[5:] == ["pages"] and self.command == "POST":
                    return self.send(200, {"job": store.confirm_page(job_id, sid, data)})
                source_path = store.source_path(job_id, sid)
                if path[5:] == ["pdf"] and self.command == "GET":
                    return self.send(200, source_path.read_bytes(), "application/pdf")
                if path[5] == "page" and self.command == "GET":
                    number = int(path[6].split('.')[0])
                    with pymupdf.open(source_path) as pdf:
                        if not 1 <= number <= len(pdf):
                            raise ValueError("页码超出范围。")
                        page = pdf[number - 1]
                        if path[6].endswith(".png") and len(path) == 7:
                            scale = min(1.25, 1800 / max(page.rect.width, page.rect.height, 1))
                            return self.send(200, page.get_pixmap(matrix=pymupdf.Matrix(scale, scale)).tobytes("png"), "image/png")
                        if len(path) == 8 and path[7] == "text":
                            return self.send(200, {"pdf_page": number, "text": page.get_text("text", sort=True)})
            raise KeyError("入口不存在。")
        except KeyError as exc:
            self.send(404, {"error": str(exc)})
        except (ValueError, TypeError, IndexError) as exc:
            self.send(400, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self.send(500, {"error": "处理失败，请检查文件或重新运行任务；详细结果见任务状态。"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    store = Workbench(args.data_dir)
    server = Server(("127.0.0.1", args.port), store)
    url = f"http://127.0.0.1:{server.server_port}/?token={server.token}"
    runtime = {"url": url, "port": server.server_port, "started_at": now()}
    (store.root / "server.json").write_text(json.dumps(runtime), encoding="utf-8")
    print(f"Citation workbench listening on 127.0.0.1:{server.server_port}", flush=True)
    if args.open:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
