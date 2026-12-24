"""Export step → Tables to export: which tables an export writes, and in what order."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from openpyxl import load_workbook
from PyQt6.QtCore import QItemSelectionModel, QModelIndex, Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

from export_tables import choice_from, plan, subset, summary, valid_choice
from savefile import ProjectFile

EDIT = ['Summit Packing List', 'Bundle Data', 'Tallies', 'Raw extraction']


class PlanTests(unittest.TestCase):
    def test_default_is_every_table_in_the_edit_order(self):
        self.assertEqual(plan(EDIT), [(name, True) for name in EDIT])
        self.assertEqual(plan(EDIT, None), plan(EDIT))
        self.assertIsNone(choice_from(plan(EDIT), EDIT))

    def test_the_users_order_and_unticked_tables_are_kept(self):
        choice = {'order': ['Tallies', 'Summit Packing List', 'Raw extraction', 'Bundle Data'],
                  'skip': ['Raw extraction']}
        self.assertEqual(plan(EDIT, choice), [('Tallies', True), ('Summit Packing List', True),
                                              ('Raw extraction', False), ('Bundle Data', True)])
        self.assertEqual(choice_from(plan(EDIT, choice), EDIT), choice)

    def test_new_tables_take_their_edit_place_and_gone_tables_drop_out(self):
        # The packing list and its Bundle Data were made after the choice: first, as in Edit.
        choice = {'order': ['Raw extraction', 'Tallies', 'Old sheet'], 'skip': ['Old sheet']}
        self.assertEqual(plan(EDIT, choice), [('Summit Packing List', True), ('Bundle Data', True),
                                              ('Raw extraction', True), ('Tallies', True)])
        # Otherwise a new table goes right after the nearest table above it in Edit.
        choice = {'order': ['Raw extraction', 'Summit Packing List'], 'skip': []}
        self.assertEqual([name for name, _ in plan(EDIT, choice)],
                         ['Raw extraction', 'Summit Packing List', 'Bundle Data', 'Tallies'])

    def test_saved_choices_are_checked(self):
        for value in (None, [], 'x', {'order': 'A'}, {'order': ['A', 3]}, {'order': ['A'], 'skip': 'A'}):
            self.assertIsNone(valid_choice(value), value)
        self.assertEqual(valid_choice({'order': ['A'], 'skip': ['A'], 'other': 1}),
                         {'order': ['A'], 'skip': ['A']})
        self.assertEqual(valid_choice({'order': ['A']}), {'order': ['A'], 'skip': []})

    def test_subset_keeps_document_details_and_only_the_chosen_tables(self):
        bundle = {'version': 1, 'pack': {'id': 'p'}, 'primary_sheet': 'Tallies', 'warnings': ['w'],
                  'sheets': {'Tallies': [['A']], 'Raw extraction': [['T']], 'Notes': [['N']]},
                  'sources': {'Tallies': [], 'Raw extraction': []}, 'schemas': {'Tallies': []},
                  'sheet_roles': {'Tallies': 'main', 'Raw extraction': 'extra', 'Notes': 'extra'},
                  'sheet_rechecks': {'Raw extraction': [[True]]}, 'original_raw': {'rows': [['T']]}}
        chosen = subset(bundle, ['Notes', 'Tallies'])
        self.assertEqual(list(chosen['sheets']), ['Notes', 'Tallies'])
        self.assertEqual(list(chosen['sheet_roles']), ['Notes', 'Tallies'])
        self.assertEqual((chosen['sources'], chosen['sheet_rechecks']), ({'Tallies': []}, {}))
        self.assertNotIn('original_raw', chosen)  # the raw words go with the Raw extraction table
        self.assertEqual((chosen['pack'], chosen['primary_sheet'], chosen['warnings']),
                         ({'id': 'p'}, 'Tallies', ['w']))
        self.assertIn('original_raw', subset(bundle, ['Raw extraction']))
        self.assertEqual(list(bundle['sheets']), ['Tallies', 'Raw extraction', 'Notes'])  # untouched

    def test_summary(self):
        self.assertEqual(summary([], []), 'Nothing to export yet.')
        self.assertEqual(summary([('A', True)], ['A']), 'Exporting the table.')
        self.assertEqual(summary([('A', True), ('B', True)], ['A', 'B']),
                         'Exporting all 2 tables in the Edit step’s order.')
        self.assertEqual(summary([('B', True), ('A', False)], ['A', 'B']),
                         'Exporting 1 of 2 tables in your order.')
        self.assertIn('tick at least one', summary([('A', False)], ['A']))


def document():
    """An extraction the Edit step lists as Bundles (main), Tally detail, Raw extraction."""
    raw = [['Text'], ['raw A1'], ['raw A2']]
    return {'version': 1, 'kind': 'content_pack', 'pack': {'id': 'org.example.mill'},
            'primary_sheet': 'Bundles', 'summary': 'Two bundles', 'warnings': [],
            'sheets': {'Raw extraction': copy.deepcopy(raw), 'Tally detail': [['Bundle', 'Length'], ['A1', '8']],
                       'Bundles': [['Bundle', 'BF'], ['A1', '10'], ['A2', '20']]},
            'sources': {}, 'sheet_roles': {'Bundles': 'main', 'Tally detail': 'extra', 'Raw extraction': 'extra'},
            'original_raw': {'rows': raw, 'sources': []}}


class ExportTablesWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from gui import MainWindow
        self.window = MainWindow()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.dispose)
        self.window._set_extraction(document())
        self.window.navigation.setCurrentRow(self.window.EXPORT_STEP)
        self.panel = self.window.export_tables

    def dispose(self):
        self.window.unsaved_changes = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def listed(self):
        items = (self.panel.list.item(row) for row in range(self.panel.list.count()))
        return [(item.data(Qt.ItemDataRole.UserRole), item.checkState() == Qt.CheckState.Checked)
                for item in items]

    def untick(self, row):
        self.panel.list.item(row).setCheckState(Qt.CheckState.Unchecked)

    def export(self, kind):
        path = str(Path(self.temp.name) / f"out.{'zip' if kind == 'csv' else kind}")
        with patch.object(QFileDialog, 'getSaveFileName', return_value=(path, '')), \
             patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No), \
             patch.object(self.window, '_show_operation_error') as error:
            self.window.export_data(kind)
        error.assert_not_called()
        return path

    def select(self, *rows):
        """Select those rows, as a click then a shift-click (or Ctrl-click) does."""
        self.panel.list.clearSelection()
        for row in rows:
            self.panel.list.item(row).setSelected(True)
        self.panel.list.setCurrentRow(rows[-1], QItemSelectionModel.SelectionFlag.NoUpdate)

    def test_every_table_is_listed_as_the_edit_step_lists_them(self):
        w = self.window
        selector = [w.sheet_selector.itemText(row) for row in range(w.sheet_selector.count())]
        labels = [self.panel.list.item(row).text() for row in range(self.panel.list.count())]
        self.assertEqual([label.split(' — ')[0] for label in labels], selector)
        self.assertEqual(labels[0], 'Main data · Bundles — 2 rows')
        self.assertEqual(self.listed(), [('Bundles', True), ('Tally detail', True), ('Raw extraction', True)])
        self.assertEqual(self.panel.status.text(), 'Exporting all 3 tables in the Edit step’s order.')
        self.assertFalse(self.panel.reset_button.isEnabled())
        self.assertIsNone(w._export_table_choice)
        self.assertEqual(load_workbook(self.export('xlsx')).sheetnames, ['Bundles', 'Tally detail', 'Raw extraction'])

    def test_unticked_and_moved_tables_shape_every_format(self):
        w, panel = self.window, self.panel
        panel.list.setCurrentRow(2)
        panel.move(-1)  # Raw extraction before Tally detail
        panel.list.setCurrentRow(0)
        panel.move(1)  # Bundles after Raw extraction
        self.untick(2)  # Tally detail
        expected = ['Raw extraction', 'Bundles']
        self.assertEqual(w._export_names(), expected)
        self.assertEqual(w._export_table_choice,
                         {'order': ['Raw extraction', 'Bundles', 'Tally detail'], 'skip': ['Tally detail']})
        self.assertEqual(panel.status.text(), 'Exporting 2 of 3 tables in your order.')
        self.assertEqual(load_workbook(self.export('xlsx')).sheetnames, expected)
        with zipfile.ZipFile(self.export('csv')) as archive:
            manifest = json.loads(archive.read('summit-export.json'))
            self.assertEqual([sheet['name'] for sheet in manifest['sheets']], expected)
            self.assertEqual(sorted(archive.namelist()),
                             ['01_Raw extraction.csv', '02_Bundles.csv', 'summit-export.json'])
        data = json.loads(Path(self.export('json')).read_text(encoding='utf-8'))
        self.assertEqual(list(data['sheets']), expected)
        self.assertEqual(list(data['sheet_roles']), expected)
        self.assertEqual((data['pack'], data['original_raw']['rows'][1]), ({'id': 'org.example.mill'}, ['raw A1']))
        with patch('exporters.print_html') as printer:
            w._write_pdf(str(Path(self.temp.name) / 'out.pdf'))
        html = printer.call_args.args[0]
        self.assertLess(html.index('>Raw extraction</h1>'), html.index('>Bundles</h1>'))
        self.assertNotIn('Tally detail', html)
        # Only the export changes: Edit still holds and lists every table in its order.
        self.assertEqual(list(w.extraction_bundle['sheets']), ['Bundles', 'Tally detail', 'Raw extraction'])
        self.assertEqual(w.sheet_selector.count(), 3)

    def test_leaving_out_raw_extraction_leaves_out_its_words(self):
        self.untick(2)
        data = json.loads(Path(self.export('json')).read_text(encoding='utf-8'))
        self.assertEqual(list(data['sheets']), ['Bundles', 'Tally detail'])
        self.assertNotIn('original_raw', data)
        self.assertIn('original_raw', self.window.extraction_bundle)

    def test_dragging_a_table_reorders_the_export(self):
        # A drop on the list is a row move.
        self.assertTrue(self.panel.list.model().moveRow(QModelIndex(), 2, QModelIndex(), 0))
        self.assertEqual(self.window._export_names(), ['Raw extraction', 'Bundles', 'Tally detail'])
        self.assertEqual(self.panel.status.text(), 'Exporting all 3 tables in your order.')
        self.assertTrue(self.panel.reset_button.isEnabled())

    def test_alt_up_and_alt_down_move_the_selected_table(self):
        w, panel = self.window, self.panel
        w.show()
        QTest.qWaitForWindowExposed(w)
        panel.list.setFocus()
        panel.list.setCurrentRow(1)

        def keys(sequence):
            combo = QKeySequence(sequence)[0]
            QTest.keyClick(QApplication.focusWidget() or panel.list, combo.key(), combo.keyboardModifiers())
            QApplication.processEvents()

        keys('Alt+Up')
        self.assertEqual([name for name, _ in self.listed()], ['Tally detail', 'Bundles', 'Raw extraction'])
        self.assertEqual(panel.current_name(), 'Tally detail')
        self.assertFalse(panel.up_button.isEnabled())
        keys('Alt+Down')
        self.assertEqual([name for name, _ in self.listed()], ['Bundles', 'Tally detail', 'Raw extraction'])
        self.assertIsNone(w._export_table_choice)  # the Edit order again
        panel.list.viewport().grab()  # the tick boxes paint in either state

    def test_reset_ticks_every_table_in_the_edit_order(self):
        panel = self.panel
        panel.list.setCurrentRow(0)
        panel.move(1)
        self.untick(0)
        self.assertIsNotNone(self.window._export_table_choice)
        panel.reset_button.click()
        self.assertIsNone(self.window._export_table_choice)
        self.assertEqual(self.listed(), [('Bundles', True), ('Tally detail', True), ('Raw extraction', True)])
        self.assertEqual(panel.current_name(), 'Bundles')
        self.assertFalse(panel.reset_button.isEnabled())

    def test_nothing_ticked_explains_instead_of_exporting(self):
        for row in range(self.panel.list.count()):
            self.untick(row)
        self.assertIn('tick at least one', self.panel.status.text())
        with patch.object(QMessageBox, 'information') as info, \
             patch.object(QFileDialog, 'getSaveFileName') as picker:
            self.window.export_data('xlsx')
        picker.assert_not_called()
        self.assertIn('Tick at least one table', info.call_args.args[2])
        with self.assertRaisesRegex(ValueError, 'No tables are ticked'):
            self.window._write_excel(str(Path(self.temp.name) / 'none.xlsx'))

    def test_the_list_follows_the_document(self):
        w = self.window
        self.untick(1)  # Tally detail
        w.navigation.setCurrentRow(w.EDIT_STEP)
        w._switch_sheet('Bundles')
        w.set_rows([['Bundle', 'BF'], ['A1', '10'], ['A2', '20'], ['A3', '30']])
        w.navigation.setCurrentRow(w.EXPORT_STEP)
        self.assertEqual(self.panel.list.item(0).text(), 'Main data · Bundles — 3 rows')
        self.assertEqual(self.listed(), [('Bundles', True), ('Tally detail', False), ('Raw extraction', True)])
        # A rescan's new table is ticked and takes its Edit place; the user's choices stay.
        rescanned = document()
        rescanned['sheets']['Notes'] = [['Note'], ['n']]
        rescanned['sheet_roles']['Notes'] = 'extra'
        w._set_extraction(rescanned)
        self.assertEqual(self.listed(), [('Bundles', True), ('Tally detail', False), ('Notes', True),
                                         ('Raw extraction', True)])

    def test_the_choice_is_saved_with_the_project_and_reset_for_a_new_document(self):
        w = self.window
        self.untick(2)
        choice = copy.deepcopy(w._export_table_choice)
        project = str(Path(self.temp.name) / 'tables.summitfc')
        w.current_savefile = project
        self.assertTrue(w.save_project())
        self.assertEqual(ProjectFile.load(project).state['export_tables'], choice)
        self.assertTrue(w._begin_import())
        w._reset_document_data()  # a new import starts with every table ticked
        self.assertIsNone(w._export_table_choice)
        w._rollback_import()  # …and a failed one brings the old choice back
        self.assertEqual(w._export_table_choice, choice)
        w._reset_document_data()
        self.assertTrue(w.load_project(project))
        self.assertEqual(w._export_table_choice, choice)
        w.navigation.setCurrentRow(w.EDIT_STEP)
        w.navigation.setCurrentRow(w.EXPORT_STEP)
        self.assertEqual(self.listed(), [('Bundles', True), ('Tally detail', True), ('Raw extraction', False)])

    def test_unticked_boxes_show_in_the_dark_theme(self):
        import gui
        from PyQt6.QtWidgets import QStyle, QStyleOptionViewItem
        w, view = self.window, self.panel.list
        w.setStyleSheet(gui.STYLE)  # Fusion drew these in the dark base colour: invisible
        w.show()
        QTest.qWaitForWindowExposed(w)
        self.untick(1)
        self.app.processEvents()
        image = view.viewport().grab().toImage()
        index = view.model().index(1, 0)
        option = QStyleOptionViewItem()
        option.rect = view.visualRect(index)
        view.itemDelegate().initStyleOption(option, index)
        option.widget = view
        box = view.style().subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, view)
        background = image.pixelColor(option.rect.right() - 3, option.rect.center().y()).lightness()
        contrast = max(abs(image.pixelColor(x, y).lightness() - background)
                       for x in range(box.left(), box.right() + 1) for y in range(box.top(), box.bottom() + 1))
        self.assertGreater(contrast, 60)

    def test_the_subtotal_dialog_uses_the_same_tick_boxes(self):
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QListWidget
        from workspace_widgets import TickBoxDelegate
        w = self.window
        w.navigation.setCurrentRow(w.EDIT_STEP)
        seen = []

        def inspect():
            # Raising inside a Qt callback aborts the whole test process, so only record.
            dialog = w._subtotal_dialog
            if dialog is not None:
                seen.append(type(dialog.findChild(QListWidget).itemDelegate()))
                dialog.reject()

        QTimer.singleShot(0, inspect)
        w.show_subtotal_dialog()
        self.assertEqual(seen, [TickBoxDelegate])

    def test_an_imported_csv_is_one_table(self):
        w = self.window
        path = Path(self.temp.name) / 'table.csv'
        path.write_text('Item,Qty\nBoards,12\n', encoding='utf-8')
        self.assertTrue(w.load_csv(str(path)))
        w.navigation.setCurrentRow(w.EXPORT_STEP)
        self.assertEqual([self.panel.list.item(row).text() for row in range(self.panel.list.count())],
                         ['Data — 1 row'])
        self.assertEqual(self.panel.status.text(), 'Exporting the table.')
        data = json.loads(Path(self.export('json')).read_text(encoding='utf-8'))
        self.assertEqual(data, [{'Item': 'Boards', 'Qty': '12'}])
        self.untick(0)
        with patch.object(QMessageBox, 'information') as info, \
             patch.object(QFileDialog, 'getSaveFileName') as picker:
            w.export_data('csv')
        picker.assert_not_called()
        info.assert_called_once()


try:
    from test_any_pack_packinglist import SUMMIT, TABLE
except ImportError:  # pragma: no cover - the packing-list tests are always shipped together
    SUMMIT = TABLE = None


class ExportSelectionTests(ExportTablesWindowTests):
    """Choosing several tables at once: shift-click a run, then tick or untick the lot."""

    def test_unticking_one_of_a_selection_unticks_them_all(self):
        self.select(0, 1)
        self.untick(1)     # the person clicks one box of the two selected
        self.assertEqual(self.listed(), [('Bundles', False), ('Tally detail', False),
                                         ('Raw extraction', True)])
        self.assertEqual(self.panel.status.text(), 'Exporting 1 of 3 tables in the Edit step’s order.')
        self.assertEqual(self.window._export_names(), ['Raw extraction'])

    def test_ticking_one_of_a_selection_ticks_them_all(self):
        for row in range(3):
            self.untick(row)
        self.select(0, 1, 2)
        self.panel.list.item(0).setCheckState(Qt.CheckState.Checked)
        self.assertEqual([included for _name, included in self.listed()], [True, True, True])

    def test_a_table_outside_the_selection_is_left_alone(self):
        self.select(0, 1)
        self.untick(2)     # not one of the selected rows
        self.assertEqual(self.listed(), [('Bundles', True), ('Tally detail', True),
                                         ('Raw extraction', False)])

    def test_one_selected_table_still_toggles_by_itself(self):
        self.select(1)
        self.untick(1)
        self.assertEqual(self.listed(), [('Bundles', True), ('Tally detail', False),
                                         ('Raw extraction', True)])

    def test_the_tick_and_untick_buttons_work_on_the_selection(self):
        self.select(0, 2)
        self.assertTrue(self.panel.untick_button.isEnabled())
        self.assertFalse(self.panel.tick_button.isEnabled(), 'both are ticked already')
        self.assertTrue(self.panel.set_selected(False))
        self.assertEqual(self.listed(), [('Bundles', False), ('Tally detail', True),
                                         ('Raw extraction', False)])
        self.assertTrue(self.panel.tick_button.isEnabled())
        self.assertTrue(self.panel.set_selected(True))
        self.assertEqual([included for _name, included in self.listed()], [True, True, True])
        self.assertFalse(self.panel.set_selected(True), 'nothing left to change')

    def test_the_selection_is_reported_in_list_order(self):
        self.select(2, 0)
        self.assertEqual(self.panel.selected_names(), ['Bundles', 'Raw extraction'])

    def test_several_tables_can_be_chosen_at_once(self):
        from PyQt6.QtWidgets import QAbstractItemView
        self.assertEqual(self.panel.list.selectionMode(),
                         QAbstractItemView.SelectionMode.ExtendedSelection)

    def test_unticking_a_run_still_exports_the_rest(self):
        self.select(0, 1)
        self.untick(0)
        workbook = load_workbook(self.export('xlsx'))
        self.assertEqual(workbook.sheetnames, ['Raw extraction'])


@unittest.skipUnless(SUMMIT and SUMMIT.is_dir(), 'Summit packing-list content pack not checked out')
class PackingListExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from contentpacks import load_pack
        cls.app = QApplication.instance() or QApplication([])
        cls.profile = load_pack(SUMMIT)

    def setUp(self):
        from gui import MainWindow
        self.window = MainWindow()
        self.addCleanup(self.window.deleteLater)
        self.window._available_packs = [self.profile]
        self.window.set_rows(copy.deepcopy(TABLE), remember=False)
        self.window.unsaved_changes = False

    def make_list(self, replace=QMessageBox.StandardButton.Yes):
        with patch('packinglist_dialog.PackingListDialog.exec', return_value=QDialog.DialogCode.Accepted), \
             patch.object(QMessageBox, 'question', return_value=replace):
            self.window.make_packing_list()
        self.window.navigation.setCurrentRow(self.window.EXPORT_STEP)

    def suggested_file(self):
        with patch.object(self.window, '_confirm_unverified_export', return_value=True), \
             patch.object(QFileDialog, 'getSaveFileName', return_value=('', '')) as picker:
            self.window.export_data('xlsx')
        return picker.call_args.args[2]

    def test_a_new_packing_list_comes_first_and_a_remade_one_is_ticked(self):
        w, panel = self.window, self.window.export_tables
        w.navigation.setCurrentRow(w.EXPORT_STEP)
        panel.list.item(0).setCheckState(Qt.CheckState.Unchecked)  # the imported table
        self.make_list()
        edit = [w.sheet_selector.itemData(row) for row in range(w.sheet_selector.count())]
        self.assertEqual(edit[0], 'Summit Packing List')
        self.assertEqual([name for name, _ in panel.tables()], edit)
        self.assertEqual(dict(panel.tables()), {'Summit Packing List': True, 'Bundle Data': True, 'Data': False})
        self.assertEqual(self.suggested_file(), 'Summit_Packing_List.xlsx')
        panel.list.item(0).setCheckState(Qt.CheckState.Unchecked)
        self.assertEqual(self.suggested_file(), 'summit_export.xlsx')  # not named after a list left out
        self.make_list()
        self.assertEqual(dict(panel.tables()), {'Summit Packing List': True, 'Bundle Data': True, 'Data': False})


if __name__ == '__main__':
    unittest.main()
