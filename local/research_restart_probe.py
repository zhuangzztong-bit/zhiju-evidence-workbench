import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from test_research_retention import COMMON_PROSE, UNICODE_LINE, synthetic_pdf, synthetic_unicode_pdf, utf16_length


def main():
    output = ROOT / 'artifacts' / f'research-restart-{time.time_ns()}'
    output.mkdir()
    with tempfile.TemporaryDirectory(dir='D:/CodexWork/tmp/zhiju-v06-test') as folder:
        folder = Path(folder)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        base = f'http://127.0.0.1:{port}'
        client = httpx.Client(base_url=base, headers={'Origin': base}, timeout=20, trust_env=False)
        process = None
        stop = None
        log = (output / 'server.log').open('ab')

        def start(index):
            nonlocal process, stop
            stop = folder / f'stop-{index}'
            env = {**os.environ, 'SITE_DATA_DIR': str(folder / 'data'), 'SITE_BASE_URL': base,
                   'SITE_STOP_FILE': str(stop), 'SITE_NOTES_AI_ENABLED': 'false',
                   'SITE_SUBSCRIPTIONS_ENABLED': 'false', 'PYTHONDONTWRITEBYTECODE': '1',
                   'PYTHONIOENCODING': 'utf-8', 'TEMP': str(folder), 'TMP': str(folder)}
            process = subprocess.Popen([sys.executable, '-m', 'website.serve', '--host', '127.0.0.1', '--port', str(port)], cwd=ROOT, env=env, stdout=log, stderr=log)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError('Independent restart probe server exited')
                try:
                    if client.get('/api/health').json().get('ok'):
                        return process.pid
                except (httpx.HTTPError, ValueError):
                    pass
                time.sleep(0.1)
            raise RuntimeError('Independent restart probe readiness timed out')

        def halt():
            if process is not None and process.poll() is None:
                stop.touch()
                process.wait(timeout=15)

        def post(route, values):
            response = client.post(route, json=values)
            response.raise_for_status()
            return response.json()

        try:
            first_pid = start(1)
            registration = post('/api/auth/register', {'username': 'restart_probe', 'password': 'Synthetic-Restart-12345', 'display_name': '合成重启验证'})
            client.headers['X-CSRF-Token'] = registration['csrf_token']
            jid = post('/api/jobs', {'title': '合成重启与固定快照'})['job']['id']
            route = f'/api/jobs/{jid}/research'
            items = [{'title': '重启后保留的题录', 'authors': ['演示作者'], 'edition': '第二版'}]
            preview = post(route + '/imports/manual/preview', {'items': items})
            selection = {'preview_id': preview['preview_id'], 'selected': [{'candidate_id': '1', 'decision': 'new'}]}
            assert post(route + '/imports/commit', selection)['counts']['added'] == 1
            claim = post(route + '/claims', {'text': '合成研究论点，用于检查进程重启后的固定报告。'})['claim']
            samples = [
                ('ALPHA', synthetic_pdf('ALPHA', [COMMON_PROSE]), [(1, COMMON_PROSE)]),
                ('BRAVO', synthetic_pdf('BRAVO', [COMMON_PROSE]), [(1, COMMON_PROSE)]),
                ('REPEATED', synthetic_pdf('REPEATED', [COMMON_PROSE + '\n' + COMMON_PROSE]), [(1, COMMON_PROSE)]),
                ('CHINESE', synthetic_unicode_pdf(), [(1, UNICODE_LINE)]),
                ('ADJACENT', synthetic_pdf('ADJACENT', [COMMON_PROSE + '\nA hyphen-\nated synthetic sentence', 'continues on the next page.\n' + COMMON_PROSE]),
                 [(1, 'A hyphen-\nated synthetic sentence'), (2, 'continues on the next page.')]),
            ]
            source_ids, originals_text = [], {}
            for index, (label, raw_pdf, excerpts) in enumerate(samples):
                uploaded = client.post(f'/api/jobs/{jid}/files', params={'kind': 'pdf', 'name': f'synthetic-{label}.pdf'},
                                       content=raw_pdf, headers={'Content-Type': 'application/octet-stream'})
                uploaded.raise_for_status()
                source = next(s for s in uploaded.json()['job']['sources'] if s['file_sha256'] == hashlib.sha256(raw_pdf).hexdigest())
                source_ids.append(source['id'])
                work = (client.get(route + '/overview').json()['works'][0] if index == 0 else
                        post(route + '/works', {'title': '合成来源 ' + label})['work'])
                post(route + '/works/' + work['id'] + '/files', {'source_id': source['id'], 'version': work['version']})
                segments = []
                for page, excerpt in excerpts:
                    page_route = f'/api/jobs/{jid}/sources/{source["id"]}/page/{page}/text'
                    response = client.get(page_route)
                    response.raise_for_status()
                    raw = response.json()['text']
                    originals_text[page_route] = raw
                    offset = raw.rindex(excerpt)
                    if label == 'REPEATED':
                        assert raw.count(excerpt) == 2 and offset != raw.index(excerpt)
                    segments.append({'pdf_page': page, 'text': excerpt, 'start': utf16_length(raw[:offset]),
                                     'end': utf16_length(raw[:offset + len(excerpt)]), 'offset_unit': 'utf16'})
                evidence = post(route + '/evidence', {'work_id': work['id'], 'source_id': source['id'],
                                                     'file_sha256': source['file_sha256'], 'segments': segments})['evidence']
                post(route + '/relations', {'claim_id': claim['id'], 'claim_version': claim['version'],
                                           'evidence_id': evidence['id'], 'evidence_version': evidence['version'],
                                           'role': 'background', 'reason': '仅验证合成材料的版本和原页保留。'})

            def notes_ready():
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    notes = client.get(f'/api/jobs/{jid}').json()['job']['source_notes']
                    if all(notes.get(sid, {}).get('status') not in {'queued', 'running'} for sid in source_ids):
                        assert all(notes[sid]['status'] == 'ready' and notes[sid]['model_api_calls'] == 0 for sid in source_ids), {sid: {'status': notes[sid]['status'], 'limitations': notes[sid].get('limitations'), 'scope': notes[sid].get('scope')} for sid in source_ids}
                        return notes
                    time.sleep(0.05)
                raise RuntimeError('Synthetic offline notes did not finish')

            initial_notes = notes_ready()
            assert all(initial_notes[sid]['evidence'][0]['id'] == 'E1' for sid in source_ids[:2])
            evidence_before_notes = client.get(route + '/overview').json()
            for sid in source_ids:
                post(f'/api/jobs/{jid}/reading-notes', {'source_id': sid, 'force': True})
            recomputed_notes = notes_ready()
            assert all(recomputed_notes[sid]['request_id'] != initial_notes[sid]['request_id'] for sid in source_ids)
            assert client.get(route + '/overview').json() == evidence_before_notes
            report = post(route + '/reports', {})['report']
            report_route = route + '/reports/' + report['id']
            originals = {fmt: client.get(report_route + '/' + fmt).content for fmt in ('json', 'html')}
            before = client.get(route + '/overview').json()
            halt()
            second_pid = start(2)
            assert first_pid != second_pid
            expired = client.post(route + '/imports/commit', json=selection)
            assert expired.status_code == 409, expired.text
            after = client.get(route + '/overview').json()
            assert before == after
            assert client.get(f'/api/jobs/{jid}').json()['job']['source_notes'] == recomputed_notes
            for page_route, raw in originals_text.items():
                response = client.get(page_route)
                response.raise_for_status()
                assert response.json()['text'] == raw
            assert len(after['evidence']) == 5 and len(after['relations']) == 5
            assert all(not item['recheck_reasons'] for item in after['evidence'])
            renewed = post(route + '/imports/manual/preview', {'items': items})
            target = renewed['rows'][0]['duplicate']
            repeated = post(route + '/imports/commit', {'preview_id': renewed['preview_id'], 'selected': [{'candidate_id': '1', 'decision': 'merge', 'target_work_id': target['id'], 'target_version': target['version']}]})
            assert repeated['counts']['skipped'] == 1 and repeated['counts']['added'] == 0
            assert client.get(route + '/overview').json() == before
            hashes = {}
            for fmt, body in originals.items():
                response = client.get(report_route + '/' + fmt)
                response.raise_for_status()
                assert response.content == body
                hashes[fmt] = hashlib.sha256(body).hexdigest()
            result = {'status': 'passed', 'first_pid': first_pid, 'second_pid': second_pid,
                      'checks': ['独立服务进程停止后重启', '旧预览令牌失效且既有题录和论点不丢失',
                                 '重新预览并重发不增题录版本', 'HTML/JSON固定报告原字节与哈希不变',
                                 '双PDF局部E1、同页第二次命中、非BMP汉字和跨页断行的五条证据保留',
                                 '真实笔记重算后再重启，五条关系与每个所选原页均保持'],
                      'evidence_count': len(after['evidence']), 'report_hashes': hashes}
            (output / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps({'artifact': str(output / 'result.json'), **result}, ensure_ascii=False, indent=2))
        finally:
            halt()
            client.close()
            log.close()


if __name__ == '__main__':
    main()
