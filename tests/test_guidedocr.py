import copy
import tempfile
import unittest
from pathlib import Path

from guidedocr import identity, merge_cells, validate_region, findings


class GuidedTests(unittest.TestCase):
    def test_ignore_masks_pixels_and_text_before_extraction(self):
        import fitz
        from guidedocr import masked_pdf
        from pdftotable import PDFToTable
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'synthetic.pdf')
            with fitz.open() as doc:
                p = doc.new_page(width=200, height=200)
                p.insert_text((20, 30), 'EXCLUDED')
                p.insert_text((20, 130), 'KEEP')
                doc.save(path)
            region = dict(page=0, kind='ignore', bbox=[10, 10, 150, 60])
            with masked_pdf(path, [region], 300) as masked:
                with fitz.open(masked) as doc:
                    self.assertEqual(doc[0].get_text(), '')
                    pix = doc[0].get_pixmap()
                    self.assertEqual(pix.pixel(30, 25), (255, 255, 255))
                    self.assertTrue(any(v < 200 for v in pix.samples))
            self.assertFalse(Path(masked).exists())
            converter = PDFToTable(path, table_ocr=True, ignore_regions=[region])
            def check():
                self.assertNotEqual(converter.pdf_path, path)
                with fitz.open(converter.pdf_path) as doc:
                    self.assertNotIn('EXCLUDED', doc[0].get_text())
                return [['KEEP']]
            with patch.object(converter, '_extract_rows_unmasked', side_effect=check):
                self.assertEqual(converter.extract_rows(), [['KEEP']])
            self.assertEqual(converter.pdf_path, path)

    def test_header_and_totals_preserve_text_with_row_roles(self):
        import fitz
        from guidedocr import retry
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'roles.pdf')
            with fitz.open() as doc:
                doc.new_page(width=200, height=200)
                doc.save(path)
            modes = []
            def recognize(image, budget, psm=6):
                modes.append(psm)
                return [dict(text='TOTAL A1', confidence=90)]
            result = retry(path, dict(page=0, kind='table', bbox=[10, 10, 190, 190],
                           rows=[100], columns=[], header_rows=[0], totals_rows=[-1]),
                           recognize=recognize)
            self.assertEqual(modes, [7, 6])
            self.assertEqual(result['row_roles'], ['header', 'totals'])
            self.assertEqual(result['rows'], [['TOTAL A1'], ['TOTAL A1']])

    def test_patch_preserves_outside_and_no_duplicates(self):
        before = [['A', 'B'], ['old', 'outside'], ['next', 'stay']]
        result = merge_cells(before, before, [['new']], (1, 0))
        self.assertEqual(result, [['A', 'B'], ['new', 'outside'], ['next', 'stay']])
        self.assertEqual(merge_cells(result, result, [['new']], (1, 0)), result)

    def test_manual_conflicts_atomic(self):
        before = [['A', 'B'], ['old', 'outside']]
        current = copy.deepcopy(before)
        current[1][1] = 'manual'
        with self.assertRaisesRegex(ValueError, 'conflict'):
            merge_cells(current, before, [['new', 'overwrite']], (1, 0))
        self.assertEqual(current[1], ['old', 'manual'])
        with self.assertRaisesRegex(ValueError, 'conflict'):
            merge_cells(before, before, [['new']], (1, 0), {(1, 0)})

    def test_validation(self):
        base = dict(page=0, kind='table', bbox=[10, 20, 80, 90], rows=[40], columns=[30])
        self.assertEqual(validate_region(base, 100, 100), base)
        for changes in [dict(bbox=[80, 20, 10, 90]), dict(bbox=[0, 0, float('nan'), 2]),
                        dict(columns=[30, 20]), dict(rows=[95]), dict(page=True)]:
            with self.assertRaises(ValueError):
                validate_region(dict(base, **changes), 100, 100)

    def test_identity_archive(self):
        from savefile import ProjectFile
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / 'synthetic.pdf'
            pdf.write_bytes(b'synthetic identity only')
            state = dict(identity=identity(pdf), regions=[dict(page=0, kind='ignore', bbox=[1, 2, 3, 4])],
                         decisions={'a': 'rejected'})
            archive = Path(tmp) / 'test.summitfc'
            ProjectFile(pdf_path=str(pdf), state={'guided_review': state}).save(archive)
            project = ProjectFile.load(archive)
            self.assertEqual(project.state['guided_review'], state)
            self.assertEqual(identity(project.pdf_path), state['identity'])
            pdf.write_bytes(b'changed')
            self.assertNotEqual(identity(pdf), state['identity'])

    def test_findings_not_completeness(self):
        bundle = dict(sources={'S': [[dict(page=1, bbox=[1, 2, 3, 4], confidence=42,
                                          issues=['Missing required field', 'Total mismatch'])]]})
        items = findings(bundle)
        self.assertEqual({i['kind'] for i in items}, {'required_missing', 'reconciliation', 'ocr_confidence'})
        self.assertTrue(all(i.get('bbox') for i in items))


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import fitz
            cls.fitz = fitz
        except ImportError as exc:
            raise unittest.SkipTest(str(exc))

    def test_mixed_layer_rotation_and_cancel(self):
        import io
        from PIL import Image
        from guidedocr import retry
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'synthetic.pdf')
            doc = self.fitz.open()
            page = doc.new_page(width=200, height=300)
            image = io.BytesIO()
            Image.new('RGB', (100, 100), 'white').save(image, format='PNG')
            page.insert_image(page.rect, stream=image.getvalue())
            page.insert_text((20, 30), 'partial digital layer')
            page.set_rotation(90)
            doc.save(path)
            doc.close()
            calls = []
            def recognize(image, budget, psm=6):
                calls.append(image.size)
                return [dict(text='scan', confidence=81)]
            region = dict(page=0, kind='table', bbox=[0, 0, 300, 200], columns=[150], rows=[100])
            result = retry(path, region, recognize=recognize)
            self.assertEqual(result['rows'], [['scan', 'scan'], ['scan', 'scan']])
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[0], (730, 486))
            with self.assertRaisesRegex(RuntimeError, 'cancelled'):
                retry(path, region, cancel=lambda: True, recognize=recognize)
            from tableocr import extract
            _, _, diagnostics = extract(path, recognize=recognize)
            self.assertTrue(any('partial digital' in w for w in diagnostics['warnings']))


    def test_florence_fallback_only_rereads_uncertain_cells_and_is_capped(self):
        import fitz
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from guidedocr import retry

        with TemporaryDirectory() as directory:
            path = str(Path(directory) / 'fallback.pdf')
            with fitz.open() as doc:
                doc.new_page(width=300, height=100)
                doc.save(path)
            region = dict(page=0, kind='table', bbox=[0, 0, 300, 100],
                          columns=[50, 100, 150, 200, 250], rows=[])
            good = [dict(text='clear', confidence=90)]
            weak = [dict(text='uncertain', confidence=45)]
            blank = []
            primary = Mock(side_effect=[good, blank, weak, weak, weak, good])

            def florence(crop, budget, psm):
                budget.call()
                return [dict(text='alternative', confidence=0)]

            fallback = Mock(side_effect=florence)
            result = retry(path, region, recognize=primary, fallback=fallback)
            self.assertEqual(primary.call_count, 6)
            self.assertEqual(fallback.call_count, 3)
            self.assertEqual(result['rows'], [['clear', 'alternative', 'alternative',
                                               'alternative', 'uncertain', 'clear']])
            self.assertIsNone(result['confidence'])
            self.assertIn('Tesseract: uncertain', result['warning'])
            self.assertIn('skipped 1', result['warning'])

            fallback = Mock(side_effect=RuntimeError('model unavailable'))
            result = retry(path, region, recognize=Mock(return_value=weak), fallback=fallback)
            fallback.assert_called_once()
            self.assertEqual(result['rows'], [['uncertain'] * 6])
            self.assertIn('kept Tesseract', result['warning'])

    def test_reread_cells_reads_each_location_and_skips_unlocated_cells(self):
        import shutil
        import fitz
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from guidedocr import reread_cells
        if not shutil.which('tesseract'):
            self.skipTest('tesseract is not installed')
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / 'cells.pdf')
            with fitz.open() as doc:
                page = doc.new_page(width=300, height=200)
                page.insert_text((40, 60), '2009008', fontsize=18)
                page.insert_text((180, 60), '1235', fontsize=18)
                doc.save(path)
            readings = reread_cells(path, {
                (0, 0): {'page': 1, 'bbox': [36, 42, 120, 64]},
                (0, 1): {'page': 1, 'bbox': [176, 42, 230, 64]},
                (0, 2): {'page': 7, 'bbox': [1, 1, 5, 5]},       # no such page: skipped
                (0, 3): {'page': 1},                             # no box: skipped
            })
        self.assertEqual(readings, {(0, 0): '2009008', (0, 1): '1235'})


class PanelTests(unittest.TestCase):
    def test_accept_undo_reject_and_identity(self):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        from gui import MainWindow
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'identity.pdf'
            path.write_bytes(b'synthetic')
            window = MainWindow()
            window.source_pdf_path = str(path)
            window.set_rows([['A', 'B'], ['old', 'outside']])
            panel = window.guided_review
            self.assertTrue(window.pages.widget(window.EDIT_STEP).isAncestorOf(window.source_checks_toggle))
            self.assertIs(window.pages.widget(window.EDIT_STEP).isAncestorOf(panel), True)
            self.assertFalse(any(type(w).__name__ == 'QDockWidget' for w in window.children()))
            window.navigation.setCurrentRow(window.EDIT_STEP)
            self.assertEqual(window.pages.currentIndex(), window.EDIT_STEP)
            window.source_checks_toggle.click()
            self.assertFalse(panel.body.isHidden())
            digest = panel.bind()
            from PyQt6.QtCore import QPointF
            guide = dict(id='guide', page=0, kind='table', bbox=[10, 10, 100, 100], rows=[], columns=[])
            panel.state['regions'].append(guide)
            panel.refresh()
            panel.list.setCurrentRow(panel.list.count()-1)
            panel.guide_clicked(0, QPointF(50, 60), 'rows')
            panel.guide_clicked(0, QPointF(40, 60), 'columns')
            self.assertEqual(guide['rows'], [60])
            self.assertEqual(guide['columns'], [40])
            saved = panel.export_state()
            panel.restore(saved)
            self.assertEqual(panel.state['regions'][0]['rows'], [60])
            panel.state['regions'] = []
            panel.refresh()
            region = dict(id='region', kind='text', page=0, bbox=[1, 2, 3, 4])
            panel.state['regions'].append(region)
            pending = dict(identity=digest, baseline=copy.deepcopy(window.rows), target=(1, 0),
                           sheet=window.active_sheet, region=region,
                           result=dict(rows=[['scan']], warning='Review'))
            panel.pending = copy.deepcopy(pending)
            panel.accept()
            self.assertEqual(window.rows[1], ['scan', 'outside'])
            panel.undo()
            self.assertEqual(window.rows[1], ['old', 'outside'])
            window.rows[1][0] = 'manual'
            panel.pending = copy.deepcopy(pending)
            with patch.object(panel, 'error') as error:
                panel.accept()
                self.assertTrue(error.called)
            self.assertEqual(window.rows[1][0], 'manual')
            panel.reject()
            self.assertEqual(panel.state['decisions']['region'], 'rejected')
            saved = panel.export_state()
            panel.restore(saved)
            self.assertEqual(panel.state['regions'], [region])
            path.write_bytes(b'other document')
            panel.bind()
            self.assertFalse(panel.state['regions'])
            window.unsaved_changes = False
            window.close()


class CoordinateTests(unittest.TestCase):
    def test_displayed_pdf_point_roundtrip_and_gaps(self):
        from PyQt6.QtWidgets import QApplication
        from PyQt6.QtPdf import QPdfDocument
        from PyQt6.QtPdfWidgets import QPdfView
        from PyQt6.QtCore import QPointF, QRectF
        from PyQt6.QtGui import QPdfWriter, QPainter
        from pdfsourceview import SourcePdfView
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'draw.pdf')
            writer = QPdfWriter(path)
            painter = QPainter(writer)
            writer.newPage()
            painter.end()
            document = QPdfDocument(None)
            document.load(path)
            view = SourcePdfView()
            view.setDocument(document)
            view.setPageMode(QPdfView.PageMode.MultiPage)
            view.resize(500, 350)
            view.setZoomFactor(1.4)
            view.show()
            app.processEvents()
            view.verticalScrollBar().setValue(230)
            for page in (0, 1):
                size = document.pagePointSize(page)
                view.set_source_region(page, (0, 0, size.width(), size.height()))
                rect = view.source_rect()
                point = QPointF(rect.left() + rect.width() * .3, rect.top() + rect.height() * .4)
                hit = view.page_hit(point)
                self.assertEqual(hit[0], page)
                self.assertAlmostEqual(hit[1].x(), size.width() * .3)
                self.assertAlmostEqual(hit[1].y(), size.height() * .4)
                reverse = QRectF(QPointF(80, 90), QPointF(10, 20)).normalized()
                self.assertEqual([reverse.left(), reverse.top(), reverse.right(), reverse.bottom()], [10, 20, 80, 90])
                if page == 0:
                    gap = QPointF(rect.center().x(), rect.bottom() + view.pageSpacing() / 2)
                    self.assertIsNone(view.page_hit(gap))
            self.assertIsNone(view.page_hit(QPointF(-10, -10)))
            view.close()
            document.close()


if __name__ == '__main__':
    unittest.main()
