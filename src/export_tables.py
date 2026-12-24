"""Export step: choose which tables an export writes, and in what order.

Every table is exported by default, in the order the Edit step lists them. A
user's choice is stored as ``{'order': [names], 'skip': [names]}`` (``None`` is the
default). Tables the choice does not know yet — a packing list made afterwards, a
rescan's new sheets — are ticked and take their Edit position; tables that no
longer exist are ignored. The choice is saved with the project.

Several tables are chosen at once the way a file manager does it: click one, then
shift-click another for the run between them, or Ctrl-click to add one. Ticking any
table in that selection ticks them all, so leaving ten of twelve tables out is two
clicks rather than ten.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                             QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from workspace_widgets import TickBoxDelegate

RAW_SHEET = 'Raw extraction'
# Bundle entries keyed by sheet name besides the ``sheet_*`` ones (roles, styles, marks…).
SHEET_MAPS = ('sheets', 'sources', 'schemas')


def plan(edit_order, choice=None):
    """[(name, included)] in export order for the tables listed in ``edit_order``."""
    edit_order = list(dict.fromkeys(edit_order))
    if not isinstance(choice, dict):
        return [(name, True) for name in edit_order]
    present = set(edit_order)
    order = [name for name in dict.fromkeys(choice.get('order') or ()) if name in present]
    for index, name in enumerate(edit_order):
        if name in order:
            continue
        # A table new to the choice goes right after the nearest table above it in Edit.
        above = next((edit_order[i] for i in range(index - 1, -1, -1) if edit_order[i] in order), None)
        order.insert(order.index(above) + 1 if above is not None else 0, name)
    skipped = set(choice.get('skip') or ())
    return [(name, name not in skipped) for name in order]


def choice_from(tables, edit_order):
    """The choice to store for [(name, included)]: ``None`` when it is the default."""
    names = [name for name, _ in tables]
    skip = [name for name, included in tables if not included]
    if not skip and names == list(dict.fromkeys(edit_order)):
        return None
    return {'order': names, 'skip': skip}


def valid_choice(value):
    """A choice read from a project, or ``None`` when it is missing or malformed."""
    if not isinstance(value, dict):
        return None
    order, skip = value.get('order'), value.get('skip', [])
    if not isinstance(order, list) or not isinstance(skip, list) or not all(
            isinstance(name, str) for name in order + skip):
        return None
    return {'order': list(order), 'skip': list(skip)}


def subset(bundle, names):
    """A shallow copy of ``bundle`` that holds only ``names``, in that order, in every
    per-sheet entry. Document details (pack, profile, warnings…) are kept; the original
    raw snapshot goes when the Raw extraction table is left out."""
    copy = dict(bundle)
    for key, value in bundle.items():
        if isinstance(value, dict) and (key in SHEET_MAPS or key.startswith('sheet_')):
            copy[key] = {name: value[name] for name in names if name in value}
    if RAW_SHEET not in names:
        copy.pop('original_raw', None)
    return copy


def summary(tables, edit_order):
    """One line saying what an export will hold, for the Export step."""
    names = [name for name, _ in tables]
    ticked = sum(bool(included) for _, included in tables)
    if not names:
        return 'Nothing to export yet.'
    if not ticked:
        return 'No tables ticked: tick at least one to export.'
    if len(names) == 1:
        return 'Exporting the table.'
    count = f'all {ticked} tables' if ticked == len(names) else f'{ticked} of {len(names)} tables'
    order = 'the Edit step’s order' if names == list(dict.fromkeys(edit_order)) else 'your order'
    return f'Exporting {count} in {order}.'


class ExportTablesPanel(QWidget):
    """Tick the tables to export and put them in order: drag, or Move up / Move down."""

    changed = pyqtSignal()  # the user ticked, unticked, moved or reset a table
    VISIBLE_ROWS = 8

    def __init__(self, parent=None):
        super().__init__(parent)
        self._edit_order = []
        self._loading = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        heading = QHBoxLayout()
        title = QLabel('Tables to export')
        title.setStyleSheet('font-size: 15pt; font-weight: 700;')
        heading.addWidget(title)
        self.status = QLabel()
        self.status.setObjectName('muted')
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        heading.addWidget(self.status, 1)
        layout.addLayout(heading)
        controls = QHBoxLayout()
        hint = QLabel('Untick a table to leave it out. Shift-click (or Ctrl-click) to choose several '
                      'and tick them together. Drag tables, or use Move up and Move down, to reorder.')
        hint.setObjectName('muted')
        hint.setWordWrap(True)
        controls.addWidget(hint, 1)
        self.tick_button = QPushButton('Tick')
        self.tick_button.setToolTip('Export every selected table')
        self.tick_button.clicked.connect(lambda: self.set_selected(True))
        self.untick_button = QPushButton('Untick')
        self.untick_button.setToolTip('Leave every selected table out of the export')
        self.untick_button.clicked.connect(lambda: self.set_selected(False))
        self.up_button = QPushButton('Move up')
        self.up_button.setToolTip('Export the selected table one place earlier (Alt+Up)')
        self.up_button.clicked.connect(lambda: self.move(-1))
        self.down_button = QPushButton('Move down')
        self.down_button.setToolTip('Export the selected table one place later (Alt+Down)')
        self.down_button.clicked.connect(lambda: self.move(1))
        self.reset_button = QPushButton('Reset')
        self.reset_button.setToolTip('Tick every table and export them in the order the Edit step lists them')
        self.reset_button.clicked.connect(self.reset)
        for button in (self.tick_button, self.untick_button, self.up_button, self.down_button,
                       self.reset_button):
            controls.addWidget(button)
        layout.addLayout(controls)
        self.list = QListWidget()
        self.list.setObjectName('exportTables')
        self.list.setAccessibleName('Tables to export')
        # Shift-click a range, Ctrl-click to add: ticking one of them ticks the lot.
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.list.setItemDelegate(TickBoxDelegate(self.list))
        self.list.itemChanged.connect(self._item_changed)
        # A drop is a row move in Qt 6; insert/remove are followed too, and the final state wins.
        for signal in (self.list.model().rowsMoved, self.list.model().rowsInserted,
                       self.list.model().rowsRemoved):
            signal.connect(self._rows_moved)
        self.list.currentRowChanged.connect(lambda _row: self._update_controls())
        self.list.itemSelectionChanged.connect(self._update_controls)
        layout.addWidget(self.list)
        for text, keys, step in (('Move table up', 'Alt+Up', -1), ('Move table down', 'Alt+Down', 1)):
            action = QAction(text, self)
            action.setShortcut(QKeySequence(keys))
            # Scoped to this panel: the Edit table and Organize PDF use the same keys.
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            action.triggered.connect(lambda _checked=False, step=step: self.move(step))
            self.addAction(action)
        self._fit_height()
        self._update_controls()

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_height()  # the style sheet's row padding is known once the list is polished

    def set_tables(self, tables, edit_order):
        """Show [(name, label, included)] in export order. ``edit_order`` is what Reset restores."""
        self._edit_order = list(dict.fromkeys(edit_order))
        wanted = [(name, label, bool(included)) for name, label, included in tables]
        if wanted != self._shown():
            current = self.current_name()
            self._loading = True
            try:
                self.list.clear()
                for name, label, included in wanted:
                    self.list.addItem(self._item(name, label, included))
                names = [name for name, _, _ in wanted]
                if current in names:
                    self.list.setCurrentRow(names.index(current))
            finally:
                self._loading = False
            self._fit_height()
        self._update_controls()

    def tables(self):
        """[(name, included)] as listed."""
        return [(name, included) for name, _, included in self._shown()]

    def current_name(self):
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def selected_names(self):
        """The tables the person has selected, in the order they are listed."""
        chosen = {id(item) for item in self.list.selectedItems()}
        return [self.list.item(row).data(Qt.ItemDataRole.UserRole)
                for row in range(self.list.count()) if id(self.list.item(row)) in chosen]

    def set_selected(self, included):
        """Tick (or untick) every selected table \u2014 the Tick / Untick buttons."""
        items = self.list.selectedItems() or []
        state = Qt.CheckState.Checked if included else Qt.CheckState.Unchecked
        changed = [item for item in items if item.checkState() != state]
        if not changed:
            return False
        self._loading = True
        try:
            for item in changed:
                item.setCheckState(state)
        finally:
            self._loading = False
        self._edited()
        return True

    def move(self, step):
        """Move the selected table ``step`` places (-1 earlier, 1 later)."""
        row = self.list.currentRow()
        target = row + step
        if row < 0 or not 0 <= target < self.list.count():
            return
        self._loading = True
        try:
            item = self.list.takeItem(row)
            self.list.insertItem(target, item)
            self.list.setCurrentRow(target)
        finally:
            self._loading = False
        self._edited()

    def reset(self):
        """Every table ticked, in the Edit step's order."""
        shown = {name: label for name, label, _ in self._shown()}
        order = [name for name in self._edit_order if name in shown]
        order += [name for name in shown if name not in order]
        current = self.current_name()
        self._loading = True
        try:
            self.list.clear()
            for name in order:
                self.list.addItem(self._item(name, shown[name], True))
            if current in order:
                self.list.setCurrentRow(order.index(current))
        finally:
            self._loading = False
        self._edited()

    @staticmethod
    def _item(name, label, included):
        item = QListWidgetItem(label)
        item.setData(Qt.ItemDataRole.UserRole, name)
        # Not drop-enabled: a dragged table lands between tables, never on one.
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                      | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsDragEnabled)
        item.setCheckState(Qt.CheckState.Checked if included else Qt.CheckState.Unchecked)
        item.setToolTip('Untick to leave this table out of the export. Drag it to change the order.')
        return item

    def _shown(self):
        return [(item.data(Qt.ItemDataRole.UserRole), item.text(),
                 item.checkState() == Qt.CheckState.Checked)
                for item in (self.list.item(row) for row in range(self.list.count()))]

    def _fit_height(self):
        # Every table shows without scrolling, up to VISIBLE_ROWS; a longer list scrolls.
        rows = min(max(self.list.count(), 1), self.VISIBLE_ROWS)
        estimate = self.fontMetrics().height() + 16
        polished = self.list.testAttribute(Qt.WidgetAttribute.WA_WState_Polished)
        row_height = self.list.sizeHintForRow(0) if polished and self.list.count() else estimate
        self.list.setFixedHeight(rows * max(row_height, 1) + 2 * self.list.frameWidth() + 2)

    def _item_changed(self, _item):
        if self._loading:
            return
        self._spread(_item)
        self._edited()

    def _spread(self, item):
        """A tick inside a selection of several is meant for all of them.

        Qt toggles only the box that was clicked, so the rest of the selection follows
        it here. The guard keeps the changes this makes from coming back round.
        """
        selected = self.list.selectedItems()
        if item not in selected or len(selected) < 2:
            return
        state = item.checkState()
        self._loading = True
        try:
            for other in selected:
                if other is not item and other.checkState() != state:
                    other.setCheckState(state)
        finally:
            self._loading = False

    def _rows_moved(self, *_args):
        if not self._loading:
            self._edited()

    def _edited(self):
        self._update_controls()
        self.changed.emit()

    def _update_controls(self):
        row, count = self.list.currentRow(), self.list.count()
        self.up_button.setEnabled(row > 0)
        self.down_button.setEnabled(0 <= row < count - 1)
        selected = self.list.selectedItems()
        self.tick_button.setEnabled(any(item.checkState() != Qt.CheckState.Checked for item in selected))
        self.untick_button.setEnabled(any(item.checkState() == Qt.CheckState.Checked for item in selected))
        tables = self.tables()
        self.reset_button.setEnabled(choice_from(tables, self._edit_order) is not None)
        self.status.setText(summary(tables, self._edit_order))
