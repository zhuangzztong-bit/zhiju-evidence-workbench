from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from fastapi import HTTPException
from rapidfuzz import fuzz, process

from .research_store import digest, now, packed, text


FIELDS = ('title', 'authors', 'year', 'doi', 'doi_original', 'edition', 'urls')


def metadata(values):
    if not isinstance(values, dict):
        raise ValueError('题录须为对象。')
    raw_doi = text(values.get('doi', ''), 'DOI', 500)
    doi = re.sub(r'^(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)', '', raw_doi, flags=re.I).strip().lower()
    if doi and (not re.fullmatch(r'10\.\d{4,9}/\S+', doi) or any(ord(c) < 32 or ord(c) == 127 for c in doi)):
        raise ValueError('DOI 格式无效，请保留完整 DOI。')
    authors = values.get('authors', [])
    if not isinstance(authors, list) or len(authors) > 200 or not all(isinstance(a, str) and len(a) <= 500 for a in authors):
        raise ValueError('作者须为最多 200 项的文字列表。')
    year = values.get('year', '')
    if type(year) not in (str, int):
        raise ValueError('年份须为文字或整数。')
    urls = values.get('urls', [])
    if not isinstance(urls, list) or len(urls) > 20 or not all(isinstance(url, str) for url in urls):
        raise ValueError('来源链接须为最多 20 项的文字列表。')
    valid_urls = []
    for url in urls:
        if len(url) > 2000 or re.search(r'[\s\x00-\x1f\x7f\\]', url):
            continue
        try:
            parts = urlsplit(url)
            if parts.scheme not in {'https', 'http'} or not parts.hostname or parts.username or parts.password:
                continue
            if parts.port is not None and not 0 < parts.port < 65536:
                continue
        except ValueError:
            continue
        if url not in valid_urls:
            valid_urls.append(url)
    result = {'title': text(values.get('title'), '题名', 2000, True), 'doi': doi, 'doi_original': raw_doi,
              'authors': [a.strip() for a in authors if a.strip()], 'year': text(str(year), '年份', 40),
              'edition': text(values.get('edition', ''), '版次', 200), 'urls': valid_urls}
    warnings = ['已忽略无效或不安全的来源链接。'] if len(valid_urls) != len(urls) else []
    return result, warnings


def manual_key(record):
    identity = {key: record[key] for key in ('title', 'authors', 'year')}
    if record.get('edition'):
        identity['edition'] = record['edition']
    return 'manual:' + digest(identity)


def conflicts(work, candidate):
    return [{'field': key, 'saved': work.get(key), 'incoming': candidate[key]}
            for key in ('title', 'authors', 'year', 'edition')
            if work.get(key) and candidate[key] and work[key] != candidate[key]]


class ImportPreviews:
    def __init__(self):
        self.lock = threading.RLock()
        self.entries = OrderedDict()
        self.ttl = int(os.environ.get('SITE_IMPORT_PREVIEW_SECONDS', '1800'))
        self.maximum = int(os.environ.get('SITE_IMPORT_PREVIEW_COUNT', '20'))
        if min(self.ttl, self.maximum) < 1:
            raise ValueError('题录预览时效与数量上限须大于零。')

    def clear(self):
        with self.lock:
            self.entries.clear()

    @staticmethod
    def _duplicate(row, works, source):
        meta = row['metadata']
        identities = [work for work in works if set(row['identity_keys']) & set(work.get('import_keys', []))]
        if meta['doi']:
            identities += [work for work in works if work['doi'] == meta['doi']]
        elif source == 'manual':
            identities += [work for work in works if not work['doi'] and manual_key(work) == manual_key(meta)]
        distinct = {work['id']: work for work in identities}
        if len(distinct) > 1 or any(work['doi'] and meta['doi'] and work['doi'] != meta['doi'] for work in identities):
            raise HTTPException(409, '来源标识与 DOI 指向不同题录，请先核对已有题录。')
        return next(iter(distinct.values()), None)

    def manual(self, research, values):
        items = values.get('items')
        maximum = int(os.environ.get('SITE_RIS_MAX_RECORDS', '500'))
        if not isinstance(items, list) or not 1 <= len(items) <= maximum:
            raise ValueError(f'请提供 1 至 {maximum} 条待预览题录。')
        rows = [{'index': index, 'metadata': item, 'errors': [], 'warnings': []} for index, item in enumerate(items, 1)]
        return self.create(research, rows, 'manual', {})

    def ris(self, research, raw, encoding):
        from .research_ris import parse_ris
        parsed = parse_ris(raw, encoding)
        return self.create(research, parsed['rows'], 'ris', {'input_sha256': parsed['input_sha256'], 'encoding': parsed['encoding']})

    def create(self, research, rows, source, context):
        with research.reading() as db:
            works = research.rows(db, 'works')
        titles = {work['id']: work['title'] for work in works}
        prepared = []
        for raw in rows:
            row = {key: deepcopy(raw[key]) for key in ('index', 'line_start', 'line_end', 'errors', 'warnings') if key in raw}
            row.update(candidate_id=str(raw['index']), metadata=None, duplicate=None, batch_duplicates=[], conflicts=[], similar=[])
            if not row['errors']:
                try:
                    normalized, warnings = metadata(raw['metadata'])
                    row['metadata'] = normalized
                    row['warnings'].extend(warnings)
                    origin = raw['metadata']
                    source_id = text(origin.get('source_id', ''), '来源标识', 500)
                    source_name = text(origin.get('source_name', ''), '题录来源', 500)
                    identity = {key: value for key, value in normalized.items() if key != 'doi_original'}
                    fingerprint = digest([source, source_id, source_name, identity])
                    row['import_key'] = source + ':' + fingerprint
                    row['identity_keys'] = [row['import_key']]
                    if source_id:
                        row['identity_keys'].append(source + ':id:' + digest([source_name, source_id]))
                    row['provenance'] = {'source': source, 'source_id': source_id, 'source_name': source_name,
                                         'fingerprint': fingerprint, 'doi_original': normalized['doi_original'],
                                         'metadata': deepcopy(normalized), **context}
                    duplicate = self._duplicate(row, works, source)
                    if duplicate:
                        row['duplicate'] = {'id': duplicate['id'], 'version': duplicate['version'], 'title': duplicate['title']}
                        row['conflicts'] = conflicts(duplicate, normalized)
                    for earlier in prepared:
                        if earlier['errors']:
                            continue
                        prior = earlier['metadata']
                        same_identity = bool(set(row['identity_keys']) & set(earlier['identity_keys']))
                        same_doi = bool(normalized['doi'] and normalized['doi'] == prior['doi'])
                        if same_identity and prior['doi'] and normalized['doi'] and prior['doi'] != normalized['doi']:
                            raise ValueError('同批来源标识对应不同 DOI，请订正后重新预览。')
                        if same_identity or same_doi:
                            row['warnings'].append(f"与本批第 {earlier['index']} 条属于同一题录；同时勾选将归并，保留先入库的非空字段。")
                            row['conflicts'].extend(item for item in conflicts(prior, normalized) if item not in row['conflicts'])
                    for title, score, wid in process.extract(normalized['title'], titles, scorer=fuzz.ratio, score_cutoff=65, limit=3):
                        if not duplicate or wid != duplicate['id']:
                            row['similar'].append({'id': wid, 'title': title, 'score': round(score), 'version': next(w['version'] for w in works if w['id'] == wid)})
                except (ValueError, HTTPException) as exc:
                    row['metadata'] = None
                    row['errors'].append(exc.detail if isinstance(exc, HTTPException) else str(exc))
            prepared.append(row)
        for index, row in enumerate(prepared):
            if row['errors']:
                continue
            for earlier in prepared[:index]:
                if earlier['errors']:
                    continue
                if (set(row['identity_keys']) & set(earlier['identity_keys']) or
                        row['metadata']['doi'] and row['metadata']['doi'] == earlier['metadata']['doi']):
                    for item, other in ((row, earlier), (earlier, row)):
                        item['batch_duplicates'].append({'candidate_id': other['candidate_id'], 'index': other['index'], 'title': other['metadata']['title']})
        preview_id = secrets.token_urlsafe(32)
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=self.ttl)).isoformat()
        public = {'preview_id': preview_id, 'expires_at': expires_at, 'source': source, 'context': context, 'rows': prepared}
        with self.lock:
            expired = [key for key, entry in self.entries.items() if entry['deadline'] <= time.monotonic()]
            for key in expired:
                del self.entries[key]
            while len(self.entries) >= self.maximum:
                self.entries.popitem(last=False)
            self.entries[preview_id] = {'owner': str(research.path), 'jid': research.jid,
                                        'deadline': time.monotonic() + self.ttl, 'preview': deepcopy(public)}
        return public

    def _load(self, research, preview_id):
        preview_id = text(preview_id, '预览编号', 100, True)
        with self.lock:
            entry = self.entries.get(preview_id)
            if entry is None or entry['deadline'] <= time.monotonic():
                raise HTTPException(409, '题录预览已过期或服务已重启，请重新预览；已入库记录不受影响。')
            if entry['owner'] != str(research.path) or entry['jid'] != research.jid:
                raise KeyError('当前项目不存在该题录预览。')
            return deepcopy(entry['preview'])

    def commit(self, research, values):
        preview = self._load(research, values.get('preview_id'))
        selected = values.get('selected')
        if not isinstance(selected, list) or len(selected) > len(preview['rows']):
            raise ValueError('请提交预览中明确勾选的题录。')
        choices = {}
        rows = {row['candidate_id']: row for row in preview['rows']}
        for choice in selected:
            if not isinstance(choice, dict):
                raise ValueError('题录选择须为对象。')
            candidate_id = text(choice.get('candidate_id'), '候选编号', 80, True)
            if candidate_id not in rows or candidate_id in choices or rows[candidate_id]['errors']:
                raise ValueError('候选不存在、重复或包含未解决的格式错误，请重新预览。')
            decision = choice.get('decision')
            if decision not in ('new', 'identity', 'merge'):
                raise ValueError('请明确选择新建、同批身份归并或归并到已有题录。')
            if decision == 'merge':
                text(choice.get('target_work_id'), '归并目标题录', 80, True)
            elif 'target_work_id' in choice or 'target_version' in choice:
                raise ValueError('非归并选择不能携带目标题录。')
            if decision == 'identity' and (not rows[candidate_id]['batch_duplicates'] or rows[candidate_id]['duplicate']):
                raise ValueError('同批身份归并仅适用于预览中尚未入库的重复候选。')
            choices[candidate_id] = choice
        counts = dict(added=0, merged=0, skipped=0, failed=0)
        results = []
        if not choices:
            for row in preview['rows']:
                status = 'failed' if row['errors'] else 'skipped'
                counts[status] += 1
                results.append({'candidate_id': row['candidate_id'], 'status': status, 'reasons': row['errors']})
            return {'counts': counts, 'results': results}
        with research.transaction() as db:
            works = {work['id']: work for work in research.rows(db, 'works')}
            initial_versions = {wid: work['version'] for wid, work in works.items()}
            for row in preview['rows']:
                choice = choices.get(row['candidate_id'])
                status = 'failed' if row['errors'] else 'skipped'
                result = {'candidate_id': row['candidate_id'], 'status': status, 'reasons': row['errors']}
                if choice:
                    previous = self._duplicate(row, works.values(), preview['source'])
                    target_id = choice.get('target_work_id')
                    expected = row['duplicate']
                    if target_id:
                        target_id = text(target_id, '归并目标题录', 80, True)
                        target = research.get(db, 'works', target_id)
                        if previous and previous['id'] != target_id:
                            raise HTTPException(409, '候选已对应其他题录，不能交叉归并。')
                        if row['metadata']['doi'] and target['doi'] and row['metadata']['doi'] != target['doi']:
                            raise ValueError('不同 DOI 不能自动归并，请分别保留题录。')
                        previous = target
                        expected = {'id': target_id, 'version': choice.get('target_version')}
                    if previous and choice['decision'] == 'new' and (row['duplicate'] or row['import_key'] not in previous.get('import_keys', [])):
                        raise HTTPException(409, '非归并选择与相同身份题录冲突，整批未保存；请重新预览并明确归并，或订正来源身份。')
                    if previous and row['import_key'] in previous.get('import_keys', []):
                        result.update(work_id=previous['id'], reasons=['相同来源内容已入库，保留当前人工订正。'])
                    else:
                        if previous and previous['id'] in initial_versions and not expected:
                            raise HTTPException(409, '预览后出现了相同身份的题录，请重新预览后确认归并。')
                        if expected and (type(expected['version']) is not int or initial_versions.get(expected['id']) != expected['version']):
                            raise HTTPException(409, '预览后题录已变化，请重新预览，整批尚未写入。')
                        provenance = {**row['provenance'], 'at': now(), 'adopted_fields': []}
                        if previous:
                            change = {'provenance': previous['provenance'] + [provenance],
                                      'import_keys': sorted(set(previous.get('import_keys', []) + row['identity_keys']))}
                            manual = previous.get('manual_fields', list(FIELDS) if any(p['source'] == 'manual' for p in previous['provenance']) else [])
                            for key in FIELDS:
                                if key not in manual and not previous.get(key) and row['metadata'][key]:
                                    change[key] = row['metadata'][key]
                                    provenance['adopted_fields'].append(key)
                            record = research.revise(previous, change, previous['version'])
                            key = 'doi:' + record['doi'] if record['doi'] else None
                            if key:
                                db.execute('UPDATE works SET dedup=? WHERE jid=? AND id=?', (key, research.jid, record['id']))
                            research.save_body(db, 'works', record)
                            status = 'merged'
                            result['conflicts'] = conflicts(previous, row['metadata'])
                        else:
                            provenance['adopted_fields'] = list(FIELDS)
                            content = {**row['metadata'], 'files': [], 'provenance': [provenance],
                                       'import_keys': row['identity_keys'], 'manual_fields': list(FIELDS) if preview['source'] == 'manual' else []}
                            record = research.fresh(content)
                            key = 'doi:' + record['doi'] if record['doi'] else manual_key(record) if preview['source'] == 'manual' else row['import_key']
                            db.execute('INSERT INTO works VALUES (?,?,?,?)', (record['id'], research.jid, key, packed(record)))
                            status = 'added'
                        works[record['id']] = record
                        result.update(status=status, work_id=record['id'], reasons=[])
                counts[result['status']] += 1
                results.append(result)
        return {'counts': counts, 'results': results}
