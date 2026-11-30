"""Independent unpack verification: start the unpacked copy and probe it.

Usage: python local/verify_unpack.py [unpacked_root]
The unpacked root defaults to the parent of this script's directory.
"""
import http.cookiejar
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
PY = ROOT / '.venv' / 'Scripts' / 'python.exe'
DATA = ROOT / 'runtime' / 'website'
TAB = '论点与证据'


def free_port(preferred):
    for candidate in range(preferred, preferred + 20):
        with socket.socket() as probe:
            try:
                probe.bind(('127.0.0.1', candidate))
                return candidate
            except OSError:
                continue
    raise RuntimeError('no free loopback port')


def main():
    port = free_port(8899)
    base = f'http://127.0.0.1:{port}'
    stop_file = ROOT / 'verify.stop'
    stop_file.unlink(missing_ok=True)  # a leftover stop file makes the server exit at once
    env = {**os.environ, 'SITE_BASE_URL': base, 'SITE_DATA_DIR': str(DATA),
           'SITE_STOP_FILE': str(stop_file), 'SITE_CROSSREF_SNAPSHOT_DIR': str(ROOT / 'snapshots' / 'crossref'),
           'SITE_NOTES_AI_ENABLED': 'false', 'SITE_SUBSCRIPTIONS_ENABLED': 'false',
           'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8',
           'TEMP': str(ROOT), 'TMP': str(ROOT)}
    log = (ROOT / 'verify-server.log').open('ab')
    process = subprocess.Popen([str(PY), '-m', 'website.serve', '--host', '127.0.0.1', '--port', str(port)],
                               cwd=ROOT, env=env, stdout=log, stderr=log,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def get(url, headers=None):
        request = urllib.request.Request(url, headers=headers or {})
        with opener.open(request, timeout=15) as response:
            return response.status, response.read(), response.geturl()

    def post(url, payload, headers=None):
        body = json.dumps(payload).encode('utf-8')
        head = {'Content-Type': 'application/json', 'Origin': base, **(headers or {})}
        request = urllib.request.Request(url, data=body, headers=head, method='POST')
        with opener.open(request, timeout=15) as response:
            return response.status, json.loads(response.read() or b'{}')

    checks = []
    try:
        deadline = time.monotonic() + 30
        health = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError('unpacked server exited early; see verify-server.log')
            try:
                _, body, _ = get(base + '/api/health')
                health = json.loads(body)
                break
            except (urllib.error.URLError, OSError, ValueError):
                time.sleep(0.2)
        if health is None:
            raise RuntimeError('unpacked server readiness timed out')
        checks.append(('health-ok', health.get('ok') is True and health.get('app') == 'zhiju-website',
                       {'version': health.get('version'), 'app': health.get('app')}))

        for asset, minimum in (('/site/research.js', 1000), ('/site/research.css', 500),
                               ('/site/research-publications.js', 500),
                               ('/site/research-library.js', 500), ('/site/research-manuscript.js', 500)):
            status, body, _ = get(base + asset)
            checks.append((f'asset{asset}', status == 200 and len(body) >= minimum,
                           {'status': status, 'bytes': len(body)}))

        status, body, _ = get(base + '/site/research.js')
        checks.append(('research-tab-label-in-js', TAB.encode('utf-8') in body,
                       {'label': TAB, 'found': TAB.encode('utf-8') in body}))

        status, body, final = get(base + '/app')
        checks.append(('app-redirects-to-login-without-session', final.endswith('/login'),
                       {'status': status, 'final': final}))

        status, registration = post(base + '/api/auth/register',
                                    {'username': 'unpack_probe_%d' % time.time_ns(), 'password': 'Synthetic-Unpack-12345',
                                     'display_name': '解包验证'})
        csrf = registration.get('csrf_token')
        checks.append(('register-ok', status in (200, 201) and bool(csrf), {'status': status}))

        status, body, final = get(base + '/app')
        html = body.decode('utf-8', 'replace')
        checks.append(('workbench-has-research-flag', 'data-research="true"' in html,
                       {'found': 'data-research="true"' in html}))
        checks.append(('workbench-loads-research-scripts', '/site/research.js' in html and '/site/research.css' in html,
                       {'found': '/site/research.js' in html and '/site/research.css' in html}))

        try:
            status, _, _ = get(base + '/api/jobs/none/research/overview')
        except urllib.error.HTTPError as error:
            status = error.code
        checks.append(('unauthenticated-research-refused', status in (401, 403, 404), {'status': status}))

        result = {'status': 'passed' if all(item[1] for item in checks) else 'failed',
                  'base_url': base, 'pid': process.pid,
                  'checks': [{'name': n, 'ok': ok, 'detail': d} for n, ok, d in checks]}
    except Exception as error:
        result = {'status': 'failed', 'error': str(error),
                  'checks': [{'name': n, 'ok': ok, 'detail': d} for n, ok, d in checks]}
    finally:
        if process.poll() is None:
            stop_file.touch()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
        log.close()
    (ROOT / 'verify-result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
