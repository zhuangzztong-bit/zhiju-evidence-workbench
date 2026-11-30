import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
RUN = Path('D:/CodexWork/tmp/zhiju-v06-test/preview')
RUN.mkdir(parents=True, exist_ok=True)
metadata = RUN / 'instance.json'
if metadata.exists():
    instance = json.loads(metadata.read_text(encoding='utf-8'))
    try:
        with urllib.request.urlopen(instance['url'] + '/api/health', timeout=2) as response:
            if json.load(response).get('app') == 'zhiju-website':
                print(json.dumps(instance))
                raise SystemExit(0)
    except OSError:
        pass
port = 8769
while True:
    with socket.socket() as probe:
        try:
            probe.bind(('127.0.0.1', port))
            break
        except OSError:
            port += 1
url = f'http://127.0.0.1:{port}'
stop = RUN / f'stop-{time.time_ns()}'
env = {**os.environ, 'SITE_BASE_URL': url, 'SITE_DATA_DIR': str(RUN / 'data'),
       'SITE_STOP_FILE': str(stop), 'SITE_NOTES_AI_ENABLED': 'false', 'SITE_SUBSCRIPTIONS_ENABLED': 'false',
       'SITE_CROSSREF_SNAPSHOT_DIR': str(ROOT / 'snapshots' / 'crossref'),
       'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8', 'TEMP': str(RUN), 'TMP': str(RUN)}
with (RUN / 'server.log').open('ab') as log:
    process = subprocess.Popen([sys.executable, '-m', 'website.serve', '--host', '127.0.0.1', '--port', str(port)], cwd=ROOT, env=env, stdout=log, stderr=log, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
instance = {'url': url, 'pid': process.pid, 'root': str(ROOT), 'data': env['SITE_DATA_DIR'], 'stop_file': str(stop)}
metadata.write_text(json.dumps(instance, ensure_ascii=False, indent=2), encoding='utf-8')
deadline = time.monotonic() + 15
while time.monotonic() < deadline:
    if process.poll() is not None:
        raise RuntimeError('Preview exited; inspect its isolated server.log.')
    try:
        with urllib.request.urlopen(url + '/api/health', timeout=1) as response:
            if json.load(response).get('ok'):
                print(json.dumps(instance))
                break
    except OSError:
        time.sleep(.1)
else:
    raise RuntimeError('Preview readiness timed out; inspect its isolated server.log.')
