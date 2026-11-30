"""知据 v0.6 离线演示：不联网、不调用模型，跑通「摘录 → 论点 → 关系 → 稿内分项 → 固定报告」。

演示材料全部现造（合成 PDF 与合成 Word），不含任何真实论文、真实用户材料或密钥。
用法：python local/offline_demo.py [--out artifacts/offline-demo]
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
import pymupdf

from website.app import create_app

BASE_URL = 'http://testserver'
PROSE = ('This synthetic passage is authored for the offline demonstration only. '
         'It is not evidence about any real publication and names no real source.')
SECOND_PAGE = ('A second synthetic paragraph keeps the demonstration multi-page so that '
               'the original-page return path can be checked on a physical page number.')


def synthetic_pdf() -> bytes:
    with pymupdf.open() as document:
        document.set_metadata({'title': 'SYNTHETIC OFFLINE DEMO', 'subject': 'Demo material only; not a publication'})
        page = document.new_page()
        page.insert_text((72, 40), 'SYNTHETIC OFFLINE DEMO - NOT A PUBLICATION', fontsize=10)
        page.insert_text((72, 80), PROSE, fontsize=10)
        second = document.new_page()
        second.insert_text((72, 80), SECOND_PAGE, fontsize=10)
        return document.tobytes()


def synthetic_docx() -> bytes | None:
    """Build a Word file with one footnote so the manuscript anchoring can be shown."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from make_materials import build_docx
    except Exception:
        return None
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'demo.docx'
        citations = [('footnote', 1, f'档案记载显示，“{PROSE.split()[1]} {PROSE.split()[2]}”',
                       'John Smith. A Synthetic Source. London: Example Press, 2026: 12.')]
        build_docx(path, citations, title='离线演示稿（合成材料）')
        return path.read_bytes()


async def main() -> int:
    parser = argparse.ArgumentParser(description='知据 v0.6 离线演示')
    parser.add_argument('--out', type=Path, default=ROOT / 'artifacts' / 'offline-demo')
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault('SITE_NOTES_AI_ENABLED', 'false')
    os.environ.setdefault('SITE_SUBSCRIPTIONS_ENABLED', 'false')
    checks: list[dict] = []

    def record(name: str, detail: str) -> None:
        checks.append({'name': name, 'status': 'passed', 'detail': detail})
        print(f'PASS {name}：{detail}')

    with tempfile.TemporaryDirectory(dir=os.environ.get('TEMP', None) or None) as folder:
        app = create_app(data_dir=folder, base_url=BASE_URL)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL,
                                     headers={'Origin': BASE_URL}, timeout=60) as client:
            async def call(method, url, expected=200, **kwargs):
                response = await client.request(method, url, **kwargs)
                if response.status_code != expected:
                    raise RuntimeError(f'{method} {url} -> {response.status_code} {response.text[:300]}')
                return response

            registration = await call('POST', '/api/auth/register', 201,
                                      json={'username': 'offline_demo', 'password': 'Synthetic-Demo-12345',
                                            'display_name': '离线演示'})
            client.headers['X-CSRF-Token'] = registration.json()['csrf_token']
            job = (await call('POST', '/api/jobs', 201, json={'title': '离线演示：证据→论点→稿内分项→固定报告'})).json()['job']
            jid = job['id']
            raw_pdf = synthetic_pdf()
            await call('POST', f'/api/jobs/{jid}/files?kind=pdf&name=demo-source.pdf', content=raw_pdf,
                       headers={'Content-Type': 'application/octet-stream'})
            docx = synthetic_docx()
            if docx:
                await call('POST', f'/api/jobs/{jid}/files?kind=docx&name=demo-thesis.docx', content=docx,
                           headers={'Content-Type': 'application/octet-stream'})
            await call('POST', f'/api/jobs/{jid}/run', 202, json={})
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                current = (await call('GET', f'/api/jobs/{jid}')).json()['job']
                notes = current.get('source_notes') or {}
                if current['status'] != 'running' and not any(n.get('status') in ('queued', 'running') for n in notes.values()):
                    break
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError('离线处理超时')
            record('离线处理完成', f"任务状态 {current['status']}，未调用任何模型")

            route = f'/api/jobs/{jid}/research'
            source = next(s for s in current['sources'] if s['file_sha256'] == hashlib.sha256(raw_pdf).hexdigest())
            work = (await call('POST', route + '/works', json={'title': '合成来源文献（演示）', 'authors': ['演示作者'],
                                                               'edition': '第一版'})).json()['work']
            await call('POST', f"{route}/works/{work['id']}/files", json={'source_id': source['id'], 'version': work['version']})
            work = next(w for w in (await call('GET', route + '/overview')).json()['works'] if w['id'] == work['id'])
            page_route = f'/api/jobs/{jid}/sources/{source["id"]}/page/1/text'
            page_text = (await call('GET', page_route)).json()['text']
            excerpt = PROSE.split('.')[0] + '.'
            start = page_text.index(excerpt)
            segments = [{'pdf_page': 1, 'text': excerpt, 'start': len(page_text[:start].encode('utf-16-le')) // 2,
                         'end': len(page_text[:start + len(excerpt)].encode('utf-16-le')) // 2, 'offset_unit': 'utf16'}]
            evidence = (await call('POST', route + '/evidence', json={'work_id': work['id'], 'source_id': source['id'],
                                                                        'file_sha256': source['file_sha256'], 'segments': segments})).json()['evidence']
            record('离线摘录入库', f"证据 {evidence['id']} 位于 PDF 物理第 {segments[0]['pdf_page']} 页")

            claim = (await call('POST', route + '/claims', json={'text': '合成论点：离线演示用固定断言。'})).json()['claim']
            relation = (await call('POST', route + '/relations', json={'claim_id': claim['id'], 'claim_version': claim['version'],
                                                                         'evidence_id': evidence['id'], 'evidence_version': evidence['version'],
                                                                         'role': 'support', 'reason': '该摘录直接支持此合成论点。'})).json()['relation']
            overview = (await call('GET', route + '/overview')).json()
            linked = next(r for r in overview['relations'] if r['id'] == relation['id'])
            stored = next(e for e in overview['evidence'] if e['id'] == linked['evidence_id'])
            page = stored['segments'][0]['pdf_page']
            assert linked['evidence_id'] == evidence['id'] and page == 1, (linked, stored)
            assert not stored['recheck_reasons'], stored['recheck_reasons']
            record('论点与证据关联', f"关系 {relation['id']} 保留物理页 {page} 与摘录文字")

            if docx:
                locations = (await call('GET', route + '/locations')).json()
                if locations['locations']:
                    location = locations['locations'][0]
                    await call('POST', f"{route}/locations/{location['id']}/scope", json={'version': location['version'], 'total': 2})
                    use = (await call('POST', route + '/uses', json={'location_id': location['id'], 'work_id': work['id'],
                                                                       'work_version': work['version'], 'checked': True,
                                                                       'reason': '合成稿件中该脚注登记了这一来源。',
                                                                       'claim_links': [{'claim_id': claim['id'], 'claim_version': claim['version'],
                                                                                        'role': 'support', 'reason': '合成关联。',
                                                                                        'evidence_ids': [evidence['id']],
                                                                                        'evidence_versions': {evidence['id']: evidence['version']}}]})).json()['use']
                    view = (await call('GET', route + '/locations')).json()
                    coverage = next(x['coverage'] for x in view['locations'] if x['id'] == location['id'])
                    assert coverage['registered'] == 1 and coverage['total'] == 2, coverage
                    record('稿内引用分项覆盖', f"分项 {use['id']} 计入覆盖，覆盖口径 {coverage['checked']}/{coverage['total']}")

            report = (await call('POST', route + '/reports', json={})).json()['report']
            hashes = {}
            for fmt in ('html', 'json'):
                body = (await call('GET', f"{route}/reports/{report['id']}/{fmt}")).content
                (args.out / f'report.{fmt}').write_bytes(body)
                hashes[fmt] = hashlib.sha256(body).hexdigest()
            again = {fmt: hashlib.sha256((await call('GET', f"{route}/reports/{report['id']}/{fmt}")).content).hexdigest()
                     for fmt in ('html', 'json')}
            assert again == hashes, '固定报告重复读取字节不一致'
            record('固定版本报告', f"快照 {report['id']} · HTML {hashes['html'][:16]}… · JSON {hashes['json'][:16]}…")

            summary = {'demo': '知据 v0.6 离线演示', 'network': '未联网', 'model': '未调用模型',
                       'materials': '现造合成 PDF 与合成 Word', 'job_id': jid, 'report_id': report['id'],
                       'report_sha256': hashes, 'checks': checks}
            (args.out / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'产物目录：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
