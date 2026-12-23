"""Geometry and rendering checks for source highlighting, independent of OCR."""
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtCore import QSizeF, Qt
from PyQt6.QtGui import QColor, QPainter, QPdfWriter, QPixmap
from PyQt6.QtPdf import QPdfDocument
from PyQt6.QtWidgets import QApplication
from pdfsourceview import SourcePdfView, SourcePreview


class SourceViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        path = str(Path(self.temp.name) / 'pages.pdf')
        writer = QPdfWriter(path)
        painter = QPainter(writer)
        painter.drawText(100, 100, 'First page')
        writer.newPage()
        painter.drawText(100, 100, 'Second page')
        painter.end()
        del writer
        self.document = QPdfDocument(None)
        self.document.load(path)
        self.view = SourcePdfView()
        self.view.resize(700, 650)
        self.view.setDocument(self.document)
        self.view.show()
        self.app.processEvents()

    def tearDown(self):
        self.view.close()
        self.view.deleteLater()
        self.app.processEvents()
        self.document.close()
        self.temp.cleanup()

    def test_document_highlight_is_painted_and_moves_with_scroll(self):
        view = self.view
        view.setZoomMode(view.ZoomMode.Custom)
        view.setZoomFactor(2)
        view.set_source_region(0, [100, 100, 160, 120])
        self.app.processEvents()
        before = view.source_rect()
        image = view.viewport().grab().toImage()
        point = before.topLeft().toPoint()
        color = image.pixelColor(point)
        self.assertEqual(color.name(), '#d88b00')
        view.horizontalScrollBar().setValue(25)
        view.verticalScrollBar().setValue(40)
        self.app.processEvents()
        after = view.source_rect()
        self.assertAlmostEqual(after.x(), before.x() - 25)
        self.assertAlmostEqual(after.y(), before.y() - 40)
        view.clear_source_region()
        self.assertTrue(view.source_rect().isEmpty())

    def test_fit_zoom_and_multipage_offsets(self):
        view = self.view
        view.setPageMode(view.PageMode.MultiPage)
        for mode in (view.ZoomMode.Custom, view.ZoomMode.FitToWidth, view.ZoomMode.FitInView):
            view.setZoomMode(mode)
            self.app.processEvents()
            view.set_source_region(0, [100, 100, 160, 120])
            first = view.source_rect()
            view.set_source_region(1, [100, 100, 160, 120])
            second = view.source_rect()
            self.assertGreater(second.y(), first.y())
            self.assertAlmostEqual(second.width(), first.width())
            self.assertGreater(first.width(), 0)
        view.setPageMode(view.PageMode.SinglePage)
        view.pageNavigator().jump(0, view.pageNavigator().currentLocation())
        self.assertTrue(view.source_rect().isEmpty())
        view.set_source_region(0, [100, 100, 160, 120])
        self.assertFalse(view.source_rect().isEmpty())

    def test_large_preview_has_no_scaled_or_clipped_image(self):
        preview = SourcePreview()
        preview.resize(440, 320)
        pixmap = QPixmap(1100, 800)
        pixmap.fill(QColor('white'))
        preview.setPixmap(pixmap)
        preview.show()
        self.app.processEvents()
        self.assertEqual(preview.pixmap().size(), pixmap.size())
        self.assertGreater(preview.view.horizontalScrollBar().maximum(), 0)
        self.assertGreater(preview.view.verticalScrollBar().maximum(), 0)
        self.assertGreaterEqual(preview.view.height(), 220)
        preview.close()
        preview.deleteLater()

    def test_the_crop_zooms_on_its_own_from_two_times(self):
        preview = SourcePreview()
        self.addCleanup(preview.deleteLater)
        seen = []
        preview.zoomChanged.connect(seen.append)
        self.assertEqual(preview.zoom(), 2.0)          # the crop starts enlarged
        self.assertEqual(preview.zoom_label.text(), '2×')
        preview.zoom_in_button.click()
        self.assertEqual(preview.zoom(), 3.0)
        self.assertEqual(preview.zoom_label.text(), '3×')
        preview.zoom_out_button.click()
        preview.zoom_out_button.click()
        self.assertEqual(preview.zoom(), 1.5)
        self.assertEqual(seen, [3.0, 2.0, 1.5])        # the window re-renders each time
        preview.zoom_label.click()                     # the label goes back to the default
        self.assertEqual(preview.zoom(), 2.0)
        for _ in range(len(preview.ZOOM_CHOICES) + 2):
            preview.zoom_in_button.click()
        self.assertEqual(preview.zoom(), preview.ZOOM_CHOICES[-1])
        self.assertFalse(preview.zoom_in_button.isEnabled())
        for _ in range(len(preview.ZOOM_CHOICES) + 2):
            preview.zoom_out_button.click()
        self.assertEqual(preview.zoom(), preview.ZOOM_CHOICES[0])
        self.assertFalse(preview.zoom_out_button.isEnabled())

    def test_a_remembered_zoom_is_used_and_odd_values_snap(self):
        self.assertEqual(SourcePreview(zoom=4.0).zoom(), 4.0)
        self.assertEqual(SourcePreview(zoom=3.3).zoom(), 3.0)   # nearest offered step
        self.assertEqual(SourcePreview(zoom=0).zoom(), SourcePreview.DEFAULT_ZOOM)


if __name__ == '__main__':
    unittest.main()
