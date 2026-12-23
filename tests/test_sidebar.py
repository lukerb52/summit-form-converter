"""Animated navigation must remain usable, reversible, and preserve selection."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PyQt6.QtCore import QSettings
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from gui import MainWindow


class SidebarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = QSettings(str(Path(self.temp.name) / 'test.ini'), QSettings.Format.IniFormat)
        self.settings.setValue('navigation_collapsed', False)
        with patch('gui.QSettings', return_value=self.settings):
            self.window = MainWindow()
        self.window.show()
        self.app.processEvents()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.window.sidebar_animation.stop()
        self.window.unsaved_changes = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_toggle_is_at_the_bottom_clear_of_the_logo(self):
        w = self.window
        brand = w.sidebar_brand.geometry()
        toggle = w.sidebar_toggle.geometry()
        self.assertGreater(toggle.top(), w.navigation.geometry().bottom())
        self.assertFalse(brand.intersects(toggle))
        self.assertGreater(toggle.top(), w.sidebar.height() // 2)

    def test_navigation_never_scrolls_at_any_height_or_width(self):
        w = self.window
        for collapsed in (False, True):
            w._set_sidebar_collapsed(collapsed, animate=False)
            for height in (480, 640, 900):
                w.resize(1100, height)
                self.app.processEvents()
                with self.subTest(collapsed=collapsed, height=height):
                    self.assertEqual(w.navigation.verticalScrollBar().maximum(), 0)
                    self.assertEqual(w.navigation.horizontalScrollBar().maximum(), 0)
                    last = w.navigation.visualItemRect(w.navigation.item(w.navigation.count() - 1))
                    self.assertTrue(w.navigation.viewport().rect().contains(last), (last, w.navigation.viewport().rect()))

    def test_late_font_change_refits_instead_of_scrolling(self):
        w = self.window
        font = w.navigation.font()
        small = w.navigation.font()
        small.setPointSize(4)
        w.navigation.setFont(small)
        self.app.processEvents()
        large = w.navigation.font()
        large.setPointSize(max(font.pointSize(), 10) + 6)
        w.navigation.setFont(large)
        self.app.processEvents()
        self.assertEqual(w.navigation.verticalScrollBar().maximum(), 0)
        last = w.navigation.visualItemRect(w.navigation.item(w.navigation.count() - 1))
        self.assertTrue(w.navigation.viewport().rect().contains(last), (last, w.navigation.viewport().rect()))

    def test_source_crop_is_off_by_default(self):
        self.assertFalse(self.window.crop_toggle.isChecked())
        self.assertTrue(self.window.source_preview.isHidden())

    def test_collapse_animates_and_keeps_navigation_and_toggle_accessible(self):
        w = self.window
        self.assertEqual(w.sidebar.width(), 220)
        w.navigation.setCurrentRow(w.EDIT_STEP)
        self.app.processEvents()
        expanded_page_width = w.pages.width()
        w.sidebar_toggle.click()
        # Drive the timeline explicitly; busy CI can skip all intermediate timer ticks.
        animation = w.sidebar_animation
        animation.pause()
        animation.setCurrentTime(animation.duration() // 2)
        self.assertTrue(64 < w.sidebar.width() < 220)
        animation.resume()
        animation.setCurrentTime(animation.duration())
        self.app.processEvents()
        self.assertEqual(w.sidebar.width(), 64)
        self.assertGreater(w.pages.width(), expanded_page_width)
        self.assertEqual(w.navigation.currentRow(), w.EDIT_STEP)
        self.assertEqual(w.navigation.item(w.EDIT_STEP).text(), '4')
        self.assertIn('Edit', w.navigation.item(w.EDIT_STEP).toolTip())
        self.assertTrue(w.sidebar_toggle.isVisible())
        self.assertIn('Expand', w.sidebar_toggle.accessibleName())
        self.assertTrue(self.settings.value('navigation_collapsed', type=bool))
        w.sidebar_toggle.click()
        animation.setCurrentTime(animation.duration())
        self.app.processEvents()
        self.assertEqual(w.sidebar.width(), 220)
        self.assertEqual(w.navigation.item(w.EDIT_STEP).text(), '4   Edit')
        self.assertFalse(w.sidebar_brand.isHidden())
        self.assertFalse(self.settings.value('navigation_collapsed', type=bool))

    def test_reversing_an_animation_finishes_in_latest_requested_state(self):
        w = self.window
        w.sidebar_toggle.click()
        animation = w.sidebar_animation
        animation.pause()
        animation.setCurrentTime(animation.duration() // 4)
        animation.resume()
        w.sidebar_toggle.click()
        animation.setCurrentTime(animation.duration())
        self.app.processEvents()
        self.assertEqual(w.sidebar.width(), 220)
        self.assertFalse(w.sidebar_toggle.isChecked())
        self.assertFalse(w._sidebar_collapsed)
        self.assertEqual(w.navigation.item(w.EXPORT_STEP).text(), '5   Export')

    def test_saved_collapse_state_restores_without_an_initial_animation(self):
        self.settings.setValue('navigation_collapsed', True)
        with patch('gui.QSettings', return_value=self.settings):
            other = MainWindow()
        try:
            self.assertEqual(other.sidebar.width(), 64)
            self.assertTrue(other.sidebar_toggle.isChecked())
            self.assertEqual(other.navigation.item(0).text(), '1')
        finally:
            other.unsaved_changes = False
            other.close()
            other.deleteLater()
            self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
