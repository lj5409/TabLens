# `src.gp_builder` — Fingerstyle Guitar Pro 8 Compiler & Validator

Zero-dependency (Python 3.14 stdlib only) validator and native **Guitar Pro 8 (`.gp`)** compiler built for acoustic fingerstyle guitar transcription pipelines.

## CLI Usage

Run from the project root (`<TabLens root>`):

```powershell
# Validate a score JSON (rhythm math, tuning/frets, ties, H/P, repeats, D.S./Coda)
python -m src.gp_builder validate tests/smoke_fingerstyle.json

# Validate a partial transcription chunk (non-1 starting bar.number, cross-chunk D.S./Coda)
python -m src.gp_builder validate work/track/chunk2.json --chunk-mode

# Validate and compile to a native Guitar Pro 8 .gp archive
python -m src.gp_builder build tests/smoke_fingerstyle.json -o tests/smoke_fingerstyle.gp

# Optionally also inspect the generated GPIF XML
python -m src.gp_builder build tests/smoke_fingerstyle.json -o tests/smoke_fingerstyle.gp --dump-gpif out.gpif
```

## Intermediate JSON Format Summary

See [`schema.json`](schema.json) for the full formal schema and [`../../tests/smoke_fingerstyle.json`](../../tests/smoke_fingerstyle.json) for a complete 10-bar fingerstyle example.

### Key Conventions
- **String numbering (`note.string`)**: Standard guitarist numbering **`1..6`**, where **`1` = highest-pitch / thinnest string** (top TAB line) and **`6` = lowest-pitch / thickest string** (bottom TAB line). The compiler automatically maps this to GP8's inverted GPIF string index (`gpif_string = 6 - guitar_string`).
- **Tuning (`track.tuning`)**: Preset name (`"standard"`, `"drop_d"`, `"dadgad"`, `"open_d"`, `"open_d6"`, `"open_g"`, `"open_c"`, `"eb_ab_c_g_bb_c"`, `"d_g_d_g_a_d"`, `"dgdgad"`, etc.) or 6-element array ordered **lowest to highest string (6 → 1)**, e.g. `["D2", "A2", "D3", "G3", "A3", "D4"]` or MIDI integers `[38, 45, 50, 55, 57, 62]`.
- **Capo (`track.capo`)**: Fret number (`0..15`). All TAB frets (`note.fret`) are **capo-relative** (`0` = open at the capo).
  - By default (`capo_impacts_notation: true`, matching GP8's native default), Standard Notation displays **sounding pitches** (tuning + capo + fret), so set `key.accidentals` to the sounding key (e.g., DADGAD + Capo 2 → E major = `4`).
  - Set `track.capo_impacts_notation: false` to emit `<Transpose><Chromatic>+capo</Chromatic>` and transpose the MasterBar concert key by `+capo` when you want Standard Notation written in the capo-relative key while RSE playback still sounds at the capo pitch.
- **Swing / Shuffle (`triplet_feel`)**: Set on top-level score and/or individual bars (`"None"`, `"Triplet8th"` [aliases `"swing"`, `"swing_8th"`, `"8th"`, `"shuffle"`], `"Triplet16th"`, `"Dotted8th"`, `"Dotted16th"`, `"Scottish8th"`, `"Scottish16th"`). Persists across subsequent bars until explicitly changed.
- **Pitch override (`note.pitch_override`)**: Optional written treble-staff pitch string (e.g., `"C6"`, `"B5"`, `"D6"`) or treble-staff MIDI integer (`12..127`) for extended techniques like behind-the-fret picking. Uses **written treble-staff octave** (where `"D5"` = treble line 4 = open string 1 `D4`; `"C6"` = 2 ledger lines above treble staff = guitar-octave `C5` MIDI 72, sounding `72 + capo` when `capo_impacts_notation: false`), preserving `<Fret>` and `<String>` verbatim on TAB.
- **Multi-voice polyphony (`bar.voices`)**: Up to 4 voices (`"0"`..`"3"`). In multi-voice bars, Voice `0` (melody/upper) automatically gets upward stems and Voice `1` (bass/thumb/lower) gets downward stems unless overridden via `beat.stem`.
- **Exact rational rhythm math**: Every non-empty voice in a standard bar must sum exactly (using `fractions.Fraction`) to that bar's time signature (`numerator / denominator` whole notes). Grace beats (`grace: "before-beat" | "on-beat"`) contribute `0`. Pickup bars (`anacrusis: true`) may sum to `<= bar_duration`; `free_time: true` bars accept any positive duration.
- **Techniques**:
  - Ties: `tie_start: true` on origin note, `tie_end: true` on consecutive beat (works across beats and barlines; validated for string+fret match).
  - Hammer-on / Pull-off: `hopo: "hammer" | "pull" | "origin" | "destination" | "both"`. Setting `"hammer"`/`"pull"`/`"origin"` automatically marks `HopoDestination` on the following beat's note on the same string.
  - Slides: `slide: "legato" | "shift" | "into_from_below" | "into_from_above" | "out_down" | "out_up"` (or a list of flags).
  - Harmonics: `harmonic: {"type": "natural", "fret": 12}` or `{"type": "artificial", "fret": 12}` (for artificial harmonics, `note.fret` is the fretted pitch and `harmonic.fret` is the touch offset, e.g. `12` → GP8 displays `2 <14>` with `AH`).
  - Percussion / Mutes / Articulation: `dead: true` (`X`), `ghost: true` (`(5)`), `let_ring: true` (beat or note), `palm_mute: true`, `vibrato: "slight" | "wide"`, `accent`, `heavy_accent`, `staccato`, `tenuto`, `left_finger` (`T/0/1/2/3/4`), `right_finger` (`p/i/m/a/c`), `arpeggio: "up" | "down"`, `brush: "up" | "down"`, `pick_stroke: "up" | "down"`, `chord`, `text`, `hairpin`, `dynamic`, `ottava`, `fermatas`, `repeat_start`/`repeat_end`/`repeat_count`, `alternate_endings`, `section`, `directions`.

## Module Layout
- `music_theory.py` — Tunings, MIDI/GPIF pitch math, string mapping, rational rhythm durations, harmonic overtones, beaming groups.
- `validator.py` — Pre-compilation validator with pinpoint `(bar, voice, beat)` error reporting.
- `compiler.py` — Native GP8 GPIF XML generator & ZIP packager.
- `template/` — Clean GP8 binary stylesheet, layout/part configuration, score views, and preferences extracted from installed GP8 templates.
- `GP8_SCHEMA.md` — Reverse-engineered GP8 `.gp` archive & GPIF XML reference.
