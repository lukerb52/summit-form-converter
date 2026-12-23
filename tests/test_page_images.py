"""Page images for models (page_images): renders follow the page plan, regions zoom,
ignored regions are outlined, and every image fits its pixel budget."""
import io
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PIL import Image

import page_images
from pdforganizer import _load

try:
    import pymupdf
except ModuleNotFoundError:
    import fitz as pymupdf


def _pixels(picture):
    image = Image.open(io.BytesIO(picture.data))
    image.load()
    return image.convert('RGB')


def _count(image, colour, box=None, tolerance=40):
    """Pixels of ``image`` (inside ``box``) within ``tolerance`` of ``colour``."""
    crop = image.crop(box) if box else image
    pixels = crop.get_flattened_data() if hasattr(crop, 'get_flattened_data') else crop.getdata()
    return sum(1 for pixel in pixels
               if all(abs(channel - want) <= tolerance for channel, want in zip(pixel, colour)))


class PageImageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def make_pdf(self, name='pages.pdf', pages=('A', 'B', 'C'), size=(612, 792), rotate=0):
        path = self.folder / name
        document = pymupdf.open()
        for label in pages:
            page = document.new_page(width=size[0], height=size[1])
            page.insert_text((72, 100), f'Page {label} heading', fontsize=18)
            page.insert_text((72, 200), f'Total {label} 1234', fontsize=11)
            if rotate:
                page.set_rotation(rotate)
        document.save(path)
        document.close()
        return path

    def test_staged_pages_follow_the_plan(self):
        path = self.make_pdf()
        before = path.read_bytes()
        a, _b, c = _load(path)
        # C turned a quarter clockwise, then A twice (once turned upside down); B dropped.
        plan = (type(c)(c.source, c.index, 90), a, type(a)(a.source, a.index, 180))
        with page_images.Pages.from_plan(plan) as pages:
            self.assertEqual((len(pages), pages.kind), (3, 'staged'))
            first, second, third = pages.render(1), pages.render(2), pages.render(3)
            self.assertGreater(first.width, first.height)       # turned: landscape
            self.assertLess(second.width, second.height)
            self.assertEqual((third.width, third.height), (second.width, second.height))
            self.assertIn('Page C heading', pages.text(1))
            self.assertIn('Page A heading', pages.text(2))
            self.assertEqual(pages.info(1), {'page': 1, 'width_pt': 792.0, 'height_pt': 612.0,
                                             'file': 'pages.pdf', 'file_page': 3, 'turn': 90})
            self.assertEqual(pages.info(2)['file_page'], 1)
            self.assertNotIn('turn', pages.info(2))
            # The same page shown twice keeps each entry's own turn.
            self.assertEqual(pages.info(3)['width_pt'], 612.0)
            self.assertLess(pages.render(2).width, pages.render(2).height)
            for picture in (first, second, third):
                self.assertEqual(picture.mime, 'image/jpeg')
                self.assertLessEqual(picture.width * picture.height, page_images.PAGE_PIXELS * 1.01)
                self.assertEqual(_pixels(picture).size, (picture.width, picture.height))
            with self.assertRaisesRegex(ValueError, 'no page 4'):
                pages.render(4)
        self.assertEqual(path.read_bytes(), before)  # nothing is ever written

    def test_upside_down_page_reads_the_right_way_up(self):
        path = self.make_pdf(pages=('A',))
        (a,) = _load(path)
        with page_images.Pages.from_plan((type(a)(a.source, a.index, 180),)) as pages:
            image = _pixels(pages.render(1))
        # The heading is near the top of the page; turned 180° it lands near the bottom.
        top = _count(image, (0, 0, 0), (0, 0, image.width, image.height // 2), tolerance=90)
        bottom = _count(image, (0, 0, 0), (0, image.height // 2, image.width, image.height), tolerance=90)
        self.assertGreater(bottom, top)

    def test_regions_zoom_in_and_outline_the_cell(self):
        path = self.make_pdf(pages=('A',))
        with page_images.Pages.from_file(path) as pages:
            word = [72, 188, 150, 204]  # around "Total A 1234"
            picture, box, dpi = pages.region(1, [40, 170, 260, 230], outline=word)
            self.assertEqual((picture.mime, dpi), ('image/png', page_images.MAX_DPI))
            self.assertEqual(box, [40.0, 170.0, 260.0, 230.0])
            image = _pixels(picture)
            self.assertAlmostEqual(image.width, 220 * dpi / 72, delta=1)
            self.assertAlmostEqual(image.height, 60 * dpi / 72, delta=1)
            self.assertGreater(_count(image, page_images.OUTLINE), 100)
            self.assertIn('1234', pages.words(1, [60, 180, 200, 210]))
            whole, _box, page_dpi = pages.region(1, [0, 0, 612, 792])
            self.assertLess(page_dpi, page_images.MAX_DPI)
            self.assertLessEqual(whole.width * whole.height, page_images.REGION_PIXELS * 1.02)
            with self.assertRaisesRegex(ValueError, 'outside page 1'):
                pages.region(1, [700, 800, 900, 900])

    def test_rotated_pdf_pages_use_boxes_as_shown(self):
        path = self.make_pdf(pages=('A',), rotate=90)
        with page_images.Pages.from_file(path) as pages:
            width, height = pages.size(1)
            self.assertEqual((width, height), (792, 612))
            # "Page A heading" sits at x 72-..., y ~100 unrotated: shown at the right edge.
            shown = pymupdf.Rect(60, 80, 300, 110) * pymupdf.Matrix(0, 1, -1, 0, 792, 0)
            self.assertIn('heading', pages.words(1, list(shown)))

    def test_ignored_regions_are_outlined_and_labelled(self):
        path = self.make_pdf(pages=('A', 'B'))
        regions = [{'page': 1, 'kind': 'ignore', 'bbox': [100, 300, 400, 500]}]
        with page_images.Pages.from_file(path, ignore_regions=regions) as pages:
            plain, marked = _pixels(pages.render(1)), _pixels(pages.render(2))
            zoom = marked.width / 612
            inside = (round(90 * zoom), round(290 * zoom), round(410 * zoom), round(510 * zoom))
            self.assertEqual(_count(plain, page_images.IGNORED), 0)
            self.assertGreater(_count(marked, page_images.IGNORED, inside), 200)
            region, _box, _dpi = pages.region(2, [50, 250, 450, 550])
            self.assertGreater(_count(_pixels(region), page_images.IGNORED), 200)

    def test_large_pages_stay_within_the_budget(self):
        path = self.make_pdf(pages=('A',), size=(3000, 4200))
        with page_images.Pages.from_file(path) as pages:
            picture = pages.render(1)
            self.assertLessEqual(picture.width * picture.height, page_images.PAGE_PIXELS * 1.01)
            self.assertLessEqual(max(picture.width, picture.height), page_images.PAGE_LONG_EDGE)


if __name__ == '__main__':
    unittest.main()
