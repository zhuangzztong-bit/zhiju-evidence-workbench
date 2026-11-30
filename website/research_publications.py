from __future__ import annotations

from datetime import datetime, timezone
import os
import re
from urllib.parse import quote

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from .research_citations import ManuscriptResearch
from .research_store import digest, now, packed, text


TABLES = ('publication_updates', 'publication_actions', 'publication_queries')
MAX_ITEMS = 1000


def _plain(value, limit=2000):
    return value.strip()[:limit] if isinstance(value, str) else ''


def _doi(value):
    if not isinstance(value, str) or len(value) > 500:
        return ''
    value = re.sub(r'^(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)', '', value.strip(), flags=re.I).strip().lower()
    return value if re.fullmatch(r'10\.\d{4,9}/\S+', value) and not any(ord(c) < 32 or ord(c) == 127 for c in value) else ''


def _instant(value):
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) and len(value) <= 80 else None
        return stamp.astimezone(timezone.utc) if stamp and stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _date(value):
    if isinstance(value, str):
        return _plain(value, 200)
    if not isinstance(value, dict):
        return ''
    if isinstance(value.get('date-time'), str):
        return _plain(value['date-time'], 200)
    parts = value.get('date-parts')
    if isinstance(parts, list) and parts and isinstance(parts[0], list):
        parts = parts[0]
        if 1 <= len(parts) <= 3 and all(type(n) is int and 0 <= n <= 9999 for n in parts):
            return '-'.join(str(n) if i == 0 else f'{n:02d}' for i, n in enumerate(parts))
    return ''


def _version(value, minimum=1):
    if type(value) is not int or value < minimum:
        raise ValueError('请提供有效的整数版本号。')
    return value


def _error(value):
    if value is None:
        return None
    value = value if isinstance(value, dict) else {}
    kind = _plain(value.get('kind'), 40)
    if not re.fullmatch(r'[a-z_]{1,40}', kind):
        kind = 'unavailable'
    retry = _instant(value.get('retry_at'))
    return {'kind': kind, 'message': _plain(value.get('message'), 1000) or '出版公告查询暂不可用，请稍后重试。',
            'retry_at': retry.isoformat() if retry else None}


class PublicationResearch:
    def __init__(self, research):
        self.r = research
        self.ttl = max(0, int(os.environ.get('SITE_PUBLICATION_CACHE_SECONDS', '86400')))

    def _work(self, db, work_id):
        work_id = text(work_id, '题录编号', 80, True)
        work = next((w for w in self.r.rows(db, 'works') if w['id'] == work_id), None)
        if work is None:
            raise KeyError('当前任务中不存在该来源题录。')
        return work

    def _query_id(self, work):
        return digest(['publication_query', self.r.jid, work['id'], work['doi']])[:32]

    def _query(self, db, work):
        return next((q for q in self.r.rows(db, 'publication_queries') if q['id'] == self._query_id(work)), None)

    def _query_view(self, work, query, cached=True):
        query = query or {}
        success = _instant(query.get('last_success_at'))
        snapshot = query.get('snapshot') if isinstance(query.get('snapshot'), dict) else None
        return {**query, 'status': query.get('status', 'not_queried') if work['doi'] else 'no_doi',
                'source': query.get('source') or ('snapshot' if snapshot else 'live'),
                'snapshot': snapshot, 'live_error': _error(query.get('live_error')),
                'last_success_at': query.get('last_success_at'), 'last_attempt_at': query.get('last_attempt_at'),
                'error': query.get('error'), 'retry_at': query.get('retry_at'),
                'cache_stale': bool(success and (datetime.now(timezone.utc) - success).total_seconds() >= self.ttl),
                'cached': bool(cached and query.get('last_attempt_at'))}

    def _updates(self, db):
        works = {w['id']: w for w in self.r.rows(db, 'works')}
        return [dict(u, current=bool(works.get(u['work_id'], {}).get('doi')) and
                     works[u['work_id']]['doi'] == u['target_doi']) for u in self.r.rows(db, 'publication_updates')]

    @staticmethod
    def _action_view(action, update, use):
        reasons = []
        if not update or not update.get('current') or action['update_version'] != update['version']:
            reasons.append('公告或来源 DOI 已变化')
        if not use or use.get('removed') or action['use_version'] != use['version']:
            reasons.append('引用来源分项已变化或解除')
        elif use.get('needs_recheck') or action.get('manuscript_sha256') != use.get('manuscript_sha256'):
            reasons.append('稿件、论点或证据需要重查')
        return dict(action, needs_recheck=bool(reasons), recheck_reasons=reasons)

    def _actions(self, updates, uses, saved):
        notices, links = {u['id']: u for u in updates}, {u['id']: u for u in uses}
        result = {a['id']: self._action_view(a, notices.get(a['update_id']), links.get(a['use_id'])) for a in saved}
        grouped = {}
        for use in uses:
            if not use.get('removed'):
                grouped.setdefault(use['work_id'], []).append(use)
        for update in updates:
            if not update['current']:
                continue
            for use in grouped.get(update['work_id'], []):
                aid = digest(['publication_action', self.r.jid, update['id'], use['id']])[:32]
                if aid not in result:
                    pending = {'id': aid, 'jid': self.r.jid, 'work_id': update['work_id'], 'update_id': update['id'],
                               'use_id': use['id'], 'version': 0, 'update_version': update['version'],
                               'use_version': use['version'], 'manuscript_sha256': use.get('manuscript_sha256'),
                               'status': 'pending', 'reason': '', 'actor': None, 'created_at': None, 'updated_at': None, 'history': []}
                    result[aid] = self._action_view(pending, update, use)
        return list(result.values())

    def records(self, db):
        updates = self._updates(db)
        uses = ManuscriptResearch(self.r).records(db, strict=False)['uses']
        return {'publication_updates': updates,
                'publication_actions': self._actions(updates, uses, self.r.rows(db, 'publication_actions')),
                'publication_queries': self.r.rows(db, 'publication_queries')}

    def view(self, work_id):
        with self.r.reading() as db:
            work = self._work(db, work_id)
            reverse = ManuscriptResearch(self.r).reverse(work['id'])
            updates = [u for u in self._updates(db) if u['work_id'] == work['id']]
            actions = [a for a in self.r.rows(db, 'publication_actions') if a['work_id'] == work['id']]
            return {'work_id': work['id'], 'doi': work['doi'], 'query': self._query_view(work, self._query(db, work)),
                    'updates': updates, 'actions': self._actions(updates, reverse['uses'], actions), **reverse}

    def _prepare(self, work_id, values):
        if not isinstance(values, dict):
            raise ValueError('刷新参数须为对象。')
        version = _version(values.get('work_version'))
        if type(values.get('force', False)) is not bool:
            raise ValueError('force 须为布尔值。')
        with self.r.reading() as db:
            work = self._work(db, work_id)
            if version != work['version']:
                raise HTTPException(409, '题录版本已变化，请刷新后重新查询。')
            query = self._query(db, work) or {}
            stamp = now()
            retry, success = _instant(query.get('retry_at')), _instant(query.get('last_success_at'))
            blocked = bool(retry and retry > _instant(stamp))
            fresh = bool(query.get('status') == 'success' and query.get('complete') is True and success and
                         (_instant(stamp) - success).total_seconds() < self.ttl)
            return work, stamp, bool(work['doi'] and not blocked and (values.get('force', False) or not fresh))

    async def refresh(self, work_id, values):
        work, stamp, perform = await run_in_threadpool(self._prepare, work_id, values)
        if not perform:
            return await run_in_threadpool(self.view, work['id'])
        from .research_external import query_crossref_updates, LookupFailure
        try:
            payload = await query_crossref_updates(work['doi'])
        except LookupFailure as exc:
            payload = {'items': [], 'complete': False, 'total': 0, 'queried_at': now(), 'source': 'live',
                       'error': {'kind': exc.kind, 'message': exc.message, 'retry_at': exc.retry_at}}
        return await run_in_threadpool(self._finish, work, stamp, payload)

    def _notices(self, work, items, provider='Crossref'):
        notices, invalid = {}, len(items) > MAX_ITEMS
        for item in items[:MAX_ITEMS]:
            if not isinstance(item, dict) or not isinstance(item.get('update-to'), list):
                invalid = True
                continue
            notice_doi = _doi(item.get('DOI'))
            if not notice_doi:
                invalid = True
                continue
            entries = item['update-to']
            invalid = invalid or len(entries) > MAX_ITEMS
            title = item.get('title')
            title = title[0] if isinstance(title, list) and title else title
            for entry in entries[:MAX_ITEMS]:
                if not isinstance(entry, dict):
                    invalid = True
                    continue
                if _doi(entry.get('DOI')) != work['doi']:
                    continue
                raw_type = entry.get('type')
                if not isinstance(raw_type, str) or not raw_type.strip() or len(raw_type) > 200:
                    invalid = True
                    continue
                uid = digest(['publication_update', self.r.jid, work['id'], work['doi'], notice_doi, raw_type])[:32]
                sources = sorted({'Crossref', provider, *filter(None, (_plain(item.get('source'), 200), _plain(entry.get('source'), 200)))})
                notice = {'jid': self.r.jid, 'work_id': work['id'], 'target_doi': work['doi'], 'notice_doi': notice_doi,
                          'target_doi_original': _plain(entry['DOI'], 500), 'notice_doi_original': _plain(item['DOI'], 500),
                          'raw_type': raw_type, 'title': _plain(title),
                          'date': _date(entry.get('updated')) or _date(item.get('published')) or _date(item.get('created')),
                          'official_url': 'https://doi.org/' + quote(notice_doi, safe='/'), 'sources': sources}
                if uid in notices:
                    previous = notices[uid]
                    notice['sources'] = sorted(set(previous['sources'] + sources))
                    for key in ('title', 'date'):
                        notice[key] = previous[key] or notice[key]
                notices[uid] = notice
        return notices, invalid

    def _save(self, db, table, record, previous):
        if previous:
            self.r.save_body(db, table, record)
        else:
            db.execute(f'INSERT INTO {table} (id,jid,work_id,body) VALUES (?,?,?,?)',
                       (record['id'], self.r.jid, record['work_id'], packed(record)))

    def _finish(self, work, stamp, payload):
        if not isinstance(payload, dict) or not isinstance(payload.get('items'), list):
            payload = {'items': [], 'error': {'kind': 'unavailable', 'message': '公告服务返回格式无效。'}, 'source': 'live'}
        snapshot = payload.get('snapshot') if isinstance(payload.get('snapshot'), dict) else None
        provider = '本地快照（Crossref 公开响应）' if snapshot else 'Crossref'
        notices, invalid = self._notices(work, payload['items'], provider)
        error = _error(payload.get('error'))
        live_error = _error(payload.get('live_error'))
        total = payload.get('total')
        invalid = invalid or type(total) is not int or not 0 <= total <= 10**12 or type(payload.get('complete')) is not bool
        complete = payload.get('complete') is True and not error and not invalid
        if invalid and not error:
            error = _error({'kind': 'invalid_response', 'message': '部分公告字段无效或超过上限，结果不完整。'})
        if snapshot:
            # A replayed snapshot stands in for a failed online call and is never an online success.
            status, complete = 'snapshot', False
            error = live_error or error
        else:
            status = 'success' if complete else ('partial' if payload['items'] or not error else error['kind'])
        applied = False
        with self.r.transaction() as db:
            current = self.r.get(db, 'works', work['id'])
            if current['version'] != work['version'] or current['doi'] != work['doi']:
                raise HTTPException(409, '查询期间题录 DOI 或版本已变化，旧结果未写入。')
            previous = self._query(db, work)
            latest = _instant((previous or {}).get('last_attempt_at'))
            if latest is None or latest <= _instant(stamp):
                seen = now()
                old_updates = {u['id']: u for u in self.r.rows(db, 'publication_updates')}
                for uid, content in notices.items():
                    old = old_updates.get(uid)
                    if old:
                        content['sources'] = sorted(set(old['sources'] + content['sources']))
                        for key in ('title', 'date'):
                            content[key] = content[key] or old.get(key, '')
                        changed = any(old.get(k) != v for k, v in content.items())
                        record = self.r.revise(old, {**content, 'last_seen': seen}, old['version']) if changed else dict(old, last_seen=seen)
                    else:
                        record = dict(self.r.fresh({**content, 'first_seen': seen, 'last_seen': seen}), id=uid)
                    self._save(db, 'publication_updates', record, old)
                content = {'jid': self.r.jid, 'work_id': work['id'], 'doi': work['doi'], 'status': status,
                           'source': 'snapshot' if snapshot else 'live', 'snapshot': snapshot, 'live_error': live_error,
                           'last_attempt_at': stamp, 'queried_at': (_instant(payload.get('queried_at')) or _instant(seen)).isoformat(),
                           'complete': bool(complete), 'total': total if type(total) is int and 0 <= total <= 10**12 else None,
                           'error': error, 'retry_at': error['retry_at'] if error else None,
                           'last_success_at': (previous or {}).get('last_success_at')}
                if complete:
                    content.update(last_success_at=seen, last_success_total=total, last_success_update_ids=sorted(notices))
                # Query runtime state must retain backoff even when human-history storage is full.
                record = ({**previous, **content, 'version': previous['version'] + 1, 'updated_at': seen, 'actor': self.r.actor}
                          if previous else dict(self.r.fresh(content), id=self._query_id(work)))
                self._save(db, 'publication_queries', record, previous)
                applied = True
        result = self.view(work['id'])
        result['query']['cached'] = not applied
        return result

    def action(self, values):
        if not isinstance(values, dict):
            raise ValueError('公告处理参数须为对象。')
        uid, use_id = (text(values.get(k), k, 80, True) for k in ('update_id', 'use_id'))
        version = _version(values.get('version'), 0)
        status = values.get('status')
        if not isinstance(status, str) or status not in {'pending', 'annotated', 'replaced', 'retained'}:
            raise ValueError('请选择有效的公告处理状态。')
        reason = text(values.get('reason'), '处理理由', required=True)
        with self.r.transaction() as db:
            update, use = self.r.get(db, 'publication_updates', uid), self.r.get(db, 'uses', use_id)
            if update['work_id'] != use['work_id'] or use.get('removed'):
                raise ValueError('公告与引用来源分项不属于同一有效题录。')
            work = self.r.get(db, 'works', update['work_id'])
            if update['target_doi'] != work['doi']:
                raise HTTPException(409, '来源 DOI 已变化，请核对当前公告。')
            for key, target in (('update_version', update), ('use_version', use)):
                if _version(values.get(key)) != target['version']:
                    raise HTTPException(409, '公告或引用来源分项已变化，请刷新后重新判断。')
            content = {'jid': self.r.jid, 'work_id': work['id'], 'update_id': uid, 'use_id': use_id,
                       'update_version': update['version'], 'use_version': use['version'],
                       'manuscript_sha256': use.get('manuscript_sha256'), 'status': status, 'reason': reason}
            aid = digest(['publication_action', self.r.jid, uid, use_id])[:32]
            previous = next((a for a in self.r.rows(db, 'publication_actions') if a['id'] == aid), None)
            if previous:
                if version == 0 and previous['version'] == 1 and all(previous.get(k) == v for k, v in content.items()):
                    record = previous
                else:
                    record = self.r.revise(previous, content, version)
                    self.r.save_body(db, 'publication_actions', record)
            else:
                if version != 0:
                    raise HTTPException(409, '此处理事项尚未保存，请刷新后提交待办版本。')
                record = dict(self.r.fresh(content), id=aid)
                db.execute('INSERT INTO publication_actions (id,jid,work_id,update_id,use_id,body) VALUES (?,?,?,?,?,?)',
                           (aid, self.r.jid, work['id'], uid, use_id, packed(record)))
            derived_use = next((u for u in ManuscriptResearch(self.r).records(db, strict=False)['uses'] if u['id'] == use_id), None)
            return {'action': self._action_view(record, dict(update, current=True), derived_use)}
