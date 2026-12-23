"""Workflow step list that sizes itself to its rows and never scrolls."""
from PyQt6.QtCore import QEvent, QSize, Qt
from PyQt6.QtWidgets import QListWidget, QSizePolicy


class StepList(QListWidget):
    """Fixed-length navigation list.

    Its height comes from the actual row size hints whenever the font, style or
    items change, so a late font load or theme switch cannot leave a stale
    height that forces a scrollbar over the step numbers.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)

    def content_height(self):
        rows = sum(max(self.sizeHintForRow(i), self.visualItemRect(self.item(i)).height())
                   for i in range(self.count()))
        return rows + 2 * self.frameWidth() + 2

    def refit(self):
        height = self.content_height()
        if self.height() != height or self.minimumHeight() != height:
            self.setFixedHeight(height)
        self.verticalScrollBar().setValue(0)

    def sizeHint(self):
        hint = super().sizeHint()
        return QSize(hint.width(), self.content_height())

    def event(self, event):
        result = super().event(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange, QEvent.Type.Polish,
                            QEvent.Type.ApplicationFontChange, QEvent.Type.Show):
            self.refit()
        return result

    def rowsInserted(self, parent, start, end):
        super().rowsInserted(parent, start, end)
        self.refit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Rows can only grow after layout; never let them exceed the viewport.
        if self.content_height() > self.height():
            self.refit()
