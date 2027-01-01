<!--
Copyright (c) 2026 TabLens contributors
SPDX-License-Identifier: LicenseRef-MITNC-1.1
Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
-->
# TabLens Workflow Reference (On-Demand Details)

Detailed notation quirks, Guitar Pro 8 invariants, human-only waiver specifications, and optional Stage 6 book rebuild procedures moved out of `SKILL.md` to keep routine agent context compact.

## 1. Guitar Pro 8 Harmonics & `Ottavia` Rules (Verified in GP8 v8.0.0)

- **Compiler invariant**: GP8 computes harmonic overtones *on top of* `Midi` / `ConcertPitch` / `TransposedPitch`. Therefore `compiler.py` emits `<Fret>0</Fret>` + open-string base pitch for natural harmonics, the fretted base pitch for artificial/tap/pinch/semi harmonics, and normalizes integer `<HFret>3</HFret>` to `<HFret>3.2</HFret>` (GP8 ignores integer `3`).
- **Authoring**: Write the printed fret with `"harmonic": "natural"` or `{"type": "artificial", "fret": N}` (in `grid_shorthand`: `1:<12>`, `1:<3.2>`, or `1:2ah12`). Always pass the **relative overtone offset** (`12`, `7`, `5`) to `ah<offset>` — never the absolute touch fret (`3:4ah12` renders as `4 <16>`).
- **Harmonic pitch physics (settled)**:
  - Natural 12th-fret harmonic = open string + 1 octave (`2f`); fret 7 = octave + fifth; fret 5 = 2 octaves; fret 4 = 2 octaves + major third.
  - Artificial harmonic ("press fret N, touch N+12") = pressed note + 1 octave (`base + 12`), including open-string `0 <12>` (open string + 1 octave, **not** +2). Never alter `0 <12>` as an octave-low bug.
- **`<Ottavia>8va</Ottavia>`**: Purely visual in GP8 — shifts staff noteheads down an octave without changing playback pitch.
- **Tied natural harmonics in alphaTab vs GP8**: Tied natural harmonics serialized with `<Fret>0</Fret> + <HFret>N</HFret> + <Tie>` render cleanly as `(<N>)` in real GP8 while `alphaTab` displays `(0)` — this is a harmless `alphaTab` display difference.
- **Decoupled pitches** (behind-the-fret / behind-the-nut picking): Use `note.pitch_override` (written treble-staff pitch) while keeping `<Fret>` and `<String>` verbatim on TAB.

## 2. GP8 Direction, Offset & Multi-Bar Marking Rules

- **Arpeggio arrows**: Upward pitch roll (`↑`, low→high) is `"arpeggio": "down"`; downward (`↓`) is `"up"`.
- **Fermata offsets**: Expressed in **quarter-note beats** (`"0/1"` = beat 1), not whole-note fractions.
- **Swing feel**: Set `"triplet_feel": "Triplet8th"` on the starting bar (persists across subsequent bars).
- **Slides & bends**: Slide-in from below is `"slide": "into_from_below"`; legato slide is `"slide": "legato"`. In `grid_shorthand`, write bare `/s` or `/l` without a target fret (`1:2/s` then `1:5` — never `/s5`). Bends use GP8 hundredths of a tone (`50` = half step).
- **Rubato / missing BPM**: Choose a natural playable default (72–80 for ballads, 96–120 for grooves) and report it.
- **Final bar double barline**: Never set `"double_bar": true` on the final bar unless a thin-thin barline is explicitly intended (it overrides GP8's automatic final thin-thick barline).
- **Multi-bar source markings (`CIV` / barre / spanning brackets)**:
  - GP8/GPIF cannot draw horizontal spanning rules across bars. Repeat the label (`CIV`, `8va`, `let ring`, etc.) on the first beat of **every** bar the source rule covers.
  - Record spans in `analysis.json` (e.g., `"civ_barre_spans": [{"bars": "5-6", "text_bar": 5}]`) and verify label count equals span length after assembly.
  - `CIV` = cejilla/barre at fret 4 (typically strings 1–2); artificial harmonics on other strings are not covered by the barre.

## 3. Human-Only `audit_waivers.json` Specification

`audit_waivers.json` is strictly **human-authored**. Agents MUST NEVER create, edit, or append entries to `audit_waivers.json` to silence CV audit alerts.

- **Location**: `<work_dir>/audit_waivers.json` (auto-loaded by `tab_string_guard gate` if present, or passed via `--waivers`).
- **Schema**:
  ```json
  {
    "waivers": [
      {
        "bar": 12,
        "rule_code": "MISSING_STRING_BLOB",
        "string": 5,
        "score_bar_sha256": "<64-char hex from score_analysis.compute_bar_canonical_hash>",
        "reason": "Human verified print smudge on source scan"
      }
    ]
  }
  ```
- **Scope & invalidation**:
  - Only bar/string-level rules may be waived; global structural blockers (`BARLINE_COUNT_MISMATCH`, `ANALYSIS_SCORE_MISMATCH`, `ALPHATAB_INSPECT_MISMATCH`) are never waivable.
  - Every waiver is bound to `score_bar_sha256`. Editing a waived bar invalidates its waiver immediately, records it in `string_audit.json["stale_waivers"]`, and re-activates the finding.
  - When all findings in a bar are waived, `bar["severity"] = "WAIVED"` and the bar is excluded from `summary.high_count` / `medium_count` / `shift_candidate_count`.

## 4. Stage 6 (Optional) — Pure-Vector HD Book PDF Rebuild

When replacing scanned score pages in a full tab book with crisp vector GP8 exports while preserving exact page count, covers, TOC, photo pages, and hybrid insets:

1. Build `work/<Album>/pdf_rebuild/page_map.json` (one entry per PDF page: `original_keep`, `score`, or `hybrid_score_plus_photo` with safe split coordinates).
2. Compile exact-layout print `.gp` files (`layout.systems_layout` matching original bars per system, `layout.hide_page_footer: true`) and export pure-vector PDFs from Guitar Pro 8.
3. Always verify the full export destination path in Guitar Pro 8 (GP8 remembers the last export directory).
4. Run `python -m src.pdf_tools.rebuild_book_pdf --source-pdf ... --page-map ... --gp8-dir ... --output-pdf ...` and visually audit the rebuilt pages.

## 5. Repository Hygiene (for Contributors)

- Keep all generated artifacts (scans, crops, renders, `.gp` outputs) outside the repository or inside git-ignored directories (`workspace/`, `output/`, `src/gp_builder/template/`).
- `src/gp_builder/template/` is bootstrapped locally from the user's own GP8 installation via `tools/tablens_setup.py bootstrap-template` and is never committed.
- Never commit absolute local paths, personal names, copyrighted scans, `.gps` stylesheets, or proprietary binaries. Use synthetic fixtures (`tests/smoke_fingerstyle.json`) for automated tests.
