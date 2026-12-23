import os
import unittest
from unittest.mock import patch

import pdftotable
from pdftotable import (
    _collapse_failures,
    _mode_argument,
    _mode_from_argument,
    _ocr_score,
    _review_issues,
    filled_ratio,
    grid_from_chars,
    is_real_table,
    looks_like_header,
    merge_tables,
    rows_from_table,
    rows_look_tabular,
    split_layout_text,
    table_score,
)
from tableocr import AUTO_DPI, AUTO_RECOGNITION, DPI_CHOICES, FLORENCE_DPI, FLORENCE_RECOGNITION


def bundle(rows, reviews, kind=None):
    """A recognized bundle shaped like a pack's, or a generic one."""
    if kind == 'generic':
        return {'kind': 'generic', 'sheets': {'Table OCR raw': rows}}
    return {'primary_sheet': 'Records',
            'schemas': {'Records': [{'id': 'qty'}, {'id': 'review'}]},
            'sheets': {'Records': [['Qty', 'Review'],
                                   *([r[0], note] for r, note in zip(rows, reviews))]}}


class TestAutoScanResolution(unittest.TestCase):
    def attempt(self, dpi, rows, reviews, kind=None):
        return {'dpi': dpi, 'rows': len(rows), 'bundle': bundle(rows, reviews, kind)}

    def test_review_notes_are_counted_per_issue(self):
        found = _review_issues(bundle([['1'], ['2']],
                                      ['Thickness missing • Pieces total mismatch', '']))
        self.assertEqual(found, ['Thickness missing', 'Pieces total mismatch'])
        self.assertEqual(_review_issues(bundle([['1']], [''], kind='generic')), [])
        self.assertEqual(_review_issues(None), [])

    def test_recognized_result_beats_a_generic_one(self):
        recognized = self.attempt(400, [['1']], [''])
        generic = self.attempt(300, [['1'], ['2'], ['3']], ['', '', ''], kind='generic')
        self.assertGreater(_ocr_score(recognized), _ocr_score(generic))

    def test_reconciled_totals_outrank_extra_rows(self):
        # The real failure mode: a resolution drops a row, so its totals stop
        # matching the printed ones. More rows must not excuse that.
        clean = self.attempt(300, [['1'], ['2']], ['Thickness missing', 'Thickness missing'])
        mismatched = self.attempt(350, [['1'], ['2'], ['3']],
                                  ['Pieces total mismatch: rows sum to 782', '', ''])
        self.assertGreater(_ocr_score(clean), _ocr_score(mismatched))

    def test_fewer_flags_then_lower_dpi_break_ties(self):
        quiet = self.attempt(350, [['1']], [''])
        noisy = self.attempt(300, [['1']], ['Thickness missing'])
        self.assertGreater(_ocr_score(quiet), _ocr_score(noisy))
        cheap = self.attempt(300, [['1']], [''])
        self.assertGreater(_ocr_score(cheap), _ocr_score(quiet))

    def test_auto_tries_every_resolution_and_keeps_the_best(self):
        converter = pdftotable.PDFToTable.__new__(pdftotable.PDFToTable)
        converter.ocr_dpi, converter.ocr_dpi_used = AUTO_DPI, None
        results = {300: self.attempt(300, [['1'], ['2']], ['', '']),
                   350: self.attempt(350, [['1']], ['Pieces total mismatch']),
                   400: self.attempt(400, [['1']], [''])}
        for value in results.values():
            value.update(pages=[], tables=[], metrics={}, selection={}, notes=[])
        tried = []

        def attempt(dpi):
            tried.append(dpi)
            return results[dpi]

        converter._ocr_attempt = attempt
        best = converter._best_ocr_attempt()
        self.assertEqual(tried, list(DPI_CHOICES))
        self.assertEqual(best['dpi'], 300)
        self.assertEqual(converter.ocr_dpi_used, 300)
        # The choice is reported, not silent.
        self.assertIn('300 DPI', best['notes'][0])
        self.assertIn('350 DPI: 1 rows', best['notes'][0])

    def test_a_resolution_that_fails_is_a_data_point_not_the_end(self):
        converter = pdftotable.PDFToTable.__new__(pdftotable.PDFToTable)
        converter.ocr_dpi, converter.ocr_dpi_used = AUTO_DPI, None
        good = self.attempt(350, [['1'], ['2']], ['', ''])
        good.update(pages=[], tables=[], metrics={}, selection={}, notes=[])

        def attempt(dpi):
            if dpi == 350:
                return good
            raise ValueError(f'{dpi} does not recognize a supported layout')

        converter._ocr_attempt = attempt
        best = converter._best_ocr_attempt()
        self.assertEqual(best['dpi'], 350)
        self.assertTrue(any('300 DPI failed' in note for note in best['notes']))

        # Every resolution failing is still an error, naming each one.
        converter._ocr_attempt = lambda dpi: (_ for _ in ()).throw(ValueError(f'{dpi} broke'))
        with self.assertRaisesRegex(RuntimeError, 'any scan resolution'):
            converter._best_ocr_attempt()

    def test_a_fixed_resolution_runs_once(self):
        converter = pdftotable.PDFToTable.__new__(pdftotable.PDFToTable)
        converter.ocr_dpi, converter.ocr_dpi_used = 400, None
        tried = []
        converter._ocr_attempt = lambda dpi: (tried.append(dpi) or
                                              {'dpi': dpi, 'rows': 0, 'bundle': None, 'notes': []})
        converter._best_ocr_attempt()
        self.assertEqual(tried, [400])
        self.assertEqual(converter.ocr_dpi_used, 400)

    def test_auto_widens_the_ocr_timeout_to_match_the_work(self):
        # Three passes in a budget sized for one would time out where a single
        # resolution succeeds.
        seen = {}

        def fake(command, env, scratch, cancel, result_path=None, timeout=240):
            seen['timeout'] = timeout
            return 'out.csv'

        for dpi, expected in ((AUTO_DPI, len(DPI_CHOICES)), (350, 1)):
            with patch.object(pdftotable, '_table_ocr_subprocess', fake), \
                    patch.object(pdftotable, 'worker_command', return_value=['true']):
                pdftotable.extract_in_subprocess('x.pdf', table_ocr=True, ocr_dpi=dpi)
            self.assertEqual(seen['timeout'], 540 * expected)  # 240 OCR + 300 automatic re-read

        budgets = []
        with patch.object(pdftotable, 'run_process',
                          side_effect=lambda *a, **k: budgets.append(k['timeout'])), \
                patch.object(pdftotable, '_extraction_result', lambda proc: 'out.csv'):
            pdftotable._table_ocr_subprocess(['true'], {}, '.', None, timeout=720)
            pdftotable._table_ocr_subprocess(['true'], {}, '.', None)
        self.assertEqual(budgets, [720, 240])


class TestAutoTextRecognition(unittest.TestCase):
    def converter(self, mode=AUTO_RECOGNITION):
        instance = pdftotable.PDFToTable.__new__(pdftotable.PDFToTable)
        instance.pdf_path, instance.pack_id, instance.profile_id = 'x.pdf', 'auto', None
        instance.table_ocr, instance.ocr_dpi = mode, AUTO_DPI
        instance.bundle, instance.ocr_dpi_used = None, None
        return instance

    def result(self, table_ocr, rows, reviews, dpi=0):
        return {'table_ocr': table_ocr, 'label': 'table-aware' if table_ocr else 'whole-page',
                'rows_out': [['head']] + [[r] for r in rows], 'rows': len(rows), 'dpi': dpi,
                'bundle': bundle([[r] for r in rows], reviews), 'notes': []}

    def test_mode_survives_the_worker_command_line(self):
        for mode in (AUTO_RECOGNITION, True, False):
            self.assertEqual(_mode_from_argument(_mode_argument(mode)), mode)
        self.assertEqual(_mode_argument(AUTO_RECOGNITION), AUTO_RECOGNITION)
        # An older/unknown argument must still mean whole-page, not auto.
        self.assertIs(_mode_from_argument('whole'), False)
        self.assertIs(_mode_from_argument(''), False)

    def test_identical_failures_are_stated_once(self):
        same = [('300 DPI', 'no supported layout'), ('350 DPI', 'no supported layout'),
                ('400 DPI', 'no supported layout')]
        self.assertEqual(_collapse_failures(same),
                         ['300 DPI, 350 DPI, 400 DPI failed: no supported layout'])
        mixed = same[:1] + [('400 DPI', 'tesseract missing')]
        self.assertEqual(_collapse_failures(mixed),
                         ['300 DPI failed: no supported layout',
                          '400 DPI failed: tesseract missing'])

    def test_both_modes_run_and_the_better_one_is_kept(self):
        instance = self.converter()
        results = {False: self.result(False, ['1'], ['Pieces total mismatch']),
                   True: self.result(True, ['1', '2'], ['', ''], dpi=300)}
        tried = []
        instance._recognition_attempt = lambda mode: (tried.append(mode) or results[mode])
        rows = instance._extract_rows_unmasked()
        self.assertEqual(tried, [False, True])
        self.assertEqual(rows, results[True]['rows_out'])
        self.assertIs(instance.table_ocr, True)
        self.assertEqual(instance.ocr_dpi_used, 300)
        note = instance.bundle['warnings'][0]
        self.assertIn('Text recognition chosen automatically', note)
        self.assertIn('whole-page', note)

    def test_whole_page_wins_when_it_reads_more(self):
        instance = self.converter()
        results = {False: self.result(False, ['1', '2', '3'], ['', '', '']),
                   True: self.result(True, ['1'], [''], dpi=400)}
        instance._recognition_attempt = lambda mode: results[mode]
        instance._extract_rows_unmasked()
        self.assertIs(instance.table_ocr, False)
        self.assertIsNone(instance.ocr_dpi_used)

    def test_one_mode_failing_is_survivable_but_both_is_not(self):
        instance = self.converter()
        good = self.result(True, ['1'], [''], dpi=350)

        def half_broken(mode):
            if mode:
                return good
            raise RuntimeError('whole-page OCR needs the external ocrmypdf executable')

        instance._recognition_attempt = half_broken
        instance._extract_rows_unmasked()
        self.assertIs(instance.table_ocr, True)
        self.assertTrue(any('ocrmypdf' in note for note in instance.bundle['warnings']))

        broken = self.converter()
        broken._recognition_attempt = lambda mode: (_ for _ in ()).throw(
            RuntimeError('no supported layout'))
        with self.assertRaisesRegex(RuntimeError, 'Neither text-recognition mode'):
            broken._extract_rows_unmasked()

    def test_masked_regions_still_force_table_aware(self):
        with patch.object(pdftotable.os.path, 'exists', return_value=True):
            masked = pdftotable.PDFToTable('x.pdf', table_ocr=AUTO_RECOGNITION,
                                           ignore_regions=[{'kind': 'ignore'}])
            plain = pdftotable.PDFToTable('x.pdf', table_ocr=AUTO_RECOGNITION)
        # A text layer under a white box must never be trusted, whatever the
        # mode asked for.
        self.assertIs(masked.table_ocr, True)
        self.assertEqual(plain.table_ocr, AUTO_RECOGNITION)

    def test_auto_budget_covers_a_whole_page_pass_as_well(self):
        seen = {}

        def fake(command, env, scratch, cancel, result_path=None, timeout=240):
            seen['timeout'] = timeout
            return 'out.csv'

        for mode, dpi, expected in ((AUTO_RECOGNITION, AUTO_DPI, len(DPI_CHOICES) + 1),
                                    (AUTO_RECOGNITION, 350, 2),
                                    (True, AUTO_DPI, len(DPI_CHOICES)),
                                    (True, 350, 1)):
            with patch.object(pdftotable, '_table_ocr_subprocess', fake), \
                    patch.object(pdftotable, 'worker_command', return_value=['true']):
                pdftotable.extract_in_subprocess('x.pdf', table_ocr=mode, ocr_dpi=dpi)
            self.assertEqual(seen['timeout'], 540 * expected, f'{mode} @ {dpi}')


class TestExperimentalFlorence(unittest.TestCase):
    def run_worker(self, **kwargs):
        seen = {}

        def fake(command, env, scratch, cancel, result_path=None, timeout=240):
            seen.update(command=command, env=env, timeout=timeout)
            return 'out.csv'

        with patch.object(pdftotable, '_table_ocr_subprocess', fake), \
                patch.object(pdftotable, 'worker_command', side_effect=lambda *a: list(a)):
            pdftotable.extract_in_subprocess('x.pdf', table_ocr=FLORENCE_RECOGNITION, **kwargs)
        return seen

    def test_mode_survives_the_worker_command_line(self):
        self.assertEqual(_mode_from_argument(_mode_argument(FLORENCE_RECOGNITION)),
                         FLORENCE_RECOGNITION)

    def test_worker_gets_an_offline_model_one_resolution_and_a_long_budget(self):
        seen = self.run_worker(ocr_dpi=AUTO_DPI, florence_model_dir='models/florence')
        self.assertEqual(seen['command'][4:6], [FLORENCE_RECOGNITION, str(FLORENCE_DPI)])
        self.assertEqual(seen['env'][pdftotable.FLORENCE_MODEL_ENV],
                         os.path.abspath('models/florence'))
        self.assertEqual(seen['env']['HF_HUB_OFFLINE'], '1')
        self.assertGreater(seen['timeout'], 240 * (len(DPI_CHOICES) + 1))
        # An explicit resolution is honoured rather than replaced.
        self.assertEqual(self.run_worker(ocr_dpi=400, florence_model_dir='m')['command'][5], '400')

    def test_missing_model_is_an_error_not_a_silent_tesseract_run(self):
        with self.assertRaisesRegex(ValueError, 'local model folder'):
            self.run_worker(ocr_dpi=300)

    def test_converter_reads_crops_with_florence_and_says_so(self):
        with patch.object(pdftotable.os.path, 'exists', return_value=True):
            converter = pdftotable.PDFToTable('x.pdf', table_ocr=FLORENCE_RECOGNITION,
                                              ocr_dpi=AUTO_DPI, ignore_regions=[{'kind': 'ignore'}])
        # Masks keep the Florence reader rather than reverting to Tesseract.
        self.assertEqual(converter.table_ocr, FLORENCE_RECOGNITION)
        self.assertEqual(converter.ocr_dpi, FLORENCE_DPI)
        reader = object()
        with patch.dict(os.environ, {pdftotable.FLORENCE_MODEL_ENV: '/models/florence'}), \
                patch('florenceocr.FlorenceRecognizer', return_value=reader) as make, \
                patch('tableocr.extract', return_value=([], [], {})) as extract, \
                patch('packengine.extract_pages', return_value=(None, {})):
            attempt = converter._ocr_attempt(300)
            converter._ocr_attempt(300)
        make.assert_called_once_with('/models/florence')  # loaded once per document
        self.assertIs(extract.call_args.kwargs['recognize'], reader)
        self.assertEqual(extract.call_args.args[1].call_timeout, pdftotable.FLORENCE_CALL_TIMEOUT)
        self.assertIn('Experimental', attempt['notes'][0])

    def test_automatic_fallback_reaches_table_ocr_without_changing_the_primary_reader(self):
        seen = {}

        def fake(command, env, scratch, cancel, result_path=None, timeout=240):
            seen.update(command=command, env=env, timeout=timeout)
            return 'out.csv'

        with patch.object(pdftotable, '_table_ocr_subprocess', fake), \
                patch.object(pdftotable, 'worker_command', side_effect=lambda *a: list(a)):
            pdftotable.extract_in_subprocess('x.pdf', table_ocr=True, ocr_dpi=300,
                                             florence_model_dir='models/florence',
                                             florence_fallback=True)
        self.assertEqual(seen['command'][4], 'table')
        self.assertEqual(seen['env'][pdftotable.FALLBACK_ENV], '1')
        self.assertEqual(seen['env'][pdftotable.FLORENCE_MODEL_ENV], os.path.abspath('models/florence'))
        self.assertGreater(seen['timeout'], 240)

        with patch.object(pdftotable.os.path, 'exists', return_value=True):
            converter = pdftotable.PDFToTable('x.pdf', table_ocr=True, ocr_dpi=300)
        reader = object()
        metrics = {'warnings': ['Florence-2 second opinion on 2 uncertain word(s): 1 confirmed.'],
                   'fallback': {'attempted': 2, 'agreed': 1}}
        with patch.dict(os.environ, {pdftotable.FLORENCE_MODEL_ENV: '/models/florence',
                                     pdftotable.FALLBACK_ENV: '1'}), \
                patch('florenceocr.FlorenceRecognizer', return_value=reader), \
                patch('tableocr.extract', return_value=([], [], metrics)) as extract, \
                patch('packengine.extract_pages', return_value=(None, {})):
            attempt = converter._ocr_attempt(300)
        from tableocr import tesseract
        self.assertIs(extract.call_args.kwargs['recognize'], tesseract)
        self.assertIs(extract.call_args.kwargs['fallback'], reader)
        self.assertEqual(extract.call_args.kwargs['fallback_options'].max_calls,
                         pdftotable.FALLBACK_MAX_CELLS)
        self.assertIn('Florence-2 second opinion on 2', attempt['notes'][0])

    def test_fallback_without_a_model_is_an_error(self):
        with patch.object(pdftotable, '_table_ocr_subprocess'), \
                patch.object(pdftotable, 'worker_command', side_effect=lambda *a: list(a)), \
                self.assertRaisesRegex(ValueError, 'fallback needs a local model'):
            pdftotable.extract_in_subprocess('x.pdf', table_ocr=True, florence_fallback=True)


class TestCellNormalisation(unittest.TestCase):
    def test_rows_from_table_collapses_newlines_and_none(self):
        rows = rows_from_table([["a\nb", None], ["  1  2 ", 3.5]])
        self.assertEqual(rows, [["a b", ""], ["1 2", "3.5"]])


class TestJunkFiltering(unittest.TestCase):
    def test_single_cell_blob_is_not_a_table(self):
        self.assertFalse(is_real_table([["whole page as one cell"]]))

    def test_mostly_empty_grid_is_rejected(self):
        rows = [["x", "", "", ""], ["", "", "", ""], ["", "", "", ""]]
        self.assertFalse(is_real_table(rows))

    def test_real_grid_is_accepted(self):
        rows = [["Qty", "Size", "Price"], ["4", "2x4", "1.20"], ["8", "2x6", "2.40"]]
        self.assertTrue(is_real_table(rows))

    def test_filled_ratio(self):
        self.assertEqual(filled_ratio([["a", ""], ["", ""]]), 0.25)
        self.assertEqual(filled_ratio([]), 0.0)


class TestScoring(unittest.TestCase):
    def test_dense_accurate_table_beats_sparse_one(self):
        dense = [["a", "b"], ["c", "d"]]
        sparse = [["a", "", "", ""], ["b", "", "", ""]]
        self.assertGreater(table_score(dense, 90), table_score(sparse, 90))

    def test_accuracy_weights_the_score(self):
        rows = [["a", "b"], ["c", "d"]]
        self.assertGreater(table_score(rows, 100), table_score(rows, 40))


class TestMerging(unittest.TestCase):
    def test_narrow_table_is_padded_to_widest(self):
        merged = merge_tables([[["a", "b", "c"]], [["d", "e"]]])
        self.assertEqual(merged, [["a", "b", "c"], ["d", "e", ""]])

    def test_empty_rows_and_columns_are_dropped(self):
        merged = merge_tables([[["a", "", "b"], ["", "", ""], ["c", "", "d"]]])
        self.assertEqual(merged, [["a", "b"], ["c", "d"]])


class TestHeaderDetection(unittest.TestCase):
    def test_wordy_row_is_a_header(self):
        self.assertTrue(looks_like_header(["Qty", "Description", "Unit Price"]))

    def test_numeric_row_is_data(self):
        self.assertFalse(looks_like_header(["4", "2,400", "$1.20"]))

    def test_mostly_empty_row_is_not_a_header(self):
        self.assertFalse(looks_like_header(["Total", "", "", ""]))


class TestLayoutFallback(unittest.TestCase):
    def test_columnar_text_splits_into_rows(self):
        text = "Qty   Size    Price\n4     2x4     1.20\n8     2x6     2.40\n"
        self.assertEqual(
            split_layout_text(text),
            [["Qty", "Size", "Price"], ["4", "2x4", "1.20"], ["8", "2x6", "2.40"]],
        )

    def test_plain_paragraphs_are_not_a_table(self):
        text = "This is a sentence.\nAnother plain sentence here.\nAnd one more line.\n"
        self.assertEqual(split_layout_text(text), [])


def _word(text, x, y, char_w=5.0, char_h=8.0):
    """Lay out a word as individual char boxes starting at (x, y)."""
    return [
        (x + i * char_w, x + (i + 1) * char_w, y, y + char_h, ch)
        for i, ch in enumerate(text)
    ]


class TestGridFromChars(unittest.TestCase):
    def test_two_columns_two_rows_align(self):
        chars = (
            _word("Qty", 10, 100) + _word("Price", 100, 100)
            + _word("4", 10, 80) + _word("1.20", 100, 80)
        )
        self.assertEqual(grid_from_chars(chars), [["Qty", "Price"], ["4", "1.20"]])

    def test_words_in_one_cell_keep_their_space(self):
        # "Unit Price" = two words separated by one space-width, same cell.
        chars = (
            _word("Unit", 100, 100) + _word("Price", 127, 100)
            + _word("Qty", 10, 100)
            + _word("4", 10, 80) + _word("1.20", 100, 80)
        )
        self.assertEqual(grid_from_chars(chars), [["Qty", "Unit Price"], ["4", "1.20"]])

    def test_jittered_baselines_stay_one_row(self):
        # OCR rows wobble vertically; small jitter must not split the row.
        chars = _word("a", 10, 100) + _word("b", 100, 102)
        self.assertEqual(grid_from_chars(chars), [["a", "b"]])

    def test_empty_input(self):
        self.assertEqual(grid_from_chars([]), [])


class TestRowsLookTabular(unittest.TestCase):
    def test_needs_multiple_multicell_rows(self):
        self.assertFalse(rows_look_tabular([["only one cell"]] * 10))
        self.assertTrue(rows_look_tabular([["a", "b"], ["c", "d"]]))


if __name__ == "__main__":
    unittest.main()
