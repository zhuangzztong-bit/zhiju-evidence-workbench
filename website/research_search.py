from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
import os
import re
import threading
import time

from starlette.concurrency import run_in_threadpool

from .research_external import LookupFailure
from .research_store import digest, now


def candidate_rows(items):
    rows = []
    for index, item in enumerate(items, 1):
        row = {'index': index, 'metadata': None, 'errors': [], 'warnings': []}
        try:
            source_id = item.get('id')
            if not isinstance(source_id, str) or not re.fullmatch(r'https://openalex\.org/W[0-9]+', source_id):
                raise ValueError
            authorships = item.get('authorships') or []
            if not isinstance(authorships, list) or len(authorships) > 200:
                raise ValueError
            authors = []
            for authorship in authorships:
                author = authorship.get('author')
                name = author.get('display_name')
                if not isinstance(name, str):
                    raise ValueError
                authors.append(name)
            urls = []
            for key in ('primary_location', 'best_oa_location'):
                location = item.get(key)
                if location is not None:
                    if not isinstance(location, dict):
                        raise ValueError
                    url = location.get('landing_page_url')
                    if url is not None:
                        if not isinstance(url, str):
                            raise ValueError
                        if url not in urls:
                            urls.append(url)
            urls.append(source_id)
            row['metadata'] = {'title': item.get('title') or item.get('display_name') or '',
                               'authors': authors, 'year': item.get('publication_year') or '',
                               'doi': item.get('doi') or '', 'source_id': source_id,
                               'source_name': 'OpenAlex', 'urls': urls}
        except (ValueError, AttributeError, TypeError):
            row['errors'].append('OpenAlex 该条题录字段不完整或格式无效，请核对来源。')
        rows.append(row)
    return rows


class ResearchSearch:
    def __init__(self, previews):
        self.previews = previews
        self.entries = OrderedDict()
        self.inflight = set()
        self.lock = threading.RLock()
        self.blocked = None
        self.ttl = int(os.environ.get('SITE_SEARCH_CACHE_SECONDS', '300'))
        self.maximum = int(os.environ.get('SITE_SEARCH_CACHE_COUNT', '100'))
        if min(self.ttl, self.maximum) < 1:
            raise ValueError('检索缓存时效与数量上限须大于零。')

    async def search(self, research, values):
        from .research_openalex import _settings, query_openalex
        query, year = values.get('query'), values.get('year')
        oa, page, force = values.get('open_access', False), values.get('page', 1), values.get('force', False)
        if type(force) is not bool:
            raise ValueError('强制刷新须为布尔值。')
        try:
            query, per_page, _, _ = _settings(query, year, oa, page)
        except LookupFailure as exc:
            if exc.kind == 'invalid_query':
                raise ValueError(exc.message) from None
            return {**await run_in_threadpool(self.previews.create, research, [], 'openalex', {}),
                    'search': {'status': exc.kind, 'error': exc.message, 'retry_at': exc.retry_at,
                               'last_success_at': None, 'last_attempt_at': None, 'cached': False,
                               'cache_stale': False, 'total': None, 'has_more': False, 'page': page}}
        context = {'query': query, 'year': year, 'open_access': oa, 'page': page, 'per_page': per_page}
        key = (str(research.path), research.jid, digest(context))
        error = None
        with self.lock:
            entry = deepcopy(self.entries.get(key, {}))
            successful = entry.get('success')
            fresh = successful is not None and entry['deadline'] > time.monotonic()
            if key in self.inflight:
                error = LookupFailure('busy', '相同检索正在进行，请等待完成后再试。')
            elif self.blocked and datetime.fromisoformat(self.blocked.retry_at) > datetime.now(timezone.utc):
                error = self.blocked
            elif not (fresh and not force):
                self.inflight.add(key)
            request = key in self.inflight and error is None
        cached = True
        if request:
            cached = False
            entry['last_attempt_at'] = now()
            try:
                result = await query_openalex(query, year=year, open_access=oa, page=page)
                rows = await run_in_threadpool(candidate_rows, result['items'])
                entry.update(success={**context, 'total': result['total'], 'has_more': result['has_more'],
                                      'queried_at': result['queried_at'], 'rows': rows},
                             last_success_at=now(), deadline=time.monotonic() + self.ttl, error=None)
            except LookupFailure as exc:
                error = exc
                entry['error'] = {'kind': exc.kind, 'message': exc.message, 'retry_at': exc.retry_at}
                if exc.retry_at:
                    with self.lock:
                        if self.blocked is None or exc.retry_at > self.blocked.retry_at:
                            self.blocked = exc
            finally:
                with self.lock:
                    self.inflight.discard(key)
            with self.lock:
                self.entries[key] = deepcopy(entry)
                self.entries.move_to_end(key)
                while len(self.entries) > self.maximum:
                    self.entries.popitem(last=False)
        successful = entry.get('success')
        last_error = ({'kind': error.kind, 'message': error.message, 'retry_at': error.retry_at}
                      if error else entry.get('error'))
        state = {**context, 'status': last_error['kind'] if last_error else 'success',
                 'error': last_error['message'] if last_error else None,
                 'retry_at': last_error['retry_at'] if last_error else None,
                 'last_attempt_at': entry.get('last_attempt_at'), 'last_success_at': entry.get('last_success_at'),
                 'queried_at': successful['queried_at'] if successful else None,
                 'total': successful['total'] if successful else None,
                 'has_more': successful['has_more'] if successful else False,
                 'cached': successful is not None and (cached or last_error is not None),
                 'cache_stale': successful is not None and entry['deadline'] <= time.monotonic()}
        provenance = {**context, 'queried_at': state['queried_at']}
        preview = await run_in_threadpool(self.previews.create, research, successful['rows'] if successful else [], 'openalex', provenance)
        return {**preview, 'search': state}
