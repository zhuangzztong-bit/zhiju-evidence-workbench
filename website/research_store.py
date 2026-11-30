from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
import sqlite3
import uuid

from fastapi import HTTPException


def now():
    return datetime.now(timezone.utc).isoformat()


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(packed(value).encode()).hexdigest()


def text(value, name, limit=8000, required=False):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError(f'{name}不能为空或超过 {limit} 字。' if required else f'{name}格式错误或超过 {limit} 字。')
    return value.strip()


SCHEMA = '''
CREATE TABLE IF NOT EXISTS projects (jid TEXT PRIMARY KEY, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS works (
 id TEXT PRIMARY KEY, jid TEXT NOT NULL REFERENCES projects(jid), dedup TEXT NOT NULL,
 body TEXT NOT NULL, UNIQUE(jid,dedup), UNIQUE(jid,id));
CREATE TABLE IF NOT EXISTS evidence (
 id TEXT PRIMARY KEY, jid TEXT NOT NULL REFERENCES projects(jid), work_id TEXT NOT NULL,
 fingerprint TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(jid,fingerprint), UNIQUE(jid,id),
 FOREIGN KEY(jid,work_id) REFERENCES works(jid,id));
CREATE TABLE IF NOT EXISTS claims (
 id TEXT PRIMARY KEY, jid TEXT NOT NULL REFERENCES projects(jid), body TEXT NOT NULL, UNIQUE(jid,id));
CREATE TABLE IF NOT EXISTS relations (
 id TEXT PRIMARY KEY, jid TEXT NOT NULL, claim_id TEXT NOT NULL, evidence_id TEXT NOT NULL, body TEXT NOT NULL,
 UNIQUE(jid,claim_id,evidence_id), FOREIGN KEY(jid,claim_id) REFERENCES claims(jid,id),
 FOREIGN KEY(jid,evidence_id) REFERENCES evidence(jid,id));
CREATE INDEX IF NOT EXISTS evidence_work ON evidence(jid,work_id);
CREATE INDEX IF NOT EXISTS relations_evidence ON relations(jid,evidence_id);
CREATE INDEX IF NOT EXISTS claims_project ON claims(jid);
PRAGMA user_version=1;
'''


MIGRATION_2 = '''
CREATE TABLE IF NOT EXISTS locations (
 id TEXT PRIMARY KEY, jid TEXT NOT NULL REFERENCES projects(jid), body TEXT NOT NULL, UNIQUE(jid,id));
CREATE TABLE IF NOT EXISTS uses (
 id TEXT PRIMARY KEY, jid TEXT NOT NULL, location_id TEXT NOT NULL, work_id TEXT NOT NULL, body TEXT NOT NULL,
 UNIQUE(jid,location_id,work_id), UNIQUE(jid,id),
 FOREIGN KEY(jid,location_id) REFERENCES locations(jid,id), FOREIGN KEY(jid,work_id) REFERENCES works(jid,id));
CREATE INDEX IF NOT EXISTS uses_work ON uses(jid,work_id);
CREATE TABLE IF NOT EXISTS reports (
 id TEXT PRIMARY KEY, jid TEXT NOT NULL REFERENCES projects(jid), version INTEGER NOT NULL,
 created_at TEXT NOT NULL, json_body BLOB NOT NULL, html_body BLOB NOT NULL,
 json_sha256 TEXT NOT NULL, html_sha256 TEXT NOT NULL, UNIQUE(jid,version));
PRAGMA user_version=2;
'''


MIGRATION_3 = '''
CREATE TABLE IF NOT EXISTS publication_queries (
 id TEXT PRIMARY KEY, jid TEXT NOT NULL, work_id TEXT NOT NULL, body TEXT NOT NULL,
 UNIQUE(jid,id), FOREIGN KEY(jid,work_id) REFERENCES works(jid,id));
CREATE TABLE IF NOT EXISTS publication_updates (
 id TEXT PRIMARY KEY, jid TEXT NOT NULL, work_id TEXT NOT NULL, body TEXT NOT NULL,
 UNIQUE(jid,id), FOREIGN KEY(jid,work_id) REFERENCES works(jid,id));
CREATE TABLE IF NOT EXISTS publication_actions (
 id TEXT PRIMARY KEY, jid TEXT NOT NULL, work_id TEXT NOT NULL,
 update_id TEXT NOT NULL, use_id TEXT NOT NULL, body TEXT NOT NULL,
 UNIQUE(jid,update_id,use_id), UNIQUE(jid,id),
 FOREIGN KEY(jid,work_id) REFERENCES works(jid,id),
 FOREIGN KEY(jid,update_id) REFERENCES publication_updates(jid,id),
 FOREIGN KEY(jid,use_id) REFERENCES uses(jid,id));
CREATE INDEX IF NOT EXISTS publication_queries_work ON publication_queries(jid,work_id);
CREATE INDEX IF NOT EXISTS publication_updates_work ON publication_updates(jid,work_id);
CREATE INDEX IF NOT EXISTS publication_actions_work ON publication_actions(jid,work_id);
PRAGMA user_version=3;
'''


class ResearchStore:
    def __init__(self, store, jid, actor, ensure_capacity=None, capacity_lock=None):
        self.store, self.jid, self.actor = store, jid, actor
        self.path = store.root.parent / 'research.sqlite3'
        self.ensure_capacity = ensure_capacity
        self.capacity_lock = capacity_lock or store.lock
        self.max_records = int(os.environ.get('SITE_RESEARCH_MAX_RECORDS', '5000'))
        self.max_bytes = int(os.environ.get('SITE_RESEARCH_MAX_BYTES', str(100 * 1024 * 1024)))
        self.max_history = int(os.environ.get('SITE_RESEARCH_MAX_HISTORY', '100'))
        if min(self.max_records, self.max_bytes, self.max_history) < 1:
            raise ValueError('研究记录、容量与历史版本上限必须大于零。')

    @contextmanager
    def transaction(self):
        # Match uploads: lock the site before the account through capacity check and commit.
        with self.capacity_lock, self.store.lock:
            self.store.view(self.jid)
            existed, committed = self.path.exists(), False
            db = sqlite3.connect(self.path, timeout=10)
            try:
                db.execute('PRAGMA foreign_keys=ON')
                version = db.execute('PRAGMA user_version').fetchone()[0]
                if version > 3:
                    raise ValueError('研究库版本高于当前程序，请使用对应版本打开。')
                initial_bytes = db.execute('PRAGMA page_count').fetchone()[0] * db.execute('PRAGMA page_size').fetchone()[0]
                migrations = [script for target, script in ((1, SCHEMA), (2, MIGRATION_2), (3, MIGRATION_3)) if version < target]
                db.executescript('BEGIN IMMEDIATE;\n' + '\n'.join(migrations))
                db.execute('INSERT OR IGNORE INTO projects VALUES (?,?)', (self.jid, now()))
                yield db
                tables = ('works', 'evidence', 'claims', 'relations', 'locations', 'uses', 'reports',
                          'publication_queries', 'publication_updates', 'publication_actions')
                count = sum(db.execute(f'SELECT COUNT(*) FROM {table} WHERE jid=?', (self.jid,)).fetchone()[0] for table in tables)
                if count > self.max_records:
                    raise ValueError(f'本项目研究记录达到 {self.max_records} 条上限，本次未保存。')
                size = db.execute('PRAGMA page_count').fetchone()[0] * db.execute('PRAGMA page_size').fetchone()[0]
                if size > self.max_bytes:
                    raise ValueError('账户研究库达到容量上限，本次未保存；请联系运营者调整容量。')
                if self.ensure_capacity:
                    self.ensure_capacity(max(0, size - initial_bytes))
                db.commit()
                committed = True
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()
                if not existed and not committed:
                    self.path.unlink(missing_ok=True)

    def get(self, db, table, entity_id):
        row = db.execute(f'SELECT body FROM {table} WHERE jid=? AND id=?', (self.jid, entity_id)).fetchone()
        if not row:
            raise KeyError('研究记录不存在。')
        return json.loads(row[0])

    @contextmanager
    def reading(self):
        with self.store.lock:
            if not self.path.exists():
                yield None
                return
            db = sqlite3.connect(f'{self.path.as_uri()}?mode=ro', uri=True)
            try:
                if db.execute('PRAGMA user_version').fetchone()[0] > 3:
                    raise ValueError('研究库版本高于当前程序，请使用对应版本打开。')
                db.execute('BEGIN')
                yield db
            finally:
                db.close()

    def rows(self, db, table):
        if db is None or not db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?', ('table', table)).fetchone():
            return []
        return [json.loads(r[0]) for r in db.execute(f'SELECT body FROM {table} WHERE jid=? ORDER BY rowid', (self.jid,))]

    def fresh(self, values):
        return {**values, 'id': uuid.uuid4().hex, 'version': 1, 'created_at': now(), 'updated_at': now(), 'actor': self.actor, 'history': []}

    def revise(self, previous, values, version):
        if type(version) is not int or version != previous['version']:
            raise HTTPException(409, '内容已被其他窗口更新，请刷新后重新编辑。')
        if len(previous.get('history', [])) >= self.max_history:
            raise ValueError(f'此记录已达到 {self.max_history} 个历史版本上限；旧版本未被删除。')
        history = previous.get('history', []) + [{k: v for k, v in previous.items() if k != 'history'}]
        return {**previous, **values, 'version': previous['version'] + 1, 'updated_at': now(), 'actor': self.actor, 'history': history}

    def save_body(self, db, table, record):
        db.execute(f'UPDATE {table} SET body=? WHERE jid=? AND id=?', (packed(record), self.jid, record['id']))

    def overview(self):
        result = {'job_id': self.jid, 'works': [], 'evidence': [], 'claims': [], 'relations': []}
        if not self.path.exists():
            return result
        from .research_evidence import evidence_status
        with self.store.lock:
            db = sqlite3.connect(f'{self.path.as_uri()}?mode=ro', uri=True)
            try:
                db.execute('BEGIN')
                for table in ('works', 'evidence', 'claims', 'relations'):
                    result[table] = self.rows(db, table)
            finally:
                db.close()
            source_cache = {}
            for evidence in result['evidence']:
                evidence['recheck_reasons'] = evidence_status(self.store, self.jid, evidence, source_cache)
            invalid = {e['id'] for e in result['evidence'] if e['recheck_reasons']}
            for relation in result['relations']:
                relation['needs_recheck'] = relation['needs_recheck'] or relation['evidence_id'] in invalid
        return result

    def work(self, values, entity_id=None):
        from .research_imports import FIELDS, manual_key, metadata
        normalized, warnings = metadata(values)
        content = {**normalized, 'files': [], 'manual_fields': list(FIELDS),
                   'provenance': [{'source': 'manual', 'at': now(), 'metadata': dict(normalized), 'adopted_fields': list(FIELDS)}]}
        key = 'doi:' + content['doi'] if content['doi'] else manual_key(content)
        with self.transaction() as db:
            if entity_id:
                previous = self.get(db, 'works', entity_id)
                content['files'] = previous['files']
                content['provenance'] = previous['provenance'] + content['provenance']
                record = self.revise(previous, content, values.get('version'))
                duplicate = db.execute('SELECT id FROM works WHERE jid=? AND dedup=? AND id<>?', (self.jid, key, entity_id)).fetchone()
                if duplicate:
                    raise HTTPException(409, '该 DOI 已有题录，请选择已有记录。')
                db.execute('UPDATE works SET dedup=?,body=? WHERE jid=? AND id=?', (key, packed(record), self.jid, entity_id))
            else:
                duplicate = db.execute('SELECT body FROM works WHERE jid=? AND dedup=?', (self.jid, key)).fetchone()
                if duplicate:
                    return {'work': json.loads(duplicate[0]), 'result': 'merged', 'warnings': warnings}
                record = self.fresh(content)
                db.execute('INSERT INTO works VALUES (?,?,?,?)', (record['id'], self.jid, key, packed(record)))
            return {'work': record, 'result': 'updated' if entity_id else 'added', 'warnings': warnings}

    def link_file(self, entity_id, values):
        with self.transaction() as db:
            previous = self.get(db, 'works', entity_id)
            sid = text(values.get('source_id'), '来源编号', 80, True)
            source = self.store.source(self.jid, sid)
            self.store.source_path(self.jid, sid)
            link = {'source_id': sid, 'file_sha256': source['file_sha256']}
            if link in previous['files']:
                return {'work': previous}
            record = self.revise(previous, {'files': previous['files'] + [link]}, values.get('version'))
            self.save_body(db, 'works', record)
            return {'work': record}

    def evidence(self, values, entity_id=None):
        from .research_evidence import capture
        with self.transaction() as db:
            wid = text(values.get('work_id'), '题录编号', 80, True)
            work = self.get(db, 'works', wid)
            content = capture(self.store, self.jid, values)
            if not any(f['source_id'] == content['source_id'] and f['file_sha256'] == content['file_sha256'] for f in work['files']):
                raise ValueError('请先把已上传 PDF 关联到该题录。')
            content['work_id'] = wid
            fingerprint = digest(content)
            duplicate = db.execute('SELECT body FROM evidence WHERE jid=? AND fingerprint=?', (self.jid, fingerprint)).fetchone()
            if duplicate and not entity_id:
                return {'evidence': json.loads(duplicate[0]), 'result': 'existing'}
            if duplicate and json.loads(duplicate[0])['id'] != entity_id:
                raise HTTPException(409, '相同证据已有独立记录，请选择已有证据，不合并历史。')
            if entity_id:
                previous = self.get(db, 'evidence', entity_id)
                record = self.revise(previous, content, values.get('version'))
                db.execute('UPDATE evidence SET work_id=?,fingerprint=?,body=? WHERE jid=? AND id=?', (wid, fingerprint, packed(record), self.jid, entity_id))
                for relation in self.rows(db, 'relations'):
                    if relation['evidence_id'] == entity_id:
                        relation['needs_recheck'] = True
                        self.save_body(db, 'relations', relation)
            else:
                record = self.fresh(content)
                db.execute('INSERT INTO evidence VALUES (?,?,?,?,?)', (record['id'], self.jid, wid, fingerprint, packed(record)))
            return {'evidence': record}

    def relation(self, values, entity_id=None):
        roles = {'support', 'qualification', 'counter', 'background'}
        if values.get('role') not in roles:
            raise ValueError('请选择支持、限定条件、反证或背景。')
        reason = text(values.get('reason'), '判断理由', required=True)
        with self.transaction() as db:
            claim = self.get(db, 'claims', text(values.get('claim_id'), '论点编号', 80, True))
            evidence = self.get(db, 'evidence', text(values.get('evidence_id'), '证据编号', 80, True))
            for name, target in (('claim_version', claim), ('evidence_version', evidence)):
                if type(values.get(name)) is not int or values[name] != target['version']:
                    raise HTTPException(409, '论点或证据版本已变化，请查看新内容后重新判断。')
            content = {'claim_id': claim['id'], 'evidence_id': evidence['id'], 'role': values['role'], 'reason': reason,
                       'claim_version': claim['version'], 'evidence_version': evidence['version'], 'needs_recheck': False, 'removed': False}
            row = db.execute('SELECT body FROM relations WHERE jid=? AND claim_id=? AND evidence_id=?', (self.jid, claim['id'], evidence['id'])).fetchone()
            if entity_id:
                previous = self.get(db, 'relations', entity_id)
                if previous['claim_id'] != claim['id'] or previous['evidence_id'] != evidence['id']:
                    raise ValueError('修改关系不能更换目标，请解除后重新关联。')
                record = self.revise(previous, content, values.get('version'))
                self.save_body(db, 'relations', record)
            elif row:
                previous = json.loads(row[0])
                if all(previous.get(k) == v for k, v in content.items()):
                    return {'relation': previous}
                raise HTTPException(409, '此关联已存在，请带当前版本修改。')
            else:
                record = self.fresh(content)
                db.execute('INSERT INTO relations VALUES (?,?,?,?,?)', (record['id'], self.jid, claim['id'], evidence['id'], packed(record)))
            return {'relation': record}

    def unlink(self, entity_id, values):
        with self.transaction() as db:
            previous = self.get(db, 'relations', entity_id)
            record = self.revise(previous, {'removed': True}, values.get('version'))
            self.save_body(db, 'relations', record)
            return {'relation': record}

    def claim(self, values, entity_id=None):
        content = {'text': text(values.get('text'), '论点', required=True)}
        request_id = text(values.get('request_id', ''), '请求编号', 128)
        with self.transaction() as db:
            if not entity_id and request_id:
                candidate_id = digest(['claim', self.jid, request_id])[:32]
                previous = db.execute('SELECT body FROM claims WHERE jid=? AND id=?', (self.jid, candidate_id)).fetchone()
                if previous:
                    record = json.loads(previous[0])
                    if record['creation_digest'] != digest(content):
                        raise HTTPException(409, '此新建请求已保存其他内容，请刷新后编辑已有论点。')
                    return {'claim': record}
            if entity_id:
                record = self.revise(self.get(db, 'claims', entity_id), content, values.get('version'))
                self.save_body(db, 'claims', record)
                for relation in self.rows(db, 'relations'):
                    if relation['claim_id'] == entity_id:
                        relation['needs_recheck'] = True
                        self.save_body(db, 'relations', relation)
            else:
                record = self.fresh(content)
                if request_id:
                    record.update(id=candidate_id, creation_digest=digest(content))
                db.execute('INSERT INTO claims VALUES (?,?,?)', (record['id'], self.jid, packed(record)))
            return {'claim': record}
