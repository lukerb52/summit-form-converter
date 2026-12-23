"""Headless content-pack controls and lifecycle regressions (no extraction subprocesses)."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMessageBox

import contentpacks as cp
from gui import ContentPackDialog, MainWindow
from test_contentpacks import extraction_documents
from test_extraction_ui import bundle


class PackUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / 'installed'
        self.env = patch.dict(os.environ, {'XDG_DATA_HOME': str(self.base / 'data'),
                                           'SUMMIT_PACK_PATH': str(self.base / 'empty')})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.root_patch = patch('contentpacks.default_pack_root', return_value=self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.settings = QSettings(str(self.base / 'settings.ini'), QSettings.Format.IniFormat)
        self.settings_patch = patch('gui.QSettings', return_value=self.settings)
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        self.source = self.base / 'source'
        for relative, document in extraction_documents().items():
            path = self.source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(document))
        self.pack = cp.install_pack(self.source)
        # Pin discovery to the fixture while retaining real enable/disable behavior.
        self.discovery = patch('contentpacks.discover_packs', side_effect=lambda **kw: [cp.load_pack(self.pack.root)] if self.pack.root.exists() else [])
        self.discovery.start()
        self.addCleanup(self.discovery.stop)
        self.window = MainWindow()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.window.unsaved_changes = False
        self.window.close()

    def select_pack(self):
        key = f'{self.pack.id}@{self.pack.version}'
        self.window.pack_selector.setCurrentIndex(self.window.pack_selector.findData(key))
        return key

    def test_real_loader_choices_settings_and_worker_kwargs(self):
        w = self.window
        self.assertEqual(w.pack_selector.itemData(0), 'auto')
        self.assertEqual(w.pack_selector.itemData(1), 'generic')
        key = self.select_pack()
        self.assertEqual(self.settings.value('pack_id'), key)
        with patch('gui.CamelotThread') as worker, patch.object(w, '_start_worker'):
            w._extract_pdf('document.pdf')
            worker.assert_called_once()
            self.assertEqual(worker.call_args.args, ('document.pdf', 'csv'))
            self.assertEqual(worker.call_args.kwargs['pack_id'], key)
            self.assertIsNone(worker.call_args.kwargs['profile_id'])
        w._unlock_extraction_controls()
        w.setEnabled(True)

    def test_profiles_filter_by_base_pack(self):
        from dataclasses import replace
        profile = replace(self.pack, manifest={**self.pack.manifest, 'id': 'org.company', 'type': 'profile'},
                          profile={'base_pack': self.pack.id})
        unrelated = replace(profile, manifest={**profile.manifest, 'id': 'org.other'},
                            profile={'base_pack': 'org.unrelated'})
        with patch('contentpacks.list_packs', return_value=[self.pack, profile, unrelated]):
            self.window._refresh_pack_choices('auto')
            self.assertEqual(self.window.profile_selector.count(), 3)
            self.select_pack()
            self.assertEqual(self.window.profile_selector.count(), 2)
            self.window.pack_selector.setCurrentIndex(1)
            self.assertEqual(self.window.profile_selector.count(), 1)

    def test_details_and_management_do_not_reextract(self):
        w = self.window
        data = bundle()
        data.update(pack={'id': self.pack.id, 'version': self.pack.version, 'name': self.pack.name,
                          'digest': self.pack.digest},
                    recognition=[{'id': self.pack.id, 'version': self.pack.version, 'name': 'Example',
                                  'matched': False, 'score': 0.5, 'evidence': ['Missing marker']}])
        w._set_extraction(data)
        self.assertIn(f'{self.pack.id}@{self.pack.version}', w.extraction_summary.toolTip())
        with patch('gui.QMessageBox.information') as info:
            w.show_extraction_details()
            self.assertIn('Missing marker', info.call_args.args[2])
        with patch('gui.ContentPackDialog.exec'), patch('gui.CamelotThread') as worker:
            w.manage_content_packs()
            worker.assert_not_called()
        self.assertIs(w.extraction_bundle, data)

    def test_management_inspect_disable_enable_remove(self):
        dialog = ContentPackDialog(self.window)
        self.addCleanup(dialog.close)
        dialog.table.selectRow(0)
        self.assertEqual(dialog.table.item(0, 3).text(), 'Yes')
        with patch('gui.QMessageBox.information') as info:
            dialog.inspect_pack()
            self.assertIn(self.pack.digest, info.call_args.args[2])
        dialog.toggle_pack()
        self.assertFalse(cp.is_enabled(self.pack))
        self.window._refresh_pack_choices('auto')
        self.assertEqual(self.window.pack_selector.count(), 2)
        dialog.toggle_pack()
        self.assertTrue(cp.is_enabled(self.pack))
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.No):
            dialog.remove_pack()
        self.assertTrue(self.pack.root.exists())
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes):
            dialog.remove_pack()
        self.assertFalse(self.pack.root.exists())

    def test_source_cannot_be_removed_and_install_pickers(self):
        source_pack = cp.load_pack(self.source)
        with patch('contentpacks.list_packs', return_value=[source_pack]):
            dialog = ContentPackDialog(self.window)
        self.addCleanup(dialog.close)
        dialog.table.selectRow(0)
        with patch('gui.QMessageBox.information'), patch('contentpacks.remove_pack') as remove:
            dialog.remove_pack()
            remove.assert_not_called()
        with patch.object(dialog, 'install') as install, patch('gui.QFileDialog.getOpenFileName', return_value=('demo.summitpack', '')):
            dialog.install_archive()
            install.assert_called_once_with('demo.summitpack')
        with patch.object(dialog, 'install') as install, patch('gui.QFileDialog.getExistingDirectory', return_value=str(self.source)):
            dialog.install_directory()
            install.assert_called_once_with(str(self.source))

    def test_installer_uses_validated_loader_and_reports_errors(self):
        dialog = ContentPackDialog(self.window)
        self.addCleanup(dialog.close)
        with patch('contentpacks.install_pack', wraps=cp.install_pack) as install:
            dialog.install(str(self.source))
            install.assert_called_once_with(str(self.source))
        with patch('contentpacks.install_pack', side_effect=ValueError('Invalid pack')), patch('gui.QMessageBox.warning') as warning:
            dialog.install('invalid.summitpack')
            self.assertIn('Invalid pack', warning.call_args.args[2])

    def test_saved_unavailable_selection_is_not_silently_replaced(self):
        self.window._refresh_pack_choices('org.missing@2.0.0', 'org.profile@1.0.0')
        self.assertEqual(self.window.pack_selector.currentData(), 'org.missing@2.0.0')
        self.assertIn('Unavailable', self.window.pack_selector.currentText())
        self.assertEqual(self.window.profile_selector.currentData(), 'org.profile@1.0.0')
        self.window._remember_pack_choices()
        self.assertEqual(self.settings.value('profile_id'), 'org.profile@1.0.0')

    def test_project_roundtrip_keeps_bundle_without_worker(self):
        w = self.window
        key = self.select_pack()
        data = bundle()
        w._set_extraction(data)
        path = str(self.base / 'saved.sfps')
        with patch('gui.QFileDialog.getSaveFileName', return_value=(path, '')), patch('gui.QMessageBox.critical') as error:
            w.save_project(True)
            self.assertFalse(error.called, error.call_args)
        path = w.current_savefile
        w.pack_selector.setCurrentIndex(1)
        with patch('gui.CamelotThread') as worker, patch('gui.QMessageBox.critical') as error:
            w.load_project(path)
            self.assertFalse(error.called, error.call_args)
            worker.assert_not_called()
        self.assertEqual(w.pack_selector.currentData(), key)
        self.assertEqual(w.extraction_bundle, data)


if __name__ == '__main__':
    unittest.main()
