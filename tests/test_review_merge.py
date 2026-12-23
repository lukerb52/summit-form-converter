"""Same-cause review flags become one decision (grid per tally, repeated value per page)."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

import guidedocr
import reviewguide

RECORD_COLUMNS = [{'id': 'tally_id', 'label': 'Tally ID'}, {'id': 'po', 'label': 'PO'}, {'id': 'grade', 'label': 'Grade'}]
DETAIL_COLUMNS = [{'id': 'tally_id', 'label': 'Tally ID'}, {'id': 'value', 'label': 'Value (raw)'}]


def src(page, issues, box=(10, 10, 20, 20)):
    return {'page': page, 'bbox': list(box), 'text': 'x', 'issues': list(issues)}


def bundle(tallies=('A1', 'A2', 'A3'), grid_cells=5, po_missing=True, page=1):
    records = [['Tally ID', 'PO', 'Grade']]
    record_sources = []
    details = [['Tally ID', 'Value (raw)']]
    detail_sources = []
    for t in tallies:
        records.append([t, '' if po_missing else '123', '182 WHITE'])
        record_sources.append([None, src(page, ['PO missing or unreadable'] if po_missing else []),
                               src(page, ['Grade contains ambiguous OCR text'])])
        for i in range(grid_cells):
            details.append([t, str(i)])
            detail_sources.append([src(page, ['Unverified grid axes'], (i, i, i + 5, i + 5)), None])
    record_sources[0][0] = src(page, ['Piece count reconciliation unavailable — verify detail grid'])
    return {'sheets': {'Tallies': records, 'Tally detail': details},
            'sources': {'Tallies': record_sources, 'Tally detail': detail_sources},
            'schemas': {'Tallies': RECORD_COLUMNS, 'Tally detail': DETAIL_COLUMNS}, 'warnings': []}


class MergeTests(unittest.TestCase):
    def test_grid_flags_become_one_item_per_tally(self):
        items = guidedocr.findings(bundle(po_missing=False))
        grids = [i for i in items if i.get('grid')]
        self.assertEqual([g['record'] for g in grids], ['A1', 'A2', 'A3'])
        self.assertIn('5 grid values flagged', grids[0]['message'])
        # Bounding box spans every flagged grid value of that tally.
        self.assertEqual(grids[0]['bbox'], [0, 0, 9, 9])
        self.assertFalse(any('Unverified grid axes' == i['message'] for i in items))

    def test_grid_consequences_fold_into_the_grid_item(self):
        items = guidedocr.findings(bundle(po_missing=False))
        a1 = next(i for i in items if i.get('grid') and i['record'] == 'A1')
        self.assertIn('Piece count reconciliation unavailable', a1['includes'])
        self.assertFalse(any('reconciliation' in i['message'].lower() and not i.get('grid') for i in items))

    def test_same_flag_and_value_across_tallies_is_one_item(self):
        items = guidedocr.findings(bundle())
        po = [i for i in items if 'PO missing' in i['message']]
        self.assertEqual(len(po), 1)
        self.assertEqual(po[0]['rows'], [1, 2, 3])
        self.assertIn('3 tallies on page 1', po[0]['message'])
        grade = [i for i in items if 'Grade' in i['message']]
        self.assertEqual(len(grade), 1)
        self.assertIn('\u201c182 WHITE\u201d', grade[0]['message'])
        # 3 grids + 1 PO + 1 grade instead of 3*5 + 3 + 3 + 1.
        self.assertEqual(len(items), 5)

    def test_different_values_stay_separate(self):
        data = bundle(po_missing=False)
        data['sheets']['Tallies'][2][2] = '1 COMMON'
        grade = [i for i in guidedocr.findings(data) if 'Grade' in i['message']]
        self.assertEqual(sorted(len(i.get('rows', [i['row']])) for i in grade), [1, 2])

    def test_single_flag_is_not_relabelled(self):
        items = guidedocr.findings(bundle(tallies=('A1',), po_missing=True))
        po = next(i for i in items if 'PO missing' in i['message'])
        self.assertEqual(po['message'], 'PO missing or unreadable')
        self.assertNotIn('rows', po)

    def test_without_record_ids_nothing_is_merged(self):
        data = bundle(po_missing=False)
        data['schemas'] = {}
        for sheet in data['sheets'].values():
            sheet[0] = ['Ref', *sheet[0][1:]]
        items = guidedocr.findings(data)
        self.assertEqual(sum('Unverified grid axes' == i['message'] for i in items), 15)

    def test_breakdown_counts_types(self):
        items = guidedocr.findings(bundle())
        group = reviewguide.group_findings(items)[0]
        breakdown = dict(reviewguide.group_breakdown(items, group['members']))
        self.assertEqual(breakdown['grid to compare'], 3)
        self.assertEqual(breakdown['PO missing or unreadable'], 1)


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from gui import MainWindow
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = QSettings(str(Path(self.temp.name) / 'settings.ini'), QSettings.Format.IniFormat)
        pdf = Path(self.temp.name) / 'source.pdf'
        pdf.write_bytes(b'%PDF-1.4 synthetic')
        with patch('gui.QSettings', return_value=self.settings):
            self.w = MainWindow()
        self.addCleanup(self.dispose, self.w)
        self.w.source_pdf_path = str(pdf)
        self.panel = self.w.guided_review

    def dispose(self, w):
        w.unsaved_changes = False
        w.close()
        w.deleteLater()
        self.app.processEvents()

    def load(self, data):
        self.w._set_extraction(data, active='Tallies')
        self.panel.state = {'identity': None, 'decisions': {}, 'regions': []}
        self.panel.bind()
        self.panel.refresh()
        self.panel.list.setCurrentRow(0)

    def test_header_counts_merged_items(self):
        self.load(bundle())
        self.assertIn('5 source checks to review', self.w.document_header.document_state.text())

    def test_old_per_cell_decisions_still_count(self):
        data = bundle(po_missing=False)
        self.load(data)
        grid = next(i for i in self.panel.items if i.get('grid'))
        self.panel.state['decisions'] = {m: 'reviewed manually' for m in grid['member_ids']}
        self.assertFalse(self.panel.is_open(grid))
        self.panel.state['decisions'][grid['member_ids'][-1]] = 'acceptance undone'
        self.assertTrue(self.panel.is_open(grid))
        self.panel.state['decisions'][grid['member_ids'][-1]] = 'accepted'
        self.assertEqual(self.panel.status(grid), 'resolved')
        del self.panel.state['decisions'][grid['member_ids'][-1]]
        self.assertTrue(self.panel.is_open(grid))

    def test_grid_item_detail_explains_one_check(self):
        self.load(bundle(po_missing=False))
        grid_index = next(i for i, it in enumerate(self.panel.items) if it.get('grid'))
        group = self.panel.current_group()
        self.panel.member_offset[group['key']] = group['members'].index(grid_index)
        self.panel.update_view()
        self.assertTrue(self.panel.selected().get('grid'))
        self.assertIn('one check', self.panel.what_to_do.text())
        self.assertIn('Also covers', self.panel.what_to_do.text())
        self.assertIn('Grid layout · Tally A1', self.panel.detail_title.text())

    def test_merged_item_lists_affected_rows(self):
        self.load(bundle())
        po_index = next(i for i, it in enumerate(self.panel.items) if 'PO missing' in it['message'])
        group = self.panel.current_group()
        self.panel.member_offset[group['key']] = group['members'].index(po_index)
        self.panel.update_view()
        self.assertIn('Affects:', self.panel.what_to_do.text())
        self.assertIn('3 tallies', self.panel.what_to_do.text())
        self.assertIn('correct each listed row', self.panel.what_to_do.text())
        self.assertNotIn('applies to each row', self.panel.what_to_do.text())

    def test_heading_button_only_for_label_issues(self):
        self.load(bundle())
        self.assertTrue(self.panel.heading_button.isHidden())

    def test_instructions_collapse_after_first_visit(self):
        self.assertFalse(self.settings.value('review_instructions_seen', False, type=bool))
        self.w.navigation.setCurrentRow(2)
        self.assertFalse(self.settings.value('review_instructions_seen', False, type=bool))
        self.w.source_checks_toggle.click()
        self.assertTrue(self.settings.value('review_instructions_seen', False, type=bool))
        self.assertFalse(self.panel.workflow.isHidden())
        from gui import MainWindow
        with patch('gui.QSettings', return_value=self.settings):
            other = MainWindow()
        self.addCleanup(self.dispose, other)
        self.assertTrue(other.guided_review.workflow.isHidden())
        other.guided_review.workflow_toggle.setChecked(True)
        self.assertFalse(other.guided_review.workflow.isHidden())

    def test_rebuild_list_moved_to_advanced(self):
        self.assertTrue(self.panel.advanced.isAncestorOf(self.panel.refresh_button))


if __name__ == '__main__':
    unittest.main()
