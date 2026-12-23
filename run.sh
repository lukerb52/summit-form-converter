#!/bin/sh
# Start Summit Form Converter from a source checkout.
#
#   ./run.sh               normal start
#   ./run.sh --first-run   show the first-start choice again (system libraries or venv)
#   ./run.sh --debug       print startup/runtime decisions and Python crash traces
#   ./run.sh --help        list all options
#
# Options can be combined, e.g. ./run.sh --first-run --debug
set -eu

# Some Linux desktop profiles still export the removed Qt "gtk" style.
# Let Qt select an installed platform style instead of printing a warning.
case ${QT_STYLE_OVERRIDE-} in
    gtk|gtk2) unset QT_STYLE_OVERRIDE ;;
esac

for arg in "$@"; do
    case $arg in
        --debug)
            export SUMMIT_DEBUG=1 PYTHONFAULTHANDLER=1
            ;;
    esac
done

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -x "$ROOT/.venv/bin/python" ]; then
    PYTHON="$ROOT/.venv/bin/python"
elif [ -x "$ROOT/venv/bin/python" ]; then
    PYTHON="$ROOT/venv/bin/python"
elif command -v summit-form-converter >/dev/null 2>&1; then
    [ -n "${SUMMIT_DEBUG-}" ] && echo "[run.sh] using installed summit-form-converter" >&2
    exec summit-form-converter "$@"
else
    PYTHON=${PYTHON:-python3}
fi

[ -n "${SUMMIT_DEBUG-}" ] && echo "[run.sh] using $PYTHON" >&2
exec "$PYTHON" "$ROOT/src/main.py" "$@"
