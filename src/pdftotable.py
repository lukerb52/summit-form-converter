# pdftotable.py
import os
import json
import re
import shutil
import signal
import subprocess
import sys
from contextlib import contextmanager
from PyQt6.QtCore import QThread, pyqtSignal
from threading import Event
from processcontrol import run_process

# Printed by the child process so the parent can find the output path among other output.
_RESULT_PREFIX = "SUMMIT_TABLE_OUTPUT="


class CamelotThread(QThread):
    # Runs the extractor in a child process (driven from a thread so the GUI stays responsive).
    # Camelot's native stack (pdfium, OpenCV, Ghostscript) can segfault on some PDFs;
    # isolating it means a crash becomes an error message instead of killing the app.
    result_ready = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, input_path, filetype="csv", pack_id="auto", profile_id=None,
                 table_ocr=False, ocr_dpi=350, ignore_regions=None, florence_model_dir=None,
                 florence_fallback=False, tesseract_reread=True, pack_options=None):
        super().__init__()
        self.input_path = input_path
        self.filetype = filetype
        self.pack_id = pack_id
        self.profile_id = profile_id
        self.table_ocr = table_ocr
        self.ocr_dpi = ocr_dpi
        self.ignore_regions = ignore_regions or []
        self.florence_model_dir = florence_model_dir
        self.florence_fallback = florence_fallback
        self.tesseract_reread = tesseract_reread
        self.pack_options = dict(pack_options or {})
        self._cancelled = Event()

    def cancel(self):
        """Request cancellation; observe error/finished and wait(), never terminate()."""
        self._cancelled.set()
        self.requestInterruption()

    def _should_cancel(self):
        return self._cancelled.is_set() or self.isInterruptionRequested()

    def run(self):
        try:
            self.result_ready.emit(extract_in_subprocess(
                self.input_path, self.filetype, self.pack_id, self.profile_id,
                self.table_ocr, self.ocr_dpi, cancel=self._should_cancel,
                ignore_regions=self.ignore_regions,
                florence_model_dir=self.florence_model_dir,
                florence_fallback=self.florence_fallback,
                tesseract_reread=self.tesseract_reread,
                pack_options=self.pack_options))
        except Exception as e:
            self.error.emit(str(e))


WORKER_FLAG = '--summit-extract-worker'


def worker_command(*args):
    """Command that runs the extraction child.

    In a PyInstaller build sys.executable is Summit itself, not Python, so the
    child is the same executable with a worker flag (handled before Qt starts).
    """
    if getattr(sys, 'frozen', False):
        return [sys.executable, WORKER_FLAG, *args]
    return [sys.executable, os.path.abspath(__file__), *args]


def _mode_argument(table_ocr):
    """The worker's text-recognition argument for a mode setting."""
    from tableocr import AUTO_RECOGNITION, FLORENCE_RECOGNITION
    if table_ocr in (AUTO_RECOGNITION, FLORENCE_RECOGNITION):
        return table_ocr
    return 'table' if table_ocr else 'whole'


def _mode_from_argument(value):
    """Parse that argument back, defaulting to whole-page as before."""
    from tableocr import AUTO_RECOGNITION, FLORENCE_RECOGNITION
    if value in (AUTO_RECOGNITION, FLORENCE_RECOGNITION):
        return value
    return value == 'table'


# The model folder reaches the child through its environment, so the worker's
# positional command line stays exactly as older callers expect.
FLORENCE_MODEL_ENV = 'SUMMIT_FLORENCE_MODEL'
# Florence-2 reads one region in roughly 15-20 s on a CPU, against well under a
# second for Tesseract, so it needs its own (much larger) time limits.
FLORENCE_CALL_TIMEOUT = 120
FLORENCE_TIMEOUT = 3600


# Automatic second opinion: at most this many uncertain words per document go to
# Florence (each ~5-7 s for a word crop on a CPU). Bare numbers are sent first.
FALLBACK_MAX_CELLS = 60
FALLBACK_ENV = 'SUMMIT_FLORENCE_FALLBACK'
# Automatic Tesseract re-read of uncertain words is on unless this is '0'.
REREAD_ENV = 'SUMMIT_TESSERACT_REREAD'


def _table_ocr_timeout(table_ocr, attempts, fallback=False):
    from tableocr import FLORENCE_RECOGNITION
    if table_ocr == FLORENCE_RECOGNITION:
        return FLORENCE_TIMEOUT + 120  # model loading and pack extraction
    extra = FALLBACK_MAX_CELLS * FLORENCE_CALL_TIMEOUT // 4 + 120 if fallback else 0
    # The automatic Tesseract re-read adds up to about a minute per resolution.
    return 240 * max(1, attempts) + (extra + 300) * max(1, attempts)


def extract_in_subprocess(pdf_path, filetype="csv", pack_id="auto", profile_id=None,
                          table_ocr=False, ocr_dpi=350, cancel=None, ignore_regions=None,
                          florence_model_dir=None, florence_fallback=False, tesseract_reread=True,
                          pack_options=None):
    """Run PDFToTable.to_table in a separate Python process and return the output path."""
    env = dict(os.environ)
    env[REREAD_ENV] = '1' if tesseract_reread else '0'
    from packengine import PACK_OPTIONS_ENV
    env[PACK_OPTIONS_ENV] = json.dumps(pack_options or {})
    env.setdefault("MPLBACKEND", "Agg")  # never let matplotlib touch the GUI's display
    # The worker's stderr ends up in the error the user sees, so keep library
    # noise out of it: camelot's "No tables found in table area", and notices
    # such as PyMuPDF's FutureWarning about its legacy fitz name.
    env["PYTHONWARNINGS"] = "ignore::UserWarning,ignore::FutureWarning"
    from tableocr import AUTO_DPI, AUTO_RECOGNITION, DPI_CHOICES, FLORENCE_DPI, FLORENCE_RECOGNITION
    if table_ocr == FLORENCE_RECOGNITION:
        if not florence_model_dir:
            raise ValueError('Florence-2 OCR needs a local model folder.')
        # Offline only: never let Transformers reach for the network.
        env.update({FLORENCE_MODEL_ENV: os.path.abspath(florence_model_dir),
                    'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1'})
        if ocr_dpi == AUTO_DPI:
            ocr_dpi = FLORENCE_DPI
    elif florence_fallback:
        if not florence_model_dir:
            raise ValueError('Florence-2 fallback needs a local model folder.')
        env.update({FLORENCE_MODEL_ENV: os.path.abspath(florence_model_dir), FALLBACK_ENV: '1',
                    'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1'})
    fallback = bool(florence_fallback) and table_ocr != FLORENCE_RECOGNITION
    command = worker_command(str(pdf_path), filetype, pack_id, profile_id or '-',
                             _mode_argument(table_ocr), str(ocr_dpi))
    resolutions = len(DPI_CHOICES) if ocr_dpi == AUTO_DPI else 1
    # Auto recognition runs the table-aware sweep plus one whole-page pass.
    attempts = resolutions + 1 if table_ocr == AUTO_RECOGNITION else resolutions
    if ignore_regions:
        command.append(json.dumps(ignore_regions))
    if getattr(sys, 'frozen', False):
        import tempfile
        with tempfile.TemporaryDirectory(prefix='summit-worker-') as scratch:
            result_path = os.path.join(scratch, 'result.json')
            command.extend(['--summit-worker-result', result_path])
            if table_ocr:
                return _table_ocr_subprocess(command, env, scratch, cancel,
                                             result_path=result_path,
                                             timeout=_table_ocr_timeout(table_ocr, attempts, fallback))
            proc = run_process(command, env=env, cancel=cancel, label='Table extraction')
            return _extraction_result(_worker_reply(proc, result_path))
    if table_ocr:
        import tempfile
        with tempfile.TemporaryDirectory(prefix='summit-ocr-worker-') as scratch:
            return _table_ocr_subprocess(command, env, scratch, cancel,
                                         timeout=_table_ocr_timeout(table_ocr, attempts, fallback))
    else:
        proc = run_process(command, env=env, cancel=cancel, label='Table extraction')
    return _extraction_result(proc)


def _worker_reply(proc, result_path):
    """Turn the bounded worker reply into the same result contract as stdout."""
    try:
        with open(result_path, encoding='utf-8') as stream:
            reply = json.loads(stream.read(128 * 1024))
        if not isinstance(reply, dict):
            raise ValueError('reply is not an object')
    except (OSError, ValueError) as exc:
        return subprocess.CompletedProcess(proc.args, proc.returncode or 1, proc.stdout or '',
                                           f'Extraction worker did not return a valid result: {exc}')
    if proc.returncode == 0 and isinstance(reply.get('output'), str):
        return subprocess.CompletedProcess(proc.args, 0, _RESULT_PREFIX + reply['output'], proc.stderr or '')
    return subprocess.CompletedProcess(proc.args, proc.returncode or 1, proc.stdout or '',
                                       str(reply.get('error', proc.stderr or 'Unknown worker error')))


def _table_ocr_subprocess(command, env, scratch, cancel, result_path=None, timeout=240):
    env = dict(env, TMPDIR=scratch, TEMP=scratch, TMP=scratch)
    # Comparing every scan resolution is genuinely N times the OCR work, so the
    # budget has to grow with it; otherwise Auto would time out on a long
    # document that any single resolution finishes comfortably (_table_ocr_timeout).
    proc = run_process(command, env=env, cancel=cancel, timeout=timeout,
                       label='Table OCR extraction')
    return _extraction_result(_worker_reply(proc, result_path) if result_path else proc)


def _extraction_result(proc):
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(_RESULT_PREFIX) and proc.returncode == 0:
            return line[len(_RESULT_PREFIX):]

    details = (proc.stderr.strip() or proc.stdout.strip()).splitlines()[-8:]
    if proc.returncode < 0:
        try:
            name = signal.Signals(-proc.returncode).name
        except ValueError:
            name = f"signal {-proc.returncode}"
        message = (
            f"The table extractor crashed ({name}) while reading this PDF. "
            "This is a bug in camelot's native PDF libraries, not in your file; "
            "try running OCR on it first or re-exporting it as a new PDF."
        )
    else:
        message = f"Table extraction failed (exit code {proc.returncode})."
    if details:
        message += "\n\n" + "\n".join(details)
    raise RuntimeError(message)


# --- pure helpers (list-of-lists of str; unit-testable without camelot/pandas) ---

_NUMBER = re.compile(r"[-+$]?[\d,.]*\d[\d,.%]*")


def _norm_cell(value) -> str:
    """Collapse internal newlines and whitespace runs; None becomes ''."""
    if value is None:
        return ""
    return " ".join(str(value).split())


def rows_from_table(raw) -> list[list[str]]:
    return [[_norm_cell(cell) for cell in row] for row in raw]


def filled_ratio(rows) -> float:
    cells = [cell for row in rows for cell in row]
    if not cells:
        return 0.0
    return sum(1 for cell in cells if cell) / len(cells)


def is_real_table(rows, min_rows=2, min_cols=2) -> bool:
    """Reject the tiny or mostly-empty 'tables' camelot sometimes hallucinates."""
    rows = [row for row in rows if any(cell for cell in row)]
    if len(rows) < min_rows:
        return False
    if max(len(row) for row in rows) < min_cols:
        return False
    return filled_ratio(rows) >= 0.25


def table_score(rows, accuracy=100.0) -> float:
    """Rank one extraction: engine accuracy, weighted by real content and density."""
    filled = sum(1 for row in rows for cell in row if cell)
    return (accuracy / 100.0) * filled * filled_ratio(rows)


def merge_tables(tables) -> list[list[str]]:
    """Pad every table to a common width, then drop all-empty rows and columns."""
    width = max((len(row) for rows in tables for row in rows), default=0)
    merged = []
    for rows in tables:
        for row in rows:
            padded = list(row) + [""] * (width - len(row))
            if any(padded):
                merged.append(padded)
    keep = [i for i in range(width) if any(row[i] for row in merged)]
    return [[row[i] for i in keep] for row in merged]


def looks_like_header(row) -> bool:
    """A header row is mostly filled and mostly non-numeric."""
    filled = [cell for cell in row if cell]
    if len(filled) < max(1, len(row) // 2):
        return False
    numeric = sum(1 for cell in filled if _NUMBER.fullmatch(cell))
    return numeric <= len(filled) // 2


def rows_look_tabular(rows) -> bool:
    """True when a reasonable share of rows have 2+ filled cells — a plain
    paragraph PDF should not masquerade as a one-column table."""
    multi = sum(1 for row in rows if len([cell for cell in row if cell]) > 1)
    return bool(rows) and multi >= max(2, len(rows) // 4)


def split_layout_text(text) -> list[list[str]]:
    """pdftotext-layout style: split lines on runs of 2+ spaces into columns."""
    rows = [re.split(r"\s{2,}", line.strip()) for line in text.splitlines() if line.strip()]
    return rows if rows_look_tabular(rows) else []


def _median(values, default=0.0):
    values = sorted(values)
    return values[len(values) // 2] if values else default


def grid_from_chars(chars, gap_factor=1.8) -> list[list[str]]:
    """Cluster character boxes (x0, x1, y0, y1, text) into a row/column grid.

    Pure geometry: rows by vertical overlap, cells by horizontal gaps wider
    than ~2 characters, columns by aligning cell start positions across rows.
    This recovers tables from PDFs (notably OCR text layers) whose text
    extraction loses all layout.
    """
    chars = [c for c in chars if c[4].strip()]
    if not chars:
        return []
    char_w = _median([x1 - x0 for x0, x1, _, _, _ in chars], 5.0) or 5.0
    y_tol = 0.5 * (_median([y1 - y0 for _, _, y0, y1, _ in chars], 8.0) or 8.0)

    # Rows: top-to-bottom, grouping characters whose vertical centers are close.
    rows = []  # [y_center, [char, ...]]
    for char in sorted(chars, key=lambda c: -(c[2] + c[3]) / 2):
        y_center = (char[2] + char[3]) / 2
        if rows and abs(rows[-1][0] - y_center) <= y_tol:
            rows[-1][1].append(char)
        else:
            rows.append([y_center, [char]])

    # Cells: split each row where the horizontal gap exceeds ~2 characters.
    rows_cells = []  # per row: [x0, x1, text]
    for _, row in rows:
        row.sort(key=lambda c: c[0])
        cells = []
        for x0, x1, _, _, text in row:
            if cells and x0 - cells[-1][1] <= gap_factor * char_w:
                if x0 - cells[-1][1] > 0.35 * char_w:
                    cells[-1][2] += " "
                cells[-1][2] += text
                cells[-1][1] = max(cells[-1][1], x1)
            else:
                cells.append([x0, x1, text])
        rows_cells.append(cells)

    # Columns: align cell start positions across rows into shared bins.
    tolerance = max(1.5 * char_w, 6.0)
    bins = []
    for start in sorted(cell[0] for cells in rows_cells for cell in cells):
        if bins and start - bins[-1][-1] <= tolerance:
            bins[-1].append(start)
        else:
            bins.append([start])
    centers = [sum(b) / len(b) for b in bins]

    grid = []
    for cells in rows_cells:
        out = [""] * len(centers)
        for x0, _, text in cells:
            index = min(range(len(centers)), key=lambda i: abs(centers[i] - x0))
            out[index] = f"{out[index]} {text}".strip() if out[index] else text
        grid.append([_norm_cell(cell) for cell in out])
    return grid



def _pdf_has_text(path):
    """True when every page already carries extractable text."""
    import pymupdf
    with pymupdf.open(str(path)) as document:
        return all(page.get_text('words') for page in document)


@contextmanager
def _text_layer(path):
    """Yield a copy carrying a text layer, OCR-ing the scan only if it lacks one.

    This is the whole-page branch of the comparison, run inside the extraction
    worker so both recognition modes are judged on the same document by the
    same scoring. --skip-text keeps any pages that already have real text.
    """
    if _pdf_has_text(path):
        yield str(path)
        return
    if not shutil.which('ocrmypdf'):
        raise RuntimeError('whole-page OCR needs the external ocrmypdf executable')
    import tempfile
    with tempfile.TemporaryDirectory(prefix='summit-wholepage-') as scratch:
        target = os.path.join(scratch, 'whole-page.pdf')
        proc = run_process(['ocrmypdf', '--skip-text', str(path), target],
                           timeout=240, label='Whole-page OCR')
        if proc.returncode != 0 or not os.path.exists(target):
            raise RuntimeError((proc.stderr or 'ocrmypdf failed').strip().splitlines()[-1])
        yield target


def _collapse_failures(failures):
    """Group identical reasons; repeating one cause per attempt buries it."""
    reasons = {}
    for label, message in failures:
        reasons.setdefault(message, []).append(label)
    return [f"{', '.join(labels)} failed: {message}" for message, labels in reasons.items()]


def _review_issues(bundle):
    """Every review note in a recognized bundle's primary sheet, flattened."""
    if not bundle or bundle.get('kind') == 'generic':
        return []
    sheet = bundle.get('primary_sheet')
    schema = (bundle.get('schemas') or {}).get(sheet) or []
    ids = [column.get('id') for column in schema]
    if 'review' not in ids or sheet not in bundle.get('sheets', {}):
        return []
    index = ids.index('review')
    notes = []
    for row in bundle['sheets'][sheet][1:]:
        if index < len(row) and row[index]:
            notes.extend(part for part in str(row[index]).split(' • ') if part)
    return notes


def _ocr_score(attempt):
    """Rank one resolution's result. Later tuple entries break earlier ties.

    Recognition comes first because a pack-shaped result is the only one whose
    numbers were checked at all. Reconciled totals come next: a mismatch means
    a row was misread or dropped outright, which is the failure that matters
    most on a scan, and it outranks row count so a confident wrong answer
    cannot beat an honest one.
    """
    bundle = attempt['bundle']
    notes = _review_issues(bundle)
    recognized = bool(bundle) and bundle.get('kind') != 'generic'
    mismatched = any('mismatch' in note.casefold() for note in notes)
    return (recognized, not mismatched, attempt['rows'], -len(notes), -attempt['dpi'])


class PDFToTable:
    # Convert a PDF file to a table using a cascade of extractors:
    # camelot (lattice + stream, best-scoring flavor wins) -> pdfplumber ->
    # whitespace-layout text splitting. Works best with text-based PDFs
    # (OCR runs upstream for scanned ones).

    def __init__(self, pdf_path, pack_id='auto', profile_id=None, table_ocr=False, ocr_dpi=350,
                 ignore_regions=None):
        self.pdf_path = str(pdf_path)
        self.pack_id = pack_id
        self.profile_id = profile_id
        self.bundle = None
        from tableocr import AUTO_DPI, AUTO_RECOGNITION, FLORENCE_DPI, FLORENCE_RECOGNITION
        if table_ocr == AUTO_RECOGNITION and not ignore_regions:
            self.table_ocr = AUTO_RECOGNITION
        elif table_ocr == FLORENCE_RECOGNITION:
            # Florence is table-aware OCR with another reader, masks included.
            self.table_ocr = FLORENCE_RECOGNITION
            if ocr_dpi == AUTO_DPI:
                ocr_dpi = FLORENCE_DPI
        else:
            # Masked regions force table-aware OCR: a text layer beneath a
            # white box must never be trusted, whatever the mode asked for.
            self.table_ocr = bool(table_ocr or ignore_regions)
        self.ocr_dpi = ocr_dpi
        self.ocr_dpi_used = None
        self.ignore_regions = ignore_regions or []
        self._florence = None
        if not os.path.exists(pdf_path):
            raise FileNotFoundError(f"PDF not found: {pdf_path}")

    # --- extraction engines; each returns a list of row-tables, or None ---

    def _camelot_tables(self):
        """Run camelot's parsers and keep whichever scores better overall.

        Heuristic flavors (lattice, stream) always compete. The neural
        flavor="ml" (Table Transformer, via `pip install "camelot-py[ml]"`)
        is tried only when the heuristic result is missing or mediocre —
        it is far better on borderless/scanned tables but much slower.
        """
        try:
            import camelot
        except ImportError as error:
            raise RuntimeError(f"Camelot is unavailable: {error}") from error

        def read(flavor):
            try:
                return camelot.read_pdf(self.pdf_path, pages="all", flavor=flavor)
            except Exception:  # includes ImportError when [ml] extras are absent
                return []

        def evaluate(found):
            kept, score, weight, acc = [], 0.0, 0, 0.0
            for table in found:
                rows = rows_from_table(table.df.values.tolist())
                if not is_real_table(rows):
                    continue
                try:
                    accuracy = float(table.parsing_report.get("accuracy", 0) or 0)
                except Exception:
                    accuracy = 50.0
                filled = sum(1 for row in rows for cell in row if cell)
                kept.append(rows)
                score += table_score(rows, accuracy)
                acc += accuracy * filled
                weight += filled
            return kept, score, (acc / weight if weight else 0.0)

        best, best_score, best_accuracy = None, 0.0, 0.0
        for flavor in ("lattice", "stream"):
            kept, score, accuracy = evaluate(read(flavor))
            if kept and score > best_score:
                best, best_score, best_accuracy = kept, score, accuracy

        if best is None or best_accuracy < 90.0:
            kept, score, _ = evaluate(read("ml"))
            if kept and score > best_score:
                best, best_score = kept, score
        return best

    def _pdfplumber_tables(self):
        """Second engine: pdfplumber catches layouts camelot misses (optional dep)."""
        try:
            import pdfplumber
        except ImportError as error:
            raise RuntimeError(f"pdfplumber is unavailable: {error}") from error
        kept = []
        try:
            with pdfplumber.open(self.pdf_path) as pdf:
                for page in pdf.pages:
                    # Ruled tables first; fall back to text alignment per page.
                    for settings in (None, {"vertical_strategy": "text", "horizontal_strategy": "text"}):
                        found = [rows_from_table(t) for t in page.extract_tables(settings)]
                        found = [rows for rows in found if is_real_table(rows)]
                        if found:
                            kept.extend(found)
                            break
        except Exception:
            return None
        return kept or None

    def _char_boxes(self):
        """Character bounding boxes per page, via pdfminer (ships with camelot)."""
        from pdfminer.high_level import extract_pages
        from pdfminer.layout import LTChar

        def walk(obj, chars):
            if isinstance(obj, LTChar):
                chars.append((obj.x0, obj.x1, obj.y0, obj.y1, obj.get_text()))
            elif hasattr(obj, "__iter__"):
                for child in obj:
                    walk(child, chars)

        pages = []
        for layout in extract_pages(self.pdf_path):
            chars = []
            walk(layout, chars)
            pages.append(chars)
        return pages

    def _layout_rows(self):
        """Last resort, so any PDF with columns-of-text yields rows instead of
        an error. Prefers geometric clustering of character boxes (robust to
        OCR text layers whose plain extraction loses all layout), then falls
        back to splitting extracted text on whitespace runs."""
        try:
            rows = []
            for chars in self._char_boxes():
                rows.extend(grid_from_chars(chars))
            if rows_look_tabular(rows):
                return [rows]
        except Exception:
            pass
        text = ""
        try:
            from pdfminer.high_level import extract_text
            text = extract_text(self.pdf_path) or ""
        except Exception:
            try:
                import pdfplumber
                with pdfplumber.open(self.pdf_path) as pdf:
                    text = "\n".join((page.extract_text() or "") for page in pdf.pages)
            except Exception:
                return None
        rows = split_layout_text(text)
        return [rows] if rows else None

    def extract_rows(self):
        if not self.ignore_regions:
            return self._extract_rows_unmasked()
        from guidedocr import masked_pdf
        from tableocr import AUTO_DPI, DPI_CHOICES
        # Masks are rendered once, before any resolution sweep, so use the
        # highest candidate rather than starve a later attempt of detail.
        mask_dpi = max(DPI_CHOICES) if self.ocr_dpi == AUTO_DPI else self.ocr_dpi
        original = self.pdf_path
        try:
            with masked_pdf(original, self.ignore_regions, mask_dpi) as path:
                self.pdf_path = path
                return self._extract_rows_unmasked()
        finally:
            self.pdf_path = original

    def _ocr_attempt(self, dpi):
        """OCR once at one resolution and let the packs have a go at it."""
        from tableocr import FLORENCE_RECOGNITION, extract, Options, tesseract
        from packengine import extract_pages
        notes = []
        if self.table_ocr == FLORENCE_RECOGNITION:
            options = Options(dpi=dpi, call_timeout=FLORENCE_CALL_TIMEOUT, timeout=FLORENCE_TIMEOUT)
            recognize = self._florence_recognizer()
            notes.append('Experimental: text was read by the local Florence-2 model. It reports '
                         'no confidence, so check every value against the original PDF.')
        else:
            options, recognize = Options(dpi=dpi), tesseract
        fallback = {}
        if self.table_ocr != FLORENCE_RECOGNITION and os.environ.get(REREAD_ENV, '1') != '0':
            # Tesseract reads each uncertain word again on its own, as the
            # Run Tesseract on Selected button does, before packs parse the page.
            fallback['reread'] = True
        if self.table_ocr != FLORENCE_RECOGNITION and os.environ.get(FALLBACK_ENV) == '1':
            # Automatic fallback: Tesseract reads everything; Florence rereads
            # only failed cells, within its own bounded budget.
            fallback.update(fallback=self._florence_recognizer(), fallback_options=Options(
                dpi=dpi, max_calls=FALLBACK_MAX_CELLS, call_timeout=FLORENCE_CALL_TIMEOUT,
                timeout=FALLBACK_MAX_CELLS * FLORENCE_CALL_TIMEOUT // 4 + 60))
        pages, tables, metrics = extract(self.pdf_path, options, recognize=recognize, **fallback)
        bundle, selection = extract_pages(pages, self.pack_id, self.profile_id)
        if metrics.get('reread') is not None:
            notes.append(next(w for w in metrics['warnings'] if w.startswith('Tesseract re-read')))
        if metrics.get('fallback') is not None:
            notes.append(next(w for w in metrics['warnings'] if w.startswith('Florence-2 second opinion')))
        if bundle:
            rows = max(0, len(bundle['sheets'][bundle['primary_sheet']]) - 1)
        else:
            rows = len(merge_tables(tables)) if tables else 0
        return {'dpi': dpi, 'pages': pages, 'tables': tables, 'metrics': metrics,
                'bundle': bundle, 'selection': selection, 'rows': rows, 'notes': notes}

    def _florence_recognizer(self):
        """One recognizer per document, so the model loads once, not per resolution."""
        if self._florence is None:
            model_dir = os.environ.get(FLORENCE_MODEL_ENV)
            if not model_dir:
                raise RuntimeError('Florence-2 OCR needs a local model folder; '
                                   'choose one under Text recognition.')
            from florenceocr import FlorenceRecognizer
            self._florence = FlorenceRecognizer(model_dir)
        return self._florence

    def _best_ocr_attempt(self):
        """Pick a scan resolution by trying them, not by guessing.

        Tesseract's accuracy is not monotonic in DPI: on a given scan 300 can
        read a table that 350 drops a row from and 400 cannot recognize at all.
        A resolution that fails outright is a data point, not a fatal error.
        """
        from tableocr import AUTO_DPI, DPI_CHOICES
        if self.ocr_dpi != AUTO_DPI:
            attempt = self._ocr_attempt(self.ocr_dpi)
            self.ocr_dpi_used = attempt['dpi']
            return attempt
        attempts, failures = [], []
        for dpi in DPI_CHOICES:
            try:
                attempts.append(self._ocr_attempt(dpi))
            except Exception as error:
                failures.append((f'{dpi} DPI', str(error)))
        if not attempts:
            raise RuntimeError('Table OCR produced nothing usable at any scan resolution. '
                               + ' '.join(_collapse_failures(failures)))
        best = max(attempts, key=_ocr_score)
        self.ocr_dpi_used = best['dpi']
        compared = '; '.join(
            f"{attempt['dpi']} DPI: {attempt['rows']} rows, "
            f"{len(_review_issues(attempt['bundle']))} flagged"
            for attempt in sorted(attempts, key=lambda a: a['dpi']))
        best['notes'] = ([f'Scan resolution chosen automatically: {best["dpi"]} DPI '
                          f'(compared {compared}).'] + _collapse_failures(failures))
        return best

    def _recognition_attempt(self, table_ocr):
        """Run one recognition mode end to end and return it scored.

        Each mode gets its own converter so neither can leave state behind for
        the other; only the winning bundle is ever adopted.
        """
        clone = PDFToTable(self.pdf_path, self.pack_id, self.profile_id,
                           table_ocr=table_ocr, ocr_dpi=self.ocr_dpi)
        if table_ocr:
            rows = clone._extract_rows_unmasked()
            label = f'table-aware OCR at {clone.ocr_dpi_used} DPI'
        else:
            # The whole-page branch needs a text layer; OCR the scan to a
            # throwaway copy rather than writing one next to the user's file.
            with _text_layer(self.pdf_path) as path:
                clone.pdf_path = path
                rows = clone._extract_rows_unmasked()
            label = 'whole-page OCR'
        bundle = clone.bundle
        return {'table_ocr': table_ocr, 'label': label, 'rows_out': rows,
                'bundle': bundle, 'dpi': clone.ocr_dpi_used or 0,
                'rows': max(0, len(rows) - 1) if rows else 0,
                'notes': list((bundle or {}).get('warnings', []))}

    def _best_recognition(self):
        """Try both recognition modes and keep whichever reads the document better.

        Neither mode wins in general: whole-page OCR keeps a digital text layer
        intact and handles prose, while table-aware OCR re-renders the page and
        can recover ruled tables that OCRmyPDF flattens. Which one works on a
        given scan is not predictable from the file, so run both.
        """
        attempts, failures = [], []
        for table_ocr in (False, True):
            try:
                attempts.append(self._recognition_attempt(table_ocr))
            except Exception as error:
                failures.append(('whole-page OCR' if not table_ocr else 'table-aware OCR',
                                 str(error)))
        if not attempts:
            raise RuntimeError('Neither text-recognition mode could read this document. '
                               + ' '.join(_collapse_failures(failures)))
        best = max(attempts, key=_ocr_score)
        compared = '; '.join(
            f"{attempt['label']}: {attempt['rows']} rows, "
            f"{len(_review_issues(attempt['bundle']))} flagged" for attempt in attempts)
        self.bundle = best['bundle']
        self.table_ocr = best['table_ocr']
        self.ocr_dpi_used = best['dpi'] or None
        if self.bundle is not None:
            notes = [f"Text recognition chosen automatically: {best['label']} "
                     f"(compared {compared})."] + _collapse_failures(failures)
            self.bundle.setdefault('warnings', []).extend(notes)
        return best['rows_out']

    def _extract_rows_unmasked(self):
        """Recognize repeating forms first; otherwise compare every generic engine."""
        from packengine import extract_document
        from tableocr import AUTO_RECOGNITION
        if self.table_ocr == AUTO_RECOGNITION:
            return self._best_recognition()
        if self.table_ocr:
            attempt = self._best_ocr_attempt()
            pages, tables, metrics = attempt['pages'], attempt['tables'], attempt['metrics']
            self.bundle, selection = attempt['bundle'], attempt['selection']
            if self.bundle:
                self.bundle['ocr'] = metrics
                self.bundle['ocr_pages'] = pages
                self.bundle.setdefault('warnings', []).extend(attempt['notes'])
                return self.bundle['sheets'][self.bundle['primary_sheet']]
            rows = merge_tables(tables) if tables else []
            if not rows:
                rows = merge_tables([grid_from_chars([
                    (w['x0'], w['x1'], page['height'] - w['bottom'],
                     page['height'] - w['top'], w['text']) for w in page['words']])
                                     for page in pages])
            if rows:
                self.bundle = {'version': 1, 'kind': 'generic',
                               'summary': 'Table-aware OCR; review against original PDF.',
                               'sheets': {'Table OCR raw': rows}, 'sources': {},
                               'recognition': selection['recognition'],
                               'warnings': (metrics['warnings'] + selection['warnings']
                                            + attempt['notes']),
                               'ocr': metrics, 'ocr_pages': pages}
                return rows
            raise RuntimeError('Table OCR found no text; review scan quality or use whole-page OCR.')
        self.bundle, selection = extract_document(self.pdf_path, self.pack_id, self.profile_id)
        if self.bundle:
            return self.bundle['sheets'][self.bundle['primary_sheet']]
        candidates = []
        errors = []
        for name, engine in [('Camelot', self._camelot_tables),
                             ('pdfplumber', self._pdfplumber_tables),
                             ('Layout', self._layout_rows)]:
            try:
                tables = engine()
                rows = merge_tables(tables) if tables else []
                if is_real_table(rows):
                    candidates.append((name, rows, table_score(rows)))
            except Exception as error:
                errors.append(f'{name}: {error}')
        if not candidates:
            raise RuntimeError(
                'No tables could be extracted. Run OCR first for scanned PDFs. '
                'Install python-camelot/python-pdfplumber via AUR where available. '
                + '; '.join(errors))
        winner, rows, score = max(candidates, key=lambda candidate: candidate[2])
        sheets = {}
        for name, candidate, candidate_score in candidates:
            width = max(map(len, candidate))
            sheets[f'{name} raw'] = [[f'Column {i + 1}' for i in range(width)], *candidate]
        self.bundle = {'version': 1, 'kind': 'generic', 'summary':
                       f'{winner} selected from {len(candidates)} candidates; review against the PDF.',
                       'sheets': sheets, 'sources': {}, 'warnings': errors + selection['warnings'],
                       'recognition': selection['recognition'],
                       'candidate_scores': {name: value for name, _, value in candidates}}
        return rows

    def to_table(self, output_table=None, filetype = "csv"):
        """
        Extract tables from PDF and save to one of the approved doctypes.

        :param output_table: Path to save CSV. If None, uses same name as PDF.
        :return: Path to CSV file.
        """
        allowed_filetypes = {"csv", "json", "excel", "html", "markdown", "sqlite",}

        if filetype not in allowed_filetypes:
            raise ValueError(f"Invalid filetype '{filetype}'. Must be one of {allowed_filetypes}")

        if output_table is None:
            base = os.path.splitext(self.pdf_path)[0]
            extension = {'excel': 'xlsx', 'markdown': 'md'}.get(filetype, filetype)
            output_table = f"{base}.{extension}"

        try:
            import pandas as pd
        except ImportError as error:
            raise RuntimeError(
                "PDF table extraction is unavailable. On Artix/Arch, install "
                "python-pandas and python-camelot from the AUR. Otherwise install "
                "the application with pipx."
            ) from error

        rows = self.extract_rows()
        df = pd.DataFrame(rows).fillna("")

        if self.bundle and self.bundle['kind'] == 'content_pack':
            # Pack schemas are authoritative, never guessed or deduplicated.
            df = pd.DataFrame(rows[1:], columns=rows[0])
        elif not df.empty:
            raw_headers = [str(value).strip() for value in df.iloc[0].tolist()]
            if looks_like_header(raw_headers):
                # Promote the first extracted row to column names.
                seen = {}
                headers = []
                for index, value in enumerate(raw_headers, 1):
                    base = value or f"Column {index}"
                    key = base.casefold()
                    seen[key] = seen.get(key, 0) + 1
                    headers.append(base if seen[key] == 1 else f"{base} {seen[key]}")
                df = df.iloc[1:].copy()
                df.columns = headers
                # Multiple PDF pages often repeat the same header row.
                df = df.loc[~df.apply(lambda row: [str(value).strip() for value in row] == raw_headers, axis=1)]
            else:
                # First row is data (e.g. numbers) — don't eat it as a header.
                df.columns = [f"Column {index}" for index in range(1, df.shape[1] + 1)]
            df.reset_index(drop=True, inplace=True)

        if self.bundle and self.bundle['kind'] == 'generic':
            self.bundle['sheets'] = {'Data': [list(df.columns), *df.values.tolist()],
                                     **self.bundle['sheets']}
            if self.profile_id:
                # A packing-list profile that reads any pack also reads a plain table
                # whose headings name the bundle fields; otherwise it says what was missing.
                from packengine import apply_table_profile
                apply_table_profile(self.bundle, self.profile_id)

        if filetype == "csv":
            df.to_csv(output_table, index=False)

        elif filetype == "json":
            with open(output_table, 'w', encoding='utf-8') as handle:
                json.dump(self.bundle, handle, ensure_ascii=False, indent=2)

        elif filetype == "excel":
            with pd.ExcelWriter(output_table, engine='openpyxl') as writer:
                for name, sheet in self.bundle['sheets'].items():
                    pd.DataFrame(sheet[1:], columns=sheet[0]).to_excel(writer, sheet_name=name, index=False)

        elif filetype == "html":
            df.to_html(output_table, index=False)

        elif filetype == "markdown":
            with open(output_table, "w") as f:
                f.write(df.to_markdown(index=False))

        elif filetype == "sqlite":
            import sqlite3
            conn = sqlite3.connect(output_table)
            df.to_sql("table", conn, if_exists="replace", index=False)
            conn.close()

        if self.bundle:
            with open(str(output_table) + '.extraction.json', 'w', encoding='utf-8') as handle:
                json.dump(self.bundle, handle, ensure_ascii=False, indent=2)
        return output_table

    def get_dataframe(self):
        """
        Return the PDF tables as a single pandas DataFrame.
        """
        import pandas as pd
        try:
            rows = self.extract_rows()
        except Exception as error:
            raise RuntimeError(f"Failed to read PDF tables: {error}") from error
        return pd.DataFrame(rows).fillna("")


def worker_main(argv):
    """Child-process entry point used by extract_in_subprocess(). Returns an exit code."""
    argv = list(argv)
    result_path = None
    if len(argv) >= 2 and argv[-2] == '--summit-worker-result':
        result_path, argv = argv[-1], argv[:-2]

    def reply(**payload):
        if result_path:
            with open(result_path, 'w', encoding='utf-8') as stream:
                json.dump(payload, stream)

    argv = [os.path.basename(__file__), *argv]
    if len(argv) not in (2, 3, 4, 5, 7, 8):
        print(f"usage: {argv[0]} PDF [FILETYPE [PACK_ID [PROFILE_ID [MODE DPI]]]]", file=sys.stderr)
        return 2
    try:
        output = PDFToTable(
            argv[1], pack_id=argv[3] if len(argv) > 3 else 'auto',
            profile_id=argv[4] if len(argv) > 4 and argv[4] != '-' else None,
            table_ocr=_mode_from_argument(argv[5] if len(argv) > 5 else 'whole'),
            ocr_dpi=int(argv[6]) if len(argv) > 6 else 350,
            ignore_regions=json.loads(argv[7]) if len(argv) > 7 else None,
        ).to_table(filetype=argv[2] if len(argv) > 2 else "csv")
    except Exception as error:
        reply(error=str(error))
        print(error, file=sys.stderr)
        return 1
    reply(output=str(output))
    print(f"{_RESULT_PREFIX}{output}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(worker_main(sys.argv[1:]))
