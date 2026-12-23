"""The Export step's file writers, shared by the window, the CLI and automation tools.

Every writer is a function of the document and the tables to write,
``(bundle, names, path)``: ``bundle`` is the edited document (sheets, roles,
styles, row types, formulas, ✓ marks and sources) and ``names`` the tables in
export order. ``MainWindow._export_selection()`` returns exactly that pair, so
a file written here is the file the Export step writes.
"""
from __future__ import annotations

import csv
import html
import io
import json
from pathlib import Path
import zipfile

RECHECK_FILL = 'FDE68A'
# Bundle key: the scan's flags were turned into ✓ marks (see gui._mark_scan_checks).
SCAN_CHECKS_MARKED = 'scan_checks_marked'
# Bundle key of a table with no extraction behind it (an imported CSV, or rows typed
# into an empty window): its JSON export is a list of records, not a bundle.
PLAIN_TABLE = 'plain_table'

# Export kind → (file dialog filter, extension). ``csv`` is a zip of one CSV per table.
FORMATS = {
    'csv': ('CSV bundle (*.zip)', '.zip'),
    'json': ('JSON files (*.json)', '.json'),
    'xlsx': ('Excel workbooks (*.xlsx)', '.xlsx'),
    'pdf': ('PDF reports (*.pdf)', '.pdf'),
}


def plain_bundle(rows):
    """The bundle of a table with no extraction behind it."""
    return {'sheets': {'Data': rows}, PLAIN_TABLE: True}


def default_filename(bundle, names, kind):
    """The name the Export step suggests: the packing list's sheet name when it is
    exported, otherwise ``summit_export``."""
    main_sheet = ((bundle or {}).get('profile') or {}).get('sheet')
    stem = ''.join(char if char.isalnum() or char in '-_' else '_' for char in main_sheet).strip('_') \
        if main_sheet in names else 'summit_export'
    return f'{stem}{FORMATS[kind][1]}'


def cell_needs_recheck(bundle, sheet_name, row, column):
    """True if body cell (row, column) is marked ✓ to double-check (yellow in exports)."""
    marks = bundle.get('sheet_rechecks', {}).get(sheet_name, [])
    if row < len(marks) and column < len(marks[row]) and marks[row][column]:
        return True
    if bundle.get(SCAN_CHECKS_MARKED):
        return False  # the scan's flags are marks now, so an unticked cell stays clear
    from guidedocr import scan_flags
    sources = bundle.get('sources', {}).get(sheet_name, [])
    return (row < len(sources) and column < len(sources[row])
            and bool(scan_flags(sources[row][column])))


def write(kind, bundle, names, path, *, highlight=True):
    """Write one export ``kind`` (a key of FORMATS) to ``path``."""
    if kind == 'csv':
        write_csv_bundle(bundle, names, path)
    elif kind == 'json':
        write_json(bundle, names, path)
    elif kind == 'xlsx':
        write_excel(bundle, names, path, highlight=highlight)
    elif kind == 'pdf':
        write_pdf(bundle, names, path, highlight=highlight)
    else:
        raise ValueError(f'Unknown export format {kind!r}; use one of {", ".join(FORMATS)}.')


def write_rows_csv(rows, path):
    """One table as a CSV file (UTF-8 with BOM, so Excel reads accents)."""
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        csv.writer(handle).writerows(rows)


def write_csv_bundle(bundle, names, path):
    """A zip of one CSV per table, in export order, with a manifest of roles and styles."""
    import export_tables
    roles = bundle.get('sheet_roles', {})
    chosen = export_tables.subset(bundle, names)
    manifest = {'sheets': [], 'sheet_styles': chosen.get('sheet_styles', {}),
                'sheet_row_styles': chosen.get('sheet_row_styles', {})}
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for index, name in enumerate(names, 1):
            safe = ''.join(char if char.isalnum() or char in '-_ ' else '_' for char in name).strip()
            entry = f'{index:02d}_{safe or "Sheet"}.csv'
            output = io.StringIO(newline='')
            csv.writer(output).writerows(bundle['sheets'][name])
            archive.writestr(entry, '\ufeff' + output.getvalue())
            manifest['sheets'].append({
                'file': entry,
                'name': name,
                'role': roles.get(name, 'main' if name == bundle.get('primary_sheet') else 'extra'),
            })
        archive.writestr('summit-export.json', json.dumps(manifest, indent=2, ensure_ascii=False))


def write_json(bundle, names, path):
    """The chosen tables with their per-sheet data, or plain records for a plain table."""
    import export_tables
    if bundle.get(PLAIN_TABLE):
        rows = bundle['sheets']['Data']
        records = [dict(zip(rows[0], row)) for row in rows[1:]]
    else:
        records = export_tables.subset(bundle, names)
    Path(path).write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")


def write_excel(bundle, names, path, *, highlight=True):
    """A workbook with one styled sheet per table; ``highlight`` shades ✓ cells."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    import subtotals as subtotal_tools

    roles = bundle.get('sheet_roles', {})
    styles = bundle.get('sheet_styles', {})
    workbook = Workbook()
    workbook.remove(workbook.active)
    used_names = set()
    for name in names:
        base = name[:31] or 'Sheet'
        sheet_name, suffix = base, 2
        while sheet_name.casefold() in used_names:
            ending = f' ({suffix})'
            sheet_name = base[:31 - len(ending)] + ending
            suffix += 1
        used_names.add(sheet_name.casefold())
        sheet = workbook.create_sheet(sheet_name)
        rows = bundle['sheets'][name]
        if not rows:
            continue
        style = styles.get(name, {})
        accent = style.get('accent', '1F4E78')
        title = style.get('title', '')
        subtitle = style.get('subtitle', '')
        header_row = 4 if title or subtitle else 1
        row_styles = bundle.get('sheet_row_styles', {}).get(name, [])
        subtotal_settings = bundle.get('sheet_subtotals', {}).get(name, {})
        summed = set(subtotal_tools.summary_columns(rows, row_styles, subtotal_settings.get('columns', [])))
        width = max((len(row) for row in rows), default=1)
        if title:
            sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=width)
            heading = sheet.cell(1, 1, title)
            heading.font = Font(name='Arial', size=16, bold=True, color=accent)
            heading.alignment = Alignment(horizontal='center')
        if subtitle:
            sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=width)
            subheading = sheet.cell(2, 1, subtitle)
            subheading.font = Font(name='Arial', size=10, color='475569')
            subheading.alignment = Alignment(horizontal='center')
        for row_offset, row in enumerate(rows):
            for column, value in enumerate(row, 1):
                cell = sheet.cell(header_row + row_offset, column)
                if row_offset and row_offset - 1 < len(row_styles) and row_styles[row_offset - 1] == 'data':
                    if column - 1 in summed:
                        try:
                            number = str(value).replace(',', '').strip()
                            cell.value = float(number) if number else ''
                        except (TypeError, ValueError):
                            cell.value = str(value) if value is not None else ''
                    else:
                        cell.value = str(value) if value is not None else ''
                else:
                    cell.value = str(value) if value is not None else ''
        numeric_columns = sorted(column + 1 for column in summed)
        excel_function = subtotal_tools.FUNCTIONS.get(subtotal_settings.get('function', 'Sum'), 'SUM')
        subtotal_excel_rows = []
        load_total_rows = []
        detail_rows = []
        grand_rows = []
        total_detail_rows = []
        for row_offset, kind in enumerate(row_styles):
            excel_row = header_row + row_offset + 1
            if kind == 'data':
                detail_rows.append(excel_row)
                grand_rows.append(excel_row)
                total_detail_rows.append(excel_row)
            elif kind in ('group', 'blank'):
                detail_rows = []
            elif kind in ('subtotal', 'grandtotal'):
                members = detail_rows if kind == 'subtotal' else grand_rows
                if members:
                    for column in numeric_columns:
                        letter = get_column_letter(column)
                        refs = ','.join(f'{letter}{data_row}' for data_row in members)
                        sheet.cell(excel_row, column, f'={excel_function}({refs})')
                if kind == 'subtotal':
                    subtotal_excel_rows.append(excel_row)
                else:
                    grand_rows, subtotal_excel_rows = [], []
                detail_rows = []
            elif kind == 'total':
                label = ' '.join(str(value) for value in rows[row_offset + 1]).casefold()
                source_rows = load_total_rows if 'grand total' in label else (
                    subtotal_excel_rows or total_detail_rows)
                for column in numeric_columns:
                    letter = get_column_letter(column)
                    refs = ','.join(f'{letter}{source_row}' for source_row in source_rows)
                    if refs:
                        sheet.cell(excel_row, column, f'=SUM({refs})')
                load_total_rows.append(excel_row)
                subtotal_excel_rows = []
                total_detail_rows = []
        # Formulas from the Edit table (generated summary formulas and fx entries) win.
        for key, formula in bundle.get('sheet_formulas', {}).get(name, {}).items():
            r, c = (int(part) for part in key.split(','))
            if r + 1 < len(rows) and c < len(rows[r + 1]):
                sheet.cell(header_row + r + 1, c + 1, formula)
        for cell in sheet[header_row]:
            cell.fill = PatternFill('solid', fgColor=style.get('header_fill', accent))
            cell.font = Font(bold=True, color=style.get('header_text', 'FFFFFF'))
            cell.alignment = Alignment(vertical='center', wrap_text=True)
        border_color = style.get('border', 'D3E6D9')
        row_fill = style.get('row_fill', 'FFFFFF')
        alternate_fill = style.get('group_fill', 'F8FAFC')
        side = Side(style='thin', color=border_color)
        row_styles = bundle.get('sheet_row_styles', {}).get(name, [])
        for row_index in range(header_row + 1, sheet.max_row + 1):
            row_style_index = row_index - header_row - 1
            kind = row_styles[row_style_index] if row_style_index < len(row_styles) else 'data'
            if kind == 'group':
                fill = style.get('group_fill', 'E4F2E9')
            elif kind in ('subtotal', 'grandtotal'):
                fill = style.get('group_fill', 'E4F2E9')
            elif kind == 'total':
                fill = accent
            elif kind == 'blank':
                fill = row_fill  # a spacer: no band, no rule
            else:
                fill = row_fill if row_index % 2 == 0 else alternate_fill
            for column, cell in enumerate(sheet[row_index], 1):
                flagged = highlight and cell_needs_recheck(bundle, name, row_index - header_row - 1, column - 1)
                cell.fill = PatternFill('solid', fgColor=RECHECK_FILL if flagged else fill)
                if kind != 'blank':
                    cell.border = Border(bottom=side)
                if flagged:
                    cell.font = Font(color='7C2D12', bold=kind in ('group', 'subtotal', 'grandtotal', 'total'))
                elif kind in ('group', 'subtotal', 'grandtotal', 'total'):
                    cell.font = Font(bold=True, color='FFFFFF' if kind == 'total' else '1F2937')
        sheet.freeze_panes = f'A{header_row + 1}'
        sheet.auto_filter.ref = f'A{header_row}:{get_column_letter(len(rows[0]))}{header_row + len(rows) - 1}'
        role = roles.get(name, 'main' if name == bundle.get('primary_sheet') else 'extra')
        sheet.sheet_properties.tabColor = accent if role == 'main' else '94A3B8'
        for column in range(1, len(rows[0]) + 1):
            values = [str(row[column - 1]) if column <= len(row) else '' for row in rows[:200]]
            if column == 3 and style.get('title'):
                values.append(style.get('title'))
            sheet.column_dimensions[get_column_letter(column)].width = min(
                42, max(10, max((len(value) for value in values), default=10) + 2))
    workbook.save(path)


def report_html(bundle, names, *, highlight=True):
    """The PDF report as HTML: one titled section per table; ``highlight`` shades ✓ cells."""
    roles = bundle.get('sheet_roles', {})
    styles = bundle.get('sheet_styles', {})
    sections = []
    for name in names:
        rows = bundle['sheets'][name]
        if not rows:
            continue
        style = styles.get(name, {})

        def color(key, default):
            candidate = style.get(key, default)
            if (isinstance(candidate, str) and len(candidate) == 6 and
                    all(char in '0123456789abcdefABCDEF' for char in candidate)):
                return candidate
            return default

        accent = color('accent', '1F4E78')
        header = color('header_fill', accent)
        header_text = color('header_text', 'FFFFFF')
        border = color('border', 'CBD5E1')
        th = ''.join(f'<th style="background:#{header};color:#{header_text}">{html.escape(str(value))}</th>'
                     for value in rows[0])
        # A tally grid is mostly one- and two-digit counts: give those columns a narrow
        # share and the labels the rest, so 20 columns still fit the printed page.
        width = max((len(row) for row in rows), default=1)
        narrow = [index for index, label in enumerate(rows[0])
                  if str(label).strip().isdigit() and len(str(label).strip()) <= 2]
        colgroup = ''
        if narrow and width > 8:
            share = min(4.0, 70.0 / len(narrow))
            rest = (100.0 - share * len(narrow)) / max(1, width - len(narrow))
            colgroup = '<colgroup>' + ''.join(
                f'<col style="width:{share if index in narrow else rest:.2f}%">'
                for index in range(width)) + '</colgroup>'
        dense = ' class="dense"' if width > 12 else ''
        row_styles = bundle.get('sheet_row_styles', {}).get(name, [])
        body_parts = []
        for row_index, row in enumerate(rows[1:]):
            kind = row_styles[row_index] if row_index < len(row_styles) else 'data'
            if kind in ('group', 'subtotal', 'grandtotal'):
                fill, bold, text_color = color('group_fill', 'E4F2E9'), '700', '1F2937'
            elif kind == 'total':
                fill, bold, text_color = accent, '700', 'FFFFFF'
            else:
                fill, bold, text_color = color('row_fill', 'FFFFFF'), '400', '1F2937'
            cells = []
            for col, value in enumerate(row):
                flagged = highlight and cell_needs_recheck(bundle, name, row_index, col)
                cells.append(
                    f'<td style="border-color:#{border};color:{"#7C2D12" if flagged else "#" + text_color};'
                    f'background:{"#" + RECHECK_FILL if flagged else "transparent"};'
                    f'font-weight:{bold}">{html.escape(str(value))}</td>')
            body_parts.append(f'<tr style="background:#{fill}">{"".join(cells)}</tr>')
        body = ''.join(body_parts)
        role = roles.get(name, 'main' if name == bundle.get('primary_sheet') else 'extra')
        page_break = 'page-break-before:always;' if sections else ''
        title = style.get('title') or name
        subtitle = style.get('subtitle') or f'{role.upper()} DATA'
        sections.append(
            f'<section style="{page_break}"><h1 style="color:#{accent}">{html.escape(title)}</h1>'
            f'<p>{html.escape(subtitle)} · {html.escape(name)}</p>'
            f'<table{dense}>{colgroup}<thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></section>'
        )
    titled = any(styles.get(name, {}).get('title') for name in names)
    report_heading = '' if titled else '<h1>Summit Data Report</h1>'
    return (
        '<style>body{font-family:Arial;color:#1f2937;font-size:9pt}'
        'h1{font-size:16pt;margin:0 0 4pt}p{font-size:8pt;color:#64748b}'
        'table{border-collapse:collapse;width:100%;table-layout:fixed}'
        'th,td{border:1px solid #CBD5E1;padding:4px;text-align:left;word-wrap:break-word}'
        'table.dense{font-size:6pt}table.dense th,table.dense td{padding:1px}'
        '</style>' + report_heading + ''.join(sections)
    )


def print_html(markup, path):
    """Print report HTML to an A4 PDF with Qt's text engine (needs a QGuiApplication)."""
    from PyQt6.QtGui import QPageSize, QPdfWriter, QTextDocument
    document = QTextDocument()
    document.setHtml(markup)
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setResolution(144)
    document.print(writer)


def write_pdf(bundle, names, path, *, highlight=True):
    """A PDF report of the tables; ``highlight`` shades ✓ cells."""
    print_html(report_html(bundle, names, highlight=highlight), path)
