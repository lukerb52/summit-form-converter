"""Motion and marks for the Assistant chat, in the manner of a terminal agent (xibe).

Every line of the conversation has a mark in a gutter on its left: a chevron for the
person, a dot for the model (it pulses while the words arrive), a spinner while a tool
runs that turns into a tick, a cross or a diamond (proposed). The marks are painted,
not typed, so they look the same in every font. ``Shimmer`` is the "Working…" line,
``fade_in`` brings a new line in, and ``Follow`` keeps the transcript at its end while
the person is there and lets go when they scroll up.

Motion is off when ``SUMMIT_REDUCE_MOTION=1`` or under automation (nobody watches).
"""
from __future__ import annotations

import math
import os
import time

from PyQt6.QtCore import (QAbstractAnimation, QEasingCurve, QObject, QPointF, QPropertyAnimation, QRectF,
                          QSequentialAnimationGroup, QSize, Qt, QTimer)
from PyQt6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPalette, QPen, QPolygonF
from PyQt6.QtWidgets import QGraphicsOpacityEffect, QSizePolicy, QWidget

import prompter

FRAME_MS = 40   # 25 frames a second: smooth, and cheap enough for a few at once

COLORS = {
    True: {'accent': '#38bdf8', 'ok': '#34d399', 'bad': '#f87171', 'warn': '#fbbf24',
           'muted': '#64748b', 'text': '#e5e7eb', 'user': '#7dd3fc'},
    False: {'accent': '#0284c7', 'ok': '#059669', 'bad': '#dc2626', 'warn': '#d97706',
            'muted': '#94a3b8', 'text': '#172033', 'user': '#0369a1'},
}


def enabled():
    """Whether anything should move."""
    if os.environ.get('SUMMIT_REDUCE_MOTION', '').strip() not in ('', '0'):
        return False
    return prompter.active() is None


def dark(widget):
    """The window's theme: Summit's own setting when there is one, else the palette."""
    # QWidget.window itself: the Assistant panel keeps its MainWindow in ``self.window``.
    holder = QWidget.window(widget) if widget is not None else None
    while holder is not None:
        if hasattr(holder, 'dark_mode'):
            return bool(holder.dark_mode)
        holder = holder.parentWidget()
    return widget.palette().color(QPalette.ColorRole.Window).lightness() < 128


def color(widget, role):
    return QColor(COLORS[dark(widget)].get(role, COLORS[dark(widget)]['muted']))


class _Moving(QWidget):
    """A painted widget that redraws on a timer while it moves, and only then."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self.update)
        self._moving = False

    def moving(self):
        return self._moving

    def _move(self, on):
        self._moving = bool(on) and enabled()
        if self._moving and self.isVisible():
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if self._moving:
            self._timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()


class Glyph(_Moving):
    """The mark in the gutter. Shapes: dot, pulse, prompt, spin, check, cross, diamond, ring."""

    MOVING = ('spin', 'pulse')

    def __init__(self, shape='dot', role='muted', parent=None):
        super().__init__(parent)
        self.setObjectName('chatGlyph')
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.shape, self.role = shape, role
        self.set(shape, role)

    def sizeHint(self):
        return QSize(16, max(16, self.fontMetrics().height()))

    def set(self, shape, role=None):
        self.shape = shape
        if role is not None:
            self.role = role
        self._move(shape in self.MOVING)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        tint = color(self, self.role)
        x, y = self.width() / 2, self.height() / 2
        pen = QPen(tint, 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        now = time.monotonic()
        if self.shape in ('dot', 'pulse'):
            if self.shape == 'pulse' and self._moving:
                tint.setAlphaF(0.35 + 0.65 * (0.5 + 0.5 * math.sin(now * 2 * math.pi / 1.1)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            painter.drawEllipse(QPointF(x, y), 3.6, 3.6)
        elif self.shape == 'ring':
            painter.setPen(QPen(tint, 1.4))
            painter.drawEllipse(QPointF(x, y), 3.2, 3.2)
        elif self.shape == 'prompt':
            painter.setPen(pen)
            painter.drawPolyline(QPolygonF([QPointF(x - 2.5, y - 4.5), QPointF(x + 2.2, y), QPointF(x - 2.5, y + 4.5)]))
        elif self.shape == 'spin':
            faint = QColor(tint)
            faint.setAlphaF(0.22)
            box = QRectF(x - 5, y - 5, 10, 10)
            painter.setPen(QPen(faint, 1.8))
            painter.drawEllipse(box)
            painter.setPen(pen)
            turn = (now % 0.9) / 0.9 if self._moving else 0.0
            painter.drawArc(box, int(-turn * 360 * 16), 100 * 16)
        elif self.shape == 'check':
            painter.setPen(pen)
            painter.drawPolyline(QPolygonF([QPointF(x - 4, y), QPointF(x - 1.2, y + 3), QPointF(x + 4, y - 3.5)]))
        elif self.shape == 'cross':
            painter.setPen(pen)
            painter.drawLine(QPointF(x - 3.5, y - 3.5), QPointF(x + 3.5, y + 3.5))
            painter.drawLine(QPointF(x + 3.5, y - 3.5), QPointF(x - 3.5, y + 3.5))
        elif self.shape == 'diamond':
            painter.setPen(QPen(tint, 1.5))
            painter.drawPolygon(QPolygonF([QPointF(x, y - 4.5), QPointF(x + 4.5, y), QPointF(x, y + 4.5),
                                           QPointF(x - 4.5, y)]))
        painter.end()


class Shimmer(_Moving):
    """A line of text with a light that runs along it while something is working."""

    def __init__(self, text='', parent=None):
        super().__init__(parent)
        self.setObjectName('chatShimmer')
        self._text = text
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._move(True)

    def text(self):
        return self._text

    def setText(self, text):
        if text != self._text:
            self._text = text
            self.updateGeometry()
            self.update()

    def sizeHint(self):
        metrics = self.fontMetrics()
        return QSize(metrics.horizontalAdvance(self._text) + 6, metrics.height())

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        base, light = color(self, 'accent'), color(self, 'text')
        if self._moving:
            width = max(1.0, float(self.fontMetrics().horizontalAdvance(self._text)))
            run = (time.monotonic() % 1.8) / 1.8
            middle = -60 + run * (width + 120)
            gradient = QLinearGradient(middle - 45, 0, middle + 45, 0)
            gradient.setColorAt(0.0, base)
            gradient.setColorAt(0.5, light)
            gradient.setColorAt(1.0, base)
            painter.setPen(QPen(QBrush(gradient), 1))
        else:
            painter.setPen(base)
        painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), self._text)
        painter.end()


def fade_in(widget, duration=220, delay=0):
    """Bring ``widget`` in from transparent; the effect is taken off when it is done."""
    if not enabled():
        return None
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    fade = QPropertyAnimation(effect, b'opacity')
    fade.setDuration(duration)
    fade.setStartValue(0.0)
    fade.setEndValue(1.0)
    fade.setEasingCurve(QEasingCurve.Type.OutCubic)
    group = QSequentialAnimationGroup(widget)
    if delay:
        group.addPause(delay)
    group.addAnimation(fade)

    def done():
        try:
            if widget.graphicsEffect() is effect:
                widget.setGraphicsEffect(None)   # nothing left in the way of painting
        except RuntimeError:                     # the line went with a new chat
            pass
    group.finished.connect(done)
    group.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
    return group


class Follow(QObject):
    """Keep a scroll bar at its end while the person is there, gliding to each new end.

    Scrolling up lets go, as in a terminal; scrolling back to the end follows again.
    """

    SLACK = 24

    def __init__(self, bar, parent=None):
        super().__init__(parent)
        self.bar = bar
        self.stuck = True
        self.glide = QPropertyAnimation(bar, b'value', self)
        self.glide.setDuration(180)
        self.glide.setEasingCurve(QEasingCurve.Type.OutCubic)
        bar.rangeChanged.connect(self._range)
        bar.valueChanged.connect(self._moved)

    def _moved(self, value):
        if self.glide.state() != QAbstractAnimation.State.Running:
            self.stuck = value >= self.bar.maximum() - self.SLACK

    def _range(self, _low, _high):
        if self.stuck:
            self.to_end()

    def to_end(self, *, force=False):
        """Go to the end (``force``: even if the person had scrolled up)."""
        if force:
            self.stuck = True
        if not self.stuck:
            return
        self.glide.stop()
        if not enabled():
            self.bar.setValue(self.bar.maximum())
            return
        self.glide.setStartValue(self.bar.value())
        self.glide.setEndValue(self.bar.maximum())
        self.glide.start()
