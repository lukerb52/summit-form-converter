"""Offer to rescan the open PDF when a new extraction pack is installed or chosen."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from gui import MainWindow


def pack(pack_id, name, version='1.0.0', kind='extraction'):
    return SimpleNamespace(id=pack_id, name=name, version=version, profile=None,
                           manifest={'type': kind, 'id': pack_id, 'version': version})


class RescanOfferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings = QSettings(str(Path(self.temp.name) / 'settings.ini'), QSettings.Format.IniFormat)
        self.packs = [pack('tallies', 'Tallies')]
        listing = patch('gui.contentpacks.list_packs', side_effect=lambda *a, **k: list(self.packs))
        listing.start()
        self.addCleanup(listing.stop)
        with patch('gui.QSettings', return_value=settings):
            self.window = MainWindow()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(lambda: setattr(self.window, 'unsaved_changes', False))
        self.window.show()
        self.pdf = Path(self.temp.name) / 'invoice.pdf'
        self.pdf.write_bytes(b'%PDF-1.4\n')

    def open_scanned_pdf(self, choice=('auto', None)):
        w = self.window
        w.source_pdf_path = w.current_pdf_path = str(self.pdf)
        w.set_rows([['A'], ['1']], remember=False)
        w._extraction_choice = choice
        w.unsaved_changes = False

    def install(self, *new_packs):
        packs = self.packs

        class FakeDialog:
            def __init__(self, parent=None):
                pass

            def exec(self):
                packs.extend(new_packs)
                return 0
        with patch('gui.ContentPackDialog', FakeDialog):
            self.window.manage_content_packs()

    def test_installing_pack_with_open_pdf_shows_offer_on_scan_options(self):
        self.open_scanned_pdf()
        self.window.navigation.setCurrentRow(self.window.EXPORT_STEP)
        self.install(pack('lumber', 'Lumber tallies'))
        w = self.window
        self.assertFalse(w.rescan_notice.isHidden())
        self.assertEqual(w.navigation.currentRow(), w.SCAN_STEP)
        self.assertIn('Lumber tallies', w.rescan_title.text())
        self.assertIn('invoice.pdf', w.rescan_detail.text())
        self.assertIn('Rescan with Lumber tallies', w.rescan_button.text())
        # Offering alone changes nothing: the table and the selected pack stay.
        self.assertEqual(w.rows, [['A'], ['1']])
        self.assertEqual(w.pack_selector.currentData(), 'auto')

    def test_rescan_uses_new_pack_on_the_same_pdf(self):
        self.open_scanned_pdf()
        self.install(pack('lumber', 'Lumber tallies'))
        with patch.object(self.window, 'load_pdf', return_value=None) as load:
            self.window.rescan_current_pdf()
        load.assert_called_once()
        self.assertEqual(load.call_args.args[0], str(self.pdf))
        self.assertIn('rescanning', load.call_args.kwargs['action'])
        self.assertEqual(self.window.pack_selector.currentData(), 'lumber@1.0.0')

    def test_cancelled_rescan_restores_pack_and_keeps_offer(self):
        self.open_scanned_pdf()
        self.install(pack('lumber', 'Lumber tallies'))
        with patch.object(self.window, 'load_pdf', return_value=False):
            self.window.rescan_current_pdf()
        self.assertEqual(self.window.pack_selector.currentData(), 'auto')
        self.assertFalse(self.window.rescan_notice.isHidden())

    def test_not_now_hides_offer_and_keeps_table(self):
        self.open_scanned_pdf()
        self.install(pack('lumber', 'Lumber tallies'))
        self.window.rescan_dismiss_button.click()
        self.assertTrue(self.window.rescan_notice.isHidden())
        self.assertEqual(self.window.rows, [['A'], ['1']])

    def test_several_new_packs_offer_auto(self):
        self.open_scanned_pdf(('generic', None))
        self.install(pack('lumber', 'Lumber tallies'), pack('steel', 'Steel tallies'))
        self.assertEqual(self.window._rescan_offer['choice'], ('auto', None))
        self.assertIn('Lumber tallies, Steel tallies', self.window.rescan_title.text())

    def test_no_offer_without_a_scanned_pdf(self):
        self.install(pack('lumber', 'Lumber tallies'))
        self.assertTrue(self.window.rescan_notice.isHidden())
        self.assertIn('next PDF', self.window.statusBar().currentMessage())

    def test_no_offer_when_nothing_new_is_installed(self):
        self.open_scanned_pdf()
        self.install()
        self.assertTrue(self.window.rescan_notice.isHidden())

    def test_choosing_another_pack_offers_rescan_and_choosing_back_hides_it(self):
        self.open_scanned_pdf()
        w = self.window
        w.pack_selector.setCurrentIndex(w.pack_selector.findData('tallies@1.0.0'))
        self.assertFalse(w.rescan_notice.isHidden())
        self.assertIn('Extraction pack changed', w.rescan_title.text())
        w.pack_selector.setCurrentIndex(w.pack_selector.findData('auto'))
        self.assertTrue(w.rescan_notice.isHidden())

    def test_unsaved_edits_are_mentioned(self):
        self.open_scanned_pdf()
        self.window.unsaved_changes = True
        self.install(pack('lumber', 'Lumber tallies'))
        self.assertIn('save your edits first', self.window.rescan_detail.text())

    def test_successful_extraction_records_pack_and_clears_offer(self):
        self.open_scanned_pdf()
        self.install(pack('lumber', 'Lumber tallies'))
        w = self.window
        w._pending_choice = ('lumber@1.0.0', None)
        csv = Path(self.temp.name) / 'out.csv'
        csv.write_text('A\n2\n', encoding='utf-8')
        w._pdf_finished(str(csv))
        self.assertEqual(w._extraction_choice, ('lumber@1.0.0', None))
        self.assertTrue(w.rescan_notice.isHidden())


if __name__ == '__main__':
    unittest.main()
