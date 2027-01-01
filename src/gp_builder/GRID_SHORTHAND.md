<!--
Copyright (c) 2026 TabLens contributors
SPDX-License-Identifier: LicenseRef-MITNC-1.1
Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
-->
# Grid Shorthand Format (`src.gp_builder.grid_shorthand`)

A compact 1-line-per-voice event DSL for authoring multi-voice fingerstyle guitar tabs without nested JSON boilerplate or silent rhythm errors.

## CLI Usage

```bash
# Convert shorthand text (or compact JSON) to full GP8 score JSON + validate
python -m src.gp_builder.grid_shorthand convert score.grid.txt -o score.json

# Dry-run check only (prints exact duration math + cross-voice unisons)
python -m src.gp_builder.grid_shorthand check score.grid.txt [--chunk-mode]

# Opt-in trailing rest fill (disabled by default so errors are never hidden)
python -m src.gp_builder.grid_shorthand convert score.grid.txt -o score.json --auto-fill-rests

# Export an existing GP8 JSON to grid shorthand
python -m src.gp_builder.grid_shorthand from-json score.json -o score.grid.txt

# Localized bar patching (inherits effective time signature/state from base.json,
# merges boundary ties on bar ± 1 in-place without losing non-DSL fields, and rejects edits to locked bars)
python -m src.gp_builder.grid_shorthand patch base.json patch.grid.txt --allow-bars 12,18-19 -o patched.json
```

### Chunk Mode (`--chunk-mode`) & Localized Patching (`patch --allow-bars`)
- **`--chunk-mode`** (`convert` / `check`): Omits undeclared top-level `time_signature`, `key`, `tempo`, and `track` keys so `assemble.py` cleanly inherits them from chunk 1 without false header conflicts, while enforcing strict chunk-boundary bar guards on ties, HOPOs, and slides.
- **`patch <base.json> <patch.grid.txt> --allow-bars <list> -o <out.json>`**: Replaces only the bars listed in `--allow-bars` while inheriting each bar's effective time signature from `<base.json>`. Adjacent bars (`bar ± 1`) may appear in `<patch.grid.txt>` strictly to update cross-bar boundary `tie_start`/`tie_end` flags in-place (preserving non-DSL fields such as chords and fingerings); any other edit to a locked bar exits with code `1` without writing output.

---

## Format Specification

### 1. Header Metadata (key: value)
```text
title: Sample Fingerstyle
artist: Composer Name
composer: Composer Name          # mapped to meta.music
tabber: Jane Doe w/ Gemini Neon
tuning: dadgad                   # preset or 6 pitches low->high: D2 A2 D3 G3 A3 D4
capo: 0
capo_impacts_notation: false
key: 2# Major                    # 2#, 3b, 0, -2 Minor
ts: 4/4
tempo: 80 "legato"               # BPM [unit] ["text"]
default_dynamic: mp
bars_per_line: 4
```

### 2. Bar Header
```text
bar <N> [ts=2/4] [key=0] [tempo=72] [anacrusis] [free_time] [repeat_start] [repeat_end=2] [volta=1] [double_bar] [section="A"] [fermata=2/1:medium] [text="CVII"]
```

### 3. Voice Lines (`v0:` .. `v3:`)
Each event token has the form:
```text
[onset:]dur(notes)[attrs]
```
- **Explicit onset** (`0:1/8(...) 1/8:1/8(...)`): converter verifies `onset == running_cursor` and reports exact `ONSET_GAP` or `ONSET_OVERLAP` if misaligned.
- **Sequential** (`1/8(...) 1/8(...)`): omit `onset:` to advance automatically.
- Pipe `|` may be used freely as a visual beat-group separator. Indented lines continue the active voice.

### 4. Durations (`dur`)
| Meaning | Fractions | Shorthand |
|---|---|---|
| Whole / Half / Quarter / 8th / 16th / 32nd / 64th | `1/1`, `1/2`, `1/4`, `1/8`, `1/16`, `1/32`, `1/64` | `w`/`1`, `h`/`2`, `q`/`4`, `e`/`8`, `s`/`16`, `32`, `64` |
| Dotted / Double-dotted | `3/4`, `3/8`, `3/16`, `7/16` | `h.`, `q.`, `8.`, `q..` |
| Triplet (`3:2`) | `1/6`, `1/12`, `1/24`, `1/48` | `4t`, `8t`, `16t`, `32t` |
| General tuplet (`N:D`) | `1/20` (`5:4` 16th), `1/10` (`5:4` 8th) | `16*5:4`, `16*6:4`, `8*5:4` |
| Grace note (`0` bar duration) | — | `g16(...)` (before-beat), `g16on(...)` (on-beat) |

### 5. Notes (`(notes)`) & Beat Attributes (`[attrs]`)
- **Rest**: `(r)`
- **Chord / notes**: comma-separated `string:fret`, where `1` = highest string, `6` = lowest string.
- **Modifiers**:
  - Tie: `1:5~` (`tie_start`), `~1:5` (`tie_end`), `~1:5~` (both — use for sustained chord/harmonic notes continuing across beats or barlines, e.g. `bar 1: ... 1/4(1:0~)` → `bar 2: 0:1/4(~1:0~) 1/4:1/4(~1:0)`)
  - Hammer / Pull: `2:3h` (`hammer`), `2:5p` (`pull`), `2:3ho` (`origin`), `2:5hd` (`destination`), or inline pair `2:3h5` / `2:5p3` (auto-splits beat duration into two equal halves!)
  - Slides: `/l` (legato), `/s` (shift), `/ib` (into_from_below), `/ia` (into_from_above), `/od` (out_down), `/ou` (out_up). **Write bare `/s` or `/l` without a target fret** (put the destination fret on the next beat, e.g. `1:2/s` then `1:5` — never `/s5`).
  - Harmonics: `1:<12>`, `1:<7>`, `1:<3.2>` (natural); `1:2ah12` (artificial — **`ah<offset>` takes the relative overtone offset `12`, `7`, or `5`, NOT the absolute touch fret**; e.g. `1:2ah12` renders as `2 <14>` and `3:4ah12` renders as `4 <16>` in GP8).
  - Dead / Ghost / Vibrato / Tapped / Accent: `1:x` (dead), `1:5g` (ghost), `1:5v` (slight vibrato), `1:5vw` (wide vibrato), `3:2t` (tapped `Ⓣ`), `1:5>` (note accent)
- **Beat attributes `[...]`**: `dyn=mp`, `arp=down|up`, `brush=down|up`, `accent` or `>` (accents every note in the beat), `hp=cresc|dim`, `8va`, `lr` (let_ring), `pm` (palm_mute), `stem=up|down`, `chord="D"`, `text="CVII"`

---

## Complete Example

```text
title: Mini Study
composer: Traditional
tabber: Jane Doe w/ Gemini Neon
tuning: dadgad
key: 2# Major
ts: 4/4
tempo: 80 "legato"

bar 1
  v0: 0:1/8(1:5,3:0)[dyn=mp,arp=down] 1/8:1/8(2:3h5) | 1/4:1/4(1:<12>~) | 1/2:1/4(~1:<12>) 3/4:1/4(r)
  v1: 0:1/2(6:0)[lr] | 1/2:1/2(5:0)

bar 2 ts=2/4
  v0: 0:1/4(1:7/l) 1/4:1/4(1:9)[dyn=mf]
  v1: 0:1/2(6:0)
```
