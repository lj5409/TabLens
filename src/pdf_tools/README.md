# `src.pdf_tools`

## Overview

PDF inspection, page rasterization, grand-staff system slicing, deterministic CV TAB-string geometry/audit, and vector Guitar Pro 8 book PDF reconstruction tools for the TabLens transcription pipeline.

### Module Layout

- `__init__.py` — Package docstring only (exports no symbols).
- `inspect_pdf.py` — Inspects PDF dimensions, embedded image DPIs, text/vector counts, TOC, and recommends render DPI.
- `render_pages.py` — Rasterizes selected PDF pages to lossless PNGs at native or explicit DPI.
- `cv_primitives.py` — Shared binary ink, 1D run-length, skew estimation, and 2D connected-component primitives.
- `staff_geometry.py` — `BarlineSpan`, `MeasureSpan`, `TabGeometry`, vector/raster `detect_tab_geometry()`, and bar-badge/offset helpers.
- `guide_renderer.py` — Pure visual renderer (`render_guided_system`, `render_guided_bar`, `generate_guided_dir`, `generate_bars_guided_dir`, `compose_review_strips`) with zero CV-auditor imports or blob-count leakage.
- `score_auditor.py` — Independent blind CV & parity auditor (`detect_measure_string_blobs`, optical DP onset/rest/vertical-voice alignment via `inspect.json["bounds"]`, tightened visual exemptions, `check_alphatab_inspect_parity`, human-only `audit_waivers.json` + `stale_waivers`, `audit_track`, `audit_album`).
- `slice_systems.py` — Detects skew, 5-line treble + 6-line TAB staff bands (including 1-system grand staves), pairs grand staves, and slices per-system PNG crops with `systems_manifest.json` (`schema_version: "1.0"`).
- `tab_string_guard.py` — Backward-compatible CLI facade (`guide`, `bars-guide`, `review-strips`, `audit`, `audit-album`, and single-command `gate` with exit codes `0`/`2`/`1`).
- `audit_feedback.py` — Generates `repair_feedback.md` hoisting global blockers (`BARLINE_COUNT_MISMATCH`, `ANALYSIS_SCORE_MISMATCH`, `ALPHATAB_INSPECT_MISMATCH`), auto-exposing `ONSET_SHIFT_LOW` on rest/multi-voice bars, and linking `review_strips/bar_NNN_compare.png`.
- `rebuild_book_pdf.py` — Replaces scanned score pages with repacked vector GP8 PDF pages and hybrid score+photo pages while preserving page count, metadata, and bookmarks.

## Interface

- **PDF Inspection (`inspect_pdf.py`)**:
  - `[inspect_pdf.py:inspect_pdf]` `(pdf_path) -> dict[str, Any]`
  - `[inspect_pdf.py:main]` CLI: positional `[inspect_pdf.py:pdf]`, optional `[inspect_pdf.py:-o/--output]`.
- **Page Rendering (`render_pages.py`)**:
  - `[render_pages.py:parse_page_spec]`, `[render_pages.py:detect_page_native_dpi]`, `[render_pages.py:render_pages]`
  - `[render_pages.py:main]` CLI: positional `[render_pages.py:pdf]`, required `[render_pages.py:-o/--out-dir]`, optional `[render_pages.py:-p/--pages]`, `[render_pages.py:--dpi]`, `[render_pages.py:--prefix]`, `[render_pages.py:--grayscale]`, `[render_pages.py:--manifest]`.
- **System Slicing (`slice_systems.py`)**:
  - Dataclasses: `[slice_systems.py:StaffBand]`, `[slice_systems.py:SystemCrop]`.
  - Functions: `[slice_systems.py:estimate_skew_slope]`, `[slice_systems.py:detect_staff_bands]`, `[slice_systems.py:pair_grand_staves]`, `[slice_systems.py:slice_page_systems]`, `[slice_systems.py:slice_song_pages]`.
  - `[slice_systems.py:main]` CLI: positional `[slice_systems.py:input_dir]`, required `[slice_systems.py:-o/--out-dir]`, optional `[slice_systems.py:--manifest]`, `[slice_systems.py:--printed-offset]`, `[slice_systems.py:--title]`.
- **CV TAB-String Geometry, Guided Rendering & Auditor (`tab_string_guard.py`)**:
  - Constants: `[tab_string_guard.py:STRING_COLORS_HEX]`, `[tab_string_guard.py:STRING_COLORS_RGB]`, `[tab_string_guard.py:MODEL_LABELS]`.
  - Dataclasses: `[tab_string_guard.py:BarlineSpan]`, `[tab_string_guard.py:MeasureSpan]`, `[tab_string_guard.py:TabGeometry]` (method `[tab_string_guard.py:TabGeometry.y_at]`), `[tab_string_guard.py:DigitBlob]`.
  - Functions: `[tab_string_guard.py:detect_tab_geometry]`, `[tab_string_guard.py:render_guided_system]`, `[tab_string_guard.py:detect_measure_string_blobs]`, `[tab_string_guard.py:audit_track]`, `[tab_string_guard.py:audit_album]`, `[tab_string_guard.py:generate_guided_dir]`.
  - `[tab_string_guard.py:main]` CLI (`python -m src.pdf_tools.tab_string_guard`) with required subcommands:
    - `guide`: `--systems-dir`, `--out-dir`, optional `--analysis`.
    - `audit`: `--systems-dir`, `--score-json`, `--analysis`, `--out-json`.
    - `audit-album`: `--album-dir`, `--out-json`, `--out-md`.
- **Vector Book PDF Rebuilder (`rebuild_book_pdf.py`)**:
  - Constants: `[rebuild_book_pdf.py:A4_W]` (`595.276`), `[rebuild_book_pdf.py:A4_H]` (`841.890`), `[rebuild_book_pdf.py:FOOTER_RE]` (`^\d+/\d+$`), `[rebuild_book_pdf.py:BOOK_PAGE_FONT]` (`"helv"`), `[rebuild_book_pdf.py:BOOK_PAGE_SIZE]` (`9.0`), `[rebuild_book_pdf.py:BOOK_PAGE_BASELINE_Y]` (`828.5`).
  - Functions: `[rebuild_book_pdf.py:sha256_file]`, `[rebuild_book_pdf.py:stamp_book_page_number]`, `[rebuild_book_pdf.py:redact_gp8_page_footer]`, `[rebuild_book_pdf.py:extract_track_system_clips]`, `[rebuild_book_pdf.py:compose_repacked_pages]`, `[rebuild_book_pdf.py:compose_hybrid_page]`, `[rebuild_book_pdf.py:build_toc]`, `[rebuild_book_pdf.py:rebuild_book]`.
  - `[rebuild_book_pdf.py:main]` CLI: required `[rebuild_book_pdf.py:--source-pdf]`, `[rebuild_book_pdf.py:--page-map]`, `[rebuild_book_pdf.py:--gp8-dir]`, `[rebuild_book_pdf.py:--output-pdf]`, optional `[rebuild_book_pdf.py:--audit]`, `[rebuild_book_pdf.py:--mirror-pdf]`.

## Invariants

- **PDF Inspection & Rendering (`[inspect_pdf.py:inspect_pdf]`, `[render_pages.py:parse_page_spec]`, `[render_pages.py:detect_page_native_dpi]`, `[render_pages.py:render_pages]`)**: Page indices are 1-based; `parse_page_spec` rejects out-of-range or inverted ranges with `ValueError`. `detect_page_native_dpi` clamps effective DPI to `[min_dpi, max_dpi]` (default `[300, 600]`); `inspect_pdf` recommends `>= 300` DPI and classifies `likely_type` into `scanned_raster`, `raster_with_ocr_or_overlay`, or `vector_or_hybrid`. Rendered PNGs omit alpha (`alpha=False`), zero-pad filenames to `max(3, len(str(len(doc))))` digits, and always close `pymupdf.Document` in `finally`.
- **Staff Detection & System Slicing (`[slice_systems.py:estimate_skew_slope]`, `[slice_systems.py:detect_staff_bands]`, `[slice_systems.py:pair_grand_staves]`, `[slice_systems.py:slice_page_systems]`)**: Skew search scans `[-2.0, +2.0]` degrees on `[::2, ::4]` subsampled interior ink (returning `0.0` if subsampled dimensions `< 100`). Staff bands require 4..7 uniformly spaced horizontal lines (tolerating 1 occluded line); grand-staff pairing pairs adjacent treble+TAB bands within `0 < gap <= round(page_height * 0.088)` and `x_overlap > min_w * 0.65`. Crop filenames follow `{file_prefix}{cur_global:03d}_{page_tag}_s{idx+1}.png`.
- **TAB Geometry & Barline Alignment (`[tab_string_guard.py:TabGeometry.y_at]`, `[tab_string_guard.py:_detect_tab_lines_coarse]`, `[tab_string_guard.py:_refine_tab_lines_linear]`, `[tab_string_guard.py:_detect_barlines]`, `[tab_string_guard.py:detect_tab_geometry]`)**: All 6 TAB strings share one Theil-Sen median slope (`[-2.2, +2.2]` degree skew window) with per-string median intercepts; `string_idx_1based` indexes `1..6` (top to bottom). Raises `ValueError` if no staff group of `>= 4` uniformly spaced lines is found. Emits `HIGH_SPACING_STD` when `spacing_std >= 2.0px`; emits `BARLINE_COUNT_MISMATCH` (`barline_count_match=False`) if detected measure count differs from `expected_bar_count`, assigning `bar_number = bar_start + idx` only when `bar_start` is provided and `barline_count_match` is `True`.
- **Digit Blob & Shift Audit Classification (`[tab_string_guard.py:detect_measure_string_blobs]`, `[tab_string_guard.py:_extract_bar_json_strings]`, `[tab_string_guard.py:_evaluate_shift_candidates]`, `[tab_string_guard.py:audit_track]`, `[tab_string_guard.py:audit_album]`)**: Excludes measure horizontal margins and `tab_clef_end_x`; extracts non-line blobs per string `1..6` and classifies confidence as `"strong"` or `"weak"` by top/bottom ink counts, vertical extent, and horizontal overlap. Excludes rest beats and omits `tie_end` notes from `attack_strings` (while retaining them in `all_strings`). Systems with `barline_count_match=False` emit `MEDIUM` (`BARLINE_COUNT_MISMATCH`); missing JSON bars emit `HIGH` (`MISSING_BAR_IN_JSON`); global/partial ±1 string shift candidates, simultaneous `extra_json` + `missing_strong`, high-count/low-ink extras, or strong missing blobs classify as `HIGH`, otherwise `MEDIUM` or `OK`. `analysis.json` must contain a list under `"systems_map"`.
- **Book PDF Composition (`[rebuild_book_pdf.py:redact_gp8_page_footer]`, `[rebuild_book_pdf.py:compose_repacked_pages]`, `[rebuild_book_pdf.py:compose_hybrid_page]`, `[rebuild_book_pdf.py:rebuild_book]`)**: Page kinds must be in `{"original_keep", "hybrid_score_plus_photo", "score"}` (else `ValueError`). `compose_repacked_pages` raises `ValueError` if extracted system count or `first_bar` sequence diverges from `book_pages`. Footer redaction targets only `^\d+/\d+$` words with `y0 > 760` and `x0 > 450` while preserving vector art and images (`PDF_REDACT_IMAGE_NONE`, `PDF_REDACT_LINE_ART_NONE`). Output pages are A4 (`595.276 x 841.890` pt) with centered 9 pt Helvetica page numbers at `y = 828.5` pt and saved with `garbage=4, deflate=True`.

## Side Effects

- **PDF & Image Reads (`[inspect_pdf.py:inspect_pdf]`, `[render_pages.py:render_pages]`, `[slice_systems.py:slice_page_systems]`, `[tab_string_guard.py:detect_tab_geometry]`, `[tab_string_guard.py:audit_track]`, `[rebuild_book_pdf.py:rebuild_book]`)**: Opens PDFs via `pymupdf.open`, images via `PIL.Image.open`, JSON manifests/scores/analyses via UTF-8 reads, and probes Windows/Linux TrueType font paths in `[tab_string_guard.py:_load_font]`.
- **Filesystem Writes & Cleanup (`[render_pages.py:render_pages]`, `[slice_systems.py:slice_song_pages]`, `[tab_string_guard.py:render_guided_system]`, `[tab_string_guard.py:generate_guided_dir]`, `[tab_string_guard.py:audit_album]`, `[rebuild_book_pdf.py:rebuild_book]`)**: Creates output parent directories (`mkdir(parents=True, exist_ok=True)`), writes rendered page PNGs, system crop PNGs, color-coded guided PNGs, JSON/Markdown reports, manifests, and rebuilt PDFs (optionally mirroring via `shutil.copy2`). `[slice_systems.py:slice_song_pages]` deletes existing `sys_*.png` files in `out_dir` before writing new crops.
- **In-Memory PDF Mutation (`[rebuild_book_pdf.py:stamp_book_page_number]`, `[rebuild_book_pdf.py:redact_gp8_page_footer]`, `[rebuild_book_pdf.py:compose_repacked_pages]`, `[rebuild_book_pdf.py:compose_hybrid_page]`)**: Mutates `pymupdf.Page` and `pymupdf.Document` objects in place with text insertions, redactions, and vector page placements.
- **Console I/O (`[inspect_pdf.py:main]`, `[render_pages.py:main]`, `[slice_systems.py:main]`, `[tab_string_guard.py:main]`, `[rebuild_book_pdf.py:main]`)**: Prints JSON summaries, progress counts, and audit totals to stdout.

## Verification

- Run: `python -m unittest discover -s tests -v`
