"""Grouping, plain-language help and drawing steps for Step 3 (no display needed)."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from unittest.mock import patch

import reviewguide
from guidedreview import FINDING_HELP


def finding(i, message, sheet='Bundle detail', page=1, kind='ambiguous'):
    return dict(id=f'{sheet}:{i}:{message}', kind=kind, message=message, sheet=sheet, row=i, column=0, page=page)


class GroupingTests(unittest.TestCase):
    def test_findings_group_per_page_and_keep_every_member(self):
        items = [finding(1, 'Non-numeric row label'), finding(2, 'Unreadable column label'),
                 finding(3, 'Non-numeric row label'), finding(4, 'Non-numeric row label', page=2),
                 dict(id='warning', kind='document_warning', message='Check completeness')]
        groups = reviewguide.group_findings(items)
        self.assertEqual([g['members'] for g in groups], [[0, 1, 2], [3], [4]])
        self.assertEqual(sorted(m for g in groups for m in g['members']), [0, 1, 2, 3, 4])
        breakdown = reviewguide.group_breakdown(items, groups[0]['members'])
        self.assertEqual(breakdown, [('Non-numeric row label', 2), ('Unreadable column label', 1)])

    def test_regions_are_never_grouped(self):
        items = [dict(id='a', message='text region', region={'kind': 'text'}),
                 dict(id='b', message='text region', region={'kind': 'text'})]
        self.assertEqual(len(reviewguide.group_findings(items)), 2)

    def test_dimension_findings_become_a_short_list(self):
        import json
        from pathlib import Path
        import guidedocr
        report = Path(__file__).resolve().parents[2] / '.sim' / 'dimension-probe-report.json'
        if not report.exists():
            self.skipTest('Dimension probe report unavailable')
        items = guidedocr.findings(json.loads(report.read_text()))
        groups = reviewguide.group_findings(items)
        self.assertEqual(sum(len(g['members']) for g in groups), len(items))
        # 463 raw flags across 14 bundles collapse to about one grid check per bundle.
        self.assertLessEqual(len(items), 20)
        self.assertEqual(sum(bool(i.get('grid')) for i in items), 14)


class GuidanceTests(unittest.TestCase):
    def test_every_extractor_message_has_specific_help(self):
        generic = reviewguide.message_help('something unknown')
        for message in ['Non-numeric row label', 'Unreadable column label', 'Ambiguous column alignment',
                        'Ambiguous row alignment', 'Non-numeric OCR token', 'Detail grid contains uncertain tokens',
                        'Grid axes ambiguous \u2014 verify raw grid tokens',
                        'Piece count reconciliation unavailable \u2014 verify detail grid',
                        'Total BFT missing or unreadable', 'OCR confidence 40: compare with original scan']:
            with self.subTest(message=message):
                self.assertNotEqual(reviewguide.message_help(message), generic)

    def test_drawing_steps_say_what_to_drag_around(self):
        self.assertIn('one value only', reviewguide.draw_steps_text(1))
        table = reviewguide.draw_steps_text(2)
        for phrase in ('first column heading', 'last data row', 'dotted border', 'P/C'):
            self.assertIn(phrase, table)
        self.assertIn('does not fix numbers', reviewguide.draw_steps_text(3))
        self.assertEqual(reviewguide.draw_steps_text(0), '')

    def test_short_message_never_cuts_silently(self):
        long = 'Piece count reconciliation unavailable \u2014 verify detail grid and more words'
        self.assertTrue(reviewguide.short_message(long, 40).endswith('\u2026'))
        self.assertEqual(reviewguide.short_message('short'), 'short')


class PanelGroupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import tempfile
        from pathlib import Path
        from gui import MainWindow
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        pdf = Path(self.temp.name) / 'source.pdf'
        pdf.write_bytes(b'%PDF-1.4 synthetic')
        self.window = MainWindow()
        self.window.source_pdf_path = str(pdf)
        self.window.active_sheet = 'Bundle detail'
        self.panel = self.window.guided_review
        self.addCleanup(self.dispose)

    def dispose(self):
        self.window.unsaved_changes = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def load(self, items):
        self.panel.state = {'identity': None, 'decisions': {}, 'regions': [], 'acceptance': None}
        self.panel.bind()
        with patch('guidedocr.findings', return_value=items):
            self.panel.refresh()

    def test_group_navigation_and_individual_decisions(self):
        items = [finding(1, 'Non-numeric row label'), finding(2, 'Non-numeric row label'),
                 finding(3, 'Unreadable column label', page=2)]
        self.load(items)
        self.assertEqual(self.panel.list.count(), 2)
        self.panel.list.setCurrentRow(0)
        self.assertEqual(self.panel.selected()['row'], 1)
        self.panel.step_member(1)
        self.assertEqual(self.panel.selected()['row'], 2)
        self.panel.resolve()  # marks row 2 only
        decisions = self.panel.state['decisions']
        self.assertIn(items[1]['id'], decisions)
        self.assertNotIn(items[0]['id'], decisions)

    def test_mark_group_requires_confirmation(self):
        from PyQt6.QtWidgets import QMessageBox
        items = [finding(i, 'Non-numeric row label') for i in (1, 2, 3)]
        self.load(items)
        self.panel.list.setCurrentRow(0)
        with patch('guidedreview.QMessageBox.question', return_value=QMessageBox.StandardButton.No):
            self.panel.resolve_group()
        self.assertFalse(self.panel.state['decisions'])
        with patch('guidedreview.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes):
            self.panel.resolve_group()
        self.assertEqual(set(self.panel.state['decisions']), {i['id'] for i in items})

    def test_detail_shows_meaning_and_action(self):
        self.load([finding(1, 'Unreadable column label')])
        self.panel.list.setCurrentRow(0)
        text = self.panel.what_to_do.text()
        self.assertIn('What it means', text)
        self.assertIn('What to do', text)
        self.assertIn('Header row', text)

    def test_draw_button_switches_to_text_tool_with_steps(self):
        self.load([finding(1, 'Non-numeric OCR token')])
        self.panel.list.setCurrentRow(0)
        self.panel.start_drawing()
        self.assertEqual(self.panel.mode.currentIndex(), 1)
        self.assertIn('one value only', self.panel.draw_steps.text())


if __name__ == '__main__':
    unittest.main()
