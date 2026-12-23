"""Failures before Qt can show a window must still reach the user."""
import io
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import appinfo  # noqa: F401 - imported before sys.modules is patched
import first_run  # noqa: F401
import main
import runtime_bootstrap  # noqa: F401


def fake_windows(boxes):
    user32 = SimpleNamespace(MessageBoxW=lambda owner, text, title, style: boxes.append((text, title)))
    return {'ctypes': SimpleNamespace(windll=SimpleNamespace(user32=user32))}


class StartupErrorTests(unittest.TestCase):
    def test_a_bundled_build_reports_qt_that_will_not_load(self):
        shown = []
        with patch.dict(os.environ, {'SUMMIT_INSTALL_KIND': 'frozen'}), \
                patch.dict(sys.modules, {'PyQt6.QtCore': None}), \
                patch.object(sys, 'argv', ['SummitFormConverter.exe']), \
                patch.object(main, '_show_startup_error', shown.append):
            self.assertEqual(main.main(), 1)
        self.assertEqual(len(shown), 1)
        self.assertIn('Summit could not load its Qt libraries', shown[0])
        self.assertIn('PyQt6', shown[0])

    def test_shown_where_the_user_can_see_it(self):
        # (console, frozen) -> (printed, message box)
        for console, frozen, printed, boxed in ((False, True, False, True), (False, False, False, True),
                                                (True, False, True, False), (True, True, True, True)):
            with self.subTest(console=console, frozen=frozen):
                boxes = []
                stderr = io.StringIO() if console else None
                with patch.dict(sys.modules, fake_windows(boxes)), patch.object(sys, 'stderr', stderr), \
                        patch.object(sys, 'frozen', frozen, create=True):
                    main._show_startup_error('Qt would not load')
                self.assertEqual(bool(stderr and stderr.getvalue() == 'Qt would not load\n'), printed)
                self.assertEqual(boxes, [('Qt would not load', 'Summit Form Converter')] if boxed else [])

    def test_off_windows_only_stderr_is_used(self):
        with patch.dict(sys.modules, {'ctypes': SimpleNamespace()}), patch.object(sys, 'stderr', None), \
                patch.object(sys, 'frozen', True, create=True):
            main._show_startup_error('Qt would not load')  # No windll: nothing to show, nothing raised.

    def test_a_missing_windows_icu_is_named(self):
        def missing(name):
            raise FileNotFoundError(f"Could not find module '{name}' (or one of its dependencies).")

        with patch.dict(sys.modules, {'ctypes': SimpleNamespace(WinDLL=missing)}):
            hint = main._missing_windows_library()
        self.assertIn('icuuc.dll', hint)
        self.assertIn('Wine since version 11.5', hint)
        with patch.dict(sys.modules, {'ctypes': SimpleNamespace(WinDLL=lambda name: object())}):
            self.assertEqual(main._missing_windows_library(), '')
        with patch.dict(sys.modules, {'ctypes': SimpleNamespace()}):  # Not Windows.
            self.assertEqual(main._missing_windows_library(), '')


if __name__ == '__main__':
    unittest.main()
