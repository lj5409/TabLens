# `src.gp_builder` — Fingerstyle Guitar Pro 8 Compiler & Validator

## Overview

Zero-dependency (Python 3.14 stdlib only) pre-compilation validator, chunk assembler, and native **Guitar Pro 8 (`.gp`)** GPIF XML compiler built for acoustic fingerstyle guitar transcription pipelines.

### CLI Usage

Run from the project root (`<TabLens root>`):

```powershell
# Validate a score JSON (optional --analysis checks metadata parity with analysis.json)
python -m src.gp_builder validate tests/smoke_fingerstyle.json [--analysis analysis.json]

# Validate a partial transcription chunk (non-1 starting bar.number, cross-chunk D.S./Coda)
python -m src.gp_builder validate work/track/chunk2.json --chunk-mode

# Validate and compile to a native Guitar Pro 8 .gp archive
python -m src.gp_builder build tests/smoke_fingerstyle.json -o tests/smoke_fingerstyle.gp

# Optionally also inspect the generated GPIF XML
python -m src.gp_builder build tests/smoke_fingerstyle.json -o tests/smoke_fingerstyle.gp --dump-gpif out.gpif

# Assemble ordered transcription chunks into a full score JSON
python -m src.gp_builder.assemble chunk1.json chunk2.json -o score_full.json
```

### Intermediate JSON Format Summary

See [`./schema.json`](./schema.json) for the full formal schema, [`./GP8_SCHEMA.md`](./GP8_SCHEMA.md) for the reverse-engineered GP8 `.gp` archive & GPIF XML reference, and [`../../tests/smoke_fingerstyle.json`](../../tests/smoke_fingerstyle.json) for a complete 10-bar fingerstyle example.

- **String numbering (`note.string`)**: Standard guitarist numbering **`1..6`**, where **`1` = highest-pitch / thinnest string** (top TAB line) and **`6` = lowest-pitch / thickest string** (bottom TAB line). Automatically mapped to GP8's inverted 0-based GPIF string index (`num_strings - guitar_string`).
- **Tuning (`track.tuning`)**: Preset name (`"standard"`, `"drop_d"`, `"dadgad"`, `"open_d"`, `"open_d6"`, `"open_g"`, `"open_c"`, `"dadgbd"`, `"cgdaad"`, `"half_step_down"`, `"full_step_down"`, `"cgdgbd"`, `"eb_ab_c_g_bb_c"`, `"d_g_d_g_a_d"`, `"dgdgad"`) or 4..8-element array ordered **lowest to highest string (6 → 1)**, e.g. `["D2", "A2", "D3", "G3", "A3", "D4"]` or MIDI integers `[38, 45, 50, 55, 57, 62]`.
- **Capo (`track.capo`)**: Fret number (`0..15`). All TAB frets (`note.fret`) are **capo-relative** (`0` = open at the capo). Whenever `capo > 0`, `track.capo_impacts_notation` **must be explicitly declared** (`true` for sounding-pitch staff notation, `false` for capo-relative written staff notation) (`tuning + capo + fret`). Set `track.capo_impacts_notation: false` to emit `<Transpose><Chromatic>+capo</Chromatic>` and concert-transpose MasterBar accidentals while Standard Notation uses capo-relative written pitches.
- **Swing / Shuffle (`triplet_feel`)**: Set on top-level score and/or individual bars (`"None"`, `"Triplet8th"`, `"Triplet16th"`, `"Dotted8th"`, `"Dotted16th"`, `"Scottish8th"`, `"Scottish16th"`, plus aliases such as `"swing"`, `"swing_8th"`, `"8th"`, `"shuffle"`). Persists across subsequent bars until explicitly changed.
- **Pitch override (`note.pitch_override`)**: Optional written treble-staff pitch string (e.g., `"C6"`, `"B5"`, `"D6"`) or treble-staff MIDI integer (`12..127`) for extended techniques like behind-the-fret picking. Uses **written treble-staff octave** (subtracting 12 semitones for guitar octave), preserving `<Fret>` and `<String>` verbatim on TAB.
- **Multi-voice polyphony (`bar.voices`)**: Up to 4 voices (`"0"`..`"3"`). In multi-voice bars, Voice `0` automatically gets upward stems and Voices `1..3` get downward stems unless overridden via `beat.stem`.
- **Techniques**: Ties (`tie_start`/`tie_end`), Hammer-on / Pull-off (`hopo`), Slides (`slide`), Harmonics (`harmonic`), Dead/Ghost notes (`dead`, `ghost`), Mutes & Ring (`let_ring`, `palm_mute`), Vibrato (`vibrato`), Accents (`accent`, `heavy_accent`, `staccato`, `tenuto`, `accents`), Fingering (`left_finger`, `right_finger`), Bends (`bend`), Strums (`arpeggio`, `brush`, `pick_stroke`), Navigation (`repeat_start`/`repeat_end`/`repeat_count`, `alternate_endings`, `section`, `directions`, `fermatas`), Chords, FreeText, Hairpins, Dynamics, and Ottava.

### Module Layout

- `__init__.py` — Package re-exports for compiler, validator, and music theory primitives.
- `__main__.py` — CLI entry point (`python -m src.gp_builder validate|build`).
- `score_analysis.py` — Pure-stdlib canonical score analysis (`extract_voices`, `iter_bar_voice_events`, `compute_voice_duration_sums`, `extract_bar_attack_and_rest_profile`, `find_cross_voice_unisons`, `compute_bar_canonical_hash`, `check_analysis_score_parity`).
- `grid_shorthand.py` — 1-line-per-voice DSL (`check`, `convert`, `from-json`, `patch --allow-bars`, `--chunk-mode`).
- `music_theory.py` — Tunings, MIDI/GPIF pitch math, string mapping, rational rhythm durations, harmonic overtones, beaming groups, key transposition.
- `validator.py` — Pre-compilation validator with pinpoint `(bar, voice, beat)` error and warning reporting.
- `compiler.py` — Native GP8 GPIF XML generator & `.gp` ZIP packager.
- `assemble.py` — Multi-chunk score merger and cross-voice same-string unison detector.
- [`./schema.json`](./schema.json) — JSON Schema Draft 2020-12 contract for intermediate fingerstyle score JSON.
- [`./GP8_SCHEMA.md`](./GP8_SCHEMA.md) — Reverse-engineered GP8 `.gp` archive & GPIF XML reference.
- `template/` (local, git-ignored) — Clean GP8 binary stylesheet, layout/part configuration, score views, and preferences extracted from the user's GP8 install via `tools/tablens_setup.py bootstrap-template`.

## Interface

- **Package Exports (`[__init__.py:__all__]`)**:
  - Compiler: `[compiler.py:compile_gpif]`, `[compiler.py:compile_score]`, `[compiler.py:compile_file]`
  - Validator: `[validator.py:ValidationError]`, `[validator.py:ValidationIssue]`, `[validator.py:ValidationReport]`, `[validator.py:validate_score]`
  - Music Theory: `[music_theory.py:TUNING_PRESETS]`, `[music_theory.py:beat_duration_fraction]`, `[music_theory.py:gpif_string_to_guitar]`, `[music_theory.py:guitar_string_to_gpif]`, `[music_theory.py:parse_pitch_to_midi]`, `[music_theory.py:resolve_tuning]`, `[music_theory.py:transpose_key_signature]`
- **CLIs**:
  - `[__main__.py:main]`: `python -m src.gp_builder` with subcommands `[__main__.py:validate]` (`<input> [--chunk-mode]`) and `[__main__.py:build]` (`<input> [-o/--output] [--dump-gpif] [--chunk-mode] [--no-validate]`).
  - `[assemble.py:main]`: `python -m src.gp_builder.assemble <chunks...> -o/--output <path> [--key-accidentals] [--key-mode {Major,Minor}] [--bars-per-line] [--no-validate] [--fail-on-unison]`.
- **Schema (`[schema.json:root]`)**:
  - Draft 2020-12 score schema requiring `bars` (`[schema.json:$defs/bar]`), with optional `meta`, `track`, `layout`, `time_signature`, `key`, `tempo`, `default_dynamic`, `triplet_feel`, `chords`; beat (`[schema.json:$defs/beat]`, requires `duration`) and note (`[schema.json:$defs/note]`, requires `string`, `fret`).
- **Compiler (`compiler.py`)**:
  - `[compiler.py:compile_gpif]` `(score, validate=True) -> str`
  - `[compiler.py:compile_score]` `(score, output_path, validate=True, dump_gpif_path=None) -> pathlib.Path`
  - `[compiler.py:compile_file]` `(input_json_path, output_gp_path, validate=True, dump_gpif_path=None) -> pathlib.Path`
  - Constants: `[compiler.py:TEMPLATE_DIR]`, `[compiler.py:FIRST_PAGE_HEADER_HTML]`, `[compiler.py:PAGE_FOOTER_HTML]`, `[compiler.py:MASTER_RSE_XML]`, `[compiler.py:TRACK_STEEL_RSE_XML]`, `[compiler.py:SLIDE_FLAG_BITS]`, `[compiler.py:ACCENT_FLAG_BITS]`, `[compiler.py:HARMONIC_TYPE_MAP]`, `[compiler.py:GRACE_MAP]`, `[compiler.py:HAIRPIN_MAP]`, `[compiler.py:STEM_MAP]`, `[compiler.py:LEFT_FINGER_MAP]`, `[compiler.py:RIGHT_FINGER_MAP]`.
- **Validator (`validator.py`)**:
  - `[validator.py:validate_score]` `(score, chunk_mode=False) -> ValidationReport`
  - `[validator.py:ValidationIssue]`, `[validator.py:ValidationReport]` (`.ok`, `.add_error`, `.add_warning`, `.format_summary`), `[validator.py:ValidationError]` (`ValueError` subclass holding `.report`).
  - Validation enum sets: `[validator.py:VALID_DYNAMICS]`, `[validator.py:VALID_HAIRPINS]`, `[validator.py:VALID_ARPEGGIO]`, `[validator.py:VALID_BRUSH]`, `[validator.py:VALID_PICK_STROKE]`, `[validator.py:VALID_GRACE]`, `[validator.py:VALID_OTTAVA]`, `[validator.py:VALID_STEM_DIRS]`, `[validator.py:VALID_HOPO]`, `[validator.py:VALID_SLIDES]`, `[validator.py:VALID_HARMONIC_TYPES]`, `[validator.py:VALID_VIBRATO]`, `[validator.py:VALID_ACCENTS]`, `[validator.py:VALID_LEFT_FINGERS]`, `[validator.py:VALID_RIGHT_FINGERS]`, `[validator.py:VALID_TARGETS]`, `[validator.py:VALID_JUMPS]`, `[validator.py:VALID_FERMATA_TYPES]`.
- **Assembler (`assemble.py`)**:
  - `[assemble.py:assemble_chunks]`, `[assemble.py:find_cross_voice_same_string_unisons]`, `[assemble.py:count_score_stats]`.
- **Music Theory (`music_theory.py`)**:
  - Functions: `[music_theory.py:parse_pitch_to_midi]`, `[music_theory.py:resolve_tuning]`, `[music_theory.py:guitar_string_to_gpif]`, `[music_theory.py:gpif_string_to_guitar]`, `[music_theory.py:midi_to_gpif_pitch]`, `[music_theory.py:normalize_note_value]`, `[music_theory.py:parse_tuplet]`, `[music_theory.py:beat_duration_fraction]`, `[music_theory.py:parse_time_signature]`, `[music_theory.py:normalize_harmonic_fret]`, `[music_theory.py:harmonic_sounding_midi]`, `[music_theory.py:normalize_triplet_feel]`, `[music_theory.py:default_beaming_groups]`, `[music_theory.py:transpose_key_signature]`.
  - Constants: `[music_theory.py:TUNING_PRESETS]`, `[music_theory.py:NOTE_BASE_SEMITONES]`, `[music_theory.py:SHARP_SPELLING]`, `[music_theory.py:FLAT_SPELLING]`, `[music_theory.py:DURATION_ALIASES]`, `[music_theory.py:GPIF_NOTE_VALUE_FRACTIONS]`, `[music_theory.py:TEMPO_UNIT_MAP]`, `[music_theory.py:HARMONIC_FRET_SEMITONES]`, `[music_theory.py:GPIF_HARMONIC_FRET_ALIASES]`, `[music_theory.py:TRIPLET_FEEL_ALIASES]`.

## Invariants

- **Exact Rational Rhythm Math (`[music_theory.py:beat_duration_fraction]`, `[validator.py:validate_score]`)**: Every non-empty voice (`0..3`) in a standard bar must sum via `fractions.Fraction` to exact `numerator / denominator` whole notes; grace beats (`before-beat`, `on-beat`) contribute `0`; `anacrusis: true` bars must satisfy `0 < total <= bar_dur`; `free_time: true` bars require `total > 0`. Dots must be `0`, `1` (`* 3/2`), or `2` (`* 7/4`); tuplets scale by `den / num`.
- **String, Fret & Pitch Bounds (`[music_theory.py:guitar_string_to_gpif]`, `[validator.py:validate_score]`, `[compiler.py:compile_gpif]`)**: Tuning accepts 4..8 strings ordered low-to-high (MIDI `0..127`); `note.string` is `1..num_strings` with no duplicate string per beat and maps to `gpif_string = num_strings - guitar_string`; `track.capo` is `0..15`, `track.fret_count` is `12..36`, `note.fret` is `0..fret_count`; resulting MIDI pitch must stay in `0..127`. Rest beats (`rest: true`) cannot carry notes.
- **Capo, Transposition & Harmonics (`[compiler.py:compile_gpif]`, `[music_theory.py:harmonic_sounding_midi]`, `[music_theory.py:normalize_harmonic_fret]`, `[music_theory.py:transpose_key_signature]`)**: When `capo_impacts_notation=False` and `capo != 0`, `<Transpose>` uses `Octave=-1 + (capo // 12), Chromatic=capo % 12`, `<MasterBar><Key><AccidentalCount>` is concert-transposed by `+capo`, and `written_midi` excludes `+capo`. Natural harmonics emit `<Fret>0</Fret>` with open-string base pitch; non-natural harmonics preserve fretted `<Fret>` and base pitch with `HarmonicFret` defaulting to `12`; `HarmonicFret` `3.0` is normalized to `3.2`. `pitch_override` subtracts 12 semitones from treble-staff MIDI while preserving `<Fret>` and `<String>`.
- **Structural Continuity & Branching (`[validator.py:validate_score]`, `[compiler.py:compile_gpif]`)**: Non-grace ties (`tie_start`/`tie_end`) must match on same voice, string, and fret across linear beats and volta/Coda branch anchors (cross-chunk Coda entry is waived when `chunk_mode=True`). HOPO origins (`origin`, `both`, `hammer`, `pull`) require a next-beat note on the same string with different fret (`hammer` forbids lower fret; `pull` forbids higher fret), and the compiler auto-emits `HopoDestination` on that following beat. Full-score jumps (`DaSegno*`, `*Coda`, `*AlFine`) require matching targets unless `chunk_mode=True`.
- **GPIF XML & Archive Contract (`[compiler.py:compile_gpif]`, `[compiler.py:compile_score]`, `[compiler.py:_resolve_systems_layout]`)**: When `validate=True`, `compile_gpif` enforces `validate_score(score).ok` before emitting XML. Every `<Bar>` emits `<Clef>G2</Clef>` and 4 voice slots (`-1` when unused); `Bar`/`Voice`/`Beat`/`Note`/`Rhythm`/chord IDs are 0-based sequential; explicit `layout.systems_layout` must be positive integers summing to `len(bars)`; `CDATA` escapes `]]>`; `TEMPLATE_DIR` must exist on disk and all non-`.gps` template files are packaged into the `.gp` ZIP alongside `Content/score.gpif`.
- **Chunk Assembly (`[assemble.py:assemble_chunks]`, `[assemble.py:find_cross_voice_same_string_unisons]`)**: Requires non-empty chunk list and non-empty `bars` per chunk; inherits top-level metadata from `chunks[0]`, deduplicates chords by stripped name, and enforces contiguous 1-based bar numbering (raising `ValueError` on mismatch). Simultaneous cross-voice attacks on the same `(offset, string)` are flagged as unisons.

## Side Effects

- **Disk Reads (`[compiler.py:compile_file]`, `[compiler.py:compile_score]`, `[__main__.py:_cmd_validate]`, `[__main__.py:_cmd_build]`, `[assemble.py:assemble_chunks]`)**: Reads UTF-8 score/chunk JSON files from disk and recursively reads raw bytes of all non-directory, non-`.gps` template assets under `[compiler.py:TEMPLATE_DIR]`.
- **Disk Writes (`[compiler.py:compile_score]`, `[assemble.py:main]`)**: Creates parent directories (`mkdir(parents=True, exist_ok=True)`) and writes/overwrites `.gp` `ZIP_DEFLATED` archives, optional `--dump-gpif` UTF-8 XML files, and assembled UTF-8 score JSON files.
- **Process I/O & Exit Codes (`[__main__.py:main]`, `[assemble.py:main]`)**: Writes validation summaries, warnings, build confirmations, and errors to stdout/stderr, and terminates with exit codes `0` (success), `1` (validation/build/unison failure), or `2` (missing file / invalid JSON).
- **In-Memory Mutation (`[validator.py:ValidationReport]`)**: `validate_score` is pure with respect to input dicts and external state; `ValidationReport.add_error` and `add_warning` append `ValidationIssue` entries to the report instance.

## Verification

- Run: `python -m unittest discover -s tests -v`
