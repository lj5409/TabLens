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

End-to-end, mechanically verified workflow for turning scanned / photographed guitar tablature
(multi-voice acoustic fingerstyle scores are the main target) into genuine, playable
**Guitar Pro 8 (`.gp`)** files — and optionally pure-vector HD PDF editions — using the toolchain
in this repository (`<toolchain_root>` = the folder that contains `src/` and `tools/`).

Everything that is machine-specific (paths, your name, your Guitar Pro 8 install, your stylesheet)
lives in **your own config file**, never in the repository. See "0. First Run" below.

---

## 0. First Run (do this once, before any transcription)

1. Ask the user for the values below and store them with the setup helper — never hardcode them:

   | Question | Config key | Default |
   |---|---|---|
   | Where is the TabLens toolchain? | `toolchain_root` | this repository |
   | Where do my tab projects live (scans, crops, intermediates)? | `workspace_root` | `<repo>/workspace` |
   | Where should finished `.gp` files be delivered? | `output_dir` | `<repo>/output` |
   | What should the score credit read? (e.g. `Jane Doe w/ Gemini Neon`) | `tabber` | ask |
   | Which model name should be credited? | `model` | ask |
   | Where is Guitar Pro 8 installed? | `gp8_exe` | auto-detect on Windows |

   ```bash
   python tools/tablens_setup.py init          # interactive, stores the answers
   python tools/tablens_setup.py show           # print the resolved configuration
   python tools/tablens_setup.py set tabber "Jane Doe w/ Gemini Neon"
   ```

2. Check the environment: `python tools/tablens_setup.py doctor`
   (Python ≥ 3.12, Pillow, NumPy, PyMuPDF for PDF input, Node.js + the bundled npm deps, Guitar Pro 8).

3. Bootstrap the Guitar Pro 8 template once (this is the only step that needs a GUI app):
   - In Guitar Pro 8 create a new empty score, save it as `seed.gp` somewhere.
   - `python tools/tablens_setup.py bootstrap-template --from <path/to/seed.gp>`
   - The compiler copies the template (score views, stylesheet binaries) out of that `.gp`;
     no Guitar Pro data is redistributed with this repository.
   - Optional: apply your own `.gps` stylesheet in Guitar Pro 8
     (`Stylesheet -> Options -> Load Style...`), save the score again and re-run the command,
     or pass `--style-gps <path>` to keep a reference copy next to the template.

4. Everything below assumes `cd <toolchain_root>` and uses `python` from the project venv
   (create one with `python -m venv .venv` and `pip install pillow numpy pymupdf`).

---

## Golden Rules (non-negotiable quality gates)

1. **Vision model quality gate (never downgrade for TAB reading)**
   - Never use a low-precision / medium-effort vision model for 6-line TAB transcription or visual diffing.
   - Reference benchmark (752 bars, *Crayons*): a medium-effort Gemini model suffered a **9.39 %**
     TAB string-row shift rate (40/426 bars shifted ±1 string, dozens of dropped inner notes and
     rhythm errors) versus **0.31 %** (1/326 bars) for a flagship high-precision model — ~**30× worse** —
     and when the weaker model performed the visual self-diff it repeatedly failed to notice its own
     ±1 line vertical offset.
   - Use the **highest-precision vision model available to you** (reference implementation:
     `Gemini Neon`; `MiniMax M3.1 Flash` was independently validated and produced a note-for-note
     identical result on a 94-bar score). The model is *not* the safety net — gates 2 and 3 are.

2. **Color-coded string-guided crops + deterministic CV string audit (mandatory)**
   - Never read a dense 6-line TAB from raw monochrome crops.
   - Stage 1 always runs `src/pdf_tools/tab_string_guard.py guide` to produce skew-compensated
     **color-coded `1–6` guided system PNGs** (`systems_guided/sys_NNN_guided.png`:
     Red=1, Orange=2, Green=3, Cyan=4, Blue=5, Purple=6, bold `1–6` labels on both margins and
     internal barlines + bar-number headers). Transcribe and diff against *these*.
   - Stage 3 and Stage 4 always run `tab_string_guard.py audit` (or `audit-album`) and require
     **`0 HIGH / 0 MEDIUM / 0 SHIFT`** before Stage 5.
   - Known false-positive sources (judge them by eye, do not "fix" them):
     diamond-shaped artificial-harmonic note heads, and narrow digits (`1`, `4`, `7`) lost by the
     blob detector at low source resolution.

3. **Ground truth is real Guitar Pro 8, never alphaTab alone**
   - `alphaTab` computes harmonic staff pitches from `stringTuning + HarmonicFret` and ignores
     GPIF `Midi` / `ConcertPitch` / `TransposedPitch`, so it **cannot** detect GP8 harmonic
     pitch-offset or enharmonic-spelling bugs. Every score containing non-12th-fret harmonics,
     artificial harmonics or `8va` must be checked in real Guitar Pro 8.
   - Stage 5 needs GUI control of Guitar Pro 8 (Computer Use / GUI automation). If the agent cannot
     drive a GUI, say so explicitly and deliver the file as *unverified in GP8* — do not claim a
     ground-truth check that did not happen.

4. **Tabber credit on every score**
   - `meta.tabber` = `<Your Name> w/ <Model Name>` (values from the config: `tabber`, `model`).
   - Guitar Pro 8 renders `<Tabber>` on page 1 (right aligned) and stores it in Score Information.

5. **Never bake personal data into the repository**
   - No absolute user paths, no personal names, no copyrighted scan content, no user stylesheet
     binaries. Ship only the skill, the toolchain and synthetic test fixtures.

---

## Toolchain overview

| Component | Path (relative to `<toolchain_root>`) | Purpose |
|---|---|---|
| PDF inspection & system slicer | `src/pdf_tools/` (`inspect_pdf.py`, `render_pages.py`, `slice_systems.py`) | Native-DPI PNG rendering, skew-compensated grand-staff + TAB system cropping |
| CV TAB-string guard & guided crops | `src/pdf_tools/tab_string_guard.py` (`guide`, `audit`, `audit-album`) | 6-line TAB geometry, barline detection, color-coded guided PNGs, per-measure per-string ink-occupancy auditor |
| Pure-vector book PDF rebuilder | `src/pdf_tools/rebuild_book_pdf.py` | Rebuilds a scanned tab book with GP8-exported vector score pages, 1-to-1 page mapping, bookmarks |
| GP8 validator & compiler | `src/gp_builder/` (stdlib Python only) | Rational rhythm/music validator, native GP8 `.gp` builder, chunk merger (`assemble.py`), `GP8_SCHEMA.md` |
| Headless verifier & renderer | `tools/alphatab_verify/verify_render.mjs` | Fast offline `.gp` round-trip check + per-system PNG rendering (Node + `@coderline/alphaTab` + `@resvg/resvg-js`) |
| Setup / bootstrap helper | `tools/tablens_setup.py` | `init`, `show`, `set`, `bootstrap-template`, `doctor` |
| Ground-truth desktop app | `<gp8_exe>` (Guitar Pro 8) | Final open check (`--open`), `F4` Check Bar Duration, harmonic/8va ground truth, PDF export |

---

## Six-stage workflow

### Stage 1 — Book indexing, lossless system slicing, color-coded guided crops
1. Inspect the source (page count, vector vs scanned, effective DPI, PDF-page vs printed-page offset,
   TOC, legend, photo pages, commentary pages).
2. Extract the tracklist into `work/<Album>/album_index.md` + `album_index.json`
   (track #, title, page range, tuning 6→1, capo, key, time signature, tempo markings, bar count, footnotes).
3. Render the score pages at native DPI (≥ 300 DPI for vector PDFs) and slice every grand staff
   (standard notation + TAB together) into padded per-system PNGs
   (`work/<Album>/<track_slug>/systems/sys_NNN_pPP_sS.png` + `systems_manifest.json`).
4. **Visually inspect the crops** for clipped chord names, bar numbers, slurs, H/P/SL/Gliss/bend
   marks, repeat signs, voltas, footnotes.
5. **Generate the color-coded `1–6` guided PNGs immediately**:
   ```bash
   python -m src.pdf_tools.tab_string_guard guide \
     --systems-dir work/<Album>/<track_slug>/systems \
     --out-dir work/<Album>/<track_slug>/systems_guided \
     --analysis work/<Album>/<track_slug>/analysis.json
   ```
   Spot-check 1–2 guided PNGs for pixel-exact alignment and a 100 % barline count match.
6. **Never assume the key signature from the tuning name** — count the printed sharps/flats on the
   treble staff at high resolution (Open D6 can be written in 3 sharps, `Eb Ab C G Bb C` in 4 flats…).

### Stage 2 — Chunked transcription with dual-channel cross-checking
- For scores over ~30 bars, split on clean phrase boundaries (prefer zero cross-barline ties,
  ~18–26 bars / 6–9 systems per worker) and transcribe chunks in parallel.
- Always feed `systems_guided/sys_NNN_guided.png` to the transcription worker.
- Schema & notation rules (full reference: `src/gp_builder/README.md`, `schema.json`, `GP8_SCHEMA.md`):
  - **String numbering**: `1` = top TAB line (thinnest/highest) … `6` = bottom TAB line; the compiler
    maps to GP8's inverted GPIF index automatically.
  - **Capo & written notation**: books usually write both staff and TAB relative to the capo
    (`0` = open at capo). Set `track.tuning` to the open un-capo'd pitches, `track.capo` to the capo
    fret, `track.capo_impacts_notation` to `false` to display the written key while playing at the
    true capo pitch (set `true` when the book engraves the staff at sounding pitch — verify which
    one the source does before choosing).
  - **Dual-channel pitch verification (mandatory)**: cross-check every TAB fret+string against its
    staff notehead and accidental; never guess blurry digits; zoom in when staff and TAB disagree
    (watch for print typos).
  - **Polyphony & stems**: Voice `"0"` = upper stems (melody), `"1"` = lower stems (bass/thumb),
    `"2"` only when a third sustained line cannot share 0/1. Every voice must sum exactly to the
    bar duration; never place the same string+fret unison in two voices on one beat.
  - **GP8 harmonic & `Ottavia` rules (empirically verified in GP8 v8.0.0)**:
    - **Compiler invariant**: GP8 computes the harmonic overtone *on top of* `Midi`/`ConcertPitch`/
      `TransposedPitch`, so `compiler.py` **must** emit `<Fret>0</Fret>` + the open-string base pitch
      for natural harmonics, the fretted base pitch for artificial/tap/pinch/semi harmonics, and
      normalize integer `<HFret>3</HFret>` to `<HFret>3.2</HFret>` (GP8 ignores integer `3`).
    - **JSON authoring**: write the printed fret with `"harmonic": "natural"` /
      `{"type": "artificial", "fret": N}`; the compiler handles the rest.
    - **Harmonic pitch physics (settled — do not re-derive)**: a 12th-fret natural harmonic sounds
      **one octave above the open string** (2f; fret 7 = octave + fifth, fret 5 = two octaves,
      fret 4 = two octaves + major third), and the standard artificial harmonic "press fret N, touch
      fret N+12" sounds **one octave above the pressed note** (`base + 12` semitones). Therefore the
      compiler's `base + 12` rendering is correct for *every* printed A.H. case, including the
      open-string `0 <12>` (open string + 1 octave, **not** + 2). Never "fix" an open-string
      `0 <12>` as an octave-low error.
    - **`<Ottavia>8va</Ottavia>`**: purely visual in GP8 — shifts staff noteheads down an octave
      without altering playback pitch.
    - **Special decoupled pitches** (behind-the-fret / behind-the-nut picking): use
      `note.pitch_override` (written treble-staff pitch) while keeping `<Fret>`/`<String>` verbatim.
  - **Other GP8-specific direction & offset quirks (verified live)**:
    - Upward arpeggio roll (`↑`, low→high) is `"arpeggio": "down"`; downward (`↓`) is `"up"`.
    - Fermata `offset` is in **quarter-note beats** (`"0/1"` = beat 1), not whole-note fractions.
    - Swing feel: `"triplet_feel": "Triplet8th"` on the starting bar (persists).
    - Glissando slide-in from below: `"slide": "into_from_below"`; legato slide: `"slide": "legato"`.
    - Bend / choke: `note.bend` in GP8 hundredths of a tone (`50` = half step).
    - Tempo: if the book prints `Rubato` or no BPM, choose a natural playable default
      (72–80 ballads, 96–120 grooves) and report the choice.
  - **Multi-bar source markings (CIV / barre / brackets) — repeat the label on EVERY bar of the span**:
    - Printed books draw a barre as `CIV` **plus a horizontal rule across the bars it covers**
      (e.g. `CIV` over bars 5–6). **GP8/GPIF cannot draw such a spanning rule** and the compiler has
      no barre (`Barre` / cejilla) note property, so a label placed only on the first bar of a span
      silently drops the "keep barring" information from every following bar.
    - **Rule**: attach the same text to the first beat of **every** bar the source rule covers
      (bars 5 *and* 6 both get `CIV`). Same logic for any other multi-bar marking (section
      brackets, `8va`/`8vb` brackets, `tacet`/repeat spans, `let ring` continuations).
    - **Record the spans** in `analysis.json` (e.g. `"civ_barre_spans": [{"bars": "5-6", "text_bar": 5}]`)
      and **verify the label count equals the span length** after assembling.
    - **`CIV` semantics**: `C` = cejilla/barre, the Roman numeral = the barred fret (`CIV` = index
      finger barring fret 4, normally strings 1–2). Artificial harmonics (`A.H.`, e.g. `6 <18>`,
      `4 <16>`, `0 <12>`) are fretted on their **own** strings and are **not** covered by that barre.
  - **Acoustic sound & layout**: default to GP8 RSE Steel Guitar and set `layout.bars_per_line` to
    match the book (usually 3–5).

### Stage 3 — Mandatory per-chunk mechanical + visual diff loop
Before reporting a chunk done:
```bash
python -m src.gp_builder validate --chunk-mode work/<Album>/<track_slug>/<chunk>.json
python -m src.gp_builder build work/<Album>/<track_slug>/<chunk>.json -o work/<Album>/<track_slug>/<chunk>.gp
node tools/alphatab_verify/verify_render.mjs work/<Album>/<track_slug>/<chunk>.gp --out-dir <render_dir> --bars-per-row 4
```
Then compare **every** rendered system PNG against the corresponding guided PNG and fix every
fret, string, rhythm, tie, H/P, slide, bend, arpeggio, staccato, tuplet, repeat, volta and fermata
discrepancy until zero remain.

### Stage 4 — Assembly, CV string gate, cross-chunk consistency audit
1. Merge chunks: `python -m src.gp_builder.assemble <chunk1> <chunk2> … -o <slug>_full.json`.
2. `meta.tabber` set from the config; `python -m src.gp_builder validate` → 0 errors, 0 warnings,
   0 cross-voice same-string unisons.
3. **Deterministic CV string audit (hard gate)**:
   ```bash
   python -m src.pdf_tools.tab_string_guard audit \
     --systems-dir work/<Album>/<track_slug>/systems \
     --score-json work/<Album>/<track_slug>/<slug>_full.json \
     --analysis work/<Album>/<track_slug>/analysis.json \
     --out-json work/<Album>/<track_slug>/string_audit.json
   ```
   Resolve every `HIGH`/`MEDIUM` flag until the report says **`0 HIGH / 0 MEDIUM / 0 SHIFT`**
   (known false positives are listed in Golden Rule 2 — record the judgement for each one).
4. Audit recurring sections (verses, choruses, interludes) so unintended voicing differences are
   harmonized while genuine musical variations stay faithful.
5. Build the final `.gp` and run the full-score `verify_render.mjs` round-trip check.

### Stage 5 — Real Guitar Pro 8 ground-truth verification (mandatory)
1. Open the finished `.gp` in Guitar Pro 8 (`<gp8_exe> --open "<path>"`, one window at a time).
2. Confirm zero open/corruption dialogs.
3. Press `F4` (Check Bar Duration) and confirm all bars are filled
   (`检验完成，全部小节已填满。` in the Chinese UI).
4. Visually check key signature, capo header, status-bar sounding pitch, the tabber credit,
   arpeggio arrow direction, multi-bar markings (e.g. `CIV` on **both** bars of every span) and
   every special technique (harmonics, `8va`, slides, grace notes, fermatas).
5. Close Guitar Pro 8 cleanly; leave no `GuitarPro` process and no temporary export PDF behind.

### Stage 6 (optional) — Pure-vector HD book PDF rebuild
When the user wants the scanned score pages replaced by crisp vector GP8 pages while keeping the
book's exact page count, covers, TOC, photo pages and hybrid insets:
1. Build `work/<Album>/pdf_rebuild/page_map.json` (one entry per PDF page:
   `keep_original` / `replace_score` / `hybrid_score_photo` with a safe split coordinate).
2. Compile exact-layout print `.gp` files (`layout.systems_layout` matching the original bars per
   system, `layout.hide_page_footer: true`) and export pure-vector PDFs from Guitar Pro 8.
3. Run `src/pdf_tools/rebuild_book_pdf.py` (pure-vector composition, footer redaction, authentic
   page numbers, clickable bookmarks) and visually audit the rendered pages.

---

## Common pitfalls

- **Never use a low-precision vision model for TAB reading** — ~30× higher string-shift rates and
  blind self-review. Use the best available model *and* keep the mechanical gates.
- **Never trust alphaTab alone for harmonic staff pitches** — it hides GP8 double-offset and
  enharmonic-spelling bugs; verify harmonics and `8va` in real Guitar Pro 8.
- **Never store post-harmonic overtone pitches in `Midi`/`ConcertPitch`/`TransposedPitch`** — GP8
  adds the overtone on top of the base pitch.
- **Never read dense scanned pages without slicing into per-system high-res PNGs + color-coded
  `1–6` guided overlays.**
- **Never skip dual-channel pitch checking.**
- **Never assume `capo_impacts_notation` without checking the source's staff and the status-bar pitch.**
- **Never assume `arpeggio: "up"` draws an upward arrow** — in GP8/alphaTab the upward pitch roll
  (`↑`) is `"arpeggio": "down"`.
- **Never encode a multi-bar source marking only on its first bar** — GP8 has no spanning rules;
  repeat the label on every bar of the span and verify the count.
- **Never leave Guitar Pro 8 open** or temporary export PDFs behind after automated checks.
- **Never hardcode local paths, names or copyrighted source material** into the repository.

---

## Repository hygiene (for contributors)

- Keep all generated artifacts (scans, crops, renders, `.gp` outputs) **outside** the repository or
  inside ignored folders (`workspace/`, `output/`, `src/gp_builder/template/`).
- `src/gp_builder/template/` holds Guitar Pro 8 data extracted from the user's own install — it is
  git-ignored and bootstrapped locally with `tools/tablens_setup.py bootstrap-template`.
- Test fixtures must be synthetic (`tests/smoke_fingerstyle.json`), never scans from published books.
