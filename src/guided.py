"""Guided conversion: "make this PDF come out like that one", with the window following.

The person names a PDF to convert and an example of the result they want (a PDF, a
workbook or a CSV made earlier, perhaps by hand). The assistant works through Summit's
own steps in order (Import, Organize PDF, Scan options, Edit, Export) and the window
goes to each step as the assistant reaches it, so the person sees every choice being
made. With pauses on, it stops before leaving each step until they press Continue.

This module is the part without a window: the steps, which step a tool works in, and
the task the model is given. ``llm_panel`` draws it and ``automation_tools.view_example``
shows the model the example.
"""
from __future__ import annotations

from pathlib import Path

# MainWindow's step indexes, in the order a person works.
IMPORT, ORGANIZE, SCAN, EDIT, EXPORT = range(5)
STAGES = ('Import', 'Organize', 'Scan', 'Edit', 'Export')
STAGE_TITLES = ('Import', 'Organize PDF', 'Scan options', 'Edit', 'Export')
STAGE_WORK = ('open the PDF and compare its pages with the example',
              'arrange the pages the extraction reads',
              'choose the pack and its options, and extract the tables',
              'shape and check the tables to match the example',
              'choose the tables and write the file')
# Files an example may be: what the result should look like.
EXAMPLE_SUFFIXES = frozenset({'.pdf', '.xlsx', '.xlsm', '.csv'})

# The step each tool works in. A tool not named here (looking at pages or the example,
# the plan, undo, waiting) leaves the window where it is.
STAGE_OF_TOOL = {
    'open_document': IMPORT,
    'arrange_pages': ORGANIZE,
    'list_packs': SCAN, 'extract': SCAN,
    'read_sheet': EDIT, 'find_cells': EDIT, 'list_checks': EDIT, 'cell_evidence': EDIT,
    'reread_cells': EDIT, 'edit_cells': EDIT, 'edit_rows': EDIT, 'edit_columns': EDIT,
    'subtotals': EDIT, 'make_packing_list': EDIT,
    'choose_export_tables': EXPORT, 'export': EXPORT, 'save_project': EXPORT,
}


def stage_of(tool):
    """The step ``tool`` works in, or None when it does not move the window."""
    return STAGE_OF_TOOL.get(tool)


def example_problem(source, example):
    """Why these two files cannot start a guided conversion, or '' when they can."""
    source = Path(source).expanduser() if source else None
    example = Path(example).expanduser() if example else None
    if source is None or not str(source).strip():
        return 'Choose the PDF to convert.'
    if source.suffix.casefold() != '.pdf':
        return f'{source.name} is not a PDF.'
    if not source.is_file():
        return f'{source} does not exist.'
    if example is None or not str(example).strip():
        return 'Choose an example of the result you want.'
    if example.suffix.casefold() not in EXAMPLE_SUFFIXES:
        return f'{example.name} is not a PDF, an Excel workbook or a CSV.'
    if not example.is_file():
        return f'{example} does not exist.'
    if source.resolve() == example.resolve():
        return 'The example is the PDF to convert: choose the finished result you want instead.'
    return ''


def _format(example):
    suffix = Path(example).suffix.casefold()
    if suffix == '.pdf':
        return 'a PDF: export pdf, or packing_list_pdf if the example is a Summit packing list'
    if suffix == '.csv':
        return 'a CSV: export csv'
    return 'an Excel workbook: export xlsx, or packing_list_xlsx if the example is a Summit packing list'


def task(source, example, notes=''):
    """What the model is asked to do in a guided conversion."""
    source, example = Path(source), Path(example)
    lines = [
        f'Guided conversion. Convert {source} so that the result looks like the example '
        f'{example.name} (view_example shows it). The person is watching: Summit shows each step '
        'in its window as you reach it.',
        'Work through Summit\'s steps in order, as a person would:',
        '1. Import: open_document the PDF. Look at its pages (view_pages) and at every page of the '
        'example (view_example).',
        '2. Organize PDF: arrange_pages only if pages must be left out, reordered or rotated to match.',
        '3. Scan options: list_packs, then extract with the pack, profile and options that fit.',
        '4. Edit: make the tables match the example\'s layout: which tables, their columns and '
        'headings, their order, row types, subtotals and totals, and the Summit packing list when '
        'the example is one. Check doubtful values against the page.',
        f'5. Export: choose_export_tables, then export in the example\'s format ({_format(example)}).',
        'Rules for this task:',
        f'- The example shows the layout to aim for, never the values: every value comes from '
        f'{source.name}. A value the example has that this document lacks stays blank.',
        '- Start with update_plan listing these steps and keep it current. Before each step, say in '
        'one short sentence what you are about to do and why.',
        '- When you are done, say how the result still differs from the example, if it does.',
    ]
    notes = ' '.join(str(notes or '').split())
    if notes:
        lines.append(f'The person adds: {notes}')
    return '\n'.join(lines)


def shown(source, example):
    """The short line the chat shows for the person's request."""
    return f'Make {Path(source).name} look like {Path(example).name}.'
