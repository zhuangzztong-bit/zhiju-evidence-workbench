import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(os.environ.get('ZHIJU_TEST_ROOT', 'D:/CodexWork/tmp/zhiju-v06-test')).resolve()
MATERIALS = TEST_ROOT / 'materials'
ARTIFACTS = ROOT / 'artifacts'
PYTHON = ROOT / '.venv' / 'Scripts' / 'python.exe'
