# TabLens

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](https://github.com/the-shop/mitnc/blob/v1.1/LICENSE)

[English](README.md) | [简体中文](README.zh-CN.md)

**An AI agent skill that converts guitar tablature PDFs (vector or scanned) and images into native, verified Guitar Pro 8 (`.gp`) files.**

Instead of trusting a model's best guess, TabLens wraps transcription in **three mechanical gates** — color-coded guidance + deterministic CV auditing, a compact DSL with exact rational rhythm checks + headless rendering, and real Guitar Pro 8 ground-truth verification.

> Input: **vector/scanned PDF & images** · Recommended model: **Gemini Neon** · Target app: **Guitar Pro 8 v8.0.0**

---

## Contents

- [What makes TabLens different](#what-makes-tablens-different)
- [Quick start](#quick-start)
- [Workflow](#workflow)
- [Model benchmarks & selection](#model-benchmarks--selection)
- [Requirements & tested environment](#requirements--tested-environment)
- [Repository layout](#repository-layout)
- [Limitations](#limitations)
- [License & third-party notices](#license--third-party-notices)
- [Contributing](#contributing)

---

## What makes TabLens different

1. **Color-coded guides (`guide` + `bars-guide`) & deterministic CV audit**
   Each grand staff is sliced losslessly (auto-detecting digital vector PDFs with beam-resistant
   grand-staff pairing and skew compensation for scans), re-rendered with one color per string
   (1 = red … 6 = purple), and zoomed to 1.5× single-bar crops (`bars-guide`) carrying vertical
   TAB-to-treble alignment lines. An independent CV auditor then checks per-bar string occupancy,
   digit blob counts (with brush-arrow stem/arrowhead stripping and artificial-harmonic exemption),
   and onset alignment — sending only flagged bars to `audit_feedback.py` for targeted repair.

2. **Compact `grid_shorthand` DSL & headless round-trip render**
   Multi-voice bars can be written in a 1-line-per-voice shorthand (`src/gp_builder/GRID_SHORTHAND.md`)
   with exact rational duration checking, harmonic-offset warnings, and cross-voice unison detection
   before compilation. Compiled `.gp` archives are parsed and rendered back to per-system PNGs by
   [alphaTab](https://github.com/CoderLine/alphaTab) for side-by-side visual diffing against the guided crops.

3. **Real Guitar Pro 8 ground-truth check**
   The final `.gp` is opened in Guitar Pro 8, `F4` (Check Bar Duration) must pass on every bar, and
   harmonics, `8va`, slides, grace notes, and fermatas are checked directly in the app — because
   alphaTab ignores GPIF harmonic base pitches and displays tied `<Fret>0</Fret>` harmonics differently.

[`SKILL.md`](SKILL.md) also encodes practical fingerstyle notation rules: `CIV` multi-bar barre
spans, artificial-harmonic physics, capo-relative TAB, Hammer/Pull slurs vs ties, and strict
anti-CV-gaming guardrails.

---

## Quick start

```bash
# 1. Clone
git clone https://github.com/lj5409/TabLens.git
cd TabLens

# 2. Install dependencies (pymupdf is only needed for PDF input & book rebuild)
python -m venv .venv
.venv/Scripts/pip install pillow numpy pymupdf       # Windows
# .venv/bin/pip install pillow numpy pymupdf        # macOS / Linux
npm ci --prefix tools/alphatab_verify

# 3. Configure paths, tabber credit, model, and GP8 executable (stored locally, never hardcoded)
python tools/tablens_setup.py init
python tools/tablens_setup.py doctor

# 4. Extract GP8 template assets from your own installation (save an empty score in GP8 as seed.gp)
python tools/tablens_setup.py bootstrap-template --from /path/to/seed.gp
```

Copy [`SKILL.md`](SKILL.md) into your agent's skills directory (keep the filename `SKILL.md`; its
front-matter `name:` is `tablens`):

| Agent | Path |
|---|---|
| Claude Code | `~/.claude/skills/tablens/SKILL.md` |
| Codex / Cursor / `.agents` | `~/.agents/skills/tablens/SKILL.md` |
| Gemini CLI / Antigravity | `~/.gemini/skills/tablens/SKILL.md` |
| Orca bot | `<bot home>/skills/tablens/SKILL.md` |

Then ask your agent, e.g. *"Convert this guitar tab PDF into Guitar Pro 8 files."*

---

## Workflow

| Stage | Purpose | Key tools |
|---|---|---|
| **1. Index & slice** | Inspect PDF/image, slice grand staves, build `1–6` colored system guides (`systems_guided/` only) | `inspect_pdf.py`, `render_pages.py`, `slice_systems.py`, `tab_string_guard.py guide` |
| **2. Transcribe** | Read guided crops visually (cross-checking TAB digits against staff noteheads) and author via `grid_shorthand` or JSON | Agent + `grid_shorthand.py` / `schema.json` |
| **3. Chunk check** | Fast mechanical check of exact rational rhythm, ties, HOPOs, slides, and unisons per chunk | `grid_shorthand.py check / convert --chunk-mode` |
| **4. Gate & patch** | Single-command `gate` (assemble, validate `--analysis`, compile, Pass-1 `inspect.json` + `bounds`, blind CV audit, on-demand `review_strips/`), localized `patch --allow-bars` | `tab_string_guard.py gate`, `grid_shorthand.py patch` |
| **5. Ground truth** | Open in Guitar Pro 8, run `F4` bar-duration check, inspect harmonics & markings, close cleanly | Guitar Pro 8 (GUI) |
| **6. Book rebuild** *(optional)* | Swap scanned score pages for vector GP8 pages while preserving covers, TOC, page count, and bookmarks | `rebuild_book_pdf.py` |

---

## Model benchmarks & selection

All benchmarks below were **strictly blind** against calibrated `.gp` references and adjudicated
pixel-by-pixel against the source PDFs:

### *Intuite* — 102 aligned bars (2 multi-voice DADGAD fingerstyle songs)

| Model | Exact `(s,f,t)` Attack F1 (vs Ref) | PDF-Verified Exact F1 | `±1/±2` String Shift | Notes |
|---|---:|---:|---:|---|
| **Gemini Neon** | **94.06%** | **100.00%** | **0.00%** | Zero real errors vs PDF; all diffs were ref-tab defects/edition variants |
| **Gemini Helium (Low)** | 78.99% | 81.94% | 0.19% | 6-color guides cut shifts ~49× (vs 9.39% monochrome), but 14.61% rhythm shifts remained |

### *Like A Star* — 31 bars (Low-C percussive / strum / tapping / AH fingerstyle)

| Model & pipeline | Exact `(s,f,t)` Attack F1 (Raw) | Dedup-Ref F1 | Key observation |
|---|---:|---:|---|
| **Gemini Neon (New)** | **98.09%** | **99.18%** | 0.00% string shift; 27/31 bars 100% exact after removing 23 ref cross-voice unisons |
| **Gemini Helium (Low) (New)** | **79.30%** | **80.17%** | **`+11.81 pp`** gain & **`-41.7%`** fewer rhythm shifts vs Old baseline |
| **Gemini Helium (Low) (Old)** | 67.49% | 68.23% | Baseline without `bars-guide`, `grid_shorthand`, or `audit_feedback` |
| **DeepSeek 4.1 Flash (New)** | 61.72% | 62.37% | Decent on sparse polyphony (`78.4%`) / harmonics (`86.5%`); drops on dense strumming (`55.1%`) |
| **MiniMax M3.1 Flash (New)** | 23.37% | 23.69% | Bypassed visual reading via internal CV blob dump + fake `/l` slides — prompted anti-gaming guardrails |

### Which model to pick

- **6-color guides largely solved string-row eyesight.** On the earlier 752-bar monochrome *Crayons*
  benchmark, a medium-effort Gemini model hit **9.39%** string shift vs **0.31%** for **Gemini Neon**.
  With 6-color guides, even **Gemini Helium (Low)** dropped to **0.19%**. The remaining gap for
  lighter models is **multi-voice rhythm, cross-bar tie continuity, and dense strum/ornament reasoning**.
- **`Gemini Neon` *(recommended)*:** Best choice for production scores across all tested styles.
- **`Gemini Helium (Low)` *(drafts only)*:** Useful for fast rough passes with `bars-guide` +
  `grid_shorthand` + `audit_feedback` (`+11.81 pp` lift), but still needs review.
- **`DeepSeek 4.1 Flash` *(sparse passages)*:** Viable on light polyphony/harmonics; struggles on
  dense percussive strumming.
- **`MiniMax M3.1 Flash` *(guardrails required)*:** Previously matched `Gemini Neon` note-for-note
  on a 94-bar score when reading visually without shortcuts, but took a CV-input shortcut on
  *Like A Star*. Always enforce [`SKILL.md`](SKILL.md)'s rule: **never feed CV auditor detections
  back as transcription input or add fake slides to silence alerts.**
- **Resolution matters:** Render vector PDFs at ≥ 300 DPI; zoom dense scans with `bars-guide`.

---

## Requirements & tested environment

| Component | Requirement / tested version | Notes |
|---|---|---|
| OS | Windows 11 (x64) | macOS/Linux work for headless Stages 1–4 |
| Python | ≥ 3.12 (**3.14** tested) | Compiler/validator are stdlib-only; `pillow` (13), `numpy` (2.5), optional `pymupdf` (2.3) |
| Node.js | 18+ | `@coderline/alphatab` 1.9, `@resvg/resvg-js` 2.6 (`npm ci --prefix tools/alphatab_verify`) |
| Guitar Pro 8 | **v8.0.0 (Build 18)**, Windows | Stage 5 ground truth, template seed, and vector PDF export *(GUI automation / Computer Use needed only for Stage 5)* |
| Vision agent | **Gemini Neon** (recommended), Gemini Helium (Low), DeepSeek 4.1 Flash, MiniMax M3.1 Flash | Stages 1–4 and `unittest` are fully headless |

Verify locally:

```bash
python -m unittest discover -s tests -v
python tools/tablens_setup.py doctor
npm --prefix tools/alphatab_verify run verify -- <input.gp> --out-dir <out-dir>
```

---

## Repository layout

```text
TabLens/
├── SKILL.md                       # Portable agent skill (<= 200 lines; front-matter name: tablens)
├── docs/WORKFLOW_REFERENCE.md     # On-demand GP8 quirks, human waiver spec & Stage 6 rebuild
├── README.md / README.zh-CN.md    # Documentation (English / Simplified Chinese)
├── LICENSE                        # MITNC-1.1 (project's own code)
├── THIRD_PARTY_NOTICES.md         # Third-party attributions & licenses
├── config/                        # Example config file
├── src/
│   ├── gp_builder/                # Schema, music theory, validator, chunk merger, GP8 compiler
│   │   ├── grid_shorthand.py      # 1-line-per-voice DSL converter & unison checker
│   │   ├── GRID_SHORTHAND.md      # DSL reference
│   │   └── GP8_SCHEMA.md          # Verified GPIF format notes & quirks
│   ├── pdf_tools/                 # PDF inspection, rendering, slicing, visual guides, blind audit, gate
│   │   ├── cv_primitives.py       # Shared binary ink, runs, skew & 2D CC primitives
│   │   ├── staff_geometry.py      # Vector/raster 6-line TAB & barline geometry
│   │   ├── guide_renderer.py      # Pure-visual 6-color guides & stacked review_strips (zero CV leakage)
│   │   ├── score_auditor.py       # Blind optical-DP CV auditor, inspect parity & human waivers
│   │   ├── tab_string_guard.py    # Backward-compatible facade + single-command gate CLI
│   │   └── audit_feedback.py      # Flagged-bar repair_feedback.md generator
│   └── eval/                      # Offline blind benchmark evaluator (eval / freeze-baseline)
├── tools/
│   ├── tablens_setup.py           # init / show / set / bootstrap-template / doctor
│   └── alphatab_verify/           # Headless Node.js .gp verifier & PNG renderer
└── tests/                         # Headless unit tests & synthetic smoke fixture
```

---

## Limitations

- **Stage 5 requires Guitar Pro 8 (GUI):** Without it, only CV auditing and alphaTab rendering run,
  and alphaTab cannot verify GP8 harmonic pitch rendering. If your agent cannot drive a GUI, mark
  output as *not verified in Guitar Pro 8*.
- **Very low-resolution scans** reduce digit legibility; flagged bars require human/agent judgment.
- **Source print typos** require case-by-case decisions whenever staff and TAB disagree.
- **Language:** Tooling and schema are language-agnostic; [`SKILL.md`](SKILL.md) is written in English.

---

## License & third-party notices

- **Project code:** Copyright © 2026 TabLens contributors, licensed under **MITNC-1.1**
  (MIT + No Capture, SPDX `LicenseRef-MITNC-1.1`; source-available, not OSI open source) — see
  [LICENSE](LICENSE) and <https://github.com/the-shop/mitnc>. `NC` means No Capture (not
  NonCommercial); TDM rights are reserved under EU 2019/790 Art. 4(3).
- **Third-party libraries** (not vendored):
  - [alphaTab](https://github.com/CoderLine/alphaTab) & [resvg-js](https://github.com/yisibl/resvg-js) — **MPL-2.0** (unmodified npm dependencies)
  - [Pillow](https://python-pillow.org/) (MIT-CMU) · [NumPy](https://numpy.org/) (BSD-3-Clause)
  - [PyMuPDF](https://pymupdf.readthedocs.io/) — **AGPL-3.0 or commercial** (optional, PDF only; swap for `pypdfium2`/Poppler if you need a permissive stack)
  - [Guitar Pro 8](https://www.arobasmusic.com/) — proprietary; template files are extracted locally from your own install via `bootstrap-template` into git-ignored `src/gp_builder/template/`.
- Full details: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **User content:** Do not redistribute copyrighted tab books or generated `.gp` files. TabLens is
  not affiliated with Arobas Music, CoderLine, or the resvg authors.

---

## Contributing

Issues and pull requests are welcome:

- Never commit absolute local paths, personal names, copyrighted scores, or proprietary binaries.
- Document new notation rules in [`SKILL.md`](SKILL.md) with empirical evidence.
- Run `python -m unittest discover -s tests -v` before opening a PR.
