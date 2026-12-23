# Arch package maintenance and AUR publication

## Status and boundaries

`PKGBUILD` is a candidate recipe, **not a published AUR package**. The project
currently has only a private SSH remote. `https://example.invalid/...` and
`sha256sums=('SKIP')` must be replaced before publication. Do not invent a public
GitHub repository, release URL, successful CI run, or AUR ownership. Authentication,
public hosting, AUR account setup and publishing require the owner's action.

The primary Linux distribution target is the AUR name `summit-form-converter`.
[INSTALL.md](../../INSTALL.md) distinguishes the future public install command,
a real package artifact from a successful manual CI run, and the interim
user-local source/wheel fallback. No proprietary packs are included.

## Manual Arch CI prerequisites

`.github/workflows/linux-package.yml` deliberately uses **workflow_dispatch**
and a **self-hosted** runner labelled `summit-arch-packaging` (Linux, X64). It is
not a turnkey hosted Ubuntu job. A fully automated Arch container would need
reviewed, pinned AUR recipes for every transitive dependency, including the
potentially expensive `python-pypdfium2` / `libpdfium` chain. We do not replace
that work with pip, root AUR builds, or an unreviewed helper bootstrap script.

Provision a disposable, trusted Arch x86_64 VM, register an unprivileged runner
account, and restrict workflow dispatch to trusted maintainers. Do not attach
this runner to untrusted PR jobs. Give the runner no passwordless root/sudo
access; use a separate administrator to prepare the image. Start from a fully
updated system (avoid partial upgrades). An administrator can install official
build/runtime requirements with:

```sh
sudo pacman -Syu --needed base-devel git python python-build python-installer \
  python-setuptools python-wheel xorg-server-xvfb python-pyqt6 python-pyqt6-pdf \
  python-pandas python-openpyxl python-tabulate python-jinja python-regex \
  python-pymupdf python-pdfminer python-pillow python-numpy python-opencv
```

Package availability may change. This list reflects the current recipe; also
review `depends`, `makedepends`, and `checkdepends` in `PKGBUILD` each release.
No dependency installation is performed by the workflow.

Before enabling CI, provision **`python-pdfplumber` and all unresolved transitive
dependencies** as Arch packages. Use this manual review process for each missing
AUR package, in dependency-first order:

1. Query the official repositories with `pacman -Si PACKAGE`. Use official
   packages whenever available. Inspect dependency/version requirements, not
   merely Python import names.
2. As an ordinary builder account, clone the matching package repository from
   `https://aur.archlinux.org/PACKAGE.git`. Do not run a root AUR helper.
3. Review the complete `PKGBUILD`, `.SRCINFO`, patches and install scripts, all
   source URLs and checksums, and upstream licensing. PKGBUILD is executable
   shell: review it **before** `makepkg --printsrcinfo` or any other makepkg call.
   Record `git rev-parse HEAD` for every approved recipe.
4. Recursively inspect `depends`, `makedepends` and `checkdepends`. In particular,
   pdfplumber may require `python-pypdfium2`, which can require `libpdfium`.
   Review the current recipes rather than assuming this list is exhaustive.
   Build a missing dependency only after its own dependencies are provisioned.
5. Run `makepkg --cleanbuild` as the ordinary builder. Have the administrator
   inspect and install the resulting package using `pacman -U`. Retain package
   hashes, recipe commits and review records with the image provisioning record.
   Repeat until `python-pdfplumber` can be built/installed without missing deps.

Unknown/unresolvable dependencies, unavailable sources or failed checks are
**hard failures**. Do not bypass dependency checks with `--nodeps`/`-d`, disable
checks with `--nocheck`, use `SKIP` for new dependency sources, or pip-install
into system Python. No third-party `curl | bash` installation script is needed.
Native OCR and Camelot are optional and need not be installed for this package
build; use the package's `optdepends` when provisioning those features.

## What the workflow actually checks

Run it on a trusted committed branch/tag after provisioning. Commit all release
inputs first: `packaging/make-source-tarball.sh` uses `git archive` on `HEAD`,
not uncommitted working-tree files. A tag must match `appinfo.__version__`.
The workflow runs the network-free Linux packaging contract tests, creates an
allow-listed corresponding-source archive and lets `packaging/release_check.py` inspect
it. It copies the candidate PKGBUILD to `build/arch`, appending only local
`source` and real SHA256 overrides for that archive. It does **not** change the
maintainer's recipe or pretend the placeholder public URL was verified.

`makepkg --cleanbuild --force` runs unprivileged with its normal dependency,
source-integrity, `build()`, `check()` and `package()` stages enabled. Missing
packages stop the build: no dependency resolver silently falls back to pip.
The current `check()` installs the wheel into a temporary root and invokes
`packaging/smoke_check.py` offscreen in system-package mode. This is not an
interactive desktop test or an installed-system upgrade/uninstall test.

Only after successful makepkg does CI upload an unsigned `.pkg.tar.zst`, its
corresponding `.tar.gz`, `BUILD.PKGBUILD`, `BUILD.SRCINFO`, `pacman -Q` inventory,
source revision, notices and `SHA256SUMS`. Local-source builds validate package
assembly, not AUR publication, public download integrity, or legal clearance.
Dependencies resolve from the provisioned rolling system, so this is not a
bit-reproducible build. SHA256SUMS is not a cryptographic publisher signature.

## Owner's public release / AUR checklist

1. Confirm application licensing authority, third-party notices and redistribution
   rights. Review `LICENSE_STATUS.md`, `NOTICE` and `RELEASE_CHECKLIST.md`.
   Keep proprietary packs, entitlement data and customer documents out of the
   source archive. Native OCR remains optional, not bundled.
2. Establish a public upstream repository/release host without exposing private
   history or content. The current private SSH origin is not a download URL.
   Set the recipe's `url` to the real public HTTPS project URL. Do not change the
   private remote or publish anything without owner authorization.
3. Update `appinfo.__version__`, `pkgver`, and release/tag metadata consistently;
   reset `pkgrel=1` for a new upstream version or increment it for packaging-only
   revisions. Commit release inputs, then create the matching `vVERSION` tag.
4. From a clean, trusted checkout of that tag, run:

   ```sh
   sh packaging/make-source-tarball.sh HEAD "$PWD/dist"
   python packaging/release_check.py --public --artifact dist/summit-form-converter-VERSION.tar.gz
   sha256sum dist/summit-form-converter-VERSION.tar.gz
   ```

   Replace `VERSION` with the actual version. Resolve every public-mode blocker;
   an absent pack inventory or unresolved license is not permission to suppress
   checks. Preflight is not a legal audit. Upload that exact tarball to the real
   public release, retaining matching source for distributed binaries.
5. Set `source` to the actual unauthenticated HTTPS release tarball and replace
   **`SKIP`** with the verified SHA256. Download it independently without private
   credentials and compare the hash. Build the **unmodified public recipe** in a
   clean provisioned Arch environment as an ordinary user; run all checks and
   test launch, package upgrade/removal and desktop integration before release.
   A successful local-overlay CI build does not satisfy this public-URL check.
6. On Arch, in the reviewed recipe directory, regenerate metadata:

   ```sh
   makepkg --printsrcinfo > .SRCINFO
   ```

   Check `.SRCINFO` matches version, release, dependencies, public source and
   SHA256. Review the diff; do not hand-edit generated metadata.
7. With an authorized AUR account and SSH key already configured, check that the
   name is available/owned appropriately and clone
   `ssh://aur@aur.archlinux.org/summit-form-converter.git`. Copy only the reviewed
   `PKGBUILD`, `.SRCINFO` and required packaging support files. Commit, review,
   and push explicitly as the owner. These authentication/push steps are **not
   performed** by CI or this change. Do not put credentials into the repository.
8. Verify a fresh public AUR clone builds, then advertise the install command in
   `INSTALL.md`. Publish release checksums and provenance alongside binaries.
   Future version/dependency changes require renewed recipe review and `.SRCINFO`.
