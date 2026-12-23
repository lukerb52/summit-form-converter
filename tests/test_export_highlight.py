"""Export step → Highlight cells marked ✓: Excel and PDF shade ✓ cells only while it is ticked."""
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from openpyxl import load_workbook
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

import gui


def marked_document():
    flagged = {'page': 1, 'bbox': [10, 20, 30, 40], 'text': '12', 'issues': ['Ambiguous OCR']}
    return {'version': 1, 'kind': 'synthetic', 'sheets': {'Tallies': [['Count'], ['12'], ['5']]},
            'sources': {'Tallies': [[flagged], [None]]}}


class HighlightOptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = QSettings(str(Path(self.temp.name) / 'settings.ini'), QSettings.Format.IniFormat)
        self.window = self.make_window()
        self.window._set_extraction(marked_document())

    def make_window(self):
        with patch('gui.QSettings', return_value=self.settings):
            window = gui.MainWindow()
        self.addCleanup(self.dispose, window)
        return window

    def dispose(self, window):
        window.unsaved_changes = False
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def shaded(self):
        """(Excel, PDF): is the ✓ cell '12' highlighted in each export?"""
        path = Path(self.temp.name) / 'out.xlsx'
        self.window._write_excel(str(path))
        excel = load_workbook(path)['Tallies']['A2'].fill.fgColor.rgb[-6:] == gui.RECHECK_FILL
        with patch('exporters.print_html') as printer:
            self.window._write_pdf(str(Path(self.temp.name) / 'out.pdf'))
        html = printer.call_args.args[0]
        pdf = f'#{gui.RECHECK_FILL}' in re.search(r'<td style="([^"]*)">12</td>', html).group(1)
        return excel, pdf

    def test_unticking_exports_marked_cells_without_the_highlight(self):
        option = self.window.export_highlight_checks
        self.assertTrue(option.isChecked())  # exports highlight ✓ cells unless the user says not to
        self.assertEqual(self.shaded(), (True, True))
        option.setChecked(False)
        self.assertEqual(self.shaded(), (False, False))
        # Only the files change: the marks stay in the document and on the Edit table.
        self.assertEqual(self.window.extraction_bundle['sheet_rechecks']['Tallies'], [[True], [False]])
        self.assertEqual(self.window.table.item(0, 0).background().color().name().upper(),
                         f'#{gui.RECHECK_FILL}')
        # Remembered for the next document and the next session.
        later = self.make_window()
        self.assertFalse(later.export_highlight_checks.isChecked())
        option.setChecked(True)
        self.assertEqual(self.shaded(), (True, True))

    def test_the_unticked_box_shows_in_the_dark_theme(self):
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QStyle, QStyleOptionButton
        w, box = self.window, self.window.export_highlight_checks
        w.setStyleSheet(gui.STYLE)  # Fusion drew an unticked box in the dark background colour
        w.navigation.setCurrentRow(w.EXPORT_STEP)
        w.show()
        QTest.qWaitForWindowExposed(w)
        box.setChecked(False)
        self.app.processEvents()
        image = box.grab().toImage()
        option = QStyleOptionButton()
        box.initStyleOption(option)
        area = box.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, box)
        background = image.pixelColor(box.width() - 2, box.height() // 2).lightness()
        contrast = max(abs(image.pixelColor(x, y).lightness() - background)
                       for x in range(area.left(), area.right() + 1) for y in range(area.top(), area.bottom() + 1))
        self.assertGreater(contrast, 60)


if __name__ == '__main__':
    unittest.main()
