"""Pages of the open document as images and text, for a language model to look at.

A model looks at the pages Summit reads. Before extraction, and after the page plan
changes, that is the staged plan of the Organize PDF step: its order, rotations, and
dropped and added pages. Otherwise it is the PDF the tables were read from, the one
whose page numbers and boxes the cells' PDF sources use. Pages go out as rendered
images, never as the PDF file, so its metadata, attachments and hidden layers stay
behind. Regions marked "ignore" in Check sources are outlined and labelled.

Sizes suit vision models. A page is at most about 1.15 megapixels: Claude reads that
without scaling (about 1,500 tokens), and OpenAI models tile it into four. A zoomed
region gets the most detail that fits the same budget, up to 400 DPI, for small
print and digits.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
import io
import math
from pathlib import Path
import re

PAGE_PIXELS = 1_150_000
PAGE_LONG_EDGE = 1568
REGION_PIXELS = 1_150_000
MAX_DPI = 400
MIN_DPI = 36
TEXT_CHARS = 4000
OUTLINE = (220, 38, 38)     # the cell asked about
IGNORED = (234, 88, 12)     # a region extraction ignores
IGNORED_LABEL = 'ignored for extraction'
_CACHE_SIZE = 48
_cache: OrderedDict = OrderedDict()


def _fitz():
    try:
        import pymupdf
    except ModuleNotFoundError:
        import fitz as pymupdf
    return pymupdf


@dataclass(frozen=True)
class Picture:
    """An encoded image and what it shows."""
    data: bytes
    mime: str
    width: int
    height: int
    label: str

    def describe(self):
        return {'label': self.label, 'mime': self.mime, 'width': self.width, 'height': self.height,
                'bytes': len(self.data)}


@dataclass(frozen=True)
class _Entry:
    key: object     # the source document, for caching (an entry keeps it alive)
    opener: object  # () -> an open PyMuPDF document
    index: int      # 0-based page in that document
    turn: int       # clockwise rotation added, in degrees
    file: str


class Pages:
    """Pages to show, numbered from 1. Close it after use (or use ``with``)."""

    def __init__(self, entries, *, kind, ignore=None):
        self.entries = list(entries)
        self.kind = kind              # 'staged' or 'extracted'
        self._ignore = ignore or {}   # page number -> [box in displayed points]
        self._docs = {}
        self._rotations = {}

    @classmethod
    def from_file(cls, path, *, ignore_regions=()):
        """Every page of the PDF at ``path``, as stored. ``ignore_regions`` are
        Check sources regions ({'page': 0-based, 'bbox': points}) to outline."""
        fitz = _fitz()
        path = Path(path).resolve()
        stat = path.stat()
        key = ('file', str(path), stat.st_size, stat.st_mtime_ns)
        with fitz.open(str(path)) as doc:
            count = len(doc)
        ignore = {}
        for region in ignore_regions or ():
            page, box = region.get('page'), region.get('bbox')
            if type(page) is int and 0 <= page < count and isinstance(box, (list, tuple)) and len(box) == 4:
                ignore.setdefault(page + 1, []).append([float(value) for value in box])
        return cls([_Entry(key, lambda: fitz.open(str(path)), index, 0, path.name) for index in range(count)],
                   kind='extracted', ignore=ignore)

    @classmethod
    def from_plan(cls, plan):
        """The staged pages of the Organize PDF step (``PageOrganizer.plan()``),
        rendered as extraction will read them. Nothing is written."""
        return cls([_Entry(('plan', page.source), page.source.open, page.index, page.turn,
                           page.source.path.name) for page in plan], kind='staged')

    def __len__(self):
        return len(self.entries)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        for doc in self._docs.values():
            doc.close()
        self._docs.clear()

    def _entry(self, number):
        if type(number) is not int or not 1 <= number <= len(self.entries):
            raise ValueError(f'There is no page {number}: the pages are 1-{len(self.entries)}.'
                             if self.entries else 'There are no pages.')
        return self.entries[number - 1]

    def _page(self, number):
        entry = self._entry(number)
        doc = self._docs.get(entry.key)
        if doc is None:
            doc = self._docs[entry.key] = entry.opener()
        page = doc[entry.index]
        # Plan pages share one in-memory document, so set each page's turn afresh.
        original = self._rotations.setdefault((entry.key, entry.index), page.rotation)
        if page.rotation != (original + entry.turn) % 360:
            page.set_rotation((original + entry.turn) % 360)
        return page

    def info(self, number):
        """The page's number, size in points (as shown, after rotation) and origin."""
        entry, page = self._entry(number), self._page(number)
        info = {'page': number, 'width_pt': round(page.rect.width, 1), 'height_pt': round(page.rect.height, 1)}
        if self.kind == 'staged':
            info.update(file=entry.file, file_page=entry.index + 1)
            if entry.turn:
                info['turn'] = entry.turn
        return info

    def size(self, number):
        rect = self._page(number).rect
        return rect.width, rect.height

    def text(self, number, limit=TEXT_CHARS):
        """The page's text layer ('' for a scan without one), at most ``limit`` characters."""
        text = self._page(number).get_text('text')
        text = re.sub(r'[ \t]+\n', '\n', text)
        text = re.sub(r'\n{3,}', '\n\n', text).strip()
        return text[:limit] + ('…' if len(text) > limit else '')

    def words(self, number, box):
        """Text-layer words inside ``box`` (points, as shown), in reading order."""
        fitz = _fitz()
        page = self._page(number)
        # Text positions are on the unrotated page; boxes are as shown.
        clip = fitz.Rect(box) * page.derotation_matrix
        return ' '.join(word[4] for word in page.get_text('words', clip=clip, sort=True))

    def fraction_box(self, number, left, top, right, bottom):
        """A box given as fractions of the page (0 = left/top edge, 1 = right/bottom), in points."""
        width, height = self.size(number)
        return [left * width, top * height, right * width, bottom * height]

    def render(self, number, *, pixels=PAGE_PIXELS, long_edge=PAGE_LONG_EDGE):
        """Page ``number`` as a JPEG of at most ``pixels`` pixels and ``long_edge`` on its
        longer side, with ignored regions outlined."""
        entry = self._entry(number)
        boxes = self._ignore.get(number, [])
        label = f'Page {number} of {len(self.entries)}'
        key = ('page', entry.key, entry.index, entry.turn, pixels, long_edge, repr(boxes))
        cached = _cache.get(key)
        if cached is not None:
            _cache.move_to_end(key)
            return replace(cached, label=label)
        fitz = _fitz()
        page = self._page(number)
        width, height = page.rect.width, page.rect.height
        zoom = min(math.sqrt(pixels / max(1.0, width * height)), long_edge / max(1.0, width, height), MAX_DPI / 72)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False, colorspace=fitz.csRGB)
        if boxes:
            marks = [([value * zoom for value in box], IGNORED, IGNORED_LABEL) for box in boxes]
            data = _encode(pix, marks, 'jpeg')
        else:
            data = pix.tobytes('jpeg', jpg_quality=80)
        picture = Picture(data, 'image/jpeg', pix.width, pix.height, label)
        _cache[key] = picture
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
        return picture

    def region(self, number, box, *, dpi=None, outline=None, label=''):
        """A zoomed image of ``box`` ([x0, y0, x1, y1] in points, as shown) on page
        ``number``: at ``dpi``, or by default the most detail that fits REGION_PIXELS,
        never above MAX_DPI. ``outline`` is a box to outline in red. Returns
        (Picture, the box rendered (clipped to the page), the DPI used)."""
        fitz = _fitz()
        page = self._page(number)
        width, height = page.rect.width, page.rect.height
        x0, x1 = sorted(min(width, max(0.0, float(value))) for value in (box[0], box[2]))
        y0, y1 = sorted(min(height, max(0.0, float(value))) for value in (box[1], box[3]))
        if x1 - x0 < 1 or y1 - y0 < 1:
            raise ValueError(f'The box is empty or outside page {number} '
                             f'({width:.0f} × {height:.0f} points).')
        most = math.sqrt(REGION_PIXELS / ((x1 - x0) * (y1 - y0))) * 72
        dpi = max(MIN_DPI, min(MAX_DPI, most, dpi or MAX_DPI))
        zoom = dpi / 72
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=fitz.Rect(x0, y0, x1, y1),
                              alpha=False, colorspace=fitz.csRGB)

        def local(rect):
            return [(rect[0] - x0) * zoom, (rect[1] - y0) * zoom, (rect[2] - x0) * zoom, (rect[3] - y0) * zoom]

        marks = [(local(ignored), IGNORED, IGNORED_LABEL) for ignored in self._ignore.get(number, [])
                 if ignored[0] < x1 and ignored[2] > x0 and ignored[1] < y1 and ignored[3] > y0]
        if outline is not None:
            marks.append((local(outline), OUTLINE, ''))
        kind = 'png' if pix.width * pix.height <= 700_000 else 'jpeg'
        data = _encode(pix, marks, kind)
        picture = Picture(data, f'image/{kind}', pix.width, pix.height,
                          label or f'Page {number}, box {x0:.0f},{y0:.0f}–{x1:.0f},{y1:.0f} pt at {dpi:.0f} DPI')
        return picture, [round(value, 1) for value in (x0, y0, x1, y1)], round(dpi)


def _encode(pix, marks, kind):
    """Encode ``pix`` as PNG or JPEG with ``marks`` [(box in pixels, colour, label)] drawn."""
    from PIL import Image, ImageDraw, ImageFont
    image = Image.frombytes('RGB', (pix.width, pix.height), pix.samples)
    if marks:
        draw = ImageDraw.Draw(image)
        line = max(2, round(min(image.size) / 300))
        try:
            font = ImageFont.load_default(size=max(12, round(min(image.size) / 60)))
        except TypeError:  # Pillow before 10.1
            font = ImageFont.load_default()
        for (x0, y0, x1, y1), colour, text in marks:
            draw.rectangle((x0, y0, x1, y1), outline=colour, width=line)
            if text:
                left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
                at = (max(0, x0), max(0, y0 - (bottom - top) - 2 * line) if y0 > bottom - top else y0 + line)
                draw.rectangle((at[0], at[1], at[0] + right - left + 2 * line, at[1] + bottom - top + line),
                               fill=colour)
                draw.text((at[0] + line - left, at[1] - top), text, fill=(255, 255, 255), font=font)
    out = io.BytesIO()
    if kind == 'png':
        image.save(out, 'PNG', optimize=True)
    else:
        image.save(out, 'JPEG', quality=80, optimize=True)
    return out.getvalue()
