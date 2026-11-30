import asyncio
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from website.research_external import LookupFailure, query_crossref_updates
from website.research_store import now


async def main():
    attempt = {'started_at': now(), 'doi': '10.1038/s41586-023-05742-0',
               'adapter': 'Habanero 2.9.2 with bounded transport',
               'endpoint': 'https://api.crossref.org/works',
               'filter': 'updates:10.1038/s41586-023-05742-0'}
    started = time.monotonic()
    try:
        attempt['result'] = await query_crossref_updates(attempt['doi'])
    except LookupFailure as error:
        attempt['error'] = error.record()
    attempt['elapsed_seconds'] = time.monotonic() - started
    output = Path('D:/CodexWork/tmp/zhiju-v06-test') / f'habanero-adapter-{time.time_ns()}.json'
    output.write_text(json.dumps(attempt, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in attempt.items() if key != 'result'}, ensure_ascii=False))
    if 'result' in attempt:
        result = attempt['result']
        print(json.dumps({'complete': result['complete'], 'total': result['total'], 'item_count': len(result['items'])}))
    print(output)


if __name__ == '__main__':
    asyncio.run(main())
