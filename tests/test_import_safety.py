"""Regressions: a failed import must not leave the previous document's data,
and OCR must never write over the original PDF."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtWidgets import QApplication, QMessageBox
from gui import MainWindow
from ocrpdf import OCRProcessor, ocr_output_path
from testsamples import reference_pdf


class OCROutputPathTests(unittest.TestCase):
    def test_uppercase_extension_gets_a_separate_output(self):
        self.assertEqual(Path(ocr_output_path('/scans/REPORT.PDF')), Path('/scans/REPORT_ocr.pdf'))
        self.assertEqual(Path(ocr_output_path('/scans/report.Pdf')), Path('/scans/report_ocr.pdf'))

    def test_only_the_file_name_changes(self):
        self.assertEqual(Path(ocr_output_path('/data.pdf.d/scan.pdf')), Path('/data.pdf.d/scan_ocr.pdf'))
        self.assertEqual(Path(ocr_output_path('/x/a.pdf.pdf')), Path('/x/a.pdf_ocr.pdf'))

    def test_refuses_to_overwrite_the_input(self):
        with tempfile.TemporaryDirectory() as folder:
            original = Path(folder) / 'SCAN.PDF'
            original.write_bytes(b'%PDF-1.4 original')
            with self.assertRaisesRegex(ValueError, 'overwrite the original'):
                OCRProcessor(str(original), str(original))
            # Same file through another spelling of the path.
            with self.assertRaisesRegex(ValueError, 'overwrite the original'):
                OCRProcessor(str(original), str(Path(folder) / '.' / 'SCAN.PDF'))
            self.assertEqual(original.read_bytes(), b'%PDF-1.4 original')

    def test_output_hardlink_to_original_is_rejected_at_run_time(self):
        with tempfile.TemporaryDirectory() as folder:
            original = Path(folder) / 'SCAN.PDF'
            original.write_bytes(b'%PDF-1.4 original')
            processor = OCRProcessor(str(original))
            try:
                os.link(original, processor.output_path)
            except OSError as exc:
                self.skipTest(f'Hard links are unavailable: {exc}')
            with patch('ocrpdf.subprocess.run') as run:
                with self.assertRaisesRegex(ValueError, 'overwrite the original'):
                    processor.run()
                run.assert_not_called()
            self.assertEqual(original.read_bytes(), b'%PDF-1.4 original')

    @unittest.skipUnless(os.environ.get('SUMMIT_RUN_OCR_TESTS') == '1', 'Opt-in real OCR integration test')
    def test_actual_ocr_preserves_uppercase_input(self):
        sample = reference_pdf('packing_list', 'olympic.pdf')
        if sample is None:
            self.skipTest('Sample PDF not available')
        with tempfile.TemporaryDirectory() as folder:
            original = Path(folder) / 'SCAN.PDF'
            before = sample.read_bytes()
            original.write_bytes(before)
            output = Path(OCRProcessor(str(original)).run())
            self.assertEqual(output.name, 'SCAN_ocr.pdf')
            self.assertTrue(output.is_file())
            self.assertGreater(output.stat().st_size, 0)
            self.assertEqual(original.read_bytes(), before)

    def test_ocr_writes_beside_and_leaves_original_untouched(self):
        with tempfile.TemporaryDirectory() as folder:
            original = Path(folder) / 'SCAN.PDF'
            original.write_bytes(b'%PDF-1.4 original')
            processor = OCRProcessor(str(original))
            with patch('ocrpdf.subprocess.run') as run:
                run.return_value.returncode = 0
                output = processor.run()
            command = run.call_args.args[0]
            self.assertEqual(Path(output).name, 'SCAN_ocr.pdf')
            self.assertEqual(command[-2:], [str(original), output])
            self.assertEqual(original.read_bytes(), b'%PDF-1.4 original')


class FailedImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = MainWindow()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.dispose)
        self.window.set_rows([['Item', 'Qty'], ['Boards', '12']], remember=False)
        self.window.set_rows([['Item', 'Qty'], ['Boards', '13']])  # leaves an undo entry
        self.window.current_csv_path = '/old/previous.csv'
        self.window.current_savefile = '/old/previous.summitfc'
        self.window.unsaved_changes = True

    def dispose(self):
        self.window.unsaved_changes = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def assert_previous_document_gone(self):
        self.assertEqual(self.window.rows, [])
        self.assertEqual(self.window.table.rowCount(), 0)
        self.assertIsNone(self.window.current_csv_path)
        self.assertIsNone(self.window.current_savefile)
        self.assertFalse(self.window.undo_stack)  # Undo cannot restore old data
        self.assertFalse(self.window.redo_stack)

    def test_unreadable_pdf_restores_previous_document_identity_and_edits(self):
        broken = Path(self.temp.name) / 'broken.pdf'
        broken.write_bytes(b'%PDF-1.4 truncated')
        previous = [row[:] for row in self.window.rows]
        # PDFs are staged by the organizer, which warns about an unreadable file;
        # unanswered, that modal dialog blocked the whole test run.
        with patch('pdforganizer.QMessageBox.warning') as warning, \
                patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Discard):
            self.window.open_path(str(broken))
        warning.assert_called_once()
        self.assertEqual(self.window.rows, previous)
        self.assertEqual(self.window.current_csv_path, '/old/previous.csv')
        self.assertEqual(self.window.current_savefile, '/old/previous.summitfc')
        self.assertTrue(self.window.unsaved_changes)
        self.assertIsNone(self.window.current_pdf_path)
        self.assertFalse(self.window.organizer.staged_path())

    def test_failed_extraction_does_not_restore_previous_table(self):
        with patch('gui.QMessageBox.critical'), patch('gui.QMessageBox.question'):
            self.window._reset_document_data()
            self.window._worker_error('Extraction failed: table extraction crashed')
        self.assert_previous_document_gone()

    def test_unreadable_csv_restores_previous_document(self):
        broken = Path(self.temp.name) / 'broken.csv'
        broken.write_bytes(b'\xff\xfe\x00bad')
        previous = [row[:] for row in self.window.rows]
        with patch('gui.QMessageBox.critical'), patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Discard):
            self.window.open_path(str(broken))
        self.assertEqual(self.window.rows, previous)
        self.assertEqual(self.window.current_savefile, '/old/previous.summitfc')
        self.assertTrue(self.window.unsaved_changes)


if __name__ == '__main__':
    unittest.main()
