"""Small, reusable widgets for the document workspace."""

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                             QStyle, QStyledItemDelegate, QStyleOptionButton, QStyleOptionViewItem,
                             QVBoxLayout)

TICK_ACCENT = QColor('#0284c7')
TICK_OUTLINE = QColor('#64748b')


def paint_tick_box(painter, area, checked, enabled=True):
    """Draw a themed tick box centred in ``area`` (QRectF): an outline, or filled and ticked."""
    side = min(area.width(), area.height(), 16.0)
    box = QRectF(0, 0, side, side)
    box.moveCenter(area.center())
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if not enabled:
        painter.setOpacity(0.45)
    painter.setPen(QPen(TICK_ACCENT if checked else TICK_OUTLINE, 1.2))
    painter.setBrush(TICK_ACCENT if checked else Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(box.adjusted(0.6, 0.6, -0.6, -0.6), 3, 3)
    if checked:
        pen = QPen(QColor('white'), max(1.6, side / 8))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        tick = QPainterPath()
        tick.moveTo(box.left() + side * 0.26, box.top() + side * 0.53)
        tick.lineTo(box.left() + side * 0.43, box.top() + side * 0.70)
        tick.lineTo(box.left() + side * 0.75, box.top() + side * 0.32)
        painter.drawPath(tick)
    painter.restore()


class DocumentHeader(QFrame):
    """Persistent document context, without imposing a minimum content width."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('card')
        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 12, 18, 12)
        context = QVBoxLayout()
        self.document_name = QLabel('No document open')
        self.document_name.setTextFormat(Qt.TextFormat.PlainText)
        self.document_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.document_name.setMinimumWidth(0)
        self.document_name.setStyleSheet('font-weight: 700;')
        self.document_state = QLabel()
        self.document_state.setTextFormat(Qt.TextFormat.PlainText)
        self.document_state.setObjectName('muted')
        self.document_state.setWordWrap(True)
        self.document_state.setMinimumWidth(0)
        context.addWidget(self.document_name)
        context.addWidget(self.document_state)
        layout.addLayout(context, 1)
        # The assistant works on every step (it also arranges pages and extracts), so its
        # toggle lives here rather than in one step's own controls.
        self.assistant_toggle = QPushButton('Assistant')
        self.assistant_toggle.setCheckable(True)
        self.assistant_toggle.setToolTip('Open the Assistant: a language model that works on this document '
                                         'through Summit itself.')
        layout.addWidget(self.assistant_toggle)
        self.next_action = QPushButton('Import a document')
        self.next_action.setProperty('primary', True)
        layout.addWidget(self.next_action)

    def update_context(self, name, details, action, tooltip=''):
        self.document_name.setText(name)
        self.document_name.setToolTip(tooltip or name)
        self.document_name.setAccessibleName(name)
        self.document_state.setText(details)
        self.next_action.setText(action)


class TickBoxDelegate(QStyledItemDelegate):
    """Item-view tick boxes that show in both themes.

    Fusion draws an item view's check box in the view's base colour, so under the dark
    style sheet an unticked box has no visible outline. This paints a themed box over the
    style's own; clicking it and Space still toggle the item as usual.
    """

    ACCENT = TICK_ACCENT
    OUTLINE = TICK_OUTLINE

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        view = QStyleOptionViewItem(option)
        self.initStyleOption(view, index)
        if not view.features & QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator:
            return
        style = view.widget.style() if view.widget is not None else QApplication.style()
        area = QRectF(style.subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, view, view.widget))
        paint_tick_box(painter, area, view.checkState == Qt.CheckState.Checked)


class TickBox(QCheckBox):
    """A check box that shows in both themes, drawn like TickBoxDelegate's boxes.

    Under the dark style sheet Fusion fills an unticked check box with the background
    colour and outlines it barely darker, so the box vanishes and the option reads as
    plain text. This paints the themed box over the style's own; clicking, Space and
    the label work as usual.
    """

    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        area = QRectF(self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self))
        painter = QPainter(self)
        paint_tick_box(painter, area, self.checkState() == Qt.CheckState.Checked, self.isEnabled())
        painter.end()
