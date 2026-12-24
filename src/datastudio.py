"""Spreadsheet behaviour for the Data Studio: grid widget, find bar, actions and shortcuts.

The table data lives in ``MainWindow.rows`` (row 0 = header). Every structural
edit goes through ``sheet_ops`` and is committed with
``MainWindow.commit_sheet_change`` so it lands on the undo stack as a single step.
"""

from __future__ import annotations

import bisect
import html
import json
import uuid
from copy import deepcopy

import prompter

from PyQt6.QtCore import QMimeData, QModelIndex, QObject, QRectF, QSize, Qt
from PyQt6.QtGui import QAction, QColor, QIcon, QKeySequence, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMenuBar,
    QPushButton,
    QTableWidget,
    QTableWidgetSelectionRange,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

import sheet_ops as ops

WIDGET_SCOPE = Qt.ShortcutContext.WidgetWithChildrenShortcut
# Private clipboard format so pasted columns keep their names and are inserted, not overwritten.
COLUMN_MIME = "application/x-summit-form-columns"
# Whole rows (picked by their row numbers): pasted as rows, with their PDF sources and formulas.
ROW_MIME = "application/x-summit-form-rows"


def column_letter(index: int) -> str:
    """0 → A, 25 → Z, 26 → AA (spreadsheet column names)."""
    result = ''
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


class LetteredHeader(QHeaderView):
    """Column header showing the spreadsheet letter (A, B, …) above each column name.

    Letters follow screen position, like Excel, and match the cell references used
    by the formula bar, the Reference box and the Excel export.
    """

    LETTER_HEIGHT = 15

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setDefaultAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
        self.setSectionsClickable(True)
        self.setHighlightSections(True)

    def sectionSizeFromContents(self, logical_index):
        size = super().sectionSizeFromContents(logical_index)
        return QSize(size.width(), size.height() + self.LETTER_HEIGHT)

    def paintSection(self, painter, rect, logical_index):
        painter.save()
        super().paintSection(painter, rect, logical_index)
        painter.restore()
        if not rect.isValid():
            return
        painter.save()
        font = painter.font()
        font.setBold(False)
        font.setPointSizeF(max(6.0, font.pointSizeF() * 0.85))
        painter.setFont(font)
        color = self.palette().color(self.foregroundRole())
        color.setAlpha(170)
        painter.setPen(color)
        painter.drawText(rect.adjusted(0, 3, 0, 0),
                         int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                         column_letter(self.visualIndex(logical_index)))
        painter.restore()


class SheetTable(QTableWidget):
    """QTableWidget with spreadsheet keyboard habits: Enter commits and moves down."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHorizontalHeader(LetteredHeader(self))
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.horizontalHeader().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setTabKeyNavigation(True)

    def step(self, rows: int = 0, columns: int = 0):
        row, column = self.currentRow() + rows, self.currentColumn() + columns
        if 0 <= row < self.rowCount() and 0 <= column < self.columnCount():
            self.setCurrentCell(row, column)

    def keyPressEvent(self, event):
        enter = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if enter and self.state() != QAbstractItemView.State.EditingState and mods in (
            Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier,
        ):
            self.step(-1 if mods == Qt.KeyboardModifier.ShiftModifier else 1)
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEditor(self, editor, hint):
        super().closeEditor(editor, hint)
        # The delegate reports Enter/Return as SubmitModelCache: commit, then move like a spreadsheet.
        if hint == QAbstractItemDelegate.EndEditHint.SubmitModelCache:
            shift = QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
            self.step(-1 if shift else 1)

    def finish_editing(self):
        """Commit an open cell editor so structural edits never discard typing."""
        editor = QApplication.focusWidget()
        if (
            self.state() == QAbstractItemView.State.EditingState
            and editor is not None
            and self.viewport().isAncestorOf(editor)
        ):
            self.commitData(editor)
            super().closeEditor(editor, QAbstractItemDelegate.EndEditHint.NoHint)


class FindBar(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        find_row = QHBoxLayout()
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("Find in table…")
        self.find_edit.setClearButtonEnabled(True)
        self.case_box = QCheckBox("Match case")
        self.whole_box = QCheckBox("Whole cell")
        self.prev_button = QPushButton("↑ Previous")
        self.next_button = QPushButton("↓ Next")
        self.count_label = QLabel("")
        self.count_label.setObjectName("muted")
        self.count_label.setMinimumWidth(90)
        self.close_button = QPushButton("✕")
        self.close_button.setToolTip("Close (Esc)")
        self.close_button.setFixedWidth(34)
        for widget in (self.find_edit, self.case_box, self.whole_box, self.prev_button,
                       self.next_button, self.count_label, self.close_button):
            find_row.addWidget(widget, 1 if widget is self.find_edit else 0)
        layout.addLayout(find_row)

        self.replace_row = QWidget()
        replace_layout = QHBoxLayout(self.replace_row)
        replace_layout.setContentsMargins(0, 0, 0, 0)
        self.replace_edit = QLineEdit()
        self.replace_edit.setPlaceholderText("Replace with…")
        self.replace_button = QPushButton("Replace")
        self.replace_all_button = QPushButton("Replace all")
        replace_layout.addWidget(self.replace_edit, 1)
        replace_layout.addWidget(self.replace_button)
        replace_layout.addWidget(self.replace_all_button)
        layout.addWidget(self.replace_row)
        self.hide()


def _tool_icon(key, color):
    """Render a simple line icon without depending on a desktop icon theme."""
    icon = QIcon()
    for scale in (1, 2):
        pixmap = QPixmap(18 * scale, 18 * scale)
        pixmap.setDevicePixelRatio(scale)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(color), 1.5, cap=Qt.PenCapStyle.RoundCap,
                            join=Qt.PenJoinStyle.RoundJoin))
        if key in ('undo', 'redo'):
            if key == 'redo':
                painter.translate(18, 0)
                painter.scale(-1, 1)
            path = QPainterPath()
            path.moveTo(3, 7)
            path.lineTo(10, 7)
            path.cubicTo(17, 7, 17, 15, 10, 15)
            painter.drawPath(path)
            painter.drawLine(3, 7, 7, 3)
            painter.drawLine(3, 7, 7, 11)
        elif key == 'cut':
            painter.drawEllipse(QRectF(2, 10, 5, 5))
            painter.drawEllipse(QRectF(11, 10, 5, 5))
            painter.drawLine(6, 11, 14, 2)
            painter.drawLine(12, 11, 4, 2)
        elif key == 'copy':
            painter.drawRoundedRect(QRectF(6, 6, 9, 10), 1, 1)
            path = QPainterPath()
            path.moveTo(3, 12)
            path.lineTo(3, 2)
            path.lineTo(12, 2)
            painter.drawPath(path)
        elif key == 'paste':
            painter.drawRoundedRect(QRectF(3, 4, 12, 12), 1, 1)
            painter.drawRect(QRectF(6, 2, 6, 4))
            painter.drawLine(6, 9, 12, 9)
            painter.drawLine(6, 12, 12, 12)
        elif key in ('row_below', 'delete_rows'):
            painter.drawRoundedRect(QRectF(2, 3, 14, 5), 1, 1)
            painter.drawLine(7, 3, 7, 8)
            painter.drawLine(12, 3, 12, 8)
            painter.drawLine(6, 13, 12, 13)
            if key == 'row_below':
                painter.drawLine(9, 10, 9, 16)
        else:  # Find / Find and replace
            painter.drawEllipse(QRectF(2, 2, 9, 9))
            painter.drawLine(10, 10, 15, 15)
            if key == 'replace':
                painter.drawLine(12, 5, 16, 5)
                painter.drawLine(14, 3, 16, 5)
                painter.drawLine(14, 7, 16, 5)
        painter.end()
        icon.addPixmap(pixmap)
    return icon


class SpreadsheetController(QObject):
    """Owns every Data Studio action, its shortcut, menus and the find bar."""

    def __init__(self, window, table: SheetTable, page: QWidget, find_bar: FindBar, stats_label: QLabel):
        super().__init__(window)
        self.window = window
        self.table = table
        self.page = page
        self.find_bar = find_bar
        self.stats_label = stats_label
        self.actions: dict[str, QAction] = {}
        self.labels: dict[str, str] = {}  # base action names (menu text changes with context)
        self.groups: list[tuple[str, list[str]]] = []
        # True while the selection was made with the row numbers (or Shift+Space), so
        # Cut/Copy/Paste work on whole rows; a cell range that happens to span
        # every column is still copied and pasted as cells.
        self._row_mode = False
        self._row_clipboard = None  # what the last Copy/Cut rows kept besides the text
        self._cut_rows = None  # the last Cut rows, until something else changes the sheet
        self._build_actions()
        self._wire()

    # ------------------------------------------------------------ action setup
    def _action(self, key, group, text, slot, shortcuts=(), scope="table"):
        action = QAction(text, self.window)
        if shortcuts:
            action.setShortcuts([QKeySequence(s) for s in shortcuts])
        if scope == "window":
            action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            self.window.addAction(action)
        else:
            action.setShortcutContext(WIDGET_SCOPE)
            {"table": self.table, "page": self.page, "find": self.find_bar}[scope].addAction(action)
        action.triggered.connect(lambda _checked=False: slot())
        if shortcuts:
            action.setToolTip(f"{text} ({QKeySequence(shortcuts[0]).toString(QKeySequence.SequenceFormat.NativeText)})")
        self.actions[key] = action
        self.labels[key] = text
        for name, keys in self.groups:
            if name == group:
                keys.append(key)
                break
        else:
            self.groups.append((group, [key]))
        return action

    def _build_actions(self):
        a = self._action
        w = self.window
        a("undo", "Edit", "Undo", w.undo, ["Ctrl+Z"], "window")
        a("redo", "Edit", "Redo", w.redo, ["Ctrl+Shift+Z", "Ctrl+Y"], "window")
        a("cut", "Edit", "Cut", self.cut, ["Ctrl+X"])
        a("copy", "Edit", "Copy", self.copy, ["Ctrl+C"])
        a("paste", "Edit", "Paste", self.paste, ["Ctrl+V"])
        a("clear", "Edit", "Clear cells", self.clear, ["Delete", "Backspace"])
        a("select_all", "Edit", "Select all", self.table.selectAll, ["Ctrl+A"])
        a("select_rows", "Edit", "Select entire row", self.select_rows, ["Shift+Space"])
        a("select_columns", "Edit", "Select entire column", self.select_columns, ["Ctrl+Space"])
        a("find", "Edit", "Find…", lambda: self.show_find(False), ["Ctrl+F"], "page")
        a("replace", "Edit", "Find and replace…", lambda: self.show_find(True), ["Ctrl+H"], "page")
        a("find_next", "Edit", "Find next", lambda: self.find_step(1), ["F3"], "page")
        a("find_prev", "Edit", "Find previous", lambda: self.find_step(-1), ["Shift+F3"], "page")
        a("close_find", "Edit", "Close find bar", self.hide_find, ["Escape"], "find")
        a("goto", "Edit", "Go to row…", self.goto_row, ["Ctrl+G"])

        a("row_above", "Rows", "Insert row above", lambda: self.insert_rows(above=True), ["Ctrl+Shift+Return", "Ctrl+Shift+Enter"])
        a("row_below", "Rows", "Insert row below", lambda: self.insert_rows(above=False), ["Ctrl+Return", "Ctrl+Enter"])
        a("duplicate_rows", "Rows", "Duplicate rows", self.duplicate_rows, ["Ctrl+Shift+D"])
        a("delete_rows", "Rows", "Delete rows", self.delete_rows, ["Ctrl+Delete"])
        a("move_up", "Rows", "Move rows up", lambda: self.move_rows(-1), ["Alt+Up"])
        a("move_down", "Rows", "Move rows down", lambda: self.move_rows(1), ["Alt+Down"])
        a("remove_duplicates", "Rows", "Remove duplicate rows", self.remove_duplicates)
        a("remove_empty", "Rows", "Remove empty rows", self.remove_empty)

        a("col_left", "Columns", "Insert column left", lambda: self.insert_column(left=True), ["Ctrl+Alt+Shift+Return"])
        a("col_right", "Columns", "Insert column right", lambda: self.insert_column(left=False), ["Ctrl+Alt+Return"])
        a("delete_columns", "Columns", "Delete columns", self.delete_columns, ["Ctrl+Shift+Delete"])
        a("move_left", "Columns", "Move column left", lambda: self.move_column(-1), ["Alt+Left"])
        a("move_right", "Columns", "Move column right", lambda: self.move_column(1), ["Alt+Right"])
        a("rename_column", "Columns", "Rename column…", self.rename_column, ["Shift+F2"])
        a("promote", "Columns", "Use row as column names", self.promote_row, ["Ctrl+Shift+H"])
        a("demote", "Columns", "Move column names into a row", self.demote_header)

        a("sort_asc", "Data", "Sort A → Z by column", lambda: self.sort(False), ["Ctrl+Alt+S"])
        a("sort_desc", "Data", "Sort Z → A by column", lambda: self.sort(True), ["Ctrl+Alt+Shift+S"])
        a("fill_down", "Data", "Fill down", self.fill_down, ["Ctrl+D"])
        a("fill_right", "Data", "Fill right", self.fill_right, ["Ctrl+R"])
        a("trim", "Data", "Trim whitespace", lambda: self.transform("trim"))
        a("upper", "Data", "UPPERCASE", lambda: self.transform("upper"))
        a("lower", "Data", "lowercase", lambda: self.transform("lower"))
        a("title", "Data", "Title Case", lambda: self.transform("title"))

        a("shortcuts", "Help", "Keyboard shortcuts", self.show_shortcuts, ["F1", "Ctrl+/"], "window")

    _TOOL_GROUPS = (
        ('undo', 'redo'), ('cut', 'copy', 'paste'), ('row_below', 'delete_rows'), ('find', 'replace'),
    )

    def create_toolbar(self):
        from PyQt6.QtWidgets import QToolBar

        bar = QToolBar('Spreadsheet tools', self.page)
        bar.setObjectName('spreadsheetToolbar')
        bar.setAccessibleName('Spreadsheet tools')
        bar.setMovable(False)
        bar.setFloatable(False)
        bar.setIconSize(QSize(18, 18))
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        bar.setStyleSheet('''
            QToolBar { spacing: 3px; padding: 3px; border: 0; }
            QToolButton { padding: 5px; border: 1px solid transparent; border-radius: 5px; }
            QToolButton:hover { border-color: #64748b; }
            QToolButton:focus { border-color: #0284c7; }
            QToolButton:pressed { background: rgba(100, 116, 139, 90); }
        ''')
        self.refresh_toolbar_icons(self.window.dark_mode)
        for index, group in enumerate(self._TOOL_GROUPS):
            if index:
                bar.addSeparator()
            for key in group:
                action = self.actions[key]
                bar.addAction(action)
                button = bar.widgetForAction(action)
                button.setAccessibleName(action.text())
                button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        return bar

    def refresh_toolbar_icons(self, dark):
        color = '#e5e7eb' if dark else '#334155'
        for group in self._TOOL_GROUPS:
            for key in group:
                self.actions[key].setIcon(_tool_icon(key, color))

    def _wire(self):
        self.table.customContextMenuRequested.connect(self._cell_menu)
        header = self.table.horizontalHeader()
        header.customContextMenuRequested.connect(self._header_menu)
        header.sectionDoubleClicked.connect(self._rename_section)
        self.table.itemSelectionChanged.connect(self.update_stats)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        numbers = self.table.verticalHeader()
        numbers.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        numbers.customContextMenuRequested.connect(self._row_header_menu)
        # QTableView selects the rows first (it connected earlier), then row mode is set.
        numbers.sectionPressed.connect(self._row_numbers_used)
        numbers.sectionEntered.connect(self._row_numbers_used)

        bar = self.find_bar
        bar.find_edit.textChanged.connect(lambda _text: self.find_step(0))
        bar.case_box.toggled.connect(lambda _on: self.find_step(0))
        bar.whole_box.toggled.connect(lambda _on: self.find_step(0))
        bar.find_edit.returnPressed.connect(self._find_enter)
        bar.next_button.clicked.connect(lambda: self.find_step(1))
        bar.prev_button.clicked.connect(lambda: self.find_step(-1))
        bar.replace_edit.returnPressed.connect(self.replace_one)
        bar.replace_button.clicked.connect(self.replace_one)
        bar.replace_all_button.clicked.connect(self.replace_all)
        bar.close_button.clicked.connect(self.hide_find)

    # ----------------------------------------------------------------- menus
    def _fill(self, menu: QMenu, keys):
        for key in keys:
            menu.addSeparator() if key is None else menu.addAction(self.actions[key])
        return menu

    def add_menus(self, menubar: QMenuBar):
        """One Edit menu holding every Data Studio command, each showing its shortcut."""
        edit = self._fill(menubar.addMenu("&Edit"), (
            "undo", "redo", None, "cut", "copy", "paste", "clear", None, "select_all",
            "select_rows", "select_columns", None, "find", "replace", "find_next", "find_prev",
            "goto", None,
        ))
        for title, keys in (
            ("&Rows", ("row_above", "row_below", "duplicate_rows", "delete_rows", None,
                       "move_up", "move_down", None, "remove_duplicates", "remove_empty")),
            ("&Columns", ("col_left", "col_right", "delete_columns", None, "move_left",
                          "move_right", None, "rename_column", "promote", "demote")),
            ("S&ort and fill", ("sort_asc", "sort_desc", None, "fill_down", "fill_right")),
            ("&Text", ("trim", "upper", "lower", "title")),
        ):
            self._fill(edit.addMenu(title), keys)
        edit.addSeparator()
        edit.addAction(self.actions["shortcuts"])
        edit.aboutToShow.connect(self.refresh_labels)
        self.edit_menu = edit
        return edit

    def add_help_menu(self, menubar: QMenuBar):
        menu = menubar.addMenu("&Help")
        menu.addAction(self.actions["shortcuts"])
        menu.addSeparator()
        menu.addAction("About Summit Form Converter", self.show_about)
        return menu

    def show_about(self):
        import appinfo
        from PyQt6.QtWidgets import QMessageBox
        kind = {'frozen': 'bundled application', 'system-package': 'system package',
                'source': 'source / pip'}[appinfo.install_kind()]
        QMessageBox.about(
            self.window, "About Summit Form Converter",
            f"<b>Summit Form Converter {appinfo.__version__}</b><br>Installed as: {kind}<br><br>"
            "Copyright © 2026 Constantine Luke Matthew Bubar<br>"
            "Free software under the GNU General Public License v3.0 or later. "
            "It comes with ABSOLUTELY NO WARRANTY.<br><br>"
            "Content packs are separate works under their own licences.")

    def _clipboard_columns(self):
        """Columns put on the clipboard by this app, or None."""
        mime = QApplication.clipboard().mimeData()
        if mime is None or not mime.hasFormat(COLUMN_MIME):
            return None
        try:
            columns = json.loads(bytes(mime.data(COLUMN_MIME)).decode("utf-8"))["columns"]
        except (ValueError, KeyError, TypeError):
            return None
        if not isinstance(columns, list) or not all(isinstance(c, list) and c for c in columns):
            return None
        return [[str(value) for value in column] for column in columns] or None

    def _clipboard_rows(self):
        """Whole rows put on the clipboard by this app, or None.

        ``values`` is the text of each row; ``payload`` the row types, PDF sources
        and formulas kept by Copy/Cut rows, when they still belong to this sheet.
        """
        mime = QApplication.clipboard().mimeData()
        if mime is None or not mime.hasFormat(ROW_MIME):
            return None
        try:
            data = json.loads(bytes(mime.data(ROW_MIME)).decode("utf-8"))
            values, token = data["rows"], data.get("token")
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
        if not isinstance(values, list) or not values or not all(isinstance(row, list) for row in values):
            return None
        payload = self._row_clipboard
        if not payload or payload["token"] != token or payload["layout"] != self.window.sheet_layout():
            payload = None
        return {"values": [[str(value) for value in row] for row in values], "token": token,
                "payload": payload}

    def refresh_labels(self):
        """Say whether Cut/Copy/Paste act on whole rows or columns right now."""
        unit = "rows" if self._whole_rows() else "columns" if self._whole_columns() else ""
        for key in ("cut", "copy"):
            self.actions[key].setText(f"{self.labels[key]} {unit}" if unit else self.labels[key])
        if self._clipboard_columns() is not None:
            paste = "Paste columns (insert left)"
        elif (clip := self._clipboard_rows()) is not None:
            into_empty = self._row_paste_target(len(clip["values"]))[1]
            paste = "Paste rows" if into_empty else "Paste rows (insert above)"
        else:
            paste = self.labels["paste"]
        self.actions["paste"].setText(paste)

    def _menu(self, keys, pos, source):
        self.refresh_labels()
        menu = QMenu(self.table)
        for key in keys:
            menu.addSeparator() if key is None else menu.addAction(self.actions[key])
        menu.exec(source.mapToGlobal(pos))

    def _cell_menu(self, pos):
        if not self.window.rows:
            return
        self._menu(("cut", "copy", "paste", "clear", None, "row_above", "row_below",
                    "duplicate_rows", "delete_rows", None, "col_left", "col_right",
                    "delete_columns", "rename_column", None, "sort_asc", "sort_desc",
                    "fill_down", "fill_right", None, "promote"), pos, self.table.viewport())

    def _header_menu(self, pos):
        column = self.table.horizontalHeader().logicalIndexAt(pos)
        if column < 0 or not self.window.rows:
            return
        if column not in self._whole_columns():
            self.table.selectColumn(column)
        self._menu(("cut", "copy", "paste", None, "rename_column", None, "col_left", "col_right",
                    "delete_columns", None, "move_left", "move_right", None, "sort_asc",
                    "sort_desc"),
                   pos, self.table.horizontalHeader())

    def _row_header_menu(self, pos):
        numbers = self.table.verticalHeader()
        row = numbers.logicalIndexAt(pos)
        if row < 0 or not self.window.rows:
            return
        if row not in self._whole_rows():
            self.select(row, 0, row, self.table.columnCount() - 1)
            self._row_mode = True
        self._menu(("cut", "copy", "paste", None, "row_above", "row_below", "duplicate_rows",
                    "delete_rows", None, "move_up", "move_down"), pos, numbers.viewport())

    def _row_numbers_used(self, _row):
        self._row_mode = True

    def _selection_changed(self):
        self._row_mode = False  # the row numbers set it again after they select

    # ------------------------------------------------------- selection helpers
    def _cells(self) -> list[tuple[int, int]]:
        rows, cols = self.table.rowCount(), self.table.columnCount()
        cells = sorted({(i.row(), i.column()) for i in self.table.selectedIndexes()
                        if i.row() < rows and i.column() < cols})
        if not cells and self.table.currentRow() >= 0 and self.table.currentColumn() >= 0:
            cells = [(self.table.currentRow(), self.table.currentColumn())]
        return cells

    def _box(self):
        return ops.bounding_box(self._cells())

    def _rows(self) -> list[int]:
        return sorted({r for r, _ in self._cells()})

    def _columns(self) -> list[int]:
        return sorted({c for _, c in self._cells()})

    def _whole_columns(self) -> list[int]:
        """Columns that are selected top to bottom (header click, Ctrl+Space), else []."""
        # With a single row every selected cell would count as a "whole column", which
        # would make Ctrl+X delete columns unexpectedly; column mode needs 2+ rows.
        if self.table.rowCount() < 2 or not self.table.selectedIndexes():
            return []
        model = self.table.selectionModel()
        columns = self._columns()
        if columns and all(model.isColumnSelected(c, QModelIndex()) for c in columns):
            return columns
        return []

    def _whole_rows(self) -> list[int]:
        """Rows picked by their row numbers (or Shift+Space), each selected end to end, else []."""
        if not self._row_mode or not self.table.columnCount() or not self.table.selectedIndexes():
            return []
        model = self.table.selectionModel()
        rows = self._rows()
        if rows and all(model.isRowSelected(r, QModelIndex()) for r in rows):
            return rows
        return []

    def select(self, top, left, bottom=None, right=None, current=None):
        rows, cols = self.table.rowCount(), self.table.columnCount()
        if not rows or not cols:
            return
        clamp = lambda value, size: max(0, min(value, size - 1))  # noqa: E731
        top, left = clamp(top, rows), clamp(left, cols)
        bottom = clamp(top if bottom is None else bottom, rows)
        right = clamp(left if right is None else right, cols)
        row, column = current if current else (top, left)
        self.table.setCurrentCell(clamp(row, rows), clamp(column, cols))
        self.table.clearSelection()
        self.table.setRangeSelected(QTableWidgetSelectionRange(top, left, bottom, right), True)

    def _ready(self) -> bool:
        self.table.finish_editing()
        if not self.window.rows:
            self.window.statusBar().showMessage("Import a PDF or CSV first", 2500)
            return False
        return True

    def _commit(self, rows, message=None, select=None, row_origin=None, column_origin=None, pasted=None):
        """Install an edited table as one undo step.

        Edits that add, remove or reorder rows or columns pass where each one came
        from (``row_origin`` / ``column_origin``: the old index, or None for a new
        one), so an extraction keeps every cell's PDF source, row type and formula
        with the cell, and formula references follow it as in Excel. ``pasted``
        gives pasted rows the data they were copied with.
        """
        self.window.commit_sheet_change(rows, row_origin, column_origin, pasted=pasted)
        self.window.unsaved_changes = True
        if select:
            self.select(*select)
        if message:
            self.window.statusBar().showMessage(message, 3000)

    def _need_cells(self):
        box = self._box()
        if box is None:
            self.window.statusBar().showMessage("Select a cell first", 2500)
        return box

    # -------------------------------------------------------------- edit ops
    def copy(self, cut=False):
        if not self._ready():
            return
        if rows := self._whole_rows():
            self._copy_rows(rows, cut)
            return
        if columns := self._whole_columns():
            self._copy_columns(columns, cut)
            return
        if (box := self._need_cells()) is None:
            return
        QApplication.clipboard().setText(ops.to_tsv(self.window.rows, *box))
        top, left, bottom, right = box
        size = f"{bottom - top + 1}×{right - left + 1}"
        if cut:
            self._commit(ops.clear_cells(self.window.rows, self._cells()), f"Cut {size} cells", box)
        else:
            self.window.statusBar().showMessage(f"Copied {size} cells", 2500)

    def cut(self):
        self.copy(cut=True)

    def _copy_columns(self, columns, cut):
        mime = QMimeData()
        mime.setText(ops.columns_to_tsv(self.window.rows, columns))  # header row included
        payload = {"columns": ops.extract_columns(self.window.rows, columns)}
        mime.setData(COLUMN_MIME, json.dumps(payload).encode("utf-8"))
        QApplication.clipboard().setMimeData(mime)
        label = f"{len(columns)} column{'s' * (len(columns) > 1)}"
        if not cut:
            self.window.statusBar().showMessage(f"Copied {label} — paste with Ctrl+V to insert", 3000)
            return
        try:
            updated = ops.delete_columns(self.window.rows, columns)
        except ValueError:
            self.window.statusBar().showMessage(
                f"Copied {label}; a table needs at least one column, so nothing was removed", 4000)
            return
        landing = min(columns[0], ops.width(updated) - 1)
        self._commit(updated, f"Cut {label} — select a column and press Ctrl+V to insert it there",
                     (0, landing),
                     column_origin=ops.origin_after_delete(ops.width(self.window.rows), columns))

    def _paste_columns(self, columns):
        selected = self._columns() if self.table.columnCount() else []
        at = selected[0] if selected else ops.width(self.window.rows)
        rows = self.window.rows
        updated = ops.insert_columns(rows, at, columns)
        last_row = ops.body_count(updated) - 1
        self._commit(updated, f"Inserted {len(columns)} column{'s' * (len(columns) > 1)}",
                     (0, at, last_row, at + len(columns) - 1),
                     ops.origin_after_growth(ops.body_count(rows), ops.body_count(updated)),
                     ops.origin_after_insert(ops.width(rows), at, len(columns)))

    # Whole rows work like whole columns: Cut takes them out of the table and Paste
    # puts them back where you choose, so cut + paste moves rows. Each row keeps its
    # type (data, group, subtotal), PDF sources, check marks and formulas.
    def _copy_rows(self, rows, cut):
        w = self.window
        token = uuid.uuid4().hex
        mime = QMimeData()
        mime.setText(ops.rows_to_tsv(w.rows, rows))  # plain text for other spreadsheets
        values = [list(w.rows[r + 1]) for r in rows]
        mime.setData(ROW_MIME, json.dumps({"token": token, "rows": values}).encode("utf-8"))
        self._row_clipboard = {"token": token, "layout": w.sheet_layout(),
                               "rows": w.sheet_rows_payload(rows)}
        self._cut_rows = None
        QApplication.clipboard().setMimeData(mime)
        label = f"{len(rows)} row{'s' * (len(rows) > 1)}"
        them = "them" if len(rows) > 1 else "it"
        if not cut:
            w.statusBar().showMessage(
                f"Copied {label} — select a row and press Ctrl+V to insert {them} there", 3000)
            return
        body = ops.body_count(w.rows)
        left = body - len(rows)
        landing = (min(rows[0], left - 1), max(0, self.table.currentColumn())) if left else None
        self._commit(ops.delete_rows(w.rows, rows),
                     f"Cut {label} — select a row and press Ctrl+V to move {them} there",
                     landing, ops.origin_after_delete(body, rows))
        entry = w.undo_stack[-1] if w.undo_stack else None
        if isinstance(entry, dict) and "state" in entry:
            # Pasted before anything else changes, the rows are moved, not re-made (_move_cut_rows).
            self._cut_rows = {"token": token, "sheet": w.active_sheet, "indexes": list(rows),
                              "entry": entry}

    def _row_paste_target(self, count):
        """(row, into_empty): pasted rows fill the selected rows if those are empty,
        otherwise they are inserted above the selection (at the end without one)."""
        rows = self.window.rows
        selected = self._rows() if self.table.rowCount() else []
        at = selected[0] if selected else ops.body_count(rows)
        return at, ops.blank_rows(rows, at, count)

    def _paste_rows(self, clip):
        w = self.window
        values = clip["values"]
        count = len(values)
        at, into_empty = self._row_paste_target(count)
        label = f"{count} row{'s' * (count > 1)}"
        cut = self._cut_rows
        if (cut and cut["token"] == clip["token"] and w.extraction_bundle is not None
                and w.active_sheet == cut["sheet"] and w.undo_stack and w.undo_stack[-1] is cut["entry"]):
            self._move_cut_rows(at, into_empty)
            message = f"Moved {label} to row {at + 1}"
        else:
            rows, body = w.rows, ops.body_count(w.rows)
            if into_empty:
                updated, row_origin = ops.paste_block(rows, at, 0, values), list(range(body))
            else:
                updated = ops.insert_row_block(rows, at, values)
                row_origin = ops.origin_after_insert(body, at, count)
            payload = clip["payload"]
            pasted = {at + i: row for i, row in enumerate(payload["rows"])} if payload else None
            w.commit_sheet_change(updated, row_origin,
                                  ops.origin_after_growth(ops.width(rows), ops.width(updated)),
                                  pasted=pasted)
            message = (f"Pasted {label} into row {at + 1}" if into_empty
                       else f"Inserted {label} at row {at + 1}")
        self._cut_rows = None  # pasting again inserts a copy
        w.unsaved_changes = True
        self.select(at, 0, at + count - 1, self.table.columnCount() - 1)
        self._row_mode = True
        w.statusBar().showMessage(message, 3000)

    def _move_cut_rows(self, at, into_empty):
        """Paste straight after Cut rows: move the rows there in one edit.

        Like Excel's Insert Cut Cells, formulas that refer to the moved cells follow
        them. Undo first takes back the paste, then the cut.
        """
        w, cut = self.window, self._cut_rows
        after_cut = w._sheet_snapshot()
        w._apply_sheet_snapshot(deepcopy(cut["entry"]))  # the sheet as it was before the cut
        moved = cut["indexes"]
        kept = [i for i in range(ops.body_count(w.rows)) if i not in set(moved)]
        order = [*kept[:at], *moved, *kept[at + (len(moved) if into_empty else 0):]]
        w.commit_sheet_change([list(w.rows[0]), *[list(w.rows[i + 1]) for i in order]], order,
                              user_edit=False)
        w.undo_stack[-1] = after_cut

    def paste(self):
        if not self._ready():
            return
        if (columns := self._clipboard_columns()) is not None:
            self._paste_columns(columns)
            return
        if (clip := self._clipboard_rows()) is not None:
            self._paste_rows(clip)
            return
        if (box := self._need_cells()) is None:
            return
        text = QApplication.clipboard().text()
        if not text:
            self.window.statusBar().showMessage("Clipboard is empty", 2500)
            return
        block = ops.parse_tsv(text)
        cells = self._cells()
        top, left = box[0], box[1]
        if len(block) == 1 and len(block[0]) == 1 and len(cells) > 1:
            self._commit(ops.set_cells(self.window.rows, cells, block[0][0]),
                         f"Pasted into {len(cells)} cells", box)
            return
        bottom, right = top + len(block) - 1, left + len(block[0]) - 1
        rows = self.window.rows
        updated = ops.paste_block(rows, top, left, block)  # may add rows/columns at the end
        self._commit(updated, f"Pasted {len(block)}×{len(block[0])} cells", (top, left, bottom, right),
                     ops.origin_after_growth(ops.body_count(rows), ops.body_count(updated)),
                     ops.origin_after_growth(ops.width(rows), ops.width(updated)))

    def clear(self):
        if not self._ready() or (box := self._need_cells()) is None:
            return
        cells = self._cells()
        self._commit(ops.clear_cells(self.window.rows, cells), f"Cleared {len(cells)} cells", box)

    def select_rows(self):
        rows = self._rows()
        if rows and self.table.columnCount():
            self.table.clearSelection()
            for row in rows:
                self.table.setRangeSelected(QTableWidgetSelectionRange(row, 0, row, self.table.columnCount() - 1), True)
            self._row_mode = True

    def select_columns(self):
        columns = self._columns()
        if columns and self.table.rowCount():
            self.table.clearSelection()
            for column in columns:
                self.table.setRangeSelected(QTableWidgetSelectionRange(0, column, self.table.rowCount() - 1, column), True)

    def goto_row(self):
        if not self._ready() or not self.table.rowCount():
            return
        count = self.table.rowCount()
        row, ok = prompter.get_int(self.window, "Go to row", f"Row number (1–{count}):",
                                   max(1, self.table.currentRow() + 1), 1, count, key='go_to_row')
        if ok:
            self.select(row - 1, max(0, self.table.currentColumn()))
            self.table.scrollToItem(self.table.item(row - 1, max(0, self.table.currentColumn())))

    # --------------------------------------------------------------- row ops
    def insert_rows(self, above: bool):
        if not self._ready():
            return
        rows = self._rows()
        column = max(0, self.table.currentColumn())
        count_before = ops.body_count(self.window.rows)
        if not rows:  # empty body: just add one row
            self._commit(ops.insert_rows(self.window.rows, 0), "Inserted a row", (0, column),
                         ops.origin_after_insert(count_before, 0))
            return
        count = rows[-1] - rows[0] + 1
        at = rows[0] if above else rows[-1] + 1
        self._commit(ops.insert_rows(self.window.rows, at, count),
                     f"Inserted {count} row{'s' * (count > 1)}", (at, column, at + count - 1, column),
                     ops.origin_after_insert(count_before, at, count))

    def duplicate_rows(self):
        if not self._ready() or not (rows := self._rows()):
            return
        count = ops.body_count(self.window.rows)
        updated, new = ops.duplicate_rows(self.window.rows, rows)
        after = rows[-1] + 1  # copies go below the last selected row
        self._commit(updated, f"Duplicated {len(rows)} row{'s' * (len(rows) > 1)}",
                     (new[0], 0, new[-1], self.table.columnCount() - 1),
                     [*range(after), *rows, *range(after, count)])

    def delete_rows(self):
        if not self._ready():
            return
        rows = self._rows()
        if not rows:
            self.window.statusBar().showMessage("Select one or more rows first", 2500)
            return
        column = max(0, self.table.currentColumn())
        self._commit(ops.delete_rows(self.window.rows, rows),
                     f"Deleted {len(rows)} row{'s' * (len(rows) > 1)}", (rows[0], column),
                     ops.origin_after_delete(ops.body_count(self.window.rows), rows))

    def move_rows(self, delta):
        if not self._ready() or not (rows := self._rows()):
            return
        updated, new = ops.move_rows(self.window.rows, rows, delta)
        if new == rows:
            return
        box = self._box()
        self._commit(updated, None, (box[0] + delta, box[1], box[2] + delta, box[3]),
                     ops.move_order(ops.body_count(self.window.rows), rows, delta))

    def remove_duplicates(self):
        if not self._ready():
            return
        kept = ops.unique_row_indexes(self.window.rows)
        updated, removed = ops.remove_duplicate_rows(self.window.rows)
        if removed:
            self._commit(updated, f"Removed {removed} duplicate row{'s' * (removed > 1)}",
                         row_origin=kept)
        else:
            self.window.statusBar().showMessage("No duplicate rows found", 2500)

    def remove_empty(self):
        if not self._ready():
            return
        kept = ops.nonempty_row_indexes(self.window.rows)
        updated, removed = ops.remove_empty_rows(self.window.rows)
        if removed:
            self._commit(updated, f"Removed {removed} empty row{'s' * (removed > 1)}", row_origin=kept)
        else:
            self.window.statusBar().showMessage("No empty rows found", 2500)

    # ------------------------------------------------------------ column ops
    def insert_column(self, left: bool):
        if not self._ready():
            return
        columns = self._columns()
        at = (columns[0] if left else columns[-1] + 1) if columns else ops.width(self.window.rows)
        row = max(0, self.table.currentRow())
        self._commit(ops.insert_column(self.window.rows, at), "Inserted a column", (row, at),
                     column_origin=ops.origin_after_insert(ops.width(self.window.rows), at))

    def delete_columns(self):
        if not self._ready() or not (columns := self._columns()):
            return
        try:
            updated = ops.delete_columns(self.window.rows, columns)
        except ValueError as error:
            self.window.statusBar().showMessage(str(error), 3000)
            return
        self._commit(updated, f"Deleted {len(columns)} column{'s' * (len(columns) > 1)}",
                     (max(0, self.table.currentRow()), columns[0]),
                     column_origin=ops.origin_after_delete(ops.width(self.window.rows), columns))

    def move_column(self, delta):
        if not self._ready() or not (columns := self._columns()):
            return
        updated, target = ops.move_column(self.window.rows, columns[0], delta)
        if target == columns[0]:
            return
        box = self._box()
        order = list(range(ops.width(self.window.rows)))
        order[columns[0]], order[target] = order[target], order[columns[0]]
        self._commit(updated, None, (box[0], target, box[2], target), column_origin=order)

    def rename_column(self, column=None):
        if not self._ready():
            return
        column = self.table.currentColumn() if column is None else column
        if column < 0:
            return
        current = self.window.rows[0][column]
        name, ok = prompter.get_text(self.window, "Rename column", "Column name:", text=current,
                                     key='rename_column')
        if ok and name.strip() and name.strip() != current:
            self._commit(ops.rename_column(self.window.rows, column, name),
                         f"Renamed column to “{name.strip()}”", (max(0, self.table.currentRow()), column))

    def _rename_section(self, column):
        self.rename_column(column)

    def promote_row(self):
        if not self._ready() or (row := self.table.currentRow()) < 0:
            return
        kept = ops.origin_after_delete(ops.body_count(self.window.rows), [row])
        self._commit(ops.promote_row_to_header(self.window.rows, row),
                     f"Row {row + 1} is now the column names", (max(0, row - 1), max(0, self.table.currentColumn())),
                     row_origin=kept)

    def demote_header(self):
        if not self._ready():
            return
        self._commit(ops.demote_header(self.window.rows), "Column names moved into row 1", (0, 0),
                     row_origin=ops.origin_after_insert(ops.body_count(self.window.rows), 0))

    # -------------------------------------------------------------- data ops
    def sort(self, descending):
        if not self._ready() or (column := self.table.currentColumn()) < 0:
            return
        name = self.window.rows[0][column]
        order = ops.sort_order(self.window.rows, column, descending)
        self._commit(ops.sort_rows(self.window.rows, column, descending),
                     f"Sorted by “{name}” {'Z → A' if descending else 'A → Z'}", (0, column),
                     row_origin=order)

    def fill_down(self):
        if not self._ready() or (box := self._need_cells()) is None:
            return
        self._commit(ops.fill_down(self.window.rows, *box), "Filled down", box)

    def fill_right(self):
        if not self._ready() or (box := self._need_cells()) is None:
            return
        self._commit(ops.fill_right(self.window.rows, *box), "Filled right", box)

    def transform(self, name):
        if not self._ready() or (box := self._need_cells()) is None:
            return
        updated, changed = ops.transform_cells(self.window.rows, self._cells(), ops.TEXT_TRANSFORMS[name])
        if changed:
            self._commit(updated, f"Updated {changed} cell{'s' * (changed > 1)}", box)
        else:
            self.window.statusBar().showMessage("No cells needed changing", 2500)

    # --------------------------------------------------------- find/replace
    def show_find(self, replace):
        self.table.finish_editing()
        bar = self.find_bar
        bar.show()
        bar.replace_row.setVisible(replace)
        if not bar.find_edit.text() and self.table.currentItem() and self.table.currentItem().text():
            bar.find_edit.setText(self.table.currentItem().text().splitlines()[0][:80])
        bar.find_edit.setFocus()
        bar.find_edit.selectAll()
        self.find_step(0)

    def hide_find(self):
        self.find_bar.hide()
        self.table.setFocus()

    def _matches(self):
        bar = self.find_bar
        return ops.find_cells(self.window.rows, bar.find_edit.text(),
                              bar.case_box.isChecked(), bar.whole_box.isChecked())

    def _find_enter(self):
        shift = QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
        self.find_step(-1 if shift else 1)

    def find_step(self, step):
        """step: 1 = next, -1 = previous, 0 = first match at/after the current cell."""
        if not self.find_bar.isVisible() and step != 0:
            self.show_find(False)
            return
        query = self.find_bar.find_edit.text()
        matches = self._matches()
        if not query:
            self.find_bar.count_label.setText("")
            return
        if not matches:
            self.find_bar.count_label.setText("No matches")
            return
        current = (self.table.currentRow(), self.table.currentColumn())
        if step > 0:
            index = bisect.bisect_right(matches, current)
        elif step < 0:
            index = bisect.bisect_left(matches, current) - 1
        else:
            index = bisect.bisect_left(matches, current)
        index %= len(matches)
        row, column = matches[index]
        self.select(row, column)
        self.table.scrollToItem(self.table.item(row, column))
        self.find_bar.count_label.setText(f"{index + 1} of {len(matches)}")

    def replace_one(self):
        if not self._ready():
            return
        bar = self.find_bar
        current = (self.table.currentRow(), self.table.currentColumn())
        if current in self._matches():
            updated, changed = ops.replace_in_cells(
                self.window.rows, [current], bar.find_edit.text(), bar.replace_edit.text(),
                bar.case_box.isChecked(), bar.whole_box.isChecked(),
            )
            if changed:
                self._commit(updated, "Replaced 1 cell", (*current,))
        self.find_step(1)

    def replace_all(self):
        if not self._ready():
            return
        bar = self.find_bar
        matches = self._matches()
        updated, changed = ops.replace_in_cells(
            self.window.rows, matches, bar.find_edit.text(), bar.replace_edit.text(),
            bar.case_box.isChecked(), bar.whole_box.isChecked(),
        )
        if changed:
            self._commit(updated, f"Replaced in {changed} cell{'s' * (changed > 1)}")
        bar.count_label.setText(f"Replaced {changed}")

    # ------------------------------------------------------------ statistics
    def update_stats(self):
        rows = self.window.rows
        cells = [(r, c) for r, c in self._cells() if r + 1 < len(rows) and c < ops.width(rows)]
        if len(cells) < 2:
            self.stats_label.setText("")
            return
        stats = ops.selection_stats(rows[r + 1][c] for r, c in cells)
        parts = [f"Count {stats['count']:,}"]
        if stats["numeric"]:
            fmt = ops.format_number
            parts = [f"Sum {fmt(stats['sum'])}", f"Avg {fmt(stats['average'])}",
                     f"Min {fmt(stats['min'])}", f"Max {fmt(stats['max'])}", *parts]
        self.stats_label.setText("  ·  ".join(parts))

    # ------------------------------------------------------------- help sheet
    def shortcut_rows(self):
        """(group, action text, shortcut text) for every action that has a shortcut."""
        native = QKeySequence.SequenceFormat.NativeText
        result = []
        for group, keys in self.groups:
            for key in keys:
                action = self.actions[key]
                if action.shortcuts():
                    result.append((group, self.labels[key].rstrip("…"),
                                   " or ".join(s.toString(native) for s in action.shortcuts())))
        result += [
            ("Navigation", "Edit cell", "F2, double-click, or start typing"),
            ("Navigation", "Commit and move down / up", "Enter / Shift+Enter"),
            ("Navigation", "Move right / left", "Tab / Shift+Tab"),
            ("Navigation", "First / last cell", "Ctrl+Home / Ctrl+End"),
            ("Navigation", "Extend selection", "Shift+Arrows, Shift+click, Ctrl+click"),
            ("Rows", "Select whole rows", "Click the row number (Ctrl/Shift+click for more) or Shift+Space"),
            ("Rows", "Cut / copy whole rows", "Select the rows, then Ctrl+X / Ctrl+C"),
            ("Rows", "Paste rows (inserted above the selection, or into empty rows)", "Ctrl+V"),
            ("Columns", "Select whole columns", "Click the header (Ctrl/Shift+click for more) or Ctrl+Space"),
            ("Columns", "Cut / copy whole columns", "Select the columns, then Ctrl+X / Ctrl+C"),
            ("Columns", "Paste columns (inserted left of the selection)", "Ctrl+V"),
            ("Columns", "Rename column", "Double-click the column header"),
        ]
        return result

    def show_shortcuts(self):
        dialog = QDialog(self.window)
        dialog.setWindowTitle("Edit keyboard shortcuts")
        dialog.resize(560, 640)
        layout = QVBoxLayout(dialog)
        browser = QTextBrowser()
        parts, last = [], None
        for group, text, keys in self.shortcut_rows():
            if group != last:
                if last is not None:
                    parts.append("</table>")
                parts.append(f"<h3>{html.escape(group)}</h3><table cellspacing='0' cellpadding='4' width='100%'>")
                last = group
            parts.append(f"<tr><td>{html.escape(text)}</td><td align='right'><b>{html.escape(keys)}</b></td></tr>")
        parts.append("</table>")
        browser.setHtml("".join(parts))
        layout.addWidget(browser)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        prompter.exec_dialog(dialog, key='shortcuts')
