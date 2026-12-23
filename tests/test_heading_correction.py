"""Shared geometry headings: exact provenance, explicit input, atomic undo."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from copy import deepcopy
import unittest
from unittest.mock import patch

from heading_correction import plan_heading_correction, apply_heading_correction


def bundle():
    # Deliberately non-display schema order; page 2 precedes page 1.
    ids = ['value', 'column_label_raw', 'row_label', 'record_id', 'column_label', 'row_label_raw']
    rows, sources = [], []
    for page, box in [(2, [10, 10, 20, 20]), (1, [10, 10, 20, 20]),
                      (1, [10, 10, 20, 20]), (1, [30, 10, 40, 20])]:
        rows.append(['3', '151', '4', 'id', '', '4'])
        origins = [None] * 6
        for c, field in [(2, 'row_label'), (4, 'column_label')]:
            origins[c] = dict(page=page, bbox=box[:], rule_id='grid.geometry.' + field,
                              raw_text='151', text='151', issues=['Unreadable label'])
        sources.append(origins)
    return dict(sheets={'Details': [ids] + rows, 'Summary': [['ID'], ['original manual correction']]},
                schemas={'Details': [{'id': i} for i in ids], 'Summary': [{'id': 'record_id'}]},
                sources={'Details': sources, 'Summary': [[dict(text='raw ID', corrected_by_user=True)]]},
                findings=[dict(id='other', message='Totals do not add up')])


class HeadingTests(unittest.TestCase):
    def test_reversed_pages_exact_box_and_semantic_axis_only(self):
        original = bundle()
        plan = plan_heading_correction(original, 'Details', 2, 4, '15')
        self.assertEqual(plan['page'], 1)
        self.assertEqual(plan['cells'], [('Details', 2, 4), ('Details', 3, 4)])
        result = apply_heading_correction(original, plan)
        self.assertEqual(result['changed_count'], 2)
        self.assertEqual(original, bundle())
        self.assertEqual([r[4] for r in result['bundle']['sheets']['Details'][1:]], ['', '15', '15', ''])
        self.assertEqual([r[2] for r in result['bundle']['sheets']['Details'][1:]], ['4'] * 4)
        self.assertEqual(result['bundle']['sheets']['Summary'], original['sheets']['Summary'])
        self.assertEqual(result['bundle']['findings'], original['findings'])

    def test_raw_and_evidence_preserved_with_audit(self):
        before = bundle()
        result = apply_heading_correction(before, plan_heading_correction(before, 'Details', 2, 4, '15'))
        for r in (2, 3):
            row = result['bundle']['sheets']['Details'][r]
            source = result['bundle']['sources']['Details'][r - 1][4]
            self.assertEqual(row[1], '151')
            self.assertEqual(row[5], '4')
            self.assertEqual(source['raw_text'], '151')
            self.assertEqual(source['text'], '151')
            self.assertEqual(source['normalized_value'], '15')
            self.assertTrue(source['corrected_by_user'])
            self.assertTrue(source['manual_normalizations'])
        self.assertEqual(result['before_bundle'], before)

    def test_width_and_prior_manual_correction_survive_snapshot(self):
        before = bundle()
        before['sheets']['Details'][1][4] = '8'
        before['sources']['Details'][0][4].update(normalized_value='8', corrected_by_user=True)
        plan = plan_heading_correction(before, 'Details', 2, 2, '6')
        result = apply_heading_correction(before, plan)
        self.assertEqual(plan['field'], 'row_label')
        self.assertEqual(result['bundle']['sheets']['Details'][2][2], '6')
        self.assertEqual(result['bundle']['sheets']['Details'][2][4], '')
        self.assertEqual(result['bundle']['sheets']['Details'][1][4], '8')
        self.assertEqual(result['before_bundle'], before)
        self.assertTrue(result['before_bundle']['sources']['Details'][0][4]['corrected_by_user'])

    def test_invalid_values_and_no_source(self):
        for value in ('', '0', '-1', '15ft', '1.5', ' 15', '١٥', '15\n'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                plan_heading_correction(bundle(), 'Details', 2, 4, value)
        for column in (0, 1, 3):
            with self.assertRaisesRegex(ValueError, 'Length or Width'):
                plan_heading_correction(bundle(), 'Details', 2, column, '15')
        before = bundle()
        before['sources']['Details'][1][4] = None
        with self.assertRaisesRegex(ValueError, 'geometry heading source'):
            plan_heading_correction(before, 'Details', 2, 4, '15')

    def test_pdf_identity_and_stale_preview(self):
        before = bundle()
        before['sources']['Details'][2][4]['pdf_path'] = 'other.pdf'
        plan = plan_heading_correction(before, 'Details', 2, 4, '15')
        self.assertEqual(plan['count'], 1)
        before['sheets']['Summary'][1][0] = 'new manual correction'
        with self.assertRaisesRegex(ValueError, 'changed after preview'):
            apply_heading_correction(before, plan)


class HeadingUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from gui import MainWindow
        self.window = MainWindow()
        self.window.source_pdf_path = '/tmp/heading-review.pdf'
        identity = patch('guidedreview.guidedocr.identity', return_value='heading-review-identity')
        identity.start()
        self.addCleanup(identity.stop)
        self.window._set_extraction(bundle(), active='Details')
        self.panel = self.window.guided_review
        self.panel.bind()
        self.panel.state['decisions'] = {'unrelated': 'resolved'}
        self.window.table.setCurrentCell(1, 4)

    def tearDown(self):
        self.window.unsaved_changes = False
        self.window.close()

    def correct(self, confirm=True):
        from PyQt6.QtWidgets import QMessageBox
        answer = QMessageBox.StandardButton.Yes if confirm else QMessageBox.StandardButton.No
        with patch('guidedreview.QInputDialog.getText', return_value=('15', True)), \
             patch('guidedreview.QMessageBox.question', return_value=answer) as question:
            self.panel.correct_shared_heading()
        return question

    def test_preview_default_no_and_cancel_does_not_change_bundle(self):
        before = deepcopy(self.window.extraction_bundle)
        question = self.correct(False)
        from PyQt6.QtWidgets import QMessageBox
        self.assertEqual(question.call_args.args[-1], QMessageBox.StandardButton.No)
        self.assertIn('2 linked cells', question.call_args.args[2])
        self.assertIn('Page 1', question.call_args.args[2])
        self.assertEqual(self.window.extraction_bundle, before)

    def test_undo_restores_entire_bundle_and_decisions(self):
        before = deepcopy(self.window.extraction_bundle)
        self.correct()
        self.assertEqual(self.window.extraction_bundle['sheets']['Details'][2][4], '15')
        self.assertTrue(self.window.unsaved_changes)
        self.assertEqual(self.panel.state['decisions'], {'unrelated': 'resolved'})
        self.panel.undo()
        self.assertEqual(self.window.extraction_bundle, before)
        self.assertEqual(self.panel.state['decisions'], {'unrelated': 'resolved'})
        self.assertIsNone(self.panel.acceptance)

    def test_undo_refuses_to_erase_later_manual_correction(self):
        self.correct()
        self.window.extraction_bundle['sheets']['Summary'][1][0] = 'later edit'
        with patch.object(self.panel, 'error') as error:
            self.panel.undo()
        self.assertTrue(error.called)
        self.assertEqual(self.window.extraction_bundle['sheets']['Summary'][1][0], 'later edit')

    def test_edit_heading_and_fill_linked_unreadable_cells(self):
        from PyQt6.QtWidgets import QMessageBox
        window = self.window
        window.navigation.setCurrentRow(2)
        table = window.table
        # Same printed heading, but already populated: never overwrite it.
        table.item(2, 4).setText('17')
        # Leave a separate unreadable cell linked to the exact same heading.
        self.window._sync_sheet()
        data = deepcopy(window.extraction_bundle)
        data['sheets']['Details'].append(data['sheets']['Details'][2][:])
        data['sheets']['Details'][-1][4] = ''
        data['sources']['Details'].append(deepcopy(data['sources']['Details'][1]))
        window._set_extraction(data, active='Details')
        table.setCurrentCell(1, 4)
        with patch.object(window, '_offer_linked_fill'):  # the automatic prompt is tested elsewhere
            table.item(1, 4).setText("15'")
            self.app.processEvents()
        self.assertFalse(window.fill_linked_button.isHidden())
        with patch.object(window, '_ask_linked_fill', return_value=None):
            window.fill_linked_button.click()
        self.assertEqual(window.rows[2][4], "15'")
        self.assertEqual(window.rows[-1][4], '')
        with patch.object(window, '_ask_linked_fill', return_value='empty') as ask:
            window.fill_linked_button.click()
        value, page, empty, different, _ = ask.call_args.args
        self.assertEqual((value, page, len(empty), len(different)), ('15', 1, 1, 1))
        self.assertEqual([r[4] for r in window.rows[1:]], ['', '15', '17', '', '15'])
        self.assertEqual(window.extraction_bundle['sources']['Details'][-1][4]['raw_text'], '151')
        window.undo()
        self.assertEqual([r[4] for r in window.rows[1:]], ['', "15'", '17', '', ''])

    def test_id_cell_requires_explicit_label_selection(self):
        self.window.table.setCurrentCell(1, 3)
        with patch.object(self.panel, 'error') as error, patch('guidedreview.QInputDialog.getText') as prompt:
            self.panel.correct_shared_heading()
        self.assertIn('Length or Width', error.call_args.args[0])
        prompt.assert_not_called()


if __name__ == '__main__':
    unittest.main()
