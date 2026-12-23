"""Editing a cell offers to update other cells read from the same spot on the PDF."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from copy import deepcopy
import unittest
from unittest.mock import patch

import linked_cells

HEADER_BOX = [50, 20, 150, 30]   # supplier printed once in the page header


def src(box, page=1, **extra):
    return dict(page=page, bbox=list(box), text='raw', raw_text='raw', **extra)


def bundle():
    """Two sheets; the supplier is printed once but repeated on every row and the summary."""
    tallies = [{'id': 'record_id', 'type': 'text'}, {'id': 'supplier', 'type': 'text', 'label': 'Supplier'},
               {'id': 'net', 'type': 'integer', 'label': 'Net'}, {'id': 'review', 'type': 'text'}]
    summary = [{'id': 'supplier', 'type': 'text'}, {'id': 'supplier_raw', 'type': 'text'}]
    cell = [10, 40, 20, 50]
    rows, sources = [], []
    for i, supplier in enumerate(['Acme', '', 'Acme Lumbr']):
        rows.append([f'R{i}', supplier, str(10 + i), ''])
        # ID, net and review notes share the row's grid-cell origin; supplier is the header.
        shared = src(cell)
        sources.append([shared, src(HEADER_BOX), src([10, 60 + i * 10, 20, 70 + i * 10]), shared])
    return dict(
        sheets={'Tallies': [['ID', 'Supplier', 'Net', 'Review'], *rows],
                'Summary': [['Supplier', 'Supplier OCR'], ['', 'Acrne']]},
        schemas={'Tallies': tallies, 'Summary': summary},
        sources={'Tallies': sources, 'Summary': [[src(HEADER_BOX), src(HEADER_BOX)]]})


class LinkRuleTests(unittest.TestCase):
    def test_same_field_and_spot_across_sheets(self):
        self.assertEqual(linked_cells.find_linked(bundle(), 'Tallies', 1, 1),
                         [('Tallies', 2, 1), ('Tallies', 3, 1), ('Summary', 1, 0)])

    def test_shared_origin_does_not_link_id_value_or_review(self):
        data = bundle()
        # Net shares its origin with the ID and Review columns of the same row.
        data['sources']['Tallies'][0][2] = data['sources']['Tallies'][0][0]
        self.assertEqual(linked_cells.find_linked(data, 'Tallies', 1, 2), [])
        self.assertEqual(linked_cells.find_linked(data, 'Tallies', 1, 0), [])  # record IDs never link
        self.assertEqual(linked_cells.find_linked(data, 'Tallies', 1, 3), [])  # review notes never link

    def test_raw_ocr_columns_are_never_targets(self):
        self.assertNotIn(('Summary', 1, 1), linked_cells.find_linked(bundle(), 'Tallies', 1, 1))
        self.assertFalse(linked_cells.linkable({'id': 'row_label_raw'}))

    def test_other_page_or_pdf_is_not_linked(self):
        data = bundle()
        data['sources']['Tallies'][1][1]['page'] = 2
        data['sources']['Tallies'][2][1]['pdf_path'] = 'other.pdf'
        self.assertEqual(linked_cells.find_linked(data, 'Tallies', 1, 1), [('Summary', 1, 0)])

    def test_headings_and_subtotals_never_link(self):
        # A packing list's group heading and subtotal carry the first bundle's PDF spot.
        data = bundle()
        data['sheet_row_styles'] = {'Tallies': ['group', 'data', 'subtotal']}
        self.assertEqual(linked_cells.find_linked(data, 'Tallies', 2, 1), [('Summary', 1, 0)])
        self.assertEqual(linked_cells.find_linked(data, 'Tallies', 1, 1), [])
        self.assertEqual(linked_cells.find_linked(data, 'Tallies', 3, 1), [])

    def test_values_are_checked_by_field_type(self):
        self.assertEqual(linked_cells.normalize(' Acme ', {'id': 'supplier', 'type': 'text'}), 'Acme')
        self.assertEqual(linked_cells.normalize('007', {'id': 'net', 'type': 'integer'}), '7')
        self.assertEqual(linked_cells.normalize("15'", {'id': 'column_label'}), '15')
        for value, definition in (('', {'id': 'supplier'}), ('1.5', {'id': 'net', 'type': 'integer'}),
                                  ('abc', {'id': 'row_label'})):
            with self.subTest(value=value), self.assertRaises(ValueError):
                linked_cells.normalize(value, definition)

    def test_annotation_keeps_raw_text(self):
        result = linked_cells.annotate(src(HEADER_BOX), 'Acme', ('Tallies', 1, 1))
        self.assertEqual((result['raw_text'], result['normalized_value']), ('raw', 'Acme'))
        self.assertTrue(result['corrected_by_user'])


class LinkedEditUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from gui import MainWindow
        self.window = MainWindow()
        self.window._set_extraction(bundle(), active='Tallies')
        self.window.undo_stack.clear()
        self.window.table.setCurrentCell(0, 1)

    def tearDown(self):
        self.window.unsaved_changes = False
        self.window.close()

    def edit(self, row, column, text, choice):
        """Type into a cell and answer the prompt with choice ('all', 'empty' or None)."""
        with patch.object(self.window, '_ask_linked_fill', return_value=choice) as ask:
            self.window.table.item(row, column).setText(text)
            self.app.processEvents()
        return ask

    def suppliers(self):
        sheets = self.window.extraction_bundle['sheets']
        self.window._sync_sheet()
        return [r[1] for r in sheets['Tallies'][1:]] + [sheets['Summary'][1][0]]

    def test_prompt_reports_empty_and_overwritten_counts(self):
        ask = self.edit(0, 1, 'Acme Lumber', None)
        value, page, empty, different, details = ask.call_args.args
        self.assertEqual((value, page), ('Acme Lumber', 1))
        self.assertEqual(empty, [('Tallies', 2, 1), ('Summary', 1, 0)])
        self.assertEqual(different, [('Tallies', 3, 1)])
        self.assertIn('Tallies row 3: Acme Lumbr → Acme Lumber', details)

    def test_only_this_cell(self):
        self.edit(0, 1, 'Acme Lumber', None)
        self.assertEqual(self.suppliers(), ['Acme Lumber', '', 'Acme Lumbr', ''])

    def test_fill_empty_only_keeps_existing_values(self):
        self.edit(0, 1, 'Acme Lumber', 'empty')
        self.assertEqual(self.suppliers(), ['Acme Lumber', 'Acme Lumber', 'Acme Lumbr', 'Acme Lumber'])
        self.assertEqual(self.window.extraction_bundle['sheets']['Summary'][1][1], 'Acrne')  # OCR evidence

    def test_overwrite_all_then_single_undo_and_redo(self):
        before = deepcopy(self.window.extraction_bundle)
        self.edit(0, 1, 'Acme Lumber', 'all')
        self.assertEqual(self.suppliers(), ['Acme Lumber'] * 4)
        self.assertIn('Updated 3 linked cells', self.window.statusBar().currentMessage())
        self.window.undo()
        self.assertEqual(self.suppliers(), ['Acme', '', 'Acme Lumbr', ''])
        self.assertEqual(self.window.extraction_bundle['sheets'], before['sheets'])
        self.window.redo()
        self.assertEqual(self.suppliers(), ['Acme Lumber'] * 4)

    def test_no_prompt_for_unlinked_or_invalid_edits(self):
        self.assertFalse(self.edit(0, 2, '99', 'all').called)        # net has its own spot on the PDF
        self.assertFalse(self.edit(0, 0, 'R9', 'all').called)        # record ID
        self.assertFalse(self.edit(0, 1, '', 'all').called)          # clearing a cell

    def test_no_prompt_when_linked_cells_already_match(self):
        self.edit(0, 1, 'Acme Lumber', 'all')
        self.assertFalse(self.edit(1, 1, 'Acme Lumber', 'all').called)

    def test_button_shows_only_on_linked_cells(self):
        self.window.table.setCurrentCell(0, 1)
        self.assertFalse(self.window.fill_linked_button.isHidden())
        self.window.table.setCurrentCell(0, 2)
        self.assertTrue(self.window.fill_linked_button.isHidden())


class ProfileMirrorTests(unittest.TestCase):
    """A company profile copies each record onto its own sheet with the same source."""

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from gui import MainWindow
        schema = [{'id': 'bundle_id', 'type': 'text'}, {'id': 'thickness', 'type': 'text'}]
        rows = [['2016650', ''], ['2016649', '4/4']]
        sources = [[src([10 + i * 30, 40, 40 + i * 30, 50]) for i in range(2)],
                   [src([10 + i * 30, 60, 40 + i * 30, 70]) for i in range(2)]]
        profile_sources = [[dict(s, profile_rule=f) for s, f in zip(row, ('bundle_id', 'thickness'))]
                           for row in deepcopy(sources)]
        self.bundle = {
            'version': 1, 'kind': 'content_pack', 'primary_sheet': 'Bundles',
            'schemas': {'Bundles': schema, 'Summit Packing List': deepcopy(schema)},
            'sheets': {'Bundles': [['Bundle ID', 'Thickness'], *deepcopy(rows)],
                       'Summit Packing List': [['Bundle ID', 'Thickness'], *deepcopy(rows)]},
            'sources': {'Bundles': sources, 'Summit Packing List': profile_sources}}
        self.window = MainWindow()
        self.window._set_extraction(self.bundle, active='Bundles')
        self.window.undo_stack.clear()

    def tearDown(self):
        self.window.unsaved_changes = False
        self.window.close()

    def test_filling_a_cell_does_not_ask_about_its_own_profile_copy(self):
        w = self.window
        w.table.setCurrentCell(0, 1)
        # The only linked cell is this record's copy, so there is nothing else to fill.
        self.assertTrue(w.fill_linked_button.isHidden())
        with patch.object(w, '_ask_linked_fill', return_value=None) as ask:
            w.table.item(0, 1).setText('4/4')
            self.app.processEvents()
        ask.assert_not_called()
        sheets = w.extraction_bundle['sheets']
        self.assertEqual(sheets['Bundles'][1][1], '4/4')
        # The copy follows the edit, so the packing-list sheet stays consistent.
        self.assertEqual(sheets['Summit Packing List'][1][1], '4/4')
        w.undo()
        self.assertEqual(w.extraction_bundle['sheets']['Summit Packing List'][1][1], '')
        self.assertEqual(w.rows[1][1], '')

    def test_mirrors_only_match_the_same_record(self):
        cells = [('Summit Packing List', 1, 1), ('Summit Packing List', 2, 1), ('Bundles', 2, 1)]
        self.assertEqual(linked_cells.mirrors(self.bundle, 'Bundles', 1, 1, cells),
                         [('Summit Packing List', 1, 1)])


if __name__ == '__main__':
    unittest.main()
