import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import sheet_ops as ops
import sheet_remap


class ReferenceShiftTests(unittest.TestCase):
    """Formula references follow their cells the way Excel adjusts them."""

    def shift(self, rows, columns=None, old_rows=10, old_columns=5, header_row=1):
        columns = list(range(old_columns)) if columns is None else columns
        return sheet_remap.reference_shifter(rows, columns, header_row, old_rows, old_columns)

    def test_deleting_rows(self):
        shift = self.shift(ops.origin_after_delete(10, [2]))  # body row 2 is Excel row 4
        self.assertEqual(shift('=SUM(D2:D11)'), '=SUM(D2:D10)')
        self.assertEqual(shift('=D5+$D$11'), '=D4+$D$10')
        self.assertEqual(shift('=D4*2'), '=#REF!*2')
        self.assertEqual(shift('=SUM(D4:D4)'), '=SUM(#REF!)')
        self.assertEqual(shift('=D1'), '=D1')  # the header row never moves

    def test_inserting_rows_inside_and_at_the_edge_of_a_range(self):
        inside = self.shift(ops.origin_after_insert(10, 3))
        self.assertEqual(inside('=SUM(D2:D11)'), '=SUM(D2:D12)')
        edge = self.shift(ops.origin_after_insert(10, 0))
        self.assertEqual(edge('=SUM(D2:D11)'), '=SUM(D3:D12)')  # as in Excel

    def test_moved_rows_keep_the_same_cells(self):
        swap = self.shift([1, 0, 2], old_rows=3)
        self.assertEqual(swap('=SUM(D2:D3)'), '=SUM(D2:D3)')
        self.assertEqual(swap('=SUM(D3:D4)'), '=SUM(D2,D4)')
        self.assertEqual(swap('=D2'), '=D3')

    def test_columns(self):
        shift = self.shift(list(range(10)), [0, 2, 3, 4])  # column B deleted
        self.assertEqual(shift('=C2*2'), '=B2*2')
        self.assertEqual(shift('=B2'), '=#REF!')
        self.assertEqual(shift('=SUM(A2:C2)'), '=SUM(A2:B2)')
        self.assertEqual(shift('=ROUND(E3, 2)'), '=ROUND(D3, 2)')

    def test_permutation_helpers_match_the_operations(self):
        rows = [['N'], ['b'], [''], ['a'], ['c']]
        order = ops.sort_order(rows, 0)
        self.assertEqual(ops.sort_rows(rows, 0)[1:], [rows[i + 1] for i in order])
        moved, _ = ops.move_rows(rows, [1, 2], 1)
        self.assertEqual(moved[1:], [rows[i + 1] for i in ops.move_order(4, [1, 2], 1)])

    def test_copied_formulas_move_like_excel(self):
        shift = sheet_remap.shift_relative
        self.assertEqual(shift('=SUM(D6:D8)*$B$2+C$1', 3), '=SUM(D9:D11)*$B$2+C$1')
        self.assertEqual(shift('=D3*2', -5), '=#REF!*2')
        self.assertEqual(shift('=ROUND(E7, 2)', 0), '=ROUND(E7, 2)')


class FormulaSemanticsTests(unittest.TestCase):
    def test_excel_rules_for_blank_and_text_cells(self):
        from gui import evaluate_formula, formula_display_value
        cells = {(0, 1): '1', (0, 2): 'x', (0, 3): '', (0, 4): '2.5'}
        lookup = lambda column, row: cells.get((column, row), '')  # noqa: E731
        self.assertEqual(evaluate_formula('=SUM(A1:A3)', lookup), 1)
        self.assertEqual(evaluate_formula('=COUNTA(A1:A3)', lookup), 2)
        self.assertEqual(evaluate_formula('=COUNT(A1:A3)', lookup), 1)
        self.assertEqual(evaluate_formula('=AVERAGE(A1:A3)', lookup), 1)
        self.assertEqual(evaluate_formula('=SUM(A1,A2)', lookup), 1)  # text skipped in SUM
        self.assertEqual(evaluate_formula('=ROUND(A4)', lookup), 3)  # halves away from zero
        self.assertEqual(evaluate_formula('=A3+1', lookup), 1)  # blank is 0
        self.assertEqual(formula_display_value('=A2*2', lookup), '#VALUE!')
        self.assertEqual(formula_display_value('=1/0', lookup), '#DIV/0!')
        self.assertEqual(formula_display_value('=SUM(#REF!,A1)', lookup), '#REF!')
        with self.assertRaises(ValueError):
            evaluate_formula('=__cell__(1, 2)', lookup)


HEADERS = ['Count', 'Bundle #', 'Thickness', 'BF', 'M³']
ROWS = [HEADERS,
        ['', '', '8/4', '', ''],                      # 0 group      Excel row 5
        ['1', '113744', '8/4', '1,026', '2.421'],     # 1 data       6
        ['1', '113745', '8/4', '1,033', '2.438'],     # 2 data       7
        ['1', '2009008', '8/4', '1,235', '2.914'],    # 3 data       8
        ['3', '', '8/4', '3,294', '7.773'],           # 4 subtotal   9
        ['', '', '4/4', '', ''],                      # 5 group      10
        ['1', '2016649', '4/4', '500', '1.18'],       # 6 data       11
        ['1', '', '4/4', '500', '1.18'],              # 7 subtotal   12
        ['4', '', 'TOTAL', '3,794', '8.953']]         # 8 total      13
KINDS = ['group', 'data', 'data', 'data', 'subtotal', 'group', 'data', 'subtotal', 'total']


def source(text, top):
    return {'page': 1, 'bbox': [10, top, 60, top + 8], 'text': text}


class StructuralEditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import gui
        self.gui = gui
        self.window = gui.MainWindow()
        sources = [[None] * 5 for _ in KINDS]
        for row in (1, 2, 3, 6):
            sources[row][1] = source(ROWS[row + 1][1], 100 + 10 * row)
        self.window._set_extraction({
            'sheets': {'List': [row[:] for row in ROWS]}, 'primary_sheet': 'List',
            'sources': {'List': sources}, 'schemas': {},
            'sheet_styles': {'List': {'title': 'SUMMIT', 'accent': '17734D'}},
            'sheet_row_styles': {'List': list(KINDS)}})
        self.window.undo_stack.clear()

    def tearDown(self):
        self.window.unsaved_changes = False
        self.window.close()
        self.window.deleteLater()

    def cell(self, row, column):
        item = self.window.table.item(row, column)
        return item.text(), item.data(self.gui.FORMULA_ROLE)

    def delete_row(self, row):
        self.window.sheet.select(row, 0)
        self.window.sheet.delete_rows()

    def test_deleting_a_row_keeps_live_subtotal_formulas(self):
        w = self.window
        self.assertEqual(self.cell(4, 3), ('3,294', '=SUM(D6:D8)'))
        self.assertEqual(self.cell(8, 3), ('3,794', '=SUM(D9,D12)'))
        self.delete_row(2)  # the erroneous 113745 row
        self.assertEqual(w.table.rowCount(), 8)
        self.assertEqual(self.cell(3, 3), ('2,261', '=SUM(D6:D7)'))
        self.assertEqual(self.cell(3, 0), ('2', '=SUM(A6:A7)'))
        self.assertEqual(self.cell(7, 3), ('2,761', '=SUM(D8,D11)'))
        kinds = w.extraction_bundle['sheet_row_styles']['List']
        self.assertEqual(kinds, ['group', 'data', 'data', 'subtotal', 'group', 'data', 'subtotal', 'total'])
        # Row colours and PDF sources stayed with their rows.
        self.assertEqual(w.table.item(3, 0).background().color().name(), '#e4f2e9')
        self.assertEqual(w.table.item(2, 1).data(0x0100)['text'], '2009008')
        # Editing a detail cell still flows into the subtotal and the total.
        w.table.item(1, 3).setText('1,000')
        self.assertEqual(self.cell(3, 3)[0], '2,235')
        self.assertEqual(self.cell(7, 3)[0], '2,735')

    def test_undo_and_redo_bring_back_rows_and_formulas(self):
        w = self.window
        self.delete_row(2)
        w.undo()
        self.assertEqual(w.table.rowCount(), 9)
        self.assertEqual(self.cell(4, 3), ('3,294', '=SUM(D6:D8)'))
        self.assertEqual(w.table.item(2, 1).data(0x0100)['text'], '113745')
        w.redo()
        self.assertEqual(self.cell(3, 3), ('2,261', '=SUM(D6:D7)'))
        w.table.item(1, 3).setText('5')  # a typed edit is undone with its formulas intact
        w.undo()
        self.assertEqual(self.cell(3, 3), ('2,261', '=SUM(D6:D7)'))

    def test_inserted_detail_row_is_included_in_its_subtotal(self):
        w = self.window
        w.sheet.select(3, 0)
        w.sheet.insert_rows(above=False)  # below the group's last bundle
        self.assertEqual(self.cell(5, 3)[1], '=SUM(D6:D9)')
        w.table.item(4, 3).setText('100')
        self.assertEqual(self.cell(5, 3)[0], '3,394')
        self.assertEqual(self.cell(9, 3)[0], '3,894')

    def test_moved_rows_take_their_sources_and_formulas_stay_live(self):
        w = self.window
        w.sheet.select(1, 0)
        w.sheet.move_rows(1)
        self.assertEqual(w.table.item(2, 1).data(0x0100)['text'], '113744')
        self.assertEqual(self.cell(4, 3), ('3,294', '=SUM(D6:D8)'))

    def test_user_formulas_follow_their_cells(self):
        w = self.window
        w.table.setCurrentCell(6, 0)
        w.formula_bar.setText('=A6+A8')
        w._commit_formula_bar()
        w.table.setCurrentCell(6, 4)
        w.formula_bar.setText('=E7*2')
        w._commit_formula_bar()
        self.delete_row(2)
        self.assertEqual(self.cell(5, 0), ('2', '=A6+A7'))
        self.assertEqual(self.cell(5, 4), ('#REF!', '=#REF!*2'))

    def test_typed_over_total_stays_until_recalculate(self):
        w = self.window
        w.table.item(8, 3).setText('9,999')
        self.delete_row(2)
        self.assertEqual(self.cell(7, 3), ('9,999', None))
        w.recalculate_subtotals()
        self.assertEqual(self.cell(7, 3), ('2,761', '=SUM(D8,D11)'))

    def test_excel_export_after_deleting_a_row(self):
        from openpyxl import load_workbook
        self.delete_row(2)
        path = str(Path(tempfile.mkdtemp()) / 'list.xlsx')
        self.window._write_excel(path)
        sheet = load_workbook(path).active
        self.assertEqual(sheet['D8'].value, '=SUM(D6:D7)')
        self.assertEqual(sheet['D12'].value, '=SUM(D8,D11)')
        self.assertEqual(sheet['D7'].value, 1235)

    def pick_rows(self, top, bottom=None):
        self.window.sheet.select(top, 0, top if bottom is None else bottom, 0)
        self.window.sheet.select_rows()  # Shift+Space, as clicking the row numbers does

    def test_drawing_a_sheet_is_not_an_edit(self):
        # Colours, sources and formulas set on every cell used to each count as an
        # edit: one undo snapshot of the whole sheet apiece, which froze big sheets.
        w = self.window
        w.unsaved_changes = False
        w.active_sheet = None
        w._switch_sheet('List')
        self.assertEqual(w.undo_stack, [])
        self.assertFalse(w.unsaved_changes)
        w.table.item(1, 3).setText('1,000')
        self.assertEqual(len(w.undo_stack), 1)  # typing is still one undo step
        self.assertTrue(w.unsaved_changes)

    def bundle_numbers(self):
        return [self.window.table.item(r, 1).text() for r in range(self.window.table.rowCount())]

    def test_cut_and_paste_rows_moves_them_like_excel(self):
        w = self.window
        w.table.setCurrentCell(6, 4)
        w.formula_bar.setText('=D7*2')  # refers to the 113745 row
        w._commit_formula_bar()
        self.pick_rows(2)
        w.sheet.cut()
        self.assertEqual(w.table.rowCount(), 8)
        self.assertEqual(self.cell(3, 3), ('2,261', '=SUM(D6:D7)'))
        w.sheet.select(5, 0)  # the 2016649 row in the 4/4 group
        w.sheet.paste()
        self.assertEqual(self.bundle_numbers(),
                         ['', '113744', '2009008', '', '', '113745', '2016649', '', ''])
        self.assertEqual(w.extraction_bundle['sheet_row_styles']['List'],
                         ['group', 'data', 'data', 'subtotal', 'group', 'data', 'data', 'subtotal', 'total'])
        self.assertEqual(w.table.item(5, 1).data(0x0100)['text'], '113745')  # its PDF source came too
        self.assertEqual(self.cell(7, 3), ('1,533', '=SUM(D10:D11)'))
        self.assertEqual(self.cell(8, 3), ('3,794', '=SUM(D8,D12)'))
        self.assertEqual(self.cell(6, 4), ('2,066', '=D10*2'))  # it follows the moved cell
        w.undo()
        self.assertEqual(w.table.rowCount(), 8)  # just after the cut
        w.undo()
        self.assertEqual(self.bundle_numbers()[1:4], ['113744', '113745', '2009008'])
        self.assertEqual(self.cell(6, 4), ('2,066', '=D7*2'))
        self.assertEqual(w.table.item(2, 1).data(0x0100)['text'], '113745')

    def test_copied_row_keeps_its_source_and_joins_the_group_it_is_pasted_in(self):
        w = self.window
        self.pick_rows(1)
        w.sheet.copy()  # 113744
        w.sheet.select(6, 3)  # any cell of the 2016649 row
        w.sheet.paste()
        self.assertEqual(self.bundle_numbers()[5:8], ['', '113744', '2016649'])
        self.assertEqual(w.table.item(1, 1).text(), '113744')  # the original stays
        self.assertEqual(w.table.item(6, 1).data(0x0100)['text'], '113744')
        self.assertEqual(self.cell(8, 3), ('1,526', '=SUM(D11:D12)'))
        self.assertEqual(self.cell(9, 3), ('4,820', '=SUM(D9,D13)'))


if __name__ == '__main__':
    unittest.main()
