"""Account-scoped, persistent reading notes; never alters citation review results."""
from __future__ import annotations

import copy
from contextlib import closing
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import queue
import sqlite3
import threading
import uuid

from .reading_notes import NoteSettings, generate_note


def stamp():
    return datetime.now(timezone.utc).isoformat()


class NoteService:
    def __init__(self, service):
        self.service = service
        self.settings = NoteSettings.from_env()
        self.queue = queue.Queue(maxsize=128)
        self.lock = threading.RLock()
        self.thread = None
        self.closing = False
        self.daily_limit = max(0, int(os.environ.get("SITE_NOTES_DAILY_AI_LIMIT", "10")))
        self.site_limit = max(0, int(os.environ.get("SITE_NOTES_SITE_DAILY_AI_LIMIT", "100")))
        self.ledger = service.root / "reading-note-usage.sqlite3"
        with closing(sqlite3.connect(self.ledger)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, owner TEXT NOT NULL, day TEXT NOT NULL)")

    def recover(self, store):
        """A previous process may have paid for a call: require an explicit retry."""
        with store.lock:
            for job in store.jobs.values():
                changed = False
                for note in job.get("source_notes", {}).values():
                    if note.get("status") in {"queued", "running"}:
                        note.update(status="failed", error="上次整理中断，请点击重新生成。", updated_at=stamp())
                        changed = True
                if changed:
                    store._save(job)

    def _reserve_ai(self, owner):
        day = stamp()[:10]
        with closing(sqlite3.connect(self.ledger, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            total = db.execute("SELECT COUNT(*) FROM attempts WHERE day=?", (day,)).fetchone()[0]
            own = db.execute("SELECT COUNT(*) FROM attempts WHERE day=? AND owner=?", (day, owner)).fetchone()[0]
            if own >= self.daily_limit or total >= self.site_limit:
                return False
            db.execute("INSERT INTO attempts VALUES(?,?,?)", (uuid.uuid4().hex, owner, day))
        return True

    def enqueue(self, store, jid, source_id=None, force=False):
        if type(force) is not bool:
            raise ValueError("重新生成选项必须为布尔值。")
        with self.lock, store.lock:
            self.closing = False
            job = store._job(jid)
            sources = [store.source(jid, source_id)] if source_id else job["sources"]
            notes = job.setdefault("source_notes", {})
            for source in sources:
                sid = source["id"]
                old = notes.get(sid, {})
                if old.get("status") in {"queued", "running"}:
                    continue
                if not force and old.get("file_sha256") == source["file_sha256"] and old.get("status") in {"ready", "needs_ocr"}:
                    continue
                if old.get("status") == "ready":
                    folder = store.root / jid / "note-history" / sid
                    folder.mkdir(parents=True, exist_ok=True)
                    if len(list(folder.glob("*.json"))) >= 20:
                        # Preserve every earlier version instead of silently deleting it.
                        continue
                    (folder / (uuid.uuid4().hex + ".json")).write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
                token = uuid.uuid4().hex
                notes[sid] = {"source_id": sid, "title": source["title"], "file_sha256": source["file_sha256"],
                              "status": "queued", "request_id": token, "created_at": stamp(),
                              "personal_note": old.get("personal_note", "")}
                try:
                    self.queue.put_nowait((store, jid, sid, token))
                except queue.Full:
                    notes[sid].update(status="failed", error="整理队列已满，文件已保存，请稍后重试。")
            store._save(job)
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._drain, daemon=True, name="reading-notes")
                self.thread.start()
            return store.view(jid)

    def _drain(self):
        while True:
            with self.lock:
                try:
                    task = self.queue.get_nowait()
                except queue.Empty:
                    self.thread = None
                    return
            try:
                self._run(*task)
            finally:
                self.queue.task_done()

    def _run(self, store, jid, sid, token):
        # Share the existing single worker: PyMuPDF never races citation parsing.
        with self.service.worker:
            try:
                with store.lock:
                    job = store._job(jid)
                    current = job["source_notes"][sid]
                    if current.get("request_id") != token:
                        return
                    if self.closing:
                        current.update(status="failed", error="服务重启，文件已保留，请重新生成。")
                        store._save(job)
                        return
                    current.update(status="running", updated_at=stamp())
                    store._save(job)
                    source, topic = copy.deepcopy(store.source(jid, sid)), job.get("topic", "")
                path = store.source_path(jid, sid)
                settings = self.settings
                limited = False
                if settings.ai_enabled and not self._reserve_ai(getattr(store, "owner_id", "local")):
                    settings = settings.without_ai()
                    limited = True
                result = generate_note(path, source, topic, settings)
                # Recheck the attachment after processing, before publishing its evidence.
                store.source_path(jid, sid)
                stat = path.stat()
                result["source_stat"] = [stat.st_size, stat.st_mtime_ns]
                if limited:
                    result.setdefault("limitations", []).append("今日 AI 整理保护额度已用完，本次保存原文摘读；之后可重新生成 AI 笔记。")
                with store.lock:
                    job = store._job(jid)
                    current = job["source_notes"][sid]
                    if current.get("request_id") != token:
                        return
                    result.update(request_id=token, personal_note=current.get("personal_note", ""), updated_at=stamp())
                    job["source_notes"][sid] = result
                    job["model_api_calls"] = job.get("model_api_calls", 0) + result.get("model_api_calls", 0)
                    store._save(job)
            except Exception:
                # Document content, provider errors, file paths and credentials stay private.
                with store.lock:
                    job = store._job(jid)
                    current = job.get("source_notes", {}).get(sid, {})
                    if current.get("request_id") == token:
                        current.update(status="failed", error="本次整理未完成：请确认原文件仍可读取，再重新生成。", updated_at=stamp())
                        store._save(job)

    def close(self):
        self.closing = True
        with self.lock:
            thread = self.thread
        if thread:
            thread.join(timeout=max(65, self.settings.timeout + 5))

    def view(self, store, jid):
        result = store.view(jid)
        for source in result["sources"]:
            note = result.get("source_notes", {}).get(source["id"], {})
            if note.get("status") != "ready" or not note.get("source_stat"):
                continue
            try:
                stat = Path(store.source(jid, source["id"])["file_path"]).stat()
                unchanged = note["source_stat"] == [stat.st_size, stat.st_mtime_ns] and note["file_sha256"] == source["file_sha256"]
            except OSError:
                unchanged = False
            if not unchanged:
                note.update(status="failed", error="来源文件已改变或缺失，旧笔记暂不可用；请重新导入文献。")
        return result

    def personal(self, store, jid, sid, text):
        if not isinstance(text, str) or len(text) > 40000:
            raise ValueError("个人笔记限 40000 字。")
        with store.lock:
            store.source(jid, sid)
            note = store._job(jid).get("source_notes", {}).get(sid)
            if note is None:
                raise ValueError("请先生成该文献的阅读笔记。")
            note.update(personal_note=text, personal_updated_at=stamp())
            store._save(store._job(jid))
            return store.view(jid)

    def export(self, store, jid):
        def md(value):
            value = html.escape(str(value))
            for char in ("\\", "`", "[", "]", "*", "_", "#", "!"):
                value = value.replace(char, "\\" + char)
            return value

        with store.lock:
            job = copy.deepcopy(store._job(jid))
        lines = ["# 文献阅读笔记", "", md(job["title"]), "", "自动整理不等于已精读或已完成人工语义核验。", ""]
        for source in job["sources"]:
            note = job.get("source_notes", {}).get(source["id"])
            if not note:
                continue
            lines += ["## " + md(source["title"]), "", "方式：" + ("AI 阅读笔记（草稿）" if note.get("mode") == "ai" else "原文摘读"),
                      "状态：" + md(note.get("status", "")), "文件 SHA-256：" + md(note.get("file_sha256", "")), ""]
            try:
                store.source_path(jid, source["id"])
            except ValueError:
                lines += ["**来源文件已经改变或缺失：以下为旧版记录，需重新生成。**", ""]
            lines += [md(note.get("scope", {}).get("description", "")), ""]
            for label, key in (("跳读", "skimming"), ("问读", "questions"), ("整理摘要", "summary")):
                lines += ["### " + label, ""]
                for row in note.get(key, []):
                    lines += [md(row.get("label", row.get("question", ""))), md(row.get("text", row.get("answer", ""))) +
                              " " + md(" ".join("[" + i + "]" for i in row.get("evidence_ids", []))), ""]
            lines += ["### 原文证据", ""]
            for evidence in note.get("evidence", []):
                lines += [md(evidence["id"]) + " · PDF 第 " + str(evidence["pdf_page"]) + " 页 · 印刷页 " + md(evidence.get("printed_page") or "待确认"),
                          "> " + md(evidence["excerpt"]).replace("\n", "\n> "), ""]
            lines += ["### AI 分析 / 方法说明", "", md(note.get("analysis", "")), "", "### 限制与待核", ""]
            lines += ["- " + md(item) for item in note.get("limitations", [])]
            lines += ["", "### 个人笔记", "", md(note.get("personal_note", "")), "", "---", ""]
        return "\n".join(lines).encode("utf-8")
