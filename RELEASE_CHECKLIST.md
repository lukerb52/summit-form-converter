# Release checklist — evidence required, not certification

Status: **licensing decided (GPL-3.0-or-later app, proprietary official packs); public
release still blocked on native Windows/Linux validation and the open items below.**
Unchecked items are NOT performed or approved. A passing preflight is not legal advice,
permission to redistribute, a content privacy audit, or native platform certification.
Do not describe skipped/unavailable GUI or platform tests as passes.

## Reproducible technical gates

Run from this directory (the checkout root) with Python 3.11+ (runtime support is
separately defined in pyproject.toml). These commands need no downloads or dependency
installation:

```sh
python3 -m unittest -v tests.test_release_check
python3 packaging/release_check.py --json
python3 packaging/release_check.py --artifact /absolute/path/to/candidate.whl --json
python3 packaging/release_check.py --public --artifact /absolute/path/to/candidate.whl --json
```

Exit 0 means no errors in that mode; exit 1 blocks. Private-alpha mode reports unresolved
licenses as warnings, **not permission for private use/distribution**. Public mode fails
on unresolved application/pack licensing or a missing candidate artifact. Both modes
fail on private-looking artifact members, unsafe paths, missing declared modules, or
invalid archives. Use `--packs-root /absolute/path/to/packs` for the actual release pack
inventory (default: sibling `sfp-content-packs/packs`). Inspect packs distributed
separately as ZIPs too. The tool reads ZIP directory entries and bounded manifests,
never extracts or executes archive contents. It does not verify signatures or inspect
all content: disguised customer data inside Python/JSON or renamed files still needs
human review. The conservative filename policy intentionally rejects PDFs and
spreadsheets, even purportedly public examples; distribute only separately reviewed,
authorized synthetic fixtures outside the application wheel.

- [ ] Record commit, version, platform, Python/Qt/dependency versions, artifact SHA-256,
      exact test commands, exit statuses, log locations, reviewer, and date.
- [ ] Build wheel in a clean workspace using already provisioned build dependencies;
      inspect the **actual wheel**, not only the working tree. No customer data in source
      archives either. Confirm license text/metadata and notices are included in artifacts.
- [ ] Review every wheel/source/pack member for sample PDFs, `.summitfc` saved projects,
      customer outputs and secrets; tooling filename checks are only a first pass.
- [ ] Run full available tests with required dependencies; record pass/fail/skip counts.
      Record reasons for skipped tests and rerun required coverage before promotion.
- [ ] Verify declared modules and all console/GUI entry points work after installation
      outside the source tree. No accidental imports from the checkout.

## Owner / legal gates

- [x] Application licence: **GPL-3.0-or-later**, decided by the owner 2026-11-19. Verbatim
      GPLv3 in `LICENSE` (byte-identical to gnu.org), notice and scope in `NOTICE`,
      SPDX `license` in pyproject. See `LICENSE_STATUS.md`.
- [x] Official packs: `LicenseRef-Summit-Commercial`, with `LICENSE.txt` in each pack.
- [ ] Have a lawyer review `sfp-content-packs/LICENSE-COMMERCIAL.txt` before selling
      packs. It is a draft.
- [ ] Confirm rights to supplier identifiers and layouts referenced by packs (names are
      used only to identify compatible documents).
- [ ] Decide contributor terms (CLA or assignment) before accepting outside code, if a
      future commercial relicence of the application is wanted.
- [x] PyQt6/PyQt6-Pdf are GPL-3.0; the application is GPL-3.0-or-later, so they are
      compatible for a GPL release. A commercial PyQt licence is needed only for a
      non-GPL build.
- [ ] PyMuPDF is AGPL-3.0 (or commercial). Compatible with GPLv3, but confirm before
      any hosted/network offering. For bundled installers, include all bundled
      components' licence texts and provide corresponding source.
- [ ] Review signed update/feed/pack provenance and distribution destinations. Do not
      publish customer data or assume a private alpha grants redistribution rights.

## Native matrix — execute separately on Windows and Linux

For **each** supported OS record OS/version/architecture, installer/wheel hash,
Python/Qt version, operator/date, actual results, and logs. Linux offscreen CI is not
native Windows coverage. No native Windows testing is certified by these files.
Use only approved synthetic data and disposable test destinations.

- [ ] Clean user install without administrator rights; launch installed GUI/desktop
      entry and each supported CLI outside the repository.
- [ ] Upgrade previous supported version to candidate; retained preferences/projects
      remain usable; uninstall/reinstall has documented behavior without data deletion.
- [ ] Open synthetic PDF, render/navigation/zoom, extract/edit/review, save/reopen
      `.summitfc`, export and re-import supported formats; verify resulting values.
- [ ] Exercise core-only environment and each declared optional dependency group;
      missing PDF/OCR/AI engines produce actionable guidance, not startup crashes.
- [ ] Cancel open/save/export dialogs and long extraction/OCR/AI operations; UI remains
      responsive, no partial output mistaken for success, repeat operation works.
- [ ] Offline startup and workflows; unavailable AI/update/pack endpoints fail safely
      without attempting silent downloads or corrupting local data.
- [ ] Simulated full disk/read-only destinations and denied permissions using a
      disposable test volume; graceful errors, existing files intact, no false success.
- [ ] Missing/moved/corrupt source PDFs, missing packs/models/dependencies and malformed
      saved data: actionable errors, no hang or destructive recovery.
- [ ] Paths with spaces/Unicode, multiple windows, exit while a job runs, and recovery
      after interruption; no leaked worker processes or accidental file replacement.

## Artix distro gate

The wrapper now requires a candidate `RELEASE_WHEEL`, refuses to overwrite existing
source archives, archives an explicit source allowlist, and runs `makepkg` without
installing or resolving dependencies. Direct PKGBUILD use is also gated. Do not set
`SUMMIT_DISTRO_REVIEWED=yes` until native review evidence is recorded; this variable
is a human attestation, not automatic approval. Set `SUMMIT_PACKS_ROOT` to the absolute
reviewed pack inventory. No packs or customer fixtures are included in the source
allowlist. Review the resulting source tarball manually before publication.

- [x] Licence resolved: PKGBUILD declares `GPL-3.0-or-later` and installs
      `LICENSE`/`NOTICE`. Official packs are never included in this package.
- [ ] Replace the placeholder project URL.
- [ ] On native Artix verify actual provider packages for PyQt6 PDF bindings, PyMuPDF,
      pdfplumber and all runtime dependencies. Compare every dependency and optional
      group in current pyproject.toml against distro `depends`/`optdepends` and install
      tests; names are intentionally not guessed here. Current recipe is not certified
      complete. Review optional table-ocr/plumber/OCR/AI groups if declared at release.
- [ ] Use a clean source/build directory and pre-provision build dependencies; run
      `makepkg` only in an approved environment. Validate produced package contents,
      dependency resolution, install/update/launch and desktop integration natively.

## Release decision record

For each blocker record owner, evidence link, date and disposition. Required evidence
that is unavailable remains **BLOCKED / NOT RUN**, never PASS. Publish only after the
owner signs off all legal gates and the supported native matrix. No downloads,
installation, public upload, owner approval, or native Windows run was performed by
creation of this checklist.
