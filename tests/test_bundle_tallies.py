"""The Summit profile's second main sheet: Bundle Tallies, a block a bundle.

Each block prints the bundle's ID, what it is, the grid's heading again, a row a length
across the width columns, that bundle's Total, and one grand Total at the end. Every
count is read from the document or added up from what is shown; a width the scan could
not read, or one outside the nominal range, keeps its counts as printed rather than
being placed under a column by guesswork.
"""
import copy
import json
import os
from pathlib import Path
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import packengine as engine
from contentpacks import load_pack
from packinglist import (TALLY_DATA_SHEET, TALLY_SHEET, TALLY_TAIL, TALLY_UNPLACED, TALLY_WIDTHS,
                         TALLY_WIDTH_RANGE, make_tally_table, tally_blocks)

PACKS = next((path for path in (Path(__file__).resolve().parents[2] / name / 'packs'
                                for name in ('sfp_content_packs', 'sfp-content-packs')) if path.is_dir()), None)
SUMMIT = PACKS / 'summit-packing-list' if PACKS else None
# A real scan saved by a reference run: slow-ish to read, but it works offline.
REFERENCE_RUN = (Path(__file__).resolve().parents[2]
                 / '.agentty/reference_runs/final_scan11-18-2026-123926_pages.json')

BUNDLE_FIELDS = ['bundle_id', 'material', 'grade', 'treatment', 'thickness', 'board_feet']
BUNDLE_ROWS = [['86101', 'ELM', 'FAS', 'KILN DRIED', '4/4', '22'],
               ['86102', 'OAK', '1 COM', 'KILN DRIED', '4/4', '30']]
# Two printed bundle tallies as supplemental_tallies writes them: the labelled fields,
# then the grid. The second one's widths are 4" (nominal), 30" (out of range) and one
# the OCR could not read at all; its Grade ID column describes the row, it does not count.
TALLY = [['Bundle ID', '86101', 'Page', '2'],
         ['Species', 'ELM', '', ''],
         ['Thickness', '4/4', '', ''],
         ['Grade', 'FAS', '', ''],
         ['Pieces', '5', '', ''],
         ['Total BF', '22', '', ''],
         ['', '', '', ''],
         ['Length', '6"', '8"', 'BF'],
         ['8', '3', '', '12'],
         ['10', '', '2', '10'],
         ['', '', '', ''],
         ['Bundle ID', '86102', 'Page', '3'],
         ['Species', 'OAK', '', ''],
         ['Thickness', '4/4', '', ''],
         ['Grade', '1 COM', '', ''],
         ['Pieces', '4', '', ''],
         ['Total BF', '30', '', ''],
         ['Review', 'Rows do not match the printed pieces', '', ''],
         ['', '', '', ''],
         ['Length', 'Grade ID', '4"', '30"', 'B?', 'Pcs', 'BF'],
         ['12', 'FAS', '1', '2', '3', '4', '30']]


def tally_extraction(tally_rows=None, bundle_rows=None):
    """A pack's extraction with bundle rows and a sheet of printed bundle tallies."""
    tally_rows = copy.deepcopy(TALLY if tally_rows is None else tally_rows)
    bundle_rows = copy.deepcopy(BUNDLE_ROWS if bundle_rows is None else bundle_rows)
    width = max(len(row) for row in tally_rows)
    tally_rows = [row + [''] * (width - len(row)) for row in tally_rows]
    return {'version': 1, 'kind': 'content_pack', 'pack': {'id': 'org.example.mill'},
            'primary_sheet': 'Bundles', 'warnings': [],
            'schemas': {'Bundles': [{'id': field, 'label': field.title(), 'type': 'text'}
                                    for field in BUNDLE_FIELDS],
                        TALLY_SHEET: [{'id': f'c{i}', 'label': str(label), 'type': 'text'}
                                      for i, label in enumerate(tally_rows[0])]},
            'sheets': {'Bundles': [[field.title() for field in BUNDLE_FIELDS], *bundle_rows],
                       TALLY_SHEET: tally_rows},
            'sources': {'Bundles': [[{'page': 1, 'text': value, 'bbox': [1, 2, 3, 4]} for value in row]
                                    for row in bundle_rows],
                        TALLY_SHEET: [[{'page': 2, 'text': value, 'bbox': [5, 6, 7, 8],
                                        'issues': ['Ambiguous OCR'] if value == '3' else []}
                                       for value in row] for row in tally_rows[1:]]},
            'sheet_roles': {'Bundles': 'main', TALLY_SHEET: 'extra'}}


def blocks_of(bundle, sheet):
    """(row kind, row values) for every row of a materialized sheet, header first."""
    return list(zip(['header', *bundle['sheet_row_styles'][sheet]], bundle['sheets'][sheet]))


@unittest.skipUnless(SUMMIT and SUMMIT.is_dir(), 'Summit packing-list content pack not checked out')
class BundleTalliesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = load_pack(SUMMIT)
        cls.sheet = cls.profile.profile['name']
        cls.tally_sheet = cls.profile.profile['tally_sheet']['name']

    def applied(self, bundle=None):
        bundle = tally_extraction() if bundle is None else bundle
        engine.apply_profile(bundle, self.profile)
        return bundle

    def test_a_block_a_bundle_in_the_printed_order(self):
        bundle = self.applied()
        rows = blocks_of(bundle, self.tally_sheet)
        kinds = [kind for kind, _ in rows]
        # Header, then: the bundle's ID, what it is, the grid's heading, its lengths, its
        # Total, a spacer — and after the last block one grand Total, with no spacer before it.
        self.assertEqual(kinds, ['header', 'group', 'group', 'group', 'data', 'data', 'subtotal',
                                 'blank', 'group', 'group', 'group', 'data', 'subtotal', 'total'])
        self.assertEqual(rows[1][1][:2], ['Bundle #', '86101'])
        self.assertEqual(rows[2][1][:6], ['Species', 'ELM', 'Thickness', '4/4', 'Grade', 'FAS'])
        self.assertEqual(rows[3][1], rows[0][1])        # the heading, repeated as the page does
        self.assertEqual(rows[8][1][:2], ['Bundle #', '86102'])
        self.assertEqual([values[0] for _, values in rows[4:6]], ['8', '10'])
        self.assertEqual(rows[6][1][0], 'Total')
        self.assertEqual(rows[-1][1][0], 'Total')
        self.assertTrue(all(len(values) == len(rows[0][1]) for _, values in rows))

    def test_the_header_names_the_nominal_widths_and_what_a_row_measures(self):
        bundle = self.applied()
        header = bundle['sheets'][self.tally_sheet][0]
        self.assertEqual(header[0], 'Length')
        self.assertEqual(header[1:len(TALLY_WIDTHS) + 1], [str(width) for width in TALLY_WIDTHS])
        self.assertEqual(header[1], '3')
        self.assertEqual(header[len(TALLY_WIDTHS)], '17')
        # 30" is a width the scan read but the goal does not print, so it is added at the end.
        self.assertEqual(header[len(TALLY_WIDTHS) + 1], '30')
        self.assertEqual(header[-4:], [*TALLY_TAIL, TALLY_UNPLACED])

    def test_counts_sit_under_the_width_they_were_printed_beneath(self):
        bundle = self.applied()
        rows = bundle['sheets'][self.tally_sheet]
        header = rows[0]
        first = dict(zip(header, rows[4]))
        self.assertEqual(first['Length'], '8')
        self.assertEqual(first['6'], '3')               # 3 pieces, 8 ft long, 6" wide
        self.assertEqual(first['8'], '')                # nothing was printed under 8"
        self.assertEqual([first[str(width)] for width in TALLY_WIDTHS if str(width) != '6'],
                         [''] * (len(TALLY_WIDTHS) - 1))
        second = dict(zip(header, rows[5]))
        self.assertEqual((second['Length'], second['8']), ('10', '2'))

    def test_an_unreadable_or_out_of_range_width_keeps_its_counts_as_printed(self):
        bundle = self.applied()
        rows = bundle['sheets'][self.tally_sheet]
        row = dict(zip(rows[0], rows[11]))
        low, high = TALLY_WIDTH_RANGE
        self.assertEqual((low, high), (3, 30))
        self.assertEqual(row['4'], '1')                 # 4" is nominal: placed
        self.assertEqual(row['30'], '2')                # 30" is read but not printed: a new column
        # The 'B?' heading is no width at all, so its 3 is kept as printed, never placed.
        self.assertEqual(row[TALLY_UNPLACED], '3')
        # A Grade ID is not a count: it describes the row and is left out of both.
        self.assertNotIn('FAS', rows[11])
        # Only the first block's grid had readable widths, so the column is there for the second.
        self.assertIn(TALLY_UNPLACED, rows[0])

    def test_a_block_totals_what_the_document_printed_for_it(self):
        bundle = self.applied()
        rows = bundle['sheets'][self.tally_sheet]
        header = rows[0]
        pcs, bft, m3 = (header.index(label) for label in TALLY_TAIL)
        # The pieces and BF the page prints for the bundle, not a recount of the rows.
        self.assertEqual([rows[6][pcs], rows[6][bft], rows[6][m3]], ['5', '22', '0.05'])
        self.assertEqual([rows[12][pcs], rows[12][bft], rows[12][m3]], ['4', '30', '0.07'])
        # Each length row shows the pieces and BF printed beside it.
        self.assertEqual([rows[4][pcs], rows[4][bft]], ['3', '12'])
        self.assertEqual([rows[5][pcs], rows[5][bft]], ['2', '10'])

    def test_the_grand_total_adds_the_blocks_up(self):
        bundle = self.applied()
        rows = bundle['sheets'][self.tally_sheet]
        pcs, bft, m3 = (rows[0].index(label) for label in TALLY_TAIL)
        self.assertEqual(rows[-1][0], 'Total')
        self.assertEqual(rows[-1][pcs], '9')            # 5 + 4
        self.assertEqual(rows[-1][bft], '52')           # 22 + 30
        self.assertEqual(rows[-1][m3], '0.12')          # 0.05 + 0.07: the column adds up
        self.assertEqual(rows[-1][m3],
                         format(sum(__import__('decimal').Decimal(rows[r][m3]) for r in (6, 12)), 'f'))

    def test_cells_carry_their_own_pdf_spot_and_scan_marks(self):
        bundle = self.applied()
        references = bundle['sheet_references'][self.tally_sheet]
        header = bundle['sheets'][self.tally_sheet][0]
        six = header.index('6')
        # Table row 3 is the first length row; its 6" cell came from column C of the tally sheet.
        self.assertEqual(references[3][six][0]['cell'], f"'{TALLY_DATA_SHEET}'!B9")
        self.assertEqual(references[3][six][0]['page'], 2)
        self.assertEqual(references[3][six][0]['bbox'], [5, 6, 7, 8])
        self.assertEqual(references[3][0][0]['page'], 2)
        marks = bundle['sheet_rechecks'][self.tally_sheet]
        # The scan flagged the '3', so that cell is ticked here too.
        self.assertTrue(marks[3][six])
        self.assertFalse(marks[4][six])

    def test_every_value_on_the_sheet_can_be_found_on_the_page(self):
        """Checking a tally against the scan is the point of the sheet, so each value
        it shows carries the spot it was read from — what a bundle prints about itself,
        each count, and the pieces, board feet and metres beside a row or its Total."""
        bundle = self.applied()
        rows = bundle['sheets'][self.tally_sheet]
        kinds = bundle['sheet_row_styles'][self.tally_sheet]
        references = bundle['sheet_references'][self.tally_sheet]
        header = rows[0]
        labels = {'Bundle #', 'Species', 'Thickness', 'Grade', 'Total', *header}
        missing = []
        for index, (row, kind) in enumerate(zip(rows[1:], kinds)):
            if kind in ('blank', 'total') or row == header:
                continue                      # spacers, the repeated heading, the grand total
            for column, value in enumerate(row):
                if not str(value).strip() or str(value) in labels:
                    continue
                spots = [ref for ref in references[index][column] if ref.get('page')]
                if not spots:
                    missing.append((index, column, value))
        self.assertEqual(missing, [])
        # A bundle's Total row points at the Pieces and Total BF its label line prints.
        pcs, bft, m3 = (header.index(label) for label in TALLY_TAIL)
        total = kinds.index('subtotal')
        self.assertEqual(references[total][pcs][0]['cell'], f"'{TALLY_DATA_SHEET}'!B5")
        self.assertEqual(references[total][bft][0]['cell'], f"'{TALLY_DATA_SHEET}'!B6")
        self.assertEqual(references[total][m3], references[total][bft])   # metres follow the BF
        # And `sources` carries the same spots, so selecting a cell outlines the PDF.
        sources = bundle['sources'][self.tally_sheet]
        self.assertTrue(sources[total][bft]['bbox'])

    def test_a_bundle_number_on_the_heading_row_still_points_at_its_line(self):
        """A combined tally sheet keeps its first bundle's label on its heading row, which
        has no per-cell source; the other fields of that block were read from the same
        printed line, so the bundle number borrows their spot and still previews."""
        bundle = self.applied()
        references = bundle['sheet_references'][self.tally_sheet]
        sources = bundle['sources'][self.tally_sheet]
        kinds = bundle['sheet_row_styles'][self.tally_sheet]
        heads = [index for index, (row, kind) in enumerate(zip(bundle['sheets'][self.tally_sheet][1:], kinds))
                 if kind == 'group' and row[0] == 'Bundle #']
        self.assertTrue(heads)
        for index in heads:
            spot = references[index][1][0]
            self.assertIsNotNone(spot.get('page'), spot)
            self.assertTrue(spot.get('bbox'), spot)        # a box, so the crop can be drawn
            self.assertEqual(sources[index][1]['bbox'], spot['bbox'])

    def test_a_block_the_reader_could_not_reconcile_is_ticked(self):
        bundle = self.applied()
        marks = bundle['sheet_rechecks'][self.tally_sheet]
        header = bundle['sheets'][self.tally_sheet][0]
        measures = [header.index(label) for label in TALLY_TAIL]
        # 86102 carries a Review note, so its Total's measures ask to be double-checked;
        # 86101 reconciled, so its Total is clear.
        self.assertEqual([marks[11][column] for column in measures], [True, True, True])
        self.assertEqual([marks[5][column] for column in measures], [False, False, False])

    def test_no_tallies_sheet_when_a_source_reads_no_length_detail(self):
        """Nothing is invented to fill a sheet: without a grid there is no tallies sheet."""
        without_grid = [['Bundle ID', '86101', 'Page', '2'], ['Species', 'ELM', '', ''],
                        ['Pieces', '5', '', ''], ['Total BF', '22', '', '']]
        bundle = self.applied(tally_extraction(without_grid))
        self.assertNotIn(self.tally_sheet, bundle['sheets'])
        self.assertNotIn('tally_sheet', bundle['profile'])
        self.assertEqual(tally_blocks(bundle, [TALLY_DATA_SHEET, TALLY_SHEET]), [])
        # The packing list itself is made as always.
        self.assertEqual(bundle['sheets'][self.sheet][0][:2], ['Count', 'Bundle #'])

    def test_a_pack_with_no_tally_sheet_at_all_gets_only_the_packing_list(self):
        plain = tally_extraction()
        for key in ('sheets', 'sources', 'schemas', 'sheet_roles'):
            plain[key].pop(TALLY_SHEET, None)
        bundle = self.applied(plain)
        self.assertEqual(list(bundle['sheets']), [self.sheet, 'Bundles', 'Bundle Data'])

    def test_make_tally_table_says_no_when_there_is_nothing_to_show(self):
        empty = {'sheets': {}, 'sources': {}, 'schemas': {}}
        self.assertIsNone(make_tally_table(empty, ['Missing'], TALLY_SHEET, {}))
        self.assertEqual(empty['sheets'], {})


@unittest.skipUnless(SUMMIT and SUMMIT.is_dir(), 'Summit packing-list content pack not checked out')
class ProfileSheetOrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = load_pack(SUMMIT)
        cls.sheet = cls.profile.profile['name']
        cls.tally_sheet = cls.profile.profile['tally_sheet']['name']

    def test_the_two_main_sheets_come_first_then_the_extras(self):
        bundle = engine.apply_profile(tally_extraction(), self.profile)
        self.assertEqual(list(bundle['sheets'])[:2], [self.sheet, self.tally_sheet])
        roles = bundle['sheet_roles']
        self.assertEqual(roles[self.sheet], 'main')
        self.assertEqual(roles[self.tally_sheet], 'main')
        self.assertEqual(roles['Bundle Data'], 'extra')
        self.assertEqual(roles[TALLY_DATA_SHEET], 'extra')
        self.assertEqual(bundle['profile']['tally_sheet'], self.tally_sheet)

    def test_a_base_sheet_of_that_name_moves_aside_to_tally_data(self):
        """The profile takes the name it wants; the pack's own sheet keeps its rows."""
        before = tally_extraction()
        original = copy.deepcopy(before['sheets'][TALLY_SHEET])
        bundle = engine.apply_profile(before, self.profile)
        self.assertEqual(bundle['profile']['moved_tally_sheet'], [TALLY_SHEET, TALLY_DATA_SHEET])
        self.assertEqual(bundle['sheets'][TALLY_DATA_SHEET], original)
        self.assertEqual(bundle['sources'][TALLY_DATA_SHEET][0][0]['page'], 2)
        # The name now belongs to the profile's own table, which is not the pack's rows.
        self.assertNotEqual(bundle['sheets'][self.tally_sheet], original)

    def test_removing_the_profile_gives_the_moved_sheet_its_name_back(self):
        bundle = engine.apply_profile(tally_extraction(), self.profile)
        original = copy.deepcopy(bundle['sheets'][TALLY_DATA_SHEET])
        engine.remove_profile(bundle)
        self.assertEqual(list(bundle['sheets']), ['Bundles', TALLY_SHEET])
        self.assertEqual(bundle['sheets'][TALLY_SHEET], original)
        self.assertNotIn('profile', bundle)
        self.assertNotIn(TALLY_DATA_SHEET, bundle['sheets'])
        for key, value in bundle.items():
            if key.startswith('sheet_') and isinstance(value, dict):
                self.assertTrue(set(value) <= {'Bundles', TALLY_SHEET}, key)

    def test_a_pack_whose_tally_sheet_has_another_name_keeps_it(self):
        extraction = tally_extraction()
        for key in ('sheets', 'sources', 'schemas', 'sheet_roles'):
            extraction[key]['Printed tallies'] = extraction[key].pop(TALLY_SHEET)
        bundle = engine.apply_profile(extraction, self.profile)
        self.assertNotIn('moved_tally_sheet', bundle['profile'])
        self.assertEqual(list(bundle['sheets'])[:2], [self.sheet, self.tally_sheet])
        self.assertIn('Printed tallies', bundle['sheets'])


@unittest.skipUnless(SUMMIT and SUMMIT.is_dir() and REFERENCE_RUN.is_file(),
                     'Reference run of a real scan not checked out')
class RealScanTalliesTests(unittest.TestCase):
    """A real Turman packing list, read from the OCR a reference run saved."""

    @classmethod
    def setUpClass(cls):
        cls.profile = load_pack(SUMMIT)
        pack = load_pack(PACKS / 'turman-mercer-packing-list')
        pages = json.loads(REFERENCE_RUN.read_text(encoding='utf-8'))
        cls.bundle = engine.parse_pages(pages, pack, {'tally_layout': 'single'})
        engine.apply_profile(cls.bundle, cls.profile)
        cls.sheet = cls.profile.profile['name']
        cls.tally_sheet = cls.bundle['profile']['tally_sheet']

    def test_every_bundle_on_the_list_gets_a_tally_block(self):
        report = self.bundle['sheets'][self.sheet]
        kinds = self.bundle['sheet_row_styles'][self.sheet]
        columns = [column['id'] for column in self.bundle['schemas'][self.sheet]]
        bundle_column = columns.index('bundle_id')
        listed = [row[bundle_column] for row, kind in zip(report[1:], kinds) if kind == 'data']
        self.assertEqual(len(listed), 15)
        self.assertEqual(report[-1][columns.index('treatment')], 'TOTAL')
        rows = self.bundle['sheets'][self.tally_sheet]
        tally_kinds = self.bundle['sheet_row_styles'][self.tally_sheet]
        blocked = [row[1] for row, kind in zip(rows[1:], tally_kinds)
                   if kind == 'group' and row[0] == 'Bundle #']
        self.assertEqual(blocked, listed)

    def test_the_grand_total_matches_the_board_feet_the_list_prints(self):
        rows = self.bundle['sheets'][self.tally_sheet]
        bft = rows[0].index('BFT')
        columns = [column['id'] for column in self.bundle['schemas'][self.sheet]]
        printed = self.bundle['sheets'][self.sheet][-1][columns.index('board_feet')]
        self.assertEqual(rows[-1][bft], printed)
        self.assertEqual(self.bundle['sheet_row_styles'][self.tally_sheet][-1], 'total')

    def test_a_scan_that_could_not_place_every_width_says_so(self):
        rows = self.bundle['sheets'][self.tally_sheet]
        self.assertIn(TALLY_UNPLACED, rows[0])
        kept = [row[rows[0].index(TALLY_UNPLACED)] for row in rows[1:]]
        self.assertTrue(any(kept), 'the run reads counts under widths it could not place')


if __name__ == '__main__':
    unittest.main()
