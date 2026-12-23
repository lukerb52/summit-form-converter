"""Source-region overlays and an unclipped, scrollable PDF detail preview."""
from PyQt6.QtCore import QPointF, QRectF, QSize, QSizeF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PyQt6.QtPdfWidgets import QPdfView
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget


class ZoomPdfView(QPdfView):
    """A QPdfView that zooms, so every PDF pane in the app behaves alike.

    Ctrl+wheel zooms about the pointer and a plain wheel still scrolls: a PDF
    pane that zoomed on a bare wheel could not be read. Zoom is clamped here
    rather than at each call site, so no caller can drive the view to a blank
    canvas at 0.0 or an unrenderable scale.
    """

    zoomChanged = pyqtSignal(float)
    ZOOM_MIN = 0.2
    ZOOM_MAX = 5.0
    ZOOM_STEP = 1.2

    def zoom_by(self, multiplier, anchor=None):
        """Scale by ``multiplier``, keeping ``anchor`` over the same spot."""
        # Deliberately not gated on a loaded document: the pane may be zoomed
        # before the document arrives, and the request must still stick. With
        # no document the scroll ranges are zero and the anchoring clamps to 0.
        old = self.zoomFactor() or 1.0
        new = max(self.ZOOM_MIN, min(self.ZOOM_MAX, old * multiplier))
        if anchor is None:
            anchor = QPointF(self.viewport().width() / 2, self.viewport().height() / 2)
        horizontal, vertical = self.horizontalScrollBar(), self.verticalScrollBar()
        # Offsets scale with the document; when a page is smaller than the
        # viewport the range is zero and these clamp to 0, which is correct.
        ratio = new / old
        x = (horizontal.value() + anchor.x()) * ratio - anchor.x()
        y = (vertical.value() + anchor.y()) * ratio - anchor.y()
        self.setZoomMode(QPdfView.ZoomMode.Custom)
        self.setZoomFactor(new)
        horizontal.setValue(round(x))
        vertical.setValue(round(y))
        self.zoomChanged.emit(new)
        return new

    def zoom_in(self):
        return self.zoom_by(self.ZOOM_STEP)

    def zoom_out(self):
        return self.zoom_by(1 / self.ZOOM_STEP)

    def fit_width(self):
        """Track the pane width; rescales whenever the pane is resized."""
        self.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        self.zoomChanged.emit(self.zoomFactor())

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y() or event.angleDelta().x()
            if delta:
                # A high-resolution trackpad reports many small deltas; scaling
                # by the fraction of a notch keeps the gesture smooth.
                self.zoom_by(self.ZOOM_STEP ** (delta / 120), event.position())
            event.accept()
            return
        super().wheelEvent(event)


class SourcePreview(QWidget):
    """The selected cell on the page, enlarged, with its own zoom.

    The crop is the reason a doubtful value can be checked without leaving Summit,
    so it zooms independently of the PDF above it: 2× to start, its own − / + buttons
    and Ctrl+wheel, and the scale is remembered. The window renders the crop again at
    the chosen scale (``zoomChanged``) rather than enlarging a small bitmap, so the
    digits stay sharp. The image scrolls instead of being clipped.
    """

    zoomChanged = pyqtSignal(float)
    ZOOM_CHOICES = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0)
    DEFAULT_ZOOM = 2.0

    def __init__(self, parent=None, zoom=None):
        super().__init__(parent)
        self._zoom = self._nearest(zoom if zoom else self.DEFAULT_ZOOM)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        controls = QHBoxLayout()
        self.caption = QLabel('Selected cell')
        self.caption.setObjectName('muted')
        self.caption.setMinimumWidth(0)
        controls.addWidget(self.caption, 1)
        self.zoom_out_button = self._zoom_button('−', 'Zoom the crop out (Ctrl+scroll over it)',
                                                 lambda: self.step_zoom(-1))
        controls.addWidget(self.zoom_out_button)
        self.zoom_label = QPushButton('')
        self.zoom_label.setFlat(True)
        self.zoom_label.setToolTip(f'The crop\'s own zoom. Click for {self.DEFAULT_ZOOM:g}×.')
        self.zoom_label.clicked.connect(lambda: self.set_zoom(self.DEFAULT_ZOOM))
        controls.addWidget(self.zoom_label)
        self.zoom_in_button = self._zoom_button('+', 'Zoom the crop in (Ctrl+scroll over it)',
                                                lambda: self.step_zoom(1))
        controls.addWidget(self.zoom_in_button)
        layout.addLayout(controls)
        self.view = QScrollArea()
        self.view.setWidgetResizable(True)
        self.view.setMinimumHeight(220)
        self.view.setToolTip('Exact source region (amber outline). Scroll to see the entire crop; '
                             'Ctrl+scroll to zoom.')
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setWidget(self.image)
        self.view.viewport().installEventFilter(self)
        layout.addWidget(self.view)
        self.setMaximumHeight(400)
        self._show_zoom()

    def _zoom_button(self, text, tip, slot):
        button = QPushButton(text)
        button.setToolTip(tip)
        button.setFixedWidth(30)
        button.clicked.connect(slot)
        return button

    # -- zoom ----------------------------------------------------------------------

    def _nearest(self, zoom):
        return min(self.ZOOM_CHOICES, key=lambda choice: abs(choice - float(zoom)))

    def zoom(self):
        return self._zoom

    def set_zoom(self, zoom):
        """Show the crop at ``zoom``; the window re-renders it at that scale."""
        chosen = self._nearest(zoom)
        if chosen != self._zoom:
            self._zoom = chosen
            self._show_zoom()
            self.zoomChanged.emit(chosen)
        return self._zoom

    def step_zoom(self, steps):
        index = self.ZOOM_CHOICES.index(self._zoom) + steps
        return self.set_zoom(self.ZOOM_CHOICES[max(0, min(len(self.ZOOM_CHOICES) - 1, index))])

    def _show_zoom(self):
        self.zoom_label.setText(f'{self._zoom:g}×')
        self.zoom_out_button.setEnabled(self._zoom > self.ZOOM_CHOICES[0])
        self.zoom_in_button.setEnabled(self._zoom < self.ZOOM_CHOICES[-1])

    def eventFilter(self, watched, event):
        if (watched is self.view.viewport() and event.type() == event.Type.Wheel
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.step_zoom(1 if event.angleDelta().y() > 0 else -1)
            event.accept()
            return True
        return super().eventFilter(watched, event)

    # -- the crop ------------------------------------------------------------------

    def setPixmap(self, pixmap):
        self.image.setPixmap(pixmap)
        self.image.setMinimumSize(pixmap.size())
        self.image.resize(pixmap.size())
        self.view.horizontalScrollBar().setValue(0)
        self.view.verticalScrollBar().setValue(0)

    def pixmap(self):
        return self.image.pixmap()

    def set_caption(self, text):
        self.caption.setText(text or 'Selected cell')
        self.caption.setToolTip(text or '')


class SourcePdfView(ZoomPdfView):
    """Draw a provenance box independently of text-search results.

    Qt exposes no page-to-viewport transform. This mirrors the layout in
    QPdfViewPrivate::calculateDocumentLayout / screenScaleTransform (Qt 6):
    screen DPI, zoom mode, rounded page sizes, horizontal centering, margins,
    inter-page spacing and both scroll offsets. No private Qt API is called.
    """
    regionDrawn = pyqtSignal(int, object)
    guideClicked = pyqtSignal(int, object, str)
    valueClicked = pyqtSignal(int, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.drawing = False
        self._drag = None
        self._click_start = None
        self.source_region = None
        self.guides = ([], [])
        self._points_scale = QGuiApplication.primaryScreen().logicalDotsPerInch() / 72.0

    def set_guides(self, rows, columns):
        self.guides = (list(rows), list(columns))
        self.viewport().update()

    def set_source_region(self, page, bbox):
        self.source_region = (page, tuple(bbox))
        self.viewport().update()

    def clear_source_region(self):
        self.source_region = None
        self.viewport().update()

    def source_rect(self):
        document = self.document()
        if not self.source_region or document is None:
            return QRectF()
        page, bbox = self.source_region
        if not 0 <= page < document.pageCount():
            return QRectF()
        single = self.pageMode() == QPdfView.PageMode.SinglePage
        current = self.pageNavigator().currentPage()
        if single and page != current:
            return QRectF()
        margins = self.documentMargins()
        viewport = self.viewport().size()
        sizes = {}
        scales = {}
        pages = [current] if single else range(document.pageCount())
        for number in pages:
            points = document.pagePointSize(number)
            if points.isEmpty():
                return QRectF()
            base = QSizeF(points * self._points_scale).toSize()
            mode = self.zoomMode()
            if mode == QPdfView.ZoomMode.Custom:
                scale = self.zoomFactor()
                size = QSizeF(points * self._points_scale * scale).toSize()
            elif mode == QPdfView.ZoomMode.FitToWidth:
                scale = (viewport.width() - margins.left() - margins.right()) / base.width()
                size = QSizeF(QSizeF(base) * scale).toSize()
            else:
                available = viewport + QSize(-margins.left() - margins.right(), -self.pageSpacing())
                size = base.scaled(available, Qt.AspectRatioMode.KeepAspectRatio)
                scale = size.width() / base.width()
            sizes[number] = size
            scales[number] = scale * self._points_scale
        document_width = max(size.width() for size in sizes.values()) + margins.left() + margins.right()
        x = (max(document_width, viewport.width()) - sizes[page].width()) // 2
        y = margins.top() + sum(sizes[p].height() + self.pageSpacing() for p in pages if p < page)
        x -= self.horizontalScrollBar().value()
        y -= self.verticalScrollBar().value()
        x0, top, x1, bottom = bbox
        scale = scales[page]
        return QRectF(QPointF(x + x0 * scale, y + top * scale),
                      QPointF(x + x1 * scale, y + bottom * scale))

    def page_hit(self, position):
        """Displayed PDF points; gaps and margins are never page coordinates."""
        document = self.document()
        if document is None:
            return None
        saved = self.source_region
        try:
            for page in range(document.pageCount()):
                size = document.pagePointSize(page)
                self.source_region = (page, (0, 0, size.width(), size.height()))
                rect = self.source_rect()
                if not rect.isEmpty() and rect.contains(position):
                    return page, QPointF((position.x() - rect.x()) * size.width() / rect.width(),
                                        (position.y() - rect.y()) * size.height() / rect.height())
        finally:
            self.source_region = saved
        return None

    def mousePressEvent(self, event):
        self._click_start = None
        modifiers = event.modifiers()
        if event.button() == Qt.MouseButton.LeftButton and modifiers & (
                Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier):
            hit = self.page_hit(event.position())
            if hit:
                axis = 'columns' if modifiers & Qt.KeyboardModifier.ControlModifier else 'rows'
                self.guideClicked.emit(hit[0], hit[1], axis)
                event.accept()
                return
        if self.drawing and event.button() == Qt.MouseButton.LeftButton:
            self._drag = self.page_hit(event.position())
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and not modifiers:
            self._click_start = QPointF(event.position())
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.drawing:
            hit = self.page_hit(event.position())
            if self._drag and hit and hit[0] == self._drag[0]:
                rect = QRectF(self._drag[1], hit[1]).normalized()
                self.set_source_region(hit[0], (rect.left(), rect.top(), rect.right(), rect.bottom()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.drawing:
            hit = self.page_hit(event.position())
            if self._drag and hit and hit[0] == self._drag[0]:
                rect = QRectF(self._drag[1], hit[1]).normalized()
                if rect.width() >= 2 and rect.height() >= 2:
                    self.regionDrawn.emit(hit[0], [rect.left(), rect.top(), rect.right(), rect.bottom()])
            self._drag = None
            self._click_start = None
            event.accept()
            return
        start, self._click_start = self._click_start, None
        super().mouseReleaseEvent(event)
        if (start is not None and event.button() == Qt.MouseButton.LeftButton and not event.modifiers()
                and (event.position() - start).manhattanLength() <= QGuiApplication.styleHints().startDragDistance()):
            hit = self.page_hit(event.position())
            if hit:
                self.valueClicked.emit(hit[0], hit[1])

    def paintEvent(self, event):
        super().paintEvent(event)
        rect = self.source_rect()
        if rect.isEmpty():
            return
        painter = QPainter(self.viewport())
        painter.setClipRect(event.rect())
        painter.setPen(QPen(QColor('#d88b00'), 2))
        painter.setBrush(QColor(255, 190, 40, 45))
        painter.drawRect(rect)
        page, bbox = self.source_region
        x0, y0, x1, y1 = bbox
        painter.setPen(QPen(QColor('#0087b8'), 2))
        for value in self.guides[0]:
            y = rect.top() + (value-y0) / (y1-y0) * rect.height()
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        for value in self.guides[1]:
            x = rect.left() + (value-x0) / (x1-x0) * rect.width()
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        painter.end()
