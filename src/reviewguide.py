"""Plain-language Step 3 guidance: group repeated findings and say what to draw.

Pure functions only (no Qt), so they can be tested without a display. Nothing
here changes cells, decisions or the source PDF; it only describes them.
"""
import re

# What each extractor message means, and what to do about it, in user terms.
# Keys are matched case-insensitively as substrings of the finding message.
MESSAGE_HELP = [
    ('contains ambiguous ocr text',
     'The value has characters OCR often confuses (for example 1 and l, 0 and O, & and 8), so it may be misread.',
     'Read the value on the PDF. If the text matches, confirm it; otherwise type the correct value in the table.'),
    ('grid layout unverified',
     "Summit could not reliably read this tally's grid headings, so it flagged every value in the grid. "
     'This is one check, not many.',
     "Compare this tally's grid in the table with the PDF. If it matches, confirm it. If not, re-read the "
     'whole grid: draw a table box from the length headings down to the last size row.'),
    ('width label punctuation uncertain',
     'The width digits are visible, but OCR lost or misread the inch mark. This width is provisional.',
     'Compare Width (in) with the printed row label. To see Width OCR, enable Preferences → Show raw OCR columns. Confirm only after checking every digit.'),
    ('length label punctuation uncertain',
     'The length digits are visible, but OCR lost or misread the feet mark. This length is provisional.',
     'Compare Length (ft) with the heading on the PDF. To see Length OCR, enable Preferences → Show raw OCR columns. Do not assume a missing digit or quote.'),
    ('non-numeric row label',
     'The size label at the start of this grid row (for example 6") could not be read as a number.',
     'Find the row on the PDF. If the label is printed clearly, confirm it or type it in the table.'),
    ('unreadable column label',
     'The length heading above this column (for example 16\') could not be read, so its values have no length.',
     'Re-read the heading row: draw a box around just the column headings, choose "Header row", then re-read.'),
    ('ambiguous column alignment',
     'This number sits between two columns, so Summit cannot tell which length it belongs to.',
     'Compare its position with the headings on the PDF, then type it into the correct column in the table.'),
    ('ambiguous row alignment',
     'This number sits between two rows, so Summit cannot tell which size it belongs to.',
     'Compare its position with the row labels on the PDF, then type it into the correct row in the table.'),
    ('non-numeric ocr token',
     'OCR read something that is not a whole number (such as "3." or "s") where a count is expected.',
     'Read the digit on the PDF. Type the correct count in the table, or draw a tight box around it and re-read.'),
    ('detail grid contains uncertain tokens',
     'At least one value in this bundle\'s grid needs checking. It is a summary of the cell issues below it.',
     'Work through this bundle\'s grid issues; this summary clears once you have checked them.'),
    ('grid axes ambiguous',
     'Summit could not reliably find this bundle\'s row sizes and column lengths, so the grid may be misaligned.',
     'Re-read the whole grid: draw a table box from the length headings down to the last size row, '
     'inside the dotted border, then re-read.'),
    ('piece count reconciliation unavailable',
     'The grid counts could not be added up and compared with the printed Total Pieces.',
     'Fix the grid issues first. Summit does not invent totals; check the printed Total Pieces matches.'),
    ('missing or unreadable',
     'A required header field was not found or could not be read.',
     'Find the field on the PDF. Type it in the table, or draw a tight box around just the value and re-read.'),
    ('confidence',
     'OCR was unsure about these characters.',
     'Compare every digit with the PDF. Type the verified value, or draw a tight box around it and re-read.'),
]

# Exactly what to drag around for each drawing tool. Mode indices match TOOLS.
DRAW_STEPS = {
    1: ('Draw text area', [
        'Click the cell to fix in the table first; the result goes there.',
        'On the PDF, drag a box around one value only, e.g. just "29".',
        'Keep the box tight: no labels, colons or dotted border lines inside it.',
        'Press Re-read, check the preview, then Use this result.']),
    2: ('Draw table', [
        'Click the top-left data cell in the table; the block is written from there.',
        'On the PDF, drag from the first column heading to the last data row.',
        'Stay inside the dotted border, and leave out total rows such as P/C and B/FT.',
        'Optional: Shift+click adds a row line, Ctrl+click a column line, where the grid is unclear.',
        'Press Re-read, check the preview, then Use this result.']),
    3: ('Ignore area', [
        'Drag a box around something that is not data: a stamp, logo, signature or handwritten note.',
        'It is skipped on the next extraction (extract again from Scan options).',
        'It does not fix numbers or clear cells that were already extracted.']),
    4: ('Header row', [
        'Drag around the column headings only, e.g. the 15\' 16\' lengths row.',
        'Do not include any data rows or the dotted line below it.',
        'Re-read proposes the headings as text; it does not rename sheet columns.']),
    5: ('Totals row', [
        'Drag around one printed totals line only, e.g. the P/C row.',
        'Re-read copies the printed figures. It does not calculate or correct totals.']),
}


def message_help(message, fallback_action=None):
    lower = str(message).lower()
    for key, meaning, action in MESSAGE_HELP:
        if key in lower:
            return meaning, action
    return ('Summit flagged this value for checking.',
            fallback_action or 'Compare it with the PDF. If it is right, confirm it; otherwise type the correct value in the table.')


def draw_steps_text(mode):
    title, steps = DRAW_STEPS.get(mode, ('', []))
    if not steps:
        return ''
    return f'{title}:\n' + '\n'.join(f'{i}. {step}' for i, step in enumerate(steps, 1))


def short_message(message, limit=60):
    message = re.sub(r'\s+', ' ', str(message)).strip()
    return message if len(message) <= limit else message[:limit - 1].rstrip() + '\u2026'


def group_findings(items, open_ids=None):
    """Collapse findings into one entry per page (one bundle on per-page documents).

    Each group keeps every member, in original order, so nothing is hidden: a
    group is complete only when all of its members have been decided. Findings
    without a page (document warnings) and drawn regions are never grouped.
    """
    groups, index = [], {}
    for position, item in enumerate(items):
        if item.get('region') or not item.get('page'):
            groups.append(dict(key=('single', item['id']), members=[position], region=bool(item.get('region'))))
            continue
        key = ('page', item.get('page'))
        if key not in index:
            index[key] = len(groups)
            groups.append(dict(key=key, members=[], region=False))
        groups[index[key]]['members'].append(position)
    return groups


def group_breakdown(items, members):
    """Count each problem type in a group, most common first, e.g. '12 unreadable column label'."""
    counts = {}
    for m in members:
        item = items[m]
        if item.get('grid'):
            label = 'grid to compare'
        else:
            base = re.split(r'\s+\u2014\s+|\s+\u201c', item.get('message', ''))[0]
            label = short_message(base, 40)
        counts[label] = counts.get(label, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
