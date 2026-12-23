"""Bundle tally sheets: every cell's PDF source is its own, in projects saved before the fix too.

The first row of a tally sheet (a bundle's "Bundle ID" line) is the table's header. Its
sources used to be listed first, so each cell showed, and was flagged from, the PDF
spot of the cell above it.
"""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication

import gui
import packengine as engine
from savefile import ProjectFile

SHEET = 'Bundle Tallies'
LOW = 'OCR confidence 40: compare with original scan'


def source(text, top, **extra):
    return {'page': 2, 'bbox': [10.0, float(top), 40.0, float(top + 6)], 'text': text, 'issues': [], **extra}


def table(label_issues=()):
    """One printed bundle tally as supplemental_tallies reads it: details, then its grid."""
    label = source('Bundle ID: 86101 Species: ELM Grade: FAS', 100, confidence=55,
                   issues=list(label_issues))
    return dict(page=2, bundle_id='86101', pieces=5, board_feet=22, label_source=label, issues=[],
                reconciled=True,
                fields={'sort_code': 'E1', 'species': 'ELM', 'thickness': '4/4', 'grade': 'FAS',
                        'inspector': 'VT'},
                grid=dict(header=['Length', '6"', '8"', 'BF'], header_source=source('Length 6" 8" BF', 120),
                          rows=[dict(values=['8', '3', '', '12'], issues=[],
                                     sources=[source('8', 130), source('3', 130, confidence=40), None,
                                              source('12', 130)]),
                                dict(values=['10', '', '2', '10'], issues=[],
                                     sources=[source('10', 140), None, source('2', 140), source('10', 140)])]))


def tally_bundle(sources_of):
    """A Turman packing-list extraction whose tally sheet's sources come from sources_of(origins)."""
    block = engine._tally_block(table())
    rows = [values for values, _ in block]
    return {'version': 1, 'kind': 'content_pack', 'pack': {'id': 'org.turman.packing-list'},
            'summary': 'Found 1 summary rows', 'warnings': [],
            'sheets': {SHEET: rows}, 'sources': {SHEET: sources_of([origins for _, origins in block])},
            'schemas': {SHEET: [dict(id=f'c{i}', label=label, type='text') for i, label in enumerate(rows[0])]},
            'sheet_roles': {SHEET: 'extra'}}


class TallySourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = QSettings(str(Path(self.temp.name) / 'settings.ini'), QSettings.Format.IniFormat)
        with patch('gui.QSettings', return_value=self.settings):
            self.window = gui.MainWindow()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.window.unsaved_changes = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_a_header_issue_moves_to_the_first_detail_row(self):
        origins = [origins for _, origins in engine._tally_block(table(['OCR engines disagree']))]
        body = engine.tally_body_sources(origins)
        self.assertEqual(len(body), len(origins) - 1)
        self.assertEqual(body[0][1]['issues'], ['OCR engines disagree'])  # Sort code, read from that line
        self.assertEqual(origins[1][1]['issues'], [])  # the input is left as it was
        name, rows, sources = next(engine.tally_sheets([table()], SHEET, 'single', set()))
        self.assertEqual((name, len(sources)), (SHEET, len(rows) - 1))

    def test_selecting_a_tally_cell_shows_its_own_pdf_spot(self):
        w = self.window
        w._set_extraction(tally_bundle(engine.tally_body_sources))
        rows = w.extraction_bundle['sheets'][SHEET]
        grid = [row[0] for row in rows].index('8') - 1  # table row of the first grid row
        self.assertEqual(w.table.item(grid, 1).data(Qt.ItemDataRole.UserRole)['text'], '3')
        w.table.setCurrentCell(grid, 1)
        self.assertIn('rect=(10.0, 130.0, 40.0, 136.0)', w.reference_viewer.text())
        # Only the low-confidence cells are ticked: the label's details and the '3', not the
        # blank spacer or the grid heading below them.
        marks = w.extraction_bundle['sheet_rechecks'][SHEET]
        self.assertEqual([r for r, line in enumerate(marks) if any(line)], [*range(8), grid])
        self.assertEqual(marks[grid], [False, True, False, False])
        self.assertIsNone(w.table.item(grid, 2).data(Qt.ItemDataRole.UserRole))  # blank: no spot

    def test_projects_saved_before_the_fix_are_realigned_when_opened(self):
        # The old layout: the header's sources first, scan marks taken from them, then the
        # user cleared one mark (Grade) and ticked one cell (the 6" heading) by hand.
        bundle = tally_bundle(list)
        gui._mark_scan_checks(bundle)
        marks = bundle['sheet_rechecks'][SHEET]
        rows = bundle['sheets'][SHEET]
        grid = [row[0] for row in rows].index('8') - 1
        self.assertTrue(marks[grid + 1][1] and marks[8][1])  # shown one row low, on the spacer too
        marks[3][1] = False
        marks[grid - 1][1] = True
        old_id = f'{SHEET}:{grid + 1}:1:{LOW}'
        csv_path = Path(self.temp.name) / 'data.csv'
        csv_path.write_text('Bundle ID,86101\nSort code,E1\n', encoding='utf-8')
        project = str(Path(self.temp.name) / 'old.summitfc')
        ProjectFile(csv_path=str(csv_path), state={
            'extraction_bundle': bundle, 'active_sheet': SHEET,
            'guided_review': {'regions': [], 'decisions': {old_id: 'kept', 'grid:2:86101': 'resolved'}},
        }).save(project)

        w = self.window
        with patch('gui.QMessageBox.critical') as error:
            self.assertTrue(w.load_project(project))
        self.assertFalse(error.called, error.call_args)
        loaded = w.extraction_bundle
        sources = loaded['sources'][SHEET]
        self.assertEqual(len(sources), len(rows) - 1)
        self.assertEqual([sources[grid][c]['text'] for c in (0, 1, 3)], ['8', '3', '12'])
        self.assertEqual(w.table.item(grid, 1).data(Qt.ItemDataRole.UserRole)['text'], '3')
        marks = loaded['sheet_rechecks'][SHEET]
        self.assertTrue(marks[grid][1])  # the scan's mark moved to the '3' it is about
        self.assertFalse(marks[grid + 1][1] or marks[8][1])  # …and off the cells below
        self.assertFalse(marks[3][1])  # the user's own choices stay on their cells
        self.assertTrue(marks[grid - 1][1])
        self.assertTrue(loaded[engine.TALLY_SOURCES_ALIGNED])
        # A Source checks decision follows its item to the new row.
        self.assertEqual(w.guided_review.state['decisions'],
                         {f'{SHEET}:{grid}:1:{LOW}': 'kept', 'grid:2:86101': 'resolved'})
        # Done once: the realigned project is never shifted again.
        before = gui.deepcopy(loaded)
        self.assertEqual(gui._realign_tally_sources(loaded, {'decisions': {}}), {'decisions': {}})
        self.assertEqual(loaded, before)


if __name__ == '__main__':
    unittest.main()
