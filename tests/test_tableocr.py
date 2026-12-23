"""Synthetic, non-private table OCR regression tests."""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import tableocr as ocr


class TableOCRTests(unittest.TestCase):
    def setUp(self):
        try:
            self.fitz, self.cv, self.np, self.Image = ocr.dependencies()
        except RuntimeError as error:
            self.skipTest(str(error))
        from PIL import ImageDraw
        self.draw = ImageDraw

    def image(self, grid=True):
        image = self.Image.new('L', (600, 480), 255)
        draw = self.draw.Draw(image)
        if grid:
            for x in (40, 200, 360, 560):
                draw.line((x, 40, x, 440), fill=0, width=3)
            for y in (40, 160, 300, 440):
                draw.line((40, y, 560, y), fill=0, width=3)
        draw.text((60, 70), 'Header', fill=0)
        draw.text((230, 200), '12', fill=0)
        return image

    def pdf(self, image):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = str(Path(directory.name) / 'synthetic.pdf')
        buffer = io.BytesIO()
        image.save(buffer, format='PNG')
        with self.fitz.open() as document:
            page = document.new_page(width=144, height=115.2)
            page.insert_image(page.rect, stream=buffer.getvalue())
            document.save(path)
        return path

    @staticmethod
    def recognize(image, budget, psm=6, osd=False):
        budget.call()
        if osd:
            return 0
        return [dict(text='12', confidence=88., bbox=[3, 4, 12, 15])]

    def test_sparse_grid_blank_headers_numbers(self):
        pages, tables, metrics = ocr.extract(self.pdf(self.image()), recognize=self.recognize)
        self.assertEqual(metrics['pages'][0]['mode'], 'grid')
        self.assertEqual(tables[0][2][2], '')
        self.assertNotIn('0', sum(tables[0], []))
        roles = {w['ocr_role'] for w in pages[0]['words']}
        self.assertIn('header_or_unknown', roles)
        self.assertIn('numeric', roles)
        self.assertTrue(all(w['confidence'] == 88 for w in pages[0]['words']))
        from packengine import _check_pages
        _check_pages(pages)

    def test_rotated_skewed_grid_inverse_mapping(self):
        image = self.image().rotate(3, expand=True, fillcolor=255).rotate(90, expand=True)
        def recognize(image, budget, **kwargs):
            if kwargs.get('osd'):
                budget.call()
                return 90
            return self.recognize(image, budget, **kwargs)
        budget = ocr.Budget(ocr.Options())
        corrected, matrix, stats = ocr.corrected(image, budget, self.cv, self.np, self.Image, recognize)
        regions, _ = ocr.grid_regions(corrected, self.cv, self.np)
        self.assertGreaterEqual(len(regions), 9)
        self.assertAlmostEqual(abs(stats['skew']), 3, delta=.5)
        point = self.np.array([120., 130., 1.])
        transformed = matrix @ point
        mapped = ocr.map_word(dict(text='12', confidence=81,
                                  bbox=[transformed[0], transformed[1]] * 2),
                              (0, 0), self.np.linalg.inv(matrix), .2, .2,
                              300, 300, self.np)
        self.assertAlmostEqual(mapped['x0'], 24)
        self.assertAlmostEqual(mapped['top'], 26)

    STATS = {'attempted': 0, 'agreed': 0, 'disagreed': 0, 'proposed': 0, 'rejected': 0,
             'skipped': 0, 'errors': [], 'readings': []}

    def test_tesseract_tsv_inch_marks_do_not_swallow_rows(self):
        from types import SimpleNamespace
        header = 'level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext'
        tsv = '\n'.join([header,
                         '5\t1\t1\t1\t1\t1\t10\t5\t20\t10\t91\t9"',
                         '5\t1\t1\t1\t1\t2\t40\t5\t25\t10\t88\t10"',
                         '5\t1\t1\t1\t1\t3\t80\t5\t20\t10\t93\t"Bft'])
        image = self.Image.new('L', (100, 30), 255)
        with patch('tableocr.run_process', return_value=SimpleNamespace(stdout=tsv, stderr='', returncode=0)):
            words = ocr.tesseract(image, ocr.Budget(ocr.Options()))
        self.assertEqual([w['text'] for w in words], ['9"', '10"', '"Bft'])

    def test_tesseract_reread_accepts_only_confident_compatible_readings(self):
        from PIL import Image
        crop = Image.new('L', (400, 60), 255)
        words = [dict(text='2008008', confidence=59., bbox=[10, 10, 80, 40]),
                 dict(text='14712', confidence=60., bbox=[90, 10, 150, 40]),
                 dict(text='1', confidence=50., bbox=[160, 10, 170, 40]),
                 dict(text='Seal:', confidence=55., bbox=[180, 10, 240, 40]),
                 dict(text='FAS', confidence=55., bbox=[250, 10, 290, 40])]
        results = [(0, 0, -1, -1, crop, words)]
        replies = iter([[dict(text='l', confidence=95.)],
                        [dict(text='2009008', confidence=91.)],
                        [dict(text='14712', confidence=88.)],
                        [dict(text='Seal', confidence=90.)],
                        [dict(text='F', confidence=40.)]])
        stats = {'attempted': 0, 'replaced': 0, 'confirmed': 0, 'unchanged': 0, 'skipped': 0}
        ocr._tesseract_reread(results, Image, lambda image, budget, psm=6: next(replies),
                              ocr.Budget(ocr.Options()), ocr.Budget(ocr.Options()), stats)
        texts = [w['text'] for w in results[0][5]]
        self.assertEqual(texts, ['2009008', '14712', '1', 'Seal:', 'FAS'])
        self.assertEqual(results[0][5][0]['ocr_reread'], '2008008')
        self.assertEqual(results[0][5][1]['confidence'], 88.)
        self.assertEqual((stats['replaced'], stats['confirmed'], stats['unchanged']), (1, 1, 3))

    def test_second_opinion_never_overwrites_tesseract(self):
        import copy
        from PIL import Image
        crop = Image.new('L', (900, 60), 255)
        confident = dict(text='Poplar', confidence=95., bbox=[10, 10, 90, 40])
        agreeing = dict(text='2698', confidence=42., bbox=[120, 10, 160, 40])
        disputed = dict(text='14712', confidence=55., bbox=[200, 10, 260, 40])
        results = [(0, 0, -1, -1, crop, [confident, agreeing, disputed]),
                   (0, 60, 2, 3, crop, [])]  # an inked ruled cell read as nothing
        sent = []
        # Real misread seen on scan11: Florence dropped a digit from 14712.
        answers = iter(['8/4', '2698.', '1472'])

        def florence(image, budget, psm=6):
            budget.call()
            sent.append(image.size)
            return [dict(text=next(answers), confidence=0., bbox=[0, 0, 1, 1])]

        stats = copy.deepcopy(self.STATS)
        ocr._reread_uncertain(results, Image, florence, ocr.Budget(ocr.Options(max_calls=10)),
                              ocr.Budget(ocr.Options()), stats)
        words = results[0][5]
        # The inked empty cell goes first (whole); uncertain words as small crops;
        # the confident word is never sent.
        self.assertEqual(len(sent), 3)
        self.assertEqual(sent[0][0], 900)
        self.assertTrue(all(width < 200 for width, _ in sent[1:]))
        self.assertEqual(words[0], confident)
        # Agreement (ignoring Florence's trailing '.') confirms the word.
        self.assertEqual(words[1]['text'], '2698')
        self.assertEqual(words[1]['confidence'], 70)
        self.assertEqual(words[1]['bbox'], agreeing['bbox'])
        # Disagreement keeps Tesseract's text; Florence's reading is only an alternative.
        self.assertEqual(words[2]['text'], '14712')
        self.assertEqual(words[2]['confidence'], 55.)
        self.assertEqual(words[2]['ocr_alternative'], '1472')
        # Nothing to keep in an empty cell: Florence's reading is a flagged proposal.
        self.assertEqual(results[1][5][0]['text'], '8/4')
        self.assertEqual(results[1][5][0]['confidence'], 0)
        self.assertEqual((stats['agreed'], stats['disagreed'], stats['proposed']), (1, 1, 1))

    def test_review_issue_names_both_readings(self):
        from packengine import source
        issue = source([dict(text='14712', confidence=55., ocr_alternative='1472',
                             x0=1, x1=2, top=1, bottom=2)], 1)
        self.assertTrue(any("'14712'→'1472'" in message for message in issue['issues']))

    def test_automatic_fallback_end_to_end(self):
        def weak(image, budget, psm=6, osd=False):
            budget.call()
            if osd:
                return 0
            return [dict(text='I2', confidence=42., bbox=[3, 4, 12, 15])]

        calls = []
        def florence(image, budget, psm=6):
            budget.call()
            calls.append(image.size)
            return [dict(text='12', confidence=0., bbox=[2, 3, 13, 16])]

        pages, tables, metrics = ocr.extract(
            self.pdf(self.image()), recognize=weak, fallback=florence,
            fallback_options=ocr.Options(max_calls=1))
        self.assertEqual(len(calls), 1)
        self.assertEqual(metrics['fallback']['attempted'], 1)
        self.assertEqual(metrics['fallback']['disagreed'], 1)
        self.assertGreater(metrics['fallback']['skipped'], 0)
        disputed = [w for w in pages[0]['words'] if w.get('ocr_alternative')]
        self.assertEqual([(w['text'], w['ocr_alternative']) for w in disputed], [('I2', '12')])
        self.assertTrue(all(w['text'] == 'I2' for w in pages[0]['words']))
        self.assertTrue(any('Florence-2 second opinion on 1' in w for w in metrics['warnings']))

        failing = lambda image, budget, psm=6: (_ for _ in ()).throw(RuntimeError('model missing'))
        pages, tables, metrics = ocr.extract(self.pdf(self.image()), recognize=weak, fallback=failing)
        self.assertTrue(all(w['text'] == 'I2' for w in pages[0]['words']))
        self.assertIn('model missing', metrics['fallback']['errors'][0])

    def test_fallback_and_cancel_limits(self):
        path = self.pdf(self.image(False))
        _, tables, metrics = ocr.extract(path, recognize=self.recognize)
        self.assertFalse(tables)
        self.assertEqual(metrics['pages'][0]['mode'], 'region_fallback')
        with self.assertRaisesRegex(RuntimeError, 'cancelled'):
            ocr.extract(path, cancel=lambda: True, recognize=self.recognize)
        with self.assertRaisesRegex(RuntimeError, 'pixel limit'):
            ocr.extract(path, ocr.Options(max_pixels=1), recognize=self.recognize)
        with self.assertRaisesRegex(RuntimeError, 'call limit'):
            ocr.extract(path, ocr.Options(max_calls=1), recognize=self.recognize)
        with self.assertRaisesRegex(ValueError, 'DPI'):
            ocr.Options(dpi=72)

    def test_program_export_preserves_geometry_confidence(self):
        from pdftotable import PDFToTable
        path = self.pdf(self.image())
        # PDFToTable passes its reader explicitly; Tesseract is the default one.
        with patch('tableocr.tesseract', self.recognize):
            converter = PDFToTable(path, pack_id='generic', table_ocr=True)
            rows = converter.extract_rows()
            output = converter.to_table(str(Path(path).with_suffix('.csv')))
            self.assertTrue(Path(output).is_file())
            fallback = PDFToTable(self.pdf(self.image(False)), pack_id='generic', table_ocr=True)
            self.assertTrue(fallback.extract_rows())
        self.assertTrue(rows)
        self.assertEqual(converter.bundle['ocr']['dpi'], 350)
        self.assertIn('confidence', converter.bundle['ocr_pages'][0]['words'][0])

    def test_missing_python_dependency(self):
        import builtins
        original = builtins.__import__
        def importing(name, *args, **kwargs):
            if name == 'cv2':
                raise ImportError('synthetic missing cv2')
            return original(name, *args, **kwargs)
        with patch('builtins.__import__', side_effect=importing):
            with self.assertRaisesRegex(RuntimeError, 'table-ocr'):
                ocr.dependencies()

    def test_worker_cancellation(self):
        import os
        import sys
        from pdftotable import _table_ocr_subprocess
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, 'cancelled'):
                _table_ocr_subprocess([sys.executable, '-c', 'import time; time.sleep(30)'],
                                      dict(os.environ), directory, lambda: True)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_missing_executable(self):
        with patch('tableocr.shutil.which', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'tesseract executable'):
                ocr.dependencies()

    def test_timeout_and_temporary_cleanup(self):
        budget = ocr.Budget(ocr.Options(timeout=.001))
        budget.deadline = 0
        with self.assertRaisesRegex(RuntimeError, 'timeout'):
            budget.check()
        with tempfile.TemporaryDirectory() as directory:
            with patch('tableocr.tempfile.tempdir', directory):
                with patch('tableocr.subprocess.Popen', side_effect=OSError('test')):
                    with self.assertRaises(OSError):
                        ocr.tesseract(self.image(), ocr.Budget(ocr.Options()))
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_digital_passthrough(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'digital.pdf')
            with self.fitz.open() as document:
                page = document.new_page()
                page.insert_text((30, 30), 'Header 12')
                document.save(path)
            pages, _, metrics = ocr.extract(path, recognize=lambda *a, **k: self.fail('OCR on digital'))
            self.assertEqual(metrics['calls'], 0)
            self.assertEqual([w['text'] for w in pages[0]['words']], ['Header', '12'])


    def test_faint_broken_local_matrix(self):
        # 350-DPI-sized scan: pale rules, darker text, short dropout gaps.
        image = self.Image.new('L', (2900, 3800), 248)
        draw = self.draw.Draw(image)
        for x in (300, 550, 800, 1050):
            for y in range(500, 1200, 70):
                draw.line((x, y, x, min(y + 65, 1200)), fill=205, width=2)
        for y in (500, 850, 1200):
            for x in range(300, 1050, 75):
                draw.line((x, y, min(x + 70, 1050), y), fill=205, width=2)
        for y in (600, 950):
            for x in (340, 590, 840):
                draw.text((x, y), '12', fill=20)
        stats = {}
        cells, _ = ocr.grid_regions(image, self.cv, self.np, stats)
        self.assertEqual(len(cells), 6)
        self.assertEqual(stats['detected_cells'], 6)

    def test_alignment_never_assigns_quantity_roles_or_invents_blanks(self):
        words = [dict(text=str(col + row), x0=col*40., x1=col*40.+10,
                      top=row*20., bottom=row*20.+10, ocr_role='quantity')
                 for row in range(4) for col in range(3)]
        stats = ocr.aligned_regions(words)
        self.assertEqual(stats, {'aligned_rows': 4, 'aligned_columns': 3})
        self.assertEqual(len(words), 12)
        self.assertTrue(all(w['ocr_role'] == 'header_or_unknown' for w in words))
        self.assertEqual(ocr.aligned_regions(words[:3])['aligned_rows'], 0)

    def test_text_only_is_not_ruled_grid(self):
        image = self.Image.new('L', (600, 480), 255)
        draw = self.draw.Draw(image)
        for y in range(40, 400, 40):
            for x in (40, 200, 360):
                draw.text((x, y), '12345', fill=0)
        self.assertEqual(ocr.grid_regions(image, self.cv, self.np)[0], [])

    def line_printer_page(self):
        """A 300-DPI-sized line-printer tally: '.' rules, ':' separators, values."""
        image = self.Image.new('L', (1300, 1000), 255)
        draw = self.draw.Draw(image)

        def dot(x, y):
            draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=0)

        for x in range(100, 1200, 30):  # dotted rows above and below the body
            dot(x, 120)
            dot(x, 820)
        for row in range(11):
            y = 160 + row * 55
            draw.rectangle((150, y - 15, 168, y + 16), fill=0)  # a width digit
            draw.rectangle((176, y - 16, 181, y), fill=0)  # inch mark: two strokes
            draw.rectangle((186, y - 16, 191, y), fill=0)
            for x in (250, 520):  # colon separators, one per line
                dot(x, y - 8)
                dot(x, y + 8)
            draw.rectangle((380, y - 15, 398, y + 16), fill=0)  # a count
            dot(700, y + 12)  # a decimal point, aligned down a price column
            draw.rectangle((708, y - 15, 726, y + 16), fill=0)
        for x in range(900, 1020, 30):  # an ellipsis in text
            dot(x, 900)
        return image

    def test_dotted_rules_are_erased_but_text_punctuation_stays(self):
        image = self.line_printer_page()
        cleaned, erased = ocr.erase_dotted_rules(image, self.cv, self.np, self.Image)
        pixels = self.np.array(cleaned)
        self.assertGreater(erased, 0)
        self.assertEqual(pixels[120, 100:1200].min(), 255)  # dotted rows
        self.assertEqual(pixels[820, 100:1200].min(), 255)
        self.assertEqual(pixels[140:780, 247:254].min(), 255)  # colon columns
        self.assertEqual(pixels[140:780, 517:524].min(), 255)
        for row in range(11):
            y = 160 + row * 55
            self.assertEqual(pixels[y + 12, 700], 0)  # decimal points
            self.assertEqual(pixels[y - 8, 178], 0)  # both inch-mark strokes
            self.assertEqual(pixels[y - 8, 188], 0)
            self.assertEqual(pixels[y, 160], 0)  # digits
            self.assertEqual(pixels[y, 390], 0)
        self.assertEqual(pixels[900, 900], 0)  # a short run of dots is text

    def test_pages_without_dotted_rules_are_untouched(self):
        image = self.line_printer_page()
        self.draw.Draw(image).rectangle((0, 100, 1300, 130), fill=255)
        self.draw.Draw(image).rectangle((0, 800, 1300, 840), fill=255)
        self.draw.Draw(image).rectangle((240, 0, 530, 1000), fill=255)
        cleaned, erased = ocr.erase_dotted_rules(image, self.cv, self.np, self.Image)
        self.assertEqual(erased, 0)
        self.assertIs(cleaned, image)

    def test_dotted_rows_alone_are_not_a_typed_table(self):
        # Dot leaders, or specks along a halftone band, without colon columns.
        image = self.line_printer_page()
        self.draw.Draw(image).rectangle((240, 0, 530, 1000), fill=255)
        cleaned, erased = ocr.erase_dotted_rules(image, self.cv, self.np, self.Image)
        self.assertEqual(erased, 0)
        self.assertIs(cleaned, image)


class StripOverlapTests(unittest.TestCase):
    @staticmethod
    def word(text, x0, top, x1, bottom, confidence, edge=False):
        word = dict(text=text, x0=x0, top=top, x1=x1, bottom=bottom, confidence=confidence)
        if edge:
            word['_strip_edge'] = True
        return word

    def test_a_cut_off_reading_never_beats_the_whole_line(self):
        whole = self.word('Thickness', 40, 164, 95, 173, 89)
        cut = self.word('1', 60, 164, 66, 168, 95, edge=True)  # top half only, but confident
        garbage = self.word('TYVD', 70, 163, 94, 168, 0, edge=True)
        kept = ocr._dedupe_overlapping([cut, whole, garbage])
        self.assertEqual([w['text'] for w in kept], ['Thickness'])

    def test_whole_readings_still_compete_on_confidence(self):
        weak = self.word('4/4', 100, 164, 120, 174, 60)
        strong = self.word('4/4', 101, 164, 121, 174, 92)
        apart = self.word('DENTON', 300, 165, 340, 172, 91)
        kept = ocr._dedupe_overlapping([weak, strong, apart])
        self.assertEqual([(w['text'], w['confidence']) for w in kept], [('4/4', 92), ('DENTON', 91)])

    def test_only_edges_inside_the_page_cut_words(self):
        words = [dict(text='top', bbox=[0, 0, 10, 9]), dict(text='bottom', bbox=[0, 691, 10, 700]),
                 dict(text='middle', bbox=[0, 300, 10, 309])]
        ocr._mark_strip_edges(words, cut_top=False, cut_bottom=True, height=700)
        self.assertEqual([w.get('strip_edge', False) for w in words], [False, True, False])


if __name__ == '__main__':
    unittest.main()
