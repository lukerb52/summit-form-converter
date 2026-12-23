"""Shared locations of local, private sample documents used by integration tests.

Samples are optional: tests skip clearly when they are absent, and release
artifacts must never include them (see packaging/release_check.py).
"""
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]  # this checkout (tests/ is inside it)
WORKSPACE = ROOT.parent                      # the folder holding the pack checkout too


def goodfellow_pdf_bytes():
    """Return the Goodfellow OCR sample from either known local location, or None."""
    loose = ROOT / 'project_tmp' / 'input' / 'goodfellow_ocr.pdf'
    if loose.is_file():
        return loose.read_bytes()
    archive = ROOT / 'lol.summitfc'
    if archive.is_file():
        with zipfile.ZipFile(archive) as project:
            return project.read('input/goodfellow_ocr.pdf')
    return None


def pack_root():
    """The sibling content-pack checkout, with either directory spelling."""
    for name in ('sfp_content_packs', 'sfp-content-packs'):
        root = WORKSPACE / name / 'packs'
        if root.is_dir():
            return root
    return None


def reference_pdf(kind, name, role='input'):
    """A real document from the pack checkout's `reference_pdfs/<role>/<kind>/`, or None.

    `role` is `input` (what suppliers send) or `goal` (what Summit makes from it);
    `kind` is the document type, e.g. `packing_list` or `invoice`.
    """
    root = pack_root()
    path = root.parent / 'reference_pdfs' / role / kind / name if root else None
    return path if path and path.is_file() else None
