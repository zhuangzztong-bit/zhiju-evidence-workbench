from __future__ import annotations

import re
import pymupdf

from .research_store import text


def codepoint_offset(raw, offset, unit):
    if type(offset) is not int or offset < 0:
        raise ValueError('文字区间必须为非负整数。')
    if unit == 'unicode_codepoint':
        if offset > len(raw):
            raise ValueError('文字区间超出原页。')
        return offset
    if unit != 'utf16':
        raise ValueError('偏移单位须为 utf16 或 unicode_codepoint。')
    encoded = raw.encode('utf-16-le')
    if offset * 2 > len(encoded):
        raise ValueError('文字区间超出原页。')
    try:
        return len(encoded[:offset * 2].decode('utf-16-le'))
    except UnicodeDecodeError as exc:
        raise ValueError('文字区间切断了完整字符，请重新选择。') from exc


def locate_candidates(store, jid, values):
    sid = text(values.get('source_id'), '来源编号', 80, True)
    excerpt = text(values.get('excerpt'), '逐字原文', 12000, True)
    page_number = values.get('pdf_page')
    with store.lock, pymupdf.open(store.source_path(jid, sid)) as pdf:
        if type(page_number) is not int or not 1 <= page_number <= len(pdf):
            raise ValueError('请选择一个有效的 PDF 物理页。')
        raw = pdf[page_number - 1].get_text('text', sort=True)
        candidates = []
        offset = 0
        while len(candidates) < 40:
            start = raw.find(excerpt, offset)
            if start < 0:
                break
            end = start + len(excerpt)
            candidates.append({'pdf_page': page_number, 'start': start, 'end': end, 'text': excerpt,
                               'offset_unit': 'unicode_codepoint', 'context_before': raw[max(0, start - 100):start], 'context_after': raw[end:end + 100]})
            offset = start + 1
        return {'candidates': candidates, 'page_text': raw, 'has_text': bool(raw.strip())}


def capture(store, jid, values):
    sid = text(values.get('source_id'), '来源编号', 80, True)
    origin = values.get('text_origin', 'verbatim')
    if origin not in {'verbatim', 'manual_transcription'}:
        raise ValueError('证据原文仅可选择逐字文字层或明确标注的人工转录。')
    selections = values.get('segments')
    if not isinstance(selections, list) or not 1 <= len(selections) <= 2:
        raise ValueError('请选择一页或相邻两页的原文区间。')
    with store.lock:
        source = store.source(jid, sid)
        mapping = source.get('page_mapping') or {}
        expected_hash = values.get('file_sha256')
        if expected_hash is not None and expected_hash != source['file_sha256']:
            raise ValueError('文件版本已变化，请回到原页重新选择。')
        with pymupdf.open(store.source_path(jid, sid)) as pdf:
            segments = []
            for selected in selections:
                if not isinstance(selected, dict):
                    raise ValueError('原文区间格式错误。')
                number = selected.get('pdf_page')
                if type(number) is not int or not 1 <= number <= len(pdf):
                    raise ValueError('PDF 物理页超出范围。')
                if segments and number != segments[-1]['pdf_page'] + 1:
                    raise ValueError('跨页证据必须按相邻物理页顺序选择。')
                raw = pdf[number - 1].get_text('text', sort=True)
                selected_text = selected.get('text')
                if not isinstance(selected_text, str) or not selected_text.strip() or len(selected_text) > 12000:
                    raise ValueError('请选择非空原文，每页最多 12000 字。')
                start, end, precision = None, None, 'page'
                before, after = '', ''
                if origin == 'verbatim':
                    if 'start' in selected and 'end' in selected:
                        start = codepoint_offset(raw, selected['start'], selected.get('offset_unit', 'utf16'))
                        end = codepoint_offset(raw, selected['end'], selected.get('offset_unit', 'utf16'))
                        if start >= end or raw[start:end] != selected_text:
                            raise ValueError('所选文字与原页区间不一致，请重新选择。')
                        precision = 'exact'
                        before, after = raw[max(0, start - 100):start], raw[end:end + 100]
                    else:
                        pattern = r'\s+'.join(re.escape(p) for p in selected_text.split())
                        matches = list(re.finditer(pattern, raw))
                        if len(matches) != 1:
                            raise ValueError('原文未唯一命中，请预览页码和上下文后选择具体区间。')
                        match = matches[0]
                        selected_text = match.group()
                        before, after = raw[max(0, match.start() - 100):match.start()], raw[match.end():match.end() + 100]
                printed = mapping.get('labels', {}).get(str(number)) if mapping.get('confirmed') else None
                segments.append({'pdf_page': number, 'printed_page': printed, 'text': selected_text,
                                 'start': start, 'end': end, 'offset_unit': 'unicode_codepoint', 'range_rule': '[start,end)',
                                 'precision': precision, 'context_before': before, 'context_after': after})
        return {'source_id': sid, 'file_sha256': source['file_sha256'], 'source_title': source['title'],
                'excerpt': '\n'.join(s['text'] for s in segments), 'segments': segments, 'text_origin': origin,
                'page_mapping': mapping, 'note': text(values.get('note', ''), '用途备注'),
                'paraphrase': text(values.get('paraphrase', ''), '作者转述'),
                'translation': text(values.get('translation', ''), '翻译'),
                'model_summary': text(values.get('model_summary', ''), '模型整理')}


def evidence_status(store, jid, evidence, source_cache=None):
    source_cache = {} if source_cache is None else source_cache
    sid = evidence['source_id']
    if sid not in source_cache:
        try:
            source_cache[sid] = store.source(jid, sid)
            store.source_path(jid, sid)
        except (KeyError, ValueError, OSError):
            source_cache[sid] = None
    source = source_cache[sid]
    if source is None:
        return ['来源文件缺失或哈希变化']
    reasons = []
    if source['file_sha256'] != evidence['file_sha256']:
        reasons.append('来源文件版本变化')
    mapping = source.get('page_mapping') or {}
    for segment in evidence['segments']:
        current = mapping.get('labels', {}).get(str(segment['pdf_page'])) if mapping.get('confirmed') else None
        if current != segment['printed_page']:
            reasons.append(f"物理页 {segment['pdf_page']} 的印刷页映射变化")
    return reasons
