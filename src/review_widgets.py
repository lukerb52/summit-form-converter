"""Uncertainty rendering that never substitutes display text into saved data."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QStyledItemDelegate

UNCERTAINTY_ROLE = int(Qt.ItemDataRole.UserRole) + 40


class UncertaintyDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        state = index.data(UNCERTAINTY_ROLE)
        if state == 'unreadable' and not option.text:
            option.text = 'Unreadable'
            option.font.setItalic(True)
        elif state == 'provisional' and option.text:
            option.text += ' (?)'
