# Install Summit Form Converter

## Build either installer from Windows or Linux

Run these commands from the project checkout. Both write their output to `dist/`.

| Target | From Linux | From Windows | Output |
|---|---|---|---|
| Linux x86-64 | `./build-linux` | `./build-linux.cmd` (WSL) | Portable `.tar.xz` |
| Windows x64 | `./build-windows` (Wine) | `./build-windows.cmd` | Setup `.exe` |

- **Linux target:** use Python 3.11+ with `venv`, `tar`/`xz`, and the Qt system libraries. On Windows, use a default WSL distribution with Python 3.11+ (such as Ubuntu 24.04) and its usual `/mnt/<drive>` mounts. On Ubuntu, install `python3-venv libegl1 libopengl0 libxkbcommon0 libxcb-cursor0 libgl1`. Build on the oldest glibc version you intend to support; a newer build host produces a less portable artifact.
- **Windows target:** native builds need the `py` launcher with Python 3.12 x64 and Inno Setup 6. Linux builds need 64-bit Wine 11.5 or newer and, the first time, internet access to download pinned Windows Python and Inno Setup installers into `build/downloads` (kept for later builds; if a download fails, save the file there yourself) and install them into `build/wine-prefix`. Validate the installer on native Windows before release.

`--skip-tests` skips source tests, not the frozen build's checks. The source tests and the frozen app's smoke run use a **clean settings folder** (`build/clean-settings`): a build neither depends on nor changes your own preferences, cloud-consent answers, model notes or AI sign-in, and a test cannot fail (or pass) because of how your copy of Summit happens to be set up. `--live-settings` runs them against your real settings instead, for reproducing something that only happens with a particular setup. Builds started on Linux keep their venvs between builds (`build/linux-venv`, where both targets run the source tests, and `build/win-venv` for Wine builds) and update only out-of-date packages. A venv is rebuilt from scratch when the build requirements change or it no longer runs on your Python; `--fresh-venv` forces that, which is what release builds should use. A Linux build stops before doing any work if `dist/` already holds the portable archive for the same version and glibc: move it aside, bump `__version__` in `src/appinfo.py`, or pass `--overwrite` to replace it. Artifacts are unsigned.

## Windows 10/11 x64

**For customers: use the Setup `.exe`, not `run.bat`.** Run
**SummitFormConverter-VERSION-setup.exe**,
choose the per-user install (no administrator rights required), and launch Summit
from Start. Python and application libraries are bundled; you do not create a
venv or run pip. Optional desktop and Open-with entries are offered; Setup does
not take over the default PDF viewer. `.summitfc` projects are associated with
Summit. Uninstall through Windows Settings → Apps; user settings/projects/packs
are kept.

For scanned documents, install Tesseract and English data through **Preferences
→ Dependencies**. The installer uses bundled table-aware OCR when no external
OCRmyPDF is available. Whole-page OCR is an optional external OCRmyPDF workflow;
Ghostscript is needed by some OCRmyPDF installations. No commercial packs are
bundled.

Build on native Windows with Python 3.12 x64 and Inno Setup 6:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build-installer.ps1
```

The Windows workflow compiles Setup, silently installs it, runs the installed
self-test and extraction/GUI smoke checks, then validates uninstall. This Linux
sandbox cannot execute native Windows or Wine, so those steps are **not certified
by the local tests**. Installers are unsigned until the owner arranges signing;
SmartScreen may warn. Only download releases from the owner’s verified channel.

### Windows source ZIP with bundled OCR tools (build on Linux)

Use this route if Windows Python is already available and you want Summit's
first-run venv to install the Python libraries. The ZIP includes Windows OCR
executables, not Python itself. Linux needs Python 3.11+ to assemble the ZIP;
no Wine, PyInstaller, or Inno Setup is needed for this packaging step.

Stage the complete Windows x64 installations of Tesseract and Ghostscript.
You can install them into a Wine prefix on the build machine and use their
installed directories as inputs. Use the Tesseract directory containing
`tesseract.exe`, its DLLs, and both `tessdata/eng.traineddata` and
`tessdata/osd.traineddata`. Use the Ghostscript
version directory containing `bin/gswin64c.exe`, `bin/gsdll64.dll`, and its
support directories. Keep vendor notices and license files. Redistribute only
builds you are authorized to ship, and satisfy the license and corresponding
source obligations of Ghostscript, Tesseract, and their bundled dependencies.

From the Summit checkout on Linux:

```sh
python3 packaging/windows/build-source-zip.py \
  --tesseract "$HOME/.wine-summit-build/drive_c/Program Files/Tesseract-OCR" \
  --ghostscript '/path/to/staged/Windows/gs-version-directory'
```

Extract `dist/SummitFormConverter-<version>-windows-source.zip` on Windows,
run `run.bat`, and select **Virtual environment** at first start. Summit picks
up the bundled OCR tools without a global PATH change or Chocolatey. Verify
both tools in **Preferences → Dependencies and Python runtime** and run an OCR
sample on Windows before distributing. Content packs remain separate.

### Experimental Windows build from Linux with Wine

Linux Python cannot build this Windows bundle with PyInstaller. You can try
running the **Windows** build tools under Wine instead, with no Windows VM or
PowerShell. Use an x64 Wine prefix configured as Windows 10. In that same
prefix, run the [Python 3.12.10 Windows x64 standalone installer](https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe)
and the Inno Setup 6 installer. Use the Python `.exe`, not the Python Install
Manager `.msix`, which isn't directly runnable with Wine. For the example below,
choose a custom Python install location of `C:\Python312` and keep pip enabled.
Adjust `ISCC` if you install Inno Setup elsewhere.

From the Summit checkout, in a POSIX shell:

```sh
(
    set -eu
    export WINEPREFIX="$HOME/.wine-summit-build"
    PY='C:\Python312\python.exe'
    ISCC='C:\Program Files (x86)\Inno Setup 6\ISCC.exe'
    wine "$PY" --version
    wine "$PY" -m venv 'build\wine-venv'
    VENV_PY="$PWD/build/wine-venv/Scripts/python.exe"
    wine "$VENV_PY" -m pip install -r requirements.txt opencv-python-headless 'pyinstaller==6.*'
    wine "$VENV_PY" 'packaging\windows\make-version-info.py'
    wine "$VENV_PY" -m PyInstaller --noconfirm --clean 'packaging\windows\summit.spec'
    wine "$VENV_PY" 'packaging\windows\frozen_smoke.py' 'dist\SummitFormConverter\SummitFormConverter.exe'
    VERSION=$(wine "$VENV_PY" -c 'import sys; sys.path.insert(0, "src"); import appinfo; print(appinfo.__version__)')
    VERSION=$(printf '%s' "$VERSION" | tr -d '\r')
    wine "$ISCC" /Qp "/DAppVersion=$VERSION" 'packaging\windows\summit.iss'
)
```

Use the same `WINEPREFIX` when installing the tools and when running these
commands. The expected output is `dist/SummitFormConverter-<version>-setup.exe`.
The built app needs Wine 11.5 or newer: Qt links Windows' ICU library
(`icuuc.dll`), which older Wine and Proton (including Lutris and umu-launcher
with Proton) do not have, so Summit stops at start with a message naming it.
If you only need to try the bundled application, you can stop after PyInstaller
and run the executable in `dist/SummitFormConverter/` with Wine; keep that whole
folder together. Wine is not the supported release build or validation path:
rehearse the installer on a real Windows desktop before a customer demo.

## Arch Linux: primary package route

The intended public package is **`summit-form-converter` on the AUR**. It is
**not published/verified by this change**. The current project remote is private
SSH; the recipe's `example.invalid` URL and `sha256sums=('SKIP')` are release
placeholders, not usable public distribution metadata. Do not advertise an AUR
install as available until the maintainer completes
[the publication checklist](packaging/aur/README.md).

**Once publicly published**, review the AUR recipe and dependencies before using
your existing trusted AUR helper, for example:

```sh
yay -S summit-form-converter
```

An AUR helper is not included or installed by Summit. The manual alternative is
to clone `https://aur.archlinux.org/summit-form-converter.git`, review every file,
install its reviewed dependencies, and run `makepkg -si` as a regular user.
`makepkg` must never run as root. `python-pdfplumber` and its transitive AUR
requirements may need separate reviewed builds; `pacman` cannot fetch AUR
packages. See the maintainer guide for the dependency policy.

A successful manual Linux CI run provides an **actual unsigned Arch
`.pkg.tar.zst` package**, corresponding source tarball, build metadata, notices
and `SHA256SUMS` in its `summit-linux-arch-unsigned-*` artifact. This workflow
requires a provisioned Arch runner; no successful build is claimed here. Unpack
the downloaded artifact, inspect its provenance and checksums, then on Arch:

```sh
sha256sum -c SHA256SUMS
sudo pacman -U ./summit-form-converter-*.pkg.tar.zst
summit-form-converter
```

Install the reviewed AUR dependencies first. `pacman -U` resolves official
repository dependencies but does not build missing AUR dependencies. A checksum
beside an unsigned artifact detects corruption, not publisher authenticity.
These packages are for Arch, not Debian/Ubuntu, Fedora, or an arbitrary Linux
system. Rolling-release dependencies mean an old artifact may need rebuilding.

Update using your package manager/AUR helper (for example `yay -Syu`), not pip or
Summit's Python-management UI. Remove using `sudo pacman -R summit-form-converter`;
review pacman's removal transaction. User projects/preferences are separate from
the installed package and should be backed up independently.

## Other Linux distributions: portable per-user installer

Extract **SummitFormConverter-VERSION-linux-x86_64-glibcBASELINE.tar.xz**, then
run `sh install.sh` inside the extracted directory. It installs under
`~/.local/share/summit-form-converter/application`, creates a desktop menu entry
and `~/.local/bin/summit-form-converter`, and does not require root or Python.
The glibc version in the filename is a conservative compatibility baseline.
Local builds on a rolling distro are not suitable for older distributions;
release CI builds on Ubuntu 22.04 (glibc 2.35).

Upgrade by extracting the new release and running its `install.sh`. Uninstall:

```sh
~/.local/share/summit-form-converter/application/uninstall.sh
```

Installer-owned files are removed; unknown user files, projects, settings and
packs are preserved. To use a non-default data root, set `XDG_DATA_HOME`
consistently for installation, launching and uninstall. Native GUI libraries and
Tesseract/English data must still be installed by the OS package manager. There
is no AppImage or `.deb` in this release.

### Developer fallback: source/wheel in a user-local venv

For development without the portable installer, use a trusted source
checkout/release directory containing
`pyproject.toml` (not from an invented public download URL), install into a
private virtual environment. Install your distribution's Python 3.10+ and venv
support first, then:

```sh
python3 -m venv "$HOME/.local/share/summit-form-converter/venv"
"$HOME/.local/share/summit-form-converter/venv/bin/python" -m pip install .
"$HOME/.local/share/summit-form-converter/venv/bin/summit-form-converter"
```

Alternatively, replace `.` with a trusted, locally downloaded application wheel.
Pip resolves Python dependencies from your configured index; this fallback is
not an offline or self-contained installer. Qt still needs working display and
native Linux libraries (including the platform's XCB/Wayland dependencies).
Never use `sudo pip`, `--break-system-packages`, or pip inside Arch's packaged
application. Reinstall a newer trusted release with the same venv's Python to
update; deleting this dedicated venv removes that installation, not user files.

## OCR, content and licensing

Native OCR is optional: install Tesseract and the desired language data for
scanned images; OCRmyPDF and Ghostscript are needed for its PDF OCR workflow.
On Arch these include `tesseract`, `tesseract-data-eng`, `ghostscript` and the
reviewed AUR `ocrmypdf` package. Camelot is optional (`.[camelot]`); pdfplumber
is the required fallback. The full Windows/portable builds include Camelot,
while the AUR recipe lists it as an optional dependency rather than making an
orphaned engine package a prerequisite for every user.

No proprietary content packs, customer PDFs, saved projects, or pack entitlement
are bundled. Install only separately obtained packs you are licensed to use.
The application is GPL-3.0-or-later; read `LICENSE`, `NOTICE`, and `TRADEMARKS.md`
and retain corresponding source when redistributing. Packaging checks are
technical preflight, not a legal audit or proof of third-party redistribution
rights.
