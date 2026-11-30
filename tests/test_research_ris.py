import codecs
import hashlib
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rispy
from website import research_ris


GOOD = 'TY  - JOUR\nTI  - 中文研究\nAU  - 张三\nAU  - 李四\nER  -\n'
ROW_KEYS = {'index', 'line_start', 'line_end', 'metadata', 'errors', 'warnings', 'fingerprint'}
METADATA_KEYS = {'title', 'authors', 'year', 'doi', 'source_id', 'source_name', 'edition', 'urls'}


class RisTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('SITE_RIS_MAX_BYTES', None)
        os.environ.pop('SITE_RIS_MAX_RECORDS', None)

    def parse(self, text, encoding='utf-8'):
        return research_ris.parse_ris(text.encode(encoding), encoding=encoding)

    def assert_bad_row(self, row, message):
        self.assertEqual(set(row), ROW_KEYS)
        self.assertIsNone(row['metadata'])
        self.assertIn(message, '；'.join(row['errors']))
        self.assertIsInstance(row['fingerprint'], str)
        self.assertIsInstance(row['warnings'], list)
        for error in row['errors']:
            self.assertRegex(error, r'[\u4e00-\u9fff]')

    def test_exact_contract_and_actual_sdk_call(self):
        raw = GOOD.encode('utf-8')
        with patch.object(rispy, 'loads', wraps=rispy.loads) as loads:
            result = research_ris.parse_ris(raw)
        self.assertEqual(loads.call_count, 1)
        self.assertEqual(set(result), {'encoding', 'input_sha256', 'rows'})
        self.assertEqual(result['encoding'], 'utf-8')
        self.assertEqual(result['input_sha256'], hashlib.sha256(raw).hexdigest())
        row = result['rows'][0]
        self.assertEqual(set(row), ROW_KEYS)
        self.assertEqual((row['index'], row['line_start'], row['line_end']), (1, 1, 5))
        self.assertEqual(row['errors'], [])
        self.assertEqual(row['warnings'], [])
        self.assertEqual(row['metadata'], {
            'title': '中文研究', 'authors': ['张三', '李四'], 'year': '', 'doi': '',
            'source_id': '', 'source_name': '', 'edition': '', 'urls': [],
        })
        self.assertRegex(row['fingerprint'], r'^[0-9a-f]{64}$')

    def test_whitelist_preserves_doi_and_year_without_business_normalization(self):
        text = ('TY  - JOUR\nTI  - Example\nPY  - 2026/11/20\n'
                'DO  - https://doi.org/10.1234/MiXeD?raw=yes\n'
                'ID  - source-1\nAN  - fallback-1\nDB  - 示例数据库\nET  - 2\n'
                'UR  - https://example.invalid/a;b\nUR  - https://example.invalid/c\n'
                'AB  - OMIT_ABSTRACT\n      OMIT_ABSTRACT_CONTINUATION\n'
                'N1  - OMIT_NOTE\n      OMIT_NOTE_CONTINUATION\n'
                'L1  - C:/synthetic/OMIT_ATTACHMENT.pdf\nER  -\n')
        row = self.parse(text)['rows'][0]
        self.assertEqual(row['errors'], [])
        self.assertEqual(set(row['metadata']), METADATA_KEYS)
        self.assertEqual(row['metadata']['doi'], 'https://doi.org/10.1234/MiXeD?raw=yes')
        self.assertEqual(row['metadata']['year'], '2026/11/20')
        self.assertEqual(row['metadata']['source_id'], 'source-1')
        self.assertEqual(row['metadata']['source_name'], '示例数据库')
        self.assertEqual(row['metadata']['edition'], '2')
        self.assertEqual(row['metadata']['urls'], ['https://example.invalid/a;b', 'https://example.invalid/c'])
        self.assertNotIn('OMIT_', repr(row))

    def test_aliases_and_mixed_author_order(self):
        row = self.parse('TY  - BOOK\nT1  - Alias\nA1  - One\nAU  - Two\nA1  - Three\n'
                         'Y1  - 2025/01/02\nAN  - accession\nER  -')['rows'][0]
        self.assertEqual(row['metadata']['title'], 'Alias')
        self.assertEqual(row['metadata']['authors'], ['One', 'Two', 'Three'])
        self.assertEqual(row['metadata']['year'], '2025/01/02')
        self.assertEqual(row['metadata']['source_id'], 'accession')

    def test_primary_field_precedence_and_empty_fallbacks(self):
        row = self.parse('TY  - JOUR\nT1  - Alias\nTI  - Primary\nY1  - 2024\nPY  - 2026\nER  -')['rows'][0]
        self.assertEqual(row['metadata']['title'], 'Primary')
        self.assertEqual(row['metadata']['year'], '2026')
        row = self.parse('TY  - JOUR\nTI  -\nT1  - Fallback\nID  -\nAN  - A\nER  -')['rows'][0]
        self.assertEqual(row['metadata']['title'], 'Fallback')
        self.assertEqual(row['metadata']['source_id'], 'A')

    def test_multiline_scalar_and_list_fields_are_unfolded_before_sdk(self):
        row = self.parse('TY  - JOUR\nTI  - Long\n      title\nAU  - Family,\n\tGiven\n'
                         'AU  - Other\nUR  - https://example.invalid/a\nER  -')['rows'][0]
        self.assertEqual(row['errors'], [])
        self.assertEqual(row['metadata']['title'], 'Long title')
        self.assertEqual(row['metadata']['authors'], ['Family, Given', 'Other'])

    def test_newline_styles_have_same_fingerprint_and_physical_line_numbers(self):
        fingerprints = set()
        hashes = set()
        for newline in ('\n', '\r\n', '\r'):
            raw = ('\n' + GOOD + '\n').replace('\n', newline).encode('utf-8')
            result = research_ris.parse_ris(raw)
            row = result['rows'][0]
            self.assertEqual((row['line_start'], row['line_end']), (2, 6))
            fingerprints.add(row['fingerprint'])
            hashes.add(result['input_sha256'])
        self.assertEqual(len(fingerprints), 1)
        self.assertEqual(len(hashes), 3)

    def test_duplicates_preserved_and_file_reordering_does_not_change_identity(self):
        other = GOOD.replace('中文研究', '另一研究')
        original = self.parse(GOOD + other + GOOD)['rows']
        reordered = self.parse(other + GOOD)['rows']
        self.assertEqual([row['index'] for row in original], [1, 2, 3])
        self.assertEqual(original[0]['fingerprint'], original[2]['fingerprint'])
        self.assertEqual(original[0]['fingerprint'], reordered[1]['fingerprint'])
        self.assertEqual(original[1]['fingerprint'], reordered[0]['fingerprint'])
        self.assertNotEqual(original[0]['fingerprint'], original[1]['fingerprint'])

    def test_fingerprint_normalizes_unicode_and_whitespace_not_metadata_boundaries(self):
        first = self.parse('TY  - JOUR\nTI  - Cafe\u0301   study\nAU  - One\nER  -')['rows'][0]
        second = self.parse('TY  - JOUR\nAU  - One\nTI  - Café\n      study\nER  -')['rows'][0]
        self.assertEqual(first['fingerprint'], second['fingerprint'])
        self.assertEqual(first['metadata']['title'], 'Cafe\u0301   study')

    def test_ignored_private_fields_do_not_affect_fingerprint(self):
        first = self.parse(GOOD)['rows'][0]
        second = self.parse(GOOD.replace('ER  -', 'AB  - Synthetic abstract\nN1  - Synthetic note\nER  -'))['rows'][0]
        self.assertEqual(first['fingerprint'], second['fingerprint'])

    def test_missing_title_is_a_row_error_and_later_record_survives(self):
        rows = self.parse('TY  - JOUR\nAU  - One\nER  -\n' + GOOD)['rows']
        self.assert_bad_row(rows[0], '题名')
        self.assertEqual(rows[1]['metadata']['title'], '中文研究')

    def test_blank_title_is_a_row_error(self):
        self.assert_bad_row(self.parse('TY  - JOUR\nTI  -   \nER  -')['rows'][0], '题名')

    def test_missing_er_at_eof_is_not_silently_discarded(self):
        rows = self.parse(GOOD + 'TY  - JOUR\nTI  - Incomplete')['rows']
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[1]['line_start'], rows[1]['line_end']), (6, 7))
        self.assert_bad_row(rows[1], 'ER')

    def test_nested_ty_isolates_previous_record_and_keeps_next(self):
        rows = self.parse('TY  - JOUR\nTI  - Incomplete\n' + GOOD)['rows']
        self.assertEqual(len(rows), 2)
        self.assert_bad_row(rows[0], 'ER')
        self.assertIn('TY', '；'.join(rows[0]['errors']))
        self.assertEqual((rows[0]['line_start'], rows[0]['line_end']), (1, 2))
        self.assertEqual((rows[1]['line_start'], rows[1]['line_end']), (3, 7))
        self.assertEqual(rows[1]['metadata']['title'], '中文研究')

    def test_bad_lines_are_not_silently_added_to_title(self):
        for bad in ('AU - Wrong', 'DO  -missing-space', 'not a RIS field', 'TI\t- Wrong', 'XX', '\x00broken'):
            with self.subTest(bad=bad):
                rows = self.parse('TY  - JOUR\nTI  - Broken\n' + bad + '\nER  -\n' + GOOD)['rows']
                self.assertEqual(len(rows), 2)
                self.assert_bad_row(rows[0], '第 3 行')
                self.assertEqual(rows[1]['metadata']['title'], '中文研究')

    def test_control_only_lines_are_not_silently_discarded(self):
        for control in ('\x0b', '\x0c', '\x1c', '\x1f'):
            with self.subTest(control=repr(control)):
                rows = self.parse('TY  - JOUR\nTI  - Broken\n' + control + '\nER  -\n' + GOOD)['rows']
                self.assert_bad_row(rows[0], '第 3 行')
                self.assertEqual(rows[1]['metadata']['title'], '中文研究')

    def test_bad_markers_do_not_hide_following_valid_record(self):
        for broken in ('TY - JOUR\nTI  - Broken\nER  -\n',
                       'TY  - JOUR\nTI  - Broken\nER -\n',
                       'TY  - JOUR\nTI  - Broken\nER  - extra\n',
                       'TY  -\nTI  - Broken\nER  -\n'):
            with self.subTest(broken=broken):
                rows = self.parse(broken + GOOD)['rows']
                self.assertEqual(len(rows), 2)
                self.assert_bad_row(rows[0], '格式')
                self.assertEqual(rows[1]['metadata']['title'], '中文研究')

    def test_orphan_data_between_records_is_reported(self):
        rows = self.parse('orphan header\n' + GOOD + 'TI  - orphan\nER  -\n' + GOOD)['rows']
        self.assertEqual(len(rows), 4)
        self.assert_bad_row(rows[0], 'TY')
        self.assert_bad_row(rows[2], 'TY')
        self.assertEqual(rows[1]['errors'], [])
        self.assertEqual(rows[3]['errors'], [])

    def test_continuation_without_a_field_is_invalid(self):
        self.assert_bad_row(self.parse('TY  - JOUR\n      orphan continuation\nTI  - X\nER  -')['rows'][0], '第 2 行')

    def test_blank_lines_do_not_create_authors_or_corrupt_fields(self):
        row = self.parse('TY  - JOUR\n\nTI  - Title\n\nAU  - One\n\nER  -\n\n')['rows'][0]
        self.assertEqual(row['errors'], [])
        self.assertEqual(row['metadata']['title'], 'Title')
        self.assertEqual(row['metadata']['authors'], ['One'])

    def test_repeated_scalar_and_unknown_tags_are_visible_warnings(self):
        row = self.parse('TY  - JOUR\nTI  - First\nTI  - Second\nZZ  - Ignored\n      Continuation\nER  -')['rows'][0]
        self.assertEqual(row['errors'], [])
        self.assertEqual(row['metadata']['title'], 'First')
        self.assertIn('TI', '；'.join(row['warnings']))
        self.assertIn('ZZ', '；'.join(row['warnings']))
        for warning in row['warnings']:
            self.assertRegex(warning, r'[\u4e00-\u9fff]')

    def test_auto_bom_encodings_and_explicit_encodings(self):
        variants = [
            (GOOD.encode('utf-8'), 'auto', 'utf-8'),
            (codecs.BOM_UTF8 + GOOD.encode('utf-8'), 'auto', 'utf-8'),
            (codecs.BOM_UTF8 + GOOD.encode('utf-8'), 'utf-8', 'utf-8'),
            (codecs.BOM_UTF16_LE + GOOD.encode('utf-16-le'), 'auto', 'utf-16'),
            (codecs.BOM_UTF16_BE + GOOD.encode('utf-16-be'), 'auto', 'utf-16'),
            (GOOD.encode('utf-16'), 'utf-16', 'utf-16'),
            (GOOD.encode('gb18030'), 'gb18030', 'gb18030'),
        ]
        fingerprints = set()
        for raw, encoding, expected in variants:
            with self.subTest(encoding=encoding, prefix=raw[:4]):
                result = research_ris.parse_ris(raw, encoding)
                self.assertEqual(result['encoding'], expected)
                self.assertEqual(result['input_sha256'], hashlib.sha256(raw).hexdigest())
                self.assertEqual(result['rows'][0]['metadata']['title'], '中文研究')
                fingerprints.add(result['rows'][0]['fingerprint'])
        self.assertEqual(len(fingerprints), 1)

    def test_auto_strict_utf8_does_not_guess_gb18030(self):
        for raw in (GOOD.encode('gb18030'), b'\xff', codecs.BOM_UTF8 + b'\xff', codecs.BOM_UTF16_LE + b'\x00'):
            with self.subTest(raw=raw[:4]), self.assertRaisesRegex(ValueError, '选择.*编码'):
                research_ris.parse_ris(raw)

    def test_explicit_strict_decoding_errors_are_clear(self):
        for encoding, raw in [('utf-8', b'\xff'), ('gb18030', b'\x81'), ('utf-16', b'\xff\xfe\x00')]:
            with self.subTest(encoding=encoding), self.assertRaisesRegex(ValueError, '选择.*编码'):
                research_ris.parse_ris(raw, encoding)

    def test_utf16_requires_bom_and_utf32_is_not_misdetected(self):
        with self.assertRaisesRegex(ValueError, 'BOM'):
            research_ris.parse_ris(GOOD.encode('utf-16-le'), 'utf-16')
        for encoding in ('utf-32-le', 'utf-32-be'):
            bom = codecs.BOM_UTF32_LE if encoding.endswith('le') else codecs.BOM_UTF32_BE
            with self.subTest(encoding=encoding), self.assertRaisesRegex(ValueError, '编码'):
                research_ris.parse_ris(bom + GOOD.encode(encoding))

    def test_unsupported_encoding_values_are_value_errors(self):
        for encoding in ('latin-1', 'gbk', 'utf-16-le', 'utf8', '', None, 1, [], {}):
            with self.subTest(encoding=encoding), self.assertRaisesRegex(ValueError, '编码'):
                research_ris.parse_ris(b'', encoding)

    def test_only_bytes_input_is_accepted(self):
        for raw in ('text', None, 1, bytearray(b''), memoryview(b'')):
            with self.subTest(raw=raw), self.assertRaisesRegex(TypeError, 'bytes'):
                research_ris.parse_ris(raw)

    def test_empty_and_whitespace_inputs_return_no_rows(self):
        for raw in (b'', b' \t\r\n\r', codecs.BOM_UTF8, codecs.BOM_UTF16_LE):
            with self.subTest(raw=raw):
                result = research_ris.parse_ris(raw)
                self.assertEqual(result['rows'], [])
                self.assertEqual(result['input_sha256'], hashlib.sha256(raw).hexdigest())

    def test_byte_limit_is_inclusive_and_counts_original_encoded_bytes(self):
        raw = codecs.BOM_UTF8 + GOOD.encode('utf-8')
        os.environ['SITE_RIS_MAX_BYTES'] = str(len(raw))
        self.assertEqual(len(research_ris.parse_ris(raw)['rows']), 1)
        os.environ['SITE_RIS_MAX_BYTES'] = str(len(raw) - 1)
        with patch.object(rispy, 'loads', wraps=rispy.loads) as loads:
            with self.assertRaisesRegex(ValueError, '字节.*限制'):
                research_ris.parse_ris(raw)
            loads.assert_not_called()

    def test_default_byte_limit_is_two_mib(self):
        self.assertEqual(research_ris.parse_ris(b' ' * (2 * 1024 * 1024))['rows'], [])
        with self.assertRaisesRegex(ValueError, '字节.*限制'):
            research_ris.parse_ris(b' ' * (2 * 1024 * 1024 + 1))

    def test_record_limit_rejects_whole_input_including_invalid_rows(self):
        os.environ['SITE_RIS_MAX_RECORDS'] = '2'
        self.assertEqual(len(self.parse(GOOD * 2)['rows']), 2)
        for text in (GOOD * 3, 'orphan\n' + GOOD * 2, 'TY  - JOUR\n' * 3):
            with self.subTest(text=text[:20]), self.assertRaisesRegex(ValueError, '记录.*限制'):
                self.parse(text)

    def test_default_record_limit_is_500(self):
        self.assertEqual(len(self.parse(GOOD * 500)['rows']), 500)
        with self.assertRaisesRegex(ValueError, '记录.*限制'):
            self.parse(GOOD * 501)

    def test_invalid_environment_limits_are_not_silently_replaced(self):
        for name in ('SITE_RIS_MAX_BYTES', 'SITE_RIS_MAX_RECORDS'):
            for value in ('', '0', '-1', '1.5', 'no', '1e3'):
                with self.subTest(name=name, value=value), patch.dict(os.environ, {name: value}):
                    with self.assertRaisesRegex(ValueError, name + '.*正整数'):
                        research_ris.parse_ris(b'')

    def test_sdk_failure_is_isolated_and_does_not_echo_payload(self):
        real_loads = rispy.loads
        calls = 0

        def failing_once(text, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ValueError('SYNTHETIC_PRIVATE_PAYLOAD')
            return real_loads(text, **kwargs)

        with patch.object(rispy, 'loads', side_effect=failing_once):
            rows = self.parse(GOOD * 2)['rows']
        self.assert_bad_row(rows[0], '解析')
        self.assertNotIn('SYNTHETIC_PRIVATE_PAYLOAD', repr(rows))
        self.assertEqual(rows[1]['metadata']['title'], '中文研究')

    def test_sdk_empty_result_is_a_visible_row_error(self):
        with patch.object(rispy, 'loads', return_value=[]):
            rows = self.parse(GOOD)['rows']
        self.assert_bad_row(rows[0], '解析')

    def test_no_url_access_or_database_write(self):
        with patch('socket.create_connection') as network, patch('urllib.request.urlopen') as urlopen, patch('sqlite3.connect') as database:
            row = self.parse(GOOD.replace('ER  -', 'UR  - http://127.0.0.1/internal\nER  -'))['rows'][0]
        self.assertEqual(row['metadata']['urls'], ['http://127.0.0.1/internal'])
        network.assert_not_called()
        urlopen.assert_not_called()
        database.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
