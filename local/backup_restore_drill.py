"""知据 v0.6 备份与恢复演练：合成业务数据 → 备份 → 清空 → 恢复 → 逐字段核对。

核对范围：题录库关系（题录/论点/关系）、证据摘录与物理页、固定版本报告的字节与 SHA-256。
全部材料现造，不含真实用户数据、真实论文或密钥。
用法：python local/backup_restore_drill.py
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
import pymupdf

PROSE = ('This synthetic paragraph is written for the backup and restore drill only. '
         'It is not evidence about any real publication.')
OUT = ROOT / 'artifacts' / f'backup-restore-{time.time_ns()}'


def synthetic_pdf() -> bytes:
    with pymupdf.open() as document:
        document.set_metadata({'title': 'SYNTHETIC BACKUP DRILL', 'subject': 'Drill material only; not a publication'})
        page = document.new_page()
        page.insert_text((72, 80), PROSE, fontsize=10)
        return document.tobytes()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir='D:/CodexWork/tmp/zhiju-v06-test') as folder:
        folder = Path(folder)
        data = folder / 'data'
        backup = folder / 'backup'
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        base = f'http://127.0.0.1:{port}'
        client = httpx.Client(base_url=base, headers={'Origin': base}, timeout=30, trust_env=False)
        process = None
        stop = None
        log = (OUT / 'server.log').open('ab')

        def start(index: int) -> int:
            nonlocal process, stop
            stop = folder / f'stop-{index}'
            env = {**os.environ, 'SITE_DATA_DIR': str(data), 'SITE_BASE_URL': base, 'SITE_STOP_FILE': str(stop),
                   'SITE_NOTES_AI_ENABLED': 'false', 'SITE_SUBSCRIPTIONS_ENABLED': 'false',
                   'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8',
                   'TEMP': str(folder), 'TMP': str(folder)}
            process = subprocess.Popen([sys.executable, '-m', 'website.serve', '--host', '127.0.0.1', '--port', str(port)],
                                       cwd=ROOT, env=env, stdout=log, stderr=log)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError('备份演练实例启动失败')
                try:
                    if client.get('/api/health').json().get('ok'):
                        return process.pid
                except (httpx.HTTPError, ValueError):
                    pass
                time.sleep(0.1)
            raise RuntimeError('备份演练实例就绪超时')

        def halt() -> None:
            nonlocal process
            if process is not None and process.poll() is None:
                stop.touch()
                process.wait(timeout=20)
            process = None

        def post(route: str, values: dict):
            response = client.post(route, json=values)
            response.raise_for_status()
            return response.json()

        try:
            first_pid = start(1)
            registration = post('/api/auth/register', {'username': 'backup_drill', 'password': 'Synthetic-Backup-12345',
                                                       'display_name': '备份演练'})
            client.headers['X-CSRF-Token'] = registration['csrf_token']
            jid = post('/api/jobs', {'title': '备份演练任务'})['job']['id']
            route = f'/api/jobs/{jid}/research'
            raw_pdf = synthetic_pdf()
            uploaded = client.post(f'/api/jobs/{jid}/files', params={'kind': 'pdf', 'name': 'drill.pdf'}, content=raw_pdf,
                                   headers={'Content-Type': 'application/octet-stream'})
            uploaded.raise_for_status()
            source = next(s for s in uploaded.json()['job']['sources'] if s['file_sha256'] == hashlib.sha256(raw_pdf).hexdigest())
            work = post(route + '/works', {'title': '演练题录', 'authors': ['演练作者']})['work']
            post(f"{route}/works/{work['id']}/files", {'source_id': source['id'], 'version': work['version']})
            work = next(w for w in client.get(route + '/overview').json()['works'] if w['id'] == work['id'])
            page_text = client.get(f'/api/jobs/{jid}/sources/{source["id"]}/page/1/text').json()['text']
            start_offset = page_text.index(PROSE)
            evidence = post(route + '/evidence', {'work_id': work['id'], 'source_id': source['id'],
                                                  'file_sha256': source['file_sha256'],
                                                  'segments': [{'pdf_page': 1, 'text': PROSE,
                                                                'start': len(page_text[:start_offset].encode('utf-16-le')) // 2,
                                                                'end': len(page_text[:start_offset + len(PROSE)].encode('utf-16-le')) // 2,
                                                                'offset_unit': 'utf16'}]})['evidence']
            claim = post(route + '/claims', {'text': '演练论点：备份与恢复后应当逐字段一致。'})['claim']
            relation = post(route + '/relations', {'claim_id': claim['id'], 'claim_version': claim['version'],
                                                   'evidence_id': evidence['id'], 'evidence_version': evidence['version'],
                                                   'role': 'support', 'reason': '演练关联。'})['relation']
            report = post(route + '/reports', {})['report']
            report_route = f"{route}/reports/{report['id']}"
            originals = {fmt: client.get(report_route + '/' + fmt).content for fmt in ('html', 'json')}
            hashes = {fmt: hashlib.sha256(body).hexdigest() for fmt, body in originals.items()}
            before = client.get(route + '/overview').json()
            before_work = next(w for w in before['works'] if w['id'] == work['id'])
            session_before = client.get('/api/session').json()

            halt()
            backup.mkdir(parents=True, exist_ok=True)
            for item in data.iterdir():
                target = backup / item.name
                if item.is_dir():
                    shutil.copytree(item, target)
                else:
                    shutil.copy2(item, target)
            backup_files = sorted(p.name for p in backup.iterdir())
            for item in data.iterdir():
                shutil.rmtree(item) if item.is_dir() else item.unlink()

            second_pid = start(2)
            assert first_pid != second_pid
            for item in backup.iterdir():
                target = data / item.name
                if item.is_dir():
                    shutil.copytree(item, target)
                else:
                    shutil.copy2(item, target)

            session_after = client.get('/api/session').json()
            assert session_after == session_before, '恢复后会话不一致'
            after = client.get(route + '/overview').json()
            assert after == before, '恢复后题录库关系与证据不一致'
            after_work = next(w for w in after['works'] if w['id'] == work['id'])
            assert after_work['version'] == before_work['version']
            stored = next(e for e in after['evidence'] if e['id'] == evidence['id'])
            assert stored['segments'][0]['pdf_page'] == 1 and stored['segments'][0]['text'] == PROSE
            assert next(r for r in after['relations'] if r['id'] == relation['id'])['evidence_id'] == evidence['id']
            for fmt, body in originals.items():
                restored = client.get(report_route + '/' + fmt).content
                assert restored == body, f'恢复后 {fmt} 报告字节不一致'
                assert hashlib.sha256(restored).hexdigest() == hashes[fmt]
            new_claim = post(route + '/claims', {'text': '恢复后新增的演练论点。'})['claim']
            assert new_claim['version'] == 1
            result = {'status': 'passed', 'first_pid': first_pid, 'second_pid': second_pid,
                      'backup_files': backup_files,
                      'checks': ['停止实例后整目录复制形成一致备份点',
                                 '恢复后旧会话仍然有效',
                                 '题录、论点、关系与证据逐字段一致',
                                 '证据摘录文字与 PDF 物理页保持不变',
                                 '固定版本 HTML/JSON 报告字节与 SHA-256 未变',
                                 '恢复后数据库可继续写入'],
                      'counts': {'works': len(after['works']), 'evidence': len(after['evidence']),
                                 'claims': len(after['claims']), 'relations': len(after['relations'])},
                      'report_sha256': hashes}
            (OUT / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps({'artifact': str(OUT / 'result.json'), **result}, ensure_ascii=False, indent=2))
        finally:
            halt()
            client.close()
            log.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
