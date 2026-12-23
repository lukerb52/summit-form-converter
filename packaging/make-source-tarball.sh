#!/bin/sh
# Build the release source tarball from a git tag or commit (default: HEAD).
#
# Only committed, allow-listed files are included: no customer PDFs, saved
# projects, local scratch, tests or virtual environments. The result is what
# the AUR PKGBUILD downloads, and what GPLv3 "corresponding source" points to.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
REF=${1:-HEAD}
OUT=${2:-$ROOT/dist}
cd "$ROOT"
PYTHON=${PYTHON:-python3}

VERSION=$(git show "$REF:src/appinfo.py" | "$PYTHON" -c 'import ast,re,sys; tree=ast.parse(sys.stdin.read()); v=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="__version__" for t in n.targets)); assert isinstance(v,str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",v), "Invalid version"; print(v)')
NAME="summit-form-converter-$VERSION"
ARCHIVE="$OUT/$NAME.tar.gz"

if [ -n "$(git status --porcelain --untracked-files=no)" ] && [ "$REF" = HEAD ]; then
    echo "warning: uncommitted changes are NOT included; the tarball is built from $REF" >&2
fi
mkdir -p "$OUT"
if [ -e "$ARCHIVE" ]; then
    echo "Refusing to overwrite $ARCHIVE" >&2
    exit 1
fi

# Allow-list: application modules (src/), metadata, licences, docs, packaging assets.
FILES=$(git ls-tree -r --name-only "$REF" | grep -E \
    '^(src/[a-z_]+\.py|build-(linux|windows)(\.cmd)?|pyproject\.toml|requirements\.txt|LICENSE|NOTICE|TRADEMARKS\.md|README\.md|INSTALL\.md|PACK_FORMAT\.md|AUTOMATION\.md|LICENSE_STATUS\.md|RELEASE_CHECKLIST\.md|packaging/[A-Za-z0-9._-]+|packaging/(windows|linux)/[A-Za-z0-9._-]+|packaging/aur/(README\.md|PKGBUILD|\.SRCINFO))$' \
    | grep -v -E '^packaging/(PKGBUILD|\.SRCINFO|build-artix-package\.sh)$')

# shellcheck disable=SC2086
git archive --format=tar --prefix="$NAME/" "$REF" $FILES | gzip -n9 > "$ARCHIVE"

"$PYTHON" packaging/release_check.py --artifact "$ARCHIVE" >/dev/null || {
    echo "release_check rejected $ARCHIVE" >&2
    rm -f "$ARCHIVE"
    exit 1
}
sha256sum "$ARCHIVE"
