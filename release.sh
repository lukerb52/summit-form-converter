#!/bin/sh
# Make a GitHub release of the version in src/appinfo.py (maintainers only).
# Checks, builds what dist/ lacks, shows what it will publish, asks, then tags,
# pushes and runs "gh release create". Try --dry-run first; --help lists options.
set -eu
cd -- "$(dirname -- "$0")"
if [ -z "${PYTHON:-}" ]; then
    if [ -x .venv/bin/python ]; then PYTHON=.venv/bin/python; else PYTHON=python3; fi
fi
exec "$PYTHON" packaging/release.py "$@"
