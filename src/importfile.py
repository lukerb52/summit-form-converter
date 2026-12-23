from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtPdf import QPdfDocument
from PyQt6.QtWidgets import QFileDialog

class ImportPDF(QObject):
    file_selected = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)

    def import_pdf(self):
        file_path, _ = QFileDialog.getOpenFileName(
                None,
                "Select PDF File",
                "",
                "PDF Files (*.pdf)"
                )

        if file_path:
            self.file_selected.emit(file_path)


class PDFChecker:
    """Inspect the text layer on every PDF page.

    OCRmyPDF's ``--skip-text`` works per page, so a mixed PDF should be sent
    through OCR once: it preserves text pages and OCRs only image-only pages.
    There is no page-selection task for the user.
    """

    def __init__(self, pdf_path):
        self.pdf_path = pdf_path

    def _page_text_flags(self):
        document = QPdfDocument(None)
        error = document.load(self.pdf_path)
        if error != QPdfDocument.Error.None_:
            document.close()
            raise RuntimeError(f"Qt could not open the PDF ({error.name}).")
        try:
            return [bool(document.getAllText(page).text().strip()) for page in range(document.pageCount())]
        finally:
            document.close()

    def text_page_count(self):
        return sum(self._page_text_flags())

    def needs_ocr(self):
        return any(not has_text for has_text in self._page_text_flags())

    def has_text(self):
        """True only when *every* page already has a usable text layer."""
        return not self.needs_ocr()

class ImportTEX(QObject):
    file_selected = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)

    def import_tex(self):
        file_path, _ = QFileDialog.getOpenFileName(
                None,
                "Select TEX File",
                "",
                "TEX Files (*.tex)"
                )
        if file_path:
            self.file_selected.emit(file_path)

class ImportCSV(QObject):
    file_selected = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)

    def import_csv(self):
        file_path, _ = QFileDialog.getOpenFileName(
                None,
                "Select CSV File",
                "",
                "CSV Files (*.csv)"
                )
        if file_path:
            self.file_selected.emit(file_path)
