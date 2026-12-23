"""Data contract and built-in PDF renderer for the Summit packing-list profile."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re

PACKING_LIST_LAYOUT = 'summit_packing_list_v1'
# How a product group starts in the report: a title row, or an empty spacer row.
GROUP_HEADINGS = ('title', 'blank')
PRODUCT_FIELDS = ('thickness', 'material', 'grade', 'treatment')
PACKING_LIST_FIELDS = ('load_number', *PRODUCT_FIELDS, 'board_feet', 'piece_count')
BUNDLE_PROFILE_FIELDS = ('bundle_id', *PRODUCT_FIELDS, 'board_feet')
OPTIONAL_DETAIL_LABELS = {'bundle_count': 'Bundle count', 'bundle_id': 'Bundle ID', 'lengths': 'Length(s)'}
# The bundle tallies main sheet: one block a bundle, length rows across width columns.
TALLY_SHEET = 'Bundle Tallies'
TALLY_DATA_SHEET = 'Tally Data'          # where a base pack's own tally sheet moves
TALLY_WIDTHS = tuple(range(3, 18))       # the widths the printed tally shows; others are added
TALLY_TAIL = ('Pcs', 'BFT', 'M3')
TALLY_UNPLACED = 'Counts as printed'     # only when a grid's widths could not be read
# A bundle packing-list profile whose base pack is this reads any extraction whose
# rows provide the bundle fields, and generic tables, instead of one supplier's pack.
ANY_PACK = '*'
# Without these a row is not a bundle on a packing list. Grade and status may be
# absent from a source; they are then left blank, never filled in.
REQUIRED_BUNDLE_FIELDS = ('bundle_id', 'thickness', 'material', 'board_feet')
# Every field an any-pack profile can take from a source, in report order.
BUNDLE_SOURCE_FIELDS = (*BUNDLE_PROFILE_FIELDS, 'lengths', 'bundle_count')
BUNDLE_FIELD_LABELS = {'bundle_id': 'Bundle ID', 'thickness': 'Thickness', 'material': 'Species',
                       'grade': 'Grade', 'treatment': 'Status', 'board_feet': 'Board feet',
                       'lengths': 'Length(s)', 'bundle_count': 'Bundle count'}
# Column headings a generic table may use for each field. A heading matches only
# when it equals one of these once case, spaces and punctuation other than '#' are
# dropped ("Bundle #", "BUNDLE#" and "bundle #:" all read "bundle#"); nothing is
# matched by similarity. Ambiguous words such as Net, Gross, Size or Qty are left
# out on purpose: what they measure differs between suppliers.
HEADING_NAMES = {
    'bundle_id': ('Bundle', 'Bundle ID', 'Bundle #', 'Bundle No', 'Bundle Number', 'Bundle Tag',
                  'Bdl', 'Bdl #', 'Bdl No', 'Pack', 'Pack ID', 'Pack #', 'Pack No', 'Pack Number',
                  'Tag', 'Tag #', 'Tag No', 'Tag Number'),
    'thickness': ('Thickness', 'Thick', 'Thk', 'Thickness (in)'),
    'material': ('Species', 'Species (raw)', 'Material'),
    'grade': ('Grade', 'Grd'),
    'treatment': ('Status', 'Treatment', 'Drying'),
    'board_feet': ('BF', 'B/F', 'BFT', 'Board Feet', 'Board Ft', 'Bd Ft', 'Bdft', 'FBM',
                   'Net BF', 'Net BFT', 'Net Board Feet', 'Total BF', 'Total BFT', 'Total Board Feet',
                   'Footage', 'Net Footage', 'Tally BF'),
    'lengths': ('Length', 'Lengths', 'Length(s)', 'Len', 'Lgth', 'Length (ft)', 'Lengths (ft)'),
    'bundle_count': ('Bundle Count', 'Bundles', '# Bundles', 'No of Bundles'),
}
BF_TO_M3 = Decimal('0.002359737216')
MISSING = 'Not available'
_NUMBER = re.compile(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?')


def heading_key(text):
    """The comparable form of a column heading: lower case, letters, digits and '#'."""
    return re.sub(r'[^0-9a-z#]', '', str(text or '').casefold())


_HEADING_FIELDS = {heading_key(name): field for field, names in HEADING_NAMES.items() for name in names}


def reads_bundle_rows(field_ids):
    """True if rows with these field IDs can be listed as bundles on a packing list."""
    return set(REQUIRED_BUNDLE_FIELDS).issubset(field_ids)


def match_bundle_columns(headings):
    """Return ({field: column}, {field: [columns]}) for the headings that name a field.

    The second mapping lists fields that more than one column names; those stay
    unmatched, because choosing between them is the user's call, not a guess.
    """
    hits = defaultdict(list)
    for column, heading in enumerate(headings):
        field = _HEADING_FIELDS.get(heading_key(heading))
        if field:
            hits[field].append(column)
    found = {field: columns[0] for field, columns in hits.items() if len(columns) == 1}
    return found, {field: columns for field, columns in hits.items() if len(columns) > 1}


def find_heading_row(rows, limit=60):
    """Index of the first row that names every required bundle field, or None.

    A generic table often starts with title or address lines, so the column
    headings of its bundle rows may be a later row rather than the first.
    """
    for index, row in enumerate(rows[:limit]):
        found, _ = match_bundle_columns(row)
        if reads_bundle_rows(found):
            return index
    return None


def _quantity(text, *, whole=False):
    if len(text) > 24 or not _NUMBER.fullmatch(text):
        return None
    value = Decimal(text.replace(',', ''))
    return None if whole and value != value.to_integral_value() else value


def _amount(value):
    formatted = format(value, ',f')
    return formatted.rstrip('0').rstrip('.') if '.' in formatted else formatted


def _m3(board_feet, places='0.01'):
    """Board feet as cubic metres, rounded as the printed tally rounds them."""
    return format((board_feet * BF_TO_M3).quantize(Decimal(places), rounding=ROUND_HALF_UP), ',f')

def _totals(records):
    def measure(field, convert=_amount):
        numbers = [r[field] for r in records if r[field] is not None]
        if not numbers:
            return MISSING
        with localcontext() as context:
            context.prec = 2 * 24 + len(str(len(records))) + len(BF_TO_M3.as_tuple().digits)
            value = convert(sum(numbers))
        return value if len(numbers) == len(records) else f'{value}*'

    return (measure('piece_count'), measure('board_feet'),
            measure('board_feet', lambda bf: format((bf * BF_TO_M3).quantize(
                Decimal('0.001'), rounding=ROUND_HALF_UP), ',.3f')))


def packing_list_export_bundle(bundle):
    """Use an edited Summit profile when present, otherwise normalized bundle rows.

    Require bundle-level data rather than turning invoice summaries into bundles.
    Optional quantities and load identifiers stay blank when not supplied.
    """
    bundle = bundle or {}
    profile = bundle.get('profile') or {}
    if profile.get('pdf_layout') == PACKING_LIST_LAYOUT:
        return bundle
    primary = bundle.get('primary_sheet')
    columns = (bundle.get('schemas') or {}).get(primary, [])
    ids = [column['id'] for column in columns]
    table = (bundle.get('sheets') or {}).get(primary, [])
    required = {'bundle_id', 'board_feet', 'material', 'thickness'}
    if (not required.issubset(ids) or len(set(ids)) != len(ids) or len(table) < 2
            or any(len(row) != len(ids) for row in table)):
        raise ValueError('Summit packing-list export needs bundle rows with bundle ID, '
                         'material, thickness and board feet.')
    fields = (*PACKING_LIST_FIELDS, *(field for field in OPTIONAL_DETAIL_LABELS if field in ids))
    positions = {field: index for index, field in enumerate(ids)}
    rows = [[row[positions[field]] if field in positions else '' for field in fields]
            for row in table[1:]]
    sheet = 'Summit Packing List'
    return {'profile': {'sheet': sheet, 'pdf_layout': PACKING_LIST_LAYOUT},
            'schemas': {sheet: [{'id': field} for field in fields]},
            'sheets': {sheet: [list(fields), *rows]},
            'packing_list_omit_pieces': 'piece_count' not in ids}


def packing_list_loads(bundle):
    """Build load/product groups from the current profile sheet, not the raw data."""
    sheet = bundle['profile'].get('raw_sheet', bundle['profile']['sheet'])
    try:
        fields = [column['id'] for column in bundle['schemas'][sheet]]
        headings, *rows = bundle['sheets'][sheet]
    except (KeyError, ValueError) as error:
        raise ValueError('The packing-list profile sheet or its schema is missing.') from error
    if (not (set(PACKING_LIST_FIELDS).issubset(fields) or set(BUNDLE_PROFILE_FIELDS).issubset(fields))
            or len(fields) != len(headings)
            or len(set(fields)) != len(fields) or any(len(row) != len(fields) for row in rows)):
        raise ValueError('The packing-list profile sheet no longer matches its column schema.')

    loads = defaultdict(lambda: defaultdict(list))
    descriptions = {}
    for source_row, row in enumerate(rows):
        values = {field: ' '.join(str(value).split()) if value is not None else ''
                  for field, value in zip(fields, row)}
        values['_source_row'] = source_row
        if not any(values.get(field) for field in (*PACKING_LIST_FIELDS, *OPTIONAL_DETAIL_LABELS)):
            continue
        load = values.get('load_number', '')
        product = tuple(values[field] for field in PRODUCT_FIELDS)
        key = tuple(value.casefold() for value in product)
        descriptions.setdefault((load, key), ' '.join(filter(None, product)) or 'Description not available')
        values['board_feet'] = _quantity(values['board_feet'])
        values['piece_count'] = _quantity(values.get('piece_count', ''), whole=True)
        count = _quantity(values.get('bundle_count', ''), whole=True)
        values['bundle_count'] = _amount(count) if count is not None else ''
        loads[load][key].append(values)
    if not loads:
        raise ValueError('The packing-list profile sheet has no data to export.')
    return [(load, [(descriptions[load, key], records) for key, records in groups.items()])
            for load, groups in loads.items()]


def _report_blocks(groups, load_total_label, overall=None, *, include_pieces=True, count_bundles=False):
    """Yield row blocks with headings kept with at least one row of their group."""
    all_records = [r for _, records in groups for r in records]
    detail = any(r.get(f) for r in all_records for f in OPTIONAL_DETAIL_LABELS)

    def row(style, description, records, *, count='', bundle='', lengths=''):
        pieces, bf, m3 = _totals(records)
        if count_bundles and detail and style in ('subtotal', 'total'):
            counts = []
            for record in records:
                explicit = _quantity(str(record.get('bundle_count') or ''))
                if explicit is not None:
                    counts.append(explicit)
                elif record.get('bundle_id'):
                    counts.append(Decimal(1))
            count = _amount(sum(counts, Decimal(0))) if counts else MISSING
        values = (description, pieces, bf, m3)
        if detail:
            values = count, bundle, *values, lengths
        return style, values

    def heading(text):
        return 'group', ('', '', text, '', '', '', '') if detail else (text, '', '', '')

    blocks = []
    for description, records in groups:
        if detail:
            detail_rows, summary = [], []
            for r in records:
                if any(r.get(f) for f in OPTIONAL_DETAIL_LABELS):
                    detail_rows.append(row('data', description, [r], **{
                        label: (r.get(field) or ('1' if count_bundles and label == 'count' and r.get('bundle_id') else MISSING))
                        for label, field in [('count', 'bundle_count'), ('bundle', 'bundle_id'), ('lengths', 'lengths')]}))
                else:
                    summary.append(r)
            if summary:
                detail_rows.append(row('data', 'Summary only — no bundle detail', summary))
            blocks.append([heading(description), *detail_rows,
                           row('subtotal', f'{description} — Subtotal', records)])
        else:
            blocks.append([row('subtotal', f'{description} — Subtotal', records)])
    blocks.append([row('total', load_total_label, all_records)])
    if overall is not None:
        blocks.append([row('total', 'GRAND TOTAL — ALL LOADS', overall)])
    measures = ('board_feet', 'piece_count') if include_pieces else ('board_feet',)
    partial = any(r[f] is None for r in (overall if overall is not None else all_records)
                  for f in measures)
    return detail, partial, blocks


def make_edit_report_table(bundle, raw_sheet, report_sheet, profile_style, group_heading='title'):
    """Materialize the styled report as an editable main table with source references.

    ``group_heading='blank'`` puts an empty 'blank' (spacer) row above each product
    group instead of a title row; like a title, it is never part of a subtotal.
    """
    profile = dict(bundle.get('profile') or {})
    profile['sheet'] = raw_sheet
    source_bundle = dict(bundle, profile=profile)
    loads = packing_list_loads(source_bundle)
    all_records = [record for _, groups in loads for _, records in groups for record in records]
    schema = bundle['schemas'][raw_sheet]
    raw_ids = [column['id'] for column in schema]
    raw_headings = bundle['sheets'][raw_sheet][0]
    raw_sources = bundle.get('sources', {}).get(raw_sheet, [])
    omit_pieces = not any(column['id'] == 'piece_count' for column in schema)
    detail = any(record.get(field) for record in all_records for field in OPTIONAL_DETAIL_LABELS)
    # A source that never reads lengths (e.g. a tally that prints only totals) gets no
    # Length(s) column, rather than "Not available" on every bundle row.
    show_lengths = detail and 'lengths' in raw_ids
    headers = (['Count', 'Bundle #'] if detail else [])
    headers.extend(['Thickness', 'Species', 'Grade', 'Status'])
    if not omit_pieces:
        headers.append('Pieces')
    headers.extend(['BF', 'M³'])
    if show_lengths:
        headers.append('Length(s)')
    field_ids = (['count', 'bundle_id'] if detail else []) + [
        'thickness', 'material', 'grade', 'treatment']
    if not omit_pieces:
        field_ids.append('piece_count')
    field_ids.extend(['board_feet', 'cubic_metres'])
    if show_lengths:
        field_ids.append('lengths')

    def excel_column(index):
        name = ''
        while index >= 0:
            name = chr(index % 26 + 65) + name
            index = index // 26 - 1
        return name

    def references(records, source_fields):
        refs = []
        for record in records:
            source_row = record.get('_source_row')
            if source_row is None:
                continue
            for source_field in source_fields:
                if source_field not in raw_ids:
                    continue
                column_index = raw_ids.index(source_field)
                cell = f"'{raw_sheet}'!{excel_column(column_index)}{source_row + 2}"
                origin = None
                if source_row < len(raw_sources) and column_index < len(raw_sources[source_row]):
                    origin = raw_sources[source_row][column_index]
                reference = {'cell': cell}
                if isinstance(origin, dict) and origin.get('page') is not None:
                    reference['page'] = origin.get('page')
                    if origin.get('bbox'):
                        reference['bbox'] = origin['bbox']
                refs.append(reference)
        unique = []
        seen = set()
        for ref in refs:
            key = (ref['cell'], ref.get('page'), tuple(ref.get('bbox', ())))
            if key not in seen:
                seen.add(key)
                unique.append(ref)
        return unique

    rows, row_styles, row_references, row_checks = [headers], ['header'], [], []
    raw_fields_by_visible = {
        'count': ('bundle_count', 'bundle_id'), 'bundle_id': ('bundle_id',),
        'thickness': ('thickness',), 'material': ('material',), 'grade': ('grade',),
        'treatment': ('treatment',), 'piece_count': ('piece_count',),
        'board_feet': ('board_feet',), 'cubic_metres': ('board_feet',), 'lengths': ('lengths',),
    }
    # The raw value a bundle row shows as-is (Count 1 and M³ are worked out, not read).
    shown_raw_field = {'count': 'bundle_count', 'cubic_metres': None}
    # Made after review, the copy carries the user's own marks: those decide, so a
    # check they cleared is not ticked again from the scan's original flags.
    raw_marks = (bundle.get('sheet_rechecks') or {}).get(raw_sheet)

    def scan_flagged(records, field):
        """True if the scan wants the raw value this cell shows double-checked."""
        from guidedocr import scan_flags
        raw_field = shown_raw_field.get(field, field)
        if raw_field not in raw_ids:
            return False
        column_index = raw_ids.index(raw_field)
        for record in records:
            source_row = record.get('_source_row')
            if source_row is None:
                continue
            if isinstance(raw_marks, list):
                line = raw_marks[source_row] if source_row < len(raw_marks) else None
                if isinstance(line, list) and column_index < len(line) and line[column_index]:
                    return True
            elif (source_row < len(raw_sources) and column_index < len(raw_sources[source_row])
                    and scan_flags(raw_sources[source_row][column_index])):
                return True
        return False

    def append_row(kind, values, records):
        exemplar = records[0] if records else {}
        values_by_id = dict(exemplar)
        if kind == 'data' and detail:
            bundle_id = values[1] if len(values) > 1 else ''
            exemplar = next((record for record in records if record.get('bundle_id') == bundle_id), exemplar)
            values_by_id = dict(exemplar)
        if kind == 'total':
            values_by_id = {}
            status = str(values[2] if detail else values[0])
        elif kind == 'subtotal':
            status = f"{exemplar.get('treatment', '')} — Subtotal".strip(' —')
        else:
            status = exemplar.get('treatment', '')
        output = []
        for field in field_ids:
            if field == 'count':
                output.append(values[0] if kind in ('data', 'subtotal', 'total') else '')
            elif field == 'bundle_id':
                output.append(values[1] if kind == 'data' else '')
            elif field == 'thickness':
                output.append((values_by_id.get('thickness') or next(
                    (record.get('thickness') for record in records if record.get('thickness')), ''))
                    if kind == 'subtotal' else values_by_id.get('thickness', ''))
            elif field == 'material':
                output.append(values_by_id.get('material', ''))
            elif field == 'grade':
                output.append(values_by_id.get('grade', ''))
            elif field == 'treatment':
                output.append(status)
            elif field == 'piece_count':
                output.append(values[3] if detail and not omit_pieces else
                              values[-4] if detail else values[1])
            elif field == 'board_feet':
                output.append(values[-3] if detail else values[-2])
            elif field == 'cubic_metres':
                output.append(values[-2] if detail else values[-1])
            elif field == 'lengths':
                output.append(values[-1] if kind == 'data' else '')
        rows.append(output)
        row_styles.append(kind)
        data_records = ([exemplar] if kind == 'data' and detail and exemplar else records)
        ref_row = [references(data_records, raw_fields_by_visible.get(field, ()))
                   for field in field_ids]
        row_references.append(ref_row)
        row_checks.append([kind == 'data' and scan_flagged(data_records, field) for field in field_ids])

    for load_index, (load, groups) in enumerate(loads):
        load_records = [record for _, group_records in groups for record in group_records]
        if len(loads) > 1:
            output = [f'LOAD {load or MISSING}' if field == 'treatment' else '' for field in field_ids]
            rows.append(output)
            row_styles.append('group')
            row_references.append([references(load_records, raw_fields_by_visible.get(field, ()))
                                  for field in field_ids])
            row_checks.append([False] * len(field_ids))
        _, _, blocks = _report_blocks(
            groups, 'TOTAL' if len(loads) == 1 else 'LOAD TOTAL',
            all_records if len(loads) > 1 and load_index == len(loads) - 1 else None,
            include_pieces=not omit_pieces, count_bundles=True)
        for group_index, (description, records) in enumerate(groups):
            block = blocks[group_index]
            for style, values in block:
                if style == 'group' and group_heading == 'blank':
                    rows.append([''] * len(field_ids))
                    row_styles.append('blank')
                    row_references.append([[] for _ in field_ids])
                    row_checks.append([False] * len(field_ids))
                elif style == 'group':
                    append_row('group', values, records)
                elif style == 'data':
                    append_row('data', values, records)
                elif style == 'subtotal':
                    append_row('subtotal', values, records)
        for style, values in blocks[len(groups)]:
            append_row('total', values, load_records)
        if len(blocks) > len(groups) + 1:
            for style, values in blocks[len(groups) + 1]:
                append_row('total', values, all_records)

    bundle['sheets'][report_sheet] = rows
    bundle['schemas'][report_sheet] = [{'id': field, 'label': label, 'type': 'text'}
                                        for field, label in zip(field_ids, headers)]
    bundle['sources'][report_sheet] = [[next((ref for ref in refs if ref.get('page') and ref.get('bbox')), None)
                                        for refs in row_refs] for row_refs in row_references]
    bundle.setdefault('sheet_references', {})[report_sheet] = row_references
    if any(any(line) for line in row_checks):
        # Ticked like the flagged Bundle Data cells, so the main table shows what to check.
        bundle.setdefault('sheet_rechecks', {})[report_sheet] = row_checks
    bundle.setdefault('sheet_row_styles', {})[report_sheet] = row_styles[1:]
    bundle.setdefault('sheet_styles', {})[report_sheet] = dict(profile_style)
    return bundle


def write_packing_list_excel(path, bundle):
    """Write an Excel packing list using the same grouped report layout as the PDF."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    loads = packing_list_loads(bundle)
    overall = [r for _, groups in loads for _, records in groups for r in records]
    sheet_name = bundle['profile']['sheet']
    omit_pieces = bundle.get('packing_list_omit_pieces', False) or not any(
        column['id'] == 'piece_count' for column in bundle['schemas'][sheet_name])
    workbook = Workbook()
    workbook.remove(workbook.active)
    green = '17734D'
    fills = {'head': PatternFill('solid', fgColor=green),
             'group': PatternFill('solid', fgColor='E4F2E9'),
             'subtotal': PatternFill('solid', fgColor='F1F7F2'),
             'total': PatternFill('solid', fgColor=green)}
    line = Side(style='hair', color='D3E6D9')
    headers_detail = ('Count', 'Bundle #', 'Description', 'BF', 'M³', 'Length(s)')
    headers_pieces = ('Count', 'Bundle #', 'Description', 'Pieces', 'BF', 'M³', 'Length(s)')
    headers_summary = ('Description', 'BF', 'M³')
    headers_summary_pieces = ('Description', 'Pieces', 'BF', 'M³')

    for index, (load, groups) in enumerate(loads):
        detail, partial, blocks = _report_blocks(
            groups, 'TOTAL' if len(loads) == 1 else 'LOAD TOTAL',
            overall if len(loads) > 1 and index == len(loads) - 1 else None,
            include_pieces=not omit_pieces)
        if detail and omit_pieces:
            headers = headers_detail
            blocks = [[(style, values[:3] + values[4:]) for style, values in block]
                      for block in blocks]
        elif detail:
            headers = headers_pieces
        elif omit_pieces:
            headers = headers_summary
            blocks = [[(style, values[:1] + values[2:]) for style, values in block]
                      for block in blocks]
        else:
            headers = headers_summary_pieces
        sheet = workbook.create_sheet(f'Load {load or "Unknown"}'[:31])
        count = len(headers)
        sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=count)
        title = sheet.cell(1, 1, 'SUMMIT FOREST PRODUCTS')
        title.font = Font(name='Arial', size=16, bold=True, color=green)
        title.alignment = Alignment(horizontal='center')
        sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=count)
        subtitle = sheet.cell(2, 1, f'PACKING LIST | LOAD {load or "NOT AVAILABLE"}')
        subtitle.font = Font(name='Arial', size=10, color='333333')
        subtitle.alignment = Alignment(horizontal='center')
        for col, label in enumerate(headers, 1):
            cell = sheet.cell(4, col, label)
            cell.fill = fills['head']
            cell.font = Font(name='Arial', size=10, bold=True, color='FFFFFF')
            cell.alignment = Alignment(horizontal='center', vertical='center')
        row_num = 5
        summed = [col for col, label in enumerate(headers, 1) if label in ('Count', 'Pieces', 'BF', 'M³')]
        detail_rows, subtotal_rows, total_rows, since_total = [], [], [], []
        for block in blocks:
            for style, values in block:
                for col, value in enumerate(values, 1):
                    number = None
                    if col in summed and style == 'data':
                        try:
                            number = float(str(value).replace(',', '').strip())
                        except ValueError:
                            number = None
                    cell = sheet.cell(row_num, col, value if number is None else number)
                    cell.font = Font(name='Arial', size=10, bold=style != 'data',
                                     color='FFFFFF' if style == 'total' else '000000')
                    cell.alignment = Alignment(horizontal='right' if col > count - 2 else 'left',
                                              vertical='center')
                    cell.border = Border(bottom=line)
                    if style in fills:
                        cell.fill = fills[style]
                if style == 'group' and count > 1:
                    sheet.merge_cells(start_row=row_num, start_column=3,
                                      end_row=row_num, end_column=count)
                # Summary rows are Excel arithmetic over the rows they summarise, never typed numbers.
                if style == 'data':
                    detail_rows.append(row_num)
                    since_total.append(row_num)
                elif style in ('subtotal', 'total'):
                    label = ' '.join(str(value) for value in values).casefold()
                    if style == 'subtotal':
                        members = detail_rows
                    elif 'grand total' in label or 'overall' in label:
                        members = total_rows
                    else:
                        members = subtotal_rows or since_total
                    if members:
                        for col in summed:
                            letter = get_column_letter(col)
                            sheet.cell(row_num, col).value = '=SUM({})'.format(
                                ','.join(f'{letter}{member}' for member in members))
                    if style == 'subtotal':
                        subtotal_rows.append(row_num)
                    else:
                        total_rows.append(row_num)
                        subtotal_rows, since_total = [], []
                    detail_rows = []
                elif style == 'group':
                    detail_rows = []
                row_num += 1
        widths = [12, 14, 42, 12, 12, 14, 14] if len(headers) == 7 else (
            [12, 14, 48, 14, 14, 14] if len(headers) == 6 else
            [58, 14, 14] if len(headers) == 3 else [46, 14, 14, 14])
        for col, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(col)].width = width
        sheet.freeze_panes = 'A5'
        sheet.auto_filter.ref = f'A4:{get_column_letter(count)}{row_num - 1}'
        sheet.sheet_view.showGridLines = False
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = 'landscape'
        sheet.page_setup.paperSize = sheet.PAPERSIZE_LETTER
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        sheet.print_title_rows = '1:4'
        sheet.sheet_properties.pageSetUpPr.autoPageBreaks = False
        sheet.oddFooter.center.text = 'Page &P of &N'
        sheet.oddFooter.left.text = 'Summit Forest Products'
        sheet.print_area = f'A1:{get_column_letter(count)}{row_num - 1}'
        if partial:
            sheet.cell(row_num + 1, 1, '* Partial total: excludes missing or invalid values.')
            sheet.cell(row_num + 1, 1).font = Font(name='Arial', size=8, italic=True)
    workbook.save(path)


def write_packing_list_pdf(path, bundle):
    """Render a Letter report with the Summit title, green bands and repeated headers."""
    try:
        import pymupdf
    except ModuleNotFoundError:
        import fitz as pymupdf  # PyMuPDF 1.23 uses the legacy module name.

    loads = packing_list_loads(bundle)
    overall = [r for _, groups in loads for _, records in groups for r in records]
    pdf = pymupdf.open()
    pdf.set_metadata({'title': 'Summit Forest Products Packing List'})

    green = (23 / 255, 115 / 255, 77 / 255)
    fills = {'head': green, 'group': (228 / 255, 242 / 255, 233 / 255),
             'subtotal': (241 / 255, 247 / 255, 242 / 255), 'total': green}
    left, width, bottom = 37, 538, 720
    page = None
    font = pymupdf.Font('helv')
    bold_font = pymupdf.Font('hebo')

    def text(value, x, baseline, space, size, align='left', *, bold=False, color=(0, 0, 0)):
        if not value:
            return
        face = bold_font if bold else font
        length = face.text_length(value, fontsize=size)
        if length > space:
            size *= space / length
            length = space
        if align == 'center':
            x += (space - length) / 2
        elif align == 'right':
            x += space - length
        # Use the PDF standard font for reference typography. Preserve other scripts
        # with PyMuPDF's Unicode fallback instead of emitting replacement dots.
        if all(ord(c) < 256 or c in '—–‘’“”' for c in value):
            page.insert_text((x, baseline), value, fontname='hebo' if bold else 'helv',
                             fontsize=size, color=color)
        else:
            fallback = pymupdf.Font('cjk')
            length = fallback.text_length(value, fontsize=size)
            if length > space:
                size *= space / length
            writer = pymupdf.TextWriter(page.rect, color=color)
            writer.append((x, baseline), value, font=fallback, fontsize=size)
            writer.write_text(page)

    def draw_row(y, style, values, widths, numeric):
        height = 28 if style == 'head' else 25
        if style in fills:
            page.draw_rect((left, y, left + width, y + height - 1), color=None, fill=fills[style])
        else:
            page.draw_line((left, y + height - 1), (left + width, y + height - 1),
                           color=(0.827, 0.902, 0.851), width=0.5)
        color = (1, 1, 1) if style in ('head', 'total') else (0, 0, 0)
        x = left
        for index, (value, cell_width) in enumerate(zip(values, widths)):
            align = ('center' if style == 'head' else 'right') if index in numeric else 'left'
            text(value, x + 7, y + height / 2 + 3, cell_width - 14, 8.7, align,
                 bold=style != 'data', color=color)
            x += cell_width
        return y + height

    def start_page(load, width_set, numeric, headers, detail, partial, continued):
        nonlocal page
        page = pdf.new_page(width=612, height=792)
        text('SUMMIT FOREST PRODUCTS', left, 60, width, 16, 'center', bold=True)
        line = f'PACKING LIST | LOAD {load or "NOT AVAILABLE"}'
        if continued:
            line += ' (CONTINUED)'
        text(line, left, 74, width, 10, 'center')
        note = ('Bundle details shown only where supplied; Pieces is not a bundle count.' if detail else
                'Summary only — bundle counts, bundle IDs and lengths not available.')
        text(note, left, 734, width, 8, color=(0.20, 0.29, 0.25))
        if partial:
            text('* Partial total: excludes missing or invalid values.', left, 748, width, 8)
        text(str(pdf.page_count), left, 748, width, 8, 'right')
        return draw_row(92, 'head', headers, width_set, numeric)

    sheet = bundle['profile']['sheet']
    omit_pieces = bundle.get('packing_list_omit_pieces', False) or not any(
        column['id'] == 'piece_count' for column in bundle['schemas'][sheet])
    try:
        for index, (load, groups) in enumerate(loads):
            detail, partial, blocks = _report_blocks(
                groups, 'TOTAL' if len(loads) == 1 else 'LOAD TOTAL',
                overall if len(loads) > 1 and index == len(loads) - 1 else None,
                include_pieces=not omit_pieces)
            if detail and omit_pieces:
                widths = (51, 67, 244, 58, 56, 62)
                numeric = (0, 3, 4)
                headers = ('Count', 'Bundle #', 'Description', 'BF', 'M³', 'Length(s)')
                blocks = [[(style, values[:3] + values[4:]) for style, values in block]
                          for block in blocks]
            elif detail:
                widths = (51, 67, 190, 54, 58, 56, 62)
                numeric = (0, 3, 4, 5)
                headers = ('Count', 'Bundle #', 'Description', 'Pieces', 'BF', 'M³', 'Length(s)')
            elif omit_pieces:
                widths = (400, 68, 70)
                numeric = (1, 2)
                headers = ('Description', 'BF', 'M³')
                blocks = [[(style, values[:1] + values[2:]) for style, values in block]
                          for block in blocks]
            else:
                widths = (330, 68, 70, 70)
                numeric = (1, 2, 3)
                headers = ('Description', 'Pieces', 'BF', 'M³')

            def new_page(continued=False):
                return start_page(load, widths, numeric, headers, detail, partial, continued)

            y = new_page()
            for block in blocks:
                group = block[0] if block[0][0] == 'group' else None
                for i, (style, values) in enumerate(block):
                    # Keep the heading with its first row, and a subtotal with its last row.
                    reserve = 50 if (style == 'group' or
                                     (i + 1 < len(block) and block[i + 1][0] == 'subtotal')) else 25
                    if y + reserve > bottom:
                        y = new_page(continued=True)
                        if group and i:
                            y = draw_row(y, *group, widths, numeric)
                    y = draw_row(y, style, values, widths, numeric)
        pdf.save(str(path), deflate=True)
    finally:
        pdf.close()


# -- the tallies sheet ---------------------------------------------------------------------

# The labels a base pack's tally sheet prints down its first column, and the field each
# names. `supplemental_tallies` writes them; a person may edit the values, never the labels.
TALLY_LABELS = {'bundle id': 'bundle_id', 'sort code': 'sort_code', 'species': 'species',
                'thickness': 'thickness', 'grade': 'grade', 'inspector': 'inspector',
                'pieces': 'pieces', 'total bf': 'board_feet', 'review': 'review'}
_TALLY_WIDTH = re.compile(r'^(\d{1,2})(?:\s*(?:"|in|inch|inches))?$')
_TALLY_TAIL_LABELS = {'bf': 'board_feet', 'bft': 'board_feet', 'board feet': 'board_feet',
                      'pcs': 'pieces', 'pc': 'pieces', 'pieces': 'pieces', 'count': 'pieces',
                      'm3': 'cubic_metres', 'm³': 'cubic_metres'}
# Nominal widths a tally prints, in inches. A header number outside this range is OCR
# noise rather than a width: its counts are kept as printed instead of placed.
TALLY_WIDTH_RANGE = (3, 30)
# Columns a grid may print beside the widths; they describe the row, they do not count.
_TALLY_LABEL_COLUMNS = ('grade', 'grade id', 'gradeid', 'sort', 'sort code')


def _tally_key(text):
    return ' '.join(str(text or '').split()).casefold().rstrip(':')


def tally_blocks(bundle, names=()):
    """Read a base pack's tally sheets into one block a bundle.

    A block is what `supplemental_tallies` wrote and the person may have corrected:
    the bundle's labelled fields, then the printed grid (a length a row, a width a
    column). Widths come from the grid's own header; counts under a width the OCR
    could not read are kept as printed instead of being placed by guesswork.
    """
    sheets = bundle.get('sheets') or {}
    sources = bundle.get('sources') or {}
    blocks = []
    for name in names:
        rows = sheets.get(name) or []
        block = None
        grid = False
        for index, row in enumerate(rows):
            cells = [str(cell or '').strip() for cell in row]
            label = _tally_key(cells[0] if cells else '')
            rest = cells[1] if len(cells) > 1 else ''
            if label == 'bundle id':
                block = {'bundle_id': rest, 'sheet': name, 'fields': {}, 'rows': [], 'review': '',
                         'page': cells[3] if len(cells) > 3 and _tally_key(cells[2]) == 'page' else '',
                         'widths': [], 'tail': {}, 'header_row': None,
                         'at': {'bundle_id': (index, 1)}}
                blocks.append(block)
                grid = False
                continue
            if block is None:
                continue
            if not grid and label in TALLY_LABELS and label != 'bundle id':
                field = TALLY_LABELS[label]
                if field == 'review':
                    block['review'] = rest
                else:
                    block['fields'][field] = rest
                block['at'][field] = (index, 1)
                continue
            if not grid and label in ('length', 'length grade id') or (
                    not grid and label.startswith('length')):
                widths, tail = [], {}
                for column, cell in enumerate(cells[1:], 1):
                    key = _tally_key(cell)
                    match = _TALLY_WIDTH.match(key)
                    if key in _TALLY_TAIL_LABELS:
                        tail[_TALLY_TAIL_LABELS[key]] = column
                    elif key in _TALLY_LABEL_COLUMNS:
                        continue              # Grade ID and the like: not a width column
                    elif match:
                        width = int(match.group(1))
                        low, high = TALLY_WIDTH_RANGE
                        widths.append((width if low <= width <= high else None, column))
                    elif key:
                        widths.append((None, column))   # a width the scan could not read
                block.update(widths=widths, tail=tail, header_row=index)
                grid = True
                continue
            if grid and any(cells):
                block['rows'].append({'length': cells[0], 'cells': cells, 'row': index})
            elif grid and not any(cells):
                grid = False
                block = None
    return [block for block in blocks if block['rows']]


def _tally_number(text, *, whole=False):
    return _quantity(' '.join(str(text or '').split()), whole=whole)


def make_tally_table(bundle, source_sheets, sheet_name, profile_style, order=()):
    """Materialize the Summit bundle tallies as a main table, in the printed layout.

    One block a bundle: its ID, what it is, then a row a length across the width
    columns with that row's pieces, board feet and cubic metres, a Total row, and one
    grand Total at the end. Returns the sheet name, or None when the extraction reads
    no length × width detail (nothing is invented to fill a sheet). ``order`` is the
    bundle IDs of the packing list, so both sheets read in the same order; a tally of
    a bundle the list does not name keeps its place at the end.
    """
    blocks = tally_blocks(bundle, source_sheets)
    if not blocks:
        return None
    if order:
        places = {str(bundle_id): index for index, bundle_id in enumerate(order) if bundle_id}
        blocks.sort(key=lambda block: places.get(block['bundle_id'], len(places)))
    extra = sorted({width for block in blocks for width, _ in block['widths']
                    if width is not None and width not in TALLY_WIDTHS})
    widths = [*TALLY_WIDTHS, *extra]
    unplaced = any(width is None for block in blocks for width, _ in block['widths'])
    headers = ['Length', *(str(width) for width in widths), *TALLY_TAIL]
    if unplaced:
        headers.append(TALLY_UNPLACED)
    columns = len(headers)
    pcs_at = 1 + len(widths)
    bft_at, m3_at, kept_at = pcs_at + 1, pcs_at + 2, pcs_at + 3
    rows, row_styles, references, checks = [headers], [], [], []

    def excel_column(index):
        name = ''
        while index >= 0:
            name = chr(index % 26 + 65) + name
            index = index // 26 - 1
        return name

    def add(style, values, refs=None, marks=None):
        rows.append([*values, *([''] * (columns - len(values)))])
        row_styles.append(style)
        references.append((refs or []) + [[] for _ in range(columns - len(refs or []))])
        checks.append((marks or []) + [False] * (columns - len(marks or [])))

    def origin_of(block, row, column):
        """The source cell behind a tally cell: ``sources`` is indexed by body row."""
        lines = (bundle.get('sources') or {}).get(block['sheet']) or []
        line = lines[row - 1] if 0 < row <= len(lines) else []
        return line[column] if column < len(line) else None

    def reference(block, row, column):
        """Where a cell was read: the tally sheet's own cell, page and box."""
        if row is None or column is None:
            return []
        cell = {'cell': f"'{block['sheet']}'!{excel_column(column)}{row + 1}"}
        origin = origin_of(block, row, column)
        if isinstance(origin, dict) and origin.get('page') is not None:
            cell['page'] = origin['page']
            if origin.get('bbox'):
                cell['bbox'] = origin['bbox']
        return [cell]

    def field_reference(block, field):
        """Where a labelled value (the bundle's ID, species, pieces, total BF) was read.

        A combined tally sheet keeps its first bundle's label on its heading row, which
        carries no per-cell source. Every field of a block is read from that one printed
        line, so the spot comes from whichever of them the reader recorded; failing that,
        the block prints its own page, and the reference says the page without claiming a
        spot on it.
        """
        at = block['at'].get(field)
        if not at:
            return []
        refs = reference(block, *at)
        if refs and refs[0].get('page') is None:
            for other, spot in block['at'].items():
                if other == field:
                    continue
                origin = origin_of(block, *spot)
                if isinstance(origin, dict) and origin.get('page') is not None:
                    refs[0]['page'] = origin['page']
                    if origin.get('bbox'):
                        refs[0]['bbox'] = origin['bbox']
                    break
        page = _tally_number(block.get('page', ''), whole=True)
        if refs and refs[0].get('page') is None and page is not None:
            refs[0]['page'] = int(page)
        return refs

    from guidedocr import scan_flags
    total_pieces, total_feet, total_metres = Decimal(0), Decimal(0), Decimal(0)
    every_piece, every_foot = True, True
    for block in blocks:
        fields = block['fields']
        what = [('Species', fields.get('species', '')), ('Thickness', fields.get('thickness', '')),
                ('Grade', fields.get('grade', ''))]
        add('group', ['Bundle #', block['bundle_id'] or MISSING],
            [[], field_reference(block, 'bundle_id')])
        add('group', [value for pair in what for value in pair],
            [[], field_reference(block, 'species'), [], field_reference(block, 'thickness'),
             [], field_reference(block, 'grade')])
        add('group', headers)   # the grid's own heading, repeated as the printed page does
        pieces_sum, feet_sum = Decimal(0), Decimal(0)
        for line in block['rows']:
            at = line['row']
            cells = line['cells']
            values = [line['length']] + [''] * (columns - 1)
            refs = [reference(block, at, 0)] + [[] for _ in range(columns - 1)]
            marks = [False] * columns
            kept, kept_refs, counted = [], [], Decimal(0)
            whole = True
            count_refs = []
            for width, column in block['widths']:
                text = cells[column] if column < len(cells) else ''
                if not text:
                    continue
                number = _tally_number(text, whole=True)
                if number is None:
                    # Not a count (a grade, a stray mark): kept as printed, never placed.
                    whole = False
                    kept.append(f'{text}' if width is None else f'{width}": {text}')
                    kept_refs.extend(reference(block, at, column))
                    continue
                counted += number
                count_refs.extend(reference(block, at, column))
                if width is None or width not in widths:
                    kept.append(f'{text}' if width is None else f'{width}": {text}')
                    kept_refs.extend(reference(block, at, column))
                    continue
                place = 1 + widths.index(width)
                values[place] = text
                refs[place] = reference(block, at, column)
                marks[place] = scan_flags(origin_of(block, at, column))
            def printed(field, *, whole=False):
                column = block['tail'].get(field)
                text = cells[column] if column is not None and column < len(cells) else ''
                return _tally_number(text, whole=whole)

            printed_pieces = printed('pieces', whole=True)
            printed_feet = printed('board_feet')
            pieces = printed_pieces if printed_pieces is not None else (counted if whole and counted else None)
            values[pcs_at] = _amount(pieces) if pieces is not None else MISSING
            values[bft_at] = _amount(printed_feet) if printed_feet is not None else MISSING
            values[m3_at] = _m3(printed_feet) if printed_feet is not None else ''
            if unplaced:
                values[kept_at] = ', '.join(kept)
                refs[kept_at] = kept_refs
            if block['tail'].get('board_feet') is not None:
                refs[bft_at] = reference(block, at, block['tail']['board_feet'])
            if block['tail'].get('pieces') is not None and printed_pieces is not None:
                refs[pcs_at] = reference(block, at, block['tail']['pieces'])
            elif pieces is not None:
                refs[pcs_at] = count_refs          # counted here: the cells it added up
            # Cubic metres are worked out from the board feet beside them.
            refs[m3_at] = refs[bft_at] or reference(block, at, 0)
            if not refs[pcs_at]:
                refs[pcs_at] = reference(block, at, 0)
            if pieces is not None:
                pieces_sum += pieces
            else:
                every_piece = False
            if printed_feet is not None:
                feet_sum += printed_feet
            else:
                every_foot = False
            add('data', values, refs, marks)
        bundle_pieces = _tally_number(fields.get('pieces', ''), whole=True)
        bundle_feet = _tally_number(fields.get('board_feet', ''))
        pieces = bundle_pieces if bundle_pieces is not None else (pieces_sum or None)
        feet = bundle_feet if bundle_feet is not None else (feet_sum or None)
        # A block totals what the document prints for it; the reader has already said
        # whether those agree with the rows, and a block that does not reconcile is
        # ticked ✓ below rather than quietly replaced by the sum.
        metres = Decimal(_m3(feet)) if feet is not None else None
        total = ['Total', *([''] * len(widths)),
                 _amount(pieces) if pieces is not None else MISSING,
                 _amount(feet) if feet is not None else MISSING,
                 format(metres, 'f') if metres is not None else '']
        # A block the reader could not reconcile is ticked ✓ here too: a person decides.
        doubt = bool(block['review'])
        # The Total row shows what the bundle's own label line prints, so it points there.
        printed_pieces_at = field_reference(block, 'pieces')
        printed_feet_at = field_reference(block, 'board_feet')
        total_refs = [field_reference(block, 'bundle_id')] + [[] for _ in widths] + [
            printed_pieces_at, printed_feet_at, printed_feet_at]
        add('subtotal', total, total_refs, [False] * (1 + len(widths)) + [doubt, doubt, doubt])
        if pieces is not None:
            total_pieces += pieces
        if feet is not None:
            total_feet += feet
        if metres is not None:
            total_metres += metres
        add('blank', [''])
    while row_styles and row_styles[-1] == 'blank':
        rows.pop()
        row_styles.pop()
        references.pop()
        checks.pop()
    add('total', ['Total', *([''] * len(widths)),
                  f'{_amount(total_pieces)}{"" if every_piece else "*"}',
                  f'{_amount(total_feet)}{"" if every_foot else "*"}', format(total_metres, 'f')])
    bundle['sheets'][sheet_name] = rows
    bundle['schemas'] = dict(bundle.get('schemas') or {})
    bundle['schemas'][sheet_name] = [{'id': f'column_{index}', 'label': label, 'type': 'text'}
                                     for index, label in enumerate(headers)]
    bundle['sources'] = dict(bundle.get('sources') or {})
    bundle['sources'][sheet_name] = [[next((ref for ref in refs if ref.get('page') and ref.get('bbox')), None)
                                      for refs in row_refs] for row_refs in references]
    bundle.setdefault('sheet_references', {})[sheet_name] = references
    if any(any(line) for line in checks):
        bundle.setdefault('sheet_rechecks', {})[sheet_name] = checks
    bundle.setdefault('sheet_row_styles', {})[sheet_name] = row_styles
    bundle.setdefault('sheet_styles', {})[sheet_name] = dict(profile_style)
    return sheet_name
