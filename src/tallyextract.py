"""Compatibility API for the former hard-coded tally extractor.

Document rules now live in separately installable content packs. New callers
should use packengine directly; these helpers preserve earlier import paths.
"""
from packengine import lines, source, text, extract_document, extract_pages

HEADERS = ['Record ID', 'Tally ID', 'Pack ID', 'Supplier', 'Order', 'PO', 'Date',
           'Material', 'Thickness', 'Grade', 'Treatment', 'Gross', 'Net',
           'Piece count', 'Page', 'Review']
DETAIL_HEADERS = ['Record ID', 'Tally ID', 'Page', 'Grid row', 'Grid column',
                  'Row label (raw)', 'Column label (raw)', 'Value (raw)', 'Review']
RAW_HEADERS = ['Page', 'x0', 'Top', 'x1', 'Bottom', 'Text']


def parse_pages(pages):
    bundle, _ = extract_pages(pages)
    return bundle


def extract_tallies(path):
    bundle, _ = extract_document(path)
    return bundle
