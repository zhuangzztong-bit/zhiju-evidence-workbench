from __future__ import annotations

import hashlib
import html
import json
import os
import uuid

from fastapi import HTTPException

from .research_citations import ManuscriptResearch
from .research_evidence import evidence_status
from .research_publications import PublicationResearch
from .research_store import digest, now, text


ROLES = {'support': '支持', 'qualification': '限定条件', 'counter': '反证', 'background': '背景'}


def render_html(snapshot):
    esc = lambda value: html.escape(str(value if value is not None else '待确认'))
    claims = {item['id']: item for item in snapshot['claims']}
    works = {item['id']: item for item in snapshot['works']}
    sections = []
    for location in snapshot['locations']:
        coverage = location['coverage']
        summary = f"已逐项核查 {coverage['checked']}/{coverage['total']}" if coverage['scope_confirmed'] else f"已登记 {coverage['registered']} 项，范围待确认"
        uses = [item for item in snapshot['uses'] if item['location_id'] == location['id']]
        items = []
        for use in uses:
            links = ''.join(f"<li>{esc(claims.get(link['claim_id'], {}).get('text', '未选入本报告的论点'))} · {esc(ROLES.get(link['role']))}：{esc(link['reason'])}</li>" for link in use['claim_links'])
            status = '待重查' if use['needs_recheck'] else '作者已逐项核查' if use['checked'] else '已登记，未核查'
            items.append(f"<article><h4>{esc(works.get(use['work_id'], {}).get('title', '未选入题录'))}</h4><p>{status} · {esc(use['reason'])}</p><ul>{links}</ul><p>操作者 {esc(use['actor'])} · {esc(use['updated_at'])} · 判断 v{use['version']}</p></article>")
        sections.append(f"<section><h3>{esc(location['citation_id'] or location['label'])} · {esc(summary)}</h3><blockquote>{esc(location['sentence'])}</blockquote><p>脚注/登记原文：{esc(location['note_text'])}</p>{''.join(items)}</section>")
    evidence = []
    for item in snapshot['evidence']:
        pages = ''.join(f"<li>PDF 物理页 {segment['pdf_page']} / 印刷页 {esc(segment['printed_page'])} · {'精确区间' if segment['precision'] == 'exact' else '页级定位'}<blockquote>{esc(segment['text'])}</blockquote><small>前文：{esc(segment['context_before'])}<br>后文：{esc(segment['context_after'])}</small></li>" for segment in item['segments'])
        separate = ''.join(f"<p>{label}（非逐字原文）：{esc(item[key])}</p>" for key, label in [('paraphrase', '作者转述'), ('translation', '翻译'), ('model_summary', '模型整理')] if item.get(key))
        warning = '；'.join(item['recheck_reasons'])
        evidence.append(f"<section><h3>{esc(item['source_title'])} · 证据 v{item['version']}</h3><p>{'人工转录，须核对原图' if item['text_origin'] == 'manual_transcription' else '逐字文字层'}</p><ul>{pages}</ul><p>用途备注：{esc(item['note'])}</p>{separate}<p>待重查事项：{esc(warning or '本次材料检查未发现变化')}</p><small>证据 ID {esc(item['id'])}<br>PDF SHA-256 {esc(item['file_sha256'])}</small></section>")
    claim_sections = ''.join(f"<li>{esc(item['text'])} · v{item['version']}</li>" for item in snapshot['claims'])
    action_labels = {'pending': '待复查', 'annotated': '已补注', 'replaced': '已替换依据', 'retained': '保留并说明'}
    update_sections = []
    for update in snapshot['publication_updates']:
        actions = [item for item in snapshot['publication_actions'] if item['update_id'] == update['id']]
        details = ''.join(f"<li>引用分项 {esc(item['use_id'])} · {esc(action_labels[item['status']])}{' · 待重查' if item['needs_recheck'] else ''}<p>{esc(item['reason'] or '尚无作者处理意见')}</p><small>{esc(item['actor'])} · {esc(item['updated_at'])}</small></li>" for item in actions)
        update_sections.append(f"<section><h3>{esc(update['raw_type'])} · {esc(update['title'])}</h3><p>原文 DOI {esc(update['target_doi'])} · 公告 DOI {esc(update['notice_doi'])}</p><p>{esc(update['date'])} · 来源 {esc('；'.join(update['sources']))} · 最近取得 {esc(update['last_seen'])}</p><ul>{details}</ul></section>")
    query_sections = ''.join(f"<p>{esc(item['doi'])} · 查询状态 {esc(item['status'])} · 最近成功 {esc(item['last_success_at'])} · 本次尝试 {esc(item['last_attempt_at'])} · {esc((item.get('error') or {}).get('message', ''))}</p>" for item in snapshot['publication_queries'])
    warning_text = '；'.join(snapshot['warnings'])
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>知据 · 研究证据报告</title>
<style>body{{max-width:1000px;margin:32px auto;padding:0 20px;font:16px/1.7 system-ui,sans-serif;color:#203b35;background:#faf9f5}}h1,h2,h3,h4{{line-height:1.4}}section,article{{border:1px solid #ccd9d3;padding:18px;margin:18px 0;background:white}}blockquote{{border-left:3px solid #28685b;margin:12px 0;padding-left:16px;white-space:pre-wrap}}small,pre{{overflow-wrap:anywhere}}pre{{white-space:pre-wrap}}@media print{{body{{margin:0}}section{{break-inside:avoid}}}}</style>
<body><header><h1>知据 · 研究证据报告</h1><p>{esc(snapshot['project']['title'])} · 第 {snapshot['version']} 版</p><p>快照 {snapshot['snapshot_id']} · {esc(snapshot['generated_at'])}</p><p>稿件 SHA-256：{esc((snapshot['manuscript'] or {}).get('sha256', '未上传 Word'))}</p></header>
<p>原文命中、作者用途判断、正式人工复核和出版状态分别记录。本报告不证明论文真假，也不把无公告视为安全结论。下载内容可离线阅读；完整原页仍须返回网站登录查看。</p>
<p>覆盖口径：按“引用处＋文献”分项；同一文献的多个摘录不增加分母。未确认总数时不宣称覆盖全文。</p><p>材料检查：{esc(warning_text or '本次未发现材料缺失或版本变化')}</p>
<h2>作者论点</h2><ul>{claim_sections}</ul><h2>稿内引用与逐项判断</h2>{''.join(sections) or '<p>尚未登记稿内引用；不代表全文无引文。</p>'}
<h2>可重查的证据选段</h2>{''.join(evidence) or '<p>本次未选入证据。</p>'}<h2>出版公告与分项处理</h2>{query_sections}{''.join(update_sections) or '<p>本次范围没有已保存公告；不代表论文安全或不存在公告。</p>'}<h2>完整结构化记录</h2><p>包含题录、文件版本、历史判断、正式复核来源及出版更新记录；与 JSON 文件使用同一快照。</p><pre>{esc(json.dumps(snapshot, ensure_ascii=False, indent=2))}</pre></body></html>'''.encode('utf-8')


class ResearchReports:
    def __init__(self, research):
        self.r = research

    def _meta(self, row):
        return {'id': row[0], 'version': row[1], 'created_at': row[2], 'json_sha256': row[3], 'html_sha256': row[4]}

    def list(self):
        with self.r.reading() as db:
            if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='reports'").fetchone():
                return {'reports': []}
            rows = db.execute('SELECT id,version,created_at,json_sha256,html_sha256 FROM reports WHERE jid=? ORDER BY version DESC', (self.r.jid,))
            return {'reports': [self._meta(row) for row in rows]}

    def create(self, values):
        request_id = text(values.get('request_id', ''), '报告请求编号', 100)
        report_id = digest([self.r.jid, request_id])[:32] if request_id else uuid.uuid4().hex
        scope_request = {key: values.get(key) for key in ('claim_ids', 'evidence_ids')}
        with self.r.transaction() as db:
            previous = db.execute('SELECT json_body FROM reports WHERE jid=? AND id=?', (self.r.jid, report_id)).fetchone()
            if previous:
                saved = json.loads(previous[0])
                if saved['scope_request'] != scope_request:
                    raise HTTPException(409, '此请求已生成其他范围的报告，请重新选择生成。')
                return {'report': self._meta(db.execute('SELECT id,version,created_at,json_sha256,html_sha256 FROM reports WHERE jid=? AND id=?', (self.r.jid, report_id)).fetchone())}
            data = {table: self.r.rows(db, table) for table in ('claims', 'works', 'evidence', 'relations')}
            for table, key in (('claims', 'claim_ids'), ('evidence', 'evidence_ids')):
                selected = values.get(key)
                if selected is not None:
                    if not isinstance(selected, list) or len(selected) > self.r.max_records or any(not isinstance(item, str) for item in selected):
                        raise ValueError('报告范围须为当前项目记录编号列表。')
                    available = {item['id'] for item in data[table]}
                    if set(selected) - available:
                        raise KeyError('报告范围包含不属于本项目的记录。')
                    data[table] = [item for item in data[table] if item['id'] in selected]
            claim_ids = {item['id'] for item in data['claims']}
            evidence_ids = {item['id'] for item in data['evidence']}
            data['relations'] = [item for item in data['relations'] if item['claim_id'] in claim_ids and item['evidence_id'] in evidence_ids]
            manuscript = ManuscriptResearch(self.r).records(db, strict=False)
            if any(value is not None for value in scope_request.values()):
                for use in manuscript['uses']:
                    for revision in [use, *use.get('history', [])]:
                        revision['claim_links'] = [link for link in revision['claim_links'] if link['claim_id'] in claim_ids]
                        for link in revision['claim_links']:
                            link['evidence_ids'] = [eid for eid in link['evidence_ids'] if eid in evidence_ids]
                            link['evidence_versions'] = {eid: version for eid, version in link['evidence_versions'].items() if eid in evidence_ids}
                            link['evidence_snapshots'] = [item for item in link.get('evidence_snapshots', []) if item['id'] in evidence_ids]
                work_ids = {item['work_id'] for item in data['evidence']}
                manuscript['uses'] = [item for item in manuscript['uses'] if item['claim_links'] or item['work_id'] in work_ids]
                location_ids = {item['location_id'] for item in manuscript['uses']}
                manuscript['locations'] = [item for item in manuscript['locations'] if item['id'] in location_ids]
                manuscript['counts'] = {origin: sum(item['origin'] == origin for item in manuscript['locations']) for origin in ('automatic', 'manual')}
                for location in manuscript['locations']:
                    selected_uses = [item for item in manuscript['uses'] if item['location_id'] == location['id'] and not item.get('removed')]
                    location['coverage']['registered'] = len(selected_uses)
                    location['coverage']['checked'] = sum(item['checked'] and not item['needs_recheck'] for item in selected_uses)
                work_ids.update(item['work_id'] for item in manuscript['uses'])
                data['works'] = [item for item in data['works'] if item['id'] in work_ids]
                for location in manuscript['locations']:
                    location['suggestions'] = [item for item in location['suggestions'] if item['work_id'] in work_ids]
            source_cache = {}
            for evidence in data['evidence']:
                evidence['recheck_reasons'] = evidence_status(self.r.store, self.r.jid, evidence, source_cache)
            invalid = {item['id'] for item in data['evidence'] if item['recheck_reasons']}
            for relation in data['relations']:
                relation['needs_recheck'] = relation['needs_recheck'] or relation['evidence_id'] in invalid
            job = self.r.store.view(self.r.jid)
            for work in data['works']:
                work['recheck_reasons'] = list(dict.fromkeys(reason for file in work['files'] for reason in evidence_status(self.r.store, self.r.jid, {**file, 'segments': []}, source_cache)))
            formal = []
            selected_locations = {item['id']: item for item in manuscript['locations']}
            selected_works = {item['id']: item for item in data['works']}
            selected_pairs = {(selected_locations[use['location_id']]['citation_id'], file['source_id'])
                              for use in manuscript['uses'] for file in selected_works[use['work_id']]['files']}
            for citation in job.get('citations', []):
                if any(value is not None for value in scope_request.values()) and (citation['id'], citation.get('source_id')) not in selected_pairs:
                    continue
                source = next((item for item in job['sources'] if item['id'] == citation.get('source_id')), None)
                invalid_source = False
                if source:
                    invalid_source = bool(evidence_status(self.r.store, self.r.jid, {'source_id': source['id'], 'file_sha256': source['file_sha256'], 'segments': []}, source_cache))
                    if invalid_source or source.get('error'):
                        source['error'] = '来源材料变化或不可用'
                self.r.store._status(citation, source)
                record = {key: citation.get(key) for key in ('id', 'sentence', 'source_id', 'review', 'status', 'issues')}
                record['needs_recheck'] = invalid_source or bool(manuscript['manuscript'] and not manuscript['manuscript']['verified'])
                if record['needs_recheck']:
                    record['status'] = 'pending'
                record['provenance'] = '原引文核验 save_review；保留原理由，按本次材料状态重新标记'
                formal.append(record)
            publication = PublicationResearch(self.r).records(db)
            work_ids = {item['id'] for item in data['works']}
            use_ids = {item['id'] for item in manuscript['uses']}
            for table in ('publication_updates', 'publication_queries'):
                publication[table] = [item for item in publication[table] if item['work_id'] in work_ids]
            publication['publication_actions'] = [item for item in publication['publication_actions']
                                                  if item['work_id'] in work_ids and item['use_id'] in use_ids]
            version = db.execute('SELECT COALESCE(MAX(version),0)+1 FROM reports WHERE jid=?', (self.r.jid,)).fetchone()[0]
            stamp = now()
            snapshot = {**data, **manuscript, **publication, 'snapshot_id': report_id, 'version': version, 'generated_at': stamp,
                        'project': {'id': self.r.jid, 'title': job['title']}, 'scope_request': scope_request,
                        'formal_reviews': formal,
                        'coverage_basis': '引用处＋文献；同源多摘录不增加分母；范围未确认不声称全文覆盖'}
            json_body = json.dumps(snapshot, ensure_ascii=False, indent=2).encode('utf-8')
            html_body = render_html(snapshot)
            limit = int(os.environ.get('SITE_RESEARCH_REPORT_MAX_BYTES', str(20 * 1024 * 1024)))
            if len(json_body) + len(html_body) > limit:
                raise ValueError('所选研究报告超过快照容量上限，请减少所选范围。')
            json_hash, html_hash = hashlib.sha256(json_body).hexdigest(), hashlib.sha256(html_body).hexdigest()
            db.execute('INSERT INTO reports VALUES (?,?,?,?,?,?,?,?)', (report_id, self.r.jid, version, stamp, json_body, html_body, json_hash, html_hash))
            return {'report': self._meta((report_id, version, stamp, json_hash, html_hash))}

    def download(self, report_id, fmt):
        if fmt not in {'html', 'json'}:
            raise KeyError('研究报告格式不存在。')
        with self.r.reading() as db:
            if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='reports'").fetchone():
                raise KeyError('研究报告不存在。')
            row = db.execute(f'SELECT {fmt}_body,{fmt}_sha256,version FROM reports WHERE jid=? AND id=?', (self.r.jid, report_id)).fetchone()
            if not row:
                raise KeyError('研究报告不存在。')
            body, expected, version = row
            if hashlib.sha256(body).hexdigest() != expected:
                raise ValueError('研究报告快照校验失败，请保留该版本并联系运营者恢复备份。')
            return body, 'text/html' if fmt == 'html' else 'application/json', f'research-v{version}.{fmt}'
