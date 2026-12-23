"""PDF -> table navigation uses coordinates, not repeated text searches."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtCore import QPointF, QSizeF, Qt
from PyQt6.QtGui import QPageSize, QPainter, QPdfWriter
from PyQt6.QtPdfWidgets import QPdfView
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication
from source_navigation import source_cell_at


def origin(page=1, box=(50, 40, 70, 60), text='12', **extra):
    return {'page': page, 'bbox': list(box), 'text': text, **extra}


def bundle():
    return {'sheets': {'Data': [['Amount'], ['12'], ['12']]},
            'sources': {'Data': [[origin()], [origin(2)]]},
            'schemas': {'Data': [{'id': 'amount', 'label': 'Amount'}]},
            'summary': 'Fixture', 'warnings': []}


class LookupTests(unittest.TestCase):
    def test_repeated_values_are_disambiguated_by_page(self):
        data = bundle()
        self.assertEqual(source_cell_at(data, 0, 60, 50)[:3], ('Data', 0, 0))
        self.assertEqual(source_cell_at(data, 1, 60, 50)[:3], ('Data', 1, 0))
        self.assertIsNone(source_cell_at(data, 2, 60, 50))

    def test_tighter_source_beats_broad_summary(self):
        data = bundle()
        data['sheets']['Summary'] = [['Description'], ['12']]
        data['sources']['Summary'] = [[origin(box=(0, 0, 300, 300))]]
        self.assertEqual(source_cell_at(data, 0, 60, 50, 'Summary')[:3], ('Data', 0, 0))

    def test_duplicated_grid_provenance_selects_value_not_id_or_label(self):
        data = {'sheets': {'Detail': [['Record ID', 'Row label (raw)', 'Value (raw)', 'Review'],
                                     ['record-1', '12', '12', 'Check value']]},
                'sources': {'Detail': [[origin(rule_id='grid.geometry') for _ in range(4)]]},
                'schemas': {'Detail': [{'id': name} for name in ('record_id', 'row_label', 'value', 'review')]}}
        self.assertEqual(source_cell_at(data, 0, 60, 50)[:3], ('Detail', 0, 2))

    def test_real_fields_preferred_to_raw_evidence(self):
        data = bundle()
        data['sheets']['Raw extraction'] = [['Text'], ['12']]
        data['sources']['Raw extraction'] = [[origin()]]
        self.assertEqual(source_cell_at(data, 0, 60, 50, 'Raw extraction')[0], 'Data')

    def test_active_sheet_breaks_ties(self):
        data = bundle()
        data['sheets']['Other'] = copy.deepcopy(data['sheets']['Data'])
        data['sources']['Other'] = copy.deepcopy(data['sources']['Data'])
        self.assertEqual(source_cell_at(data, 0, 60, 50, 'Other')[0], 'Other')

    def test_blank_space_and_missing_or_invalid_sources_do_not_guess(self):
        data = bundle()
        self.assertIsNone(source_cell_at(data, 0, 150, 150))
        self.assertIsNone(source_cell_at(None, 0, 60, 50))
        for bad in (None, {}, {'page': 1, 'bbox': [0, 0, float('nan'), 60]},
                    {'page': 1, 'bbox': [70, 60, 50, 40]}, {'page': 1.5, 'bbox': [50, 40, 70, 60]}):
            data['sources']['Data'][0] = [bad]
            self.assertIsNone(source_cell_at(data, 0, 60, 50))

    def test_small_click_tolerance_and_exact_hit_precedence(self):
        data = bundle()
        self.assertIsNotNone(source_cell_at(data, 0, 49, 50))
        self.assertIsNone(source_cell_at(data, 0, 45, 50))

    def test_real_dimension_values_map_to_value_column(self):
        report = Path(__file__).resolve().parents[2] / '.sim' / 'dimension-probe-report.json'
        if not report.exists():
            self.skipTest('Dimension probe report unavailable')
        data = json.loads(report.read_text())
        column = next(i for i, field in enumerate(data['schemas']['Bundle detail']) if field['id'] == 'value')
        for row in (0, 20, 100):
            source = data['sources']['Bundle detail'][row][column]
            x0, y0, x1, y1 = source['bbox']
            hit = source_cell_at(data, int(source['page']) - 1, (x0+x1)/2, (y0+y1)/2, 'Bundles')
            self.assertEqual(hit[:3], ('Bundle detail', row, column))


class PdfClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from gui import MainWindow
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        pdf = Path(self.temp.name) / 'fixture.pdf'
        writer = QPdfWriter(str(pdf))
        writer.setResolution(72)
        writer.setPageSize(QPageSize(QSizeF(300, 300), QPageSize.Unit.Point))
        painter = QPainter(writer)
        painter.drawText(50, 55, '12')
        writer.newPage()
        painter.drawText(50, 55, '12')
        painter.end()
        del writer
        self.window = MainWindow()
        self.addCleanup(self.dispose)
        self.window.resize(1400, 900)
        self.window.show()
        self.window.source_pdf_path = str(pdf)
        self.window._load_pdf_view(str(pdf))
        self.window._set_extraction(bundle())
        self.window.navigation.setCurrentRow(self.window.EDIT_STEP)
        self.view = self.window.pdf_view
        self.view.setZoomMode(QPdfView.ZoomMode.Custom)
        self.view.setZoomFactor(1)
        QTest.qWait(60)

    def dispose(self):
        self.window.unsaved_changes = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def click_position(self, page=0):
        self.view.pageNavigator().jump(page, QPointF(0, 0))
        QTest.qWait(40)
        self.view.set_source_region(page, (50, 40, 70, 60))
        rect = self.view.source_rect()
        self.assertFalse(rect.isNull())
        return rect.center().toPoint()

    def test_normal_click_selects_and_scrolls_to_table_cell(self):
        point = self.click_position()
        spy = QSignalSpy(self.view.valueClicked)
        with patch.object(self.window, '_jump_to_source') as jump:
            QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=point)
            QTest.qWait(30)
        self.assertEqual(len(spy), 1)
        self.assertEqual((self.window.table.currentRow(), self.window.table.currentColumn()), (0, 0))
        self.assertTrue(self.window.table.item(0, 0).isSelected())
        self.assertIn('Selected Data', self.window.pdf_match_label.text())
        jump.assert_not_called()  # reverse selection does not bounce the PDF

    def test_clicks_still_map_at_different_zoom_levels(self):
        for zoom in (.7, 1.6):
            with self.subTest(zoom=zoom):
                self.view.setZoomFactor(zoom)
                self.window.table.setCurrentCell(1, 0)
                self.window._source_request = None
                point = self.click_position()
                QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=point)
                self.assertEqual(self.window.table.currentRow(), 0)

    def test_blank_click_keeps_selection_and_explains_no_link(self):
        self.window.table.setCurrentCell(1, 0)
        self.window._select_cell_from_pdf(0, QPointF(200, 200))
        self.assertEqual(self.window.table.currentRow(), 1)
        self.assertIn('No linked table cell', self.window.statusBar().currentMessage())

    def test_removed_source_is_not_revived_by_reverse_selection(self):
        # Manual edits deliberately invalidate a cell's old provenance.
        item = self.window.table.item(0, 0)
        item.setData(Qt.ItemDataRole.UserRole, None)
        self.window.table.setCurrentCell(1, 0)
        self.window._select_cell_from_pdf(0, QPointF(60, 50))
        self.assertEqual(self.window.table.currentRow(), 1)
        self.assertIn('No linked table cell', self.window.statusBar().currentMessage())

    def test_second_page_with_same_value_selects_second_row(self):
        point = self.click_position(1)
        QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual(self.window.table.currentRow(), 1)

    def test_drawing_and_modifier_clicks_never_select_cells(self):
        point = self.click_position()
        spy = QSignalSpy(self.view.valueClicked)
        self.view.drawing = True
        QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual(len(spy), 0)
        self.view.drawing = False
        for modifier in (Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.ControlModifier):
            QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, modifier, pos=point)
        self.assertEqual(len(spy), 0)

    def test_drag_does_not_select_a_cell(self):
        point = self.click_position()
        spy = QSignalSpy(self.view.valueClicked)
        QTest.mousePress(self.view.viewport(), Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseRelease(self.view.viewport(), Qt.MouseButton.LeftButton, pos=point + QPointF(30, 0).toPoint())
        self.assertEqual(len(spy), 0)

    def test_switches_sheet_and_step_without_changing_data(self):
        data = bundle()
        data['sheets']['Other'] = [['Amount'], ['9']]
        data['sources']['Other'] = [[origin(box=(150, 40, 170, 60), text='9')]]
        self.window._set_extraction(data)
        self.window.navigation.setCurrentRow(self.window.EXPORT_STEP)
        original = copy.deepcopy(data['sheets'])
        self.window._select_cell_from_pdf(0, QPointF(160, 50))
        self.assertEqual(self.window.active_sheet, 'Other')
        self.assertEqual(self.window.navigation.currentRow(), self.window.EDIT_STEP)
        self.assertTrue(self.window.table.item(0, 0).isSelected())
        self.assertEqual(data['sheets'], original)


if __name__ == '__main__':
    unittest.main()
