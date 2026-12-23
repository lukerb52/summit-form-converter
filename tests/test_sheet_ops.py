import unittest

import sheet_ops as ops


def table():
    return [
        ["Item", "Qty", "Note"],
        ["Maple", "10", " a "],
        ["Oak", "2", "b"],
        ["Ash", "1,200", ""],
    ]


class ClipboardTests(unittest.TestCase):
    def test_tsv_round_trip_keeps_tabs_newlines_and_quotes(self):
        rows = [["A", "B"], ['say "hi"', "line1\nline2"], ["x\ty", ""]]
        text = ops.to_tsv(rows, 0, 0, 1, 1)
        self.assertEqual(ops.parse_tsv(text), [row for row in rows[1:]])

    def test_single_value_is_not_csv_parsed(self):
        self.assertEqual(ops.parse_tsv('5" board\n'), [['5" board']])

    def test_paste_grows_table(self):
        result = ops.paste_block(table(), 2, 2, [["p", "q"], ["r", "s"]])
        self.assertEqual(len(result), 5)
        self.assertEqual(result[0], ["Item", "Qty", "Note", "Column 4"])
        self.assertEqual(result[3][2:], ["p", "q"])
        self.assertEqual(result[4], ["", "", "r", "s"])

    def test_operations_do_not_mutate_input(self):
        original = table()
        ops.paste_block(original, 0, 0, [["z"]])
        ops.delete_rows(original, [0])
        ops.sort_rows(original, 1)
        self.assertEqual(original, table())


class ColumnClipboardTests(unittest.TestCase):
    def test_extract_and_text_form(self):
        self.assertEqual(ops.extract_columns(table(), [2, 0]),
                         [["Item", "Maple", "Oak", "Ash"], ["Note", " a ", "b", ""]])
        self.assertEqual(ops.columns_to_tsv(table(), [1]), "Qty\n10\n2\n1,200")

    def test_insert_columns_keeps_names_unique_and_pads(self):
        result = ops.insert_columns(table(), 0, [["Qty", "9"], ["Grade", "A", "B"]])
        self.assertEqual(result[0], ["Qty 2", "Grade", "Item", "Qty", "Note"])
        self.assertEqual([row[:2] for row in result[1:]], [["9", "A"], ["", "B"], ["", ""]])

    def test_insert_longer_column_grows_table(self):
        result = ops.insert_columns([["A"], ["1"]], 1, [["B", "x", "y", "z"]])
        self.assertEqual(result, [["A", "B"], ["1", "x"], ["", "y"], ["", "z"]])

    def test_cut_then_paste_moves_column(self):
        moved = ops.extract_columns(table(), [0])
        remaining = ops.delete_columns(table(), [0])
        result = ops.insert_columns(remaining, 2, moved)
        self.assertEqual(result[0], ["Qty", "Note", "Item"])
        self.assertEqual(result[1], ["10", " a ", "Maple"])


class RowColumnTests(unittest.TestCase):
    def test_insert_duplicate_delete_rows(self):
        rows = ops.insert_rows(table(), 1, 2)
        self.assertEqual([r[0] for r in rows[1:]], ["Maple", "", "", "Oak", "Ash"])
        rows, new = ops.duplicate_rows(table(), [0, 2])
        self.assertEqual(new, [3, 4])
        self.assertEqual([r[0] for r in rows[1:]], ["Maple", "Oak", "Ash", "Maple", "Ash"])
        self.assertEqual([r[0] for r in ops.delete_rows(table(), [0, 2])[1:]], ["Oak"])

    def test_move_rows_respects_edges(self):
        rows, new = ops.move_rows(table(), [1, 2], -1)
        self.assertEqual([r[0] for r in rows[1:]], ["Oak", "Ash", "Maple"])
        self.assertEqual(new, [0, 1])
        rows, new = ops.move_rows(table(), [2], 1)
        self.assertEqual(rows, table())
        self.assertEqual(new, [2])

    def test_column_operations(self):
        rows = ops.insert_column(table(), 1)
        self.assertEqual(rows[0], ["Item", "Column 4", "Qty", "Note"])
        rows, target = ops.move_column(table(), 0, 1)
        self.assertEqual((rows[0], target), (["Qty", "Item", "Note"], 1))
        self.assertEqual(ops.delete_columns(table(), [1])[1], ["Maple", " a "])
        with self.assertRaises(ValueError):
            ops.delete_columns(table(), [0, 1, 2])
        self.assertEqual(ops.rename_column(table(), 2, "Qty")[0], ["Item", "Qty", "Qty 2"])

    def test_promote_and_demote_header(self):
        raw = [["0", "1"], ["Tally", "Pack"], ["1", "2"]]
        promoted = ops.promote_row_to_header(raw, 0)
        self.assertEqual(promoted, [["Tally", "Pack"], ["1", "2"]])
        self.assertEqual(ops.promote_row_to_header([["0", "1"], ["X", ""]], 0)[0], ["X", "Column 2"])
        self.assertEqual(ops.demote_header(promoted)[:2], [["Column 1", "Column 2"], ["Tally", "Pack"]])

    def test_remove_duplicate_and_empty_rows(self):
        rows = [["A"], ["x"], [" x "], [""], ["y"]]
        self.assertEqual(ops.remove_duplicate_rows(rows), ([["A"], ["x"], [""], ["y"]], 1))
        self.assertEqual(ops.remove_empty_rows(rows), ([["A"], ["x"], [" x "], ["y"]], 1))


class DataTests(unittest.TestCase):
    def test_sort_is_numeric_and_puts_blanks_last(self):
        rows = [["N"], ["10"], [""], ["9"], ["1,200"], ["apple"], ["(5)"]]
        self.assertEqual([r[0] for r in ops.sort_rows(rows, 0)[1:]], ["(5)", "9", "10", "1,200", "apple", ""])
        self.assertEqual([r[0] for r in ops.sort_rows(rows, 0, True)[1:]], ["apple", "1,200", "10", "9", "(5)", ""])

    def test_fill_down_and_right(self):
        rows = ops.fill_down(table(), 0, 0, 2, 0)
        self.assertEqual([r[0] for r in rows[1:]], ["Maple"] * 3)
        rows = ops.fill_down(table(), 1, 1, 1, 1)  # single cell copies from above
        self.assertEqual(rows[2][1], "10")
        rows = ops.fill_right(table(), 0, 0, 0, 2)
        self.assertEqual(rows[1], ["Maple"] * 3)

    def test_find_and_replace(self):
        cells = ops.find_cells(table(), "a")
        self.assertIn((0, 0), cells)
        self.assertEqual(ops.find_cells(table(), "a", case_sensitive=True), [(0, 0), (0, 2), (1, 0)])
        self.assertEqual(ops.find_cells(table(), "A", case_sensitive=True), [(2, 0)])
        self.assertEqual(ops.find_cells(table(), "oak", whole_cell=True), [(1, 0)])
        rows, changed = ops.replace_in_cells(table(), cells, "a", "4")
        self.assertEqual(rows[1][0], "M4ple")
        self.assertGreater(changed, 0)
        rows, changed = ops.replace_in_cells(table(), [(0, 2)], "a", r"\1", whole_cell=True)
        self.assertEqual((rows[1][2], changed), (r"\1", 1))

    def test_transforms(self):
        rows, changed = ops.transform_cells(table(), [(0, 2), (1, 0)], ops.TEXT_TRANSFORMS["trim"])
        self.assertEqual((rows[1][2], changed), ("a", 1))
        rows, _ = ops.transform_cells(table(), [(1, 0)], ops.TEXT_TRANSFORMS["upper"])
        self.assertEqual(rows[2][0], "OAK")

    def test_stats(self):
        stats = ops.selection_stats(["10", "2", "1,200", "x", ""])
        self.assertEqual((stats["count"], stats["numeric"], stats["sum"]), (4, 3, 1212))
        self.assertEqual(ops.format_number(stats["average"]), "404")
        self.assertEqual(ops.parse_number("45%"), 0.45)
        self.assertIsNone(ops.parse_number("12/12/2025"))
        self.assertIsNone(ops.parse_number("inf"))


if __name__ == "__main__":
    unittest.main()
