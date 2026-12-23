import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import subtotals

ROWS = [['Species', 'Grade', 'BF', 'Pieces'],
        ['Ash', 'Sel', '100', '4'],
        ['Ash', 'Sel', '50', '2'],
        ['Oak', 'Com', '1,000', '10']]


class SubtotalEngineTests(unittest.TestCase):
    def test_column_letters(self):
        from datastudio import column_letter
        self.assertEqual([column_letter(i) for i in (0, 6, 25, 26, 27)], ['A', 'G', 'Z', 'AA', 'AB'])
    def test_subtotal_at_each_change_with_grand_total(self):
        rows, kinds, origin = subtotals.apply_subtotals(ROWS, [], 0, [2, 3])
        self.assertEqual(kinds, ['data', 'data', 'subtotal', 'data', 'subtotal', 'grandtotal'])
        self.assertEqual(rows[3], ['Ash Total', '', '150', '6'])
        self.assertEqual(rows[5], ['Oak Total', '', '1000', '10'])
        self.assertEqual(rows[6], ['Grand Total', '', '1150', '16'])
        self.assertEqual(origin, [0, 1, None, 2, None, None])

    def test_replace_does_not_nest_and_remove_all_restores(self):
        once = subtotals.apply_subtotals(ROWS, [], 0, [2])
        twice = subtotals.apply_subtotals(once[0], once[1], 0, [2], 'Max')
        self.assertEqual(twice[1].count('subtotal'), 2)
        self.assertEqual(twice[0][3][2], '100')
        rows, kinds, origin = subtotals.remove_subtotals(twice[0], twice[1])
        self.assertEqual(rows, ROWS)
        self.assertEqual(origin, [0, 1, 3])

    def test_functions_and_recalculate(self):
        self.assertEqual(subtotals.aggregate('Average', ['1', '2', 'x']), 1.5)
        self.assertEqual(subtotals.aggregate('Count', ['1', '', 'x']), 2)
        self.assertEqual(subtotals.aggregate('Count Numbers', ['1', '', 'x']), 1)
        rows, kinds, _ = subtotals.apply_subtotals(ROWS, [], 0, [2])
        rows[1][2] = '200'
        fixed = subtotals.recalculate(rows, kinds, [2])
        self.assertEqual(fixed[3][2], '250')
        self.assertEqual(fixed[6][2], '1250')

    def test_load_totals_sum_subtotals(self):
        rows = [['Status', 'BF'], ['', '1'], ['', '2'], ['Sub', ''], ['', '4'], ['Sub', ''],
                ['TOTAL', ''], ['GRAND TOTAL', '']]
        kinds = ['data', 'data', 'subtotal', 'data', 'subtotal', 'total', 'total']
        fixed = subtotals.recalculate(rows, kinds, [1])
        self.assertEqual([r[1] for r in fixed[1:]], ['1', '2', '3', '4', '4', '7', '7'])

    def test_insert_subtotal_below_selection(self):
        rows, kinds, origin = subtotals.insert_subtotal_below(ROWS, [], 1, [2], label_column=0)
        self.assertEqual(rows[3], ['Subtotal', '', '150', ''])
        self.assertEqual(kinds, ['data', 'data', 'subtotal', 'data'])
        self.assertEqual(origin, [0, 1, None, 2])

    def test_blank_spacer_rows_end_a_group_and_are_never_summed(self):
        space = ['', '', '', '']
        rows, kinds, origin = subtotals.apply_subtotals(
            [ROWS[0], space, *ROWS[1:3], space, ROWS[3]], ['blank', 'data', 'data', 'blank', 'data'], 0, [2])
        self.assertEqual(kinds, ['blank', 'data', 'data', 'subtotal', 'blank', 'data', 'subtotal', 'grandtotal'])
        self.assertEqual(origin, [0, 1, 2, None, 3, 4, None, None])
        formulas = subtotals.summary_formulas(rows, kinds)
        self.assertEqual(formulas['3,2'], '=SUM(C3:C4)')
        self.assertEqual(formulas['7,2'], '=SUM(C3:C4,C7)')
        self.assertEqual(subtotals.set_kind([], 1, [0], 'blank'), ['blank'])
        self.assertEqual(subtotals.promote_spacers(['blank', 'blank'], [['h'], ['x'], [' ']], [0, 1]),
                         ['data', 'blank'])


class SubtotalWindowTests(unittest.TestCase):
    def test_window_subtotals_undo_and_excel_formulas(self):
        from PyQt6.QtWidgets import QApplication
        global _APP
        _APP = QApplication.instance() or QApplication([])
        from gui import MainWindow
        from openpyxl import load_workbook
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        bundle = {'sheets': {'Data': [row[:] for row in ROWS]}, 'primary_sheet': 'Data',
                  'sources': {}, 'schemas': {}}
        window._set_extraction(bundle)
        bundle = window.extraction_bundle
        bundle.setdefault('sheet_rechecks', {})['Data'] = [[False] * 4, [False] * 4,
                                                          [False, False, True, False]]
        window.apply_subtotals(0, [2, 3], 'Sum')
        self.assertEqual(window.table.rowCount(), 6)
        self.assertEqual(window.table.item(2, 0).text(), 'Ash Total')
        self.assertTrue(window.table.item(2, 0).font().bold())
        # The recheck mark moved with its Oak row (now row 3).
        self.assertTrue(bundle['sheet_rechecks']['Data'][3][2])
        path = str(Path(tempfile.mkdtemp()) / 'out.xlsx')
        window._write_excel(path)
        sheet = load_workbook(path).active
        self.assertEqual(sheet['C4'].value, '=SUM(C2:C3)')
        self.assertEqual(sheet['C7'].value, '=SUM(C2:C3,C5)')
        self.assertEqual(sheet['C2'].value, 100)
        window.undo()
        self.assertEqual(window.table.rowCount(), 3)
        window.redo()
        window.remove_all_subtotals()
        self.assertEqual(window.rows, ROWS)

    def test_any_pack_summary_rows_export_as_formulas(self):
        from PyQt6.QtWidgets import QApplication
        global _APP
        _APP = QApplication.instance() or QApplication([])
        from gui import MainWindow
        import gui
        from openpyxl import load_workbook
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        rows = [['Thickness', 'Volume', 'Weight'], ['4/4', '10', '5'], ['4/4', '20', '7'],
                ['4/4', '30', '12'], ['', '30', '12']]
        window._set_extraction({'sheets': {'Other': rows}, 'primary_sheet': 'Other',
                                'sources': {}, 'schemas': {},
                                'sheet_row_styles': {'Other': ['data', 'data', 'subtotal', 'total']}})
        path = str(Path(tempfile.mkdtemp()) / 'other.xlsx')
        window._write_excel(path)
        sheet = load_workbook(path).active
        for cell in ('B4', 'C4', 'B5', 'C5'):
            self.assertTrue(str(sheet[cell].value).startswith('='), cell)
        self.assertEqual(sheet['A4'].value, '4/4')  # descriptive column stays text
        # In the Edit table the subtotal cell holds Excel arithmetic, not a number.
        self.assertEqual(window.table.item(2, 1).data(gui.FORMULA_ROLE), '=SUM(B2:B3)')
        window.table.setCurrentCell(2, 1)
        self.assertEqual(window.formula_bar.text(), '=SUM(B2:B3)')
        window.table.item(0, 1).setText('15')
        self.assertEqual(window.table.item(2, 1).text(), '35')
        self.assertEqual(window.table.item(3, 1).text(), '35')
        self.assertEqual(window.table.item(3, 1).data(gui.FORMULA_ROLE), '=SUM(B4)')
        header = window.table.horizontalHeader()
        self.assertEqual(type(header).__name__, 'LetteredHeader')
        self.assertTrue(header.sectionsMovable())


if __name__ == '__main__':
    unittest.main()
