"""Freeze the research excerpts a customer explicitly attaches to one order.

Only the selected excerpts, the source identity and the customer's own
judgements are copied. The frozen copy is the only research material an order
may read; later edits inside the research project never change it, and no
other record of the customer is copied along.
"""
from __future__ import annotations

import json

from fastapi import HTTPException

from .research_store import ResearchStore, digest, now

MAX_EXCERPTS = 20
MAX_ID = 80


class OrderResearch:
    def __init__(self, service):
        self.service = service

    def research_for(self, actor, jid):
        """Return the caller's own research project after checking ownership."""
        from workbench import clean_text
        job_id = clean_text(jid, 40)
        if not job_id:
            raise ValueError('请选择本项目的论文任务。')
        store = self.service.store(actor)
        with store.lock:
            store.view(job_id)
            return ResearchStore(store, job_id, actor['display_name'],
                                 self.service.ensure_capacity, self.service.lock)

    def preview(self, research, values):
        """Show exactly what a submission would freeze for the current selection."""
        ids = self._ids(values.get('evidence_ids'))
        items = self._items(research, ids)
        return {'attached': bool(ids), 'job_id': research.jid, 'count': len(items),
                'digest': self._digest(research.jid, items), 'items': items, 'frozen_at': now()}

    def freeze(self, research, values):
        """Freeze the selection into the payload stored on the order."""
        if not isinstance(values, dict):
            raise ValueError('随单研究摘选参数格式无效。')
        if values.get('attached') is not True:
            return None
        ids = self._ids(values.get('evidence_ids'))
        if not ids:
            raise ValueError('请选择至少一条研究摘选，或取消附带研究摘选。')
        items = self._items(research, ids)
        current = self._digest(research.jid, items)
        expected = values.get('digest')
        if expected is None:
            raise ValueError('请先预览所选研究摘选范围，再提交订单。')
        if not isinstance(expected, str) or len(expected) > 80:
            raise ValueError('研究摘选预览凭据无效，请重新预览。')
        if expected != current:
            raise HTTPException(409, '所选研究摘选内容已变化，请重新预览后再提交。')
        return {'attached': True, 'job_id': research.jid, 'count': len(items),
                'digest': current, 'frozen_at': now(), 'items': items}

    @staticmethod
    def _digest(jid, items):
        return digest({'job_id': jid, 'items': items})

    @staticmethod
    def _ids(values):
        if values is None:
            return []
        if not isinstance(values, list) or len(values) > MAX_EXCERPTS:
            raise ValueError(f'研究摘选数量无效，每单最多 {MAX_EXCERPTS} 条。')
        result = []
        for value in values:
            if not isinstance(value, str) or not value.strip() or len(value) > MAX_ID:
                raise ValueError('研究摘选编号格式无效。')
            if value not in result:
                result.append(value)
        return result

    def _items(self, research, ids):
        if not ids:
            return []
        overview = research.overview()
        works = {work['id']: work for work in overview['works']}
        evidence = {record['id']: record for record in overview['evidence']}
        claims = {claim['id']: claim for claim in overview['claims']}
        items = []
        for evidence_id in ids:
            record = evidence.get(evidence_id)
            if record is None:
                raise ValueError('研究摘选不存在或不属于本项目，请重新选择。')
            work = works.get(record['work_id'])
            if work is None:
                raise ValueError('研究摘选对应的题录已不存在，请重新选择。')
            items.append({'evidence_id': record['id'], 'evidence_version': record.get('version'),
                          'work': {'id': work['id'], 'title': work.get('title', ''), 'doi': work.get('doi', ''),
                                   'authors': list(work.get('authors', [])), 'year': work.get('year', ''),
                                   'edition': work.get('edition', '')},
                          'source': {'id': record['source_id'], 'title': record.get('source_title', ''),
                                     'file_sha256': record.get('file_sha256', '')},
                          'text_origin': record.get('text_origin', ''),
                          'excerpt': record.get('excerpt', ''),
                          'segments': [{'pdf_page': segment.get('pdf_page'),
                                        'printed_page': segment.get('printed_page'),
                                        'text': segment.get('text', ''), 'start': segment.get('start'),
                                        'end': segment.get('end'), 'precision': segment.get('precision', '')}
                                       for segment in record.get('segments', [])],
                          'note': record.get('note', ''), 'paraphrase': record.get('paraphrase', ''),
                          'translation': record.get('translation', ''), 'model_summary': record.get('model_summary', ''),
                          'recheck_reasons': list(record.get('recheck_reasons', [])),
                          'opinions': self._opinions(record['id'], overview['relations'], claims)})
        return items

    @staticmethod
    def _opinions(evidence_id, relations, claims):
        opinions = []
        for relation in relations:
            if relation['evidence_id'] != evidence_id or relation.get('removed'):
                continue
            claim = claims.get(relation['claim_id'])
            opinions.append({'relation_id': relation['id'], 'role': relation['role'],
                             'reason': relation.get('reason', ''), 'claim_id': relation['claim_id'],
                             'claim_text': claim['text'] if claim else '',
                             'claim_version': relation.get('claim_version'),
                             'relation_version': relation.get('version')})
        return opinions


def attachment_body(order):
    """Render the frozen attachment of one order for download."""
    research = order.get('research') or {}
    if research.get('attached') is not True:
        raise KeyError('本订单未附带研究摘选。')
    if OrderResearch._digest(research['job_id'], research['items']) != research['digest']:
        raise ValueError('随单研究摘选校验失败，请联系运营者重新提交订单。')
    payload = {'order_id': order['id'], 'job_id': research['job_id'], 'frozen_at': research['frozen_at'],
               'count': research['count'], 'digest': research['digest'], 'items': research['items']}
    return json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8')
