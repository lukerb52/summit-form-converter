import os
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import (
        QPushButton, QWidget, QVBoxLayout, QHBoxLayout
        )
from PyQt6.QtPdf import QPdfDocument
from PyQt6.QtPdfWidgets import QPdfView
from PyQt6.QtCore import QThread, pyqtSignal

from filetools import open_file
from threading import Event
from processcontrol import run_process

class OCRThread(QThread):
    # Runs OCR in a separate process to prevent freezes.
    result_ready = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, input_path):
        super().__init__()
        self.input_path = input_path
        self._cancelled = Event()

    def cancel(self):
        """Request cancellation; error reports it, finished/wait marks cleanup done."""
        self._cancelled.set()
        self.requestInterruption()

    def _should_cancel(self):
        return self._cancelled.is_set() or self.isInterruptionRequested()

    def run(self):
        try:
            ocr = OCRProcessor(self.input_path)
            output_path = ocr.run(cancel=self._should_cancel)
            self.result_ready.emit(output_path)
        except Exception as e:
            self.error.emit(str(e))

def ocr_output_path(input_path):
    """`report.PDF` -> `report_ocr.pdf` beside it. Only the file name changes, so the
    extension's case and any `.pdf` in folder names cannot affect the result."""
    source = Path(input_path)
    return str(source.with_name(f"{source.stem}_ocr.pdf"))


def _same_file(first, second):
    first, second = Path(first), Path(second)
    if first.exists() and second.exists():
        return os.path.samefile(first, second)
    return os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(second))


class OCRProcessor:
    # Run OCR on a PDF using ocrmypdf.

    def __init__(self, input_path, output_path=None):
        self.input_path = input_path
        self.output_path = output_path or ocr_output_path(input_path)
        if _same_file(self.input_path, self.output_path):
            raise ValueError(f"Refusing to run OCR: the output would overwrite the original PDF ({self.input_path}).")

    def run(self, cancel=None):
        if _same_file(self.input_path, self.output_path):
            raise ValueError(f"Refusing to run OCR: the output would overwrite the original PDF ({self.input_path}).")
        command = ["ocrmypdf", "--skip-text", self.input_path, self.output_path]
        if cancel is None:
            # Preserve the synchronous processor API; QThread always passes a token.
            result = subprocess.run(command, capture_output=True, text=True)
        else:
            result = run_process(command, cancel=cancel, label='OCR')
        if result.returncode != 0:
            raise RuntimeError(f"OCR failed:\n{result.stderr}")
        return self.output_path

class OCRPage(QWidget):
    def __init__(self):
        super().__init__()

        layout = QHBoxLayout(self)

        # Button to open file dialog
        self.import_button = QPushButton("Import PDF")
        layout.addWidget(self.import_button)

        # Button to view PDF
        self.open_pdf_button = QPushButton("Open PDF in System Viewer")
        self.open_pdf_button.clicked.connect(self._open_pdf)
        self.open_pdf_button.setEnabled(False)  # only enable when a PDF is loaded
        layout.addWidget(self.open_pdf_button)

        # PDF document + viewer
        self.pdf_document = QPdfDocument(self)
        #self.pdf_view = QPdfView(self)
        #self.pdf_view.setDocument(self.pdf_document)
        #layout.addWidget(self.pdf_view)

        # Keep track of current PDF path
        self.current_pdf_path = None

    def load_pdf(self, path):
        """Store the PDF path and enable open button"""
        self.current_pdf_path = path
        self.open_pdf_button.setEnabled(True)

    def _open_pdf(self):
        if self.current_pdf_path:
            open_file(self.current_pdf_path)
