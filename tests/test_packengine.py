"""Declarative-engine regressions: independent packs, profiles and real PDF I/O."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import contentpacks as cp
import packengine as engine
from test_contentpacks import extraction_documents, profile_documents
from testsamples import pack_root


def word(value, x, y):
    return {'text': value, 'x0': x, 'x1': x + len(value) * 3, 'top': y, 'bottom': y + 6}


def pages():
    return [{'width': 612, 'height': 792, 'words': [
        word('Example', 30, 20), word('Count:', 30, 35), word('5', 65, 35),
        word('Tally:', 30, 80), word('00001', 65, 80), word('Grid', 30, 100),
        word('X', 30, 115), word('6', 55, 115), word('7', 80, 115), word('Total', 105, 115),
        word('8', 30, 130), word('2', 55, 130), word('3', 80, 130), word('5', 105, 130)]}]


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.docs = extraction_documents()
        self.docs['extraction.json']['layout']['anchor_pattern'] = 'Tally:'
        self.docs['extraction.json']['fields'][1]['pattern'] = r'Count:\s*(\d+)'
        self.pack = self.make_pack(self.docs)

    def make_pack(self, docs, name='pack'):
        root = self.root / name
        root.mkdir(exist_ok=True)
        for filename, data in docs.items():
            path = root / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding='utf-8')
        return cp.load_pack(root)

    def test_independent_supplier_pack_extracts_without_supplier_code(self):
        bundle, meta = engine.extract_pages(pages(), packs=[self.pack])
        self.assertEqual(bundle['pack']['id'], 'org.example-test')
        self.assertEqual(bundle['pack']['digest'], self.pack.digest)
        self.assertEqual(bundle['sheets']['Records'][1], ['p1-c1-b1', '1', '', '00001', '5'])
        self.assertEqual(len(bundle['sheets']['Details']) - 1, 8)
        source = bundle['sources']['Records'][0][4]
        self.assertEqual(source['raw_text'], '5')
        self.assertEqual(source['parsed_value'], 5)
        self.assertEqual(source['normalized_value'], 5)
        self.assertEqual(source['rule_id'], 'count')
        self.assertTrue(meta['recognition'][0]['matched'])

    def test_auto_ambiguity_stays_generic_manual_override_is_explicit(self):
        other_docs = copy.deepcopy(self.docs)
        other_docs['manifest.json']['id'] = 'org.other'
        other = self.make_pack(other_docs, 'other')
        bundle, meta = engine.extract_pages(pages(), packs=[self.pack, other])
        self.assertIsNone(bundle)
        self.assertIn('Multiple', meta['warnings'][0])
        bundle, _ = engine.extract_pages(pages(), pack_id='org.other@1.2.3', packs=[self.pack, other])
        self.assertEqual(bundle['pack']['id'], 'org.other')

    def test_latest_version_selected_without_silently_rewriting_old_results(self):
        newer_docs = copy.deepcopy(self.docs)
        newer_docs['manifest.json']['version'] = '1.10.0'
        newer = self.make_pack(newer_docs, 'newer')
        bundle, _ = engine.extract_pages(pages(), packs=[self.pack, newer])
        self.assertEqual(bundle['pack']['version'], '1.10.0')
        old, _ = engine.extract_pages(pages(), pack_id='org.example-test@1.2.3', packs=[self.pack, newer])
        self.assertEqual(old['pack']['version'], '1.2.3')

    def test_unsupported_generic_missing_and_disabled_choices(self):
        unsupported = copy.deepcopy(pages())
        unsupported[0]['words'][0]['text'] = 'Unsupported'
        bundle, meta = engine.extract_pages(unsupported, packs=[self.pack])
        self.assertIsNone(bundle)
        # Falling back to generic must say which pack came closest and why it
        # missed, not degrade silently.
        self.assertTrue(any('No content pack recognized' in w for w in meta['warnings']))
        self.assertTrue(any(self.pack.recognition['all'][0] in w for w in meta['warnings']))
        with self.assertRaisesRegex(ValueError, 'supported layout') as failure:
            engine.extract_pages(unsupported, self.pack.id, packs=[self.pack])
        # A bare "unsupported layout" is a dead end; name the rule that failed
        # and the usual causes, since the evidence is already computed.
        message = str(failure.exception)
        self.assertIn(self.pack.recognition['all'][0], message)
        self.assertIn('Organize PDF', message)
        self.assertIn('OCR', message)
        with self.assertRaisesRegex(ValueError, 'missing or disabled'):
            engine.extract_pages(pages(), 'org.missing', packs=[self.pack])
        bundle, _ = engine.extract_pages(pages(), 'generic', packs=[self.pack])
        self.assertIsNone(bundle)
        with self.assertRaisesRegex(ValueError, 'profile requires'):
            engine.extract_pages(pages(), 'generic', 'org.profile', packs=[self.pack])

    def test_a_pack_that_misses_names_the_pack_that_matches(self):
        # Choosing another supplier's pack is the usual cause; say which pack fits.
        docs = copy.deepcopy(self.docs)
        docs['manifest.json'].update(id='org.dimension', name='Dimension bundle tallies')
        docs['recognition.json']['all'] = [r'(?i)\bDIMENSION\s+MILLING\b', r'(?i)\bTotal\s+Pieces\b']
        dimension = self.make_pack(docs, 'dimension')
        with self.assertRaises(ValueError) as failure:
            engine.extract_pages(pages(), dimension.id, packs=[self.pack, dimension])
        message = str(failure.exception)
        self.assertIn('Not found on its closest page: “DIMENSION MILLING”; “Total Pieces”.', message)
        self.assertIn(f'This document matches {self.pack.name} instead: choose that pack, or Auto.', message)
        self.assertNotIn('Organize PDF', message)

    def test_rules_read_as_the_text_they_look_for(self):
        for pattern, shown in ((r'(?i)\bBundle\s*#', '“Bundle #”'), (r'(?i)Tally\s*:', '“Tally:”'),
                               (r'(?im)^Packing[ \t]+List[ \t]*$', '“Packing List”'),
                               (r'Total\s+Adj\.\s*BFT', '“Total Adj. BFT”'),
                               (r'(?i)\bPieces\b.*\bFootage\b', None), (r'Sawm[iIlL]+s', None),
                               (r'\d+ pcs', None)):
            with self.subTest(pattern=pattern):
                self.assertEqual(engine._rule_text(pattern), shown or pattern)  # None: shown as written.

    def test_profile_normalization_preserves_original_and_provenance(self):
        docs = profile_documents()
        docs['profile.json'] = {'base_pack': self.pack.id, 'name': 'Receiving', 'columns': [
            {'field': 'tally_id', 'label': 'Supplier tally', 'mapping': {'00001': 'INTERNAL-001'}},
            {'field': 'count', 'label': 'Pieces'}]}
        profile = self.make_pack(docs, 'profile')
        bundle, _ = engine.extract_pages(pages(), profile_id=profile.id, packs=[self.pack, profile])
        self.assertEqual(bundle['sheets']['Receiving'][1], ['INTERNAL-001', '5'])
        self.assertEqual(bundle['sheets']['Records'][1][3], '00001')
        self.assertEqual(bundle['sources']['Receiving'][0][0]['raw_text'], '00001')
        self.assertEqual(bundle['sources']['Receiving'][0][0]['normalized_value'], 'INTERNAL-001')
        self.assertEqual(bundle['sources']['Records'][0][3]['normalized_value'], '00001')
        before = copy.deepcopy(bundle['original_raw'])
        bundle['sheets']['Raw extraction'][1][-1] = 'edited'
        self.assertEqual(bundle['original_raw'], before)

    def test_profiles_reject_unknown_fields_wrong_base_and_sheet_collisions(self):
        for setting, value in [('base_pack', 'org.other'), ('name', 'Records'), ('name', 'Raw extraction')]:
            docs = profile_documents()
            docs['profile.json'] = {'base_pack': self.pack.id, 'name': 'Receiving',
                                   'columns': [{'field': 'tally_id', 'label': 'ID'}]}
            docs['profile.json'][setting] = value
            with self.assertRaises(ValueError):
                profile = self.make_pack(docs, 'profile')
                engine.extract_pages(pages(), profile_id=profile.id, packs=[self.pack, profile])
        profile = self.make_pack(profile_documents(), 'profile')
        profile.profile['base_pack'] = self.pack.id
        with self.assertRaisesRegex(ValueError, 'unknown extracted field'):
            engine.extract_pages(pages(), profile_id=profile.id, packs=[self.pack, profile])

    def test_automatic_rule_failure_preserves_generic_escape_hatch(self):
        with patch('packengine.parse_pages', side_effect=ValueError('Rule timed out')):
            bundle, meta = engine.extract_pages(pages(), packs=[self.pack])
            self.assertIsNone(bundle)
            self.assertIn('Rule timed out', meta['warnings'][0])
            with self.assertRaisesRegex(ValueError, 'Rule timed out'):
                engine.extract_pages(pages(), self.pack.id, packs=[self.pack])
        with patch('packengine.search', side_effect=ValueError('Regex timeout')):
            bundle, meta = engine.extract_pages(pages(), packs=[self.pack])
            self.assertIsNone(bundle)
            self.assertIn('Regex timeout', meta['recognition'][0]['error'])
            self.assertIn('Regex timeout', meta['warnings'][0])

    def test_portable_ids_reserved_sheets_and_rule_array_limits(self):
        for identifier in ('con', 'org.example.', 'org..example'):
            documents = copy.deepcopy(self.docs)
            documents['manifest.json']['id'] = identifier
            with self.assertRaises(ValueError):
                self.make_pack(documents)
        documents = copy.deepcopy(self.docs)
        documents['schemas/records.json']['name'] = 'Raw extraction'
        with self.assertRaisesRegex(ValueError, 'reserved'):
            self.make_pack(documents)
        documents = copy.deepcopy(self.docs)
        documents['recognition.json']['any'] = ['Example'] * 257
        with self.assertRaisesRegex(ValueError, '256'):
            self.make_pack(documents)

    def test_required_fields_invalid_values_and_bounded_input(self):
        documents = copy.deepcopy(self.docs)
        documents['extraction.json']['fields'][1].update(required=True, pattern=r'Count: (\S+)')
        pack = self.make_pack(documents)
        data = pages()
        data[0]['words'][2]['text'] = '5?'
        bundle = engine.parse_pages(data, pack)
        self.assertIn('not an unambiguous integer', bundle['sheets']['Records'][1][2])
        self.assertEqual(bundle['sheets']['Records'][1][-1], '5?')
        data[0]['words'][2]['text'] = ''
        bundle = engine.parse_pages(data, pack)
        self.assertIn('Count missing', bundle['sheets']['Records'][1][2])
        with self.assertRaisesRegex(ValueError, 'dimensions'):
            engine.parse_pages([dict(pages()[0], width=float('nan'))], pack)
        with patch('packengine.RULE_BUDGET', -1), self.assertRaisesRegex(ValueError, 'budget'):
            engine.parse_pages(pages(), pack)

    def test_document_subprocess_uses_installed_pack_and_preserves_schema(self):
        # Synthetic PDF generated locally; no customer documents or extra PDF
        # generation dependency is required for this subprocess regression.
        from PyQt6.QtCore import QMarginsF, QSizeF
        from PyQt6.QtGui import QFont, QPageSize, QPainter, QPdfWriter
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        path = self.root / 'synthetic.pdf'
        writer = QPdfWriter(str(path))
        writer.setResolution(72)
        writer.setPageSize(QPageSize(QSizeF(612, 792), QPageSize.Unit.Point))
        writer.setPageMargins(QMarginsF(0, 0, 0, 0), writer.pageLayout().Unit.Point)
        painter = QPainter(writer)
        painter.setFont(QFont('Helvetica', 6))
        for w in pages()[0]['words']:
            painter.drawText(int(w['x0']), int(w['bottom']), w['text'])
        painter.end()
        del writer
        install_root = self.root / 'installed'
        cp.install_pack(self.pack.root, root=install_root)
        with patch.dict(os.environ, {'SUMMIT_PACK_PATH': str(install_root),
                                      'XDG_DATA_HOME': str(self.root / 'userdata')}):
            from pdftotable import extract_in_subprocess
            output = extract_in_subprocess(str(path), pack_id=self.pack.id + '@' + self.pack.version)
            bundle = json.loads(Path(output + '.extraction.json').read_text())
            self.assertEqual(bundle['pack']['digest'], self.pack.digest)
            self.assertEqual(bundle['sheets']['Records'][1][3:], ['00001', '5'], bundle['sheets']['Raw extraction'])
            self.assertEqual(bundle['primary_sheet'], 'Records')
        app.processEvents()

    def test_packing_list_also_emits_a_bundle_tally_sheet(self):
        root = pack_root()
        if root is None or not (root / 'turman-mercer-packing-list').is_dir():
            self.skipTest('Separate content-pack repository unavailable')
        pack = cp.load_pack(root / 'turman-mercer-packing-list')
        fixtures = json.loads((pack.root / 'tests' / 'synthetic-tallies-pages.json').read_text())
        bundle = engine.parse_pages(fixtures, pack)
        name = pack.extraction['tally_sheet']['name']
        # Default: one sheet per bundle, each with its details then its printed grid.
        self.assertEqual(list(bundle['sheets']), [pack.records['name'], 'Tally 86101', 'Tally 86102',
                                                  'Tally 86103', 'Raw extraction'])
        # Tally pages feed the detail sheets, never extra bundle rows.
        self.assertEqual(len(bundle['sheets'][pack.records['name']]) - 1, 3)
        sheet = bundle['sheets']['Tally 86101']
        self.assertEqual(sheet[0][:2], ['Bundle ID', '86101'])
        labels = [row[0] for row in sheet]
        for field in ('Sort code', 'Species', 'Thickness', 'Grade', 'Inspector', 'Pieces', 'Total BF'):
            self.assertIn(field, labels)
        grid = labels.index('Length')
        self.assertEqual(sheet[grid][:3], ['Length', 'Grade', '6"'])
        self.assertEqual(sheet[grid][-1], 'BF')
        self.assertEqual([sheet[grid + 1][0], sheet[grid + 1][2], sheet[grid + 1][-1]], ['8', '3', '12'])
        # sources[r] is table row r (sheet row r + 1, under the Bundle ID header), as on every
        # sheet, so selecting a cell outlines its own spot on the PDF, not the cell above's.
        sources = bundle['sources']['Tally 86101']
        self.assertEqual(len(sources), len(sheet) - 1)
        self.assertEqual([sources[grid][c]['text'] for c in (0, 2, -1)], ['8', '3', '12'])
        self.assertTrue(bundle[engine.TALLY_SOURCES_ALIGNED])
        # The headingless continuation page was read, so no unrecognized warning.
        self.assertFalse(any(w.startswith('Page 3:') for w in bundle['warnings']))

        combined = engine.parse_pages(fixtures, pack, options={'tally_layout': 'single'})
        self.assertEqual(list(combined['sheets']), [pack.records['name'], name, 'Raw extraction'])
        rows = combined['sheets'][name]
        self.assertEqual([r[1] for r in rows if r[0] == 'Bundle ID'], ['86101', '86102', '86103'])
        self.assertTrue(all(len(r) == len(rows[0]) for r in rows))
        sources = combined['sources'][name]
        self.assertEqual(len(sources), len(rows) - 1)
        for values, line in zip(rows[1:], sources):
            if not any(values):  # spacer rows have no PDF spot
                self.assertEqual(line, [None] * len(values))
            elif values[0].isdigit():  # a grid row's length cell outlines that length
                self.assertEqual(line[0]['text'], values[0])
        self.assertEqual(engine.pack_option(pack, 'tally_layout', {'tally_layout': 'bogus'}), 'per_bundle')

        # The Summit profile's sheets also come before the raw evidence: its packing list
        # first, then the Bundle Tallies it builds from the pack's own per-bundle sheets.
        profile = cp.load_pack(root / 'summit-packing-list')
        engine.apply_profile(bundle, profile)
        tallies = profile.profile['tally_sheet']['name']
        self.assertEqual(list(bundle['sheets']), [profile.profile['name'], tallies, pack.records['name'],
                                                  'Tally 86101', 'Tally 86102', 'Tally 86103',
                                                  'Bundle Data', 'Raw extraction'])
        self.assertEqual(bundle['sheet_roles'][tallies], 'main')
        self.assertEqual(bundle['profile']['tally_sheet'], tallies)

    def test_tally_subtables_survive_garbled_headers_and_split_rows(self):
        import time
        import supplemental_tallies as st

        def word(text, x, top, conf=95.):
            return dict(text=text, x0=x, x1=x + max(6, 5 * len(text)), top=top, bottom=top + 8,
                        confidence=conf)

        def row(top, *items):
            return [word(t, x, top) for x, t in items]

        words = [*row(20, (250, 'Multiple'), (295, 'Bundle'), (334, 'Tally')),
                 # Subtable 1: legible header; a cell read 4 pt above its row.
                 *row(50, (93, 'Bundle'), (115, "ID'"), (126, '86101')),
                 *row(60, (404, 'Pieces:'), (430, '5'), (505, 'BFT'), (521, '30')),
                 *row(70, (57, 'Length'), (99, 'Grade'), (200, '6"'), (240, '8"'), (540, 'Bft')),
                 *row(78, (240, '2')),
                 *row(82, (58, '8'), (118, 'FAS'), (200, '3'), (540, '30')),
                 # Subtable 2: header garbled beyond recognition.
                 *row(120, (93, 'Bundie'), (115, 'ID:'), (126, '86102')),
                 *row(130, (404, 'Pieces'), (430, '4'), (505, 'BFT.'), (521, '24')),
                 *row(140, (57, 'Mongth'), (117, 'SmelD'), (200, 'ey'), (540, 'B')),
                 *row(152, (58, '9'), (118, 'FAS'), (200, '1'), (240, '1'), (540, '9')),
                 *row(162, (58, '10'), (118, 'FAS'), (200, '2'), (540, '15'))]
        config = dict(name='Bundle Tallies', bundle_pattern=r'(?i)\bBund[li]e[ \t]*[i1l]?d\b[.:;]?',
                      grid_pattern=r'(?im)^[ \t]*L[eo]ngth\b')
        _, rows, _, used = st.tally_sheet([dict(width=612, height=792, words=words)], config,
                                          time.monotonic() + 10, ['86101', '86102'])
        self.assertEqual(used, {1})
        by = {}
        for r in rows:
            by.setdefault(r[1], []).append(r)
        self.assertEqual(set(by), {'86101', '86102'})  # ID' still yields the printed ID
        # The split cell joined its row, so counts and BF match the printed totals.
        first = by['86101']
        self.assertEqual(sorted((r[4], r[5]) for r in first), [('6"', '3'), ('8"', '2')])
        self.assertTrue(all(r[-1] == '' for r in first), first)
        # The garbled header does not lose the block; rows reconcile with BFT 24.
        second = by['86102']
        self.assertEqual(sorted({(r[2], r[6]) for r in second}), [('10', '15'), ('9', '9')])
        self.assertFalse(any('differs from printed BFT' in r[-1] for r in second))

    def test_goodfellow_fixture_runner_and_company_profile(self):
        from testsamples import pack_root
        root = pack_root()
        if root is None:
            self.skipTest('Separate content-pack repository unavailable')
        results = engine.test_pack(root / 'goodfellow-tallies')
        self.assertEqual(len(results), 2)
        pack = cp.load_pack(root / 'goodfellow-tallies')
        profile = cp.load_pack(root / 'example-receiving-profile')
        fixtures = json.loads((pack.root / 'tests' / 'synthetic-pages.json').read_text())
        bundle, _ = engine.extract_pages(fixtures, profile_id=profile.id, packs=[pack, profile])
        self.assertEqual(bundle['sheets']['Receiving'][1][2], 'HM')
        self.assertEqual(bundle['sheets']['Tallies'][1][7], 'HARD MAPLE')
        self.assertEqual(bundle['profile']['digest'], profile.digest)


if __name__ == '__main__':
    unittest.main()
