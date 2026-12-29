"""Summit's tests. Importing this package puts the application modules (src/)
and the shared test helpers (this folder) on sys.path, so tests keep plain
imports such as ``import gui`` and ``from testsamples import pack_root``.

It also points the AI's two private files at a throwaway folder for the whole
run, so no test can read or write the person's own sign-in or model notes —
without this, a developer who is signed in sees tests fail that pass on a
machine that is not.

Run from the checkout root:
    python -m unittest discover -q                 # everything
    python -m unittest tests.test_export_tables    # one module
    python -m pytest tests/test_export_tables.py   # with pytest
"""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
for _path in (_TESTS, _TESTS.parent / 'src'):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

_PRIVATE = Path(tempfile.mkdtemp(prefix='summit-tests-'))
atexit.register(shutil.rmtree, _PRIVATE, True)
os.environ.setdefault('SUMMIT_AI_MODELS_FILE', str(_PRIVATE / 'ai-models.json'))
os.environ.setdefault('SUMMIT_AI_TOKENS_FILE', str(_PRIVATE / 'ai-sign-in.json'))
os.environ.setdefault('SUMMIT_CODEX_RELEASES_URL', '')  # no test asks GitHub for Codex releases
