import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from importfile import PDFChecker
from filetools import open_file


class OpenFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.sample = Path(self.temp.name) / 'sample.pdf'
        self.sample.write_bytes(b'%PDF-1.4 synthetic launcher fixture')

    def test_linux_default_viewer_receives_absolute_path(self):
        relative = Path(os.path.relpath(self.sample))
        with (
            patch("filetools.platform.system", return_value="Linux"),
            patch("filetools.subprocess.run") as run,
        ):
            result = open_file(str(relative))
        expected = str(relative.resolve())
        run.assert_called_once_with(["xdg-open", expected], check=True)
        self.assertEqual(result, expected)

    def test_missing_file_is_rejected_before_launch(self):
        with self.assertRaises(FileNotFoundError):
            open_file("missing-document.pdf")

    def test_launcher_failure_is_actionable(self):
        source = self.sample
        with (
            patch("filetools.platform.system", return_value="Linux"),
            patch(
                "filetools.subprocess.run",
                side_effect=subprocess.CalledProcessError(3, "xdg-open"),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "Failed to open"):
                open_file(str(source))
    def test_mixed_pdf_requires_ocr_but_text_only_pdf_does_not(self):
        with patch.object(PDFChecker, "_page_text_flags", return_value=[True, False, True]):
            self.assertTrue(PDFChecker("mixed.pdf").needs_ocr())
        with patch.object(PDFChecker, "_page_text_flags", return_value=[True, True]):
            self.assertFalse(PDFChecker("text.pdf").needs_ocr())


if __name__ == "__main__":
    unittest.main()
