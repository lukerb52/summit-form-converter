"""Modern cross-platform desktop interface for Summit Form Converter."""

from __future__ import annotations

import csv
from copy import deepcopy
import html
import json
from pathlib import Path
import tempfile

from PyQt6.QtCore import QEasingCurve, QModelIndex, QPointF, QSettings, Qt, QThread, QTimer, QVariantAnimation, pyqtSignal
from PyQt6.QtPdf import QPdfDocument, QPdfSearchModel
from PyQt6.QtPdfWidgets import QPdfView
from PyQt6.QtGui import QAction, QActionGroup, QCloseEvent, QColor, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QApplication,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QPushButton,
    QStackedWidget,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import contentpacks

from ai_assistant import DataAssistant
from datastudio import FindBar, SheetTable, SpreadsheetController
import exporters
# The ✓-mark colour, the bundle key of marked scans and the export predicate live with
# the writers; these names stay importable from gui.
from exporters import RECHECK_FILL, SCAN_CHECKS_MARKED, cell_needs_recheck as _cell_needs_recheck
from filetools import open_file
from importfile import PDFChecker
from ocrpdf import OCRThread
from pdforganizer import PageOrganizer
from pdftotable import CamelotThread
from pdfsourceview import SourcePdfView, SourcePreview
import prompter
from savefile import ProjectFile


CELL_REFERENCES_ROLE = int(Qt.ItemDataRole.UserRole) + 17
FORMULA_ROLE = int(Qt.ItemDataRole.UserRole) + 18


def _column_index(letters):
    index = 0
    for char in letters.upper():
        index = index * 26 + ord(char) - 64
    return index - 1


FORMULA_ERRORS = ('#REF!', '#VALUE!', '#DIV/0!', '#NUM!', '#N/A', '#NAME?', '#NULL!')
# Functions that, as in Excel, skip blank and text cells in the references they are given.
_AGGREGATES = ('SUM', 'AVERAGE', 'MIN', 'MAX', 'COUNT', 'COUNTA', 'PRODUCT',
               'STDEV', 'STDEVP', 'VAR', 'VARP')


class FormulaError(ValueError):
    """A referenced cell shows an Excel error; as in Excel, the formula shows it too."""

    def __init__(self, code):
        super().__init__(f'the referenced cell shows {code}')
        self.code = code


def _formula_number(text, lenient=False):
    """A cell's number. Blank is 0 (or skipped when ``lenient``); text is an error
    in arithmetic and, when ``lenient`` (inside SUM etc.), returned so only COUNTA counts it."""
    import math
    if str(text).strip() in FORMULA_ERRORS:
        raise FormulaError(str(text).strip())
    cleaned = str(text).replace(',', '').replace('$', '').strip().rstrip('*')
    if not cleaned:
        return None if lenient else 0.0
    try:
        number = float(cleaned)
    except ValueError:
        number = None
    if number is None or not math.isfinite(number):
        if lenient:
            return str(text)
        raise ValueError(f'“{text}” is not a number')
    return number


def evaluate_formula(formula, lookup):
    """Safely evaluate an Excel-style formula; lookup(column_index, excel_row) -> text.

    Follows Excel: SUM, AVERAGE and the other aggregate functions skip blank and
    text cells in the cells and ranges they are given, while arithmetic on a text
    cell is an error and a blank cell counts as 0.
    """
    import ast
    import math
    import re
    import statistics
    from decimal import ROUND_HALF_UP, Decimal
    expression = formula.lstrip('=').strip()
    if not expression:
        raise ValueError('empty formula')
    expression = re.sub(
        r'\$?([A-Za-z]{1,3})\$?(\d+)\s*:\s*\$?([A-Za-z]{1,3})\$?(\d+)',
        lambda m: f'__range__({m.group(1)!r}, {int(m.group(2))}, {m.group(3)!r}, {int(m.group(4))})',
        expression)
    expression = re.sub(r'(?<![A-Za-z_])\$?([A-Za-z]{1,3})\$?(\d+)(?![\w(])',
                        lambda m: f'__cell__({m.group(1)!r}, {int(m.group(2))})', expression)
    expression = expression.replace('^', '**')
    tree = ast.parse(expression, mode='eval')

    def reference(node, lenient):
        parts = [arg.value for arg in node.args if isinstance(arg, ast.Constant)]
        shape = (str, int) if node.func.id == '__cell__' else (str, int, str, int)
        if len(parts) != len(node.args) or tuple(map(type, parts)) != shape or not all(
                part.isalpha() for part in parts if isinstance(part, str)):
            raise ValueError('unsupported formula syntax')
        if node.func.id == '__cell__':
            value = _formula_number(lookup(_column_index(parts[0]), parts[1]), lenient)
            return ([] if value is None else [value]) if lenient else value
        first, last = sorted((_column_index(parts[0]), _column_index(parts[2])))
        top, bottom = sorted((parts[1], parts[3]))
        if (last - first + 1) * (bottom - top + 1) > 5000:
            raise ValueError('range is too large')
        values = (_formula_number(lookup(column, row), True)
                  for row in range(top, bottom + 1) for column in range(first, last + 1))
        return [value for value in values if value is not None]

    def flatten(values):
        for value in values:
            if isinstance(value, list):
                yield from flatten(value)
            else:
                yield value

    def numbers(values):
        return [float(value) for value in flatten(values) if not isinstance(value, str)]

    def average(values):
        if not values:
            raise ZeroDivisionError('AVERAGE of no numbers')
        return math.fsum(values) / len(values)

    def spread(function, values, minimum):
        if len(values) < minimum:
            raise ZeroDivisionError('not enough numbers')
        return function(values)

    def excel_round(value, digits=0):  # Excel rounds halves away from zero
        step = Decimal(1).scaleb(-int(digits))
        return float(Decimal(repr(float(value))).quantize(step, rounding=ROUND_HALF_UP))

    functions = {
        'SUM': lambda *a: math.fsum(numbers(a)),
        'AVERAGE': lambda *a: average(numbers(a)),
        'MIN': lambda *a: min(numbers(a), default=0.0),
        'MAX': lambda *a: max(numbers(a), default=0.0),
        'COUNT': lambda *a: float(len(numbers(a))),
        'COUNTA': lambda *a: float(sum(1 for _ in flatten(a))),
        'PRODUCT': lambda *a: math.prod(numbers(a)) if numbers(a) else 0.0,
        'STDEV': lambda *a: spread(statistics.stdev, numbers(a), 2),
        'STDEVP': lambda *a: spread(statistics.pstdev, numbers(a), 1),
        'VAR': lambda *a: spread(statistics.variance, numbers(a), 2),
        'VARP': lambda *a: spread(statistics.pvariance, numbers(a), 1),
        'ROUND': excel_round, 'ABS': abs,
    }
    operators = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
                 ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
                 ast.Pow: lambda a, b: a ** b, ast.Mod: lambda a, b: a % b}

    def scalar(value):
        if isinstance(value, list):
            raise ValueError('use SUM() around a range')
        return value

    def run(node, lenient=False):
        if isinstance(node, ast.Expression):
            return run(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = scalar(run(node.operand))
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp) and type(node.op) in operators:
            left, right = scalar(run(node.left)), scalar(run(node.right))
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ValueError('exponent too large')
            return operators[type(node.op)](left, right)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            if node.func.id in ('__cell__', '__range__'):
                return reference(node, lenient)
            name = node.func.id.upper()
            if name in functions:
                aggregate = name in _AGGREGATES
                arguments = [run(arg, aggregate) for arg in node.args]
                if not aggregate:
                    arguments = [scalar(argument) for argument in arguments]
                return functions[name](*arguments)
        raise ValueError('unsupported formula syntax')

    return scalar(run(tree))


def format_formula_result(value):
    if float(value).is_integer():
        return f'{int(value):,}'
    return f'{value:,.3f}'.rstrip('0').rstrip('.')


def formula_display_value(formula, lookup):
    """What a spreadsheet shows for a formula: its value, or an Excel error code."""
    import math
    if '#REF!' in formula.upper():
        return '#REF!'  # it refers to a cell that was deleted
    try:
        value = evaluate_formula(formula, lookup)
    except FormulaError as error:
        return error.code
    except ZeroDivisionError:
        return '#DIV/0!'
    except (ValueError, SyntaxError, TypeError, ArithmeticError):
        return '#VALUE!'
    return format_formula_result(value) if math.isfinite(value) else '#NUM!'


def _mark_scan_checks(bundle):
    """Turn the scan's flags into ✓ double-check marks, once per extraction.

    A cell the scan wants checked (review notes or low OCR confidence — what the
    Review panel lists) starts ticked, exactly like a cell the user ticks: same
    yellow, the ✓ box shows it, and unticking clears it everywhere, exports too.
    Done once, so a mark the user cleared stays cleared after reloads and when
    the project is reopened.
    """
    from guidedocr import scan_flags
    if bundle.get(SCAN_CHECKS_MARKED):
        return
    stored = bundle.get('sheet_rechecks')
    all_marks = stored if isinstance(stored, dict) else {}
    for name, rows in (bundle.get('sheets') or {}).items():
        sources = (bundle.get('sources') or {}).get(name) or []
        body, width = max(0, len(rows) - 1), max((len(row) for row in rows), default=0)
        flagged = [(r, c) for r, line in enumerate(sources[:body]) if isinstance(line, list)
                   for c, source in enumerate(line[:width]) if scan_flags(source)]
        if not flagged:
            continue
        marks = all_marks.get(name) if isinstance(all_marks.get(name), list) else []
        marks = [list(line) + [False] * (width - len(line)) for line in marks[:body]]
        marks += [[False] * width for _ in range(body - len(marks))]
        for r, c in flagged:
            marks[r][c] = True
        all_marks[name] = marks
    if all_marks:
        bundle['sheet_rechecks'] = all_marks
    bundle[SCAN_CHECKS_MARKED] = True


def _realign_tally_sources(bundle, review_state=None):
    """Give a project's tally sheets their own cells' PDF sources; return the review state.

    Bundles made before ``packengine.TALLY_SOURCES_ALIGNED`` listed a tally sheet's
    header row first in its sources, so every cell showed, and was flagged from, the
    PDF spot of the cell above it. Runs once per bundle, before _mark_scan_checks. A ✓
    mark the scan set moves with its source; one the user set or cleared stays on its
    cell. Source checks decisions follow their items (ids carry the row) to the new rows.
    """
    from guidedocr import scan_flags
    from packengine import TALLY_SOURCES_ALIGNED, tally_body_sources
    if not isinstance(bundle, dict) or bundle.get(TALLY_SOURCES_ALIGNED):
        return review_state

    def mapping(key):
        value = bundle.get(key)
        return value if isinstance(value, dict) else {}

    def flagged(grid, r, c):
        line = grid[r] if r < len(grid) and isinstance(grid[r], list) else []
        return c < len(line) and bool(scan_flags(line[c]))

    sources, schemas, all_marks = mapping('sources'), mapping('schemas'), mapping('sheet_rechecks')
    realigned = []
    for name, rows in mapping('sheets').items():
        old = sources.get(name)
        schema = schemas.get(name)
        first = schema[0] if isinstance(schema, list) and schema else None
        # Only parse_pages makes these: c0… columns under a "Bundle ID" header line.
        if (bundle.get('kind') != 'content_pack' or not isinstance(old, list) or not old
                or not isinstance(rows, list) or not rows or not isinstance(rows[0], list)
                or rows[0][:1] != ['Bundle ID'] or not isinstance(first, dict) or first.get('id') != 'c0'):
            continue
        body, width = len(rows) - 1, max(len(row) for row in rows if isinstance(row, list))
        new = tally_body_sources(old)[:body]
        new += [[None] * width for _ in range(body - len(new))]
        sources[name] = new
        if bundle.get(SCAN_CHECKS_MARKED):
            stored = all_marks.get(name) if isinstance(all_marks.get(name), list) else []
            marks = []
            for r in range(body):
                line = stored[r] if r < len(stored) and isinstance(stored[r], list) else []
                marks.append([])
                for c in range(width):
                    mark, scan = c < len(line) and bool(line[c]), flagged(old, r, c)
                    marks[r].append(mark if mark != scan else flagged(new, r, c))
            if name in all_marks or any(any(line) for line in marks):
                all_marks[name] = marks
        realigned.append(name)
    if all_marks:
        bundle['sheet_rechecks'] = all_marks
    bundle[TALLY_SOURCES_ALIGNED] = True
    decisions = review_state.get('decisions') if isinstance(review_state, dict) else None
    if not realigned or not isinstance(decisions, dict):
        return review_state
    moved = {}
    for key, status in decisions.items():
        name = next((n for n in realigned if isinstance(key, str) and key.startswith(f'{n}:')), None)
        if name is not None:
            row, separator, rest = key[len(name) + 1:].partition(':')
            if separator and row.isdigit():
                key = f'{name}:{max(int(row) - 1, 0)}:{rest}'
        moved.setdefault(key, status)
    return dict(review_state, decisions=moved)


def _ordered_sheet_names(bundle):
    sheets = bundle.get('sheets', {})
    primary = bundle.get('primary_sheet')
    profile_sheet = (bundle.get('profile') or {}).get('sheet')
    roles = bundle.get('sheet_roles', {})
    original_order = {name: index for index, name in enumerate(sheets)}
    return sorted(sheets, key=lambda name: (
        # The pack's raw OCR evidence always goes last, after any profile sheets.
        name.casefold() == 'raw extraction',
        roles.get(name, 'main' if name in (primary, profile_sheet) else 'extra') != 'main',
        name != profile_sheet,
        original_order[name]))


STYLE = """
QMainWindow, QWidget { background: #0b1120; color: #e5e7eb; font: 10pt 'Segoe UI', 'Inter', sans-serif; }
QFrame#sidebar { background: #111827; border-right: 1px solid #253047; }
QLabel#brand { color: white; font-size: 18pt; font-weight: 700; padding: 8px; }
QLabel#eyebrow { color: #38bdf8; font-size: 9pt; font-weight: 700; }
QLabel#title { color: white; font-size: 24pt; font-weight: 700; }
QLabel#aiTitle { color: #7dd3fc; font-size: 14pt; font-weight: 700; }
QLabel#muted { color: #94a3b8; }
QListWidget { background: transparent; border: 0; outline: 0; color: #94a3b8; font-weight: 600; }
QListWidget::item { padding: 13px 14px; margin: 3px 4px; border-radius: 8px; }
QListWidget::item:selected { background: #1e3a5f; color: #7dd3fc; }
QListWidget[rail="true"]::item { padding: 13px 0px; margin: 3px 2px; }
QListWidget#exportTables { background: #0f172a; border: 1px solid #334155; border-radius: 8px; padding: 4px; color: #e5e7eb; font-weight: 400; }
QListWidget#exportTables::item { padding: 6px 8px; margin: 1px 0px; border-radius: 6px; }
QListWidget#exportTables::item:selected { background: #1e3a5f; color: #7dd3fc; }
QPushButton { background: #1e293b; color: #e5e7eb; border: 1px solid #334155; border-radius: 8px; padding: 9px 15px; font-weight: 600; }
QPushButton:hover { background: #293548; border-color: #475569; }
QPushButton[primary="true"] { background: #0284c7; color: white; border: 0; }
QPushButton[primary="true"]:hover { background: #0ea5e9; }
QPushButton:disabled { color: #64748b; background: #172033; }
QPushButton#reportButton { background: #0284c7; color: white; border: 0; border-radius: 6px; padding: 4px 12px; margin: 2px 8px 2px 4px; font-weight: 600; }
QPushButton#reportButton:hover { background: #0ea5e9; }
QFrame#card { background: #111827; border: 1px solid #263247; border-radius: 12px; }
QFrame#notice { background: #0c2a3f; border: 1px solid #0284c7; border-radius: 12px; }
QLabel#noticeTitle { color: #7dd3fc; font-size: 11pt; font-weight: 700; background: transparent; }
QLabel#experimental { color: #fcd34d; background: #2a1f05; border: 1px solid #b45309; border-radius: 8px; padding: 8px; }
QFrame#dropZone { background: #0e1a2d; border: 2px dashed #334d6d; border-radius: 14px; }
QFrame#dropZone[active="true"] { border-color: #38bdf8; background: #10243c; }
QTableWidget { background: #111827; alternate-background-color: #0f172a; border: 1px solid #263247; border-radius: 10px; gridline-color: #263247; selection-background-color: #075985; }
QHeaderView::section { background: #1e293b; color: #cbd5e1; padding: 8px; border: 0; border-right: 1px solid #334155; font-weight: 700; }
QLineEdit, QTextEdit, QTextBrowser { background: #0f172a; color: #e5e7eb; border: 1px solid #334155; border-radius: 8px; padding: 8px; selection-background-color: #0369a1; }
QStatusBar { background: #111827; color: #94a3b8; border-top: 1px solid #263247; }
QScrollArea#assistantTranscript, QScrollArea#assistantTranscript > QWidget > QWidget { background: transparent; border: 0; }
QFrame#assistantCard { background: #111827; border: 1px solid #263247; border-radius: 12px; }
QFrame#assistantCard QLabel, QFrame#assistantComposer QLabel, QWidget#assistantEmpty QLabel, QFrame#assistantPlan QLabel, QFrame#assistantActivity QLabel { background: transparent; }
QFrame#assistantCard[cardKind="user"] { background: #0f1f33; border: 0; border-left: 2px solid #38bdf8; border-radius: 4px; }
QFrame#assistantCard[cardKind="assistant"], QFrame#assistantCard[cardKind="tool"], QFrame#assistantCard[cardKind="note"] { background: transparent; border: 0; }
QFrame#assistantCard[cardKind="error"] { background: #2a1114; border-color: #7f1d1d; }
QFrame#assistantCard[cardKind="proposal"] { background: #0c2a3f; border-color: #0284c7; }
QFrame#assistantCard[cardKind="summary"] { background: #0b1b17; border: 0; border-left: 2px solid #34d399; border-radius: 4px; }
QFrame#assistantCard[cardKind="file"] { background: #0b2a24; border-color: #059669; }
QFrame#assistantActivity, QFrame#assistantActivity > QWidget { background: transparent; border: 0; }
QFrame#assistantPlan { background: #0f172a; border: 1px solid #263247; border-radius: 10px; }
QFrame#assistantGuide { background: #0c2238; border: 1px solid #0369a1; border-radius: 10px; }
QFrame#assistantGuide QLabel { background: transparent; }
QLabel#guideHeading { color: #7dd3fc; font-weight: 700; }
QFrame#guideStep { background: transparent; border: 1px solid transparent; border-radius: 9px; }
QFrame#guideStep:hover { border-color: #334155; }
QFrame#guideStep[state="doing"] { background: #0f3352; border-color: #38bdf8; }
QLabel#guideStepName { color: #64748b; font-weight: 600; }
QFrame#guideStep[state="doing"] QLabel#guideStepName { color: #e5e7eb; }
QFrame#guideStep[state="done"] QLabel#guideStepName { color: #34d399; }
QFrame#assistantCard[cardKind="checkpoint"] { background: #2a2110; border-color: #b45309; }
QPushButton#assistantGuided { background: #0c2238; border: 1px solid #0369a1; border-radius: 12px; padding: 10px 12px; color: #e5e7eb; font-weight: 600; text-align: left; }
QPushButton#assistantGuided:hover { border-color: #38bdf8; }
QLabel#cardWho { color: #7dd3fc; font-weight: 700; }
QLabel#cardTool { color: #e5e7eb; font-family: 'Cascadia Mono', 'Consolas', 'DejaVu Sans Mono', monospace; font-weight: 700; }
QLabel#cardDetail { color: #64748b; font-family: 'Cascadia Mono', 'Consolas', 'DejaVu Sans Mono', monospace; }
QLabel#cardOut { color: #94a3b8; }
QLabel#activityMeta, QLabel#assistantStatus { color: #64748b; font-family: 'Cascadia Mono', 'Consolas', 'DejaVu Sans Mono', monospace; font-size: 9pt; }
QWidget#chatShimmer { font-weight: 600; }
QPushButton#cardAction { background: transparent; border: 0; color: #64748b; border-radius: 6px; padding: 1px 6px; min-height: 0px; font-weight: 500; }
QPushButton#cardAction[faint="true"] { color: #2b3a52; }
QPushButton#cardAction:hover { background: #1e293b; color: #e5e7eb; }
QFrame#assistantComposer { background: #0f172a; border: 1px solid #334155; border-radius: 12px; }
QFrame#assistantComposer[focused="true"] { border-color: #38bdf8; }
QPlainTextEdit#assistantComposerText { background: transparent; border: 0; color: #e5e7eb; selection-background-color: #0369a1; }
QPushButton#assistantStarter { background: transparent; border: 1px solid #263247; border-radius: 12px; padding: 8px 12px; color: #cbd5e1; font-weight: 500; text-align: left; }
QPushButton#assistantStarter:hover { background: #111827; border-color: #38bdf8; }
QPushButton#disclosure { background: transparent; border: 0; color: #7dd3fc; font-weight: 600; text-align: left; padding: 4px 0px; }
QLabel#signedIn { background: transparent; font-weight: 700; }
QLabel#signedIn[on="yes"] { color: #4ade80; }
QLabel#signedIn[on="no"] { color: #fbbf24; }
"""

LIGHT_STYLE = """
QMainWindow, QWidget { background: #f8fafc; color: #172033; font: 10pt 'Segoe UI', 'Inter', sans-serif; }
QFrame#sidebar { background: #ffffff; border-right: 1px solid #dbe3ee; }
QLabel#brand { color: #0f172a; font-size: 18pt; font-weight: 700; padding: 8px; }
QLabel#eyebrow { color: #0369a1; font-size: 9pt; font-weight: 700; }
QLabel#title { color: #0f172a; font-size: 24pt; font-weight: 700; }
QLabel#aiTitle { color: #0369a1; font-size: 14pt; font-weight: 700; }
QLabel#muted { color: #64748b; }
QListWidget { background: transparent; border: 0; outline: 0; color: #526174; font-weight: 600; }
QListWidget::item { padding: 13px 14px; margin: 3px 4px; border-radius: 8px; }
QListWidget::item:selected { background: #e0f2fe; color: #0369a1; }
QListWidget[rail="true"]::item { padding: 13px 0px; margin: 3px 2px; }
QListWidget#exportTables { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px; padding: 4px; color: #172033; font-weight: 400; }
QListWidget#exportTables::item { padding: 6px 8px; margin: 1px 0px; border-radius: 6px; }
QListWidget#exportTables::item:selected { background: #e0f2fe; color: #0369a1; }
QPushButton { background: #ffffff; color: #1e293b; border: 1px solid #cbd5e1; border-radius: 8px; padding: 9px 15px; font-weight: 600; }
QPushButton:hover { background: #f1f5f9; border-color: #94a3b8; }
QPushButton[primary="true"] { background: #0284c7; color: white; border: 0; }
QPushButton[primary="true"]:hover { background: #0369a1; }
QPushButton:disabled { color: #94a3b8; background: #e2e8f0; }
QPushButton#reportButton { background: #0284c7; color: white; border: 0; border-radius: 6px; padding: 4px 12px; margin: 2px 8px 2px 4px; font-weight: 600; }
QPushButton#reportButton:hover { background: #0369a1; }
QFrame#card { background: #ffffff; border: 1px solid #dbe3ee; border-radius: 12px; }
QFrame#notice { background: #f0f9ff; border: 1px solid #7dd3fc; border-radius: 12px; }
QLabel#noticeTitle { color: #0369a1; font-size: 11pt; font-weight: 700; background: transparent; }
QLabel#experimental { color: #92400e; background: #fffbeb; border: 1px solid #f59e0b; border-radius: 8px; padding: 8px; }
QFrame#dropZone { background: #ffffff; border: 2px dashed #9fb3ca; border-radius: 14px; }
QFrame#dropZone[active="true"] { border-color: #0284c7; background: #f0f9ff; }
QTableWidget { background: #ffffff; alternate-background-color: #f8fafc; border: 1px solid #dbe3ee; border-radius: 10px; gridline-color: #e2e8f0; selection-background-color: #bae6fd; selection-color: #0f172a; }
QHeaderView::section { background: #eaf0f6; color: #334155; padding: 8px; border: 0; border-right: 1px solid #cbd5e1; font-weight: 700; }
QLineEdit, QTextEdit, QTextBrowser { background: #ffffff; color: #172033; border: 1px solid #cbd5e1; border-radius: 8px; padding: 8px; selection-background-color: #bae6fd; selection-color: #0f172a; }
QMenuBar, QMenu { background: #ffffff; color: #172033; }
QMenuBar::item:selected, QMenu::item:selected { background: #e0f2fe; }
QStatusBar { background: #ffffff; color: #64748b; border-top: 1px solid #dbe3ee; }
QScrollArea#assistantTranscript, QScrollArea#assistantTranscript > QWidget > QWidget { background: transparent; border: 0; }
QFrame#assistantCard { background: #ffffff; border: 1px solid #dbe3ee; border-radius: 12px; }
QFrame#assistantCard QLabel, QFrame#assistantComposer QLabel, QWidget#assistantEmpty QLabel, QFrame#assistantPlan QLabel, QFrame#assistantActivity QLabel { background: transparent; }
QFrame#assistantCard[cardKind="user"] { background: #eef6fd; border: 0; border-left: 2px solid #0284c7; border-radius: 4px; }
QFrame#assistantCard[cardKind="assistant"], QFrame#assistantCard[cardKind="tool"], QFrame#assistantCard[cardKind="note"] { background: transparent; border: 0; }
QFrame#assistantCard[cardKind="error"] { background: #fef2f2; border-color: #fca5a5; }
QFrame#assistantCard[cardKind="proposal"] { background: #f0f9ff; border-color: #7dd3fc; }
QFrame#assistantCard[cardKind="summary"] { background: #f0fdf7; border: 0; border-left: 2px solid #059669; border-radius: 4px; }
QFrame#assistantCard[cardKind="file"] { background: #ecfdf5; border-color: #6ee7b7; }
QFrame#assistantActivity, QFrame#assistantActivity > QWidget { background: transparent; border: 0; }
QFrame#assistantPlan { background: #ffffff; border: 1px solid #dbe3ee; border-radius: 10px; }
QFrame#assistantGuide { background: #f0f9ff; border: 1px solid #7dd3fc; border-radius: 10px; }
QFrame#assistantGuide QLabel { background: transparent; }
QLabel#guideHeading { color: #0369a1; font-weight: 700; }
QFrame#guideStep { background: transparent; border: 1px solid transparent; border-radius: 9px; }
QFrame#guideStep:hover { border-color: #cbd5e1; }
QFrame#guideStep[state="doing"] { background: #e0f2fe; border-color: #0284c7; }
QLabel#guideStepName { color: #94a3b8; font-weight: 600; }
QFrame#guideStep[state="doing"] QLabel#guideStepName { color: #0f172a; }
QFrame#guideStep[state="done"] QLabel#guideStepName { color: #059669; }
QFrame#assistantCard[cardKind="checkpoint"] { background: #fffbeb; border-color: #f59e0b; }
QPushButton#assistantGuided { background: #f0f9ff; border: 1px solid #7dd3fc; border-radius: 12px; padding: 10px 12px; color: #0f172a; font-weight: 600; text-align: left; }
QPushButton#assistantGuided:hover { border-color: #0284c7; }
QLabel#cardWho { color: #0369a1; font-weight: 700; }
QLabel#cardTool { color: #172033; font-family: 'Cascadia Mono', 'Consolas', 'DejaVu Sans Mono', monospace; font-weight: 700; }
QLabel#cardDetail { color: #94a3b8; font-family: 'Cascadia Mono', 'Consolas', 'DejaVu Sans Mono', monospace; }
QLabel#cardOut { color: #526174; }
QLabel#activityMeta, QLabel#assistantStatus { color: #94a3b8; font-family: 'Cascadia Mono', 'Consolas', 'DejaVu Sans Mono', monospace; font-size: 9pt; }
QWidget#chatShimmer { font-weight: 600; }
QPushButton#cardAction { background: transparent; border: 0; color: #94a3b8; border-radius: 6px; padding: 1px 6px; min-height: 0px; font-weight: 500; }
QPushButton#cardAction[faint="true"] { color: #d5dde8; }
QPushButton#cardAction:hover { background: #e2e8f0; color: #172033; }
QFrame#assistantComposer { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 12px; }
QFrame#assistantComposer[focused="true"] { border-color: #0284c7; }
QPlainTextEdit#assistantComposerText { background: transparent; border: 0; color: #172033; selection-background-color: #bae6fd; selection-color: #0f172a; }
QPushButton#assistantStarter { background: transparent; border: 1px solid #dbe3ee; border-radius: 12px; padding: 8px 12px; color: #334155; font-weight: 500; text-align: left; }
QPushButton#assistantStarter:hover { background: #ffffff; border-color: #0284c7; }
QPushButton#disclosure { background: transparent; border: 0; color: #0369a1; font-weight: 600; text-align: left; padding: 4px 0px; }
QLabel#signedIn { background: transparent; font-weight: 700; }
QLabel#signedIn[on="yes"] { color: #15803d; }
QLabel#signedIn[on="no"] { color: #b45309; }
"""


class DropZone(QFrame):
    file_dropped = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 48, 40, 48)
        self._layout = layout
        icon = QLabel("⇩")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet("font-size: 38px; color: #38bdf8;")
        title = QLabel("Drop a PDF or CSV here")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 16pt; font-weight: 700;")
        hint = QLabel("or choose a file below — your data stays on this computer")
        hint.setObjectName("muted")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon)
        layout.addWidget(title)
        layout.addWidget(hint)
        self._icon, self._hint = icon, hint

    def set_compact(self, compact):
        """A one-line drop target, used while a notice needs the space above it."""
        self._icon.setVisible(not compact)
        self._hint.setVisible(not compact)
        self._layout.setContentsMargins(*((24, 14, 24, 14) if compact else (40, 48, 40, 48)))

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if urls and Path(urls[0].toLocalFile()).suffix.casefold() in {".pdf", ".csv", ".summitfc"}:
            event.acceptProposedAction()
            self.setProperty("active", True)
            self.style().polish(self)

    def dragLeaveEvent(self, event):
        self.setProperty("active", False)
        self.style().polish(self)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.setProperty("active", False)
        self.style().polish(self)
        urls = event.mimeData().urls()
        if urls:
            self.file_dropped.emit(urls[0].toLocalFile())
            event.acceptProposedAction()


class ContentPackDialog(QDialog):
    """Manage data-only packs through the loader's validated lifecycle API."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Manage content packs")
        self.resize(850, 420)
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Name", "Version", "Type", "Enabled", "Source"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table)
        buttons = QHBoxLayout()
        for label, slot in (("Install .summitpack…", self.install_archive),
                            ("Install directory…", self.install_directory),
                            ("Inspect", self.inspect_pack), ("Enable / disable", self.toggle_pack),
                            ("Remove", self.remove_pack), ("Close", self.accept)):
            button = QPushButton(label)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.refresh()

    def refresh(self):
        selected = self.selected_pack() if hasattr(self, 'packs') else None
        selected_key = (selected.id, selected.version) if selected else None
        self.packs = []
        self.table.setRowCount(0)
        try:
            self.packs = contentpacks.list_packs(include_disabled=True)
            self.table.setRowCount(len(self.packs))
            for row, pack in enumerate(self.packs):
                values = (pack.name, pack.version, pack.manifest['type'],
                          'Yes' if contentpacks.is_enabled(pack) else 'No', str(pack.root))
                for column, value in enumerate(values):
                    self.table.setItem(row, column, QTableWidgetItem(value))
                if (pack.id, pack.version) == selected_key:
                    self.table.selectRow(row)
        except (ValueError, OSError) as exc:
            prompter.warning(self, "Content packs", str(exc))

    def selected_pack(self):
        row = self.table.currentRow()
        return self.packs[row] if 0 <= row < len(self.packs) else None

    def install_archive(self):
        path, _ = prompter.open_file_name(self, "Install content pack", "", "Summit packs (*.summitpack)",
                                          key='install_pack_archive')
        self.install(path)

    def install_directory(self):
        self.install(prompter.existing_directory(self, "Install content-pack source directory",
                                                 key='install_pack_directory'))

    def install(self, path):
        if not path:
            return
        try:
            contentpacks.install_pack(path)
            self.refresh()
        except (ValueError, OSError) as exc:
            prompter.warning(self, "Could not install pack", str(exc))

    def inspect_pack(self):
        pack = self.selected_pack()
        if pack:
            metadata = {'manifest': pack.manifest, 'digest': pack.digest,
                        'source': str(pack.root), 'profile': pack.profile}
            prompter.information(self, "Pack metadata", json.dumps(metadata, indent=2))

    def toggle_pack(self):
        pack = self.selected_pack()
        if pack:
            try:
                contentpacks.set_enabled(pack.id, not contentpacks.is_enabled(pack))
                self.refresh()
            except (ValueError, OSError) as exc:
                prompter.warning(self, "Could not update pack", str(exc))

    def remove_pack(self):
        pack = self.selected_pack()
        if not pack:
            return
        installed = contentpacks.default_pack_root() / pack.id / pack.version
        if pack.root.resolve() != installed.resolve():
            prompter.information(self, "Source pack", "Only installed packs can be removed. Source directories are never deleted.")
            return
        if prompter.question(self, "Remove content pack", f"Remove {pack.name} {pack.version}?",
                             key='remove_pack') != QMessageBox.StandardButton.Yes:
            return
        try:
            contentpacks.remove_pack(pack.id, pack.version)
            self.refresh()
        except (ValueError, OSError) as exc:
            prompter.warning(self, "Could not remove pack", str(exc))


class _ReocrWorker(QThread):
    """Re-OCR selected cells' source regions off the GUI thread."""
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, path, sources, florence_model_dir=None):
        super().__init__()
        self.path, self.sources = path, deepcopy(sources)
        self.florence_model_dir = florence_model_dir

    def run(self):
        try:
            import guidedocr
            readings = guidedocr.reread_cells(self.path, self.sources, self.isInterruptionRequested,
                                              florence_model_dir=self.florence_model_dir)
            if not self.isInterruptionRequested():
                self.ready.emit(readings)
        except Exception as error:
            if not self.isInterruptionRequested():
                self.failed.emit(str(error))


class MainWindow(QMainWindow):
    # Workflow steps: sidebar rows, stacked pages and Alt+N shortcuts share these.
    IMPORT_STEP, ORGANIZE_STEP, SCAN_STEP, EDIT_STEP, EXPORT_STEP = range(5)
    STEP_LABELS = ['1   Import', '2   Organize PDF', '3   Scan options', '4   Edit', '5   Export']
    # A PDF extraction ended: (succeeded, summary or error). Automation waits on it.
    extraction_finished = pyqtSignal(bool, str)

    @property
    def unsaved_changes(self):
        return getattr(self, '_unsaved_changes', False)

    @unsaved_changes.setter
    def unsaved_changes(self, value):
        self._unsaved_changes = bool(value)
        self._refresh_document_header()

    def _refresh_document_header(self):
        if not hasattr(self, 'document_header'):
            return
        # Step 2 holds a PDF before anything is extracted, so the header must
        # report the staged document rather than claim nothing is open.
        staged = self.organizer.staged_path() if hasattr(self, 'organizer') else ''
        path = self.current_savefile or self.source_pdf_path or self.current_pdf_path or self.current_csv_path
        name = Path(path).name if path else (
            'Untitled table' if self.rows else
            Path(staged).name if staged else 'No document open')
        details = []
        if self.active_sheet:
            details.append(f'Sheet: {self.active_sheet}')
        if self.rows or path:
            details.append('Unsaved changes' if self.unsaved_changes else
                           ('Project saved' if self.current_savefile else 'Not saved as a project'))
        has_source = bool(self.source_pdf_path or self.current_pdf_path)
        self.source_checks_toggle.setEnabled(has_source)
        if not has_source:
            self.source_checks_toggle.setChecked(False)
        count = self._open_review_count() if has_source and hasattr(self, 'guided_review') else 0
        if has_source and self.rows:
            details.append(f'{count} source checks to review' if count else
                           'Compare with source — automated checks do not verify every value')
        elif self.rows:
            details.append('Review not applicable — no source PDF linked')
        elif staged:
            details.append(self.organizer.staged_summary())
        else:
            details.append('Open a PDF, CSV, or saved project to begin')
        current = self.navigation.currentRow()
        if current == self.SCAN_STEP and staged:
            action, step = 'Extract data', self._extract_from_scan_step
        elif current == self.ORGANIZE_STEP and staged:
            action, step = 'Scan options', self.SCAN_STEP
        elif current == self.IMPORT_STEP and staged:
            action, step = 'Organize PDF', self.ORGANIZE_STEP
        elif not self.rows and current == self.IMPORT_STEP:
            # Nothing is open yet: Organize PDF would show an empty organizer.
            action, step = 'Import PDF', self.import_pdf
        elif not self.rows:
            action, step = 'Import a document', self.IMPORT_STEP
        elif current in (self.IMPORT_STEP, self.ORGANIZE_STEP, self.SCAN_STEP):
            action, step = 'Edit data', self.EDIT_STEP
        elif current == self.EXPORT_STEP:
            action, step = 'Back to editing', self.EDIT_STEP
        else:
            action, step = 'Prepare export', self.EXPORT_STEP
        self._document_next_step = step
        if hasattr(self, 'scan_extract_button'):
            self._sync_scan_step()
        busy = getattr(self, '_busy_message', '')
        if busy:
            details.append(busy)
        self.document_header.update_context(name, ' · '.join(details), action,
                                            str(path or staged or name))
        self.document_header.next_action.setEnabled(not bool(busy))

    def _status_message_changed(self, _message):
        self._refresh_document_header()

    def _document_next_action(self):
        step = self._document_next_step
        # Scan options' next move is to publish the page plan and extract.
        if callable(step):
            step()
        else:
            self.navigation.setCurrentRow(step)

    def show_import_options(self):
        """File › Scan options…: open the Scan options step."""
        self.navigation.setCurrentRow(self.SCAN_STEP)
        self.pack_selector.setFocus(Qt.FocusReason.OtherFocusReason)

    def _stored_recognition_mode(self, frozen=False):
        """The saved text-recognition mode, understanding the old boolean value.

        The setting used to be a bool, so a stored 'true'/'false' must keep
        meaning what it did; only an unset value picks up the new default.
        """
        from tableocr import AUTO_RECOGNITION, FLORENCE_RECOGNITION
        stored = self.settings.value('table_ocr', None)
        if stored is None or str(stored).casefold() == AUTO_RECOGNITION:
            return AUTO_RECOGNITION
        if str(stored).casefold() == FLORENCE_RECOGNITION:
            return FLORENCE_RECOGNITION
        if isinstance(stored, bool):
            return stored
        return str(stored).casefold() in ('true', '1')

    def _sync_scan_resolution(self):
        """Only table-aware OCR renders the page itself, so only it has a DPI."""
        from tableocr import AUTO_RECOGNITION, FLORENCE_RECOGNITION
        mode = self.ocr_mode.currentData()
        table_aware = mode is True or mode in (AUTO_RECOGNITION, FLORENCE_RECOGNITION)
        self.ocr_dpi.setEnabled(table_aware)
        from tableocr import AUTO_DPI, FLORENCE_DPI
        self.ocr_dpi.setItemText(self.ocr_dpi.findData(AUTO_DPI),
                                 f'Auto — {FLORENCE_DPI} DPI for Florence-2'
                                 if mode == FLORENCE_RECOGNITION else 'Auto — compare all, keep best')
        if not table_aware:
            self.ocr_dpi.setToolTip('Scan resolution applies to table-aware OCR. '
                                    'Whole-page OCR (OCRmyPDF) chooses its own.')
        elif mode == FLORENCE_RECOGNITION:
            self.ocr_dpi.setToolTip('Florence-2 reads at one resolution: Auto means 300 DPI, '
                                    'because comparing all three would triple an already slow run.')
        else:
            self.ocr_dpi.setToolTip(self._scan_resolution_tip)
        self._sync_florence_controls()
        self._refresh_import_summary()

    def _florence_enabled(self):
        return self.settings.value('experimental_florence', False, type=bool)

    def _set_florence_enabled(self, enabled):
        self.settings.setValue('experimental_florence', bool(enabled))
        self._apply_florence_enabled()
        self._offer_rescan_for_selection()

    def _apply_florence_enabled(self):
        """Florence-2 appears in Scan options and Edit only when the preference is on."""
        from tableocr import FLORENCE_RECOGNITION
        enabled = self._florence_enabled()
        index = self.ocr_mode.findData(FLORENCE_RECOGNITION)
        view = self.ocr_mode.view()
        if index >= 0:
            view.setRowHidden(index, not enabled)
            self.ocr_mode.model().item(index).setEnabled(enabled)
            if not enabled and self.ocr_mode.currentIndex() == index:
                # Never leave a hidden reader selected; table-aware OCR is the closest.
                self.ocr_mode.setCurrentIndex(self.ocr_mode.findData(True))
        if not enabled:
            self.scan_florence_fallback.setChecked(False)
        for widget in (self.scan_florence_fallback, self._fallback_hint):
            widget.setVisible(enabled)
        if hasattr(self, 'florence_cells_button'):
            self.florence_cells_button.setVisible(enabled)
        if hasattr(self, 'guided_review'):
            self.guided_review.update_view()
        self._sync_florence_controls()

    def _florence_selected(self):
        from tableocr import FLORENCE_RECOGNITION
        return self._florence_enabled() and self.ocr_mode.currentData() == FLORENCE_RECOGNITION

    def _florence_model_dir(self):
        """Resolve the same checkpoint shown in Dependencies."""
        import florenceocr
        return florenceocr.resolve_model_dir(self.settings.value('florence_model_dir', ''))

    def _florence_problem(self, short=False):
        """Why Florence-2 cannot run right now, or None when it can.

        `short` is the one-line form for the Scan options notice.
        """
        import florenceocr
        if not florenceocr.runtime_available():
            return ('install libraries in Preferences → Dependencies' if short else
                    'PyTorch and Transformers are not installed, so the local Florence-2 model cannot '
                    'run. Install them with Dependencies and Python runtime → Install Florence-2 '
                    'libraries, then apply the managed venv and restart.')
        if self._florence_model_dir() is None:
            return ('download the model in Preferences → Dependencies' if short else
                    'No local Florence-2 checkpoint was found. Use Dependencies and Python runtime → '
                    'Download Florence-2 model, or choose an existing model folder.')
        return None

    def _sync_florence_controls(self):
        if not hasattr(self, 'florence_row'):
            return
        selected = self._florence_selected()
        show_model = self._florence_enabled() and (selected or self.scan_florence_fallback.isChecked())
        self._import_form.setRowVisible(self.florence_row, show_model)
        if not show_model:
            return
        model = self._florence_model_dir()
        problem = self._florence_problem(short=True)
        self.florence_setup_button.setVisible(bool(problem))
        self.florence_row.setMinimumHeight(
            self.florence_setup_button.sizeHint().height() if problem else 0)
        # Short enough to stay legible in the compact window; detail is in the tooltip.
        self.florence_warning.setText(
            f'⚠ Experimental: {problem}' if problem else
            '⚠ Experimental and slow: verify every value against the PDF')
        self.florence_warning.setToolTip(
            'Florence-2 reads each table region with a local AI model and reports no '
            'confidence scores, so check every value. On a CPU that takes '
            'roughly 15–20 seconds per region, against well under a second for Tesseract. '
            'Documents are never uploaded. OCR runs offline. Auto never uses Florence.'
            + (f'\n\nModel folder: {model}' if model else '')
            + (f'\n\n{self._florence_problem()}' if problem else ''))

    def _refresh_import_summary(self, *_):
        from tableocr import AUTO_DPI, FLORENCE_DPI
        resolution = self.ocr_dpi.currentText()
        if self._florence_selected() and self.ocr_dpi.currentData() == AUTO_DPI:
            resolution = f'{FLORENCE_DPI} DPI (Auto)'  # Florence never compares resolutions
        self.import_options_summary.setText(
            f'Next PDF: {self.pack_selector.currentText()} · {self.profile_selector.currentText()} · '
            f'{self.ocr_mode.currentText()} · {resolution}')

    def _toggle_field_mapping(self, visible):
        self.field_mapping_panel.setVisible(visible)
        self.field_mapping_toggle.setText('Field mapping (optional) ▾' if visible else 'Field mapping (optional) ▸')
        self.field_mapping_toggle.setAccessibleName('Hide optional field mapping' if visible else 'Show optional field mapping')
        if visible:
            self.refresh_mapping()

    def __init__(self, name="Summit Form Converter", settings=None):
        super().__init__()
        self.setWindowTitle(name)
        self.resize(1280, 820)
        self.setMinimumSize(940, 650)
        # Source PDF stays in a regular dock splitter: the divider resizes it directly
        # instead of running a dock animation while Qt is rendering PDF pages.
        self.setDockOptions(QMainWindow.DockOption.AllowTabbedDocks)
        # Automation sessions pass a private copy, so they never change saved preferences.
        self.settings = settings if settings is not None else QSettings("Summit", "FormConverter")
        self.dark_mode = self.settings.value("dark_mode", True, type=bool)
        self.setStyleSheet(STYLE if self.dark_mode else LIGHT_STYLE)

        self.assistant = DataAssistant()
        self.rows: list[list[str]] = []
        self.extraction_bundle = None
        self.active_sheet = None
        self._source_selection = None
        self._selecting_from_pdf = False
        self._import_snapshot = None
        # (pack_id, profile_id) that produced the current table from its PDF, and a
        # pending offer to rescan that PDF with a newly installed or chosen pack.
        self._extraction_choice = None
        self._extraction_ocr = None
        self._pending_choice = None
        self._rescan_offer = None
        # Export step → Tables to export: None exports every table in the Edit order.
        self._export_table_choice = None
        # Every tool call that changed this document (automation_tools), saved with the project.
        self.ai_log: list[dict] = []
        # The assistant's proposals in Ask before changes mode (llm_agent), saved with the project.
        self.ai_proposals: list[dict] = []
        # Entries: plain rows (no extraction), or dicts holding a sheet or bundle snapshot.
        self.undo_stack: list[list[list[str]] | dict] = []
        self.redo_stack: list[list[list[str]] | dict] = []
        self.source_pdf_path: str | None = None
        self.current_pdf_path: str | None = None
        self.current_csv_path: str | None = None
        self.current_savefile: str | None = None
        self.unsaved_changes = False
        self.worker = None
        self._workers = set()  # strong refs so a QThread is never destroyed while running
        self._ocr_output: str | None = None
        self._loading_table = False
        self._resetting_columns = False

        self._build_ui()
        from guidedreview import GuidedReview
        self.guided_review = GuidedReview(self)
        self.guided_review.update_view()
        self.edit_splitter.insertWidget(0, self.guided_review)
        self.edit_splitter.setChildrenCollapsible(False)
        self.guided_review.hide()
        self._build_menu()
        self._build_status_bar()
        # A bound method (not a lambda) so PyQt drops the connection when the
        # window is destroyed; a pending status-bar timeout otherwise calls into
        # a freed Python object and segfaults.
        self.statusBar().messageChanged.connect(self._status_message_changed)
        self._refresh_document_header()
        self.statusBar().showMessage("Ready — import a PDF or CSV to begin")

    def _build_ui(self):
        root = QWidget()
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        sidebar = QFrame()
        self.sidebar = sidebar
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(220)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(14, 18, 14, 18)
        brand = QLabel("▲  SUMMIT")
        self.sidebar_brand = brand
        brand.setObjectName("brand")
        brand.setMinimumWidth(0)
        brand.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        side.addWidget(brand)
        subtitle = QLabel("FORM CONVERTER")
        subtitle.setObjectName("eyebrow")
        subtitle.setContentsMargins(12, 0, 0, 18)
        side.addWidget(subtitle)
        from steplist import StepList
        self.navigation = StepList()
        self._navigation_labels = list(self.STEP_LABELS)
        self.navigation.addItems(self._navigation_labels)
        self.navigation.setMinimumWidth(0)
        # Size the step list to its content so it never needs a
        # scrollbar (a scrollbar would cover the numbers in the collapsed rail).
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.navigation.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.navigation.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.navigation.setAccessibleName("Workflow navigation")
        for index, label in enumerate(self._navigation_labels):
            self.navigation.item(index).setToolTip(label)
        self.navigation.currentRowChanged.connect(self._navigate)
        self.navigation.setCurrentRow(0)
        side.addWidget(self.navigation)
        side.addStretch(1)
        privacy = QLabel("●  Local AI\nNo document uploads")
        privacy.setObjectName("muted")
        privacy.setContentsMargins(12, 10, 0, 4)
        side.addWidget(privacy)
        # The collapse toggle lives at the bottom, clear of the logo, and stays
        # visible in both states.
        self.sidebar_toggle = QPushButton("‹")
        self.sidebar_toggle.setObjectName("sidebarToggle")
        self.sidebar_toggle.setCheckable(True)
        self.sidebar_toggle.setFixedSize(36, 32)
        self.sidebar_toggle.setStyleSheet("padding: 0px; font-size: 18pt;")
        self.sidebar_toggle.setShortcut("Ctrl+Shift+B")
        side.addWidget(self.sidebar_toggle, 0, Qt.AlignmentFlag.AlignHCenter)
        self._sidebar_details = (brand, subtitle, privacy)
        self._sidebar_collapsed = False
        self.sidebar_animation = QVariantAnimation(self)
        self.sidebar_animation.setDuration(220)
        self.sidebar_animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.sidebar_animation.valueChanged.connect(self._resize_sidebar)
        self.sidebar_animation.finished.connect(self._finish_sidebar_animation)
        self.sidebar_toggle.toggled.connect(self._set_sidebar_collapsed)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._welcome_page())
        self.organizer = PageOrganizer(self.pages)
        self.organizer.refresh_icons(self.dark_mode)
        self.organizer.ready.connect(lambda path: self.load_pdf(path))
        self.organizer.proceed.connect(lambda: self.navigation.setCurrentRow(self.SCAN_STEP))
        # Page edits change what the header reports, so keep it in step.
        self.organizer.changed.connect(self._refresh_document_header)
        self.organizer.changed.connect(self._refresh_import_preview)
        self.pages.addWidget(self.organizer)
        self._refresh_import_preview()
        # Built before the Edit page, which fills its options card.
        self.pages.addWidget(self._scan_page())
        self.pages.addWidget(self._data_page())
        self.pages.addWidget(self._export_page())
        self.organizer.changed.connect(self._sync_scan_step)
        # Page toolbars have wide buttons, but they must not impose a hard minimum
        # on the splitter; otherwise the PDF divider can only occupy a few slots.
        self.pages.setMinimumWidth(0)
        self.pages.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setObjectName("mainSplitter")
        self.main_splitter.setOpaqueResize(True)  # update continuously under the pointer
        self.main_splitter.setChildrenCollapsible(False)
        workspace = QWidget()
        workspace.setMinimumWidth(0)
        workspace.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        workspace_layout = QVBoxLayout(workspace)
        workspace_layout.setContentsMargins(12, 12, 12, 0)
        from workspace_widgets import DocumentHeader
        self.document_header = DocumentHeader()
        self.document_header.next_action.clicked.connect(self._document_next_action)
        self.document_header.assistant_toggle.toggled.connect(self._toggle_assistant)
        workspace_layout.addWidget(self.document_header)
        workspace_layout.addWidget(self.pages, 1)
        self.main_splitter.addWidget(sidebar)
        self.main_splitter.addWidget(workspace)
        root_layout.addWidget(self.main_splitter, 1)
        self.setCentralWidget(root)
        self._set_sidebar_collapsed(self.settings.value('navigation_collapsed', False, type=bool), animate=False)
        self._fit_navigation_height()
        self._build_pdf_dock()
        self._build_assistant_pane()
        # The assistant recipe runs after a person's own extraction, never during automation.
        self.extraction_finished.connect(lambda ok, _message: ok and self._assistant_after_extraction())

    def _fit_navigation_height(self):
        """Give the step list exactly the height of its rows (never scroll)."""
        self.navigation.refit()

    def _resize_sidebar(self, width):
        width = round(width)
        sizes = self.main_splitter.sizes()
        self.sidebar.setFixedWidth(width)
        if len(sizes) >= 2:
            # QSplitter caches its allocated widths even after a child's fixed
            # width changes. Explicitly give the freed space to the work area,
            # keeping the user's PDF-pane width unchanged.
            total = sum(sizes)
            self.main_splitter.setSizes([width, max(0, total - width - sum(sizes[2:])), *sizes[2:]])

    def _set_sidebar_collapsed(self, collapsed, animate=True):
        self.sidebar_animation.stop()
        start = self.sidebar.width()
        self._sidebar_collapsed = bool(collapsed)
        self.sidebar_toggle.blockSignals(True)
        self.sidebar_toggle.setChecked(self._sidebar_collapsed)
        self.sidebar_toggle.blockSignals(False)
        self.sidebar_toggle.setText("›" if collapsed else "‹")
        action = "Expand navigation" if collapsed else "Collapse navigation"
        self.sidebar_toggle.setToolTip(action + " (Ctrl+Shift+B)")
        self.sidebar_toggle.setAccessibleName(action)
        # Keep the rail readable throughout the transition; restore labels only
        # when expansion finishes, instead of squeezing full words into 64 px.
        for widget in self._sidebar_details:
            widget.hide()
        for index in range(self.navigation.count()):
            item = self.navigation.item(index)
            item.setText(str(index + 1))
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        target = 64 if collapsed else 220
        # The default item padding (14px a side plus margins) needs ~50px, wider
        # than the 36px rail; that overflow is what produced the scrollbar.
        self.navigation.setProperty("rail", self._sidebar_collapsed)
        self.navigation.style().unpolish(self.navigation)
        self.navigation.style().polish(self.navigation)
        self.sidebar.layout().setContentsMargins(*((6, 18, 6, 18) if collapsed else (14, 18, 14, 18)))
        if animate:
            self.settings.setValue('navigation_collapsed', self._sidebar_collapsed)
            self.sidebar_animation.setStartValue(start)
            self.sidebar_animation.setEndValue(target)
            self.sidebar_animation.start()
        else:
            self._resize_sidebar(target)
            self._finish_sidebar_animation()

    def _finish_sidebar_animation(self):
        if not self._sidebar_collapsed:
            for widget in self._sidebar_details:
                widget.show()
            for index, label in enumerate(self._navigation_labels):
                item = self.navigation.item(index)
                item.setText(label)
                item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    def _page_shell(self, eyebrow, title, description):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(36, 28, 36, 28)
        layout.setSpacing(12)
        label = QLabel(eyebrow.upper())
        label.setObjectName("eyebrow")
        heading = QLabel(title)
        heading.setObjectName("title")
        detail = QLabel(description)
        detail.setObjectName("muted")
        detail.setWordWrap(True)
        layout.addWidget(label)
        layout.addWidget(heading)
        layout.addWidget(detail)
        return page, layout

    def _welcome_page(self):
        page, layout = self._page_shell(
            "Start here", "Turn documents into usable data",
            "Organize PDF pages before extraction, or open a CSV or project directly. Then edit and export your data.",
        )
        layout.addSpacing(14)
        self._import_page_layout = layout
        layout.addWidget(self._import_preview_card(), 3)
        drop = DropZone()
        self.drop_zone = drop
        drop.file_dropped.connect(self.open_path)
        layout.addWidget(drop, 1)
        actions = QHBoxLayout()
        pdf = self._button("Import new PDF…", self.import_pdf, primary=True)
        pdf.setToolTip('Start fresh with another PDF. Unsaved page edits are offered '
                       'for saving first.')
        self.add_pdf_button = self._button("Add PDF to document…", self.add_pdf)
        self.add_pdf_button.setToolTip('Append more PDFs to the open document, then arrange '
                                       'the pages in Organize PDF.')
        csv_button = self._button("Import CSV", self.import_csv)
        project = self._button("Open project", self.open_project)
        actions.addWidget(pdf)
        actions.addWidget(self.add_pdf_button)
        actions.addWidget(csv_button)
        actions.addWidget(project)
        actions.addStretch()
        layout.addLayout(actions)
        guided_row = QHBoxLayout()
        guided_note = QLabel('Have an example of the result you want? The assistant can make this PDF '
                             'look like it, step by step while you watch.')
        guided_note.setObjectName('muted')
        guided_note.setWordWrap(True)
        self.guided_button = self._button("Convert like an example…", self.start_guided_conversion)
        self.guided_button.setToolTip('Guided conversion: give a PDF and an example of the result you want, '
                                      'and the assistant works through each step here while you watch.')
        guided_row.addWidget(guided_note, 1)
        guided_row.addWidget(self.guided_button)
        layout.addLayout(guided_row)
        # The settings themselves live on the Scan options step; this line
        # just says what the next extraction will use.
        self.import_options_summary = QLabel()
        self.import_options_summary.setObjectName('muted')
        self.import_options_summary.setWordWrap(True)
        self.import_options_summary.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.import_options_summary)
        return page

    def _scan_page(self):
        """Step 3: pack, profile and OCR settings, then extract."""
        page, layout = self._page_shell(
            'Step 3', 'Scan options',
            'Choose how Summit reads the PDF: which content pack recognizes the form and how '
            'the text is recognized. Nothing is scanned until you click Extract data.')
        layout.addSpacing(8)
        layout.addWidget(self._rescan_notice())
        self.import_options = QFrame()
        self.import_options.setObjectName('card')
        self.import_options_layout = QVBoxLayout(self.import_options)
        self.import_options_layout.setContentsMargins(18, 16, 18, 16)
        layout.addWidget(self.import_options)
        actions = QHBoxLayout()
        self.scan_back_button = self._button('← Organize PDF',
                                              lambda: self.navigation.setCurrentRow(self.ORGANIZE_STEP))
        self.scan_extract_button = self._button('Extract data', self._extract_from_scan_step, primary=True)
        self.scan_extract_button.setToolTip('Extract tables from the organized pages with these settings.')
        actions.addWidget(self.scan_back_button)
        actions.addStretch()
        actions.addWidget(self.scan_extract_button)
        layout.addLayout(actions)
        layout.addStretch(1)
        return page

    def _extract_from_scan_step(self):
        """Extract the staged plan; once extracted, re-extract with the current settings."""
        if hasattr(self, '_extraction_controls') or getattr(self, '_busy_message', ''):
            return
        if self.organizer.staged_path():
            self.organizer.continue_to_extraction()
        elif self.source_pdf_path or self.current_pdf_path:
            self._rescan_offer = {'choice': self._current_choice(), 'installed': None}
            self.rescan_current_pdf()

    def _sync_scan_step(self):
        staged = self.organizer.staged_path()
        source = staged or self.source_pdf_path or self.current_pdf_path
        extracted = not staged and bool(self.rows) and self._extraction_choice is not None
        busy = bool(getattr(self, '_busy_message', '')) or hasattr(self, '_extraction_controls')
        self.scan_extract_button.setEnabled(bool(source) and not busy)
        self.scan_extract_button.setText('Extract again' if extracted else 'Extract data')
        self.scan_extract_button.setToolTip(
            'Import a PDF first.' if not source else
            'Rebuild the table from the source PDF with these settings.' if extracted else
            'Extract tables from the organized pages with these settings.')

    def _import_preview_card(self):
        """Title and live preview of the PDF this session is working on."""
        self.import_preview = QFrame()
        self.import_preview.setObjectName('card')
        self.import_preview.setAccessibleName('Imported PDF preview')
        column = QVBoxLayout(self.import_preview)
        column.setContentsMargins(16, 12, 16, 12)
        heading = QHBoxLayout()
        text = QVBoxLayout()
        text.setSpacing(2)
        self.import_preview_title = QLabel()
        self.import_preview_title.setObjectName('noticeTitle')
        self.import_preview_title.setTextFormat(Qt.TextFormat.PlainText)
        self.import_preview_title.setSizePolicy(QSizePolicy.Policy.Ignored,
                                                QSizePolicy.Policy.Preferred)
        self.import_preview_detail = QLabel()
        self.import_preview_detail.setObjectName('muted')
        self.import_preview_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.import_preview_detail.setWordWrap(True)
        text.addWidget(self.import_preview_title)
        text.addWidget(self.import_preview_detail)
        heading.addLayout(text, 1)
        self.import_preview_arrange = self._button(
            'Arrange pages', lambda: self.navigation.setCurrentRow(self.ORGANIZE_STEP))
        self.import_preview_arrange.setToolTip('Remove, reorder, rotate or splice pages in Organize PDF.')
        heading.addWidget(self.import_preview_arrange, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(heading)
        from pdfsourceview import ZoomPdfView
        self.import_preview_view = ZoomPdfView(None)
        self.import_preview_view.setPageMode(QPdfView.PageMode.MultiPage)
        self.import_preview_view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        self.import_preview_view.setToolTip('Ctrl+scroll to zoom.')
        self.import_preview_view.setMinimumHeight(160)
        column.addWidget(self.import_preview_view, 1)
        self.import_preview.hide()
        return self.import_preview

    def _refresh_import_preview(self):
        """Show what is open: the staged page plan, else the extracted source."""
        if not hasattr(self, 'import_preview') or not hasattr(self, 'organizer'):
            return
        staged = self.organizer.staged_path()
        source = self.source_pdf_path or self.current_pdf_path
        document = (self.organizer.document if staged else
                    self.pdf_document if source and hasattr(self, 'pdf_document') else None)
        self.add_pdf_button.setEnabled(bool(staged))
        self.add_pdf_button.setToolTip(
            'Append more PDFs to the open document, then arrange the pages in Organize PDF.'
            if staged else 'Import a PDF first; then more can be added to it.')
        if document is None:
            self.import_preview.hide()
            self.drop_zone.set_compact(False)
            self._import_page_layout.setStretchFactor(self.drop_zone, 1)
            self.drop_zone.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            return
        if self.import_preview_view.document() is not document:
            self.import_preview_view.setDocument(document)
        self.import_preview_title.setText(Path(staged or source).name)
        parts = [self.organizer.staged_summary()] if staged else []
        if self._extraction_choice is not None:
            parts.append(f'extracted with {self._choice_label(self._extraction_choice)}')
        elif staged:
            parts.append('not extracted yet — set scan options in step 3, then extract')
        self.import_preview_detail.setText(' · '.join(p for p in parts if p))
        self.import_preview_arrange.setVisible(bool(staged))
        self.import_preview.show()
        self.drop_zone.set_compact(True)
        # The preview is what matters now; the drop target shrinks to a strip.
        self._import_page_layout.setStretchFactor(self.drop_zone, 0)
        self.drop_zone.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

    def _rescan_notice(self):
        """Card offering to re-extract the open PDF with a different extraction pack."""
        self.rescan_notice = QFrame()
        self.rescan_notice.setObjectName('notice')
        self.rescan_notice.setAccessibleName('Rescan the open PDF')
        row = QHBoxLayout(self.rescan_notice)
        row.setContentsMargins(16, 12, 12, 12)
        row.setSpacing(12)
        text = QVBoxLayout()
        text.setSpacing(3)
        self.rescan_title = QLabel()
        self.rescan_title.setObjectName('noticeTitle')
        self.rescan_title.setWordWrap(True)
        self.rescan_detail = QLabel()
        self.rescan_detail.setObjectName('muted')
        self.rescan_detail.setStyleSheet('background: transparent;')
        self.rescan_detail.setWordWrap(True)
        for label in (self.rescan_title, self.rescan_detail):
            label.setTextFormat(Qt.TextFormat.PlainText)
            text.addWidget(label)
        row.addLayout(text, 1)
        self.rescan_button = self._button('Rescan', self.rescan_current_pdf, primary=True)
        self.rescan_dismiss_button = self._button('Not now', self.dismiss_rescan_offer)
        self.rescan_dismiss_button.setToolTip('Keep the current table. The pack stays selected for the next PDF.')
        for button in (self.rescan_button, self.rescan_dismiss_button):
            row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.rescan_notice.hide()
        return self.rescan_notice

    def _toggle_source_checks(self, visible):
        self.guided_review.setVisible(visible)
        self.source_checks_toggle.setText('Hide source checks' if visible else 'Source checks')
        if visible:
            self._show_pdf_pane()
            self.guided_review.activate()
            self.edit_splitter.setSizes([1, 1])
        else:
            self.guided_review.mode.setCurrentIndex(0)

    def _tally_page(self):
        page, layout = self._page_shell(
            "Review Queue", "Review document results",
            "Check which pack records are safe to use. Select a result to open its original PDF page and see why it passed, was repaired, or needs review.",
        )
        toolbar = QHBoxLayout()
        toolbar.addWidget(self._button("Check imported PDF", self.audit_imported_pdf, primary=True))
        toolbar.addWidget(self._button("Add PDFs…", self.import_tallies))
        self.accept_record_button = self._button("Accept record", self.approve_selected_record)
        self.exclude_record_button = self._button("Exclude from batch", self.exclude_selected_record)
        self.accept_record_button.setToolTip("Use only after checking a Needs review record against its source page; accepted records are included in delivery.")
        self.exclude_record_button.setToolTip("Use for a duplicate, unrelated, or intentionally omitted record; excluded records are kept out of delivery.")
        self.accept_record_button.setEnabled(False)
        self.exclude_record_button.setEnabled(False)
        toolbar.addWidget(self.accept_record_button)
        toolbar.addWidget(self.exclude_record_button)
        toolbar.addWidget(self._button("Focus source", self.show_tally_source))
        use_checked = self._button("Open accepted records", self.send_verified_tallies)
        toolbar.addWidget(use_checked)
        # This is the outcome action; never let a narrow toolbar turn it into an
        # unreadable, clipped label.
        use_checked.setMinimumWidth(270)
        toolbar.addWidget(use_checked)
        toolbar.addStretch()
        self.tally_summary = QLabel("No tally sheets checked")
        self.tally_summary.setObjectName("muted")
        toolbar.addWidget(self.tally_summary)
        layout.addLayout(toolbar)

        guide = QFrame()
        guide.setObjectName("card")
        guide_layout = QHBoxLayout(guide)
        guide_layout.setContentsMargins(12, 10, 12, 10)
        guide_text = QLabel(
            "<b>1. Check</b> the imported PDF. &nbsp;&nbsp; "
            "<b>2. Review</b> only <i>Needs review</i> records against the source page. &nbsp;&nbsp; "
            "<b>3. Decide</b>: accept it for delivery, or exclude it from this batch. Ready records need no action."
        )
        guide_text.setWordWrap(True)
        guide_layout.addWidget(guide_text, 1)
        layout.addWidget(guide)

        self.tally_notice = QLabel("No results yet. Import a PDF; checks run automatically according to Preferences.")
        self.tally_notice.setObjectName("muted")
        self.tally_notice.setWordWrap(True)
        layout.addWidget(self.tally_notice)

        self.tally_table = QTableWidget(0, 6)
        self.tally_table.setHorizontalHeaderLabels([
            "Result", "Supplier", "Pack / Bundle", "Page", "Record", "What to do",
        ])
        self.tally_table.setAlternatingRowColors(True)
        self.tally_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tally_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tally_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tally_table.horizontalHeader().setStretchLastSection(True)
        self.tally_table.itemSelectionChanged.connect(self.show_tally_source)
        self.tally_table.itemSelectionChanged.connect(self._refresh_record_actions)
        layout.addWidget(self.tally_table, 1)

        self.tally_detail = QTextBrowser()
        self.tally_detail.setObjectName("card")
        self.tally_detail.setMaximumHeight(126)
        self.tally_detail.setHtml("<b>Select a result</b><br>Its checks and source page will appear here and in the right-hand PDF panel.")
        layout.addWidget(self.tally_detail)
        return page

    def _data_page(self):
        page, layout = self._page_shell(
            "Step 4", "Edit your data",
            "Edit it like a spreadsheet — copy and paste with other apps, sort, fill, find and replace — "
            "or ask Summit AI to clean the table for you. Press F1 for keyboard shortcuts.",
        )
        # The table needs every pixel: no page banner here, tight margins.
        for index in range(3):
            banner = layout.itemAt(index).widget()
            if banner is not None:
                banner.hide()
        layout.setContentsMargins(12, 6, 12, 4)
        layout.setSpacing(4)
        toolbar = QHBoxLayout()
        self._data_toolbar_row = toolbar
        self.sheet_selector = QComboBox()
        self.sheet_selector.setToolTip("Extraction sheet")
        self.sheet_selector.currentIndexChanged.connect(self._sheet_index_changed)
        self.sheet_selector.hide()
        toolbar.addWidget(self.sheet_selector)
        toolbar.addWidget(self._button("✦  Auto clean", self.auto_clean, primary=True))
        self.pdf_visibility_button = self._button("Show PDF", self.toggle_pdf_pane)
        self._update_pdf_visibility_button(False)
        toolbar.addWidget(self.pdf_visibility_button)
        self.source_checks_toggle = QPushButton('Source checks')
        self.source_checks_toggle.setCheckable(True)
        self.source_checks_toggle.setEnabled(False)
        self.source_checks_toggle.setToolTip('Compare flagged values and re-read regions from the source PDF')
        self.source_checks_toggle.toggled.connect(self._toggle_source_checks)
        toolbar.addWidget(self.source_checks_toggle)
        self.fill_linked_button = QPushButton('Update linked cells…')
        self.fill_linked_button.setToolTip('Copy this value to other cells read from the same spot on the PDF')
        self.fill_linked_button.clicked.connect(self.fill_linked_from_current)
        self.fill_linked_button.hide()
        toolbar.addWidget(self.fill_linked_button)
        self.reocr_button = QPushButton('Run Tesseract on Selected')
        self.reocr_button.setToolTip('Re-read the selected cells from the source PDF with Tesseract. '
                                     'You review the readings before anything changes.')
        self.reocr_button.clicked.connect(self.run_tesseract_on_selected)
        toolbar.addWidget(self.reocr_button)
        self.florence_cells_button = QPushButton('Run Florence on Selected')
        self.florence_cells_button.setToolTip(
            'Re-read the selected cells with the local Florence-2 model (experimental, several seconds '
            'per cell on a CPU). You review the readings before anything changes.')
        self.florence_cells_button.clicked.connect(self.run_florence_on_selected)
        toolbar.addWidget(self.florence_cells_button)
        toolbar.addStretch()
        self.data_summary = QLabel("No data loaded")
        self.data_summary.setObjectName("muted")
        toolbar.addWidget(self.data_summary)
        layout.addLayout(toolbar)
        pack_bar = QFormLayout()
        pack_bar.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        pack_bar.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.pack_selector = QComboBox()
        pack_bar.addRow('Extraction pack', self.pack_selector)
        self.profile_selector = QComboBox()
        pack_bar.addRow('Company profile', self.profile_selector)
        pack_bar.addRow(self._button('Manage packs…', self.manage_content_packs))
        # Options the selected extraction pack declares (e.g. how to lay out tallies).
        self.pack_option_selector = QComboBox()
        self.pack_option_selector.currentIndexChanged.connect(self._remember_pack_option)
        pack_bar.addRow('Bundle tallies', self.pack_option_selector)
        self._pack_option_form = pack_bar
        self.ocr_mode = QComboBox()
        from tableocr import AUTO_RECOGNITION, FLORENCE_RECOGNITION
        self.ocr_mode.addItem('Auto — compare both, keep best', AUTO_RECOGNITION)
        self.ocr_mode.addItem('Whole-page OCR (external OCRmyPDF)', False)
        self.ocr_mode.addItem('Table-aware OCR (original PDF)', True)
        self.ocr_mode.addItem('Florence-2 local AI (experimental, slow)', FLORENCE_RECOGNITION)
        self.ocr_mode.setToolTip(
            'Neither mode wins in general: whole-page OCR keeps an existing text layer '
            'and reads prose well, while table-aware OCR re-renders the page and can '
            'recover ruled tables the other flattens.\n'
            'Auto runs both (and every scan resolution) and keeps whichever result a '
            'content pack recognizes with its totals reconciled — accurate but much '
            'slower. Pick one mode to extract with just that one.\n'
            'Florence-2 (experimental) is table-aware OCR read by a local AI model. '
            'It is never part of Auto.')
        from appinfo import install_kind
        frozen = install_kind() == 'frozen'
        self.ocr_mode.setCurrentIndex(max(0, self.ocr_mode.findData(
            self._stored_recognition_mode(frozen))))
        if frozen:
            import shutil
            if not shutil.which('ocrmypdf'):
                # Bundled Python has no standalone pip/ocrmypdf entry point.
                # Table-aware OCR is shipped in the bundle and needs Tesseract
                # only, so no Python installation is needed by Windows users.
                if self.ocr_mode.currentData() is False:
                    self.ocr_mode.setCurrentIndex(self.ocr_mode.findData(True))
                self.ocr_mode.model().item(self.ocr_mode.findData(False)).setEnabled(False)
                self.ocr_mode.setToolTip('This installer includes table-aware OCR. Install Tesseract through Dependencies. '
                                        'Whole-page OCR is available only with an external OCRmyPDF installation.')
        self.ocr_mode.currentIndexChanged.connect(
            lambda: self.settings.setValue('table_ocr', self.ocr_mode.currentData()))
        pack_bar.addRow('Text recognition', self.ocr_mode)
        self.ocr_dpi = QComboBox()
        from tableocr import AUTO_DPI, DPI_CHOICES
        self.ocr_dpi.addItem('Auto — compare all, keep best', AUTO_DPI)
        for dpi in DPI_CHOICES:
            self.ocr_dpi.addItem(f'{dpi} DPI', dpi)
        self.ocr_dpi.setToolTip(
            'Scan quality decides what OCR can read, and higher is not reliably better: '
            'one resolution may drop a table row another reads cleanly.\n'
            'Auto runs OCR at every resolution and keeps whichever result a content pack '
            'recognizes with its totals reconciled — accurate but several times slower. '
            'Pick a fixed resolution to extract once.')
        self._scan_resolution_tip = self.ocr_dpi.toolTip()
        self.ocr_dpi.setCurrentIndex(max(0, self.ocr_dpi.findData(
            self.settings.value('table_ocr_dpi', AUTO_DPI, type=int))))
        self.ocr_dpi.currentIndexChanged.connect(
            lambda: self.settings.setValue('table_ocr_dpi', self.ocr_dpi.currentData()))
        pack_bar.addRow('Scan resolution', self.ocr_dpi)
        # Experimental local AI: only visible while Florence-2 is selected.
        self.florence_row = QWidget()
        florence_layout = QHBoxLayout(self.florence_row)
        florence_layout.setContentsMargins(0, 0, 0, 0)
        self.florence_warning = QLabel()
        self.florence_warning.setObjectName('experimental')
        self.florence_warning.setWordWrap(True)
        florence_layout.addWidget(self.florence_warning, 1)
        self.florence_setup_button = self._button('Open Dependencies…', self.manage_dependencies)
        self.florence_setup_button.setToolTip('Open Dependencies and Python runtime to set up Florence-2.')
        florence_layout.addWidget(self.florence_setup_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.scan_florence_fallback = QCheckBox('Use Florence-2 as fallback (experimental)')
        self.scan_florence_fallback.setToolTip(
            'During extraction, Tesseract reads every cell first. Florence-2 then gives a second '
            'opinion on up to 60 uncertain words per document, numbers first. Agreement confirms a '
            'value; disagreement keeps Tesseract\'s reading and shows Florence\'s for review. '
            'Adds several minutes on a CPU. Also applies to Source checks → Re-read.')
        fallback_controls = QWidget()
        fallback_layout = QVBoxLayout(fallback_controls)
        fallback_layout.setContentsMargins(0, 0, 0, 0)
        fallback_layout.addWidget(self.scan_florence_fallback)
        fallback_hint = QLabel('Rereads failed cells automatically during extraction; slower. '
                               'Applies to table-aware OCR, including Auto.')
        fallback_hint.setWordWrap(True)
        fallback_hint.setObjectName('muted')
        fallback_layout.addWidget(fallback_hint)
        self.scan_tesseract_reread = QCheckBox('Re-read problem cells with Tesseract')
        self.scan_tesseract_reread.setToolTip(
            'After the scan, Tesseract reads each uncertain word again on its own, as Run Tesseract '
            'on Selected does. A confident new reading replaces the original; the rest stay flagged. '
            'Adds about a minute on a long scan.')
        fallback_layout.insertWidget(0, self.scan_tesseract_reread)
        pack_bar.addRow('OCR fallback', fallback_controls)
        pack_bar.addRow('Local AI', self.florence_row)
        self._import_form = pack_bar
        self.scan_florence_fallback.toggled.connect(self._sync_florence_controls)
        self._fallback_hint = fallback_hint
        # Scan resolution is a table-aware OCR setting; OCRmyPDF renders at its
        # own. Showing it live in whole-page mode invites changing a setting
        # that cannot take effect.
        self.ocr_mode.currentIndexChanged.connect(self._sync_scan_resolution)
        self._sync_scan_resolution()
        note = QLabel('These settings are used when you click Extract data. Once a PDF has been '
                      'extracted, changing them offers to extract it again. CSV imports do not use OCR.')
        note.setWordWrap(True)
        note.setObjectName('muted')
        self.import_options_layout.addWidget(note)
        self.import_options_layout.addLayout(pack_bar)
        self._refresh_pack_choices(self.settings.value('pack_id', 'auto'),
                                   self.settings.value('profile_id', '') or None)
        self.pack_selector.currentIndexChanged.connect(self._pack_changed)
        self.profile_selector.currentIndexChanged.connect(self._remember_pack_choices)
        for control in (self.pack_selector, self.profile_selector, self.ocr_mode, self.ocr_dpi):
            control.currentIndexChanged.connect(self._refresh_import_summary)
        # Pack changes already offer a rescan; OCR changes must too, or settings
        # changed after import would silently do nothing.
        for control in (self.ocr_mode, self.ocr_dpi):
            control.currentIndexChanged.connect(self._offer_rescan_for_selection)
        self.scan_florence_fallback.toggled.connect(self._offer_rescan_for_selection)
        self.scan_florence_fallback.setChecked(
            self._florence_enabled() and self.settings.value('florence_fallback', False, type=bool))
        self.scan_florence_fallback.toggled.connect(
            lambda on: self.settings.setValue('florence_fallback', on))
        self.scan_tesseract_reread.setChecked(self.settings.value('tesseract_reread', True, type=bool))
        self.scan_tesseract_reread.toggled.connect(
            lambda on: self.settings.setValue('tesseract_reread', on))
        self.scan_tesseract_reread.toggled.connect(self._offer_rescan_for_selection)
        self._refresh_import_summary()
        self._apply_florence_enabled()
        self.extraction_summary = QLabel()
        self.extraction_summary.setWordWrap(True)
        self.extraction_summary.hide()
        layout.addWidget(self.extraction_summary)

        self.find_bar = FindBar()
        layout.addWidget(self.find_bar)

        content = QHBoxLayout()
        table_column = QVBoxLayout()
        table_column.setSpacing(4)
        self.table = SheetTable()
        from review_widgets import UncertaintyDelegate
        self.table.setItemDelegate(UncertaintyDelegate(self.table))
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionsMovable(True)
        self.table.horizontalHeader().setToolTip(
            'Drag column headers to reorder columns. The new order is saved and used in exports.')
        self.table.horizontalHeader().sectionMoved.connect(self._columns_reordered)
        self.table.itemChanged.connect(self._table_edited)
        self.table.currentCellChanged.connect(self._highlight_pdf_cell)
        self.table.currentCellChanged.connect(self._update_linked_fill)
        self.table.currentCellChanged.connect(self._update_reference_viewer)
        self.report_heading = QLabel()
        self.report_heading.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.report_heading.setTextFormat(Qt.TextFormat.RichText)
        self.report_heading.hide()
        table_column.addWidget(self.report_heading)
        reference_row = QHBoxLayout()
        reference_row.setSpacing(4)
        reference_row.addWidget(QLabel('fx'))
        self.formula_bar = QLineEdit()
        reference_row.addWidget(self.formula_bar, 2)
        reference_row.addWidget(QLabel('Ref'))
        self.reference_viewer = QLineEdit()
        self.reference_viewer.setReadOnly(True)
        self.reference_viewer.setPlaceholderText('Select a cell to inspect its source')
        self.reference_viewer.setToolTip('Syntactic reference to the source PDF position or another table cell')
        self.reference_viewer.setMinimumWidth(200)
        reference_row.addWidget(self.reference_viewer, 3)
        self.recheck_cell = QCheckBox('✓')
        self.recheck_cell.setToolTip('Double-check this cell. Cells the scan flagged start ticked; untick one once '
                                     'it matches the PDF. Excel and PDF exports highlight it too, unless '
                                     'Highlight cells marked ✓ is unticked on the Export step.')
        self.recheck_cell.setAccessibleName('Needs double-check')
        self.recheck_cell.toggled.connect(self._set_cell_recheck)
        reference_row.addWidget(self.recheck_cell)
        table_column.addLayout(reference_row)
        self.formula_bar.setPlaceholderText('Cell contents — type =G6+G7, =SUM(G5:G9)*0.00236 …, Enter to apply')
        self.formula_bar.setToolTip(
            'Shows the selected cell. Edit and press Enter to change it. Start with = for math: '
            '+ - * / ^ ( ), cell references like G6 (same addresses as the Reference box and Excel), '
            'ranges like G5:G9, and SUM, AVERAGE, MIN, MAX, COUNT, COUNTA, PRODUCT, STDEV, VAR, ROUND, ABS. '
            'As in Excel, SUM and the other totals skip blank and text cells.')
        self.formula_bar.returnPressed.connect(self._commit_formula_bar)
        self.table.currentCellChanged.connect(self._refresh_formula_bar)
        self.table.itemChanged.connect(self._refresh_formula_bar)
        self.edit_splitter = QSplitter(Qt.Orientation.Vertical)
        self.edit_splitter.addWidget(self.table)
        table_column.addWidget(self.edit_splitter, 1)
        self.selection_stats = QLabel("")
        self.selection_stats.setObjectName("muted")
        self.selection_stats.setAlignment(Qt.AlignmentFlag.AlignRight)
        table_column.addWidget(self.selection_stats)
        content.addLayout(table_column, 3)

        self.sheet = SpreadsheetController(self, self.table, page, self.find_bar, self.selection_stats)
        self.edit_toolbar = self.sheet.create_toolbar()
        # Spreadsheet icons share the action-button row instead of taking their own line.
        toolbar.insertWidget(toolbar.count() - 2, self.edit_toolbar)
        layout.addLayout(content, 1)
        self.field_mapping_toggle = QPushButton('Field mapping (optional) ▸')
        self.field_mapping_toggle.setCheckable(True)
        self.field_mapping_toggle.setAccessibleName('Show optional field mapping')
        self.field_mapping_toggle.toggled.connect(self._toggle_field_mapping)
        layout.addWidget(self.field_mapping_toggle)
        self.field_mapping_panel = self._field_mapping_panel()
        self.field_mapping_panel.setMaximumHeight(220)
        self.field_mapping_panel.hide()
        layout.addWidget(self.field_mapping_panel)
        return page

    def _build_pdf_dock(self):
        self.pdf_document = QPdfDocument(self)
        self.pdf_search_model = QPdfSearchModel(self)
        self.pdf_search_model.setDocument(self.pdf_document)

        self.pdf_view = SourcePdfView(None)
        self.pdf_view.valueClicked.connect(self._select_cell_from_pdf)
        self.pdf_view.setToolTip('Click a value to select its table cell. Ctrl+scroll zooms. '
                                 'Drawing and table-guide tools use their own gestures.')
        self.pdf_view.setDocument(self.pdf_document)
        self.pdf_view.setSearchModel(self.pdf_search_model)
        self.pdf_view.setPageMode(QPdfView.PageMode.MultiPage)
        # Keep document scale stable while the user drags the source-pane divider.
        # FitToWidth is an explicit opt-in action below, because it intentionally
        # changes scale with every pane-width change.
        self.pdf_view.setZoomMode(QPdfView.ZoomMode.Custom)
        self.pdf_view.setZoomFactor(1.0)

        panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(6, 6, 6, 6)
        controls = QHBoxLayout()
        self.pdf_match_label = QLabel("Click a PDF value to select its table cell")
        self.pdf_match_label.setObjectName("muted")
        self.pdf_match_label.setWordWrap(True)
        self.pdf_match_label.setMinimumWidth(0)
        self.pdf_match_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.pdf_match_label.setToolTip('Click a PDF value to select its table cell, or select a table cell to highlight its source in the PDF.')
        controls.addWidget(self.pdf_match_label, 1)
        # Connected now that the label exists; wheel zoom then reports its
        # scale exactly as the buttons do.
        self.pdf_view.zoomChanged.connect(self._show_pdf_zoom)
        fit_button = self._button("Fit width", self.pdf_view.fit_width)
        fit_button.setToolTip("Fit the PDF to the viewer width (Ctrl+0)")
        controls.addWidget(fit_button)
        zoom_out = self._button("−", lambda: self._zoom_pdf(1 / 1.2))
        zoom_out.setToolTip("Zoom out (Ctrl+- or Ctrl+scroll)")
        controls.addWidget(zoom_out)
        zoom_in = self._button("+", lambda: self._zoom_pdf(1.2))
        zoom_in.setToolTip("Zoom in (Ctrl++, Ctrl+= or Ctrl+scroll)")
        controls.addWidget(zoom_in)
        controls.addWidget(self._button("Open externally", self.open_pdf_externally))
        # The PDF already scrolls to and outlines the source region. A second,
        # enlarged copy is opt-in so the page is not shown twice by default.
        self.crop_toggle = QPushButton("Zoomed crop")
        self.crop_toggle.setCheckable(True)
        self.crop_toggle.setChecked(self.settings.value('show_source_crop', False, type=bool))
        self.crop_toggle.setToolTip("Also show an enlarged copy of the highlighted area below the PDF.")
        self.crop_toggle.toggled.connect(self._toggle_source_crop)
        controls.addWidget(self.crop_toggle)
        panel_layout.addLayout(controls)
        panel_layout.addWidget(self.pdf_view, 1)
        # The selected cell, enlarged: its own zoom, remembered between runs.
        self.source_preview = SourcePreview(zoom=self.settings.value('source_crop_zoom',
                                                                      SourcePreview.DEFAULT_ZOOM, type=float))
        self.source_preview.zoomChanged.connect(self._source_crop_zoomed)
        self.source_preview.hide()
        panel_layout.addWidget(self.source_preview)

        # This is deliberately a QSplitter pane rather than a QDockWidget. Dock
        # splitters have discrete layout steps with QPdfView; a normal splitter
        # tracks the pointer continuously and keeps the PDF scale unchanged.
        self.pdf_dock = panel
        self.pdf_dock.setObjectName("sourcePdfPane")
        self.pdf_dock.setMinimumWidth(180)
        self.main_splitter.addWidget(self.pdf_dock)
        self.main_splitter.setCollapsible(self.main_splitter.indexOf(self.pdf_dock), False)
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setStretchFactor(2, 0)
        self._pdf_hidden_by_user = False
        self.pdf_dock.hide()

        self.pdf_search_model.rowsInserted.connect(self._activate_pdf_match)
        self.pdf_search_model.modelReset.connect(self._activate_pdf_match)

        for text, shortcuts, callback in (
            ("Zoom in PDF", ["Ctrl++", "Ctrl+="], lambda: self._zoom_pdf(1.2)),
            ("Zoom out PDF", ["Ctrl+-", "Ctrl+_"], lambda: self._zoom_pdf(1 / 1.2)),
            ("Fit PDF width", ["Ctrl+0"], self.pdf_view.fit_width),
        ):
            action = QAction(text, self)
            action.setShortcuts(shortcuts)
            action.triggered.connect(callback)
            self.addAction(action)
        # Alt+1..5 jump to workflow steps (Ctrl+digits are left to the sheet/PDF).
        for step, label in enumerate(self._navigation_labels):
            action = QAction(f'Go to {label.split(maxsplit=1)[1]}', self)
            action.setShortcut(f"Alt+{step + 1}")
            action.triggered.connect(lambda _=False, row=step: self.navigation.setCurrentRow(row))
            self.addAction(action)

    def _show_pdf_zoom(self, factor):
        if self.pdf_view.zoomMode() == QPdfView.ZoomMode.FitToWidth:
            self.pdf_match_label.setText("Zoom: fit to width")
        else:
            self.pdf_match_label.setText(f"Zoom: {factor * 100:.0f}%")

    def _zoom_pdf(self, multiplier):
        if self.pdf_document.pageCount() == 0:
            return
        # Clamping lives in ZoomPdfView so every pane shares one zoom range,
        # and the label follows from its zoomChanged signal.
        self.pdf_view.zoom_by(multiplier)

    def open_pdf_externally(self):
        external_path = self.current_pdf_path or self.source_pdf_path
        if not external_path:
            prompter.information(self, "No source PDF", "Import a PDF first.")
            return
        try:
            opened_path = open_file(external_path)
            self.statusBar().showMessage(f"Opened externally: {opened_path}", 6000)
        except (OSError, RuntimeError) as error:
            self._show_operation_error("Could not open PDF externally", error)

    def _build_assistant_pane(self):
        """The Assistant pane, a splitter pane on the right; its panel is built on first use."""
        self.assistant_panel = None
        self.assistant_window = None   # the popped-out window, made the first time it is wanted
        self.assistant_pane = QWidget()
        self.assistant_pane.setObjectName('assistantPane')
        self.assistant_pane.setMinimumWidth(280)
        holder = QVBoxLayout(self.assistant_pane)
        holder.setContentsMargins(0, 0, 0, 0)
        self.main_splitter.addWidget(self.assistant_pane)
        self.main_splitter.setCollapsible(self.main_splitter.indexOf(self.assistant_pane), False)
        self.main_splitter.setStretchFactor(self.main_splitter.indexOf(self.assistant_pane), 0)
        self.assistant_pane.hide()

    def ensure_assistant(self):
        """The Assistant panel (`llm_panel`), created the first time it is wanted."""
        if self.assistant_panel is None:
            from llm_panel import AssistantPanel
            self.assistant_panel = AssistantPanel(self)
            self.assistant_pane.layout().addWidget(self.assistant_panel)
        return self.assistant_panel

    def start_guided_conversion(self):
        """File › Guided conversion…: the assistant converts a PDF to look like an example,
        working through each step in this window while the person watches."""
        return self.show_assistant().guided_dialog()

    def show_assistant(self, width=400):
        panel = self.ensure_assistant()
        if self.settings.value('ai/popped_out', False, type=bool):
            self._show_assistant_window(panel)
        else:
            self._show_assistant_pane(panel, width)
        if not self.document_header.assistant_toggle.isChecked():
            self.document_header.assistant_toggle.setChecked(True)
        return panel

    def _show_assistant_pane(self, panel, width):
        if panel.parent() is not self.assistant_pane:
            self.assistant_pane.layout().addWidget(panel)
            panel.show()
        panel.placed(False)
        if self.assistant_window is not None and self.assistant_window.isVisible():
            self.settings.setValue('ai/window_geometry', self.assistant_window.saveGeometry())
            self.assistant_window.hide()
        self.assistant_pane.show()
        sizes = self.main_splitter.sizes()
        if len(sizes) < 4 or sizes[-1] < self.assistant_pane.minimumWidth():
            total = sum(sizes) or self.width()
            keep = max(320, total - self.sidebar.width() - width)
            self.main_splitter.setSizes([self.sidebar.width(), keep, sizes[2] if len(sizes) > 2 else 0, width])

    def _show_assistant_window(self, panel):
        if self.assistant_window is None:
            from llm_panel import AssistantWindow
            self.assistant_window = AssistantWindow(self)
            self.assistant_window.closed.connect(self._assistant_window_closed)
            geometry = self.settings.value('ai/window_geometry')
            if not geometry or not self.assistant_window.restoreGeometry(geometry):
                self.assistant_window.resize(440, max(560, self.height() - 80))
        if panel.parent() is not self.assistant_window:
            self.assistant_window.hold(panel)
        panel.placed(True)
        self.assistant_pane.hide()
        self.assistant_window.show()
        self.assistant_window.raise_()
        self.assistant_window.activateWindow()

    def pop_out_assistant(self):
        """The Assistant in a window of its own; the header toggle still shows and hides it."""
        self.settings.setValue('ai/popped_out', True)
        return self.show_assistant()

    def dock_assistant(self):
        """The Assistant back beside the document."""
        self.settings.setValue('ai/popped_out', False)
        return self.show_assistant()

    def _assistant_window_closed(self):
        """Closing the popped-out window hides the assistant; it reopens in its window."""
        self.settings.setValue('ai/window_geometry', self.assistant_window.saveGeometry())
        self.document_header.assistant_toggle.setChecked(False)

    def _toggle_assistant(self, shown):
        if shown:
            self.show_assistant()
        else:
            self.assistant_pane.hide()
            if self.assistant_window is not None and self.assistant_window.isVisible():
                self.settings.setValue('ai/window_geometry', self.assistant_window.saveGeometry())
                self.assistant_window.hide()

    def open_ai_settings(self):
        """Preferences → AI assistant…: sign in, the model, what it sees; keys under Advanced."""
        self.show_assistant().open_settings()

    def _assistant_after_extraction(self):
        """The automation policy: run an assistant recipe once an extraction succeeds."""
        if prompter.active() is not None or not self.isVisible():
            return  # automation (MCP, CLI, tests) drives its own model, if any
        policy = str(self.settings.value('ai_after_extraction', 'ask'))
        if policy == 'never':
            return
        import llm_panel
        if not llm_panel.configured(self.settings):
            return
        task = str(self.settings.value('ai_after_extraction_task', llm_panel.STARTERS[0]))
        if policy == 'ask':
            answer = prompter.question(
                self, 'Let the assistant check this extraction?',
                f'The assistant can work on what Summit just read:\n\n{task}\n\nRun it now?',
                key='ai_after_extraction')
            if answer != prompter.Button.Yes:
                return
        self.show_assistant().ask(task)

    def _show_pdf_pane(self, width=540):
        """Reveal the PDF as a continuously draggable splitter pane."""
        self._pdf_hidden_by_user = False
        self.pdf_dock.show()
        self._update_pdf_visibility_button(True)
        sizes = self.main_splitter.sizes()
        total = sum(sizes) or self.width()
        nav = self.sidebar.width()
        # Do not reset an already visible pane while the user is adjusting it.
        if len(sizes) < 3 or sizes[2] < self.pdf_dock.minimumWidth():
            self.main_splitter.setSizes([nav, max(360, total - nav - width), width])

    def show_pdf_viewer(self):
        path = self.current_pdf_path or self.source_pdf_path
        if not path:
            prompter.information(self, "No source PDF", "Import a PDF before opening the source viewer.")
            return
        if self.pdf_document.pageCount() == 0 and not self._load_pdf_view(path):
            self.statusBar().showMessage(self.pdf_match_label.text(), 6000)
            return
        self._show_pdf_pane()

    def _update_pdf_visibility_button(self, visible):
        self.pdf_visibility_button.setText('Hide PDF' if visible else 'Show PDF')
        self.pdf_visibility_button.setToolTip(
            'Hide the source PDF pane' if visible else 'Show the source PDF beside the table')

    def _hide_pdf_pane(self):
        self._source_request = None
        self.pdf_dock.hide()
        self._update_pdf_visibility_button(False)

    def toggle_pdf_pane(self):
        if not self.pdf_dock.isHidden():
            self._pdf_hidden_by_user = True
            self._hide_pdf_pane()
        else:
            self.show_pdf_viewer()

    def _pdf_floating_changed(self, floating):
        pass

    def _load_pdf_view(self, path):
        self._source_request = None
        self.pdf_view.clear_source_region()
        self.source_preview.hide()
        self.pdf_search_model.setSearchString("")
        self.pdf_document.close()
        error = self.pdf_document.load(str(path))
        if error != QPdfDocument.Error.None_:
            self.pdf_match_label.setText(f"Could not display PDF: {error.name}")
            return False
        self.pdf_dock.setWindowTitle(f"Source PDF — {Path(path).name}")
        self.pdf_match_label.setText("Click a PDF value to select its table cell")
        self._show_pdf_pane()
        return True

    def _select_cell_from_pdf(self, page, point):
        from source_navigation import source_cell_at
        if self._loading_table or self._selecting_from_pdf:
            return
        self._sync_sheet()
        match = source_cell_at(self.extraction_bundle, page, point.x(), point.y(), self.active_sheet)
        if match is None:
            self.statusBar().showMessage(
                'No linked table cell at that point. Only values with recorded source coordinates can be selected.', 5000)
            return
        sheet, row, column, source = match
        # Cancel any pending table-to-PDF jump, then suppress its feedback while
        # changing the selection. Clicking the PDF must not move its viewport.
        self._source_request = None
        self._selecting_from_pdf = True
        try:
            if sheet != self.active_sheet:
                self.sheet_selector.setCurrentIndex(self.sheet_selector.findData(sheet))
            self.navigation.setCurrentRow(self.EDIT_STEP)  # so the selection is visible
            self.table.clearSelection()
            self.table.setCurrentCell(row, column)
            item = self.table.item(row, column)
            if item is not None:
                item.setSelected(True)
                self.table.scrollToItem(item)
            self.table.setFocus(Qt.FocusReason.OtherFocusReason)
        finally:
            self._selecting_from_pdf = False
        self.pdf_search_model.setSearchString('')
        self.source_preview.hide()
        self.source_preview.setPixmap(QPixmap())  # do not show a crop cached for a different cell
        bbox = tuple(map(float, source['bbox']))
        self._source_selection = (page, bbox)
        self.pdf_view.set_source_region(page, bbox)
        header = self.table.horizontalHeaderItem(column)
        label = header.text() if header else f'Column {column + 1}'
        message = f'Selected {sheet} · row {row + 1} · {label}'
        self.pdf_match_label.setText(message)
        self.statusBar().showMessage(message, 5000)

    def _set_cell_recheck(self, checked):
        if not self.active_sheet or not self.extraction_bundle:
            return
        row, column = self.table.currentRow(), self.table.currentColumn()
        if row < 0 or column < 0:
            return
        marks = self.extraction_bundle.setdefault('sheet_rechecks', {})
        sheet_marks = marks.setdefault(self.active_sheet, [])
        while len(sheet_marks) < self.table.rowCount():
            sheet_marks.append([False] * self.table.columnCount())
        for values in sheet_marks:
            values.extend([False] * max(0, self.table.columnCount() - len(values)))
        sheet_marks[row][column] = bool(checked)
        item = self.table.item(row, column)
        if item:
            if checked:
                item.setBackground(QColor(f'#{RECHECK_FILL}'))
                item.setForeground(QColor('#7C2D12'))
            else:
                self._restore_cell_colors(item, row)
        self.unsaved_changes = True

    def _restore_cell_colors(self, item, row):
        """Put a cell back to its sheet/row style colours (or the theme default)."""
        bundle = self.extraction_bundle or {}
        pack_style = bundle.get('sheet_styles', {}).get(self.active_sheet, {})
        if not pack_style:
            item.setData(Qt.ItemDataRole.BackgroundRole, None)
            item.setData(Qt.ItemDataRole.ForegroundRole, None)
            return
        row_styles = bundle.get('sheet_row_styles', {}).get(self.active_sheet, [])
        kind = row_styles[row] if row < len(row_styles) else 'data'
        if kind in ('group', 'subtotal', 'grandtotal'):
            fill, foreground = pack_style.get('group_fill', 'E4F2E9'), '1F2937'
        elif kind == 'total':
            fill, foreground = pack_style.get('accent', '17734D'), 'FFFFFF'
        else:
            fill, foreground = pack_style.get('row_fill', 'FFFFFF'), '1F2937'
        item.setBackground(QColor(f'#{fill}'))
        item.setForeground(QColor(f'#{foreground}'))

    def _sheet_header_row(self):
        style = (self.extraction_bundle or {}).get('sheet_styles', {}).get(self.active_sheet, {})
        return 4 if style.get('title') or style.get('subtitle') else 1

    # ------------------------------------------------------------ subtotals
    def _sync_summary_formulas(self, force=False):
        """Keep every subtotal/total cell's Excel formula in step with the rows.

        The formulas Summit writes are recorded in ``sheet_auto_formulas``. After
        rows are added, deleted or moved, a recorded formula that is still as
        Summit wrote it is rebuilt from the row types, so a subtotal always sums
        exactly its group's rows. A total the user typed over (no formula) or gave
        their own formula is left alone, unless ``force`` (Recalculate subtotals).
        """
        import subtotals
        bundle, name = self.extraction_bundle, self.active_sheet
        if bundle is None or not name:
            return
        kinds = bundle.get('sheet_row_styles', {}).get(name, [])
        auto = bundle.get('sheet_auto_formulas', {}).get(name)
        if not kinds and not auto:
            return
        autos = bundle.setdefault('sheet_auto_formulas', {})
        formulas = bundle.setdefault('sheet_formulas', {}).setdefault(name, {})
        settings = bundle.get('sheet_subtotals', {}).get(name, {})
        generated = subtotals.summary_formulas(
            self.rows, kinds, self._sheet_header_row(), settings.get('columns'),
            settings.get('function', 'Sum')) if kinds else {}
        if not isinstance(auto, dict):
            # True: written by an earlier Summit that did not record its formulas.
            auto = {key: formula for key, formula in formulas.items()
                    if generated.get(key) == formula} if auto else {}
        touched = set()
        for key in [key for key in auto if key not in generated]:
            if formulas.get(key) == auto.pop(key):
                formulas.pop(key)
                touched.add(key)
        for key, formula in generated.items():
            ours, current = auto.get(key), formulas.get(key)
            if force or (ours is None and current is None) or (ours is not None and current == ours):
                if current != formula:
                    formulas[key] = formula
                    touched.add(key)
                auto[key] = formula
        autos[name] = auto
        for key in touched:
            r, c = (int(part) for part in key.split(','))
            item = self.table.item(r, c)
            if item is not None:
                item.setData(FORMULA_ROLE, formulas.get(key))

    def _recalculate_formulas(self):
        """Re-evaluate the sheet's formulas, like a spreadsheet recalc."""
        bundle, name = self.extraction_bundle, self.active_sheet
        formulas = (bundle or {}).get('sheet_formulas', {}).get(name, {}) if name else {}
        if not formulas:
            return
        header_row = self._sheet_header_row()

        def lookup(col, excel_row):
            r = excel_row - header_row - 1
            cell = (self.table.item(r, col) if 0 <= r < self.table.rowCount()
                    and 0 <= col < self.table.columnCount() else None)
            if cell is None:
                raise ValueError('reference is outside the table')
            return cell.text()
        order = sorted(formulas, key=lambda k: tuple(int(p) for p in k.split(',')))
        self.table.blockSignals(True)
        try:
            for _ in range(3):  # top to bottom; repeat for formulas that use cells below them
                changed = False
                for key in order:
                    r, c = (int(part) for part in key.split(','))
                    item = self.table.item(r, c)
                    if item is None:
                        continue
                    value = formula_display_value(formulas[key], lookup)
                    if item.text() != value:
                        item.setText(value)
                        changed = True
                    if r + 1 < len(self.rows) and c < len(self.rows[r + 1]):
                        self.rows[r + 1][c] = value
                if not changed:
                    break
        finally:
            self.table.blockSignals(False)

    def _source_after_edit(self, source, column):
        """The PDF source a cell keeps after its text is replaced (as when typing)."""
        import linked_cells
        schema = (self.extraction_bundle or {}).get('schemas', {}).get(self.active_sheet, [])
        if column < len(schema) and linked_cells.link_key(source, schema[column]) is not None:
            return source  # a printed field: it still comes from that spot on the PDF
        if isinstance(source, dict) and source.get('rule_id') in (
                'grid.geometry.column_label', 'grid.geometry.row_label'):
            return source
        return None

    def _sheet_snapshot(self, rows=None):
        """An undo step holding the active sheet's text and everything kept per cell."""
        import sheet_remap
        bundle, name = self.extraction_bundle, self.active_sheet
        rows = [row[:] for row in (self.rows if rows is None else rows)]
        state = {key: deepcopy(bundle[key][name]) for key in sheet_remap.SHEET_KEYS
                 if key != 'sources' and isinstance(bundle.get(key), dict) and name in bundle[key]}
        state['sheets'] = [row[:] for row in rows]
        state['sources'] = [[deepcopy(self.table.item(r, c).data(Qt.ItemDataRole.UserRole))
                             if self.table.item(r, c) else None
                             for c in range(self.table.columnCount())]
                            for r in range(self.table.rowCount())]
        return {'sheet': name, 'rows': rows, 'state': state}

    def _apply_sheet_snapshot(self, entry):
        import sheet_remap
        bundle, name = self.extraction_bundle, self.active_sheet
        if bundle is None or name != entry['sheet']:
            self.set_rows(entry['rows'], remember=False)
            return
        for key in ('sheets', *sheet_remap.SHEET_KEYS):
            if key in entry['state']:
                bundle.setdefault(key, {})[name] = entry['state'][key]
            elif isinstance(bundle.get(key), dict):
                bundle[key].pop(name, None)
        self._reload_active_sheet()

    def sheet_layout(self):
        """Where copied rows' PDF sources and formulas stay valid: this document, these columns."""
        return (self.extraction_bundle is not None and bool(self.active_sheet),
                str(getattr(self, 'source_pdf_path', None) or ''),
                tuple(self.rows[0]) if self.rows else ())

    def sheet_rows_payload(self, indexes):
        """Body rows with their row type and per-cell data, for Copy/Cut rows."""
        import sheet_remap
        extraction = self.extraction_bundle is not None and bool(self.active_sheet)
        if extraction:
            self._sync_sheet()
        return sheet_remap.rows_payload(
            self.extraction_bundle if extraction else None, self.active_sheet, self.rows, indexes,
            self._sheet_header_row() if extraction else 1, self._row_kinds())

    def commit_sheet_change(self, rows, row_origin=None, column_origin=None, message=None, *,
                            kinds=None, settings=None, force_formulas=False, user_edit=True,
                            pasted=None, keep_source=None):
        """Install an edited table as one undo step, keeping each cell's data with it.

        ``row_origin`` / ``column_origin`` give, for each new body row / column, the
        index it had before the edit, or None if the edit added it; None for the
        whole list means "unchanged" when the shape is the same (see
        ``sheet_remap.infer_origin``). On an extraction sheet the PDF sources,
        references, check marks, row types and formulas move with their cells,
        formula references are adjusted the way Excel adjusts them, and the sheet
        is recalculated. With ``user_edit``, cells whose text changed count as
        typed over (see ``sheet_remap.remap_sheet``). ``pasted`` maps new body rows
        to the rows they were copied from (``sheet_rows_payload``), whose row type
        and per-cell data they take. ``keep_source(source, column)`` decides which PDF
        source a cell whose text changed keeps (default: as when a person types).
        """
        import sheet_remap
        self.table.finish_editing()
        if self.extraction_bundle is None or not self.active_sheet:
            old_kinds = list(getattr(self, '_plain_row_styles', []))
            old_rows = [row[:] for row in self.rows]
            self.set_rows(rows)
            if kinds is None and (old_kinds or pasted):
                origin = row_origin if row_origin is not None else \
                    sheet_remap.infer_origin(old_rows, self.rows)[0]
                kinds = [old_kinds[i] if i is not None and i < len(old_kinds) else 'data'
                         for i in origin]
                for j, row in (pasted or {}).items():
                    if 0 <= j < len(kinds):
                        kinds[j] = row.get('kind') or 'data'
                if not old_kinds and all(kind == 'data' for kind in kinds):
                    kinds = None
            if kinds is not None:
                self._plain_row_styles = kinds
                self._style_summary_rows(kinds)
            if settings is not None:
                self._plain_subtotals = settings
        else:
            self._sync_sheet()
            bundle, name = self.extraction_bundle, self.active_sheet
            old_rows = [row[:] for row in self.rows]
            rows = self.assistant._rectangular([[str(cell) for cell in row] for row in rows])
            inferred_rows, inferred_columns = sheet_remap.infer_origin(old_rows, rows)
            body, width = max(0, len(rows) - 1), len(rows[0]) if rows else 0
            row_origin = inferred_rows if row_origin is None else \
                (list(row_origin) + [None] * body)[:body]
            column_origin = inferred_columns if column_origin is None else \
                (list(column_origin) + [None] * width)[:width]
            self._push_undo(old_rows)
            sheet_remap.remap_sheet(
                bundle, name, old_rows, rows, row_origin, column_origin, self._sheet_header_row(),
                keep_source=keep_source or self._source_after_edit,
                clear_rechecks=self.settings.value('clear_recheck_on_edit', True, type=bool),
                edited=user_edit)
            if kinds is not None:
                bundle.setdefault('sheet_row_styles', {})[name] = list(kinds)
            if settings is not None:
                bundle.setdefault('sheet_subtotals', {})[name] = settings
            if pasted:
                sheet_remap.install_rows(bundle, name, pasted, rows, self._sheet_header_row())
            bundle['sheets'][name] = rows
            self._reload_active_sheet()
            if force_formulas:
                self._sync_summary_formulas(force=True)
                self._recalculate_formulas()
        self.unsaved_changes = True
        if message:
            self.statusBar().showMessage(message, 5000)

    def _row_kinds(self):
        if self.extraction_bundle is not None and self.active_sheet:
            return list(self.extraction_bundle.get('sheet_row_styles', {}).get(self.active_sheet, []))
        return list(getattr(self, '_plain_row_styles', []))

    def _promote_spacers(self, rows):
        """Typing into a blank spacer row makes it a data row, so its numbers count."""
        import subtotals
        kinds = self._row_kinds()
        promoted = subtotals.promote_spacers(kinds, self.rows, rows)
        if promoted == kinds:
            return
        if self.extraction_bundle is not None and self.active_sheet:
            self.extraction_bundle.setdefault('sheet_row_styles', {})[self.active_sheet] = promoted
            self._sync_summary_formulas()
        else:
            self._plain_row_styles = promoted

    def _subtotal_settings(self):
        if self.extraction_bundle is not None and self.active_sheet:
            return self.extraction_bundle.get('sheet_subtotals', {}).get(self.active_sheet, {})
        return getattr(self, '_plain_subtotals', {})

    def _apply_row_layout(self, rows, kinds, origin, message, settings=None, force=False):
        """Install rows + row types from a subtotal tool as one undo step."""
        self.commit_sheet_change(rows, origin, None, message, kinds=kinds, settings=settings,
                                 force_formulas=force, user_edit=False)

    def _style_summary_rows(self, kinds):
        """Bold summary rows on sheets without pack styling (packs colour them)."""
        if (self.extraction_bundle or {}).get('sheet_styles', {}).get(self.active_sheet):
            return
        for row, kind in enumerate(kinds[:self.table.rowCount()]):
            for column in range(self.table.columnCount()):
                item = self.table.item(row, column)
                if item is not None:
                    font = item.font()
                    font.setBold(kind in ('group', 'subtotal', 'total', 'grandtotal'))
                    item.setFont(font)

    def _selected_body_rows(self):
        return sorted({index.row() for index in self.table.selectedIndexes()}) or (
            [self.table.currentRow()] if self.table.currentRow() >= 0 else [])

    def show_subtotal_dialog(self):
        import subtotals
        from PyQt6.QtWidgets import QDialogButtonBox, QLabel, QListWidget, QListWidgetItem, QVBoxLayout
        self.table.finish_editing()
        if not self.rows or len(self.rows) < 2:
            self.statusBar().showMessage('Import or open a table first', 3000)
            return
        headers = self.rows[0]
        previous = self._subtotal_settings()
        dialog = QDialog(self)
        dialog.setWindowTitle('Subtotal')
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        group_box, function_box, label_box = QComboBox(), QComboBox(), QComboBox()
        group_box.addItems(headers)
        label_box.addItem('(same as grouping column)', None)
        for index, header in enumerate(headers):
            label_box.addItem(header, index)
        function_box.addItems(list(subtotals.FUNCTIONS))
        current = max(0, self.table.currentColumn())
        group_box.setCurrentIndex(previous.get('group_column', current) if previous.get(
            'group_column', current) < len(headers) else 0)
        function_box.setCurrentText(previous.get('function', 'Sum'))
        form.addRow('At each change in:', group_box)
        form.addRow('Use function:', function_box)
        form.addRow('Put label in:', label_box)
        layout.addLayout(form)
        layout.addWidget(QLabel('Add subtotal to:'))
        columns_list = QListWidget()
        from workspace_widgets import TickBoxDelegate
        columns_list.setItemDelegate(TickBoxDelegate(columns_list))  # unticked boxes vanish in dark mode
        chosen = set(previous.get('columns') or subtotals.numeric_columns(self.rows))
        for index, header in enumerate(headers):
            entry = QListWidgetItem(header)
            entry.setFlags(entry.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            entry.setCheckState(Qt.CheckState.Checked if index in chosen else Qt.CheckState.Unchecked)
            columns_list.addItem(entry)
        layout.addWidget(columns_list)
        replace_box = QCheckBox('Replace current subtotals')
        replace_box.setChecked(True)
        grand_box = QCheckBox('Summary below data (grand total)')
        grand_box.setChecked(True)
        layout.addWidget(replace_box)
        layout.addWidget(grand_box)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        remove = buttons.addButton('Remove All', QDialogButtonBox.ButtonRole.ResetRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        remove.clicked.connect(lambda: dialog.done(2))
        layout.addWidget(buttons)
        self._subtotal_dialog = dialog  # lets tests drive the dialog
        result = prompter.exec_dialog(dialog, key='subtotal_dialog')
        self._subtotal_dialog = None
        if result == 2:
            self.remove_all_subtotals()
            return
        if result != QDialog.DialogCode.Accepted:
            return
        columns = [i for i in range(columns_list.count())
                   if columns_list.item(i).checkState() == Qt.CheckState.Checked]
        self.apply_subtotals(group_box.currentIndex(), columns, function_box.currentText(),
                             replace_box.isChecked(), grand_box.isChecked(), label_box.currentData())

    def apply_subtotals(self, group_column, columns, function='Sum', replace=True,
                        grand_total=True, label_column=None):
        import subtotals
        self.table.finish_editing()
        try:
            rows, kinds, origin = subtotals.apply_subtotals(
                self.rows, self._row_kinds(), group_column, columns, function, replace,
                grand_total, label_column)
        except ValueError as error:
            self.statusBar().showMessage(f'Subtotal: {error}', 6000)
            return
        added = sum(1 for index in origin if index is None)
        self._apply_row_layout(rows, kinds, origin,
                               f'Added {added} {function.lower()} row(s) by {self.rows[0][group_column]}',
                               {'group_column': group_column, 'columns': sorted(columns),
                               'function': function, 'label_column': label_column})

    def remove_all_subtotals(self):
        import subtotals
        self.table.finish_editing()
        rows, kinds, origin = subtotals.remove_subtotals(self.rows, self._row_kinds())
        removed = len(self.rows) - len(rows)
        if not removed:
            self.statusBar().showMessage('No subtotal rows to remove', 3000)
            return
        self._apply_row_layout(rows, kinds, origin, f'Removed {removed} subtotal row(s)')

    def recalculate_subtotals(self):
        import subtotals
        self.table.finish_editing()
        kinds = self._row_kinds()
        if not any(kind in ('subtotal', 'total', 'grandtotal') for kind in kinds):
            self.statusBar().showMessage('No subtotal or total rows to recalculate', 3000)
            return
        settings = self._subtotal_settings()
        before = [row[:] for row in self.rows]
        if self.extraction_bundle is not None and self.active_sheet:
            rows = before  # the rebuilt formulas compute the values
        else:
            rows = subtotals.recalculate(self.rows, kinds, settings.get('columns'),
                                         settings.get('function', 'Sum'))
        self._apply_row_layout([row[:] for row in rows], subtotals._styles(rows, kinds),
                               list(range(len(rows) - 1)), None, force=True)
        changed = sum(a != b for old, new in zip(before, self.rows) for a, b in zip(old, new))
        self.statusBar().showMessage(f'Recalculated totals ({changed} cell(s) changed)', 5000)

    def insert_subtotal_row(self):
        import subtotals
        self.table.finish_editing()
        selected = self._selected_body_rows()
        if not selected:
            self.statusBar().showMessage('Select the last detail row of the group first', 3000)
            return
        settings = self._subtotal_settings()
        rows, kinds, origin = subtotals.insert_subtotal_below(
            self.rows, self._row_kinds(), selected[-1], settings.get('columns'),
            settings.get('function', 'Sum'), settings.get('label_column'))
        self._apply_row_layout(rows, kinds, origin, 'Inserted a subtotal row')
        self.table.setCurrentCell(selected[-1] + 1, max(0, self.table.currentColumn()))

    def set_row_kind(self, kind):
        import subtotals
        self.table.finish_editing()
        selected = self._selected_body_rows()
        if not selected:
            self.statusBar().showMessage('Select one or more rows first', 3000)
            return
        count = max(0, len(self.rows) - 1)
        kinds = subtotals.set_kind(self._row_kinds(), count, selected, kind)
        self._apply_row_layout([row[:] for row in self.rows], kinds, list(range(count)),
                               f'{len(selected)} row(s) set to {kind}')

    def _refresh_formula_bar(self, *_):
        if not hasattr(self, 'formula_bar') or self.formula_bar.hasFocus():
            return
        item = self.table.item(self.table.currentRow(), self.table.currentColumn())
        if item is None:
            self.formula_bar.clear()
            return
        self.formula_bar.setText(item.data(FORMULA_ROLE) or item.text())

    def _commit_formula_bar(self):
        row, column = self.table.currentRow(), self.table.currentColumn()
        item = self.table.item(row, column)
        if item is None:
            return
        text = self.formula_bar.text()
        if not text.startswith('='):
            item.setText(text)
            self.table.setFocus()
            return
        header_row = self._sheet_header_row()

        def lookup(col, excel_row):
            r = excel_row - header_row - 1
            if (r, col) == (row, column):
                raise ValueError('formula refers to its own cell')
            cell = self.table.item(r, col) if 0 <= r < self.table.rowCount() else None
            if cell is None or col >= self.table.columnCount():
                raise ValueError('reference is outside the table')
            return cell.text()
        try:
            value = evaluate_formula(text, lookup)
            if value != value or value in (float('inf'), float('-inf')):
                raise ArithmeticError('the result is not a finite number')
        except (ValueError, SyntaxError, ArithmeticError, TypeError) as error:
            self.statusBar().showMessage(f'Formula error: {error}', 8000)
            return
        item.setText(format_formula_result(value))
        item.setData(FORMULA_ROLE, text)
        formulas = self.extraction_bundle.setdefault('sheet_formulas', {}).setdefault(
            self.active_sheet, {}) if self.extraction_bundle is not None else None
        if formulas is not None:
            formulas[f'{row},{column}'] = text
            self._recalculate_formulas()  # cells whose formulas use this one
        self.statusBar().showMessage(f'{text} = {item.text()}', 5000)
        self.table.setFocus()

    def _update_reference_viewer(self, row, column, previous_row=-1, previous_column=-1):
        if not hasattr(self, 'reference_viewer'):
            return
        if row < 0 or column < 0 or not self.active_sheet:
            self.reference_viewer.clear()
            self.recheck_cell.blockSignals(True)
            self.recheck_cell.setChecked(False)
            self.recheck_cell.blockSignals(False)
            return
        item = self.table.item(row, column)
        if item is None:
            self.reference_viewer.clear()
            return
        marked = (self.extraction_bundle or {}).get('sheet_rechecks', {}).get(
            self.active_sheet, [])
        is_marked = row < len(marked) and column < len(marked[row]) and marked[row][column]
        self.recheck_cell.blockSignals(True)
        self.recheck_cell.setChecked(bool(is_marked))
        self.recheck_cell.blockSignals(False)

        def column_name(index):
            result = ''
            while index >= 0:
                result = chr(index % 26 + 65) + result
                index = index // 26 - 1
            return result

        style = (self.extraction_bundle or {}).get('sheet_styles', {}).get(self.active_sheet, {})
        header_row = 4 if style.get('title') or style.get('subtitle') else 1
        local_cell = f"'{self.active_sheet}'!{column_name(column)}{header_row + row + 1}"
        refs = item.data(CELL_REFERENCES_ROLE) or []
        source = item.data(Qt.ItemDataRole.UserRole)
        if not refs and isinstance(source, dict):
            ref = {'page': source.get('page'), 'bbox': source.get('bbox')}
            refs = [ref]
        expressions = []
        for ref in refs:
            expression = ref.get('cell', local_cell)
            if ref.get('page') is not None:
                expression += f" → PDF[page={ref['page']}"
                if ref.get('bbox'):
                    box = ', '.join(f'{float(value):.1f}' for value in ref['bbox'])
                    expression += f'; rect=({box})'
                expression += ']'
            if expression not in expressions:
                expressions.append(expression)
        if not expressions:
            expressions = [local_cell]
        full_reference = '\n'.join(expressions)
        self.reference_viewer.setText('  |  '.join(expressions[:2]) +
                                      (f'  |  +{len(expressions) - 2} more' if len(expressions) > 2 else ''))
        self.reference_viewer.setToolTip(full_reference)

    def _highlight_pdf_cell(self, row, column, previous_row=-1, previous_column=-1):
        if self._loading_table or self._selecting_from_pdf or self._pdf_hidden_by_user:
            return
        request = object()
        self._source_request = request
        self._source_selection = None
        self.source_preview.hide()
        self.pdf_view.clear_source_region()
        if self._loading_table or row < 0 or column < 0 or not self.current_pdf_path:
            return
        item = self.table.item(row, column)
        if item is None:
            return
        source = item.data(Qt.ItemDataRole.UserRole)
        references = item.data(CELL_REFERENCES_ROLE) or []
        if isinstance(source, dict):
            self.pdf_search_model.setSearchString('')
            QTimer.singleShot(0, lambda source=source: self._jump_to_source(source)
                              if self._source_request is request else None)
            return
        if references:
            self.pdf_search_model.setSearchString('')
            self.pdf_match_label.setText('The cell links to another sheet or source record')
            return
        self.source_preview.hide()
        self.pdf_view.clear_source_region()
        search_text = " ".join(item.text().split()).strip()
        if not search_text:
            self.pdf_search_model.setSearchString("")
            self.pdf_match_label.setText("The selected cell is empty")
            return
        if self.pdf_document.pageCount() == 0 and not self._load_pdf_view(self.current_pdf_path):
            return
        # Long wrapped cells are more reliably found using their first meaningful line.
        search_text = search_text[:160]
        self._show_pdf_pane()
        if search_text == self.pdf_search_model.searchString():
            # QPdfSearchModel ignores an unchanged search string, so no signal would
            # fire; re-activate the existing result so the view jumps back to it.
            self._pdf_match_shown = False
            self._activate_pdf_match()
            return
        self.pdf_match_label.setText(f"Finding “{search_text}”…")
        self._pdf_match_shown = False  # the first result of this search must be jumped to
        self.pdf_search_model.setSearchString(search_text)

    def _activate_pdf_match(self, *args):
        # QPdfSearchModel searches pages lazily from inside QPdfView::paintEvent
        # (resultsOnPage -> doSearch), so rowsInserted/modelReset can fire *during a
        # paint*. Touching the view here (jump, setCurrentSearchResultIndex) rebuilds
        # its page layout while paintEvent is iterating it -> segfault. Only schedule
        # the work; it runs from the event loop once the paint has finished.
        if not getattr(self, "_pdf_match_pending", False):
            self._pdf_match_pending = True
            QTimer.singleShot(0, self._apply_pdf_match)

    def _apply_pdf_match(self):
        self._pdf_match_pending = False
        count = self.pdf_search_model.rowCount(QModelIndex())
        query = self.pdf_search_model.searchString()
        if not count:
            # New (or cleared) search: drop the old frame and repaint, because
            # QPdfView only repaints on dataChanged, which the search model never emits.
            self._pdf_match_shown = False
            self.pdf_view.setCurrentSearchResultIndex(-1)
            self.pdf_view.viewport().update()
            if query:
                self.pdf_match_label.setText(f"No exact PDF match for “{query}”")
            return
        if not getattr(self, "_pdf_match_shown", False):
            # setCurrentSearchResultIndex() is a no-op when the index is unchanged
            # (0 -> 0 across searches), so reset it first to force the update,
            # then scroll the first match into view.
            self._pdf_match_shown = True
            self.pdf_view.setCurrentSearchResultIndex(-1)
            self.pdf_view.setCurrentSearchResultIndex(0)
            match = self.pdf_search_model.resultAtIndex(0)
            # QPdfLink search results carry zoom=0. Passing the link directly to
            # QPdfPageNavigator resets QPdfView to 0.0 (a blank canvas); preserve
            # the user's actual scale explicitly.
            self.pdf_view.pageNavigator().jump(match.page(), match.location(), self.pdf_view.zoomFactor())
        # Results arrive page by page; repaint so highlights on later pages appear too.
        self.pdf_view.viewport().update()
        self.pdf_match_label.setText(f"Highlighted 1 of {count} matches for “{query}”")

    def _field_mapping_panel(self):
        page = QFrame()
        page.setObjectName('card')
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        note = QLabel('Optional: inspect how Summit interprets each column. You can edit and export without visiting this section.')
        note.setWordWrap(True)
        layout.addWidget(note)
        top = QHBoxLayout()
        top.addWidget(self._button("✦  Detect fields", self.refresh_mapping, primary=True))
        top.addStretch()
        layout.addLayout(top)
        self.mapping_table = QTableWidget(0, 3)
        self.mapping_table.setAccessibleName('Detected field mapping')
        self.mapping_table.setMinimumHeight(80)
        self.mapping_table.setHorizontalHeaderLabels(["Source column", "Detected role", "Sample value"])
        self.mapping_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.mapping_table.setAlternatingRowColors(True)
        layout.addWidget(self.mapping_table, 1)
        return page

    def _export_page(self):
        from export_tables import ExportTablesPanel
        page, layout = self._page_shell(
            "Step 5", "Export your result", "Save clean data in the format your workflow needs.",
        )
        tables_card = QFrame()
        tables_card.setObjectName("card")
        tables_layout = QVBoxLayout(tables_card)
        tables_layout.setContentsMargins(24, 20, 24, 20)
        self.export_tables = ExportTablesPanel()
        self.export_tables.changed.connect(self._export_tables_changed)
        tables_layout.addWidget(self.export_tables)
        layout.addWidget(tables_card)
        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel("Choose an output format")
        title.setStyleSheet("font-size: 15pt; font-weight: 700;")
        card_layout.addWidget(title)
        hint = QLabel("CSV and JSON preserve the data; Excel adds a spreadsheet; PDF creates a shareable report.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        card_layout.addWidget(hint)
        from workspace_widgets import TickBox  # its box shows unticked in the dark theme too
        self.export_highlight_checks = TickBox('Highlight cells marked ✓ to double-check in Excel and PDF')
        self.export_highlight_checks.setToolTip(
            'Cells the scan flagged, or that you ticked ✓ in Edit, are shaded yellow in Excel and PDF '
            'exports. Untick to export every cell without the highlight; the marks stay in the '
            'document, in Edit and in saved projects. CSV and JSON never shade cells.')
        self.export_highlight_checks.setChecked(self._export_highlights_checks())
        self.export_highlight_checks.toggled.connect(
            lambda on: self.settings.setValue('export_highlight_checks', on))
        card_layout.addWidget(self.export_highlight_checks)
        buttons = QHBoxLayout()
        buttons.addWidget(self._button("Export CSV bundle", lambda: self.export_data("csv"), primary=True))
        buttons.addWidget(self._button("Export JSON", lambda: self.export_data("json")))
        buttons.addWidget(self._button("Export Excel", lambda: self.export_data("xlsx")))
        buttons.addWidget(self._button("Export PDF", lambda: self.export_data("pdf")))
        buttons.addStretch()
        card_layout.addLayout(buttons)
        packing = QHBoxLayout()
        packing_hint = QLabel(
            'Summit Forest Products packing list: make it from any pack’s bundles, a generic table '
            'or a CSV, check it in Edit, then export it here. It starts first under Tables to export.')
        packing_hint.setObjectName("muted")
        packing_hint.setWordWrap(True)
        packing.addWidget(packing_hint, 1)
        packing.addWidget(self._button('Make Summit packing list…', self.make_packing_list))
        card_layout.addLayout(packing)
        layout.addWidget(card)
        project_card = QFrame()
        project_card.setObjectName("card")
        project_layout = QHBoxLayout(project_card)
        text = QVBoxLayout()
        project_title = QLabel("Continue later")
        project_title.setStyleSheet("font-size: 14pt; font-weight: 700;")
        project_hint = QLabel("Save the source document, cleaned table, and field map in one portable project.")
        project_hint.setObjectName("muted")
        project_hint.setWordWrap(True)
        text.addWidget(project_title)
        text.addWidget(project_hint)
        project_layout.addLayout(text, 1)
        project_layout.addWidget(self._button("Save project", self.save_project))
        layout.addWidget(project_card)
        layout.addStretch()
        # Scrolls in a short window (or beside the PDF pane) instead of squeezing the cards.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        return scroll

    def _build_menu(self):
        file_menu = self.menuBar().addMenu("&File")
        for text, shortcut, slot in (
            ("New", "Ctrl+N", self.new_document),
            ("Open…", "Ctrl+O", self.open_file_dialog),
            ("Save project", "Ctrl+S", self.save_project),
            ("Save project as…", "Ctrl+Shift+S", lambda: self.save_project(True)),
        ):
            action = QAction(text, self)
            action.setShortcut(shortcut)
            action.triggered.connect(slot)
            file_menu.addAction(action)
        file_menu.addSeparator()
        for text, tip, slot in (
            ("Import PDF…", "Start fresh with a PDF to organize before extraction", self.import_pdf),
            ("Add PDF to Document…", "Append PDFs to the open document and arrange them in step 2",
             self.add_pdf),
            ("Import CSV…", "Choose a CSV file to load as a table", self.import_csv),
        ):
            action = QAction(text, self)
            action.setStatusTip(tip)
            action.triggered.connect(slot)
            file_menu.addAction(action)
        import_options_action = QAction("Scan options…", self)
        import_options_action.setStatusTip("Extraction pack, company profile and OCR settings (step 3)")
        import_options_action.triggered.connect(self.show_import_options)
        file_menu.addAction(import_options_action)
        guided_action = QAction("Guided conversion…", self)
        guided_action.setStatusTip("Convert a PDF to look like an example you have; the assistant works "
                                   "through each step while you watch")
        guided_action.triggered.connect(self.start_guided_conversion)
        file_menu.addAction(guided_action)
        file_menu.addSeparator()
        exit_action = QAction("Exit", self)
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)

        self.sheet.add_menus(self.menuBar())
        self._build_data_menu()

        preferences_menu = self.menuBar().addMenu("&Preferences")
        preferences_menu.addAction("Dependencies and Python runtime…", self.manage_dependencies)
        self.raw_ocr_columns_action = QAction("Show raw OCR columns", self, checkable=True)
        self.raw_ocr_columns_action.setStatusTip("Show original OCR text alongside normalized values in extraction sheets")
        self.raw_ocr_columns_action.setChecked(self.settings.value('show_raw_ocr_columns', False, type=bool))
        self.raw_ocr_columns_action.toggled.connect(self._set_raw_ocr_columns)
        preferences_menu.addAction(self.raw_ocr_columns_action)
        self.clear_recheck_on_edit_action = QAction('Clear double-check mark when cell is edited', self,
                                                    checkable=True)
        self.clear_recheck_on_edit_action.setStatusTip(
            'Automatically clear a cell\'s double-check mark when you edit that cell (default: yes).')
        self.clear_recheck_on_edit_action.setChecked(
            self.settings.value('clear_recheck_on_edit', True, type=bool))
        self.clear_recheck_on_edit_action.toggled.connect(
            lambda enabled: self.settings.setValue('clear_recheck_on_edit', enabled))
        preferences_menu.addAction(self.clear_recheck_on_edit_action)
        self.experimental_florence_action = QAction('Enable Experimental Scanning (Florence 2)', self,
                                                    checkable=True)
        self.experimental_florence_action.setStatusTip(
            'Show Florence-2 scanning choices in Scan options and Edit. Florence is slow and experimental.')
        self.experimental_florence_action.setChecked(self._florence_enabled())
        self.experimental_florence_action.toggled.connect(self._set_florence_enabled)
        preferences_menu.addAction(self.experimental_florence_action)
        preferences_menu.addSeparator()
        self.theme_group = QActionGroup(self)
        self.theme_group.setExclusive(True)
        self.dark_theme_action = QAction("Dark mode", self, checkable=True)
        self.light_theme_action = QAction("Light mode", self, checkable=True)
        self.theme_group.addAction(self.dark_theme_action)
        self.theme_group.addAction(self.light_theme_action)
        preferences_menu.addAction(self.dark_theme_action)
        preferences_menu.addAction(self.light_theme_action)
        self.dark_theme_action.triggered.connect(lambda checked: checked and self.set_theme(True))
        self.light_theme_action.triggered.connect(lambda checked: checked and self.set_theme(False))
        self.dark_theme_action.setChecked(self.dark_mode)
        self.light_theme_action.setChecked(not self.dark_mode)

        preferences_menu.addSeparator()
        preferences_menu.addAction("AI assistant…", self.open_ai_settings)
        self._add_automation_menu(
            preferences_menu, "Assistant after extraction", "ai_after_extraction",
            "Choose whether the assistant works on a document as soon as Summit has read it.",
        )
        self._add_automation_menu(
            preferences_menu, "Scanned-PDF OCR", "ocr_policy",
            "Choose what to do when an imported PDF has no usable text layer.",
        )
        packs_menu = self.menuBar().addMenu("&Content packs")
        packs_menu.addAction("Manage content packs…", self.manage_content_packs)
        packs_menu.addAction("Extraction details…", self.show_extraction_details)
        packs_menu.addAction("Make Summit packing list…", self.make_packing_list).setStatusTip(
            'Make the Summit Forest Products packing list from any table of this document')
        help_menu = self.sheet.add_help_menu(self.menuBar())
        if help_menu is not None:
            report = help_menu.addAction('Report a problem or request a feature…', self.report_problem)
            report.setStatusTip('Write what went wrong (or what you would like), see exactly what '
                                'Summit would send, then choose GitHub or email')
            help_menu.addAction('Check for updates…', self.check_for_updates).setStatusTip(
                'Show this version and install type, and ask GitHub for the latest release')
        self.update_action = QAction('&Update', self)
        self.update_action.setStatusTip('Show this version and install type, and ask GitHub for '
                                        'the latest release')
        self.update_action.triggered.connect(self.check_for_updates)
        # Help stays the last menu, as everywhere else.
        self.menuBar().insertAction(help_menu.menuAction() if help_menu is not None else None,
                                    self.update_action)
        self._add_report_button()

    def _add_report_button(self):
        """The Help menu item again, as a blue button at the right end of the menu bar.

        Something going wrong is the one moment a person should not have to hunt
        through menus, so the reporter sits in the top row of the window where a
        help link is expected: right-hand side, away from File and Edit.
        """
        self.report_button = QPushButton('Report a problem')
        self.report_button.setObjectName('reportButton')
        self.report_button.setAccessibleName('Report a problem or request a feature')
        self.report_button.setToolTip('Report a problem or request a feature: write what happened, '
                                      'see exactly what Summit would send, then choose GitHub or email.')
        self.report_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.report_button.clicked.connect(self.report_problem)
        self.menuBar().setCornerWidget(self.report_button, Qt.Corner.TopRightCorner)
        self.report_button.show()

    def _build_data_menu(self):
        """Excel's Data → Subtotal tools, kept in Edit → Subtotals (Summit has one Edit menu)."""
        from functools import partial
        menu = self.sheet.edit_menu.addMenu('S&ubtotals')
        self.subtotal_action = menu.addAction('Subtotal…', self.show_subtotal_dialog)
        self.subtotal_action.setStatusTip('Insert a summary row at each change in a column (like Excel Data → Subtotal)')
        menu.addAction('Insert subtotal row below selection', self.insert_subtotal_row).setStatusTip(
            'Add a subtotal row summing the detail rows that end at the selected row')
        menu.addAction('Recalculate subtotals and totals', self.recalculate_subtotals).setStatusTip(
            'Recompute every subtotal, total and grand total from the rows above it')
        menu.addAction('Remove all subtotals', self.remove_all_subtotals)
        menu.addSeparator()
        kinds = menu.addMenu('Set row type')
        for label, kind in (('Detail (data)', 'data'), ('Group heading', 'group'),
                            ('Blank spacer', 'blank'), ('Subtotal', 'subtotal'), ('Total', 'total'),
                            ('Grand total', 'grandtotal')):
            kinds.addAction(label, partial(self.set_row_kind, kind))
        self.data_menu = menu

    def _show_operation_error(self, title, error):
        from dependency_manager import is_dependency_error
        if prompter.active() is not None:
            # Automation reports the error; installing software is for a person.
            prompter.critical(self, title, str(error))
            return
        if is_dependency_error(error):
            # Treat OCR stderr as text, not as a source of arbitrary commands or URLs.
            for package in ('tesseract', 'ghostscript'):
                command = f'choco install {package}'
                if any(line.strip().casefold() == command for line in str(error).splitlines()):
                    from dependency_dialog import show_chocolatey_help
                    show_chocolatey_help(self, title, package, command)
                    return
            answer = prompter.question(
                self, title,
                f"{error}\n\nA required dependency appears to be missing or unusable. "
                "Open the dependency downloader now?\n\n"
                "After installing, select the appropriate Python runtime and retry the operation.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
                key='open_dependencies',
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.manage_dependencies()
        else:
            prompter.critical(self, title, str(error))

    def manage_dependencies(self):
        from dependency_dialog import DependencyDialog
        prompter.exec_dialog(DependencyDialog(self), key='dependencies_dialog')
        self._sync_florence_controls()

    def _add_automation_menu(self, parent, title, key, description):
        menu = parent.addMenu(title)
        menu.setToolTipsVisible(True)
        group = QActionGroup(self)
        group.setExclusive(True)
        policy = str(self.settings.value(key, "ask"))
        choices = (("Ask every time", "ask"), ("Always run automatically", "always"), ("Never run automatically", "never"))
        for label, value in choices:
            action = QAction(label, self, checkable=True)
            action.setToolTip(description)
            action.setData(value)
            action.setChecked(policy == value)
            action.triggered.connect(lambda checked, value=value, setting=key: checked and self._set_automation_policy(setting, value))
            group.addAction(action)
            menu.addAction(action)

    def _set_automation_policy(self, key, value):
        self.settings.setValue(key, value)
        self.settings.sync()
        labels = {"ask": "Ask every time", "always": "Always run", "never": "Never run"}
        self.statusBar().showMessage(f"{key.removesuffix('_policy').replace('_', ' ').title()}: {labels[value]}", 3000)

    def _build_status_bar(self):
        self.activity_progress = QProgressBar()
        self.activity_progress.setRange(0, 0)
        self.activity_progress.setTextVisible(False)
        self.activity_progress.setFixedWidth(130)
        self.activity_progress.setFixedHeight(12)
        self.activity_progress.hide()
        self.statusBar().addPermanentWidget(self.activity_progress)

    def _set_busy(self, message, busy=True):
        self._busy_message = (message or 'Working…') if busy else ''
        self.activity_progress.setVisible(busy)
        self._refresh_document_header()
        self._update_rescan_notice()
        if message:
            self.statusBar().showMessage(message)
        QApplication.processEvents()

    @staticmethod
    def _button(text, callback, primary=False):
        button = QPushButton(text)
        if primary:
            button.setProperty("primary", True)
        button.clicked.connect(callback)
        return button

    def set_theme(self, dark_mode):
        self.dark_mode = bool(dark_mode)
        self.setStyleSheet(STYLE if self.dark_mode else LIGHT_STYLE)
        self.sheet.refresh_toolbar_icons(self.dark_mode)
        if hasattr(self, "organizer"):
            self.organizer.refresh_icons(self.dark_mode)
        if hasattr(self, "navigation"):
            self._fit_navigation_height()
        if hasattr(self, "dark_theme_action"):
            self.dark_theme_action.setChecked(self.dark_mode)
            self.light_theme_action.setChecked(not self.dark_mode)
        self.settings.setValue("dark_mode", self.dark_mode)
        self.settings.sync()
        self.statusBar().showMessage(
            f"{'Dark' if self.dark_mode else 'Light'} mode enabled", 2500
        )

    def toggle_theme(self):
        self.set_theme(not self.dark_mode)

    def _navigate(self, index):
        if not hasattr(self, 'pages') or not 0 <= index < self.pages.count():
            return
        self.pages.setCurrentIndex(index)
        if index != self.EDIT_STEP and hasattr(self, 'guided_review'):
            self.guided_review.mode.setCurrentIndex(0)
        if index == self.EXPORT_STEP:
            self._refresh_export_tables()
        self._refresh_document_header()

    def _refresh_delivery_summary(self):
        if not hasattr(self, "delivery_summary"):
            return
        if self.batch is None:
            self.delivery_summary.setText("No batch is open. Import documents from Inbox to begin.")
            return
        accepted = self.batch.records_for("ready")
        totals = self.batch.totals(accepted)
        if not accepted:
            self.delivery_summary.setText("No records are accepted yet. Resolve records in Review Queue first.")
            return
        self.delivery_summary.setText(
            f"Ready to deliver: {totals['packs']} packs  ·  {totals['pieces']:,} pieces  ·  "
            f"{(totals['bft'] or totals['net_bf']):,} board feet"
        )

    def _automation_decision(self, key, title, question):
        """Return whether to run an import action; Ask offers once/always/never."""
        policy = str(self.settings.value(key, "ask"))
        if policy == "always":
            return True
        if policy == "never":
            return False
        if prompter.active() is not None:
            return bool(prompter.decide(key, title, question, default=False))
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Question)
        dialog.setWindowTitle(title)
        dialog.setText(question)
        dialog.setInformativeText("You can change this later in Preferences.")
        once = dialog.addButton("Yes, this time", QMessageBox.ButtonRole.AcceptRole)
        always = dialog.addButton("Always run automatically", QMessageBox.ButtonRole.YesRole)
        never = dialog.addButton("No, don't run automatically", QMessageBox.ButtonRole.RejectRole)
        prompter.exec_dialog(dialog, key=key)
        clicked = dialog.clickedButton()
        if clicked is always:
            self._set_automation_policy(key, "always")
            return True
        if clicked is never:
            self._set_automation_policy(key, "never")
            return False
        return clicked is once

    def _queue_automatic_tally_check(self, path):
        """Run after table extraction so two import workers never fight over busy state."""
        if self._automation_decision(
            "tally_policy", "Check supplier tally?",
            "Check this imported PDF as a supported supplier tally sheet after its table is loaded?",
        ):
            self._pending_auto_tally = path
    def open_file_dialog(self):
        path, _ = prompter.open_file_name(
            self, "Open", "", "Supported files (*.pdf *.csv *.summitfc);;All files (*)", key='open_document'
        )
        if path:
            self.open_path(path)

    def new_document(self):
        """Close the open document and start empty, as at launch (asks to save first)."""
        if not self._may_replace_document('starting a new document') or not self.organizer.confirm_discard():
            return False
        self._clear_extraction()
        self._reset_document_data()
        self.source_pdf_path = None
        self.current_pdf_path = None
        self.pdf_search_model.setSearchString('')
        self.pdf_document.close()
        self._pdf_hidden_by_user = False
        self._hide_pdf_pane()
        self.organizer.clear()
        self.guided_review.restore({})
        self.guided_review.acceptance = None
        self._import_snapshot = None
        self.navigation.setCurrentRow(self.IMPORT_STEP)
        self.statusBar().showMessage('New document', 5000)
        return True

    def import_pdf(self):
        """Start fresh with a new PDF (unsaved page edits are offered for discard)."""
        path, _ = prompter.open_file_name(self, "Import PDF", "", "PDF files (*.pdf)", key='import_pdf')
        if path:
            self.open_path(path)

    def add_pdf(self):
        """Append PDFs to the open document, then arrange them in Organize PDF."""
        if not self.organizer.staged_path():
            self.import_pdf()
            return
        paths, _ = prompter.open_file_names(self, "Add PDF to document", "", "PDF files (*.pdf)",
                                            key='add_pdf')
        if paths and self.organizer.add_pdfs(paths):
            self.navigation.setCurrentRow(self.ORGANIZE_STEP)
            self.statusBar().showMessage(
                f"Added {len(paths)} PDF{'s' if len(paths) != 1 else ''} — arrange the pages, "
                "then choose scan options and extract", 6000)

    def import_csv(self):
        path, _ = prompter.open_file_name(self, "Import CSV", "", "CSV files (*.csv)", key='import_csv')
        if path:
            self.open_path(path)

    def audit_imported_pdf(self):
        if not self.current_pdf_path:
            prompter.information(
                self, "No imported PDF", "Import a tally PDF from Inbox first, then check that same PDF here."
            )
            return
        self.import_tallies([self.current_pdf_path])

    def import_tallies(self, paths=None):
        if paths is None:
            paths, _ = prompter.open_file_names(
                self, "Add supplier tally sheets", "", "PDF files (*.pdf)", key='import_tallies'
            )
        if not paths:
            return
        self._set_busy("Reading and checking tally sheets…", True)
        self.setEnabled(False)
        worker = TallyReadThread([str(Path(path).expanduser().resolve()) for path in paths])
        worker.result_ready.connect(self._tallies_ready)
        worker.error.connect(self._worker_error)
        self._start_worker(worker)

    def _tallies_ready(self, parsed):
        self.tally_batch = parsed
        if self.batch is None:
            self.batch = ShipmentBatch.from_packs(parsed.files, parsed.packs, parsed.errors)
        else:
            self.batch.merge_packs(parsed.files, parsed.packs, parsed.errors)
        self.setEnabled(True)
        self._set_busy("", False)
        self._populate_tally_table()
        self.navigation.setCurrentRow(self.EDIT_STEP)
        counts = self.batch.counts()
        self.statusBar().showMessage(
            f"Batch updated: {counts[READY]} ready, {counts[NEEDS_REVIEW]} need review, "
            f"{counts[APPROVED]} approved", 7000
        )

    def _populate_tally_table(self):
        batch = self.batch
        if batch is None:
            return
        table = self.tally_table
        table.setSortingEnabled(False)
        table.setRowCount(len(batch.records))
        for row, record in enumerate(batch.records):
            pack = record.pack
            if record.state == NEEDS_REVIEW:
                action = "Inspect source, then approve or exclude."
            elif record.state == EXCLUDED:
                action = "Excluded from delivery."
            elif record.state == APPROVED:
                action = "Approved for delivery."
            else:
                action = "Ready for delivery."
            summary = "  ·  ".join(filter(None, [
                f"Tally {pack.value('tally')}" if pack.value("tally") else "",
                f"{pack.value('pieces')} pieces" if pack.value("pieces") is not None else "",
                f"{pack.value('bft') or pack.value('net_bf')} BF" if (pack.value("bft") or pack.value("net_bf")) else "",
            ])) or "Header details unavailable"
            values = [
                STATE_LABELS[record.state], pack.supplier, str(pack.value("pack") or "—"),
                str(pack.page + 1), summary, action,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row)
                table.setItem(row, column, item)
        counts = batch.counts()
        totals = batch.totals(batch.records_for("ready"))
        errors = ("  ·  " + "  ".join(batch.errors)) if batch.errors else ""
        self.tally_summary.setText(
            f"{len(batch.records)} records  ·  {counts[NEEDS_REVIEW]} review  ·  "
            f"{counts[READY] + counts[APPROVED]} ready  ·  {totals['pieces']:,} pieces" + errors
        )
        self.tally_notice.setText(
            "Ready records already go to delivery. For Needs review records, inspect the source page, then accept it "
            "if it belongs in this batch or exclude it if it is a duplicate/unrelated record."
        )
        table.resizeRowsToContents()
        self._refresh_record_actions()

    def _refresh_record_actions(self):
        record = self._selected_batch_record()
        if not hasattr(self, "accept_record_button"):
            return
        needs_decision = record is not None and record.state in (NEEDS_REVIEW, EXCLUDED)
        self.accept_record_button.setEnabled(needs_decision)
        self.exclude_record_button.setEnabled(record is not None and record.state != EXCLUDED)

    def _selected_batch_record(self):
        selected = self.tally_table.selectedItems()
        if not selected or self.batch is None:
            return None
        row = selected[0].row()
        return self.batch.records[row] if 0 <= row < len(self.batch.records) else None

    def approve_selected_record(self):
        record = self._selected_batch_record()
        if record is None:
            self.statusBar().showMessage("Select a record to approve", 2500)
            return
        record.approve()
        self._populate_tally_table()
        self.statusBar().showMessage(f"Accepted {record.identity} for delivery", 3000)

    def exclude_selected_record(self):
        record = self._selected_batch_record()
        if record is None:
            self.statusBar().showMessage("Select a record to exclude", 2500)
            return
        record.exclude()
        self._populate_tally_table()
        self.statusBar().showMessage(f"Excluded {record.identity} from this batch", 3000)

    def show_tally_source(self):
        record = self._selected_batch_record()
        if record is None:
            return
        pack = record.pack
        if self.current_pdf_path != pack.source:
            self.current_pdf_path = pack.source
            self.source_pdf_path = pack.source
            self._load_pdf_view(pack.source)
        # Make the result of selecting a row obvious: reveal a fixed right pane
        # at a usable width, then change page after layout has settled.
        self._show_pdf_pane(540)
        QTimer.singleShot(0, lambda page=pack.page: self.pdf_view.pageNavigator().jump(
            page, QPointF(0, 0), self.pdf_view.zoomFactor()
        ))
        label = f"{pack.supplier} · Pack {pack.value('pack') or '—'} · Source page {pack.page + 1}"
        self.pdf_match_label.setText(label)
        notes = pack.problems()
        if notes:
            items = "".join(f"<li>{html.escape(note)}</li>" for note in notes)
            body = f"<b>{html.escape(label)}</b><br><ul>{items}</ul>"
        else:
            body = f"<b>{html.escape(label)}</b><br>✓ All available checks passed."
        self.tally_detail.setHtml(body)

    def send_verified_tallies(self):
        batch = self.batch
        if batch is None or not batch.records:
            prompter.information(self, "No batch records", "Import one or more supplier tally PDFs first.")
            return
        rows = batch.record_rows(accepted_only=True)
        if len(rows) == 1:
            prompter.warning(self, "No accepted records", "Approve a reviewed record or wait for an accepted record before opening Records.")
            return
        self.set_rows(rows)
        self.current_csv_path = None
        self.unsaved_changes = True
        self.navigation.setCurrentRow(self.EDIT_STEP)
        self.statusBar().showMessage(f"Opened {len(rows) - 1} accepted batch records", 5000)

    def _may_replace_document(self, action):
        """Negotiate destructive operations before changing any document/runtime state."""
        self.table.finish_editing()
        workers = [worker for worker in self._workers if worker.isRunning()]
        guided = self.guided_review.worker
        if guided is not None:
            workers.append(guided)
        if workers:
            answer = prompter.question(
                self, "Processing document", f"Stop the running task before {action}?\n\n"
                "Cancellation happens in the background. Retry this action after the task has stopped.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
                key='stop_running_task')
            if answer == QMessageBox.StandardButton.Yes:
                for worker in workers:
                    if hasattr(worker, 'cancel'):
                        worker.cancel()
                    else:
                        worker.requestInterruption()
                self.statusBar().showMessage('Cancelling task — wait for it to stop, then retry.')
            return False
        if not self.unsaved_changes:
            return True
        answer = prompter.question(
            self, "Unsaved changes", f"Save your project before {action}?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel, key='save_before_replacing')
        if answer == QMessageBox.StandardButton.Save:
            return bool(self.save_project())
        return answer == QMessageBox.StandardButton.Discard

    def _begin_import(self, action='opening another document'):
        if not self._may_replace_document(action):
            return False
        self._sync_sheet()
        self._import_snapshot = {
            'rows': deepcopy(self.rows), 'bundle': deepcopy(self.extraction_bundle), 'sheet': self.active_sheet,
            'source_pdf_path': self.source_pdf_path, 'current_pdf_path': self.current_pdf_path,
            'current_csv_path': self.current_csv_path, 'current_savefile': self.current_savefile,
            'undo': deepcopy(self.undo_stack), 'redo': deepcopy(self.redo_stack),
            'review': deepcopy(self.guided_review.state), 'acceptance': deepcopy(self.guided_review.acceptance),
            'dirty': self.unsaved_changes, 'title': self.windowTitle(), 'step': self.navigation.currentRow(),
            'pack': self.pack_selector.currentData(), 'profile': self.profile_selector.currentData(),
            'extraction_choice': self._extraction_choice, 'extraction_ocr': self._extraction_ocr,
            'rescan_offer': deepcopy(self._rescan_offer),
            'export_tables': deepcopy(self._export_table_choice),
            'ai_log': deepcopy(self.ai_log), 'ai_proposals': deepcopy(self.ai_proposals)}
        return True

    def _rollback_import(self):
        snapshot, self._import_snapshot = self._import_snapshot, None
        if snapshot is None:
            return False
        self._clear_extraction()
        self._export_table_choice = snapshot.get('export_tables')
        self.ai_log = snapshot.get('ai_log', [])
        self.ai_proposals = snapshot.get('ai_proposals', [])
        for name in ('source_pdf_path', 'current_pdf_path', 'current_csv_path', 'current_savefile'):
            setattr(self, name, snapshot[name])
        if self.current_pdf_path:
            self._load_pdf_view(self.current_pdf_path)
        else:
            self.pdf_document.close()
            self._hide_pdf_pane()
        self.set_rows(snapshot['rows'], remember=False)
        self._refresh_pack_choices(snapshot['pack'], snapshot['profile'])
        if snapshot['bundle']:
            self._set_extraction(snapshot['bundle'], snapshot['sheet'])
        self._extraction_choice = snapshot['extraction_choice']
        self._extraction_ocr = snapshot.get('extraction_ocr')
        self._rescan_offer = snapshot['rescan_offer']
        self._update_rescan_notice()
        self.guided_review.state = snapshot['review']
        self.guided_review.acceptance = snapshot['acceptance']
        self.undo_stack[:] = snapshot['undo']
        self.redo_stack[:] = snapshot['redo']
        self.unsaved_changes = snapshot['dirty']
        self.setWindowTitle(snapshot['title'])
        self.navigation.setCurrentRow(snapshot['step'])
        self._remember_pack_choices()
        return True

    def restart_with_runtime(self, enabled):
        if not self._may_replace_document('restarting Summit') or not self.organizer.confirm_discard():
            return False
        import dependency_manager as manager
        import runtime_bootstrap
        previous = runtime_bootstrap.read_selection()
        try:
            manager.activate_venv(enabled)
            manager.restart_app()
            return True
        except Exception as error:
            try:
                if previous is None:
                    runtime_bootstrap.settings_path().unlink(missing_ok=True)
                else:
                    runtime_bootstrap.save_selection(previous)
            except OSError:
                pass
            self._show_operation_error('Could not restart Summit', error)
            return False

    def open_path(self, path):
        suffix = Path(path).suffix.casefold()
        if suffix == ".csv":
            self.load_csv(path)
        elif suffix == ".pdf":
            # Stay on Import: the preview and its title confirm what came in,
            # and scan options are chosen in step 3 before anything is extracted.
            if self.organizer.start(path):
                self.navigation.setCurrentRow(self.IMPORT_STEP)
                self._refresh_import_preview()
        elif suffix == ".summitfc":
            self.load_project(path)
        else:
            prompter.warning(self, "Unsupported file", "Choose a PDF, CSV, or .summitfc project.")

    def load_csv(self, path, preserve_pdf=False):
        if not preserve_pdf and not self._begin_import():
            return False
        self._set_busy(f"Loading {Path(path).name}…", True)
        try:
            with open(path, "r", encoding="utf-8-sig", newline="") as handle:
                sample = handle.read(4096)
                handle.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
                except csv.Error:
                    dialect = csv.excel
                rows = [[cell for cell in row] for row in csv.reader(handle, dialect)]
            if not rows:
                raise ValueError("The file contains no rows.")
            self._clear_extraction()
            if not preserve_pdf:
                self._reset_document_data()
                self.source_pdf_path = None
                self.current_pdf_path = None
                self.pdf_search_model.setSearchString('')
                self.pdf_document.close()
                self._pdf_hidden_by_user = False
                self._hide_pdf_pane()
            self.current_csv_path = str(path)
            self.set_rows(rows, remember=False)
            self.unsaved_changes = False
            self.navigation.setCurrentRow(self.EDIT_STEP)
            self.statusBar().showMessage(f"Loaded {Path(path).name}")
            if not preserve_pdf:
                self._import_snapshot = None
            return True
        except (OSError, UnicodeError, ValueError) as error:
            self._rollback_import()
            self._show_operation_error("Could not import CSV", error)
            self.statusBar().showMessage('CSV import failed — previous document retained.')
            return False
        finally:
            self._set_busy("", False)

    def _reset_document_data(self):
        """Forget the previous document when a new import starts.

        Otherwise a failed import leaves the old rows on screen under the new
        file's name, and exporting saves them as if they came from that file.
        Undo history is cleared too, so Undo cannot bring the old data back.
        """
        self.set_rows([], remember=False)
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.current_csv_path = None
        self.current_savefile = None
        self.setWindowTitle("Summit Form Converter")
        self.unsaved_changes = False
        self._extraction_choice = None
        self._extraction_ocr = None
        self._rescan_offer = None
        self._export_table_choice = None
        self.ai_log = []
        self.ai_proposals = []
        self._update_rescan_notice()
        self._refresh_import_preview()

    def _clear_extraction(self):
        self.extraction_bundle = None
        self.active_sheet = None
        self.sheet_selector.blockSignals(True)
        self.sheet_selector.clear()
        self.sheet_selector.blockSignals(False)
        self.sheet_selector.hide()
        self.extraction_summary.hide()
        if hasattr(self, 'reference_viewer'):
            self.reference_viewer.clear()
        self._source_request = None
        self._source_selection = None
        self.source_preview.hide()
        self.pdf_view.clear_source_region()

    def _columns_reordered(self, logical_index, old_visual_index, new_visual_index):
        """Commit a header drag to the sheet data so exports use the visible order."""
        if (self._loading_table or self._resetting_columns or not self.extraction_bundle
                or not self.active_sheet):
            return
        header = self.table.horizontalHeader()
        width = self.table.columnCount()
        order = [header.logicalIndex(visual) for visual in range(width)]
        if order == list(range(width)):
            return
        self.table.finish_editing()
        rows = [[row[index] for index in order if index < len(row)] for row in self.rows]
        # The table is redrawn in the new order, so put the header sections back first.
        self._resetting_columns = True
        try:
            for logical in range(width):
                header.moveSection(header.visualIndex(logical), logical)
        finally:
            self._resetting_columns = False
        self.commit_sheet_change(rows, column_origin=order,
                                 message='Column order updated; exports will use this order.')

    def _sync_sheet(self):
        if self.extraction_bundle is None or not self.active_sheet:
            return
        self.table.finish_editing()
        self.extraction_bundle['sheets'][self.active_sheet] = [row[:] for row in self.rows]
        self.extraction_bundle.setdefault('sources', {})[self.active_sheet] = [
            [self.table.item(r, c).data(Qt.ItemDataRole.UserRole)
             if self.table.item(r, c) else None for c in range(self.table.columnCount())]
            for r in range(self.table.rowCount())]

    def _refresh_pack_choices(self, pack_id=None, profile_id=None):
        pack_id = pack_id or self.pack_selector.currentData() or 'auto'
        try:
            self._available_packs = contentpacks.list_packs()
            self._pack_discovery_error = ''
        except (ValueError, OSError) as exc:
            self._available_packs = []
            self._pack_discovery_error = str(exc)
            self.statusBar().showMessage(f'Content packs unavailable: {exc}. Generic table mode remains available.', 15000)
        self.pack_selector.blockSignals(True)
        self.pack_selector.clear()
        self.pack_selector.addItem("Auto", 'auto')
        self.pack_selector.addItem("Generic table", 'generic')
        for pack in self._available_packs:
            if pack.manifest['type'] == 'extraction':
                self.pack_selector.addItem(f"{pack.name} ({pack.version})", f"{pack.id}@{pack.version}")
        index = self.pack_selector.findData(pack_id)
        if index < 0:
            self.pack_selector.addItem(f"Unavailable: {pack_id}", pack_id)
            index = self.pack_selector.count() - 1
        self.pack_selector.setCurrentIndex(index)
        self.pack_selector.blockSignals(False)
        self._refresh_profiles(profile_id)
        self._refresh_pack_options()

    def _refresh_profiles(self, profile_id=None):
        selected = self.pack_selector.currentData()
        self.profile_selector.blockSignals(True)
        self.profile_selector.clear()
        self.profile_selector.addItem("None", None)
        for pack in self._available_packs:
            if pack.manifest['type'] != 'profile' or not self._profile_offered(pack, selected):
                continue
            self.profile_selector.addItem(f"{pack.name} ({pack.version})", f"{pack.id}@{pack.version}")
        index = self.profile_selector.findData(profile_id)
        if index < 0 and profile_id:
            pack_id = profile_id.split('@', 1)[0]
            candidates = []
            for row in range(1, self.profile_selector.count()):
                value = self.profile_selector.itemData(row)
                if isinstance(value, str) and value.split('@', 1)[0] == pack_id:
                    version = value.split('@', 1)[1]
                    candidates.append((tuple(int(part) for part in version.split('.')), row))
            if candidates:
                index = max(candidates)[1]
        if index < 0 and profile_id:
            self.profile_selector.addItem(f"Unavailable: {profile_id}", profile_id)
            index = self.profile_selector.count() - 1
        self.profile_selector.setCurrentIndex(max(0, index))
        self.profile_selector.blockSignals(False)
        if hasattr(self, 'ocr_dpi'):
            self._refresh_import_summary()

    def _profile_offered(self, profile, selected):
        """A supplier profile goes with its own pack (or Auto); a packing-list profile
        that reads any pack goes with Auto, Generic table and every bundle pack."""
        from packengine import profile_reads_pack, reads_any_pack
        selected = selected or 'auto'
        if selected == 'auto':
            return True
        if selected == 'generic':
            return reads_any_pack(profile)
        pack_id, _, version = selected.partition('@')
        pack = next((p for p in self._available_packs if p.manifest['type'] == 'extraction'
                     and p.id == pack_id and (not version or p.version == version)), None)
        if pack is None:
            return (profile.profile or {}).get('base_pack') == pack_id
        return profile_reads_pack(profile, pack)

    def _remember_pack_choices(self, *_):
        self.settings.setValue('pack_id', self.pack_selector.currentData())
        self.settings.setValue('profile_id', self.profile_selector.currentData() or '')
        self._offer_rescan_for_selection()

    def _pack_changed(self, *_):
        self._refresh_profiles()
        self._refresh_pack_options()
        self._remember_pack_choices()

    def _selected_extraction_pack(self):
        selected = self.pack_selector.currentData() or ''
        if selected in ('auto', 'generic'):
            return None
        pack_id, _, version = selected.partition('@')
        return next((p for p in getattr(self, '_available_packs', [])
                     if p.manifest['type'] == 'extraction' and p.id == pack_id
                     and (not version or p.version == version)), None)

    def _refresh_pack_options(self):
        """Show the tally layout choice only for a pack that declares it."""
        if not hasattr(self, 'pack_option_selector'):
            return
        pack = self._selected_extraction_pack()
        extraction = getattr(pack, 'extraction', None) or {}
        spec = extraction.get('options', {}).get('tally_layout') if pack else None
        selector = self.pack_option_selector
        selector.blockSignals(True)
        selector.clear()
        if spec:
            for choice in spec['choices']:
                selector.addItem(choice['label'], choice['value'])
            saved = self.settings.value(f'pack_option/{pack.id}/tally_layout', spec['default'])
            selector.setCurrentIndex(max(0, selector.findData(saved)))
            self._pack_option_form.labelForField(selector).setText(spec['label'])
        selector.blockSignals(False)
        self._pack_option_form.setRowVisible(selector, bool(spec))

    def _remember_pack_option(self, *_):
        pack = self._selected_extraction_pack()
        if pack and self.pack_option_selector.count():
            self.settings.setValue(f'pack_option/{pack.id}/tally_layout',
                                   self.pack_option_selector.currentData())
            self._offer_rescan_for_selection()

    def _pack_options(self):
        if self.pack_option_selector.count() and self.pack_option_selector.isVisibleTo(self):
            return {'tally_layout': self.pack_option_selector.currentData()}
        return {}

    def _extraction_pack_names(self):
        return {f"{pack.id}@{pack.version}": pack.name for pack in getattr(self, '_available_packs', [])
                if pack.manifest['type'] == 'extraction'}

    def report_problem(self):
        """Help → Report a problem or request a feature… (`bugreport`).

        Summit sends nothing itself: the dialog shows every fact it would include, and
        the person chooses a GitHub issue, their own email client, or the clipboard.
        """
        import bugreport
        return bugreport.report(self, self)

    def check_for_updates(self):
        """Update in the menu bar: version, install type and the latest GitHub release."""
        import updates
        return updates.show(self)

    def manage_content_packs(self):
        pack_id, profile_id = self.pack_selector.currentData(), self.profile_selector.currentData()
        before = set(self._extraction_pack_names())
        prompter.exec_dialog(ContentPackDialog(self), key='content_packs_dialog')
        self._refresh_pack_choices(pack_id, profile_id)
        names = self._extraction_pack_names()
        added = [key for key in names if key not in before]
        self.settings.setValue('pack_id', self.pack_selector.currentData())
        self.settings.setValue('profile_id', self.profile_selector.currentData() or '')
        if added:
            self._offer_rescan_for_new_packs(added, names)

    def _offer_rescan_for_new_packs(self, added, names):
        source = self.source_pdf_path or self.current_pdf_path
        label = ', '.join(names[key] for key in added)
        if not source or self._extraction_choice is None:
            self.statusBar().showMessage(f'Installed {label}. It is available for the next PDF.', 10000)
            return
        # One new pack: offer exactly that pack. Several: let Auto pick between them.
        target = added[0] if len(added) == 1 else 'auto'
        self._rescan_offer = {'choice': (target, None), 'installed': label}
        self._update_rescan_notice()
        # Show the offer beside the settings; nothing changes until Rescan is clicked.
        self.navigation.setCurrentRow(self.SCAN_STEP)
        self.statusBar().showMessage(f'Installed {label}. You can rescan {Path(source).name} with it.', 10000)

    def _current_choice(self):
        return (self.pack_selector.currentData(), self.profile_selector.currentData())

    def _ocr_choice(self):
        """Text recognition, scan resolution and fallback: changing any offers a rescan."""
        return (self.ocr_mode.currentData(), self.ocr_dpi.currentData(),
                self.scan_florence_fallback.isChecked(), self.scan_tesseract_reread.isChecked(),
                tuple(sorted(self._pack_options().items())))

    def _offer_rescan_for_selection(self):
        """The user picked a different pack/profile or OCR setting while a PDF is open."""
        if self._extraction_choice is None or not (self.source_pdf_path or self.current_pdf_path):
            return
        choice = self._current_choice()
        offer = self._rescan_offer or {}
        installed = offer.get('installed') if offer.get('choice', (None,))[0] == choice[0] else None
        changed = (choice != self._extraction_choice or
                   (self._extraction_ocr is not None and self._ocr_choice() != self._extraction_ocr))
        self._rescan_offer = ({'choice': choice, 'installed': installed}
                              if installed or changed else None)
        self._update_rescan_notice()

    def _choice_label(self, choice):
        pack, profile = choice
        index = self.pack_selector.findData(pack)
        name = self.pack_selector.itemText(index) if index >= 0 else pack
        if profile:
            index = self.profile_selector.findData(profile)
            name += f" · {self.profile_selector.itemText(index) if index >= 0 else profile}"
        return name

    def _update_rescan_notice(self):
        if not hasattr(self, 'rescan_notice'):
            return
        source = self.source_pdf_path or self.current_pdf_path
        offer = self._rescan_offer
        busy = bool(self._busy_message) if hasattr(self, '_busy_message') else False
        ocr_changed = (self._extraction_ocr is not None and
                       self._ocr_choice() != self._extraction_ocr)
        show = bool(offer and source and self._extraction_choice is not None and not busy
                    and (offer.get('installed') or offer['choice'] != self._extraction_choice
                         or ocr_changed))
        self.rescan_notice.setVisible(show)
        if hasattr(self, 'scan_extract_button'):
            self._sync_scan_step()
        if not show:
            return
        name = Path(source).name
        target = self._choice_label(offer['choice'])
        if offer.get('installed'):
            self.rescan_title.setText(f"New extraction pack installed: {offer['installed']}")
        elif offer['choice'] != self._extraction_choice:
            self.rescan_title.setText(f"Extraction pack changed to {target}")
        else:
            self.rescan_title.setText("Text recognition settings changed")
        detail = f"{name} was scanned with {self._choice_label(self._extraction_choice)}. "
        detail += "Rescan it to rebuild the table with the new settings."
        if self.unsaved_changes:
            detail += " You will be asked to save your edits first."
        else:
            detail += " This replaces the current table."
        self.rescan_detail.setText(detail)
        self.rescan_button.setText(f"Rescan with {target}" if len(target) <= 32 else "Rescan PDF")
        self.rescan_button.setToolTip(f"Extract {name} again using {target}.")

    def dismiss_rescan_offer(self):
        self._rescan_offer = None
        self._update_rescan_notice()

    def rescan_current_pdf(self):
        """Re-extract the open source PDF with the offered pack, keeping the old table on failure."""
        source = self.source_pdf_path or self.current_pdf_path
        offer = self._rescan_offer
        if not offer or not source:
            return
        if not Path(source).is_file():
            prompter.warning(self, 'Source PDF not found',
                                f'{source} is no longer available, so it cannot be rescanned.\n\n'
                                'Import the PDF again from its new location.')
            return
        previous = self._current_choice()
        pack, profile = offer['choice']
        self.pack_selector.setCurrentIndex(max(0, self.pack_selector.findData(pack)))
        if profile is not None:
            self.profile_selector.setCurrentIndex(max(0, self.profile_selector.findData(profile)))
        if self.load_pdf(source, action=f'rescanning {Path(source).name}') is False:
            # Cancelled before anything changed: restore the selection and the offer.
            self.pack_selector.blockSignals(True)
            self.pack_selector.setCurrentIndex(max(0, self.pack_selector.findData(previous[0])))
            self.pack_selector.blockSignals(False)
            self._refresh_profiles(previous[1])
            self._remember_pack_choices()
            self._rescan_offer = offer
            self._update_rescan_notice()

    def _extraction_details_text(self):
        bundle = self.extraction_bundle or {}
        lines = []
        if getattr(self, '_pack_discovery_error', ''):
            lines.append(f'Pack discovery error: {self._pack_discovery_error}')
        for key in ('pack', 'profile'):
            metadata = bundle.get(key)
            if metadata:
                lines.append(f"{key.title()}: {metadata.get('name', '')} — {metadata.get('id', '')}@{metadata.get('version', '')}")
                if metadata.get('digest'):
                    lines.append(f"Digest: {metadata['digest']}")
        lines.append(str(bundle.get('summary', 'No extraction loaded.')))
        lines.extend(str(warning) for warning in bundle.get('warnings', []))
        for candidate in bundle.get('recognition', []):
            lines.append(f"{candidate.get('name', '')} ({candidate.get('id', '')}@{candidate.get('version', '')}): "
                         f"matched={candidate.get('matched', False)}, score={candidate.get('score', 0)}")
            lines.extend(f"  {evidence}" for evidence in candidate.get('evidence', []))
        return '\n'.join(lines)

    def show_extraction_details(self):
        prompter.information(self, "Extraction details", self._extraction_details_text())

    def _set_extraction(self, bundle, active=None):
        if not isinstance(bundle, dict) or not isinstance(bundle.get('sheets'), dict) or not bundle['sheets']:
            raise ValueError('The extraction bundle contains no sheets.')
        self._clear_extraction()
        order = _ordered_sheet_names(bundle)
        for key in ('sheets', 'sources', 'schemas'):
            mapping = bundle.get(key)
            if isinstance(mapping, dict):
                bundle[key] = {name: mapping[name] for name in order if name in mapping}
        _mark_scan_checks(bundle)
        from packengine import TALLY_SOURCES_ALIGNED
        # Whatever is shown is in today's format: load_project realigned older projects.
        bundle.setdefault(TALLY_SOURCES_ALIGNED, True)
        self.extraction_bundle = bundle
        self.sheet_selector.blockSignals(True)
        roles = bundle.get('sheet_roles', {})
        for sheet in order:
            role = roles.get(sheet, 'main' if sheet == bundle.get('primary_sheet') else 'extra')
            marker = 'Main data' if role == 'main' else 'Extra'
            self.sheet_selector.addItem(f'{marker} · {sheet}', sheet)
            index = self.sheet_selector.count() - 1
            self.sheet_selector.setItemData(index, f'{marker} sheet', Qt.ItemDataRole.ToolTipRole)
        self.sheet_selector.blockSignals(False)
        self.sheet_selector.show()
        summary = str(bundle.get('summary', ''))
        warnings = list(bundle.get('warnings', []))
        if self.pack_selector.currentData() == 'generic' and not bundle.get('pack'):
            warnings.insert(0,
                'Generic table mode: supplier-specific rules are disabled. '
                'Select Auto or the matching supplier pack and reimport the PDF.')
        self.extraction_summary.setText(summary + ('\n' + '\n'.join(warnings) if warnings else ''))
        self.extraction_summary.setToolTip(self._extraction_details_text())
        self.extraction_summary.show()
        name = active if active in bundle['sheets'] else next(iter(bundle['sheets']))
        self._switch_sheet(name)
        self.sheet_selector.setCurrentIndex(self.sheet_selector.findData(name))
        if hasattr(self, 'guided_review'):
            self.guided_review.refresh()

    def _sheet_index_changed(self, index):
        name = self.sheet_selector.itemData(index)
        if name:
            self._switch_sheet(name)

    def _switch_sheet(self, name):
        if not self.extraction_bundle or name not in self.extraction_bundle['sheets'] or name == self.active_sheet:
            return
        self._sync_sheet()
        self._source_request = None
        if hasattr(self, 'reference_viewer'):
            self.reference_viewer.clear()
        self._source_selection = None
        self.source_preview.hide()
        self.pdf_view.clear_source_region()
        self.active_sheet = name
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.set_rows(self.extraction_bundle['sheets'][name], remember=False)
        pack_style = self.extraction_bundle.get('sheet_styles', {}).get(name, {})
        title = pack_style.get('title', '')
        subtitle = pack_style.get('subtitle', '')
        if title or subtitle:
            accent = pack_style.get('accent', '17734D')
            self.report_heading.setText(
                f'<span style="font-size:11pt;font-weight:700;color:#{accent}">{html.escape(title)}</span>'
                + (f'<span style="font-size:9pt;color:#475569">&nbsp;&nbsp;·&nbsp;&nbsp;{html.escape(subtitle)}</span>' if subtitle else ''))
            self.report_heading.show()
        else:
            self.report_heading.clear()
            self.report_heading.hide()
        if pack_style:
            self.table.setAlternatingRowColors(False)
            accent = pack_style.get('accent', '17734D')
            header = pack_style.get('header_fill', accent)
            header_text = pack_style.get('header_text', 'FFFFFF')
            row_fill = pack_style.get('row_fill', 'FFFFFF')
            border = pack_style.get('border', 'D3E6D9')
            self.table.setStyleSheet(
                f'QTableWidget {{ background: #{row_fill}; alternate-background-color: #{row_fill}; '
                f'color: #1f2937; gridline-color: #{border}; }}'
                f'QHeaderView::section {{ background: #{header}; color: #{header_text}; '
                                'font-weight: 700; padding: 5px; border: 0; }')
        else:
            self.table.setAlternatingRowColors(True)
            self.table.setStyleSheet('')
        row_styles = self.extraction_bundle.get('sheet_row_styles', {}).get(name, [])
        self._style_summary_rows(row_styles)
        if pack_style and row_styles:
            for row_index, row_style in enumerate(row_styles):
                if row_index >= self.table.rowCount():
                    break
                if row_style == 'group':
                    fill, foreground = pack_style.get('group_fill', 'E4F2E9'), '1F2937'
                elif row_style in ('subtotal', 'grandtotal'):
                    fill, foreground = pack_style.get('group_fill', 'E4F2E9'), '1F2937'
                elif row_style == 'total':
                    fill, foreground = pack_style.get('accent', '17734D'), 'FFFFFF'
                else:
                    fill, foreground = pack_style.get('row_fill', 'FFFFFF'), '1F2937'
                for column in range(self.table.columnCount()):
                    item = self.table.item(row_index, column)
                    if item:
                        item.setBackground(QColor(f'#{fill}'))
                        item.setForeground(QColor(f'#{foreground}'))
        cell_references = self.extraction_bundle.get('sheet_references', {}).get(name, [])
        for row_index, row_refs in enumerate(cell_references):
            for column_index, references in enumerate(row_refs):
                item = self.table.item(row_index, column_index)
                if item is not None:
                    item.setData(CELL_REFERENCES_ROLE, references)
        from guidedocr import scan_flags
        sources = self.extraction_bundle.get('sources', {}).get(name, [])
        self.table.blockSignals(True)
        for r, row in enumerate(sources):
            for c, source in enumerate(row):
                item = self.table.item(r, c)
                if item is None or not isinstance(source, dict):
                    continue
                item.setData(Qt.ItemDataRole.UserRole, source)
                issues = source.get('issues', [])
                if self.table.horizontalHeaderItem(c).text() == 'Review':
                    item.setToolTip('Summit-generated review notes (not OCR values).\n'
                                    + '\n'.join('• ' + issue for issue in issues))
                else:
                    notes = scan_flags(source)
                    item.setToolTip('Page {}: {}{}'.format(source.get('page', '?'), source.get('text', ''),
                        '\nReview notes:\n' + '\n'.join('• ' + note for note in notes) if notes else ''))
        self.table.blockSignals(False)
        # The scan's flags are ✓ marks (see _mark_scan_checks): one highlight for both.
        marks = self.extraction_bundle.get('sheet_rechecks', {}).get(name, [])
        for row_index, row_marks in enumerate(marks):
            for column_index, marked in enumerate(row_marks):
                if marked:
                    item = self.table.item(row_index, column_index)
                    if item:
                        item.setBackground(QColor(f'#{RECHECK_FILL}'))
                        item.setForeground(QColor('#7C2D12'))
        for key, formula in self.extraction_bundle.get('sheet_formulas', {}).get(name, {}).items():
            r, c = (int(part) for part in key.split(','))
            item = self.table.item(r, c)
            if item:
                item.setData(FORMULA_ROLE, formula)
        self._sync_summary_formulas()
        self._recalculate_formulas()
        from review_widgets import UNCERTAINTY_ROLE
        self.table.blockSignals(True)
        schema = self.extraction_bundle.get('schemas', {}).get(name, [])
        for column, field in enumerate(schema):
            if field.get('id') not in ('row_label', 'column_label'):
                continue
            for row in range(self.table.rowCount()):
                item = self.table.item(row, column)
                if item is None:
                    continue
                origin = item.data(Qt.ItemDataRole.UserRole) or {}
                issues = origin.get('issues', []) if isinstance(origin, dict) else []
                if (field.get('id') == 'row_label' and item.data(Qt.ItemDataRole.UserRole) is None
                        and any(f.get('id') == 'grid_row' and c < len(self.rows[row + 1])
                                and self.rows[row + 1][c] == 'total' for c, f in enumerate(schema))):
                    continue  # Per-length subtotals intentionally have no width.
                if not item.text():
                    item.setData(UNCERTAINTY_ROLE, 'unreadable')
                    item.setToolTip('Unreadable axis label. The numeric value is unset. '
                                    'To see the original OCR text, turn on Preferences → Show raw OCR columns. '
                                    'Open Source checks and use Correct shared heading after verifying the printed value.')
                elif not origin.get('corrected_by_user') and any('punctuation uncertain' in issue for issue in issues):
                    item.setData(UNCERTAINTY_ROLE, 'provisional')
        self.table.blockSignals(False)

    def _jump_to_source(self, source):
        try:
            page = int(source['page']) - 1
            x0, top, x1, bottom = map(float, source['bbox'])
            if page < 0 or page >= self.pdf_document.pageCount() or x1 <= x0 or bottom <= top:
                return
        except (KeyError, TypeError, ValueError):
            return
        self._source_selection = (page, (x0, top, x1, bottom))
        self.show_pdf_viewer()
        self.pdf_view.pageNavigator().jump(page, QPointF(x0, top), self.pdf_view.zoomFactor())
        self._render_source_crop()
        self.pdf_view.set_source_region(page, (x0, top, x1, bottom))
        self.source_preview.setVisible(self.crop_toggle.isChecked())

    def _render_source_crop(self):
        """Draw the selected cell's area at the preview's own zoom, outlined in amber.

        Rendered from PDF points at the chosen scale, so the crop is as sharp at 8× as
        at 1× and never follows the viewer's zoom above it.
        """
        if not self._source_selection or self.pdf_document.pageCount() == 0:
            return False
        page, (x0, top, x1, bottom) = self._source_selection
        if not 0 <= page < self.pdf_document.pageCount():
            return False
        from PyQt6.QtCore import QRect
        scale = 1.5 * self.source_preview.zoom()
        size = self.pdf_document.pagePointSize(page)
        image = self.pdf_document.render(page, (size * scale).toSize())
        if image.isNull():
            return False
        rect = QRect(round(x0 * scale), round(top * scale),
                     max(1, round((x1 - x0) * scale)), max(1, round((bottom - top) * scale)))
        # Context around the cell in PDF points, so zooming shows more detail, not more page.
        margin_x, margin_y = round(40 * scale), round(28 * scale)
        context = rect.adjusted(-margin_x, -margin_y, margin_x, margin_y).intersected(image.rect())
        crop = image.copy(context)
        painter = QPainter(crop)
        painter.setPen(QPen(QColor('#d88b00'), max(2, round(2 * self.source_preview.zoom()))))
        painter.drawRect(rect.translated(-context.x(), -context.y()))
        painter.end()
        self.source_preview.setPixmap(QPixmap.fromImage(crop))
        self.source_preview.set_caption(f'Selected cell · page {page + 1}')
        return True

    def _source_crop_zoomed(self, zoom):
        """The crop's own zoom buttons: render again at the new scale and remember it."""
        self.settings.setValue('source_crop_zoom', float(zoom))
        self._render_source_crop()

    def _toggle_source_crop(self, shown):
        self.settings.setValue('show_source_crop', bool(shown))
        has_crop = self.source_preview.pixmap() is not None and not self.source_preview.pixmap().isNull()
        self.source_preview.setVisible(bool(shown) and has_crop and self._source_selection is not None)

    def load_pdf(self, path, action='opening another document'):
        if not self._begin_import(action):
            return False
        source = str(Path(path).expanduser().resolve())
        self._set_busy(f"Inspecting {Path(source).name}…", True)
        try:
            has_text = PDFChecker(source).has_text()
        except Exception as error:
            self._rollback_import()
            self._set_busy("", False)
            self.statusBar().showMessage(f"Could not read {Path(source).name} — previous document retained")
            self._show_operation_error("Could not read PDF", error)
            return False
        self._clear_extraction()
        self._reset_document_data()
        self.source_pdf_path = source
        self.current_pdf_path = source
        self._load_pdf_view(source)
        if has_text or self.ocr_mode.currentData():
            self._extract_pdf(source)
            return
        if self._automation_decision(
            "ocr_policy", "Run OCR?",
            "One or more pages have no usable text layer. OCRmyPDF will keep existing text pages and OCR only image-only pages.",
        ):
            self._lock_extraction_controls()
            self._set_busy("Running OCR on scanned PDF…", True)
            self._ocr_output = None
            worker = OCRThread(source)
            worker.result_ready.connect(self._store_ocr_result)
            worker.error.connect(self._worker_error)
            worker.finished.connect(self._ocr_thread_stopped)
            self._start_worker(worker)
        else:
            self._rollback_import()
            self._set_busy("OCR cancelled — previous document retained", False)
            self.extraction_finished.emit(False, 'Whole-page OCR was not run (Preferences → automation '
                                                 'policy, or declined), so nothing was extracted.')

    def _lock_extraction_controls(self):
        # Whole-page OCR can hand off to a second worker. Hold one lock across
        # both phases; don't take a second snapshot of already-disabled controls.
        if hasattr(self, '_extraction_controls'):
            return
        page = self.pages.widget(self.IMPORT_STEP)
        controls = [self.menuBar(), self.drop_zone, self.import_options, self.rescan_notice,
                    self.pages.widget(self.EDIT_STEP), self.pages.widget(self.EXPORT_STEP), self.pdf_dock]
        # Navigation stays live: the Arrange and Back buttons only change steps.
        controls.extend(b for b in page.findChildren(QPushButton)
                        if b is not self.import_preview_arrange)
        self.organizer.extraction_locked = True
        self.organizer._sync_actions()
        # Snapshot the enabled state before disabling any parent widgets.
        self._extraction_controls = [c for c in controls if c.isEnabled()]
        for control in self._extraction_controls:
            control.setEnabled(False)
        self._sync_scan_step()

    def _unlock_extraction_controls(self):
        controls = getattr(self, '_extraction_controls', None)
        if controls is None:
            return
        del self._extraction_controls
        for control in controls:
            control.setEnabled(True)
        self.organizer.extraction_locked = False
        self.organizer._sync_actions()
        self._sync_scan_step()

    def _start_worker(self, worker):
        # Replacing self.worker used to drop the last reference to a QThread that was
        # still running (e.g. from inside the OCR thread's own finished handler), which
        # crashes Qt. Keep every thread referenced until it has really stopped.
        self.worker = worker
        self._workers.add(worker)
        worker.finished.connect(lambda w=worker: self._worker_stopped(w))
        worker.start()

    def _worker_stopped(self, worker):
        worker.wait()
        self._workers.discard(worker)
        if self.worker is worker:
            self.worker = None

    def _store_ocr_result(self, path):
        self._ocr_output = path

    def _ocr_thread_stopped(self):
        output = self._ocr_output
        self._ocr_output = None
        if output:
            self.current_pdf_path = output
            self.source_pdf_path = output
            self._load_pdf_view(output)
            self._extract_pdf(output)
        else:
            self._unlock_extraction_controls()
            self._set_busy("", False)
            self.extraction_finished.emit(False, 'OCR produced no document to extract.')

    def _extract_pdf(self, path):
        florence = self._florence_selected()
        fallback = self._florence_enabled() and self.scan_florence_fallback.isChecked() and not florence
        if (florence or fallback) and (problem := self._florence_problem()):
            # Never fall back to Tesseract silently: say why, and keep the old document.
            what = 'Florence-2 local AI (experimental)' if florence else 'Florence-2 fallback'
            self._worker_error(f'{what} cannot run.\n\n{problem}')
            self.show_import_options()
            return
        self._lock_extraction_controls()
        self._set_busy('Extracting with Florence-2 local AI (experimental, slow)…' if florence
                       else "Extracting tables from PDF…", True)
        options = {}
        if self.guided_review.state.get('regions') and (
                self.source_pdf_path or self.current_pdf_path) and self.guided_review.bind() is not None:
            ignored = [r for r in self.guided_review.state['regions'] if r['kind'] == 'ignore']
            if ignored:
                options = {'ignore_regions': ignored, 'table_ocr': True,
                           'ocr_dpi': self.ocr_dpi.currentData()}
        mode = self.ocr_mode.currentData()
        if mode:
            # Pass the mode through as-is; coercing it to True would turn the
            # automatic comparison into a plain table-aware run.
            options.update(table_ocr=mode, ocr_dpi=self.ocr_dpi.currentData())
        if florence:
            options['florence_model_dir'] = self._florence_model_dir()
        elif fallback:
            options.update(florence_fallback=True, florence_model_dir=self._florence_model_dir())
        options['tesseract_reread'] = self.scan_tesseract_reread.isChecked()
        options['pack_options'] = self._pack_options()
        self._pending_choice = self._current_choice()
        self._pending_ocr = self._ocr_choice()
        worker = CamelotThread(path, "csv", pack_id=self.pack_selector.currentData(),
                               profile_id=self.profile_selector.currentData(), **options)
        worker.result_ready.connect(self._pdf_finished)
        worker.error.connect(self._worker_error)
        self._start_worker(worker)

    def _pdf_finished(self, csv_path):
        self._unlock_extraction_controls()
        if not self.load_csv(csv_path, preserve_pdf=True):
            self.extraction_finished.emit(False, 'The extracted table could not be loaded.')
            return
        companion = Path(str(csv_path) + '.extraction.json')
        if companion.is_file():
            try:
                self._set_extraction(json.loads(companion.read_text(encoding='utf-8')))
            except (ValueError, TypeError, OSError) as exc:
                self._clear_extraction()
                self.statusBar().showMessage(f'CSV loaded; extraction metadata unavailable: {exc}', 12000)
        self._extraction_choice = self._pending_choice
        self._extraction_ocr = getattr(self, '_pending_ocr', None)
        self._rescan_offer = None
        self._refresh_import_preview()
        self._import_snapshot = None
        self._set_busy("", False)
        self.statusBar().showMessage(
            self.extraction_bundle.get('summary', 'Table extraction complete')
            if self.extraction_bundle else 'Table extraction complete')
        count = self._open_review_count()
        self.statusBar().showMessage(
            f'Loaded extracted data. {count} source checks still need review.' if count else
            'Loaded extracted data. Automated checks do not verify every value; compare with the PDF.', 10000)
        self.extraction_finished.emit(True, str((self.extraction_bundle or {}).get('summary', '')))

    def _worker_error(self, message):
        self._unlock_extraction_controls()
        self.setEnabled(True)  # batch tally imports still lock the window
        restored = self._rollback_import()
        self._set_busy('Operation failed — previous document retained' if restored else 'Operation failed', False)
        if 'cancelled' not in str(message).lower():
            self._show_operation_error("Could not process document", message)
        self.extraction_finished.emit(False, str(message))

    def _set_raw_ocr_columns(self, visible):
        self.settings.setValue('show_raw_ocr_columns', visible)
        self._refresh_raw_ocr_columns()
        self._refresh_table_summary()

    def _refresh_raw_ocr_columns(self):
        # Keep the bundle and column indexes intact for linked edits, review and export.
        schema = (self.extraction_bundle or {}).get('schemas', {}).get(self.active_sheet, [])
        hide_raw = not self.settings.value('show_raw_ocr_columns', False, type=bool)
        for column in range(self.table.columnCount()):
            header = self.table.horizontalHeaderItem(column)
            field = schema[column] if column < len(schema) else {}
            raw = (header is not None and header.text() == field.get('label')
                   and field.get('id', '').endswith(('_raw', '_ocr')))
            self.table.setColumnHidden(column, hide_raw and raw)

    def _refresh_table_summary(self):
        columns = sum(not self.table.isColumnHidden(c) for c in range(self.table.columnCount()))
        self.data_summary.setText(f"{self.table.rowCount():,} records  ·  {columns} columns")

    def set_rows(self, rows, remember=True):
        if remember and self.extraction_bundle is not None and self.active_sheet and not self._loading_table:
            # An edit of an extraction sheet: keep PDF sources, row types and formulas with their cells.
            self.commit_sheet_change(rows)
            return
        normalized = self.assistant._rectangular([[str(cell) for cell in row] for row in rows])
        if remember:
            self._push_undo(self.rows)
        scroll = (self.table.verticalScrollBar().value(), self.table.horizontalScrollBar().value())
        widths = {
            self.table.horizontalHeaderItem(c).text(): self.table.columnWidth(c)
            for c in range(self.table.columnCount())
            if self.table.horizontalHeaderItem(c) and not self.table.isColumnHidden(c)
        }
        self.rows = normalized
        self._loading_table = True
        self.table.blockSignals(True)
        self.table.clear()
        if not normalized:
            self.table.setRowCount(0)
            self.table.setColumnCount(0)
        else:
            headers = normalized[0]
            self.table.setColumnCount(len(headers))
            self.table.setHorizontalHeaderLabels(headers)
            if self.extraction_bundle:
                for column, name in enumerate(headers):
                    if name == 'Review':
                        self.table.horizontalHeaderItem(column).setToolTip(
                            'Summit-generated review notes, not text extracted from the PDF. '
                            'Bullets separate independent checks; original OCR is in Raw extraction.')
            self.table.setRowCount(max(0, len(normalized) - 1))
            for row_index, row in enumerate(normalized[1:]):
                for column, value in enumerate(row):
                    self.table.setItem(row_index, column, QTableWidgetItem(value))
            # Keep column widths the user dragged, matched by column name.
            for column, name in enumerate(headers):
                if name in widths and column != len(headers) - 1:
                    self.table.setColumnWidth(column, widths[name])
        self.table.blockSignals(False)
        self._loading_table = False
        self.table.verticalScrollBar().setValue(scroll[0])
        self.table.horizontalScrollBar().setValue(scroll[1])
        self._refresh_raw_ocr_columns()
        self._refresh_table_summary()
        self.sheet.update_stats()
        self.refresh_mapping()
        self._update_linked_fill()
        self._refresh_document_header()
        if hasattr(self, 'pages') and self.pages.currentIndex() == self.EXPORT_STEP:
            self._refresh_export_tables()

    def _push_undo(self, rows):
        if not rows:
            return
        if self.extraction_bundle is not None and self.active_sheet:
            # The whole sheet state, so undo also brings back formulas, sources and row types.
            self.undo_stack.append(self._sheet_snapshot(rows))
        else:
            self.undo_stack.append([row[:] for row in rows])
        self.undo_stack = self.undo_stack[-100:]
        self.redo_stack.clear()

    def _restore(self, source, target, label):
        self.table.finish_editing()
        if not source:
            self.statusBar().showMessage(f"Nothing to {label.lower()}", 2500)
            return
        current = (self.table.currentRow(), self.table.currentColumn())
        entry = source.pop()
        if isinstance(entry, dict) and 'state' in entry:
            target.append(self._sheet_snapshot())
            self._apply_sheet_snapshot(entry)
        elif isinstance(entry, dict):
            # A linked fill or an automation step changed several sheets: swap the whole document back.
            target.append(self.document_snapshot())
            self.install_document_snapshot(entry)
        else:
            target.append([row[:] for row in self.rows])
            self.set_rows(entry, remember=False)
        self.unsaved_changes = True
        if current[0] >= 0:
            self.sheet.select(*current)
        self.statusBar().showMessage(f"{label} — {len(self.undo_stack)} step(s) left to undo", 2500)

    def document_snapshot(self):
        """The whole document as a bundle-level undo entry (linked fills, automation steps)."""
        self._sync_sheet()
        return {'rows': [row[:] for row in self.rows], 'sheet': self.active_sheet,
                'bundle': deepcopy(self.extraction_bundle)}

    def install_document_snapshot(self, entry):
        """Put back a ``document_snapshot`` (or a linked fill's entry), keeping undo history."""
        stacks = (self.undo_stack[:], self.redo_stack[:])
        bundle = entry.get('bundle')
        if bundle is None:
            if self.extraction_bundle is not None:
                self._clear_extraction()
            self.set_rows(entry['rows'], remember=False)
        else:
            sheet = entry.get('sheet')
            if sheet not in bundle['sheets']:
                sheet = self.active_sheet if self.active_sheet in bundle['sheets'] else None
            same_tables = (self.extraction_bundle is not None
                           and list(self.extraction_bundle['sheets']) == list(bundle['sheets']))
            if same_tables and sheet in (None, self.active_sheet):
                self.extraction_bundle = bundle
                self._reload_active_sheet()
            else:  # tables were added or removed, or another one is shown
                self._set_extraction(bundle, active=sheet)
        self.undo_stack[:], self.redo_stack[:] = stacks

    def _reload_active_sheet(self):
        """Redraw the active sheet from the extraction bundle, keeping undo history."""
        name, stacks = self.active_sheet, (self.undo_stack[:], self.redo_stack[:])
        current = (self.table.currentRow(), self.table.currentColumn())
        self.active_sheet = None  # _switch_sheet ignores the sheet that is already active
        self._switch_sheet(name)
        self.undo_stack[:], self.redo_stack[:] = stacks
        if current[0] >= 0:
            self.table.setCurrentCell(*current)

    def _linked_cell(self, row, column):
        """(bundle definition, value, linked cells) for a table cell, or None."""
        import linked_cells
        bundle = self.extraction_bundle or {}
        schema = bundle.get('schemas', {}).get(self.active_sheet, [])
        item = self.table.item(row, column)
        if item is None or not 0 <= column < len(schema):
            return None
        if linked_cells.link_key(item.data(Qt.ItemDataRole.UserRole), schema[column]) is None:
            return None
        try:
            value = linked_cells.normalize(item.text(), schema[column])
        except ValueError:
            return None
        sources = bundle.get('sources', {}).get(self.active_sheet, [])
        if row < len(sources) and column < len(sources[row]):
            sources[row][column] = item.data(Qt.ItemDataRole.UserRole)  # edits keep their source
        cells = linked_cells.find_linked(bundle, self.active_sheet, row + 1, column)
        return (schema[column], value, cells) if cells else None

    def _update_linked_fill(self):
        linked = self._linked_cell(self.table.currentRow(), self.table.currentColumn())
        if linked:
            import linked_cells
            mirrored = linked_cells.mirrors(self.extraction_bundle, self.active_sheet,
                                            self.table.currentRow() + 1, self.table.currentColumn(),
                                            linked[2])
            others = [cell for cell in linked[2] if cell not in mirrored]
            linked = (linked[0], linked[1], others) if others else None
        self.fill_linked_button.setVisible(linked is not None)
        if linked:
            count = len(linked[2])
            self.fill_linked_button.setToolTip(
                f"This value is printed once on the PDF and also appears in {count} other "
                f"cell{'s' * (count != 1)}. Choose which of them to update.")

    def fill_linked_from_current(self):
        self.table.finish_editing()
        self._offer_linked_fill(self.table.currentRow(), self.table.currentColumn())

    def _ask_linked_fill(self, value, page, empty, different, details):
        """Ask which linked cells to update: 'all', 'empty', or None (only this cell)."""
        total = len(empty) + len(different)
        if prompter.active() is not None:
            # Linked cells change only through an explicit edit of each one.
            return prompter.decide('linked_fill', 'Update linked cells?',
                                   f'“{value}” (page {page}) also appears in {total} other cell(s).')
        from PyQt6.QtWidgets import QDialog, QListWidget
        dialog = QDialog(self)
        dialog.setWindowTitle('Update linked cells?')
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        heading = QLabel(f"“{value}” is printed once on page {page} of the PDF and also appears in "
                         f"{total} other cell{'s' * (total != 1)}. Update them too?")
        heading.setStyleSheet('font-weight: 700;')
        parts = []
        if empty:
            parts.append(f"{len(empty)} {'is' if len(empty) == 1 else 'are'} empty")
        if different:
            parts.append(f"{len(different)} already {'has' if len(different) == 1 else 'have'} "
                         "a different value, which would be overwritten")
        summary = QLabel(' and '.join(parts).capitalize() + '. Undo (Ctrl+Z) reverts the whole change.')
        summary.setObjectName('muted')
        for label in (heading, summary):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
        changes = QListWidget()
        changes.setAccessibleName('Linked cells and the change each would get')
        changes.addItems(details)
        # The sidebar's roomy list-item padding is too tall for a list of changes.
        changes.setStyleSheet('QListWidget::item { padding: 3px 6px; margin: 0px; }')
        changes.ensurePolished()
        visible_rows = min(5, len(details))
        row_height = changes.fontMetrics().height() + 8
        changes.setFixedHeight(visible_rows * row_height + 2 * changes.frameWidth() + 6)
        layout.addWidget(changes)

        row = QHBoxLayout()
        row.setSpacing(8)
        choice = {'value': None}

        def add(text, result, primary=False):
            button = self._button(text, lambda: (choice.update(value=result), dialog.accept()), primary)
            button.setAutoDefault(False)
            row.addWidget(button)
            return button
        keep = add('Only this cell', None)
        row.addStretch()
        buttons = {}
        if different:
            buttons['all'] = add(f"Overwrite all {total} linked cells", 'all')
            buttons['all'].setToolTip('Also replaces values that are already filled in.')
        if empty:
            label = f"Fill {len(empty)} empty cell{'s' * (len(empty) != 1)}"
            buttons['empty'] = add(label + (' only' if different else ''), 'empty', primary=True)
            buttons['empty'].setToolTip('Cells that already have a value are left unchanged.')
        layout.addLayout(row)
        # Enter never overwrites existing values; Esc keeps only the edited cell.
        default = buttons.get('empty', keep)
        default.setDefault(True)
        default.setFocus()
        prompter.exec_dialog(dialog, key='linked_fill')
        return choice['value']

    def _offer_linked_fill(self, row, column, before_rows=None):
        """After an edit, offer to copy the value into cells read from the same spot on the PDF."""
        import linked_cells
        if self.extraction_bundle is None or row < 0 or column < 0:
            return
        linked = self._linked_cell(row, column)
        if linked is None:
            return
        definition, value, cells = linked
        self._sync_sheet()
        bundle = self.extraction_bundle
        sheets = bundle['sheets']
        # The same record's value on a company-profile sheet is this cell, not an
        # "other" cell: keep it in step without asking.
        mirrored = linked_cells.mirrors(bundle, self.active_sheet, row + 1, column, cells)
        cells = [cell for cell in cells if cell not in mirrored
                 and str(sheets[cell[0]][cell[1]][cell[2]]).strip() != value]
        mirrored = [cell for cell in mirrored if str(sheets[cell[0]][cell[1]][cell[2]]).strip() != value]
        if not cells:
            if mirrored:
                self._write_linked(row, column, value, mirrored, before_rows)
            return
        empty = [cell for cell in cells if not str(sheets[cell[0]][cell[1]][cell[2]]).strip()]
        different = [cell for cell in cells if cell not in empty]
        page = bundle['sources'][self.active_sheet][row][column].get('page', '?')
        details = [f"{name} row {r}: {sheets[name][r][c] or '(empty)'} → {value}" for name, r, c in cells]
        choice = self._ask_linked_fill(value, page, empty, different, details)
        if choice is None:
            if mirrored:
                self._write_linked(row, column, value, mirrored, before_rows)
            return
        targets = cells if choice == 'all' else empty
        self._write_linked(row, column, value, [*mirrored, *targets], before_rows,
                           announced=len(targets))

    def _write_linked(self, row, column, value, targets, before_rows, announced=None):
        """Write the edit and its linked cells as one undo step, on every sheet."""
        import linked_cells
        bundle = self.extraction_bundle
        sheets = bundle['sheets']
        # One undo step covers the typed edit and every linked cell, on every sheet.
        snapshot = deepcopy(bundle)
        if before_rows is not None:
            snapshot['sheets'][self.active_sheet] = [r[:] for r in before_rows]
        anchor = (self.active_sheet, row + 1, column)
        for name, r, c in [anchor, *targets]:
            sheets[name][r][c] = value
            origins = bundle['sources'][name]
            origins[r - 1][c] = linked_cells.annotate(origins[r - 1][c], value, anchor)
        entry = {'rows': [r[:] for r in (before_rows or self.rows)], 'bundle': snapshot}
        top = self.undo_stack[-1] if self.undo_stack else None
        if before_rows is not None and top is not None and (
                top is before_rows or (isinstance(top, dict) and top.get('rows') is before_rows)):
            self.undo_stack[-1] = entry
        else:
            self.undo_stack.append(entry)
            self.undo_stack = self.undo_stack[-100:]
        self.redo_stack.clear()
        self._reload_active_sheet()
        self.unsaved_changes = True
        if announced is None:
            return
        other = {name for name, _, _ in targets} - {self.active_sheet}
        where = f" (including {', '.join(sorted(other))})" if other else ''
        self.statusBar().showMessage(
            f"Updated {announced} linked cell{'s' * (announced != 1)}{where}. Undo reverts it with your edit.", 8000)

    def _table_edited(self, item=None):
        if self._loading_table or not self.rows:
            return
        if item is not None:
            r, c = item.row(), item.column()
            if 0 <= r < len(self.rows) - 1 and 0 <= c < len(self.rows[r + 1]) \
                    and item.text() == self.rows[r + 1][c]:
                # Colours, formulas or sources set while drawing the sheet, not an edit:
                # no undo step (each would copy the whole sheet) and no recalculation.
                return
        self._push_undo(self.rows)  # each committed cell edit is one undo step
        entry = self.undo_stack[-1] if self.undo_stack else None
        before_rows = entry.get('rows') if isinstance(entry, dict) else entry
        changed = []
        headers = [self.table.horizontalHeaderItem(i).text() for i in range(self.table.columnCount())]
        body = []
        for row in range(self.table.rowCount()):
            body.append([
                self.table.item(row, col).text() if self.table.item(row, col) else ""
                for col in range(self.table.columnCount())
            ])
        self.table.blockSignals(True)
        for r, row in enumerate(body):
            for c, value in enumerate(row):
                if r + 1 >= len(self.rows) or c >= len(self.rows[r + 1]) or value != self.rows[r + 1][c]:
                    changed.append((r, c))
                    item = self.table.item(r, c)
                    if item:
                        # A typed value for a printed field still comes from the same spot
                        # on the PDF. Keep its evidence so it can update linked cells.
                        if self._source_after_edit(item.data(Qt.ItemDataRole.UserRole), c) is None:
                            item.setData(Qt.ItemDataRole.UserRole, None)
                        from review_widgets import UNCERTAINTY_ROLE
                        item.setData(UNCERTAINTY_ROLE, None)
                        item.setToolTip('')
                        item.setData(Qt.ItemDataRole.BackgroundRole, None)
                        item.setData(Qt.ItemDataRole.ForegroundRole, None)
                        item.setData(FORMULA_ROLE, None)
                        marks = []
                        if self.extraction_bundle is not None:
                            self.extraction_bundle.get('sheet_formulas', {}).get(
                                self.active_sheet, {}).pop(f'{r},{c}', None)
                            marks = self.extraction_bundle.get('sheet_rechecks', {}).get(
                                self.active_sheet, [])
                            # A person's value: no longer what automation wrote.
                            written = self.extraction_bundle.get('sheet_provenance', {}).get(
                                self.active_sheet, [])
                            if r < len(written) and c < len(written[r]):
                                written[r][c] = None
                        marked = r < len(marks) and c < len(marks[r]) and marks[r][c]
                        if marked and self.settings.value('clear_recheck_on_edit', True, type=bool):
                            marks[r][c] = marked = False
                            self.recheck_cell.blockSignals(True)
                            self.recheck_cell.setChecked(False)
                            self.recheck_cell.blockSignals(False)
                        if marked:
                            item.setBackground(QColor(f'#{RECHECK_FILL}'))
                            item.setForeground(QColor('#7C2D12'))
                        else:
                            self._restore_cell_colors(item, r)
        self.table.blockSignals(False)
        self.rows = [headers, *body]
        self._promote_spacers({r for r, _ in changed})
        self._recalculate_formulas()
        self._update_linked_fill()
        self.unsaved_changes = True
        self.sheet.update_stats()
        if len(changed) == 1 and self.extraction_bundle is not None:
            # Ask after the editor has closed, not from inside the commit.
            from PyQt6 import sip
            QTimer.singleShot(0, lambda cell=changed[0], before=before_rows:
                              None if sip.isdeleted(self) else self._offer_linked_fill(*cell, before_rows=before))

    def auto_clean(self):
        if not self._require_data():
            return
        result = self.assistant.execute("auto clean everything", self.rows)
        self.set_rows(result.rows)
        self.unsaved_changes = self.unsaved_changes or result.changed
        self.statusBar().showMessage(result.message, 8000)

    def _selected_cell_sources(self):
        """Selected data cells that know where they came from on the PDF."""
        cells = {(i.row(), i.column()) for i in self.table.selectedIndexes()}
        if not cells and self.table.currentRow() >= 0 and self.table.currentColumn() >= 0:
            cells = {(self.table.currentRow(), self.table.currentColumn())}
        sources = {}
        for row, column in sorted(cells):
            item = self.table.item(row, column)
            source = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(source, dict) and source.get('bbox') and source.get('page'):
                sources[row, column] = source
        return cells, sources

    def run_tesseract_on_selected(self):
        """Re-OCR the selected cells' source regions; apply only what the user accepts."""
        self._run_reader_on_selected('Tesseract')

    def run_florence_on_selected(self):
        """Re-read the selected cells with Florence-2; apply only what the user accepts."""
        if not self._florence_enabled():
            return
        problem = self._florence_problem()
        if problem:
            answer = prompter.question(
                self, 'Run Florence on Selected',
                f'Florence-2 is not ready.\n\n{problem}\n\nOpen Dependencies and Python runtime now?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes, key='open_dependencies')
            if answer == QMessageBox.StandardButton.Yes:
                self.manage_dependencies()
            return
        self._run_reader_on_selected('Florence-2', self._florence_model_dir())

    def _run_reader_on_selected(self, reader, florence_model_dir=None):
        title = f'Run {reader.split("-")[0]} on Selected'
        if not self._require_data():
            return
        path = self.source_pdf_path or self.current_pdf_path
        if not path:
            prompter.information(self, title, 'This table has no source PDF to read from.')
            return
        if getattr(self, '_reocr_worker', None) is not None:
            self.statusBar().showMessage('Cells are already being re-read.', 5000)
            return
        cells, sources = self._selected_cell_sources()
        if not sources:
            prompter.information(
                self, title,
                'None of the selected cells has a recorded location on the PDF. '
                'Draw an area in Source checks to re-read it instead.')
            return
        limit = 20 if florence_model_dir else 200
        if len(sources) > limit:
            prompter.information(self, title, f'Select at most {limit} cells at a time.')
            return
        baseline = [row[:] for row in self.rows]
        sheet = self.active_sheet
        skipped = len(cells) - len(sources)
        worker = _ReocrWorker(path, sources, florence_model_dir)
        self._reocr_worker = worker
        self._workers.add(worker)
        self.reocr_button.setEnabled(False)
        self.florence_cells_button.setEnabled(False)
        self._set_busy(f'Re-reading {len(sources)} cell(s) with {reader}…', True)

        def finished(readings):
            self._reocr_done(readings, baseline, sheet, skipped, reader=reader)

        def failed(message):
            self._reocr_done(None, baseline, sheet, skipped, error=message, reader=reader)

        worker.ready.connect(finished)
        worker.failed.connect(failed)
        worker.finished.connect(lambda: self._workers.discard(worker))
        worker.start()

    def _reocr_done(self, readings, baseline, sheet, skipped, error=None, reader='Tesseract'):
        self._reocr_worker = None
        self.reocr_button.setEnabled(True)
        self.florence_cells_button.setEnabled(True)
        self._set_busy('', False)
        if error is not None:
            self._show_operation_error('Could not re-read cells', error)
            return
        if self.rows != baseline or self.active_sheet != sheet:
            prompter.warning(self, f'Run {reader.split("-")[0]} on Selected',
                                f'The table changed while {reader} was reading, so nothing was applied. '
                                'Run it again on the current selection.')
            return
        header = self.rows[0] if self.rows else []
        changes = [(row, column, self.rows[row + 1][column], text)
                   for (row, column), text in sorted(readings.items())
                   if row + 1 < len(self.rows) and column < len(self.rows[row + 1])
                   and text and text != self.rows[row + 1][column]]
        same = len(readings) - len(changes)
        if not changes:
            note = f' {skipped} selected cell(s) had no PDF location.' if skipped else ''
            self.statusBar().showMessage(
                f'{reader} agrees with all {same} re-read cell(s).{note}', 8000)
            return
        lines = [f'Row {row + 1}, {header[column] if column < len(header) else f"column {column + 1}"}: '
                 f'{old or "(blank)"} → {new}' for row, column, old, new in changes[:25]]
        if len(changes) > 25:
            lines.append(f'…and {len(changes) - 25} more')
        detail = f'{same} cell(s) unchanged.' + (f' {skipped} had no PDF location.' if skipped else '')
        caution = (' Florence-2 can drop or invent characters; check each one.'
                   if reader.startswith('Florence') else '')
        answer = prompter.question(
            self, f'Apply {reader} readings?',
            f'{reader} read {len(changes)} cell(s) differently. Compare with the PDF before applying.'
            f'{caution}\n\n' + '\n'.join(lines) + f'\n\n{detail}',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No, key='apply_rereads')
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._apply_reocr(changes)
        self.statusBar().showMessage(f'Applied {len(changes)} {reader} reading(s). Undo restores them.', 8000)

    def _apply_reocr(self, changes):
        """Change only the accepted cells; every other cell keeps its PDF link and warnings.

        Rebuilding the table from plain rows dropped each cell's source location
        (breaking the PDF highlighter) and every warning highlight, so changes go
        through the extraction bundle and the sheet is redrawn from it. An accepted
        reading is a user decision, like typing the value: its warning is cleared,
        but its PDF location is kept.
        """
        if self.extraction_bundle is None or not self.active_sheet:
            updated = [row[:] for row in self.rows]
            for row, column, _, new in changes:
                updated[row + 1][column] = new
            self.set_rows(updated)
            self.unsaved_changes = True
            return
        self._sync_sheet()
        # A bundle entry: undo restores the cells' warnings and sources, not only text.
        self.undo_stack.append({'rows': [row[:] for row in self.rows],
                                'bundle': deepcopy(self.extraction_bundle)})
        self.undo_stack = self.undo_stack[-100:]
        self.redo_stack.clear()
        sheet = self.extraction_bundle['sheets'][self.active_sheet]
        sources = self.extraction_bundle.setdefault('sources', {}).setdefault(self.active_sheet, [])
        marks = self.extraction_bundle.get('sheet_rechecks', {}).get(self.active_sheet, [])
        clear_marks = self.settings.value('clear_recheck_on_edit', True, type=bool)
        for row, column, old, new in changes:
            sheet[row + 1][column] = new
            if clear_marks and row < len(marks) and column < len(marks[row]):
                marks[row][column] = False  # accepting a reading is checking it, like typing it
            while len(sources) <= row:
                sources.append([])
            while len(sources[row]) <= column:
                sources[row].append(None)
            source = sources[row][column]
            if isinstance(source, dict):
                sources[row][column] = dict(source, text=new, issues=[], corrected_by_user=True,
                                            reocr_previous=old)
        self._reload_active_sheet()
        self.unsaved_changes = True

    def undo(self):
        self._restore(self.undo_stack, self.redo_stack, "Undo")

    def redo(self):
        self._restore(self.redo_stack, self.undo_stack, "Redo")

    def add_row(self):
        self.sheet.insert_rows(above=False)

    def delete_rows(self):
        self.sheet.delete_rows()

    def refresh_mapping(self):
        if not hasattr(self, "mapping_table") or not self.rows:
            return
        mapping = self.assistant.map_fields(self.rows[0])
        self.mapping_table.setRowCount(len(self.rows[0]))
        for row, header in enumerate(self.rows[0]):
            sample = next((record[row] for record in self.rows[1:] if row < len(record) and record[row]), "")
            for column, value in enumerate((header, mapping.get(header, "General text"), sample)):
                self.mapping_table.setItem(row, column, QTableWidgetItem(value))

    def _open_review_count(self):
        if not self.extraction_bundle:
            return 0
        import guidedocr
        return sum(self.guided_review.is_open(item) for item in guidedocr.findings(self.extraction_bundle))

    def _confirm_unverified_export(self):
        count = self._open_review_count()
        if not count:
            return True
        return prompter.question(
            self, 'Export unverified data?',
            f'There are {count} unresolved source checks. Some values or totals may be unreadable, '
            'provisional, or unreconciled.\n\n'
            'Export anyway? Unreadable numeric fields remain blank; review notes and raw evidence are '
            'preserved where available. Saving a project keeps your review work without this export.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No, key='export_unverified') == QMessageBox.StandardButton.Yes

    def make_packing_list(self):
        """Make (or remake) a packing-list profile's sheet from any table of this document.

        Works for every extraction pack, generic tables and imported CSVs: the user
        confirms which column holds each bundle field. Other sheets are not changed.
        """
        if not self._require_data():
            return
        from packengine import apply_profile, reads_any_pack, remove_profile
        from packinglist_dialog import PackingListDialog
        profiles = [pack for pack in getattr(self, '_available_packs', []) if reads_any_pack(pack)]
        if not profiles:
            prompter.information(
                self, 'Make Summit packing list',
                'No packing-list profile that reads any table is installed or enabled. Install '
                'Summit Forest Products Packing List 1.4.0 or later with Content packs → '
                'Manage content packs…')
            return
        self._sync_sheet()
        if self.extraction_bundle is not None:
            bundle = deepcopy(self.extraction_bundle)
        else:
            bundle = {'version': 1, 'kind': 'generic', 'summary': 'Imported table.',
                      'sheets': {'Data': [row[:] for row in self.rows]}, 'sources': {}, 'warnings': []}
        existing = (bundle.get('profile') or {}).get('sheet')
        dialog = PackingListDialog(bundle, profiles, active=self.active_sheet or 'Data', parent=self)
        if prompter.exec_dialog(dialog, key='packing_list_dialog') != QDialog.DialogCode.Accepted:
            return
        profile, sheet, columns, header_row = dialog.selection()
        if existing and prompter.question(
                self, 'Replace packing list?',
                f'Replace the {existing} sheet? Edits made on it and on its bundle data sheet are '
                'lost; the other sheets are not changed.',
                key='replace_packing_list') != QMessageBox.StandardButton.Yes:
            return
        if existing:
            remove_profile(bundle)
        try:
            apply_profile(bundle, profile, sheet=sheet, columns=columns, header_row=header_row)
        except ValueError as error:
            prompter.warning(self, 'Packing list not made', str(error))
            return
        name = bundle['profile']['sheet']
        self._set_extraction(bundle, active=name)
        choice = self._export_table_choice
        if choice and name in choice.get('skip', []):
            # A list the user has just made is meant to be exported, even if an earlier one was not.
            self._export_table_choice = dict(choice, skip=[n for n in choice['skip'] if n != name])
        self.unsaved_changes = True
        self.navigation.setCurrentRow(self.EDIT_STEP)
        self.statusBar().showMessage(
            f'Made {name} from {sheet!r}. Check it against the PDF, then export it as Excel, PDF or CSV.',
            12000)

    def _edit_tables(self):
        """[(name, label)] as the Edit step lists the tables (its sheet selector), or the
        imported table when there is no extraction."""
        bundle = self.extraction_bundle
        if bundle is None:
            return [('Data', 'Data')] if self.rows else []
        sheets = bundle.get('sheets') or {}
        listed = {}
        for index in range(self.sheet_selector.count()):
            name = self.sheet_selector.itemData(index)
            if name in sheets and name not in listed:
                listed[name] = self.sheet_selector.itemText(index)
        for name in _ordered_sheet_names(bundle):
            listed.setdefault(name, name)
        return list(listed.items())

    def _export_plan(self):
        """[(name, label, included)] in export order: Export step → Tables to export."""
        import export_tables
        tables = self._edit_tables()
        labels = dict(tables)
        sheets = (self.extraction_bundle or {}).get('sheets') or {}
        active = self.active_sheet if self.extraction_bundle is not None else 'Data'
        plan = []
        for name, included in export_tables.plan([name for name, _ in tables], self._export_table_choice):
            rows = self.rows if name == active else sheets.get(name) or []
            count = max(len(rows) - 1, 0)
            plan.append((name, f'{labels[name]} — {count:,} row{"" if count == 1 else "s"}', included))
        return plan

    def _export_names(self):
        """The tables an export writes, in order."""
        return [name for name, _, included in self._export_plan() if included]

    def _refresh_export_tables(self):
        if hasattr(self, 'export_tables'):
            self.export_tables.set_tables(self._export_plan(), [name for name, _ in self._edit_tables()])

    def _export_tables_changed(self):
        """The user ticked, moved or reset a table on the Export step. Saved with the project."""
        import export_tables
        self._export_table_choice = export_tables.choice_from(
            self.export_tables.tables(), [name for name, _ in self._edit_tables()])

    def _export_highlights_checks(self):
        """Export step → Highlight cells marked ✓: Excel and PDF shade them (the default)."""
        return self.settings.value('export_highlight_checks', True, type=bool)

    def _export_selection(self):
        """(bundle, names): the edited document and the tables to export, in order."""
        self._sync_sheet()
        bundle = self.extraction_bundle or exporters.plain_bundle(self.rows)
        names = self._export_names()
        if not names:
            raise ValueError('No tables are ticked under Tables to export. Tick at least one table '
                             'on the Export step, then export again.')
        return bundle, names

    def write_export(self, kind, path):
        """Write export ``kind`` (an ``exporters.FORMATS`` key) of the chosen tables to ``path``."""
        bundle, names = self._export_selection()
        exporters.write(kind, bundle, names, path, highlight=self._export_highlights_checks())

    def export_data(self, kind):
        if not self._require_data():
            return
        names = self._export_names()
        if not names:
            prompter.information(self, 'No tables to export',
                                    'Tick at least one table under Tables to export, then export again.')
            return
        if not self._confirm_unverified_export():
            return
        file_filter, extension = exporters.FORMATS[kind]
        filename = exporters.default_filename(self.extraction_bundle, names, kind)
        path, _ = prompter.save_file_name(self, "Export", filename, file_filter, key='export_path')
        if not path:
            return
        if not Path(path).suffix:
            path += extension
        self._set_busy(f"Exporting {Path(path).name}…", True)
        try:
            self.write_export(kind, path)
            self.statusBar().showMessage(f"Exported {Path(path).name}")
            answer = prompter.question(self, "Export complete", "Open the exported file now?",
                                       key='open_exported_file')
            if answer == QMessageBox.StandardButton.Yes:
                open_file(path)
        except Exception as error:
            self._show_operation_error("Export failed", error)
        finally:
            self._set_busy("", False)

    def _write_csv_bundle(self, path):
        self.write_export('csv', path)

    def _write_csv(self, path):
        exporters.write_rows_csv(self.rows, path)

    def _write_excel(self, path):
        self.write_export('xlsx', path)

    def _write_pdf(self, path):
        self.write_export('pdf', path)

    def save_project(self, save_as=False):
        if not self._require_data():
            return False
        path = self.current_savefile
        if save_as or not path:
            path, _ = prompter.save_file_name(
                self, "Save project", "untitled.summitfc", "Summit projects (*.summitfc)",
                key='save_project_path'
            )
            if not path:
                return False
            if not path.casefold().endswith(".summitfc"):
                path += ".summitfc"
        self._set_busy(f"Saving {Path(path).name}…", True)
        try:
            self._sync_sheet()
            with tempfile.TemporaryDirectory(prefix="summit_save_") as temp:
                csv_path = str(Path(temp) / "data.csv")
                self._write_csv(csv_path)
                ProjectFile(
                    pdf_path=self.source_pdf_path or self.current_pdf_path,
                    csv_path=csv_path,
                    state={"guided_review": self.guided_review.export_state() if (self.source_pdf_path or self.current_pdf_path) else {},
                           "field_map": self.assistant.map_fields(self.rows[0]),
                           "extraction_bundle": self.extraction_bundle, "active_sheet": self.active_sheet,
                           "pack_id": self.pack_selector.currentData(),
                           "profile_id": self.profile_selector.currentData(),
                           "export_tables": self._export_table_choice,
                           "ai_log": self.ai_log,
                           "ai_proposals": self.ai_proposals},
                ).save(path)
            self.current_savefile = path
            self.unsaved_changes = False
            self.setWindowTitle(f"{Path(path).stem} — Summit Form Converter")
            self.statusBar().showMessage(f"Saved {Path(path).name}")
            return True
        except Exception as error:
            self._show_operation_error("Could not save project", error)
            return False
        finally:
            self._set_busy("", False)

    def open_project(self):
        path, _ = prompter.open_file_name(self, "Open project", "", "Summit projects (*.summitfc)",
                                          key='open_project')
        if path:
            self.load_project(path)

    def load_project(self, path):
        if not self._begin_import():
            return False
        self._set_busy(f"Opening {Path(path).name}…", True)
        try:
            project = ProjectFile.load(path)
            import export_tables
            self._export_table_choice = export_tables.valid_choice(project.state.get('export_tables'))
            log = project.state.get('ai_log')
            self.ai_log = [entry for entry in log if isinstance(entry, dict)] if isinstance(log, list) else []
            proposals = project.state.get('ai_proposals')
            self.ai_proposals = ([entry for entry in proposals if isinstance(entry, dict)]
                                 if isinstance(proposals, list) else [])
            self.source_pdf_path = project.pdf_path
            self.current_pdf_path = project.pdf_path
            if self.current_pdf_path:
                self._load_pdf_view(self.current_pdf_path)
            self.current_savefile = str(path)
            if not project.csv_path:
                raise ValueError("The project does not contain table data.")
            if not self.load_csv(project.csv_path, preserve_pdf=True):
                return False
            self._refresh_pack_choices(project.state.get('pack_id', 'auto'),
                                       project.state.get('profile_id'))
            self._remember_pack_choices()
            self._extraction_choice = self._current_choice() if self.current_pdf_path else None
            self._rescan_offer = None
            self._update_rescan_notice()
            review = project.state.get('guided_review', {})
            if project.state.get('extraction_bundle'):
                bundle = project.state['extraction_bundle']
                review = _realign_tally_sources(bundle, review)  # projects saved before the fix
                self._set_extraction(bundle, project.state.get('active_sheet'))
            self.guided_review.restore(review)
            self.current_savefile = str(path)
            self.unsaved_changes = False
            self.setWindowTitle(f"{Path(path).stem} — Summit Form Converter")
            self._import_snapshot = None
            self.statusBar().showMessage(f"Opened {Path(path).name}")
            return True
        except Exception as error:
            self._rollback_import()
            self._show_operation_error("Could not open project", error)
            self.statusBar().showMessage('Project import failed — previous document retained.')
            return False
        finally:
            self._set_busy("", False)

    def _require_data(self):
        if self.rows:
            return True
        prompter.information(self, "No data yet", "Import a PDF or CSV first.")
        return False

    def closeEvent(self, event: QCloseEvent):
        if self._may_replace_document('closing Summit') and self.organizer.confirm_discard():
            if self.assistant_panel is not None and self.assistant_panel.running():
                self.assistant_panel.stop()      # the run's thread holds this window
                self.assistant_panel.wait(30)
            if self.assistant_window is not None:
                self.assistant_window.hide()     # a child window does not close with this one
            event.accept()
        else:
            event.ignore()
