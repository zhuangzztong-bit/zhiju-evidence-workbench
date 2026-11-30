import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
import pymupdf
from website.app import create_app


TEST_ROOT = Path('D:/CodexWork/tmp/zhiju-v06-test')
BASE_URL = 'http://testserver'
COMMON_PROSE = (
    'This synthetic passage describes a deliberately invented retention experiment.\n'
    'Identical wording is reused in two separate PDF files to test source isolation.\n'
    'No statement in this fixture is evidence about a real publication.'
)
NON_BMP = '\U00020000'
UNICODE_LINE = 'Before ' + NON_BMP + ' after supplementary character.'


def utf16_length(text):
    """Independent request encoder, not the product's offset-conversion helper."""
    return len(text.encode('utf-16-le')) // 2


def synthetic_pdf(marker, bodies, labels=None):
    """Author actual text-layer PDF bytes; never replace a parser or page text."""
    with pymupdf.open() as document:
        document.set_metadata({'title': 'SYNTHETIC T04 ' + marker,
                               'subject': 'Test material only; not a real publication'})
        for number, body in enumerate(bodies):
            page = document.new_page()
            page.insert_text((72, 40), 'SYNTHETIC T04 ' + marker + ' - NOT A PUBLICATION', fontsize=10)
            page.insert_text((72, 72), 'Introduction', fontsize=11)
            page.insert_text((72, 100), body, fontsize=10)
            if labels:
                page.insert_text((290, 790), labels[number], fontsize=10)
        return document.tobytes()


def synthetic_unicode_pdf():
    fonts = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'
    for name in ('simsunb.ttf', 'SimsunExtG.ttf'):
        path = fonts / name
        if not path.is_file():
            continue
        font = pymupdf.Font(fontfile=str(path))
        glyphs = {char: font.has_glyph(ord(char), fallback=False) for char in set(UNICODE_LINE)}
        if all(glyphs.values()):
            break
    else:
        raise AssertionError('T04 needs an installed font with the U+20000 Chinese glyph; no download or skip allowed')

    with pymupdf.open() as document:
        document.set_metadata({'title': 'SYNTHETIC T04 NON-BMP',
                               'subject': 'Test material only; not a real publication'})
        page = document.new_page()
        page.insert_text((72, 40), 'SYNTHETIC T04 NON-BMP - NOT A PUBLICATION', fontsize=10)
        font_xref = page.insert_font(fontname='T04Local', fontfile=str(path))
        page.insert_text((72, 100), UNICODE_LINE, fontname='T04Local', fontsize=11)
        page.insert_text((72, 140), COMMON_PROSE, fontsize=10)
        kind, reference = document.xref_get_key(font_xref, 'ToUnicode')
        if kind != 'xref':
            raise AssertionError('Synthetic PDF font must have a real ToUnicode stream')
        # Write UTF-16BE surrogate pairs; PyMuPDF's generated CMap can truncate supplementary code points.
        pairs = ['<%04X> <%s>' % (glyphs[char], char.encode('utf-16-be').hex())
                 for char in sorted(glyphs)]
        cmap = (
            '/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n'
            '/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n'
            '/CMapName /T04SyntheticUnicode def\n/CMapType 2 def\n'
            '1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n'
            + str(len(pairs)) + ' beginbfchar\n' + '\n'.join(pairs)
            + '\nendbfchar\nendcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n'
        )
        document.update_stream(int(reference.split()[0]), cmap.encode('ascii'))
        return document.tobytes()


class ResearchRetentionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.maxDiff = None
        self.enterContext(patch.dict(os.environ, {
            'SITE_NOTES_AI_ENABLED': 'false', 'PYTHONDONTWRITEBYTECODE': '1',
        }))
        self.network_attempts = []

        def deny_network(*args, **kwargs):
            self.network_attempts.append('network call blocked')
            raise AssertionError('T04 is offline: network access is forbidden')

        # Negative safety guards only; no PDF, note, research, or HTTP response mocks.
        for target in ('socket.create_connection', 'socket.getaddrinfo',
                       'socket.socket.connect', 'socket.socket.connect_ex'):
            self.enterContext(patch(target, side_effect=deny_network))
        self.temp = tempfile.TemporaryDirectory(prefix='t04-retention-', dir=TEST_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.apps, self.clients = [], []
        self.addAsyncCleanup(self.shutdown)
        self.open_app()
        registration = await self.request('POST', '/api/auth/register', status=201, json={
            'username': 't04_synthetic', 'password': 'Synthetic-T04-Pass-12345',
            'display_name': 'T04 合成研究者',
        })
        self.owner = registration.json()['user']['id']
        self.csrf = registration.json()['csrf_token']
        self.client.headers['X-CSRF-Token'] = self.csrf
        result = await self.request('POST', '/api/jobs', status=201, json={'title': 'T04 合成材料保留测试'})
        self.jid = result.json()['job']['id']
        self.base = f'/api/jobs/{self.jid}/research'
        settings = (await self.request('GET', '/api/reading-notes/settings')).json()
        self.assertFalse(settings['ai_enabled'])

    def open_app(self, cookies=None):
        self.app = create_app(data_dir=self.temp.name, base_url=BASE_URL)
        self.apps.append(self.app)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url=BASE_URL,
            headers={'Origin': BASE_URL}, cookies=cookies, trust_env=False,
        )
        self.clients.append(self.client)

    async def shutdown(self):
        for client in reversed(self.clients):
            await client.aclose()
        for app in reversed(self.apps):
            await asyncio.to_thread(app.state.service.notes.close)
        self.assertEqual(self.network_attempts, [], 'Even swallowed network attempts are forbidden')

    async def request(self, method, path, status=200, **kwargs):
        result = await self.client.request(method, path, **kwargs)
        self.assertEqual(result.status_code, status, f'{method} {path}: {result.text}')
        return result

    async def post(self, path, values, status=200):
        return (await self.request('POST', self.base + path, status=status, json=values)).json()

    async def overview(self):
        return (await self.request('GET', self.base + '/overview')).json()

    async def job(self):
        return (await self.request('GET', f'/api/jobs/{self.jid}')).json()['job']

    async def ready_note(self, source):
        # Join only this isolated app's real note worker; no arbitrary sleeps.
        service = self.app.state.service.notes
        with service.lock:
            thread = service.thread
        if thread:
            await asyncio.to_thread(thread.join, 20)
            self.assertFalse(thread.is_alive(), 'Real note generation did not finish within 20 seconds')
        job = await self.job()
        note = job['source_notes'][source['id']]
        self.assertEqual(note['status'], 'ready', note)
        self.assertEqual(note['mode'], 'extractive')
        self.assertEqual(note['model_api_calls'], 0)
        self.assertEqual(job['model_api_calls'], 0)
        self.assertEqual(note['source_id'], source['id'])
        self.assertEqual(note['file_sha256'], source['file_sha256'])
        self.assertTrue(note['evidence'], 'Real generation must produce local evidence, not an empty ready note')
        return note

    async def upload(self, pdf, name):
        result = await self.request('POST', f'/api/jobs/{self.jid}/files',
                                    params={'kind': 'pdf', 'name': name}, content=pdf,
                                    headers={'Content-Type': 'application/octet-stream'})
        digest = hashlib.sha256(pdf).hexdigest()
        matches = [item for item in result.json()['job']['sources'] if item['file_sha256'] == digest]
        self.assertEqual(len(matches), 1)
        source = matches[0]
        return source, await self.ready_note(source)

    async def link(self, source, title):
        work = (await self.post('/works', {'title': title}))['work']
        work = (await self.post('/works/' + work['id'] + '/files', {
            'source_id': source['id'], 'version': work['version'],
        }))['work']
        self.assertEqual(work['files'], [{'source_id': source['id'], 'file_sha256': source['file_sha256']}])
        return work

    async def page_text(self, source, number=1):
        result = await self.request('GET', f'/api/jobs/{self.jid}/sources/{source["id"]}/page/{number}/text')
        self.assertEqual(result.json()['pdf_page'], number)
        return result.json()['text']

    def segment(self, raw, selected, page=1):
        self.assertEqual(raw.count(selected), 1, 'Fixture selection must be unambiguous')
        start = raw.index(selected)
        end = start + len(selected)
        return {'pdf_page': page, 'start': utf16_length(raw[:start]),
                'end': utf16_length(raw[:end]), 'offset_unit': 'utf16', 'text': selected}

    async def capture(self, source, work, segments):
        return (await self.post('/evidence', {
            'source_id': source['id'], 'file_sha256': source['file_sha256'],
            'work_id': work['id'], 'text_origin': 'verbatim', 'segments': segments,
        }))['evidence']

    def assert_exact(self, segment, raw, selected, page=1, printed=None):
        start = raw.index(selected)
        end = start + len(selected)
        self.assertEqual(segment, {
            'pdf_page': page, 'printed_page': printed, 'text': selected,
            'start': start, 'end': end, 'offset_unit': 'unicode_codepoint',
            'range_rule': '[start,end)', 'precision': 'exact',
            'context_before': raw[max(0, start - 100):start], 'context_after': raw[end:end + 100],
        })
        self.assertEqual(raw[segment['start']:segment['end']], segment['text'])

    async def paired_e1(self):
        rows = []
        for marker in ('ALPHA', 'BRAVO'):
            pdf = synthetic_pdf(marker, [COMMON_PROSE])
            source, note = await self.upload(pdf, 'synthetic-' + marker + '.pdf')
            local = note['evidence'][0]
            self.assertEqual(local['id'], 'E1')
            self.assertEqual(local['excerpt'], COMMON_PROSE)
            work = await self.link(source, 'T04 合成来源 ' + marker)
            raw = await self.page_text(source, local['pdf_page'])
            segment = self.segment(raw, local['excerpt'], local['pdf_page'])
            evidence = await self.capture(source, work, [segment])
            self.assert_exact(evidence['segments'][0], raw, COMMON_PROSE)
            claim = (await self.post('/claims', {'text': '仅指向合成来源 ' + marker}))['claim']
            relation = (await self.post('/relations', {
                'claim_id': claim['id'], 'evidence_id': evidence['id'],
                'claim_version': claim['version'], 'evidence_version': evidence['version'],
                'role': 'support', 'reason': '合成原文用于验证独立来源绑定 ' + marker,
            }))['relation']
            rows.append({'source': source, 'note': note, 'work': work, 'evidence': evidence,
                         'claim': claim, 'relation': relation, 'pdf': pdf, 'segment': segment})
        return rows

    async def report(self):
        report = (await self.post('/reports', {}))['report']
        bodies = await self.report_bytes(report)
        for fmt, body in bodies.items():
            self.assertEqual(hashlib.sha256(body).hexdigest(), report[fmt + '_sha256'])
        return report, bodies

    async def report_bytes(self, report):
        return {fmt: (await self.request('GET', self.base + '/reports/' + report['id'] + '/' + fmt)).content
                for fmt in ('json', 'html')}

    async def unicode_source(self):
        pdf = synthetic_unicode_pdf()
        # First validate the authored PDF, then independently read the uploaded PDF via ASGI.
        with pymupdf.open(stream=pdf, filetype='pdf') as document:
            raw_from_pdf = document[0].get_text('text', sort=True)
        self.assertIn(UNICODE_LINE, raw_from_pdf)
        source, _ = await self.upload(pdf, 'synthetic-non-bmp.pdf')
        raw = await self.page_text(source)
        self.assertEqual(raw, raw_from_pdf)
        self.assertEqual(raw.count(NON_BMP), 1)
        self.assertNotIn('\ufffd', raw)
        work = await self.link(source, 'T04 合成非 BMP 字符材料')
        return source, work, raw

    async def test_two_real_pdfs_with_local_e1_keep_source_hash_and_relations_separate(self):
        a, b = await self.paired_e1()
        # Deliberately identical E1 text and ranges; distinct visible headers make distinct PDFs.
        self.assertEqual(a['segment'], b['segment'])
        self.assertNotEqual(a['pdf'], b['pdf'])
        for entity in ('source', 'evidence', 'claim', 'relation'):
            self.assertNotEqual(a[entity]['id'], b[entity]['id'])
        self.assertNotEqual(a['source']['file_sha256'], b['source']['file_sha256'])
        overview = await self.overview()
        self.assertEqual(len(overview['evidence']), 2)
        self.assertEqual(len(overview['relations']), 2)
        for row in (a, b):
            evidence = next(e for e in overview['evidence'] if e['id'] == row['evidence']['id'])
            self.assertNotEqual(evidence['id'], 'E1')
            self.assertEqual(evidence['source_id'], row['source']['id'])
            self.assertEqual(evidence['file_sha256'], hashlib.sha256(row['pdf']).hexdigest())
            self.assertEqual(evidence['work_id'], row['work']['id'])
            self.assertEqual(evidence['recheck_reasons'], [])
            relation = next(r for r in overview['relations'] if r['id'] == row['relation']['id'])
            self.assertEqual(relation, row['relation'])
            self.assertEqual((relation['claim_id'], relation['evidence_id']),
                             (row['claim']['id'], evidence['id']))
            self.assertEqual((await self.capture(row['source'], row['work'], [row['segment']]))['id'], evidence['id'])
        await self.post('/evidence', {
            'work_id': a['work']['id'], 'source_id': a['source']['id'],
            'file_sha256': b['source']['file_sha256'], 'segments': [a['segment']],
        }, 400)
        await self.post('/evidence', {
            'work_id': a['work']['id'], 'source_id': b['source']['id'],
            'file_sha256': b['source']['file_sha256'], 'segments': [b['segment']],
        }, 400)
        self.assertEqual(await self.overview(), overview)
        _, bodies = await self.report()
        snapshot = json.loads(bodies['json'])
        self.assertEqual(snapshot['evidence'], overview['evidence'])
        self.assertEqual(snapshot['relations'], overview['relations'])

    async def test_real_force_recompute_retains_records_reports_and_app_reconstruction(self):
        rows = await self.paired_e1()
        before = await self.overview()
        report, frozen = await self.report()
        old_notes = {row['source']['id']: row['note'] for row in rows}
        histories = {}
        for row in rows:
            sid = row['source']['id']
            folder = Path(self.temp.name) / 'users' / self.owner / 'jobs' / self.jid / 'note-history' / sid
            self.assertEqual(list(folder.glob('*.json')), [])
            await self.request('POST', f'/api/jobs/{self.jid}/reading-notes', status=202,
                               json={'source_id': sid, 'force': True})
            regenerated = await self.ready_note(row['source'])
            self.assertNotEqual(regenerated['request_id'], row['note']['request_id'])
            self.assertGreater(regenerated['generated_at'], row['note']['generated_at'])
            self.assertEqual(regenerated['evidence'], row['note']['evidence'])
            files = list(folder.glob('*.json'))
            self.assertEqual(len(files), 1, 'Force must preserve the previous ready note')
            self.assertEqual(json.loads(files[0].read_text(encoding='utf-8')), old_notes[sid])
            histories[sid] = files[0]
            if row is rows[0]:
                self.assertEqual((await self.job())['source_notes'][rows[1]['source']['id']], rows[1]['note'])
            self.assertEqual(await self.overview(), before)
            self.assertEqual(await self.report_bytes(report), frozen)

        recomputed_notes = (await self.job())['source_notes']
        second_report, second_frozen = await self.report()
        after_snapshot = json.loads(second_frozen['json'])
        for key in ('evidence', 'relations', 'claims', 'works'):
            self.assertEqual(after_snapshot[key], json.loads(frozen['json'])[key])
        report_listing = (await self.request('GET', self.base + '/reports')).json()

        # Close this isolated app and rebuild against the SAME disk directory.
        # This verifies create_app reconstruction, NOT interpreter/process restart.
        old_app = self.app
        cookies = httpx.Cookies(self.client.cookies)
        await self.client.aclose()
        await asyncio.to_thread(old_app.state.service.notes.close)
        self.open_app(cookies)
        self.client.headers['X-CSRF-Token'] = self.csrf
        self.assertIsNot(self.app, old_app)
        self.assertIsNot(self.app.state.service, old_app.state.service)
        self.assertEqual(await self.overview(), before)
        self.assertEqual((await self.job())['source_notes'], recomputed_notes)
        self.assertEqual((await self.request('GET', self.base + '/reports')).json(), report_listing)
        self.assertEqual(await self.report_bytes(report), frozen)
        self.assertEqual(await self.report_bytes(second_report), second_frozen)
        for sid, path in histories.items():
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), old_notes[sid])

    async def test_real_non_bmp_pdf_accepts_utf16_range_after_supplementary_character(self):
        source, work, raw = await self.unicode_source()
        selected = 'after supplementary character.'
        request_segment = self.segment(raw, selected)
        self.assertEqual(request_segment['start'], raw.index(selected) + 1)
        self.assertEqual(request_segment['end'], raw.index(selected) + len(selected) + 1)
        evidence = await self.capture(source, work, [request_segment])
        self.assert_exact(evidence['segments'][0], raw, selected)
        self.assertIn(NON_BMP, evidence['segments'][0]['context_before'])
        preview = await self.post('/evidence/preview', {'source_id': source['id'], 'pdf_page': 1, 'excerpt': selected})
        self.assertEqual(preview['page_text'], raw)
        self.assertEqual(len(preview['candidates']), 1)
        self.assertEqual(preview['candidates'][0]['start'], raw.index(selected))
        _, bodies = await self.report()
        saved = json.loads(bodies['json'])['evidence'][0]
        self.assertEqual(saved['source_id'], source['id'])
        self.assertEqual(saved['file_sha256'], source['file_sha256'])
        self.assertEqual(saved['segments'], evidence['segments'])

    async def test_real_non_bmp_pdf_rejects_both_surrogate_split_boundaries_atomically(self):
        source, work, raw = await self.unicode_source()
        selected = NON_BMP + ' after supplementary character.'
        valid = self.segment(raw, selected)
        evidence = await self.capture(source, work, [valid])
        self.assert_exact(evidence['segments'][0], raw, selected)
        before = await self.overview()
        half_surrogate = utf16_length(raw[:raw.index(NON_BMP)]) + 1
        for boundary in ('start', 'end'):
            with self.subTest(boundary=boundary):
                invalid = {**valid, boundary: half_surrogate}
                result = await self.post('/evidence', {
                    'work_id': work['id'], 'source_id': source['id'],
                    'file_sha256': source['file_sha256'], 'segments': [invalid],
                }, 400)
                self.assertIn('切断了完整字符', result['error'])
                self.assertEqual(await self.overview(), before)

    async def test_actual_line_break_preserves_verbatim_text_and_exact_or_page_offsets(self):
        selected = 'A hyphen-\nated phrase stays split across physical text lines.'
        body = ('This synthetic page is not a publication and is used only for offline testing.\n'
                + selected + '\nThe original spacing and newline must remain part of the saved evidence.')
        source, _ = await self.upload(synthetic_pdf('LINE BREAK', [body]), 'synthetic-line-break.pdf')
        work = await self.link(source, 'T04 合成断行材料')
        raw = await self.page_text(source)
        self.assertIn(selected, raw)
        exact = await self.capture(source, work, [self.segment(raw, selected)])
        self.assert_exact(exact['segments'][0], raw, selected)
        self.assertEqual(exact['excerpt'], selected)
        page_level = await self.capture(source, work, [{'pdf_page': 1, 'text': selected.replace('\n', ' ')}])
        self.assertEqual(page_level['excerpt'], selected, 'Whitespace matching must save the actual PDF substring')
        saved = page_level['segments'][0]
        self.assertEqual(saved['text'], selected)
        self.assertEqual(saved['precision'], 'page')
        self.assertIsNone(saved['start'])
        self.assertIsNone(saved['end'])
        self.assertIsNone(saved['printed_page'])
        self.assertNotEqual(exact['id'], page_level['id'])
        overview = await self.overview()
        self.assertEqual(len(overview['evidence']), 2)
        _, bodies = await self.report()
        self.assertEqual(json.loads(bodies['json'])['evidence'], overview['evidence'])

    async def test_actual_adjacent_pages_keep_exact_ranges_and_confirmed_printed_labels(self):
        first = 'A synthetic sentence continues\nat the boundary'
        second = 'and finishes on the adjacent page.'
        bodies = [
            'This synthetic page supplies invented prose for an offline retention experiment.\n' + first,
            second + '\nThis synthetic continuation is test material and says nothing about real research.',
        ]
        labels = ['xii', '13']
        source, _ = await self.upload(synthetic_pdf('ADJACENT PAGES', bodies, labels), 'synthetic-adjacent.pdf')
        work = await self.link(source, 'T04 合成相邻页材料')
        raw_pages = [await self.page_text(source, number) for number in (1, 2)]
        for number, label in enumerate(labels, 1):
            # sort=True retains horizontal layout as leading spaces in the centered footer.
            self.assertIn(label, [line.strip() for line in raw_pages[number - 1].splitlines()],
                          'Printed label must really be in the PDF')
            await self.request('POST', f'/api/jobs/{self.jid}/sources/{source["id"]}/pages', json={
                'pdf_page': number, 'printed_page': label, 'edition_confirmed': True,
            })
        evidence = await self.capture(source, work, [
            self.segment(raw_pages[0], first, 1), self.segment(raw_pages[1], second, 2),
        ])
        self.assertEqual(evidence['excerpt'], first + '\n' + second)
        self.assert_exact(evidence['segments'][0], raw_pages[0], first, 1, 'xii')
        self.assert_exact(evidence['segments'][1], raw_pages[1], second, 2, '13')
        mapping = evidence['page_mapping']
        self.assertTrue(mapping['confirmed'])
        self.assertEqual(mapping['labels'], {'1': 'xii', '2': '13'})
        overview = await self.overview()
        persisted = overview['evidence'][0]
        self.assertEqual(persisted['segments'], evidence['segments'])
        self.assertEqual(persisted['page_mapping'], mapping)
        self.assertEqual(persisted['recheck_reasons'], [])
        _, exported = await self.report()
        self.assertEqual(json.loads(exported['json'])['evidence'], overview['evidence'])
        self.assertIn(b'xii', exported['html'])
        self.assertIn(first.encode('utf-8'), exported['html'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
