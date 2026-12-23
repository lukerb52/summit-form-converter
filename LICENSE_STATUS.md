# License status

Decided by the owner, Constantine Luke Matthew Bubar, on 2026-11-19.

| Component | Licence | Where |
|---|---|---|
| Summit Form Converter application, pack engine and pack format | **GPL-3.0-or-later** (free and open source) | `LICENSE` (verbatim GNU GPLv3), `NOTICE`, `pyproject.toml` |
| Official content packs (Goodfellow, Dimension, example profile) | **Proprietary** — `LicenseRef-Summit-Commercial` | each pack's `manifest.json` and `LICENSE.txt` |
| "Summit" names | Trademark policy, not licensed by the GPL | `TRADEMARKS.md` |

## Why packs are separate works

Packs are declarative JSON data (rules, schemas, docs) that the engine reads;
they contain no executable code and are not linked into the program. Distributing
a pack is therefore not distributing a modified version of the application, and
GPL obligations attach to the application, not to packs. Anyone may write and
sell their own packs. Only the copyright holder may distribute the official ones.

Keep that separation true: **never ship official packs inside the application
artifact**. `packaging/release_check.py` fails any application wheel/ZIP containing a pack
manifest.

## Still open — owner action

- **Commercial pack licence is a draft.** `LICENSE-COMMERCIAL.txt` should be
  reviewed by a lawyer in your jurisdiction before you sell packs.
- **Trademark registration** is not done; `TRADEMARKS.md` is a policy statement.
- **Contributor terms.** If you want to relicense the app commercially later,
  require a CLA or copyright assignment from outside contributors before
  accepting their code. Without it, their contributions stay GPL-only.
- **Third-party licences.** PyQt6/PyQt6-Pdf (GPL-3.0) are compatible with a
  GPL-3.0 application. **PyMuPDF is AGPL-3.0** (or commercial): compatible with
  GPLv3, but the combined work then carries AGPL network-use terms. That matters
  only if you offer Summit as a network service; for a desktop app, ship the
  corresponding source as the GPL already requires. Confirm before any hosted
  offering.
- Bundled builds (installers) must include the licence texts of bundled
  components and provide corresponding source.

`packaging/release_check.py --public` verifies the mechanical parts (GPL metadata, the GPL
text, licence in the wheel, no pending or bundled packs). It cannot give legal
approval.
