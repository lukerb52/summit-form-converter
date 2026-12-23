"""Focused, offscreen checks for Step 3 review guidance (no OCR required)."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import unittest
from html import escape
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QWidget, QListWidgetItem

import guidedocr
import reviewguide
from guidedreview import GuidedReview, FINDING_HELP, MODE_HELP


class PdfStub(QObject):
    guideClicked = pyqtSignal(int, object, str)
    regionDrawn = pyqtSignal(int, object)
    drawing = False


class ReviewGuidanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = QWidget()
        self.window.pdf_view = PdfStub(self.window)
        self.window.source_pdf_path = 'fixture.pdf'
        self.window.current_pdf_path = None
        self.review = GuidedReview(self.window)
        self.review.resize(940, 650)
        self.review.show()
        self.app.processEvents()

    def tearDown(self):
        self.review.close()
        self.window.close()
        self.review.deleteLater()
        self.window.deleteLater()
        self.app.processEvents()

    def test_numbered_workflow_and_collapsed_reference(self):
        text = self.review.workflow.text()
        for step in ('1.', '2.', '3.', 'Confirm value', 'F8', 'original PDF stays untouched'):
            self.assertIn(step, text)
        self.assertTrue(self.review.help_text.isHidden())
        self.review.help_toggle.click()
        self.app.processEvents()
        self.assertFalse(self.review.help_text.isHidden())
        self.assertGreater(self.review.body.verticalScrollBar().maximum(), 0)
        self.review.body.ensureWidgetVisible(self.review.help_toggle)
        self.app.processEvents()
        point = self.review.help_toggle.mapTo(self.review.body.viewport(), self.review.help_toggle.rect().center())
        self.assertTrue(self.review.body.viewport().rect().contains(point))
        self.review.help_toggle.click()
        self.assertTrue(self.review.help_text.isHidden())

    def test_mode_explanations_and_existing_drawing_signal(self):
        for mode, guidance in MODE_HELP.items():
            self.review.mode.setCurrentIndex(mode)
            self.assertEqual(self.review.tool_hint.text(), guidance)
            self.assertEqual(self.window.pdf_view.drawing, bool(mode))
        self.assertIn('does not repair digits', MODE_HELP[3])
        self.assertIn('does not calculate', MODE_HELP[5])

    def test_each_actual_finding_category_has_contextual_guidance(self):
        issues = ['missing value', 'total mismatch', 'confidence uncertain', 'unclear text']
        bundle = {'sources': {'Sheet': [[{'issues': issues, 'confidence': 60}]]},
                  'warnings': ['Check page completeness']}
        findings = guidedocr.findings(bundle)
        self.assertEqual({item['kind'] for item in findings}, set(FINDING_HELP))
        for item in findings:
            self.review.items = [item]
            self.review.list.blockSignals(True)
            self.review.list.clear()
            self.review.list.addItem(QListWidgetItem(item['message']))
            self.review.list.setCurrentRow(0)
            self.review.list.blockSignals(False)
            self.review.update_view()
            shown = self.review.detail_text.text() + self.review.what_to_do.text()
            _meaning, action = reviewguide.message_help(item['message'], FINDING_HELP[item['kind']])
            self.assertIn(escape(action), shown)
            if item['kind'] != 'ambiguous':
                self.assertNotIn('Summit flagged this value for checking', shown)


if __name__ == '__main__':
    unittest.main()
