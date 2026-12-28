import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtCore import QPoint, QPointF, QSize, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtPdfWidgets import QPdfView
from PyQt6.QtWidgets import (QApplication, QFileDialog, QMessageBox, QToolBar,
                             QToolButton)
from pdforganizer import PageOrganizer, _page_icon, _pdf


class OrganizerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.w = PageOrganizer()
        self.addCleanup(self.w.close)
        self.signals = []
        self.w.ready.connect(self.signals.append)
        self.a = self.make_pdf('A', 2)
        self.b = self.make_pdf('B', 1)
        self.assertTrue(self.w.start(self.a))

    def make_pdf(self, prefix, count):
        path = self.root / (prefix + '.pdf')
        with _pdf().open() as doc:
            for i in range(count):
                page = doc.new_page(width=200, height=300)
                page.insert_text((25, 50), f'{prefix}{i}')
                page.set_rotation(90)
            doc.save(str(path))
        return path

    def make_scan(self, prefix, labels):
        """A scan-like PDF; a ``None`` label leaves the page blank.

        Inked pages get a filled block as well as a label, so their coverage
        matches a real scanned form rather than two sparse glyphs.
        """
        path = self.root / (prefix + '.pdf')
        pdf = _pdf()
        with pdf.open() as doc:
            for label in labels:
                page = doc.new_page(width=200, height=300)
                if label:
                    page.insert_text((25, 50), label)
                    page.draw_rect(pdf.Rect(20, 60, 180, 200), fill=(0, 0, 0))
            doc.save(str(path))
        return path

    def plan(self):
        """The staged plan as (source stem, source page, added turn) triples."""
        return [(p.source.path.stem, p.index, p.turn) for p in self.w._plan]

    def test_clean_continue_and_undo(self):
        with patch.object(QMessageBox, 'question') as prompt:
            self.assertTrue(self.w.confirm_discard())
            # The preview is the staged document, so a turn must change the
            # page geometry Qt will actually render.
            self.w._restage()
            before = self.w.document.pagePointSize(0)
            self.w._rotate()
            self.w._restage()
            after = self.w.document.pagePointSize(0)
            self.assertAlmostEqual(before.width(), after.height(), places=3)
            self.assertAlmostEqual(before.height(), after.width(), places=3)
            self.w._undo()
            self.w._restage()
            self.assertEqual(self.w.document.pagePointSize(0), before)
            self.assertTrue(self.w.confirm_discard())
            prompt.assert_not_called()
        self.assertEqual(self.signals, [])
        self.w._continue()
        self.assertEqual(self.signals, [str(self.a)])

    def test_cancel_and_invalid_inputs_preserve_dirty_draft(self):
        self.w._rotate()
        draft = self.w._plan
        with patch.object(QMessageBox, 'warning'), patch.object(
                QMessageBox, 'question', return_value=QMessageBox.StandardButton.Cancel) as prompt:
            self.assertFalse(self.w.start(self.root / 'missing.pdf'))
            prompt.assert_not_called()
            self.assertFalse(self.w.start(self.b))
            prompt.assert_called_once()
            for paths in ([], [str(self.b), str(self.root / 'missing.pdf')]):
                with patch.object(QFileDialog, 'getOpenFileNames', return_value=(paths, '')):
                    self.w._add(True)
            with patch.object(QFileDialog, 'getSaveFileName', return_value=('', '')):
                self.assertFalse(self.w._save())
        self.assertEqual(self.signals, [])
        self.assertEqual(self.w._plan, draft)
        self.w._undo()
        self.assertTrue(self.w.confirm_discard())

    def test_clear_drops_the_staged_pdf(self):
        self.w._rotate()
        self.w._restage()
        self.w.clear()
        self.w._restage()
        self.assertEqual(self.w.staged_path(), '')
        self.assertEqual(self.w.pages.count(), 0)
        self.assertEqual(self.w.document.pageCount(), 0)
        self.assertFalse(self.w.has_unsaved_edits())
        self.assertFalse(self.w._history)

    def test_continue_never_demands_a_save_location(self):
        self.w.select(0)
        self.w._remove()            # the reported case: drop the first page
        self.assertNotEqual(self.w._plan, self.w._saved)

        # A save dialog here would be a dead end: fail the test rather than
        # block on it if continuing ever asks for a filename again.
        with patch.object(QFileDialog, 'getSaveFileName',
                          side_effect=AssertionError('continue must not ask where to save')):
            self.w._continue()
        self.assertEqual(len(self.signals), 1)

        handed = Path(self.signals[0])
        self.assertTrue(handed.is_file())
        with _pdf().open(str(handed)) as doc:
            self.assertEqual([p.get_text().strip() for p in doc], ['A1'])
        # Nothing was written next to the input; the copy is Summit's own.
        self.assertEqual({p.name for p in self.root.iterdir()}, {'A.pdf', 'B.pdf'})
        # The edits are still unsaved, so closing still offers to keep them.
        self.assertNotEqual(self.w._plan, self.w._saved)

        # Continuing again with the same plan reuses the copy already written.
        self.w._continue()
        self.assertEqual(self.signals, [str(handed), str(handed)])
        self.w._rotate(90)
        self.w._continue()
        self.assertNotEqual(self.signals[-1], str(handed))
        # The superseded copy survives: the Edit step may still have it open.
        self.assertTrue(handed.is_file())

    def test_continue_after_an_explicit_save_uses_the_saved_file(self):
        self.w.select(0)
        self.w._rotate(90)
        target = self.root / 'kept.pdf'
        with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(target), '')):
            self.assertTrue(self.w._save())
        self.w._continue()
        # No throwaway copy when the user already chose a home for it.
        self.assertEqual(self.signals, [str(target)])

    def test_multi_insert_append_move_remove_and_save(self):
        c = self.make_pdf('C', 1)
        self.w.select(1)
        with patch.object(QFileDialog, 'getOpenFileNames', return_value=([str(self.b), str(c)], '')):
            self.w._add(True)   # A0 [B0 C0] A1
            self.w._add(False)  # A0 B0 C0 A1 [B0 C0]
        # Both appended pages stay selected, so they move and rotate as a block.
        self.w._move(-1)        # A0 B0 C0 [B0 C0] A1
        self.w._rotate()
        self.w.select(1)
        self.w._remove()
        target = self.root / 'copy.pdf'
        with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(target), '')):
            self.assertTrue(self.w._save())
        self.assertEqual(self.signals, [])
        self.assertTrue(self.w.confirm_discard())
        self.w._continue()
        self.assertEqual(self.signals, [str(target)])
        with _pdf().open(str(target)) as doc:
            self.assertEqual([(p.get_text().strip(), p.rotation) for p in doc],
                             [('A0', 90), ('C0', 90), ('B0', 180), ('C0', 180), ('A1', 90)])

    def test_rotation_directions_apply_to_the_whole_selection(self):
        self.w.select(0, 1)
        self.w._rotate(-90)
        self.assertEqual([p.turn for p in self.w._plan], [270, 270])
        self.w._rotate(180)
        self.assertEqual([p.turn for p in self.w._plan], [90, 90])
        self.w.select(1)
        self.w._rotate(90)
        self.assertEqual([p.turn for p in self.w._plan], [90, 180])
        self.w._undo()
        self.assertEqual([p.turn for p in self.w._plan], [90, 90])

    def test_reverse_falls_back_to_the_whole_document(self):
        c = self.make_pdf('C', 1)
        self.w.select(1)
        with patch.object(QFileDialog, 'getOpenFileNames', return_value=([str(self.b), str(c)], '')):
            self.w._add(True)  # A0 B0 C0 A1
        self.w.select(1, 2)
        self.w._reverse()
        self.assertEqual(self.plan(), [('A', 0, 0), ('C', 0, 0), ('B', 0, 0), ('A', 1, 0)])
        # A single pick is not a range, so reverse takes the whole document.
        self.w.select(0)
        self.w._reverse()
        self.assertEqual(self.plan(), [('A', 1, 0), ('B', 0, 0), ('C', 0, 0), ('A', 0, 0)])
        self.w._undo()
        self.assertEqual(self.plan(), [('A', 0, 0), ('C', 0, 0), ('B', 0, 0), ('A', 1, 0)])

    def test_interleave_rebuilds_a_two_pass_duplex_scan(self):
        fronts = self.make_scan('fronts', ['F0', 'F1'])
        backs = self.make_scan('backs', ['B1', 'B0'])  # second pass, stack flipped
        self.assertTrue(self.w.start(fronts))
        with patch.object(QFileDialog, 'getOpenFileNames', return_value=([str(backs)], '')):
            self.w._add(False)
        # The back pass came out reversed: flip it, then zip the halves.
        self.w.select(2, 3)
        self.w._reverse()
        self.w._interleave()
        target = self.root / 'duplex.pdf'
        with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(target), '')):
            self.assertTrue(self.w._save())
        with _pdf().open(str(target)) as doc:
            self.assertEqual([p.get_text().strip() for p in doc], ['F0', 'B0', 'F1', 'B1'])

    def test_interleave_refuses_an_odd_page_count(self):
        with patch.object(QFileDialog, 'getOpenFileNames', return_value=([str(self.b)], '')):
            self.w._add(False)  # A0 A1 B0
        before = self.w._plan
        with patch.object(QMessageBox, 'warning') as warn:
            self.w._interleave()
        warn.assert_called_once()
        self.assertEqual(self.w._plan, before)

    def test_duplicate_and_multi_remove(self):
        self.w.select(0, 1)
        self.w._duplicate()
        self.assertEqual(self.plan(), [('A', 0, 0), ('A', 1, 0), ('A', 0, 0), ('A', 1, 0)])
        self.w._remove()  # the copies stay selected
        self.assertEqual(self.plan(), [('A', 0, 0), ('A', 1, 0)])
        self.w.select(0, 1)
        self.w._remove()  # never empty the plan
        self.assertEqual(self.plan(), [('A', 0, 0), ('A', 1, 0)])

    def test_drop_blank_pages_is_offered_not_imposed(self):
        scan = self.make_scan('duplex', ['P0', None, 'P1', None])
        self.assertTrue(self.w.start(scan))
        choice = QMessageBox.StandardButton
        with patch.object(QMessageBox, 'question', return_value=choice.Cancel) as prompt:
            self.w._drop_blank()
        prompt.assert_called_once()
        self.assertEqual(len(self.w._plan), 4)
        with patch.object(QMessageBox, 'question', return_value=choice.Yes):
            self.w._drop_blank()
        self.assertEqual(self.plan(), [('duplex', 0, 0), ('duplex', 2, 0)])
        with patch.object(QMessageBox, 'information') as told, \
                patch.object(QMessageBox, 'question') as prompt:
            self.w._drop_blank()
        told.assert_called_once()
        prompt.assert_not_called()
        self.w._undo()
        self.assertEqual(len(self.w._plan), 4)

    def test_drop_blank_pages_keeps_an_all_blank_scan(self):
        scan = self.make_scan('empty', [None, None])
        self.assertTrue(self.w.start(scan))
        with patch.object(QMessageBox, 'warning') as warn, \
                patch.object(QMessageBox, 'question') as prompt:
            self.w._drop_blank()
        warn.assert_called_once()
        prompt.assert_not_called()
        self.assertEqual(len(self.w._plan), 2)

    def test_toolbar_exposes_every_action_with_a_distinct_icon(self):
        bar = self.w.findChild(QToolBar, 'organizerToolbar')
        self.assertIsNotNone(bar)
        self.assertIs(bar, self.w.toolbar)
        # The bar sits above the page list, as the Edit step's bar does.
        layout = self.w.layout()
        self.assertEqual(layout.indexOf(bar), 0)
        self.assertEqual(bar.iconSize(), QSize(18, 18))

        keys = list(self.w.actions_by_key)
        self.assertEqual(set(keys), {'append', 'insert', 'duplicate', 'remove', 'blank',
                                     'up', 'down', 'reverse', 'interleave', 'rotate_left',
                                     'rotate_right', 'flip', 'undo', 'fit', 'zoom_out',
                                     'zoom_in', 'save', 'continue'})
        glyphs = {}
        for key in keys:
            action = self.w.actions_by_key[key]
            self.assertFalse(action.icon().isNull(), key)
            self.assertTrue(action.toolTip(), key)
            image = action.icon().pixmap(QSize(18, 18)).toImage()
            drawn = frozenset((x, y) for y in range(18) for x in range(18)
                              if image.pixelColor(x, y).alpha() > 40)
            self.assertGreater(len(drawn), 12, f'{key} icon is blank')
            self.assertNotIn(drawn, glyphs, f'{key} duplicates {glyphs.get(drawn)}')
            glyphs[drawn] = key

        # Groups are separated, and the commit actions stay labelled.
        self.assertGreaterEqual(sum(1 for a in bar.actions() if a.isSeparator()), 4)
        for key in ('save', 'continue'):
            button = bar.widgetForAction(self.w.actions_by_key[key])
            self.assertEqual(button.toolButtonStyle(),
                             Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        icon_only = bar.widgetForAction(self.w.actions_by_key['remove'])
        self.assertEqual(icon_only.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonIconOnly)

    def test_toolbar_shortcuts_stay_inside_the_step(self):
        # Ctrl+Z also belongs to the spreadsheet; scoping keeps them from
        # fighting for it in the same window.
        shortcuts = {key: action.shortcut().toString()
                     for key, action in self.w.actions_by_key.items()}
        self.assertEqual(shortcuts['undo'], 'Ctrl+Z')
        self.assertEqual(shortcuts['remove'], 'Del')
        for key, action in self.w.actions_by_key.items():
            if action.shortcut().isEmpty():
                continue
            self.assertEqual(action.shortcutContext(),
                             Qt.ShortcutContext.WidgetWithChildrenShortcut, key)
        # Ctrl+S is "Save project" app-wide; the organizer must not shadow it
        # with "save a new PDF" just because focus happens to sit in step 2.
        self.assertNotIn('Ctrl+S', set(shortcuts.values()))
        self.assertTrue(self.w.actions_by_key['save'].shortcut().isEmpty())

    def test_toolbar_icons_follow_the_theme(self):
        def tint(dark):
            self.w.refresh_icons(dark)
            image = self.w.actions_by_key['remove'].icon().pixmap(QSize(18, 18)).toImage()
            return {image.pixelColor(x, y).name()
                    for y in range(18) for x in range(18)
                    if image.pixelColor(x, y).alpha() > 200}
        self.assertTrue(tint(True))
        self.assertNotEqual(tint(True), tint(False))
        self.assertNotEqual(_page_icon('remove', '#e5e7eb').pixmap(QSize(18, 18)).toImage(),
                            _page_icon('remove', '#334155').pixmap(QSize(18, 18)).toImage())

    def test_toolbar_disables_what_cannot_apply(self):
        def enabled(key):
            return self.w.actions_by_key[key].isEnabled()

        self.w.select(0)                      # A0 A1, first row
        self.assertFalse(enabled('up'))
        self.assertTrue(enabled('down'))
        self.assertFalse(enabled('undo'))     # nothing staged yet
        self.w.select(1)
        self.assertTrue(enabled('up'))
        self.assertFalse(enabled('down'))
        self.w.select(0, 1)
        self.assertFalse(enabled('remove'))   # the plan may never be emptied
        self.w._rotate(90)
        self.assertTrue(enabled('undo'))
        self.assertTrue(enabled('interleave'))  # two pages: an even count
        with patch.object(QFileDialog, 'getOpenFileNames', return_value=([str(self.b)], '')):
            self.w._add(False)
        self.assertFalse(enabled('interleave'))  # three pages cannot be halved

    def test_toolbar_never_pins_the_pane_open(self):
        # gui.py keeps the PDF splitter free to shrink; the bar must collapse
        # rather than impose its full width as a minimum.
        self.assertLess(self.w.toolbar.minimumSizeHint().width(), 120)
        self.assertGreater(self.w.toolbar.sizeHint().width(),
                           self.w.toolbar.minimumSizeHint().width())

    def test_toolbar_buttons_are_named_for_assistive_tools(self):
        bar = self.w.toolbar
        for key, action in self.w.actions_by_key.items():
            button = bar.widgetForAction(action)
            self.assertIsInstance(button, QToolButton)
            self.assertEqual(button.accessibleName(), action.text(), key)
            self.assertTrue(button.accessibleDescription(), key)

    def shown(self):
        """A laid-out widget, so the view has a viewport and scroll ranges."""
        self.w.resize(1000, 640)
        self.w.show()
        self.w._restage()
        self.app.processEvents()
        return self.w.view

    def wheel(self, view, dy, ctrl, pos=QPointF(300, 200)):
        event = QWheelEvent(
            pos, view.mapToGlobal(pos.toPoint()).toPointF(), QPoint(0, 0), QPoint(0, dy),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier if ctrl else Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False)
        self.app.sendEvent(view.viewport(), event)
        self.app.processEvents()

    def test_preview_stages_the_plan_and_follows_the_selection(self):
        c = self.make_pdf('C', 1)
        with patch.object(QFileDialog, 'getOpenFileNames', return_value=([str(self.b), str(c)], '')):
            self.w._add(False)              # A0 A1 B0 C0
        self.w._restage()
        # The preview is the plan, so page count and order track it exactly.
        self.assertEqual(self.w.document.pageCount(), 4)
        self.w.select(2)
        self.assertEqual(self.w.view.pageNavigator().currentPage(), 2)
        self.assertIn('Page 3 of 4', self.w.status.text())
        self.w.select(0)
        self.assertEqual(self.w.view.pageNavigator().currentPage(), 0)
        self.w._remove()
        self.w._restage()
        self.assertEqual(self.w.document.pageCount(), 3)
        self.assertIn('Page 1 of 3', self.w.status.text())

    def test_preview_shows_what_will_be_saved(self):
        self.w.select(0)
        self.w._rotate(90)
        self.w._restage()
        staged = [self.w.document.pagePointSize(i)
                  for i in range(self.w.document.pageCount())]
        target = self.root / 'out.pdf'
        with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(target), '')):
            self.assertTrue(self.w._save())
        with _pdf().open(str(target)) as doc:
            saved = [(p.rect.width, p.rect.height) for p in doc]
        self.assertEqual(len(saved), len(staged))
        for (width, height), size in zip(saved, staged):
            self.assertAlmostEqual(width, size.width(), places=2)
            self.assertAlmostEqual(height, size.height(), places=2)

    def test_selecting_pages_never_rewrites_the_document(self):
        self.w._restage()
        writes = self.w._stage_seq
        for rows in ((1,), (0,), (0, 1), (1,)):
            self.w.select(*rows)
        # Selection is not an edit; restaging a long scan on every click
        # would stall the step.
        self.assertEqual(self.w._stage_seq, writes)
        self.w._rotate(90)
        self.w._restage()
        self.assertEqual(self.w._stage_seq, writes + 1)

    def test_ctrl_wheel_zooms_and_a_plain_wheel_still_scrolls(self):
        view = self.shown()
        view.fit_width()
        self.app.processEvents()
        before = view.zoomFactor()
        self.wheel(view, 120, ctrl=True)
        self.assertGreater(view.zoomFactor(), before)
        self.assertEqual(view.zoomMode(), QPdfView.ZoomMode.Custom)
        self.wheel(view, -120, ctrl=True)
        self.assertAlmostEqual(view.zoomFactor(), before, places=5)

        # A pane that zoomed on a bare wheel could not be read.
        view.zoom_by(3.0)
        self.app.processEvents()
        held = view.zoomFactor()
        bar = view.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        start = bar.value()
        self.wheel(view, -480, ctrl=False)
        self.assertAlmostEqual(view.zoomFactor(), held, places=6)
        self.assertNotEqual(bar.value(), start)

    def test_zoom_is_clamped_at_both_ends(self):
        view = self.shown()
        for _ in range(40):
            view.zoom_by(1.2)
        self.assertAlmostEqual(view.zoomFactor(), view.ZOOM_MAX, places=6)
        for _ in range(60):
            view.zoom_by(1 / 1.2)
        self.assertAlmostEqual(view.zoomFactor(), view.ZOOM_MIN, places=6)
        # An empty plan has nothing to scale; zooming must not divide by zero.
        self.w._plan = ()
        self.w._restage()
        self.assertEqual(self.w.document.pageCount(), 0)
        view.zoom_in()
        view.zoom_out()

    def test_zoom_keeps_the_point_under_the_cursor(self):
        view = self.shown()
        view.zoom_by(2.0)
        self.app.processEvents()
        bar = view.horizontalScrollBar()
        if not bar.maximum():
            self.skipTest('no horizontal range to anchor against')
        anchor = QPointF(260, 180)
        document_x = bar.value() + anchor.x()
        view.zoom_by(1.5, anchor)
        self.app.processEvents()
        self.assertAlmostEqual(bar.value(), document_x * 1.5 - anchor.x(), delta=2)

    def test_zoom_actions_are_offered_and_scoped(self):
        keys = {key: self.w.actions_by_key[key].shortcut().toString()
                for key in ('fit', 'zoom_in', 'zoom_out')}
        self.assertEqual(keys['fit'], 'Ctrl+0')
        self.assertTrue(keys['zoom_in'])
        self.assertTrue(keys['zoom_out'])
        for key in keys:
            self.assertEqual(self.w.actions_by_key[key].shortcutContext(),
                             Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.w.actions_by_key['fit'].trigger()
        self.assertEqual(self.w.view.zoomMode(), QPdfView.ZoomMode.FitToWidth)
        self.w.actions_by_key['zoom_in'].trigger()
        self.assertEqual(self.w.view.zoomMode(), QPdfView.ZoomMode.Custom)

    def test_closing_releases_the_staged_file(self):
        self.w._restage()
        stage = Path(self.w._stage.name)
        self.assertTrue(list(stage.glob('stage-*.pdf')))
        self.w.close()
        self.assertEqual(self.w.document.pageCount(), 0)
        self.assertFalse(stage.exists())

    def test_staged_state_is_reportable_and_announced(self):
        # The workspace header has no document of its own until extraction, so
        # it asks the organizer what is staged.
        seen = []
        self.w.changed.connect(lambda: seen.append(self.w.staged_summary()))
        self.assertEqual(Path(self.w.staged_path()).name, 'A.pdf')
        self.assertEqual(self.w.staged_summary(), '2 pages staged')
        self.w.select(0)
        self.w._rotate(90)
        self.assertEqual(self.w.staged_summary(), '2 pages staged · unsaved page edits')
        with patch.object(QFileDialog, 'getOpenFileNames', return_value=([str(self.b)], '')):
            self.w._add(False)
        self.assertEqual(self.w.staged_summary(),
                         '3 pages staged from 2 PDFs · unsaved page edits')
        self.assertTrue(seen, 'page edits must announce themselves')

        target = self.root / 'copy.pdf'
        with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(target), '')):
            self.assertTrue(self.w._save())
        # Saving clears the dirty note and retargets the header name.
        self.assertEqual(self.w.staged_summary(), '3 pages staged from 2 PDFs')
        self.assertEqual(Path(self.w.staged_path()).name, 'copy.pdf')

    def test_nothing_is_staged_before_a_pdf_arrives(self):
        empty = PageOrganizer()
        self.addCleanup(empty.close)
        self.assertEqual(empty.staged_path(), '')
        self.assertEqual(empty.staged_summary(), '')

    def test_rows_name_the_source_only_when_pdfs_are_spliced(self):
        rows = [self.w.pages.item(i).text() for i in range(self.w.pages.count())]
        self.assertEqual(rows, ['1. Page 1', '2. Page 2'])
        # The file name is still available, just not repeated on every row.
        self.assertEqual(self.w.pages.item(0).toolTip(), 'A.pdf — page 1')
        with patch.object(QFileDialog, 'getOpenFileNames', return_value=([str(self.b)], '')):
            self.w._add(False)
        rows = [self.w.pages.item(i).text() for i in range(self.w.pages.count())]
        self.assertEqual(rows, ['1. Page 1 · A.pdf', '2. Page 2 · A.pdf', '3. Page 1 · B.pdf'])
        self.w.select(2)
        self.w._rotate(-90)
        # One press of "Rotate left" must read as -90, not +270.
        self.assertIn('(-90°)', self.w.pages.item(2).text())
        self.w._rotate(-90)
        self.assertIn('(+180°)', self.w.pages.item(2).text())

    def test_source_alias_and_publish_failure(self):
        self.w._rotate()
        alias = self.root / 'alias.pdf'
        os.link(self.a, alias)
        original = self.a.read_bytes()
        with patch.object(QMessageBox, 'warning'):
            for name in (self.a, alias):
                with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(name), '')):
                    self.assertFalse(self.w._save())
                self.assertEqual(name.read_bytes(), original)
            files = set(self.root.iterdir())
            target = self.root / 'new.pdf'
            # A failed publish must leave no debris and no saved state.
            with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(target), '')), \
                    patch('pdforganizer.os.link', side_effect=OSError('publish failed')):
                self.assertFalse(self.w._save())
            self.assertEqual(set(self.root.iterdir()), files)
            self.assertEqual(self.signals, [])
            self.assertNotEqual(self.w._plan, self.w._saved)
