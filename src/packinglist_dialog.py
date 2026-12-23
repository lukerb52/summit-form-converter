"""Choose which table columns a packing-list profile reads as bundle fields.

Any extraction can become a Summit packing list: a pack's sheet whose field IDs
name the bundle fields, a generic table whose headings do, or any table once the
user has said which column is which. Nothing here guesses a column by similarity;
suggestions come from field IDs and exact headings, and every choice is shown.
"""
from __future__ import annotations

from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QSpinBox,
                             QVBoxLayout)

from packinglist import (BUNDLE_FIELD_LABELS, BUNDLE_SOURCE_FIELDS, REQUIRED_BUNDLE_FIELDS,
                         find_heading_row, match_bundle_columns, reads_bundle_rows)

RAW_SHEET = 'Raw extraction'


def source_sheets(bundle):
    """Sheets a packing list can read: not its own output, and not the raw OCR words."""
    profile = bundle.get('profile') or {}
    skip = {profile.get('sheet'), profile.get('raw_sheet'), RAW_SHEET}
    return [name for name, rows in (bundle.get('sheets') or {}).items()
            if name not in skip and rows and len(rows[0])]


def _field_ids(bundle, sheet):
    rows = (bundle.get('sheets') or {}).get(sheet) or [[]]
    ids = [column.get('id') for column in (bundle.get('schemas') or {}).get(sheet) or []]
    return ids if len(ids) == len(rows[0]) and len(set(ids)) == len(ids) else []


def default_sheet(bundle, active=None):
    """The pack's own bundle sheet if it has one, else the sheet being edited."""
    sheets = source_sheets(bundle)
    primary = bundle.get('primary_sheet')
    if primary in sheets and reads_bundle_rows(_field_ids(bundle, primary)):
        return primary
    for candidate in (active, 'Data', primary):
        if candidate in sheets:
            return candidate
    return sheets[0] if sheets else None


def suggested_columns(bundle, sheet, header_row=0):
    """{field: column}: by field ID first, then by exact heading, one column per field."""
    ids = _field_ids(bundle, sheet) if header_row == 0 else []
    found = {field: ids.index(field) for field in BUNDLE_SOURCE_FIELDS if field in ids}
    by_heading, _ = match_bundle_columns(bundle['sheets'][sheet][header_row])
    for field, column in by_heading.items():
        if field not in found and column not in found.values():
            found[field] = column
    return found


def default_heading_row(bundle, sheet):
    """The table header, unless a later row is the first to name every required field."""
    if reads_bundle_rows(suggested_columns(bundle, sheet)):
        return 0
    return find_heading_row(bundle['sheets'][sheet]) or 0


def _column_name(index):
    name = ''
    while index >= 0:
        name = chr(index % 26 + 65) + name
        index = index // 26 - 1
    return name


class PackingListDialog(QDialog):
    """Pick a profile, the table to read and the column for each bundle field."""

    def __init__(self, bundle, profiles, active=None, parent=None):
        super().__init__(parent)
        self.bundle = bundle
        self.profiles = list(profiles)
        self.setWindowTitle('Make Summit packing list')
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        intro = QLabel(
            'Choose the table that lists one bundle per row, and the column that holds each '
            'field. Values are copied as they read; missing ones stay blank. Blank rows, '
            'repeated headings and Total/Subtotal rows are left out, because the packing '
            'list sums its own subtotals and total.')
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.profile_box = QComboBox()
        for profile in self.profiles:
            self.profile_box.addItem(f'{profile.name} ({profile.version})', profile)
        form.addRow('Profile', self.profile_box)
        form.setRowVisible(self.profile_box, len(self.profiles) > 1)
        self.sheet_box = QComboBox()
        for name in source_sheets(bundle):
            self.sheet_box.addItem(name, name)
        form.addRow('Read bundles from', self.sheet_box)
        self.heading_row = QSpinBox()
        self.heading_row.setSpecialValueText('The table header')
        self.heading_row.setToolTip('Row number in Edit of the row that holds the column headings, '
                                    'when titles come before them. Rows above it are not read.')
        form.addRow('Headings are in row', self.heading_row)
        self.field_boxes = {}
        for field in BUNDLE_SOURCE_FIELDS:
            box = QComboBox()
            box.currentIndexChanged.connect(self._update_state)
            self.field_boxes[field] = box
            label = BUNDLE_FIELD_LABELS[field] + (' *' if field in REQUIRED_BUNDLE_FIELDS else '')
            form.addRow(label, box)
        layout.addLayout(form)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setObjectName('muted')
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                        | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Make packing list')
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.sheet_box.currentIndexChanged.connect(self._sheet_changed)
        self.heading_row.valueChanged.connect(self._headings_changed)
        start = default_sheet(bundle, active)
        if start is not None:
            self.sheet_box.setCurrentIndex(max(0, self.sheet_box.findData(start)))
        self._sheet_changed()

    def _sheet_changed(self, *_):
        sheet = self.sheet_box.currentData()
        rows = self.bundle['sheets'][sheet] if sheet else []
        self.heading_row.blockSignals(True)
        self.heading_row.setRange(0, max(0, min(len(rows) - 2, 500)))
        self.heading_row.setValue(default_heading_row(self.bundle, sheet) if sheet else 0)
        self.heading_row.blockSignals(False)
        self._headings_changed()

    def _headings_changed(self, *_):
        sheet = self.sheet_box.currentData()
        header = self.heading_row.value()
        headings = self.bundle['sheets'][sheet][header] if sheet else []
        suggested = suggested_columns(self.bundle, sheet, header) if sheet else {}
        for field, box in self.field_boxes.items():
            box.blockSignals(True)
            box.clear()
            box.addItem('Not in this table', None)
            for index, heading in enumerate(headings):
                box.addItem(f'{_column_name(index)} · {heading}', index)
            box.setCurrentIndex(max(0, box.findData(suggested.get(field))) if field in suggested else 0)
            box.blockSignals(False)
        self._update_state()

    def columns(self):
        """{field: column index} for every field given a column."""
        return {field: box.currentData() for field, box in self.field_boxes.items()
                if box.currentData() is not None}

    def problem(self):
        """Why the choice cannot make a packing list yet, or '' when it can."""
        if self.sheet_box.currentData() is None:
            return 'There is no table to read bundles from.'
        chosen = self.columns()
        missing = [BUNDLE_FIELD_LABELS[field] for field in REQUIRED_BUNDLE_FIELDS if field not in chosen]
        if missing:
            return 'Choose a column for ' + ', '.join(missing) + '.'
        if len(set(chosen.values())) != len(chosen):
            return 'Each field needs its own column.'
        return ''

    def _update_state(self, *_):
        problem = self.problem()
        absent = [BUNDLE_FIELD_LABELS[field] for field in ('grade', 'treatment') if field not in self.columns()]
        self.status.setText(problem or ('Left blank on every row: ' + ', '.join(absent) + '.' if absent else ''))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not problem)

    def selection(self):
        """(profile, sheet, {field: column}, heading row) as chosen."""
        return (self.profile_box.currentData(), self.sheet_box.currentData(), self.columns(),
                self.heading_row.value())
