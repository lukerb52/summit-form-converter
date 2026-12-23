"""Drive the Data Studio through real key presses (offscreen Qt)."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog

APP = QApplication.instance() or QApplication([])

from gui import MainWindow  # noqa: E402

ROWS = [["Item", "Qty"], ["Maple", "10"], ["Oak", "2"], ["Ash", "5"]]


class DataStudioShortcutTests(unittest.TestCase):
    def setUp(self):
        self.w = MainWindow()
        self.w.navigation.setCurrentRow(self.w.EDIT_STEP)
        self.w.set_rows([row[:] for row in ROWS], remember=False)
        self.w.undo_stack.clear()
        self.w.show()
        self.t = self.w.table
        self.t.setFocus()
        QTest.qWaitForWindowExposed(self.w)
        self.w.unsaved_changes = False

    def tearDown(self):
        self.w.unsaved_changes = False
        self.w.close()
        self.w.deleteLater()

    def keys(self, sequence):
        combo = QKeySequence(sequence)[0]
        QTest.keyClick(QApplication.focusWidget() or self.t, combo.key(), combo.keyboardModifiers())
        QApplication.processEvents()

    def type_text(self, text):
        for char in text:  # like a real keyboard: each key goes to whatever has focus
            QTest.keyClicks(QApplication.focusWidget() or self.t, char)
            QApplication.processEvents()

    def body(self, column=0):
        return [row[column] for row in self.w.rows[1:]]

    def test_copy_paste_between_cells_and_clipboard(self):
        self.w.sheet.select(0, 0, 1, 1)
        self.keys("Ctrl+C")
        self.assertEqual(QApplication.clipboard().text(), "Maple\t10\nOak\t2")
        self.w.sheet.select(2, 0)
        self.keys("Ctrl+V")
        self.assertEqual(self.w.rows[3:], [["Maple", "10"], ["Oak", "2"]])
        self.assertTrue(self.w.unsaved_changes)

    def test_cut_clear_undo_redo(self):
        self.w.sheet.select(0, 0)
        self.keys("Ctrl+X")
        self.assertEqual(self.w.rows[1][0], "")
        self.keys("Ctrl+Z")
        self.assertEqual(self.w.rows[1][0], "Maple")
        self.keys("Ctrl+Shift+Z")
        self.assertEqual(self.w.rows[1][0], "")
        self.keys("Ctrl+Z")
        self.w.sheet.select(1, 0, 2, 1)
        self.keys("Delete")
        self.assertEqual(self.w.rows[2:], [["", ""], ["", ""]])
        self.keys("Ctrl+Y")  # redo stack was cleared by the new edit
        self.keys("Ctrl+Z")
        self.assertEqual(self.w.rows, ROWS)

    def test_typing_is_undoable_and_enter_moves_down(self):
        self.w.sheet.select(0, 1)
        QTest.mouseDClick(self.t.viewport(), Qt.MouseButton.LeftButton,
                          pos=self.t.visualItemRect(self.t.item(0, 1)).center())
        editor = QApplication.focusWidget()
        editor.selectAll()
        self.type_text("42")
        self.keys("Return")
        self.assertEqual(self.w.rows[1][1], "42")
        self.assertEqual(self.t.currentRow(), 1)
        self.keys("Ctrl+Z")
        self.assertEqual(self.w.rows[1][1], "10")

    def test_row_shortcuts(self):
        self.w.sheet.select(0, 0)
        self.keys("Ctrl+Return")
        self.assertEqual(self.body(), ["Maple", "", "Oak", "Ash"])
        self.keys("Ctrl+Delete")
        self.assertEqual(self.body(), ["Maple", "Oak", "Ash"])
        self.w.sheet.select(2, 0)
        self.keys("Alt+Up")
        self.assertEqual(self.body(), ["Maple", "Ash", "Oak"])
        self.assertEqual(self.t.currentRow(), 1)
        self.keys("Ctrl+Shift+D")
        self.assertEqual(self.body(), ["Maple", "Ash", "Ash", "Oak"])

    def test_column_sort_fill(self):
        self.w.sheet.select(0, 1)
        self.keys("Ctrl+Alt+S")
        self.assertEqual(self.body(1), ["2", "5", "10"])
        self.keys("Ctrl+Alt+Shift+S")
        self.assertEqual(self.body(1), ["10", "5", "2"])
        self.w.sheet.select(0, 0, 2, 0)
        self.keys("Ctrl+D")
        self.assertEqual(self.body(), ["Maple"] * 3)
        self.keys("Ctrl+Alt+Return")
        self.assertEqual(self.w.rows[0], ["Item", "Column 3", "Qty"])
        self.keys("Alt+Right")
        self.assertEqual(self.w.rows[0], ["Item", "Qty", "Column 3"])
        self.keys("Ctrl+Shift+Delete")
        self.assertEqual(self.w.rows[0], ["Item", "Qty"])

    def test_promote_header(self):
        self.w.set_rows([["0", "1"], ["Tally", "Pack"], ["1", "2"]])
        self.w.sheet.select(0, 0)
        self.keys("Ctrl+Shift+H")
        self.assertEqual(self.w.rows, [["Tally", "Pack"], ["1", "2"]])
        self.assertEqual(self.t.horizontalHeaderItem(0).text(), "Tally")

    def test_find_and_replace(self):
        self.keys("Ctrl+H")
        bar = self.w.find_bar
        self.assertTrue(bar.isVisible() and bar.replace_row.isVisible())
        bar.find_edit.setText("a")
        self.assertEqual(bar.count_label.text(), "1 of 3")
        self.keys("F3")
        self.assertEqual(bar.count_label.text(), "2 of 3")
        bar.replace_edit.setText("@")
        bar.replace_all_button.click()
        self.assertEqual(self.body(), ["M@ple", "O@k", "@sh"])
        self.keys("Escape")
        self.assertFalse(bar.isVisible())
        self.keys("Ctrl+Z")
        self.assertEqual(self.body(), ["Maple", "Oak", "Ash"])

    def click_header(self, column, modifier=Qt.KeyboardModifier.NoModifier):
        header = self.t.horizontalHeader()
        x = header.sectionViewportPosition(column) + header.sectionSize(column) // 2
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, modifier,
                         pos=QPoint(x, header.height() // 2))
        QApplication.processEvents()

    def test_copy_and_paste_whole_column(self):
        self.click_header(1)
        self.keys("Ctrl+C")
        self.assertEqual(QApplication.clipboard().text(), "Qty\n10\n2\n5")
        self.assertEqual(self.w.rows, ROWS)  # copy leaves the table alone
        self.click_header(0)
        self.keys("Ctrl+V")
        self.assertEqual(self.w.rows[0], ["Qty 2", "Item", "Qty"])
        self.assertEqual(self.body(0), ["10", "2", "5"])
        self.assertEqual(self.w.sheet._whole_columns(), [0])  # pasted column is selected
        self.keys("Ctrl+Z")
        self.assertEqual(self.w.rows, ROWS)

    def test_cut_moves_columns(self):
        self.w.set_rows([["A", "B", "C"], ["1", "2", "3"], ["4", "5", "6"]], remember=False)
        self.click_header(0)
        self.click_header(1, Qt.KeyboardModifier.ControlModifier)
        self.keys("Ctrl+X")
        self.assertEqual(self.w.rows, [["C"], ["3"], ["6"]])
        self.click_header(0)
        self.keys("Ctrl+V")
        self.assertEqual(self.w.rows[0], ["A", "B", "C"])
        self.assertEqual(self.w.rows[1:], [["1", "2", "3"], ["4", "5", "6"]])

    def test_cells_still_copy_as_cells(self):
        self.w.sheet.select(0, 1, 1, 1)  # part of a column is a cell selection
        self.assertEqual(self.w.sheet._whole_columns(), [])
        self.keys("Ctrl+X")
        self.assertEqual(self.w.rows[0], ["Item", "Qty"])  # column kept, only cells cleared
        self.assertEqual(self.body(1), ["", "", "5"])
        self.w.sheet.select(2, 1)
        self.keys("Ctrl+V")
        self.assertEqual(self.body(1), ["", "", "10", "2"])

    def test_cannot_cut_every_column(self):
        self.t.selectAll()
        self.keys("Ctrl+X")
        self.assertEqual(self.w.rows, ROWS)
        self.assertIn("Qty", QApplication.clipboard().text())

    def click_row_number(self, row, modifier=Qt.KeyboardModifier.NoModifier):
        numbers = self.t.verticalHeader()
        y = numbers.sectionViewportPosition(row) + numbers.sectionSize(row) // 2
        QTest.mouseClick(numbers.viewport(), Qt.MouseButton.LeftButton, modifier,
                         pos=QPoint(numbers.width() // 2, y))
        QApplication.processEvents()

    def test_cut_and_paste_whole_rows_moves_them(self):
        self.click_row_number(0)
        self.keys("Ctrl+X")
        self.assertEqual(QApplication.clipboard().text(), "Maple\t10")
        self.assertEqual(self.body(), ["Oak", "Ash"])  # taken out, like Cut columns
        self.click_row_number(1)
        self.keys("Ctrl+V")
        self.assertEqual(self.body(), ["Oak", "Maple", "Ash"])  # inserted above the selected row
        self.assertEqual(self.w.rows[2], ["Maple", "10"])
        self.assertEqual(self.w.sheet._whole_rows(), [1])  # pasted row is selected
        self.keys("Ctrl+Z")
        self.assertEqual(self.body(), ["Oak", "Ash"])
        self.keys("Ctrl+Z")
        self.assertEqual(self.w.rows, ROWS)

    def test_whole_row_pastes_from_column_a_and_fills_an_empty_row(self):
        self.w.sheet.select(2, 1)
        self.w.sheet.actions["select_rows"].trigger()  # Shift+Space: the whole Ash row
        self.keys("Ctrl+C")
        self.assertEqual(self.w.rows, ROWS)  # copy leaves the table alone
        self.w.sheet.select(0, 1)  # a cell in the second column
        self.keys("Ctrl+V")
        self.assertEqual(self.w.rows[0], ["Item", "Qty"])  # nothing shifted sideways
        self.assertEqual(self.w.rows[1:], [["Ash", "5"], *ROWS[1:]])
        self.w.sheet.select(3, 0)
        self.keys("Ctrl+Return")  # an empty row at the end
        self.w.sheet.refresh_labels()
        self.assertEqual(self.w.sheet.actions["paste"].text(), "Paste rows")
        self.keys("Ctrl+V")
        self.assertEqual(self.body(), ["Ash", "Maple", "Oak", "Ash", "Ash"])  # filled, not inserted

    def test_cell_range_across_every_column_is_still_cells(self):
        self.w.sheet.select(0, 0, 0, 1)
        self.assertEqual(self.w.sheet._whole_rows(), [])
        self.keys("Ctrl+X")
        self.assertEqual(self.w.rows[1], ["", ""])  # cleared, not removed
        self.assertEqual(len(self.w.rows), len(ROWS))

    def test_row_numbers_have_a_menu(self):
        from unittest import mock

        from PyQt6.QtWidgets import QMenu
        shown = []
        numbers = self.t.verticalHeader()
        with mock.patch.object(QMenu, "exec", lambda menu, *_args: shown.append(
                [action.text() for action in menu.actions() if action.text()])):
            numbers.customContextMenuRequested.emit(QPoint(4, numbers.sectionViewportPosition(1) + 2))
        self.assertEqual(self.w.sheet._whole_rows(), [1])
        self.assertEqual(shown[0][:2], ["Cut rows", "Copy rows"])
        self.assertIn("Delete rows", shown[0])

    def test_edit_menu_lists_every_command_between_file_and_preferences(self):
        titles = [a.text().replace("&", "") for a in self.w.menuBar().actions()]
        self.assertEqual(titles[:3], ["File", "Edit", "Preferences"])
        self.assertNotIn("Data", titles)

        def walk(menu):
            for action in menu.actions():
                if action.menu():
                    yield from walk(action.menu())
                elif not action.isSeparator():
                    yield action

        in_menu = set(walk(self.w.sheet.edit_menu))
        missing = [key for key, action in self.w.sheet.actions.items()
                   if action.shortcuts() and action not in in_menu and key != "close_find"]
        self.assertEqual(missing, [])
        # Clicking a menu entry runs the command just like its shortcut.
        self.w.sheet.select(0, 0)
        self.w.sheet.actions["row_below"].trigger()
        self.assertEqual(self.body(), ["Maple", "", "Oak", "Ash"])

    def test_menu_text_follows_selection(self):
        self.click_header(1)
        self.w.sheet.refresh_labels()
        self.assertEqual(self.w.sheet.actions["copy"].text(), "Copy columns")
        self.keys("Ctrl+C")
        self.w.sheet.refresh_labels()
        self.assertTrue(self.w.sheet.actions["paste"].text().startswith("Paste columns"))
        self.w.sheet.select(0, 0)
        self.w.sheet.refresh_labels()
        self.assertEqual(self.w.sheet.actions["copy"].text(), "Copy")

    def test_selection_stats(self):
        self.w.sheet.select(0, 1, 2, 1)
        self.assertEqual(self.w.selection_stats.text(), "Sum 17  ·  Avg 5.6667  ·  Min 2  ·  Max 10  ·  Count 3")

    def test_every_shortcut_is_unique_and_documented(self):
        seen = {}
        for key, action in self.w.sheet.actions.items():
            for shortcut in action.shortcuts():
                text = shortcut.toString()
                self.assertNotIn(text, seen, f"{text} used by {seen.get(text)} and {key}")
                seen[text] = key
        own = set(self.w.sheet.actions.values())
        for action in self.w.actions():
            if action in own:
                continue
            for shortcut in action.shortcuts():
                self.assertNotIn(shortcut.toString(), seen, f"{action.text()} clashes")
        documented = {text for _group, text, _keys in self.w.sheet.shortcut_rows()}
        self.assertIn("Fill down", documented)
        QTest.qWait(0)
        dialogs = []
        from unittest.mock import patch
        # Scoped: a leaked QDialog.exec breaks every later dialog test in a discover run.
        with patch.object(QDialog, 'exec', lambda dialog: dialogs.append(dialog) or 0):
            self.keys("F1")
        self.assertEqual(len(dialogs), 1)


if __name__ == "__main__":
    unittest.main()
