---
name: tablens
description: Use when converting guitar tablature scans, tab images or tab PDFs into native Guitar Pro 8 (.gp) files, rebuilding pure-vector HD PDF editions of scanned tab books, extracting book tracklists/tunings, or visually auditing generated Guitar Pro scores against source scans.
---

<!--
Copyright (c) 2026 TabLens contributors
SPDX-License-Identifier: LicenseRef-MITNC-1.1
Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
-->
# TabLens — Guitar Tab → Guitar Pro 8

Mechanically verified workflow for turning scanned or vector guitar tablature (multi-voice fingerstyle scores) into native **Guitar Pro 8 (`.gp`)** files using the toolchain in `<toolchain_root>`. Detailed GP8 notation quirks, human waiver schema, and Stage 6 book PDF rebuild instructions live in [`docs/WORKFLOW_REFERENCE.md`](docs/WORKFLOW_REFERENCE.md).

## 0. First Run (Once per Machine)

1. Configure machine-local paths and credits (never hardcode personal paths or names in the repo):
   ```bash
   python tools/tablens_setup.py init
   python tools/tablens_setup.py doctor
   ```
   Required config keys: `toolchain_root`, `workspace_root`, `output_dir`, `tabber` (`<Name> w/ <Model>`), `model`, `gp8_exe`.
2. Bootstrap the Guitar Pro 8 template once from an empty score saved in GP8 as `seed.gp`:
   ```bash
   python tools/tablens_setup.py bootstrap-template --from <path/to/seed.gp>
   ```
3. Run all commands below from `<toolchain_root>` using the project venv (`pillow`, `numpy`, optional `pymupdf`) and `npm ci --prefix tools/alphatab_verify`.

## Golden Rules (Non-Negotiable Quality Gates)

1. **Flagship vision model for production TAB reading**: Never downgrade to a low-precision model for production 6-line TAB transcription (reference: `Gemini Neon`, `100.00%` PDF-verified F1 on *Intuite*, `99.18%` dedup-ref F1 on *Like A Star*, `0.00%` string shift). Lightweight models still suffer high polyphonic rhythm-shift rates even with color guides.
2. **Color-coded system guides + deterministic blind gate**:
   - Never transcribe dense 6-line TAB from raw monochrome crops. Feed only `systems_guided/sys_NNN_guided.png` during Stage 2; generate 1-bar comparison strips (`review_strips/bar_NNN_compare.png`) **on demand** in Stage 4 for flagged bars only.
   - **HARD ANTI-CV-GAMING RULE**: `score_auditor` / `tab_string_guard` is strictly an independent blind auditor, **never** a transcription input. Never call `detect_measure_string_blobs()` to harvest notes, never guess rhythm via x-coordinate fitting instead of reading treble stems/beams/rests, never inject fake/dangling `/l` or `/s` slides or split `AH` pairs (`4 <16>`) to silence flags, and **NEVER create or edit `audit_waivers.json`** (human-only).
3. **Real Guitar Pro 8 is the Stage 5 ground truth**: `alphaTab` ignores GPIF harmonic base pitches and displays tied `<Fret>0</Fret>` harmonics as `(0)`. Every score with non-12th-fret harmonics, artificial harmonics, or `8va` must be verified in real GP8. If GUI control is unavailable, explicitly report the file as *unverified in GP8*.
4. **Tabber credit & repo hygiene**: Always set `meta.tabber` from config. Never commit personal paths, personal names, copyrighted scans, or GP8 binaries.

## Toolchain Overview

| Component | Path | Purpose |
|---|---|---|
| PDF & system slicer | `src/pdf_tools/` (`inspect_pdf.py`, `render_pages.py`, `slice_systems.py`) | Native-DPI PNG rendering and grand-staff slicing (`systems_manifest.json` + vector PDF support) |
| Visual guides & strips | `src/pdf_tools/guide_renderer.py` (via `tab_string_guard.py`) | Pure visual 6-color `systems_guided/`, on-demand `bars_guided/`, and stacked `review_strips/` |
| Blind CV auditor & gate | `src/pdf_tools/score_auditor.py`, `tab_string_guard.py`, `audit_feedback.py` | Optical DP alignment (`inspect.json` bounds), rest/voice checks, parity checks, single-command `gate` |
| Grid shorthand & GP8 compiler | `src/gp_builder/` (`grid_shorthand.py`, `validator.py`, `assemble.py`, `compiler.py`) | Pure-stdlib 1-line-per-voice DSL (`check`/`convert`/`patch`), `--analysis` validator, `.gp` compiler |
| Headless verifier | `tools/alphatab_verify/verify_render.mjs` | Fast `.gp` round-trip `inspect.json` + `bounds` (`--no-full-svg`) and discrete `--bars --bar-crops` |
| Offline evaluator | `src/eval/benchmark.py` | Blind Exact/Technique/Multiset F1, shift rate, fault-exposure recall, weighted token cost |

## Six-Stage Workflow

### Stage 1 — Index, Slice, and Generate System Guides Only
1. Inspect source PDF/images (`inspect_pdf.py`), build `work/<Album>/album_index.json`, and render score pages at native DPI (≥ 300 DPI for vector PDFs).
2. Slice every grand staff into `systems/sys_NNN_pPP_sS.png` + `systems_manifest.json` (`slice_systems.py`).
3. Create `analysis.json` with `musical_setup` (tuning, capo, **`capo_impacts_notation`** explicit when `capo > 0`, counted printed key signature, time signature, tempo) and `systems_map` (recording double barlines `||`, `display_bar_start: 0` if pickup is `m.0`, and multi-bar `CIV` spans).
4. Generate **only** `systems_guided/` (do **not** pre-generate `bars_guided/`):
   ```bash
   python -m src.pdf_tools.tab_string_guard guide \
     --systems-dir work/<Album>/<slug>/systems \
     --out-dir work/<Album>/<slug>/systems_guided \
     --analysis work/<Album>/<slug>/analysis.json
   ```
   Spot-check 1–2 guided PNGs for clean alignment and 100% barline count match.

### Stage 2 — Chunked Transcription (Systems-Only Input)
- For scores > 30 bars, split on clean phrase boundaries (~18–26 bars / 6–9 systems per chunk) and transcribe in parallel.
- Feed **only** `systems_guided/sys_NNN_guided.png` to the transcription worker.
- Author dense multi-voice chunks in `grid_shorthand` DSL (`src/gp_builder/GRID_SHORTHAND.md`).
- **Mandatory rules**:
  - String `1` = top/highest TAB line … `6` = bottom/lowest. Cross-check every TAB fret against treble noteheads/accidentals.
  - Whenever `capo > 0`, **explicitly declare `capo_impacts_notation: true|false`** after checking whether the printed staff is sounding pitch or capo-relative.
  - `ah<offset>` takes the **relative overtone offset** (`12`, `7`, `5`), never the absolute touch fret (`3:4ah12` → `4 <16>`). Write bare `/s` or `/l` slides (`1:2/s` then `1:5`). Use `~1:0~` on middle beats of sustained tie chains.
  - Voice `"0"` = upper stems, `"1"` = lower stems; every voice must sum exactly to bar duration with zero same-string cross-voice unisons.
  - Repeat multi-bar markings (`CIV`, `8va`) on every bar of the span. See [`docs/WORKFLOW_REFERENCE.md`](docs/WORKFLOW_REFERENCE.md) for GP8 arpeggio/fermata/harmonic quirks.

### Stage 3 — Fast Per-Chunk Mechanical Check
Validate each chunk without full-song PNG rendering:
```bash
python -m src.gp_builder.grid_shorthand check work/<Album>/<slug>/<chunk>.grid.txt --chunk-mode
python -m src.gp_builder.grid_shorthand convert work/<Album>/<slug>/<chunk>.grid.txt \
  -o work/<Album>/<slug>/<chunk>.json --chunk-mode
```
Fix all duration, onset, unison, tie, HOPO, and dangling-slide errors until exit code `0`.

### Stage 4 — Single-Command Gate & Localized Patch Loop (Max 3 Rounds)
Run the unified `gate` command (assembles chunks, validates against `analysis.json`, compiles `.gp`, runs Pass 1 `verify_render.mjs --no-full-svg`, runs blind `score_auditor` + `audit_feedback`, and auto-generates `review_strips/bar_NNN_compare.png` for flagged bars only):
```bash
python -m src.pdf_tools.tab_string_guard gate \
  --chunks-dir work/<Album>/<slug> \
  --systems-dir work/<Album>/<slug>/systems \
  --analysis work/<Album>/<slug>/analysis.json \
  --work-dir work/<Album>/<slug>
```
- **Exit `0`**: `0 HIGH / 0 MEDIUM / 0 SHIFT` and zero global mismatches — proceed to Stage 5.
- **Exit `1`**: Fix `assemble`/`validate`/`compile`/Node error from stderr and re-run.
- **Exit `2`**: Read `repair_feedback.md` and **only** the linked `review_strips/bar_NNN_compare.png` images. Fix global blockers (`BARLINE_COUNT_MISMATCH`, `ANALYSIS_SCORE_MISMATCH`, `ALPHATAB_INSPECT_MISMATCH`) first, then write a minimal patch DSL for flagged bars and apply with:
  ```bash
  python -m src.gp_builder.grid_shorthand patch \
    work/<Album>/<slug>/<slug>_full.json work/<Album>/<slug>/patch_r1.grid.txt \
    --allow-bars <flagged_bars> -o work/<Album>/<slug>/<slug>_full.json
  ```
  Re-run `gate --score-json work/<Album>/<slug>/<slug>_full.json ...` (cap at **3 rounds**; report any residual engraving quirks to the user — never create `audit_waivers.json`).

### Stage 5 — Real Guitar Pro 8 Ground-Truth Verification (Mandatory)
1. Open the finished `.gp` in Guitar Pro 8 (`<gp8_exe> --open "<path>"`, one window at a time) and confirm zero corruption dialogs.
2. Press `F4` (Check Bar Duration) and confirm all bars are filled.
3. Visually verify key signature, capo header, status-bar sounding pitch, `meta.tabber`, arpeggio arrow directions, multi-bar markings (`CIV`), harmonics, `8va`, slides, grace notes, and fermatas.
4. Close Guitar Pro 8 cleanly with no stray processes or temp PDFs left behind.

### Stage 6 (Optional) — Pure-Vector HD Book PDF Rebuild
See [`docs/WORKFLOW_REFERENCE.md`](docs/WORKFLOW_REFERENCE.md#4-stage-6-optional--pure-vector-hd-book-pdf-rebuild) for `page_map.json`, exact `systems_layout` GP8 export, and `rebuild_book_pdf.py`.
