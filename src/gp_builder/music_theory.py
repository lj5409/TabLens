# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Pure stdlib music theory, tuning, pitch, and rational rhythm utilities for GP8."""

from __future__ import annotations

from fractions import Fraction
import re
from typing import Any

# Standard guitar tunings in guitarist order: lowest pitch string (6) -> highest pitch string (1)
# Matches GPIF <Tuning><Pitches> order directly (index 0 = string 6, index 5 = string 1).
TUNING_PRESETS: dict[str, list[str]] = {
    "standard": ["E2", "A2", "D3", "G3", "B3", "E4"],
    "drop_d": ["D2", "A2", "D3", "G3", "B3", "E4"],
    "dadgad": ["D2", "A2", "D3", "G3", "A3", "D4"],
    "open_d": ["D2", "A2", "D3", "F#3", "A3", "D4"],
    "open_d6": ["D2", "A2", "D3", "F#3", "B3", "D4"],
    "open_g": ["D2", "G2", "D3", "G3", "B3", "D4"],
    "open_c": ["C2", "G2", "C3", "G3", "C4", "E4"],
    "dadgbd": ["D2", "A2", "D3", "G3", "B3", "D4"],
    "cgdaad": ["C2", "G2", "D3", "A3", "A3", "D4"],
    "half_step_down": ["Eb2", "Ab2", "Db3", "Gb3", "Bb3", "Eb4"],
    "full_step_down": ["D2", "G2", "C3", "F3", "A3", "D4"],
    "cgdgbd": ["C2", "G2", "D3", "G3", "B3", "D4"],
    "eb_ab_c_g_bb_c": ["Eb2", "Ab2", "C3", "G3", "Bb3", "C4"],
    "d_g_d_g_a_d": ["D2", "G2", "D3", "G3", "A3", "D4"],
    "dgdgad": ["D2", "G2", "D3", "G3", "A3", "D4"],
}

NOTE_BASE_SEMITONES: dict[str, int] = {
    "C": 0,
    "D": 2,
    "E": 4,
    "F": 5,
    "G": 7,
    "A": 9,
    "B": 11,
}

SHARP_SPELLING: list[tuple[str, str]] = [
    ("C", ""),
    ("C", "#"),
    ("D", ""),
    ("D", "#"),
    ("E", ""),
    ("F", ""),
    ("F", "#"),
    ("G", ""),
    ("G", "#"),
    ("A", ""),
    ("A", "#"),
    ("B", ""),
]

FLAT_SPELLING: list[tuple[str, str]] = [
    ("C", ""),
    ("D", "b"),
    ("D", ""),
    ("E", "b"),
    ("E", ""),
    ("F", ""),
    ("G", "b"),
    ("G", ""),
    ("A", "b"),
    ("A", ""),
    ("B", "b"),
    ("B", ""),
]

# Base note durations expressed as fractions of a whole note.
DURATION_ALIASES: dict[str, str] = {
    "doublewhole": "DoubleWhole",
    "double_whole": "DoubleWhole",
    "breve": "DoubleWhole",
    "whole": "Whole",
    "1": "Whole",
    "half": "Half",
    "2": "Half",
    "quarter": "Quarter",
    "4": "Quarter",
    "eighth": "Eighth",
    "8th": "Eighth",
    "8": "Eighth",
    "sixteenth": "16th",
    "16th": "16th",
    "16": "16th",
    "thirtysecond": "32nd",
    "32nd": "32nd",
    "32": "32nd",
    "sixtyfourth": "64th",
    "64th": "64th",
    "64": "64th",
    "128th": "128th",
    "128": "128th",
}

GPIF_NOTE_VALUE_FRACTIONS: dict[str, Fraction] = {
    "DoubleWhole": Fraction(2, 1),
    "Whole": Fraction(1, 1),
    "Half": Fraction(1, 2),
    "Quarter": Fraction(1, 4),
    "Eighth": Fraction(1, 8),
    "16th": Fraction(1, 16),
    "32nd": Fraction(1, 32),
    "64th": Fraction(1, 64),
    "128th": Fraction(1, 128),
}

# GP8 Tempo automation second value (beat unit index)
TEMPO_UNIT_MAP: dict[str, int] = {
    "eighth": 1,
    "8th": 1,
    "quarter": 2,
    "dotted_quarter": 3,
    "quarter_dotted": 3,
    "half": 4,
    "dotted_half": 5,
    "half_dotted": 5,
}

# Natural/artificial harmonic overtone semitone offsets relative to fundamental
HARMONIC_FRET_SEMITONES: dict[float, int] = {
    2.4: 36,  # 3 octaves
    2.7: 34,  # 2 octaves + m7
    3.0: 31,  # 2 octaves + P5 (integer shorthand normalized to 3.2 for GP8)
    3.2: 31,  # 2 octaves + P5
    4.0: 28,  # 2 octaves + M3
    5.0: 24,  # 2 octaves
    7.0: 19,  # 1 octave + P5
    9.0: 28,  # 2 octaves + M3
    12.0: 12,  # 1 octave
    16.0: 28,  # 2 octaves + M3
    19.0: 19,  # 1 octave + P5
    24.0: 24,  # 2 octaves
}

# GP8 only recognizes exact physical harmonic nodes in <HarmonicFret><HFret>:
# integer 3 is ignored by GP8 (falls back to plain open string 0), whereas 3.2 produces +31 semitones.
GPIF_HARMONIC_FRET_ALIASES: dict[float, float] = {
    3.0: 3.2,
}


def normalize_harmonic_fret(harmonic_fret: float) -> float:
    """Normalize shorthand harmonic fret numbers to GP8-recognized <HFret> nodes (e.g. 3.0 -> 3.2)."""
    val = float(harmonic_fret)
    return GPIF_HARMONIC_FRET_ALIASES.get(val, val)

# GP8 <TripletFeel> canonical values and convenient aliases
TRIPLET_FEEL_ALIASES: dict[str, str] = {
    "none": "None",
    "notripletfeel": "None",
    "no_triplet_feel": "None",
    "straight": "None",
    "off": "None",
    "triplet8th": "Triplet8th",
    "triplet_8th": "Triplet8th",
    "swing": "Triplet8th",
    "swing_8th": "Triplet8th",
    "swing8th": "Triplet8th",
    "shuffle": "Triplet8th",
    "shuffle_8th": "Triplet8th",
    "8th": "Triplet8th",
    "triplet16th": "Triplet16th",
    "triplet_16th": "Triplet16th",
    "swing_16th": "Triplet16th",
    "swing16th": "Triplet16th",
    "16th": "Triplet16th",
    "dotted8th": "Dotted8th",
    "dotted_8th": "Dotted8th",
    "dotted16th": "Dotted16th",
    "dotted_16th": "Dotted16th",
    "scottish8th": "Scottish8th",
    "scottish_8th": "Scottish8th",
    "scottish16th": "Scottish16th",
    "scottish_16th": "Scottish16th",
}


def normalize_triplet_feel(value: str) -> str:
    """Normalize a triplet_feel value or alias to canonical GP8 form.

    Canonical values: 'None', 'Triplet8th', 'Triplet16th', 'Dotted8th',
    'Dotted16th', 'Scottish8th', 'Scottish16th'.
    """
    if not isinstance(value, str):
        raise ValueError(f"triplet_feel must be a string, got {type(value).__name__}")
    key = value.strip().lower().replace("-", "_").replace(" ", "_")
    if key not in TRIPLET_FEEL_ALIASES:
        raise ValueError(
            f"Unknown triplet_feel {value!r}. Valid values: None, Triplet8th (swing/swing_8th/8th), "
            "Triplet16th, Dotted8th, Dotted16th, Scottish8th, Scottish16th"
        )
    return TRIPLET_FEEL_ALIASES[key]

_PITCH_RE = re.compile(r"^([A-Ga-g])(##|bb|#|b)?(-?\d+)$")


def parse_pitch_to_midi(value: str | int) -> int:
    """Convert scientific pitch notation ('D2', 'F#3', 'Bb3') or int MIDI to MIDI number.

    Standard scientific pitch: C4 (Middle C) = MIDI 60, E2 = 40, D2 = 38.
    """
    if isinstance(value, bool):
        raise ValueError(f"Invalid pitch value: {value!r}")
    if isinstance(value, int):
        if not (0 <= value <= 127):
            raise ValueError(f"MIDI pitch {value} out of range 0..127")
        return value
    if not isinstance(value, str):
        raise ValueError(f"Invalid pitch value: {value!r}")
    m = _PITCH_RE.match(value.strip())
    if not m:
        raise ValueError(
            f"Invalid pitch name {value!r}; expected scientific pitch like 'D2', 'F#3', 'Bb3'"
        )
    step = m.group(1).upper()
    acc = m.group(2) or ""
    octave = int(m.group(3))
    offset = {"": 0, "#": 1, "##": 2, "b": -1, "bb": -2}[acc]
    midi = (octave + 1) * 12 + NOTE_BASE_SEMITONES[step] + offset
    if not (0 <= midi <= 127):
        raise ValueError(f"Pitch {value!r} resolves to out-of-range MIDI {midi}")
    return midi


def resolve_tuning(tuning_spec: str | list[str | int]) -> tuple[list[int], str]:
    """Resolve tuning preset or explicit list to (pitches_low_to_high, label).

    Returns 6 MIDI pitches ordered from lowest-pitch string (guitar string 6, GPIF string 0)
    to highest-pitch string (guitar string 1, GPIF string 5).
    """
    if isinstance(tuning_spec, str):
        key = tuning_spec.strip().lower().replace(" ", "_").replace("-", "_")
        if key not in TUNING_PRESETS:
            raise ValueError(
                f"Unknown tuning preset {tuning_spec!r}. Known presets: {', '.join(sorted(TUNING_PRESETS))}"
            )
        pitches = [parse_pitch_to_midi(p) for p in TUNING_PRESETS[key]]
        return pitches, tuning_spec.strip()
    if isinstance(tuning_spec, list):
        if len(tuning_spec) < 4 or len(tuning_spec) > 8:
            raise ValueError(f"Tuning must specify 4..8 strings (typically 6), got {len(tuning_spec)}")
        pitches = [parse_pitch_to_midi(p) for p in tuning_spec]
        return pitches, ""
    raise ValueError(f"Invalid tuning specification: {tuning_spec!r}")


def guitar_string_to_gpif(guitar_string: int, num_strings: int = 6) -> int:
    """Convert guitarist string number (1=highest .. 6=lowest) to GPIF index (5=highest .. 0=lowest)."""
    if not (1 <= guitar_string <= num_strings):
        raise ValueError(f"Guitar string {guitar_string} out of range 1..{num_strings}")
    return num_strings - guitar_string


def gpif_string_to_guitar(gpif_string: int, num_strings: int = 6) -> int:
    """Convert GPIF string index (0=lowest .. 5=highest) to guitarist string number (6=lowest .. 1=highest)."""
    if not (0 <= gpif_string < num_strings):
        raise ValueError(f"GPIF string {gpif_string} out of range 0..{num_strings - 1}")
    return num_strings - gpif_string


def midi_to_gpif_pitch(
    midi: int,
    prefer_flats: bool = False,
    octave_shift: int = 0,
) -> tuple[str, str, int]:
    """Convert MIDI pitch to GPIF (step, accidental, gpif_octave).

    CRITICAL GP8 GPIF CONVENTION (verified against GP8 native files):
    GPIF <ConcertPitch> uses octave = midi // 12 (so Middle C, MIDI 60 = C5 in GPIF).
    <TransposedPitch> adds +1 octave for standard guitar (<Transpose><Octave>-1</Octave>),
    meaning written pitch is 1 octave above sounding pitch (pass octave_shift=1).
    """
    table = FLAT_SPELLING if prefer_flats else SHARP_SPELLING
    step, acc = table[midi % 12]
    gpif_octave = (midi // 12) + octave_shift
    return step, acc, gpif_octave


def normalize_note_value(duration: str) -> str:
    """Normalize a duration name ('8th', 'eighth', 'quarter', '16th', ...) to GPIF NoteValue."""
    key = str(duration).strip().lower().replace("-", "").replace("_", "")
    if key not in DURATION_ALIASES:
        raise ValueError(
            f"Unknown duration {duration!r}. Valid values: whole, half, quarter, 8th, 16th, 32nd, 64th"
        )
    return DURATION_ALIASES[key]


def parse_tuplet(tuplet: Any) -> tuple[int, int] | None:
    """Parse tuplet specification into (num, den) or None.

    Accepts None, 'triplet', [3, 2], {'num': 3, 'den': 2}.
    """
    if tuplet is None:
        return None
    if isinstance(tuplet, str):
        low = tuplet.strip().lower()
        shorthands = {
            "triplet": (3, 2),
            "quintuplet": (5, 4),
            "sextuplet": (6, 4),
            "septuplet": (7, 4),
            "duplet": (2, 3),
        }
        if low in shorthands:
            return shorthands[low]
        m = re.match(r"^(\d+)\s*[:/]\s*(\d+)$", low)
        if m:
            return int(m.group(1)), int(m.group(2))
        raise ValueError(f"Unknown tuplet shorthand {tuplet!r}")
    if isinstance(tuplet, (list, tuple)) and len(tuplet) == 2:
        num, den = int(tuplet[0]), int(tuplet[1])
    elif isinstance(tuplet, dict) and "num" in tuplet and "den" in tuplet:
        num, den = int(tuplet["num"]), int(tuplet["den"])
    else:
        raise ValueError(f"Invalid tuplet specification: {tuplet!r}")
    if num <= 0 or den <= 0:
        raise ValueError(f"Tuplet num/den must be positive integers, got {num}/{den}")
    return num, den


def beat_duration_fraction(
    duration: str,
    dots: int = 0,
    tuplet: Any = None,
    grace: str | None = None,
) -> Fraction:
    """Return exact beat duration in whole-note fractions. Grace notes return 0."""
    if grace:
        return Fraction(0, 1)
    gpif_val = normalize_note_value(duration)
    base = GPIF_NOTE_VALUE_FRACTIONS[gpif_val]
    if dots == 0:
        dotted = base
    elif dots == 1:
        dotted = base * Fraction(3, 2)
    elif dots == 2:
        dotted = base * Fraction(7, 4)
    else:
        raise ValueError(f"Unsupported dot count {dots} (expected 0, 1, or 2)")
    tup = parse_tuplet(tuplet)
    if tup is not None:
        num, den = tup
        dotted = dotted * Fraction(den, num)
    return dotted


def parse_time_signature(ts: str) -> tuple[int, int, Fraction]:
    """Parse '4/4', '6/8', '3/4', etc. into (numerator, denominator, bar_duration_fraction)."""
    if not isinstance(ts, str) or "/" not in ts:
        raise ValueError(f"Invalid time signature {ts!r}; expected 'N/D' like '4/4' or '6/8'")
    parts = ts.strip().split("/")
    if len(parts) != 2:
        raise ValueError(f"Invalid time signature {ts!r}")
    num = int(parts[0])
    den = int(parts[1])
    if num <= 0 or den <= 0 or (den & (den - 1)) != 0 or den > 32:
        raise ValueError(
            f"Invalid time signature {ts!r}: numerator must be >0 and denominator a power of 2 (1..32)"
        )
    return num, den, Fraction(num, den)


def harmonic_sounding_midi(
    open_string_midi: int,
    capo: int,
    fret: int,
    harmonic_type: str,
    harmonic_fret: float | None,
) -> int:
    """Compute sounding MIDI pitch for a harmonic note."""
    ht = harmonic_type.strip().lower()
    if ht == "natural":
        node = float(harmonic_fret if harmonic_fret is not None else fret)
        offset = HARMONIC_FRET_SEMITONES.get(node, 12)
        return open_string_midi + capo + offset
    # Artificial / Tap / Pinch / Semi: overtone relative to fretted note
    base = open_string_midi + capo + fret
    node = float(harmonic_fret if harmonic_fret is not None else 12.0)
    offset = HARMONIC_FRET_SEMITONES.get(node, 12)
    return base + offset


def default_beaming_groups(num: int, den: int) -> tuple[int, list[int]]:
    """Return GP8 MasterBar beaming (unit_den, group_counts) for standard time signatures.

    Matches GP8 XProperty 1124139010 (unit) + 1124139264.. (group counts).
    """
    if den == 8 and num % 3 == 0:
        return 8, [3] * (num // 3)
    if den == 4:
        if num == 4:
            return 8, [2, 2, 2, 2]
        if num == 3:
            return 8, [2, 2, 2]
        if num == 2:
            return 8, [2, 2]
        return 8, [2] * num
    if den == 2:
        return 8, [4] * num
    if den == 8:
        # e.g., 5/8 -> 3+2, 7/8 -> 2+2+3
        if num == 5:
            return 8, [3, 2]
        if num == 7:
            return 8, [2, 2, 3]
        return 8, [1] * num
    return 8, [2] * max(1, num)


def transpose_key_signature(accidentals: int, semitones: int) -> int:
    """Transpose a key signature (-7..+7 sharps/flats) upward by `semitones` along the circle of fifths.

    Used to convert a capo-relative written key signature into the concert (sounding) key
    signature stored in GPIF `<MasterBar><Key><AccidentalCount>`.
    Examples:
        transpose_key_signature(3, 2)  -> 5   (A major + Capo 2 = B major)
        transpose_key_signature(2, 2)  -> 4   (D major + Capo 2 = E major)
        transpose_key_signature(-3, 2) -> -1  (Eb major + Capo 2 = F major)
        transpose_key_signature(-3, 4) -> 1   (Eb major + Capo 4 = G major)
    """
    shift = semitones % 12
    if shift == 0:
        return accidentals
    # +1 semitone = +7 fifths (mod 12) on the circle of fifths
    x = (accidentals + shift * 7) % 12
    if x == 6:
        return -6 if accidentals < 0 else 6
    return x - 12 if x > 6 else x
