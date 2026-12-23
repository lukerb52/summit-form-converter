"""The Summit packing-list profile reads any pack's bundles, generic tables and CSVs."""
import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

from contentpacks import _validate, load_pack
import packengine as engine
from packinglist import match_bundle_columns

PACKS = next((path for path in (Path(__file__).resolve().parents[2] / name / 'packs'
                                for name in ('sfp_content_packs', 'sfp-content-packs')) if path.is_dir()), None)
SUMMIT = PACKS / 'summit-packing-list' if PACKS else None

BUNDLE_FIELDS = ['record_id', 'bundle_id', 'supplier', 'material', 'grade', 'treatment', 'thickness',
                 'piece_count', 'board_feet', 'page', 'review']
BUNDLE_ROWS = [['p1', 'D1', 'MILL', 'W OAK', '1 COM', 'KILN DRIED', '4/4', '120', '1240', '1', ''],
               ['p2', 'D2', 'MILL', 'W OAK', '1 COM', 'KILN DRIED', '4/4', '118', '', '2',
                'Total BFT missing or unreadable'],
               ['p3', 'D3', 'MILL', 'R OAK', '2 COM', 'KILN DRIED', '5/4', '90', '980', '3', '']]


def pack_bundle(rows=BUNDLE_ROWS, fields=BUNDLE_FIELDS):
    """A pack's extraction whose rows give the bundle fields by field ID."""
    return {'version': 1, 'kind': 'content_pack', 'pack': {'id': 'org.example.mill'},
            'primary_sheet': 'Bundles', 'warnings': [],
            'schemas': {'Bundles': [{'id': field, 'label': field.title(), 'type': 'text'} for field in fields]},
            'sheets': {'Bundles': [[field.title() for field in fields], *copy.deepcopy(rows)]},
            'sources': {'Bundles': [[{'page': 1, 'text': value, 'bbox': [1, 2, 3, 4]} for value in row]
                                    for row in rows]}}


def generic_bundle(rows):
    return {'version': 1, 'kind': 'generic', 'summary': 'Table', 'sources': {}, 'warnings': [],
            'sheets': {'Data': copy.deepcopy(rows), 'Camelot raw': [['Column 1'], ['x']]}}


TABLE = [['Bundle #', 'Species', 'Thick', 'Grade', 'Lengths', 'BF', 'Pcs', 'Notes'],
         ['A1', 'Ash', '4/4', 'FAS', '8-10', '1,000', '50', ''],
         ['A2', 'Ash', '4/4', 'FAS', '10', '900', '40', 'Total looks short'],
         ['', '', '', '', '', '', '', ''],
         ['Bundle #', 'Species', 'Thick', 'Grade', 'Lengths', 'BF', 'Pcs', 'Notes'],
         ['B7', 'Oak', '8/4', '1C', '12', '1,234', '20', ''],
         ['', 'Ash', '4/4', 'FAS', '', '700', '', 'ID unreadable'],
         ['Total', '', '', '', '', '3,834', '110', '']]


@unittest.skipUnless(SUMMIT and SUMMIT.is_dir(), 'Summit packing-list content pack not checked out')
class AnyPackPackingListTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.profile = load_pack(SUMMIT)
        cls.sheet = cls.profile.profile['name']

    def report(self, bundle):
        return bundle['sheets'][self.sheet]

    def test_profile_reads_any_bundle_pack_by_field_id(self):
        self.assertEqual(self.profile.profile['base_pack'], '*')
        bundle = engine.apply_profile(pack_bundle(), self.profile)
        report = self.report(bundle)
        self.assertEqual(report[0], ['Count', 'Bundle #', 'Thickness', 'Species', 'Grade', 'Status', 'BF', 'M³'])
        bundle_ids = [row[1] for row in report if row[0] == '1' and row[1]]
        self.assertEqual(sorted(bundle_ids), ['D1', 'D2', 'D3'])
        # A missing BF stays visibly missing; it is not worked out from anything else.
        d2 = next(row for row in report if row[1] == 'D2')
        self.assertEqual(d2[6], 'Not available')
        self.assertEqual(bundle['sheets']['Bundle Data'][2][0], 'D2')
        # Read by field ID, nothing was guessed, so there is no column note.
        self.assertNotIn('source', bundle['profile'])
        self.assertEqual(bundle['warnings'], [])

    def test_chosen_columns_never_drop_a_bundle_for_a_note_elsewhere(self):
        bundle = pack_bundle()
        columns = {field: BUNDLE_FIELDS.index(field) for field in
                   ('bundle_id', 'material', 'grade', 'treatment', 'thickness', 'board_feet')}
        engine.apply_profile(bundle, self.profile, sheet='Bundles', columns=columns)
        self.assertEqual([row[0] for row in bundle['sheets']['Bundle Data'][1:]], ['D1', 'D2', 'D3'])
        self.assertIn("reads 'Bundles'", bundle['profile']['source']['note'])

    def test_generic_table_is_read_by_exact_headings(self):
        bundle = engine.apply_table_profile(generic_bundle(TABLE), self.profile.id, [self.profile])
        data = bundle['sheets']['Bundle Data']
        self.assertEqual([row[0] for row in data[1:]], ['A1', 'A2', 'B7', ''])
        self.assertEqual(data[2][-1], '10')
        note = bundle['warnings'][-1]
        for text in ('Bundle # → Bundle ID', 'Thick → Thickness', 'BF → Board feet',
                     'left blank: Status', 'Left out 3 blank, heading or total rows'):
            self.assertIn(text, note)
        report = self.report(bundle)
        self.assertIn('Length(s)', report[0])
        self.assertEqual(report[-1][report[0].index('BF')], '3,834')
        # The source table is untouched, its printed total row included.
        self.assertEqual(bundle['sheets']['Data'], TABLE)
        self.assertEqual(list(bundle['sheets'])[0], self.sheet)

    def test_unnamed_or_ambiguous_columns_are_reported_not_guessed(self):
        found, duplicates = match_bundle_columns(['Pack', 'Species', 'Thickness', 'BF', 'Board Feet', 'Net'])
        self.assertEqual(found['bundle_id'], 0)
        self.assertNotIn('board_feet', found)
        self.assertEqual(duplicates['board_feet'], [3, 4])
        rows = [['Pack', 'Species', 'Thickness', 'BF', 'Board Feet'], ['1', 'Ash', '4/4', '5', '6']]
        bundle = engine.apply_table_profile(generic_bundle(rows), self.profile.id, [self.profile])
        self.assertNotIn(self.sheet, bundle['sheets'])
        self.assertIn('more than one column (BF, Board Feet)', bundle['warnings'][-1])
        self.assertIn('Make Summit packing list', bundle['warnings'][-1])
        bundle = engine.apply_table_profile(generic_bundle([['Wood', 'Net'], ['Ash', '5']]),
                                            self.profile.id, [self.profile])
        self.assertIn('headed Bundle ID, Thickness, Species, Board feet', bundle['warnings'][-1])

    def test_headings_below_title_lines_are_found(self):
        titled = [['Column 1', 'Column 2', 'Column 3', 'Column 4'],
                  ['ACME LUMBER', '', '', ''], ['Load 42', '', '', ''],
                  ['Tag #', 'Species', 'Thickness', 'Footage'],
                  ['T1', 'Ash', '4/4', '500'], ['T2', 'Ash', '4/4', '700'], ['TOTAL', '', '', '1,200']]
        bundle = engine.apply_table_profile(generic_bundle(titled), self.profile.id, [self.profile])
        self.assertEqual([row[0] for row in bundle['sheets']['Bundle Data'][1:]], ['T1', 'T2'])
        self.assertEqual(bundle['profile']['source']['header_row'], 3)
        self.assertIn('Its headings are table row 3; the 3 rows above them are not read.',
                      bundle['warnings'][-1])
        self.assertIn('Left out 1 blank, heading or total row.', bundle['warnings'][-1])
        # Chosen columns read from the chosen heading row too.
        bundle = generic_bundle(titled)
        engine.apply_profile(bundle, self.profile, sheet='Data', header_row=3,
                             columns={'bundle_id': 0, 'material': 1, 'thickness': 2, 'board_feet': 3})
        self.assertEqual(len(bundle['sheets']['Bundle Data']), 3)
        with self.assertRaisesRegex(ValueError, 'heading row'):
            engine.apply_profile(generic_bundle(titled), self.profile, sheet='Data', header_row=99,
                                 columns={'bundle_id': 0, 'material': 1, 'thickness': 2, 'board_feet': 3})

    def test_chosen_columns_read_any_headings(self):
        rows = [['Tag', 'Wood', 'Size', 'Net', 'Gross'], ['77', 'Ash', '4/4', '93', '100']]
        bundle = generic_bundle(rows)
        with self.assertRaises(ValueError):
            engine.apply_profile(copy.deepcopy(bundle), self.profile)
        engine.apply_profile(bundle, self.profile, sheet='Data',
                             columns={'bundle_id': 0, 'material': 1, 'thickness': 2, 'board_feet': 3})
        self.assertEqual(bundle['sheets']['Bundle Data'][1][:2], ['77', '4/4'])
        self.assertIn('Net → Board feet', bundle['profile']['source']['note'])
        for bad in ({'bundle_id': 0, 'material': 0, 'thickness': 2, 'board_feet': 3},
                    {'bundle_id': 0, 'material': 1, 'thickness': 2, 'board_feet': 9},
                    {'bundle_id': 0, 'material': 1, 'thickness': 2, 'net': 3}):
            with self.assertRaises(ValueError):
                engine.apply_profile(generic_bundle(rows), self.profile, sheet='Data', columns=bad)

    def test_failure_leaves_the_extraction_unchanged(self):
        bundle = pack_bundle(fields=[field if field != 'board_feet' else 'net' for field in BUNDLE_FIELDS])
        before = copy.deepcopy(bundle)
        with self.assertRaises(ValueError):
            engine.apply_profile(bundle, self.profile)
        self.assertEqual(bundle, before)

    def test_profile_sheets_can_be_removed_and_remade(self):
        bundle = engine.apply_table_profile(generic_bundle(TABLE), self.profile.id, [self.profile])
        bundle.setdefault('sheet_formulas', {})['Data'] = {'1,1': '=1'}
        engine.remove_profile(bundle)
        self.assertEqual(list(bundle['sheets']), ['Data', 'Camelot raw'])
        self.assertNotIn('profile', bundle)
        for key, value in bundle.items():
            if key.startswith('sheet_') and isinstance(value, dict):
                self.assertTrue(set(value) <= {'Data', 'Camelot raw'}, key)
        self.assertEqual(bundle['sheet_formulas'], {'Data': {'1,1': '=1'}})
        self.assertFalse(any('reads' in warning for warning in bundle['warnings']))
        engine.apply_profile(bundle, self.profile, sheet='Data',
                             columns={'bundle_id': 0, 'material': 1, 'thickness': 2, 'board_feet': 5})
        self.assertNotIn('Length(s)', self.report(bundle)[0])

    def test_cleared_review_marks_stay_cleared_on_the_report(self):
        bundle = pack_bundle()
        flagged = BUNDLE_FIELDS.index('board_feet')
        bundle['sources']['Bundles'][0][flagged]['issues'] = ['Low confidence']
        bundle['sources']['Bundles'][2][flagged]['issues'] = ['Low confidence']
        width = len(BUNDLE_FIELDS)
        # The user cleared row 1's check and still has row 3's ticked.
        marks = [[False] * width for _ in BUNDLE_ROWS]
        marks[2][flagged] = True
        bundle['sheet_rechecks'] = {'Bundles': marks}
        engine.apply_profile(bundle, self.profile, sheet='Bundles', columns={
            field: BUNDLE_FIELDS.index(field) for field in
            ('bundle_id', 'material', 'grade', 'treatment', 'thickness', 'board_feet')})
        report, checks = self.report(bundle), bundle['sheet_rechecks'][self.sheet]
        bf = report[0].index('BF')
        ticked = {report[r + 1][1] for r, line in enumerate(checks) if line[bf] and report[r + 1][0] == '1'}
        self.assertEqual(ticked, {'D3'})
        data_marks = bundle['sheet_rechecks']['Bundle Data']
        self.assertEqual([line[5] for line in data_marks], [False, False, True])

    def test_auto_uses_the_pack_the_profile_reads(self):
        invoice, packing = (load_pack(PACKS / name) for name in ('turman-mercer', 'turman-mercer-packing-list'))
        pages = [*json.loads((invoice.root / 'tests/synthetic-pages.json').read_text()),
                 *json.loads((packing.root / 'tests/synthetic-pages.json').read_text())]
        packs = [invoice, packing, self.profile]
        bundle, metadata = engine.extract_pages(pages, 'auto', None, packs)
        self.assertIsNone(bundle)
        self.assertIn('Multiple content packs match', metadata['warnings'][-1])
        bundle, _ = engine.extract_pages(pages, 'auto', self.profile.id, packs)
        self.assertEqual(bundle['pack']['id'], packing.id)
        self.assertIn(self.sheet, bundle['sheets'])
        self.assertIn('the one Summit Forest Products Packing List reads', bundle['warnings'][-1])

    def test_profile_never_blocks_extraction(self):
        invoice = load_pack(PACKS / 'turman-mercer')
        pages = json.loads((invoice.root / 'tests/synthetic-pages.json').read_text())
        bundle, _ = engine.extract_pages(pages, invoice.id, self.profile.id, [invoice, self.profile])
        self.assertNotIn(self.sheet, bundle['sheets'])
        self.assertIn('not made', bundle['warnings'][-1])
        self.assertEqual(engine.extract_pages([], 'generic', self.profile.id, [self.profile])[0], None)
        # A supplier profile still requires its own pack.
        supplier = replace(self.profile, profile={**self.profile.profile, 'base_pack': 'org.other'})
        with self.assertRaisesRegex(ValueError, 'requires an extraction pack'):
            engine.extract_pages([], 'generic', supplier.id, [supplier])

    def test_real_bundle_packs_feed_the_profile(self):
        expectations = {'goodfellow-tallies': ('00011', '00012', '00013'),
                        'dimension-bundle-tallies': ('A00001', 'A00002')}
        for name, bundle_ids in expectations.items():
            pack = load_pack(PACKS / name)
            with self.subTest(pack=name):
                self.assertTrue(engine.profile_reads_pack(self.profile, pack))
                pages = json.loads((pack.root / 'tests/synthetic-pages.json').read_text())
                bundle, _ = engine.extract_pages(pages, 'auto', self.profile.id, [pack, self.profile])
                report = self.report(bundle)
                self.assertEqual(sorted(row[1] for row in report if row[0] == '1' and row[1]),
                                 sorted(bundle_ids))
                self.assertNotIn('Length(s)', report[0])

    def test_validation_keeps_any_pack_to_bundle_packing_lists(self):
        documents = {'manifest.json': dict(self.profile.manifest), 'profile.json': dict(self.profile.profile)}
        _validate(copy.deepcopy(documents))
        for change in (lambda d: d['manifest.json'].pop('requires'),
                       lambda d: d['profile.json'].update(base_pack='org.summit.goodfellow-tallies'),
                       lambda d: d['profile.json'].pop('pdf_layout') and d['profile.json'].pop('group_heading'),
                       lambda d: d['profile.json'].update(columns=d['profile.json']['columns'][:-1])):
            broken = copy.deepcopy(documents)
            change(broken)
            with self.assertRaises(ValueError):
                _validate(broken)


@unittest.skipUnless(SUMMIT and SUMMIT.is_dir(), 'Summit packing-list content pack not checked out')
class MakePackingListWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.profile = load_pack(SUMMIT)

    def setUp(self):
        from gui import MainWindow
        self.window = MainWindow()
        self.addCleanup(self.window.deleteLater)
        self.window.unsaved_changes = False
        self.window._available_packs = [self.profile]

    def accept_dialog(self):
        return patch('packinglist_dialog.PackingListDialog.exec', return_value=QDialog.DialogCode.Accepted)

    def test_dialog_suggests_columns_by_field_id_then_heading(self):
        from packinglist_dialog import PackingListDialog
        dialog = PackingListDialog(pack_bundle(), [self.profile])
        self.addCleanup(dialog.deleteLater)
        profile, sheet, columns, header_row = dialog.selection()
        self.assertEqual((profile.id, sheet, header_row), (self.profile.id, 'Bundles', 0))
        self.assertEqual(columns['board_feet'], BUNDLE_FIELDS.index('board_feet'))
        self.assertEqual(dialog.problem(), '')
        dialog = PackingListDialog(generic_bundle([['Tag', 'Wood', 'Thk', 'Net'], ['1', 'Ash', '4/4', '9']]),
                                   [self.profile], active='Data')
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.columns(), {'bundle_id': 0, 'thickness': 2})
        self.assertIn('Species, Board feet', dialog.problem())
        self.assertFalse(dialog.buttons.button(dialog.buttons.StandardButton.Ok).isEnabled())
        dialog.field_boxes['material'].setCurrentIndex(dialog.field_boxes['material'].findData(1))
        dialog.field_boxes['board_feet'].setCurrentIndex(dialog.field_boxes['board_feet'].findData(3))
        self.assertTrue(dialog.buttons.button(dialog.buttons.StandardButton.Ok).isEnabled())
        titled = [['Column 1', 'Column 2', 'Column 3', 'Column 4'], ['ACME', '', '', ''],
                  ['Bundle', 'Species', 'Thick', 'BF'], ['B1', 'Ash', '4/4', '9']]
        dialog = PackingListDialog(generic_bundle(titled), [self.profile], active='Data')
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.heading_row.value(), 2)
        self.assertEqual(dialog.problem(), '')
        dialog.heading_row.setValue(0)
        self.assertIn('Bundle ID', dialog.problem())

    def test_imported_csv_becomes_a_packing_list_and_can_be_remade(self):
        self.window.set_rows(copy.deepcopy(TABLE), remember=False)
        self.assertIsNone(self.window.extraction_bundle)
        with self.accept_dialog():
            self.window.make_packing_list()
        bundle = self.window.extraction_bundle
        self.assertEqual(self.window.active_sheet, 'Summit Packing List')
        self.assertEqual(list(bundle['sheets'])[0], 'Summit Packing List')
        self.assertEqual(bundle['sheets']['Data'], TABLE)
        self.assertTrue(self.window.unsaved_changes)
        with self.accept_dialog(), patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No):
            self.window.make_packing_list()
        self.assertIs(self.window.extraction_bundle, bundle)
        with self.accept_dialog(), patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            self.window.make_packing_list()
        self.assertEqual(sorted(self.window.extraction_bundle['sheets']),
                         ['Bundle Data', 'Data', 'Summit Packing List'])

    def test_no_any_pack_profile_installed_explains_what_to_install(self):
        self.window._available_packs = []
        self.window.set_rows(copy.deepcopy(TABLE), remember=False)
        with patch.object(QMessageBox, 'information') as info:
            self.window.make_packing_list()
        self.assertIn('Summit Forest Products Packing List', info.call_args.args[2])
        self.assertIsNone(self.window.extraction_bundle)

    def test_profile_choices_follow_what_the_profile_can_read(self):
        packs = [load_pack(PACKS / name) for name in ('turman-mercer', 'goodfellow-tallies')]
        self.window._available_packs = [*packs, self.profile]
        offered = {}
        for selected in ('auto', 'generic', *(f'{p.id}@{p.version}' for p in packs)):
            offered[selected.split('@')[0]] = self.window._profile_offered(self.profile, selected)
        self.assertEqual(offered, {'auto': True, 'generic': True, 'org.summit.turman-mercer': False,
                                   'org.summit.goodfellow-tallies': True})


if __name__ == '__main__':
    unittest.main()
