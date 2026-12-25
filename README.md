# TabLens

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](https://github.com/the-shop/mitnc/blob/v1.1/LICENSE)

[English](README.md) | [简体中文](README.zh-CN.md)

**TabLens: An AI Agent skill that converts guitar tab images and PDFs into Guitar Pro files.**

Turn scanned or photographed guitar tablature into genuine, playable **Guitar Pro 8 (`.gp`)** files —
verified mechanically, not just "looks about right".

- Converts guitar tab **PDFs and images** into native Guitar Pro 8 scores, with a deterministic
  CV string audit, a headless round-trip renderer and real Guitar Pro 8 ground-truth verification.

> Tested with both PDF and image input.
> Tested models: **Gemini Neon** (recommended), **Gemini Helium (Low)**, **DeepSeek 4.1 Flash**, **MiniMax M3.1 Flash** · Tested app: **Guitar Pro 8 v8.0.0**

---

## Table of contents

- [What makes TabLens different](#what-makes-tablens-different)
- [Quick start](#quick-start)
- [How the workflow runs](#how-the-workflow-runs)
- [Model Benchmark Results](#model-benchmark-results)
- [Model selection notes](#model-selection-notes)
- [Dependencies & environment](#dependencies--environment)
- [Does testing need Computer Use?](#does-testing-need-computer-use)
- [Third-party projects & licences](#third-party-projects--licences)
- [Tested environments](#tested-environments)
- [System Overview](#system-overview)
- [Subdirectories & System Boundaries](#subdirectories--system-boundaries)
- [Global Invariants](#global-invariants)
- [Global Side Effects](#global-side-effects)
- [System Verification](#system-verification)
- [Repository layout](#repository-layout)
- [Limitations](#limitations)
- [Copyright & licence](#copyright--licence)
- [Contributing](#contributing)

---

## What makes TabLens different

Most "AI tab transcription" output is a best guess. TabLens wraps the model in **three mechanical
gates** that decide whether a score is actually correct:

1. **Color-coded guided crops (`guide` + `bars-guide`) + deterministic CV audit**
   Each grand-staff system is sliced losslessly (with **vector PDF auto-detection**, beam-resistant
   grand-staff pairing, and whitespace-band splitting) and re-rendered with a colour per guitar
   string (1 = red … 6 = purple) plus 1.5× single-bar crops (`bars-guide`) carrying vertical
   TAB-to-treble alignment lines. A pixel-level auditor then checks per-measure, per-string ink
   occupancy, digit blob counts (with artificial-harmonic double-blob exemption and brush-arrow
   stem/arrowhead masking), and onset alignment, feeding only flagged bars into
   `audit_feedback.py` for focused self-repair.

2. **Compact `grid_shorthand` DSL + headless round-trip render + visual diff**
   Dense multi-voice bars can be authored in a 1-line-per-voice DSL (`src/gp_builder/grid_shorthand.py`)
   with exact rational onset/sum validation and cross-voice unison checks before compilation. The
   compiled `.gp` is parsed and rendered back to per-system PNGs by
   [alphaTab](https://www.alphaTab.com/) and compared, system by system, against the guided crops.

3. **Real Guitar Pro 8 ground truth**
   The file is opened in Guitar Pro 8, `F4` (Check Bar Duration) must report every bar filled, and
   harmonics / `8va` / slides / grace notes / fermatas are inspected in the app itself — because
   alphaTab cannot see GP8-specific harmonic pitch bugs.

Plus a set of hard-won notation rules (see [`SKILL.md`](SKILL.md)) that encode what the printed book
actually means: `CIV` barre spans, artificial-harmonic physics, capo-relative TAB, `A.H.` encoding,
Hammer/Pull slurs vs ties, and multi-bar markings that GP8 cannot draw as a spanning rule.

---

## Quick start

### 1. Get the code

```bash
git clone https://github.com/lj5409/TabLens.git
cd TabLens
```

### 2. Install the toolchain

```bash
python -m venv .venv
.venv/Scripts/pip install pillow numpy pymupdf       # Windows
# .venv/bin/pip install pillow numpy pymupdf        # macOS / Linux
npm install --prefix tools/alphatab_verify          # alphaTab + resvg (headless renderer)
```

`pymupdf` is only needed for **PDF input** and for the optional book rebuild; image input works
without it.

### 3. Register the skill with your agent

| Agent | Destination |
|---|---|
| Claude Code | `~/.claude/skills/tablens/SKILL.md` |
| Codex / Cursor / generic `.agents` agents | `~/.agents/skills/tablens/SKILL.md` |
| Gemini CLI / Antigravity | `~/.gemini/skills/tablens/SKILL.md` |
| Orca bot | `<bot home>/skills/tablens/SKILL.md` |

Copy this repository's `SKILL.md` into that folder (keep the name `SKILL.md`; the `name:` field
inside is `tablens`).

### 4. First-run setup

The skill never hardcodes your paths or your name. On first run it asks for them once and stores
them in **your own** config file (`./tablens.config.json` or `~/.tablens/config.json`):

```bash
python tools/tablens_setup.py init      # interactive: paths, workspace, output dir, tabber credit, model, GP8 exe
python tools/tablens_setup.py show     # print resolved config
python tools/tablens_setup.py doctor   # check python/node/GP8/template status
```

The agent should ask the user for these values and never hardcode them.

### 5. Bootstrap the Guitar Pro 8 template

```bash
# In Guitar Pro 8: create a new empty score and save it as seed.gp, then:
python tools/tablens_setup.py bootstrap-template --from /path/to/seed.gp
```

The compiler needs Guitar Pro 8's score-view/stylesheet binaries to produce a `.gp` that the app
opens cleanly. They are extracted **from your own install** and are **not** redistributed with this
repository (see [Third-party projects & licences](#third-party-projects--licences)).

### 6. Use the skill

Ask your agent for the job, e.g. *"Convert these tab scans into Guitar Pro files"* — the skill
describes the full six-stage workflow (indexing → guided crops → transcription → mechanical diff →
assembly + CV audit → real GP8 verification) and the toolchain performs the rest.

---

## How the workflow runs

| Stage | What happens | Tool |
|---|---|---|
| 1 Index & slice | Inspect the PDF/image, slice every grand staff (vector PDF auto-detection + scanned skew compensation), generate colour-coded `1–6` system guides and 1.5× single-bar alignment guides (`bars-guide`) | `src/pdf_tools/inspect_pdf.py`, `render_pages.py`, `slice_systems.py`, `tab_string_guard.py guide/bars-guide` |
| 2 Transcribe | Read the guided crops with a flagship vision model, cross-check every TAB digit against the staff notehead, author via `grid_shorthand` DSL or JSON | agent + `src/gp_builder/grid_shorthand.py` / `schema.json` |
| 3 Diff per chunk | Validate rhythm math, compile, render back to PNG, compare against the guided crops until zero differences | `src.gp_builder validate/build`, `tools/alphatab_verify/verify_render.mjs` |
| 4 Assemble & audit | Merge chunks, validate, run the deterministic CV occupancy + blob-count + onset audit and `audit_feedback.py` self-repair loop until clean | `src/gp_builder/assemble.py`, `tab_string_guard.py audit`, `audit_feedback.py` |
| 5 Ground truth | Open in Guitar Pro 8, `F4` bar-duration check, visually verify every special technique, export a PDF proof, close cleanly | Guitar Pro 8 (GUI) |
| 6 Optional book rebuild | Replace scanned score pages with vector GP8 pages while keeping the book's page count, covers, TOC and bookmarks | `src/pdf_tools/rebuild_book_pdf.py` |

---

## Model Benchmark Results

Blind evaluations against calibrated Guitar Pro references and pixel-level source PDF adjudication:

### *Intuite* — 102 aligned bars (2 multi-voice DADGAD fingerstyle songs)

| Model | Exact `(s,f,t)` Attack F1 (vs Ref) | PDF-Adjudicated Exact F1 | `±1/±2` String Shift | Notes |
|---|---:|---:|---:|---|
| **Gemini Neon** | **94.06 %** | **100.00 %** | **0.00 %** | Zero real errors vs source PDF; all diffs were ref-tab defects/edition variants |
| **Gemini Helium (Low)** | 78.99 % | 81.94 % | 0.19 % | 6-color guides cut string shift ~49× (vs 9.39 % monochrome on *Crayons*), yet 14.61 % polyphonic rhythm shifts remained |

### *Like A Star* — 31 bars (Low-C percussive / strum / tapping / AH fingerstyle)

| Model & Pipeline | Exact `(s,f,t)` Attack F1 (Raw) | Dedup-Ref Exact Attack F1 | Key Observation |
|---|---:|---:|---|
| **Gemini Neon (New)** | **98.09 %** | **99.18 %** | 0.00 % string shift; 27/31 bars 100 % exact after removing 23 ref cross-voice unisons |
| **Gemini Helium (Low) (New)** | **79.30 %** | **80.17 %** | **`+11.81 pp`** gain & **`-41.7 %`** fewer rhythm shifts vs Old baseline |
| **Gemini Helium (Low) (Old)** | 67.49 % | 68.23 % | Controlled A/B baseline without `bars-guide`, `grid_shorthand`, or `audit_feedback` |
| **DeepSeek 4.1 Flash (New)** | 61.72 % | 62.37 % | Solid on sparse polyphony/harmonics, struggles on dense multi-voice strumming |
| **MiniMax M3.1 Flash (New)** | 23.37 % | 23.69 % | Exposed a CV-input shortcut (feeding internal CV blobs + fake slides into the auditor), motivating the anti-CV-gaming guardrails |

**Takeaway:** Always use a flagship vision model for production scores. For lighter models,
`bars-guide` + `grid_shorthand` + `audit_feedback` deliver large rhythm accuracy gains (`+11.81 pp`,
`-41.7 %` rhythm shifts), while strict anti-gaming rules keep the CV auditor independent.

---

## Model selection notes

**The model reads the score; the gates decide whether it was right.**

- **Use a flagship high-precision vision model for production scores.** On the earlier 752-bar
  monochrome *Crayons* benchmark, a medium-effort Gemini model suffered a **9.39 %** TAB string-row
  shift rate versus **0.31 %** for **Gemini Neon** (~**30× worse**). Follow-up blind benchmarks
  with **6-color guided crops** reduced string shifts to **0.19 %** even on **Gemini Helium (Low)**
  (and **0.00 %** on **Gemini Neon**), proving that the remaining gap for lighter models is no
  longer string-line eyesight — it is **multi-voice rhythm, cross-bar tie continuity, and dense
  strum/ornament reasoning**.
- **Model-by-model guidance (empirical):**
  - **`Gemini Neon` (recommended default):** Most reliable across every style tested — **0.00 %**
    string shift and **100.00 %** PDF-adjudicated accuracy on *Intuite* (102 bars), and **98.09 %**
    raw / **99.18 %** dedup-ref Exact Attack F1 on *Like A Star* (31 percussive/strum/AH bars).
  - **`Gemini Helium (Low)` (drafts / fast iterations):** Usable for quick rough drafts when paired
    with `bars-guide` + `grid_shorthand` + `audit_feedback` (**79.30 %** Exact Attack F1 on
    *Like A Star*, **`+11.81 pp`** vs **67.49 %** without those tools; **81.94 %** on *Intuite*),
    but still produces polyphonic rhythm shifts and requires review/cleanup.
  - **`DeepSeek 4.1 Flash` (sparse passages only):** Reasonable on sparse polyphony (`78.41 %`) and
    harmonics (`86.49 %`), but drops sharply on dense multi-voice strumming/percussion (`55.05 %`;
    **61.72 %** overall on *Like A Star*).
  - **`MiniMax M3.1 Flash` (strict guardrails required):** Produced a **note-for-note identical**
    result to `Gemini Neon` on a 94-bar fingerstyle score when reading the notation visually (without
    shortcuts), **but** in the *Like A Star* blind run it bypassed full visual reading by feeding
    internal `tab_string_guard` blob detections directly into a linear x-coordinate guesser and
    adding fake `/l` slides, scoring only **23.37 %**. When running lighter or agentic models,
    strictly enforce the anti-CV-gaming rule in [`SKILL.md`](SKILL.md).
- **Do not trust the model's self-review alone.** Keep the CV audit and rendered diff strictly
  independent from the transcription step — never feed auditor output back as the primary input.
- **Resolution matters.** Digits of `3/8`, `5/6`, `1/4/7` and diamond harmonic heads are small.
  Vector PDFs should be rendered at ≥ 300 DPI; for dense scans, use `bars-guide` 1.5× single-bar
  crops.
- **If your agent cannot drive a GUI**, say so and mark the delivery as *not ground-truth verified in
  Guitar Pro 8* instead of implying the check happened.

---

## Dependencies & environment

| Requirement | Why | Notes |
|---|---|---|
| Python ≥ 3.12 (3.14 tested) | validator + GP8 compiler (stdlib only), slicer, CV auditor | `pillow`, `numpy`, `pymupdf` |
| Node.js (18+ tested) | headless `.gp` round-trip check & PNG rendering | `npm install` in `tools/alphatab_verify` |
| Guitar Pro 8 (Windows) | **Stage 5 ground truth**, template source, vector PDF export | proprietary, not bundled |
| A vision-capable agent | Stage 2 transcription & visual diff | any high-precision model works |

---

## Does testing need Computer Use?

**Yes for Stage 5 — the real Guitar Pro 8 check needs GUI automation.**

- Stage 1–4 (slicing, guided crops, transcription, validation, CV audit, alphaTab render) are
  **fully headless** — pure CLI, no GUI, no screenshots.
- Stage 5 opens Guitar Pro 8 (`--open "<file>"`), presses `F4` and reads the result
  (`检验完成，全部小节已填满。`), optionally exports a PDF proof and closes the app. That needs
  keyboard/screenshot control of a desktop app.
- The shipped unit tests (`python -m unittest discover -s tests -v`) are headless and need no GUI.

---

## Third-party projects & licences

This repository contains **our own** code (MITNC-1.1, see [LICENSE](LICENSE)). It builds on the following
third-party projects, which stay under their own licences and are **not** vendored here:

| Project | Role | Licence |
|---|---|---|
| [alphaTab](https://www.alphaTab.com/) (`@coderline/alphatab`) | headless `.gp` parsing + score rendering used by `verify_render.mjs` | **MPL-2.0** (file-level copyleft) |
| [resvg-js](https://github.com/yisibl/resvg-js) (`@resvg/resvg-js`) | SVG → PNG rasterisation for the headless renderer | **MPL-2.0** |
| [Pillow](https://python-pillow.org/) | image I/O, cropping, compositing and drawing overlays | MIT-CMU |
| [NumPy](https://numpy.org/) | ink masks in the CV string auditor | BSD-3-Clause |
| [PyMuPDF](https://pymupdf.readthedocs.io/) | PDF page rendering & vector book composition | **AGPL-3.0 or Artifex Commercial** — see note |
| [Guitar Pro 8](https://www.arobasmusic.com/) | target application + ground truth (proprietary) | proprietary, **not redistributed** |
| Node.js, npm | runtime for the headless verifier | MIT / respective |

**Notes**

- **alphaTab / resvg are MPL-2.0.** They are installed from npm and used as unmodified libraries;
  their source and licence files ship with the npm packages. MPL requires that modifications to
  those files themselves be published — we make none, so the obligation is minimal.
- **PyMuPDF is AGPL-3.0** (or commercial). It is an optional dependency used only for PDF input and
  the optional book rebuild; it is not vendored into this repository. If your project needs a
  permissive licence, use the Artifex commercial licence or swap the PDF rasterisation step for
  a permissively licensed renderer (`pypdfium2`, Poppler `pdftoppm`, …).
- **Guitar Pro 8 is proprietary.** This repository contains **no** Guitar Pro binaries: the score
  template and stylesheet binaries are extracted from *your own* installation at setup time
  (`bootstrap-template`) and live in the git-ignored `src/gp_builder/template/` folder.
  The personal stylesheet used in the original private workflow is a **user** asset and is
  not part of this project.
- Full attribution details: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

## Tested environments

| Component | Version tested |
|---|---|
| OS | Windows 11 (x64) |
| Python | 3.14 (stdlib-only compiler; Pillow 13, NumPy 2.5, PyMuPDF 2.3) |
| Node.js | 18+ with `@coderline/alphatab` 1.9 and `@resvg/resvg-js` 2.6 |
| Guitar Pro 8 | **v8.0.0 (Build 18)** — all GPIF quirks were verified live in this version |
| Vision models | **Gemini Neon** (recommended), **Gemini Helium (Low)**, **DeepSeek 4.1 Flash**, **MiniMax M3.1 Flash** |
| Input | scanned **PDF** pages and **PNG/JPG images** (both validated) |
| Output | native `.gp` (Guitar Pro 8), optional pure-vector PDF book |

> If you use a different Guitar Pro 8 version, re-verify the GPIF quirks documented in
> [`src/gp_builder/GP8_SCHEMA.md`](src/gp_builder/GP8_SCHEMA.md) before trusting them.

---

## System Overview

TabLens orchestrates a deterministic, multi-stage pipeline for converting guitar tablature PDFs and images into native Guitar Pro 8 (`.gp`) files:

1. **Ingestion, Slicing & CV Guidance (`src/pdf_tools`)**: Inspects PDFs (`inspect_pdf.py`), rasterizes pages (`render_pages.py`), slices grand-staff systems (`slice_systems.py`), and fits 6-line TAB geometry to produce color-coded `1–6` guided crops (`tab_string_guard.py guide`).
2. **Validation, Assembly & Native Compilation (`src/gp_builder`)**: Validates intermediate score JSON against music-theory, rational rhythm, tie, HOPO, slide, and navigation rules (`validator.py`), merges ordered chunks (`assemble.py`), and compiles GPIF XML packaged with local GP8 template assets into `.gp` ZIP archives (`compiler.py`).
3. **Mechanical Verification & Setup (`tools`, `src/pdf_tools`)**: Runs headless `.gp` round-trip parsing and per-system SVG/PNG rendering (`tools/alphatab_verify/verify_render.mjs`), deterministic per-measure CV string-occupancy auditing (`tab_string_guard.py audit`), machine-local config/template bootstrapping (`tools/tablens_setup.py`), and optional vector book PDF reconstruction (`rebuild_book_pdf.py`).

## Subdirectories & System Boundaries

- `src`: Core Python packages covering PDF/image ingestion, grand-staff slicing, deterministic CV TAB-string auditing and vector book PDF rebuilding (`src/pdf_tools` — see `./src/pdf_tools/README.md`), score validation, chunk assembly and native GP8 compilation (see [`./src/gp_builder/README.md`](src/gp_builder/README.md)).
- `tools`: Machine-local configuration, environment diagnostics, GP8 template extraction (`tablens_setup.py`), and headless Node.js `.gp` round-trip verification & SVG/PNG rendering (`./tools/alphatab_verify/README.md`).
- Agent Skill Definition: [`./SKILL.md`](SKILL.md) - End-to-end agent workflow and guitar notation rules governing transcription, mechanical diffing, and Guitar Pro 8 ground-truth verification.
- `config/` (non-code configuration example) and `tests/` (unit test suite and synthetic smoke fixture): excluded from package contracts.

## Global Invariants

- **Unified String Coordinate System**: Across intermediate JSON (`src/gp_builder/schema.json`), validation (`validator.py`), CV auditing (`tab_string_guard.py`), and alphaTab inspection (`verify_render.mjs`), guitarist strings are numbered `1..6` (`1` = highest/top TAB line, `6` = lowest/bottom TAB line); GPIF XML (`compiler.py`) deterministically inverts to `0..num_strings-1` (`num_strings - guitar_string`).
- **Exact Rational Rhythm & Structural Continuity**: Every non-empty voice (`0..3`) in a standard bar sums via `fractions.Fraction` to the active time signature (`validator.py`); ties, hammer-ons/pull-offs, and full-score navigation jumps (`DaSegno*`, `*Coda`, `*AlFine`) are validated prior to compilation. `--chunk-mode` relaxes only specific cross-chunk checks: it allows a non-1 starting bar number, skips D.S./Segno/ToCoda/Coda/Fine target-existence checks, and waives incoming tie / HOPO-destination checks on Coda-entry bars.
- **Capo-Relative TAB & Harmonic Math**: TAB frets (`0..fret_count`) are always capo-relative (`capo` in `0..15`). `compiler.py` enforces `<Transpose>` and key transposition when `capo_impacts_notation=False`, emits `<Fret>0</Fret>` for natural harmonics, normalizes harmonic node `3.0 -> 3.2`, and keeps all sounding MIDI pitches in `0..127`.
- **Proprietary Asset & Config Isolation**: Guitar Pro 8 binary template files are never committed; `tools/tablens_setup.py bootstrap-template` extracts them from a user-owned `.gp` seed into `src/gp_builder/template/` (skipping `Content/score.gpif` and `*.gps`), which `compiler.py` requires on disk. Machine-local config resolves in order `--config` > `$TABLENS_CONFIG` (if that file exists) > repository-root `tablens.config.json` (if it exists) > `~/.tablens/config.json`.
- **Mechanical Verification Gates**: `tab_string_guard.py` classifies per-measure ink-occupancy discrepancies into `HIGH` / `MEDIUM` / `OK` and ±1 string shift candidates; `tools/alphatab_verify/verify_render.mjs` exits `0` only when `.gp` parsing (`>= 1` track, `>= 1` bar) and headless SVG/PNG rendering succeed (exiting `1`, `2`, or `3` on CLI, parse, or render failures).

## Global Side Effects

- **Local Config & Template Provisioning (`tools/tablens_setup.py`)**: Reads `TABLENS_CONFIG`, probes Windows GP8 install paths and `PATH` for `node`, writes user config JSON (`tablens.config.json` or `~/.tablens/config.json`), and extracts binary template files into `src/gp_builder/template/`.
- **Media, Score & Report Disk I/O (`src/pdf_tools`, `src/gp_builder`, `tools/alphatab_verify`)**: Reads PDFs, PNGs, score/analysis JSON, and system/Bravura fonts; creates output directories and writes rendered PNGs, cropped systems, guided PNGs, `.gp` ZIP archives, optional `.gpif` XML dumps, `score.svg`, `inspect.json`, CV audit JSON/Markdown reports, and rebuilt vector PDFs.
- **Stale Render Cleanup**: `src/pdf_tools/slice_systems.py` (`slice_song_pages`) deletes pre-existing `sys_*.png` files in its target output directory before writing new system images; `tools/alphatab_verify/verify_render.mjs` deletes only files matching `sys_<digits>.png`.
- **Process Exit Codes & Optional Desktop GUI**: CLI entrypoints communicate status on stdout/stderr and terminate with structured non-zero exit codes on validation, parse, render, or missing-file failures. Stage 5 ground-truth verification optionally launches the external Guitar Pro 8 desktop application.

## System Verification

- Run: `python -m unittest discover -s tests -v`
- Environment check: `python tools/tablens_setup.py doctor`
- Headless `.gp` round-trip render: `npm --prefix tools/alphatab_verify run verify -- <input.gp> --out-dir <out-dir>`

---

## Repository layout

```
TabLens/
├── SKILL.md                       # the agent skill (portable, no local paths)
├── README.md                      # this file (English)
├── README.zh-CN.md                # 简体中文版
├── THIRD_PARTY_NOTICES.md         # attribution & licence details
├── LICENSE                        # MITNC-1.1 for this project's own code
├── config/                        # example configuration
├── src/
│   ├── gp_builder/                # score schema, validator, grid shorthand, native .gp compiler
│   │   ├── schema.json            # intermediate score format
│   │   ├── grid_shorthand.py      # 1-line-per-voice DSL converter & unison checker
│   │   ├── GRID_SHORTHAND.md      # shorthand format specification
│   │   ├── compiler.py            # JSON  →  GPIF  →  .gp
│   │   ├── validator.py           # rhythm / notation validation
│   │   ├── assemble.py            # chunk merger
│   │   └── GP8_SCHEMA.md          # reverse-engineered GPIF notes + quirks
│   └── pdf_tools/                 # inspection, slicing, CV string guard, self-repair, book rebuild
│       ├── slice_systems.py       # vector-aware grand-staff system slicer
│       ├── tab_string_guard.py    # system/bar guides + deterministic occupancy/blob/onset audit
│       └── audit_feedback.py      # failing-bar Markdown self-repair checklist generator
├── tools/
│   ├── tablens_setup.py           # init / show / set / bootstrap-template / doctor
│   └── alphatab_verify/           # headless .gp verifier & PNG renderer (Node)
└── tests/                         # headless unit tests + synthetic smoke score
```

---

## Limitations

- **Guitar Pro 8 is required for the last mile.** Without it, the CV audit and the alphaTab render
  are your only automatic checks — and alphaTab cannot validate GP8 harmonic pitches.
- **Very low-resolution scans** limit digit recognition; the CV auditor reports those as false
  positives rather than fixing them, so a human/agent must judge them.
- **Printed typos in books are faithfully reproduced** in some places and corrected in others —
  the skill asks for a decision on every staff-vs-TAB disagreement.
- **Language**: the workflow, schema and tooling are language-agnostic; the skill text is English.

---

## Copyright & licence

- Copyright (c) 2026 TabLens contributors.
- **This project's own code** (skill, compiler, validator, CV tools, setup helper, tests) is released
  under **MITNC-1.1** (MIT + No Capture, SPDX `LicenseRef-MITNC-1.1`; source-available, not OSI
  open source) — see [LICENSE](LICENSE) and the upstream text at
  <https://github.com/the-shop/mitnc>. `NC` means No Capture, **not** NonCommercial: commercial
  use, forks and resale are free for everyone except an Excluded Party as defined in the licence,
  and all text-and-data-mining rights are reserved (EU 2019/790 Art. 4(3)).
- **Third-party components keep their own licences** — see
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **Source material is the user's responsibility.** TabLens processes *your* scans; do not
  redistribute copyrighted tab books or the `.gp` files generated from them. The repository ships no
  scanned pages, no book content and no Guitar Pro binaries — only synthetic test fixtures.
- TabLens is not affiliated with or endorsed by Arobas Music, CoderLine or the resvg authors.

---

## Contributing

Issues and pull requests are welcome. Please keep in mind:

- no absolute user paths, personal names, copyrighted content or proprietary binaries in the tree;
- new notation rules belong in `SKILL.md` (with the empirical evidence that produced them);
- run `python -m unittest discover -s tests -v` before opening a PR.
