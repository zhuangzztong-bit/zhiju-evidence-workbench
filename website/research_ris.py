"""Offline, bounded RIS framing and a metadata-only adapter for rispy."""

import codecs
import hashlib
import json
import os
import re
import unicodedata

import rispy

__all__ = ['parse_ris']

_TAG = re.compile(r'^([A-Z][A-Z0-9])  -(?: (.*))?$')
_BOUNDARY = re.compile(r'^[ \t]*(TY|ER)(?=$|[ \t:-])')
_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


def _limit(name, default):
    value = os.environ.get(name, str(default)).strip()
    try:
        if not re.fullmatch(r'[0-9]+', value) or int(value) <= 0:
            raise ValueError
        return int(value)
    except ValueError:
        raise ValueError(f'{name} 必须是正整数。') from None


def _decode(raw, encoding):
    if not isinstance(encoding, str) or encoding not in ('auto', 'utf-8', 'gb18030', 'utf-16'):
        raise ValueError('不支持的编码；请选择 auto、utf-8、gb18030 或 utf-16（须有 BOM）。')
    if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        raise ValueError('不支持 UTF-32 编码；请选择支持的编码并重新导出文件。')
    if encoding == 'auto':
        encoding = 'utf-16' if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else 'utf-8'
    if encoding == 'utf-16' and not raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        raise ValueError('utf-16 输入必须包含 BOM；请确认并选择正确的编码。')
    codec = 'utf-8-sig' if encoding == 'utf-8' else encoding
    try:
        return raw.decode(codec, errors='strict'), encoding
    except UnicodeError:
        raise ValueError(f'无法按 {encoding} 严格解码；请确认并选择正确的编码，不会自动猜测其他编码。') from None


def _frames(text):
    """Keep physical line coordinates, including malformed/orphan records."""
    block, errors = [], []
    for number, line in enumerate(text.replace('\r\n', '\n').replace('\r', '\n').split('\n'), 1):
        if not line.strip() and not _CONTROL.search(line):
            continue
        boundary = _BOUNDARY.match(line)
        marker = boundary.group(1) if boundary else None
        if marker == 'TY' and block:
            yield block, errors + [f'第 {number} 行出现嵌套 TY；上一记录缺少 ER 结束标记。']
            block, errors = [], []
        if not block and marker != 'TY':
            errors = [f'第 {number} 行缺少 TY 起始标记。']
        block.append((number, line))
        if marker == 'ER':
            yield block, errors
            block, errors = [], []
    if block:
        yield block, errors + [f'第 {block[-1][0]} 行所在记录缺少 ER 结束标记。']


def _fingerprint(metadata):
    # Canonicalize only for identity. Business field/DOI normalization is upstream.
    def canonical(value):
        if isinstance(value, str):
            return ' '.join(unicodedata.normalize('NFC', value).split())
        if isinstance(value, list):
            return [canonical(item) for item in value]
        return {key: canonical(item) for key, item in value.items()}

    payload = json.dumps(canonical(metadata), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _row(index, block, framing_errors):
    row = {
        'index': index,
        'line_start': block[0][0],
        'line_end': block[-1][0],
        'metadata': None,
        'errors': list(framing_errors),
        'warnings': [],
        'fingerprint': '',
    }
    lines, seen = [], set()
    previous_tag = None
    for number, line in block:
        if _CONTROL.search(line):
            row['errors'].append(f'第 {number} 行格式错误：包含非法控制字符。')
            continue
        match = _TAG.fullmatch(line)
        if not match:
            # Unfold author continuations before rispy can mistake them for another author.
            if line.startswith((' ', '\t')) and previous_tag not in (None, 'TY', 'ER'):
                lines[-1] += ' ' + line.strip()
            else:
                row['errors'].append(f'第 {number} 行格式错误：应为 RIS 标签行或缩进续行。')
            continue
        tag, value = match.group(1), match.group(2) or ''
        if (tag == 'TY' and not value.strip()) or (tag == 'ER' and value.strip()):
            row['errors'].append(f'第 {number} 行 {tag} 标记格式错误。')
        if tag not in rispy.TAG_KEY_MAPPING:
            row['warnings'].append(f'第 {number} 行的 RIS 标签 {tag} 未识别，已忽略。')
        elif tag in seen and tag not in rispy.LIST_TYPE_TAGS:
            row['warnings'].append(f'第 {number} 行的单值标签 {tag} 重复，按 rispy 规则保留首值。')
        seen.add(tag)
        previous_tag = tag
        lines.append(line)
    if row['errors']:
        return row

    try:
        # Semicolons belong to URLs, so disable SDK delimiter splitting.
        records = rispy.loads(
            '\n'.join(lines),
            mapping={**rispy.TAG_KEY_MAPPING, 'A1': 'authors'},
            delimiter_tags_mapping={},
        )
    except Exception:
        # Never echo SDK exceptions: they may contain excluded private fields.
        row['errors'].append('RIS 记录解析失败，请检查该记录的格式。')
        return row
    if len(records) != 1 or not isinstance(records[0], dict):
        row['errors'].append('RIS 记录解析未产生唯一完整记录，请检查 TY/ER 标记。')
        return row
    parsed = records[0]
    metadata = {
        'title': parsed.get('title') or parsed.get('primary_title') or '',
        'authors': parsed.get('authors') or [],
        'year': parsed.get('year') or parsed.get('publication_year') or '',
        'doi': parsed.get('doi') or '',
        'source_id': parsed.get('id') or parsed.get('accession_number') or '',
        'source_name': parsed.get('name_of_database') or '',
        'edition': parsed.get('edition') or '',
        'urls': parsed.get('urls') or [],
    }
    if not metadata['title'].strip():
        row['errors'].append('记录缺少题名（TI 或 T1）。')
        return row
    row['metadata'] = metadata
    row['fingerprint'] = _fingerprint(metadata)
    return row


def parse_ris(raw: bytes, encoding='auto') -> dict:
    if not isinstance(raw, bytes):
        raise TypeError('RIS 输入必须是 bytes 原始字节。')
    max_bytes = _limit('SITE_RIS_MAX_BYTES', 2 * 1024 * 1024)
    max_records = _limit('SITE_RIS_MAX_RECORDS', 500)
    if len(raw) > max_bytes:
        raise ValueError(f'RIS 输入字节数超过限制（{max_bytes} 字节），未返回截断结果。')
    text, actual_encoding = _decode(raw, encoding)
    frames = []
    for frame in _frames(text):
        frames.append(frame)
        if len(frames) > max_records:
            raise ValueError(f'RIS 输入记录数超过限制（{max_records} 条，含错误记录），未返回截断结果。')
    return {
        'encoding': actual_encoding,
        'input_sha256': hashlib.sha256(raw).hexdigest(),
        'rows': [_row(index, block, errors) for index, (block, errors) in enumerate(frames, 1)],
    }
