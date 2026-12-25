# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Strict music-theory, rhythm, and structural validator for JSON fingerstyle scores."""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from .music_theory import (
    TEMPO_UNIT_MAP,
    beat_duration_fraction,
    guitar_string_to_gpif,
    harmonic_sounding_midi,
    normalize_note_value,
    normalize_triplet_feel,
    parse_pitch_to_midi,
    parse_time_signature,
    parse_tuplet,
    resolve_tuning,
)

VALID_DYNAMICS = {"PPP", "PP", "P", "MP", "MF", "F", "FF", "FFF"}
VALID_HAIRPINS = {"crescendo", "decrescendo", "cresc", "dim", "diminuendo"}
VALID_ARPEGGIO = {"up", "down"}
VALID_BRUSH = {"up", "down"}
VALID_PICK_STROKE = {"up", "down"}
VALID_GRACE = {"before-beat", "on-beat", "before_beat", "on_beat", "BeforeBeat", "OnBeat"}
VALID_OTTAVA = {"8va", "8vb", "15ma", "15mb"}
VALID_STEM_DIRS = {"up", "down", "auto", "Upward", "Downward", "Undefined"}
VALID_HOPO = {"origin", "destination", "both", "hammer", "pull"}
VALID_SLIDES = {
    "shift",
    "legato",
    "out_down",
    "out-down",
    "out_up",
    "out-up",
    "into_from_below",
    "into-from-below",
    "into_from_above",
    "into-from-above",
}
VALID_HARMONIC_TYPES = {"natural", "artificial", "tap", "pinch", "semi", "feedback"}
VALID_VIBRATO = {"slight", "wide", "Slight", "Wide"}
VALID_ACCENTS = {"accent", "heavy_accent", "heavy-accent", "staccato", "tenuto", "marcato"}
VALID_LEFT_FINGERS = {"T", "0", "1", "2", "3", "4", "Open", "Thumb"}
VALID_RIGHT_FINGERS = {"p", "i", "m", "a", "c", "P", "I", "M", "A", "C", "T"}
VALID_TARGETS = {"Coda", "DoubleCoda", "Segno", "SegnoSegno", "Fine"}
VALID_JUMPS = {
    "DaCapo",
    "DaCapoAlCoda",
    "DaCapoAlDoubleCoda",
    "DaCapoAlFine",
    "DaSegno",
    "DaSegnoAlCoda",
    "DaSegnoAlDoubleCoda",
    "DaSegnoAlFine",
    "DaSegnoSegno",
    "DaSegnoSegnoAlCoda",
    "DaSegnoSegnoAlDoubleCoda",
    "DaSegnoSegnoAlFine",
    "DaCoda",
    "DaDoubleCoda",
}
VALID_FERMATA_TYPES = {"Short", "Medium", "Long", "short", "medium", "long"}


@dataclass(frozen=True)
class ValidationIssue:
    level: str  # "error" or "warning"
    location: str  # e.g., "bar 3, voice 0, beat 2"
    message: str

    def __str__(self) -> str:
        return f"[{self.level.upper()}] ({self.location}): {self.message}"


@dataclass
class ValidationReport:
    errors: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0

    def add_error(self, location: str, message: str) -> None:
        self.errors.append(ValidationIssue("error", location, message))

    def add_warning(self, location: str, message: str) -> None:
        self.warnings.append(ValidationIssue("warning", location, message))

    def format_summary(self) -> str:
        lines: list[str] = []
        for e in self.errors:
            lines.append(str(e))
        for w in self.warnings:
            lines.append(str(w))
        if not lines:
            return "Validation passed with 0 errors and 0 warnings."
        return "\n".join(lines)


class ValidationError(ValueError):
    """Raised when strict score validation fails."""

    def __init__(self, report: ValidationReport) -> None:
        self.report = report
        super().__init__(report.format_summary())


def _normalize_slides(slide_val: Any) -> list[str]:
    if slide_val is None or slide_val is False:
        return []
    if isinstance(slide_val, str):
        return [slide_val]
    if isinstance(slide_val, list):
        return [str(x) for x in slide_val]
    raise ValueError(f"slide must be string or list of strings, got {type(slide_val).__name__}")


def _extract_voices(bar: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
    """Normalize bar voices into {voice_idx: [beat, ...]} supporting dict or list format."""
    raw = bar.get("voices")
    if raw is None:
        # Shorthand single-voice bar using 'beats'
        if "beats" in bar:
            return {0: bar["beats"]}
        return {}
    if isinstance(raw, list):
        out: dict[int, list[dict[str, Any]]] = {}
        for idx, v in enumerate(raw):
            if v is None:
                continue
            if isinstance(v, dict) and "beats" in v:
                out[int(v.get("id", idx))] = v["beats"]
            elif isinstance(v, list):
                out[idx] = v
            else:
                raise ValueError(f"Unsupported voice entry type: {type(v).__name__}")
        return out
    if isinstance(raw, dict):
        out = {}
        for k, v in raw.items():
            vi = int(k)
            if v is None:
                continue
            if isinstance(v, dict) and "beats" in v:
                out[vi] = v["beats"]
            elif isinstance(v, list):
                out[vi] = v
            else:
                raise ValueError(f"Unsupported voice entry type for voice {k}: {type(v).__name__}")
        return out
    raise ValueError(f"bar.voices must be list or dict, got {type(raw).__name__}")


def validate_score(score: dict[str, Any], chunk_mode: bool = False) -> ValidationReport:
    """Strictly validate a JSON score dict before compilation.

    When ``chunk_mode=True``, allows non-1 starting ``bar.number`` (checking sequential
    consistency from ``bars[0].number``) and relaxes cross-chunk missing-partner
    D.S./Segno/ToCoda/Coda/Fine checks.
    """
    report = ValidationReport()

    if not isinstance(score, dict):
        report.add_error("root", "Score JSON root must be an object.")
        return report

    # 1. Track / tuning / capo
    track = score.get("track", {})
    if not isinstance(track, dict):
        report.add_error("track", "'track' must be an object.")
        track = {}

    tuning_spec = track.get("tuning", "standard")
    try:
        tuning_pitches, _ = resolve_tuning(tuning_spec)
    except ValueError as exc:
        report.add_error("track.tuning", str(exc))
        tuning_pitches = [40, 45, 50, 55, 59, 64]

    num_strings = len(tuning_pitches)
    capo = track.get("capo", 0)
    if not isinstance(capo, int) or isinstance(capo, bool) or not (0 <= capo <= 15):
        report.add_error("track.capo", f"Capo must be an integer 0..15, got {capo!r}")
        capo = 0

    capo_impacts_notation = bool(track.get("capo_impacts_notation", True))

    fret_count = track.get("fret_count", 24)
    if not isinstance(fret_count, int) or isinstance(fret_count, bool) or not (12 <= fret_count <= 36):
        report.add_error("track.fret_count", f"fret_count must be integer 12..36, got {fret_count!r}")
        fret_count = 24

    # Initial tempo check
    tempo_val = score.get("tempo", 120)
    if isinstance(tempo_val, dict):
        bpm = tempo_val.get("bpm", 120)
        unit = str(tempo_val.get("unit", "quarter")).lower()
        if unit not in TEMPO_UNIT_MAP:
            report.add_error("tempo.unit", f"Unknown tempo unit {unit!r}")
    else:
        bpm = tempo_val
    if not isinstance(bpm, (int, float)) or isinstance(bpm, bool) or not (10 <= bpm <= 400):
        report.add_error("tempo", f"Tempo BPM must be between 10 and 400, got {bpm!r}")

    # Initial triplet_feel check
    if "triplet_feel" in score and score["triplet_feel"] is not None:
        try:
            normalize_triplet_feel(score["triplet_feel"])
        except ValueError as exc:
            report.add_error("triplet_feel", str(exc))

    # 2. Bars list
    bars = score.get("bars")
    if not isinstance(bars, list) or len(bars) == 0:
        report.add_error("bars", "Score must have a non-empty 'bars' array.")
        return report

    base_bar_num = 1
    if chunk_mode and isinstance(bars[0], dict):
        first_num = bars[0].get("number")
        if isinstance(first_num, int) and not isinstance(first_num, bool) and first_num >= 1:
            base_bar_num = first_num

    # Inherited bar state
    cur_ts_str = str(score.get("time_signature", "4/4"))
    try:
        _, _, cur_bar_dur = parse_time_signature(cur_ts_str)
    except ValueError as exc:
        report.add_error("time_signature", str(exc))
        cur_bar_dur = Fraction(1, 1)

    # Structural tracking across all bars
    in_repeat = False
    open_repeat_bar: int | None = None
    seen_targets: set[str] = set()
    used_jumps: list[tuple[int, str]] = []
    coda_target_bars: set[int] = set()
    da_coda_bar: int | None = None
    da_double_coda_bar: int | None = None

    # Cross-bar per-voice note stream for tie / HOPO / slide continuity checks
    # voice_idx -> list of (bar_num, beat_idx, is_grace, notes_by_string: dict[int, dict])
    voice_streams: dict[int, list[tuple[int, int, bool, dict[int, dict[str, Any]]]]] = {}

    for bar_idx, bar in enumerate(bars):
        bar_num = base_bar_num + bar_idx
        bar_loc = f"bar {bar_num}"
        if not isinstance(bar, dict):
            report.add_error(bar_loc, "Bar entry must be an object.")
            continue

        # Explicit bar number consistency check if provided
        if "number" in bar and bar["number"] != bar_num:
            report.add_warning(
                bar_loc,
                f"Bar 'number' is {bar['number']} but expected sequential number is {bar_num}.",
            )

        # Final-bar double_bar overrides GP8's automatic final thin-thick barline
        if not chunk_mode and bar_idx == len(bars) - 1 and bar.get("double_bar"):
            report.add_warning(
                bar_loc,
                "Final bar has 'double_bar': true, which overrides Guitar Pro 8's automatic "
                "final thin-thick barline. Remove 'double_bar' on the final bar unless a "
                "thin-thin double barline is specifically intended.",
            )

        # Time signature
        if "time_signature" in bar and bar["time_signature"] is not None:
            cur_ts_str = str(bar["time_signature"])
            try:
                _, _, cur_bar_dur = parse_time_signature(cur_ts_str)
            except ValueError as exc:
                report.add_error(bar_loc, str(exc))

        # Triplet feel
        if "triplet_feel" in bar and bar["triplet_feel"] is not None:
            try:
                normalize_triplet_feel(bar["triplet_feel"])
            except ValueError as exc:
                report.add_error(bar_loc, str(exc))

        # Key signature
        if "key" in bar and bar["key"] is not None:
            key = bar["key"]
            if not isinstance(key, dict):
                report.add_error(bar_loc, "bar.key must be an object with 'accidentals' and optional 'mode'.")
            else:
                acc = key.get("accidentals", 0)
                if not isinstance(acc, int) or isinstance(acc, bool) or not (-7 <= acc <= 7):
                    report.add_error(bar_loc, f"bar.key.accidentals must be -7..7, got {acc!r}")
                mode = str(key.get("mode", "Major"))
                if mode not in ("Major", "Minor"):
                    report.add_error(bar_loc, f"bar.key.mode must be 'Major' or 'Minor', got {mode!r}")

        # Mid-song tempo
        if "tempo" in bar and bar["tempo"] is not None:
            tb = bar["tempo"]
            if isinstance(tb, dict):
                tb_bpm = tb.get("bpm")
                tb_unit = str(tb.get("unit", "quarter")).lower()
                if tb_unit not in TEMPO_UNIT_MAP:
                    report.add_error(bar_loc, f"Unknown tempo unit {tb_unit!r}")
                if not isinstance(tb_bpm, (int, float)) or not (10 <= tb_bpm <= 400):
                    report.add_error(bar_loc, f"Bar tempo bpm must be 10..400, got {tb_bpm!r}")
            elif not isinstance(tb, (int, float)) or not (10 <= tb <= 400):
                report.add_error(bar_loc, f"Bar tempo must be 10..400, got {tb!r}")

        # Repeats
        rep_start = bool(bar.get("repeat_start", False))
        rep_end = bool(bar.get("repeat_end", False))
        rep_count = bar.get("repeat_count", 2 if rep_end else 1)
        if rep_start:
            if in_repeat:
                report.add_error(
                    bar_loc,
                    f"Nested repeat_start while previous repeat (started at bar {open_repeat_bar}) is still open.",
                )
            in_repeat = True
            open_repeat_bar = bar_num
        if rep_end:
            if not isinstance(rep_count, int) or rep_count < 2:
                report.add_error(bar_loc, f"repeat_count must be >= 2 when repeat_end is true, got {rep_count!r}")
            if not in_repeat:
                report.add_warning(
                    bar_loc,
                    "repeat_end without explicit preceding repeat_start (implicitly repeats from bar 1).",
                )
            in_repeat = False
            open_repeat_bar = None

        # Alternate endings (voltas)
        if "alternate_endings" in bar and bar["alternate_endings"] is not None:
            ae = bar["alternate_endings"]
            if isinstance(ae, int):
                ae_list = [ae]
            elif isinstance(ae, list):
                ae_list = ae
            else:
                report.add_error(bar_loc, "alternate_endings must be an int or list of positive ints.")
                ae_list = []
            if not ae_list or any(not isinstance(x, int) or isinstance(x, bool) or x < 1 or x > 8 for x in ae_list):
                report.add_error(bar_loc, f"Invalid alternate_endings values: {ae!r} (expected ints 1..8)")

        # Directions (Targets & Jumps)
        dirs = bar.get("directions")
        if dirs is not None:
            if not isinstance(dirs, dict):
                report.add_error(bar_loc, "bar.directions must be an object with optional 'target' and 'jump'.")
            else:
                targets = dirs.get("target") or dirs.get("targets")
                if targets is not None:
                    t_list = [targets] if isinstance(targets, str) else list(targets)
                    for t in t_list:
                        if t not in VALID_TARGETS:
                            report.add_error(bar_loc, f"Invalid direction target {t!r}")
                        else:
                            seen_targets.add(t)
                            if t in ("Coda", "DoubleCoda"):
                                coda_target_bars.add(bar_num)
                jumps = dirs.get("jump") or dirs.get("jumps")
                if jumps is not None:
                    j_list = [jumps] if isinstance(jumps, str) else list(jumps)
                    for j in j_list:
                        if j not in VALID_JUMPS:
                            report.add_error(bar_loc, f"Invalid direction jump {j!r}")
                        else:
                            used_jumps.append((bar_num, j))
                            if j == "DaCoda":
                                da_coda_bar = bar_num
                            elif j == "DaDoubleCoda":
                                da_double_coda_bar = bar_num

        # Fermatas
        fermatas = bar.get("fermatas")
        if fermatas is not None:
            if not isinstance(fermatas, list):
                report.add_error(bar_loc, "bar.fermatas must be a list.")
            else:
                for fi, fm in enumerate(fermatas):
                    if not isinstance(fm, dict):
                        report.add_error(f"{bar_loc}, fermata {fi}", "Fermata must be an object.")
                        continue
                    ftype = str(fm.get("type", "Medium"))
                    if ftype not in VALID_FERMATA_TYPES:
                        report.add_error(f"{bar_loc}, fermata {fi}", f"Invalid fermata type {ftype!r}")

        # Voices & beats
        anacrusis = bool(bar.get("anacrusis", False))
        free_time = bool(bar.get("free_time", False))
        try:
            voices_map = _extract_voices(bar)
        except ValueError as exc:
            report.add_error(bar_loc, str(exc))
            continue

        if not voices_map:
            report.add_error(bar_loc, "Bar has no voices/beats defined.")
            continue

        for voice_idx, beats in sorted(voices_map.items()):
            v_loc = f"bar {bar_num}, voice {voice_idx}"
            if not (0 <= voice_idx <= 3):
                report.add_error(v_loc, f"Voice index must be 0..3, got {voice_idx}")
                continue
            if not isinstance(beats, list):
                report.add_error(v_loc, "Voice beats must be a list.")
                continue
            if len(beats) == 0:
                continue  # empty voice slot is allowed (becomes -1 in GP8)

            voice_total = Fraction(0, 1)
            stream = voice_streams.setdefault(voice_idx, [])

            for beat_idx, beat in enumerate(beats):
                b_loc = f"bar {bar_num}, voice {voice_idx}, beat {beat_idx + 1}"
                if not isinstance(beat, dict):
                    report.add_error(b_loc, "Beat must be an object.")
                    continue

                dur_raw = beat.get("duration")
                if not dur_raw:
                    report.add_error(b_loc, "Beat missing required 'duration' field.")
                    continue
                dots = beat.get("dots", 0)
                tuplet = beat.get("tuplet")
                grace = beat.get("grace")

                if grace is not None and grace not in VALID_GRACE:
                    report.add_error(b_loc, f"Invalid grace value {grace!r}")

                try:
                    normalize_note_value(dur_raw)
                    parse_tuplet(tuplet)
                    b_dur = beat_duration_fraction(dur_raw, dots=dots, tuplet=tuplet, grace=grace)
                    voice_total += b_dur
                except ValueError as exc:
                    report.add_error(b_loc, str(exc))

                # Beat-level properties
                if "dynamic" in beat and beat["dynamic"] is not None:
                    dyn = str(beat["dynamic"]).upper()
                    if dyn not in VALID_DYNAMICS:
                        report.add_error(b_loc, f"Invalid dynamic {beat['dynamic']!r}")
                if "hairpin" in beat and beat["hairpin"] is not None:
                    hp = str(beat["hairpin"]).lower()
                    if hp not in VALID_HAIRPINS:
                        report.add_error(b_loc, f"Invalid hairpin {beat['hairpin']!r}")
                if "arpeggio" in beat and beat["arpeggio"] is not None:
                    if str(beat["arpeggio"]).lower() not in VALID_ARPEGGIO:
                        report.add_error(b_loc, f"Invalid arpeggio {beat['arpeggio']!r}")
                if "brush" in beat and beat["brush"] is not None:
                    if str(beat["brush"]).lower() not in VALID_BRUSH:
                        report.add_error(b_loc, f"Invalid brush {beat['brush']!r}")
                if "pick_stroke" in beat and beat["pick_stroke"] is not None:
                    if str(beat["pick_stroke"]).lower() not in VALID_PICK_STROKE:
                        report.add_error(b_loc, f"Invalid pick_stroke {beat['pick_stroke']!r}")
                if "ottava" in beat and beat["ottava"] is not None:
                    if str(beat["ottava"]) not in VALID_OTTAVA:
                        report.add_error(b_loc, f"Invalid ottava {beat['ottava']!r}")
                if "stem" in beat and beat["stem"] is not None:
                    if str(beat["stem"]) not in VALID_STEM_DIRS:
                        report.add_error(b_loc, f"Invalid stem direction {beat['stem']!r}")

                # Notes inside beat
                is_rest = bool(beat.get("rest", False))
                notes = beat.get("notes", [])
                if not isinstance(notes, list):
                    report.add_error(b_loc, "beat.notes must be a list.")
                    notes = []
                if is_rest and len(notes) > 0:
                    report.add_error(b_loc, "Beat marked rest=true cannot also contain notes.")

                notes_by_string: dict[int, dict[str, Any]] = {}
                for note_idx, note in enumerate(notes):
                    n_loc = f"bar {bar_num}, voice {voice_idx}, beat {beat_idx + 1}, note {note_idx + 1}"
                    if not isinstance(note, dict):
                        report.add_error(n_loc, "Note must be an object.")
                        continue
                    g_str = note.get("string")
                    fret = note.get("fret")
                    if not isinstance(g_str, int) or isinstance(g_str, bool) or not (1 <= g_str <= num_strings):
                        report.add_error(
                            n_loc,
                            f"Note string must be int 1..{num_strings} (1=highest, {num_strings}=lowest), got {g_str!r}",
                        )
                        continue
                    if not isinstance(fret, int) or isinstance(fret, bool) or not (0 <= fret <= fret_count):
                        report.add_error(
                            n_loc,
                            f"Note fret must be int 0..{fret_count}, got {fret!r}",
                        )
                        continue
                    if g_str in notes_by_string:
                        report.add_error(
                            n_loc,
                            f"Duplicate note on string {g_str} within the same beat.",
                        )
                    notes_by_string[g_str] = note

                    # Pitch check (supporting optional pitch_override in written treble-staff pitch)
                    gpif_s = guitar_string_to_gpif(g_str, num_strings)
                    open_midi = tuning_pitches[gpif_s]
                    harm = note.get("harmonic")
                    if harm is not None:
                        if isinstance(harm, str):
                            h_type = harm.lower()
                            h_fret = None
                        elif isinstance(harm, dict):
                            h_type = str(harm.get("type", "natural")).lower()
                            h_fret = harm.get("fret")
                        else:
                            report.add_error(n_loc, f"Invalid harmonic spec {harm!r}")
                            h_type, h_fret = "natural", None
                        if h_type not in VALID_HARMONIC_TYPES:
                            report.add_error(n_loc, f"Invalid harmonic type {h_type!r}")
                        midi = harmonic_sounding_midi(open_midi, capo, fret, h_type, h_fret)
                    else:
                        midi = open_midi + capo + fret

                    pitch_override = note.get("pitch_override")
                    if pitch_override is not None:
                        try:
                            staff_midi = parse_pitch_to_midi(pitch_override)
                            written_guitar_midi = staff_midi - 12
                            if not (0 <= written_guitar_midi <= 127):
                                report.add_error(
                                    n_loc,
                                    f"pitch_override {pitch_override!r} resolves to out-of-range guitar MIDI {written_guitar_midi}.",
                                )
                            else:
                                midi = (
                                    written_guitar_midi
                                    if capo_impacts_notation
                                    else (written_guitar_midi + capo)
                                )
                        except ValueError as exc:
                            report.add_error(n_loc, f"Invalid pitch_override: {exc}")

                    if not (0 <= midi <= 127):
                        report.add_error(
                            n_loc,
                            f"Computed MIDI pitch {midi} out of range 0..127 (string {g_str}, fret {fret}, capo {capo}).",
                        )

                    # HOPO
                    hopo = note.get("hopo")
                    if hopo is not None and str(hopo).lower() not in VALID_HOPO:
                        report.add_error(n_loc, f"Invalid hopo value {hopo!r}")

                    # Slide
                    if "slide" in note and note["slide"] is not None:
                        try:
                            s_list = _normalize_slides(note["slide"])
                            for sl in s_list:
                                if sl.lower() not in VALID_SLIDES:
                                    report.add_error(n_loc, f"Invalid slide type {sl!r}")
                        except ValueError as exc:
                            report.add_error(n_loc, str(exc))

                    # Vibrato
                    if "vibrato" in note and note["vibrato"] is not None:
                        v = note["vibrato"]
                        if v is not True and v is not False and str(v) not in VALID_VIBRATO:
                            report.add_error(n_loc, f"Invalid vibrato value {v!r}")

                    # Accents
                    for flag_key in ("accent", "heavy_accent", "staccato", "tenuto"):
                        if flag_key in note and not isinstance(note[flag_key], bool):
                            report.add_error(n_loc, f"'{flag_key}' must be boolean.")
                    if "accents" in note and note["accents"] is not None:
                        if not isinstance(note["accents"], list):
                            report.add_error(n_loc, "'accents' must be a list of strings.")
                        else:
                            for ac in note["accents"]:
                                if str(ac).lower() not in VALID_ACCENTS:
                                    report.add_error(n_loc, f"Invalid accent {ac!r}")

                    # Fingerings
                    if "left_finger" in note and note["left_finger"] is not None:
                        if str(note["left_finger"]) not in VALID_LEFT_FINGERS:
                            report.add_error(n_loc, f"Invalid left_finger {note['left_finger']!r}")
                    if "right_finger" in note and note["right_finger"] is not None:
                        if str(note["right_finger"]) not in VALID_RIGHT_FINGERS:
                            report.add_error(n_loc, f"Invalid right_finger {note['right_finger']!r}")

                    # Bend
                    if "bend" in note and note["bend"] is not None:
                        b = note["bend"]
                        if not isinstance(b, dict):
                            report.add_error(n_loc, "note.bend must be an object (e.g. {'semitones': 2}).")
                        else:
                            st = b.get("semitones", b.get("destination_value", 0))
                            if not isinstance(st, (int, float)):
                                report.add_error(n_loc, f"Invalid bend value {st!r}")

                stream.append((bar_num, beat_idx + 1, bool(grace), notes_by_string))

            # Exact rational measure duration check!
            if free_time:
                if voice_total <= 0:
                    report.add_error(v_loc, "Free-time voice must have positive total duration.")
            elif anacrusis:
                if voice_total <= 0 or voice_total > cur_bar_dur:
                    report.add_error(
                        v_loc,
                        f"Anacrusis voice duration {voice_total} must be in (0, {cur_bar_dur}] for time signature {cur_ts_str}.",
                    )
            else:
                if voice_total != cur_bar_dur:
                    diff = voice_total - cur_bar_dur
                    report.add_error(
                        v_loc,
                        f"Rhythm mismatch for {cur_ts_str}: voice totals {voice_total} whole-notes "
                        f"(expected {cur_bar_dur}, diff {diff:+}).",
                    )

    # 3. Check unclosed repeat
    if in_repeat:
        report.add_warning(
            f"bar {open_repeat_bar}",
            "repeat_start has no matching repeat_end later in the score.",
        )

    # 4. Check D.S. / Coda / Fine jump target existence (skipped in chunk_mode)
    if not chunk_mode:
        for j_bar, jump in used_jumps:
            loc = f"bar {j_bar}"
            if "DaSegnoSegno" in jump and "SegnoSegno" not in seen_targets:
                report.add_error(loc, f"Jump {jump!r} used without any 'SegnoSegno' target in score.")
            elif "DaSegno" in jump and "DaSegnoSegno" not in jump and "Segno" not in seen_targets:
                report.add_error(loc, f"Jump {jump!r} used without any 'Segno' target in score.")
            if "DoubleCoda" in jump and "DoubleCoda" not in seen_targets:
                report.add_error(loc, f"Jump {jump!r} used without any 'DoubleCoda' target in score.")
            elif "Coda" in jump and "DoubleCoda" not in jump and "Coda" not in seen_targets:
                report.add_error(loc, f"Jump {jump!r} used without any 'Coda' target in score.")
            if "AlFine" in jump and "Fine" not in seen_targets:
                report.add_error(loc, f"Jump {jump!r} used without any 'Fine' target in score.")

    # 5. Cross-beat & cross-bar Tie, HOPO, and Slide continuity per voice
    # Build volta and Coda predecessor maps so:
    # - the first bar of an alternate ending >= 2 resolves incoming tie_end/hopo against the
    #   last bar *before* ending [1] started rather than linearly against the end of ending [1];
    # - a bar with target "Coda" (or "DoubleCoda") resolves incoming tie_end/hopo against the
    #   bar with jump "DaCoda" (or "DaDoubleCoda") rather than linearly against the D.S. bar.
    volta_predecessor_bar: dict[int, int] = {}
    coda_predecessor_bar: dict[int, int] = {}
    cur_volta_anchor: int | None = None
    seen_non_first_ending = False
    prev_ae_tuple: tuple[int, ...] = ()
    for bar_idx, bar in enumerate(bars):
        b_num = base_bar_num + bar_idx
        if not isinstance(bar, dict):
            prev_ae_tuple = ()
            continue
        if bar.get("repeat_start"):
            cur_volta_anchor = None
            seen_non_first_ending = False
        ae_raw = bar.get("alternate_endings")
        ae_tuple: tuple[int, ...] = ()
        if isinstance(ae_raw, int) and not isinstance(ae_raw, bool) and 1 <= ae_raw <= 8:
            ae_tuple = (ae_raw,)
        elif isinstance(ae_raw, list) and all(
            isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= 8 for x in ae_raw
        ):
            ae_tuple = tuple(sorted(ae_raw))

        if 1 in ae_tuple and 1 not in prev_ae_tuple:
            cur_volta_anchor = b_num - 1 if bar_idx > 0 else None
            seen_non_first_ending = False
        elif ae_tuple and 1 not in ae_tuple and ae_tuple != prev_ae_tuple:
            if cur_volta_anchor is not None:
                volta_predecessor_bar[b_num] = cur_volta_anchor
            seen_non_first_ending = True
        elif not ae_tuple and seen_non_first_ending:
            cur_volta_anchor = None
            seen_non_first_ending = False
        prev_ae_tuple = ae_tuple

        dirs = bar.get("directions")
        if isinstance(dirs, dict):
            targets = dirs.get("target") or dirs.get("targets")
            if targets is not None:
                t_list = [targets] if isinstance(targets, str) else list(targets)
                if "Coda" in t_list and da_coda_bar is not None:
                    coda_predecessor_bar[b_num] = da_coda_bar
                if "DoubleCoda" in t_list and da_double_coda_bar is not None:
                    coda_predecessor_bar[b_num] = da_double_coda_bar

    branch_predecessor_bar: dict[int, tuple[int, str]] = {}
    for b_num, anchor in volta_predecessor_bar.items():
        branch_predecessor_bar[b_num] = (anchor, "pre-volta")
    for b_num, anchor in coda_predecessor_bar.items():
        branch_predecessor_bar[b_num] = (anchor, "DaCoda")

    for voice_idx, stream in sorted(voice_streams.items()):
        # Filter to non-grace beats for tie continuity (ties connect sounding beats)
        non_grace = [(b, bt, notes) for (b, bt, is_g, notes) in stream if not is_g]
        active_ties: dict[int, tuple[int, int, int]] = {}  # string -> (fret, origin_bar, origin_beat)
        end_of_bar_ties: dict[int, dict[int, tuple[int, int, int]]] = {}
        prev_bar_num: int | None = None

        for idx, (b_num, bt_num, notes_by_str) in enumerate(non_grace):
            is_branch_entry = False
            is_cross_chunk_coda_entry = False
            branch_label = ""
            branch_anchor: int | None = None
            expected_ties = active_ties

            if prev_bar_num is not None and b_num != prev_bar_num:
                end_of_bar_ties[prev_bar_num] = dict(active_ties)
                if b_num in branch_predecessor_bar:
                    branch_anchor, branch_label = branch_predecessor_bar[b_num]
                    # Any unclosed tie_start left open at the end of the previous bar
                    # cannot tie across into a disjoint alternate ending or Coda.
                    if prev_bar_num != branch_anchor:
                        for g_str, (prev_fret, p_bar, p_bt) in active_ties.items():
                            report.add_error(
                                f"bar {p_bar}, voice {voice_idx}, beat {p_bt}, string {g_str}",
                                f"tie_start (fret {prev_fret}) at end of bar {prev_bar_num} "
                                f"is not closed before {branch_label}-branched bar {b_num}.",
                            )
                    expected_ties = end_of_bar_ties.get(branch_anchor, {})
                    is_branch_entry = True
                elif chunk_mode and b_num in coda_target_bars:
                    is_cross_chunk_coda_entry = True
                    expected_ties = {}
            elif prev_bar_num is None and chunk_mode and b_num in coda_target_bars:
                is_cross_chunk_coda_entry = True
                expected_ties = {}

            # First check tie_end against expected_ties
            next_active: dict[int, tuple[int, int, int]] = {}
            for g_str, note in notes_by_str.items():
                n_loc = f"bar {b_num}, voice {voice_idx}, beat {bt_num}, string {g_str}"
                t_start = bool(note.get("tie_start", False))
                t_end = bool(note.get("tie_end", False))
                fret = note["fret"]

                if t_end:
                    if is_cross_chunk_coda_entry:
                        pass  # Cross-chunk DaCoda -> Coda tie validated on full-song assembly
                    elif g_str not in expected_ties:
                        if is_branch_entry and branch_anchor is not None:
                            report.add_error(
                                n_loc,
                                f"tie_end at start of branched bar has no matching tie_start at end of "
                                f"{branch_label} bar {branch_anchor} on string {g_str} in this voice.",
                            )
                        else:
                            report.add_error(
                                n_loc,
                                "tie_end has no matching preceding tie_start on the same string in this voice.",
                            )
                    else:
                        prev_fret, p_bar, p_bt = expected_ties[g_str]
                        if prev_fret != fret:
                            report.add_error(
                                n_loc,
                                f"tie_end fret {fret} does not match tie_start fret {prev_fret} from bar {p_bar}, beat {p_bt}.",
                            )
                if t_start:
                    next_active[g_str] = (fret, b_num, bt_num)

            # Check if any active_tie from the immediately previous linear beat was NOT closed
            # (For volta/Coda branch entry, the anchor bar's tie_start was already closed by its
            # linear successor, so the branched target may either tie from the anchor or attack fresh.)
            if not is_branch_entry and not is_cross_chunk_coda_entry:
                for g_str, (prev_fret, p_bar, p_bt) in expected_ties.items():
                    note_here = notes_by_str.get(g_str)
                    if not note_here or not bool(note_here.get("tie_end", False)):
                        report.add_error(
                            f"bar {p_bar}, voice {voice_idx}, beat {p_bt}, string {g_str}",
                            f"tie_start (fret {prev_fret}) is not followed by a matching tie_end on the next beat "
                            f"(bar {b_num}, beat {bt_num}).",
                        )
            active_ties = next_active
            prev_bar_num = b_num

        # Any ties still open at end of score
        for g_str, (prev_fret, p_bar, p_bt) in active_ties.items():
            report.add_error(
                f"bar {p_bar}, voice {voice_idx}, beat {p_bt}, string {g_str}",
                f"Dangling tie_start (fret {prev_fret}) at end of voice.",
            )

        # Precompute last-beat notes per bar for Coda / volta incoming HOPO resolution
        end_of_bar_notes: dict[int, dict[int, dict[str, Any]]] = {}
        for b_num_s, _, _, notes_s in stream:
            end_of_bar_notes[b_num_s] = notes_s

        # HOPO and shift/legato slide continuity across full stream (including grace -> main beat!)
        for idx, (b_num, bt_num, is_g, notes_by_str) in enumerate(stream):
            next_notes = stream[idx + 1][3] if idx + 1 < len(stream) else {}
            prev_notes = stream[idx - 1][3] if idx - 1 >= 0 else {}
            is_first_beat_of_bar = idx == 0 or stream[idx - 1][0] != b_num

            for g_str, note in notes_by_str.items():
                n_loc = f"bar {b_num}, voice {voice_idx}, beat {bt_num}, string {g_str}"
                hopo = str(note.get("hopo", "")).lower() if note.get("hopo") else ""
                fret = note["fret"]

                if hopo in ("origin", "both", "hammer", "pull"):
                    nxt = next_notes.get(g_str)
                    if nxt is None:
                        report.add_error(
                            n_loc,
                            f"hopo='{hopo}' requires a target note on string {g_str} in the immediately following beat.",
                        )
                    else:
                        if nxt["fret"] == fret:
                            report.add_error(
                                n_loc,
                                f"hopo='{hopo}' cannot connect identical frets ({fret} -> {nxt['fret']}) on string {g_str}.",
                            )
                        elif hopo == "hammer" and nxt["fret"] < fret:
                            report.add_error(
                                n_loc,
                                f"hopo='hammer' requires higher target fret, got {fret} -> {nxt['fret']}.",
                            )
                        elif hopo == "pull" and nxt["fret"] > fret:
                            report.add_error(
                                n_loc,
                                f"hopo='pull' requires lower target fret, got {fret} -> {nxt['fret']}.",
                            )

                if hopo == "destination":
                    if is_first_beat_of_bar and b_num in branch_predecessor_bar:
                        anchor_bar, b_label = branch_predecessor_bar[b_num]
                        prv = end_of_bar_notes.get(anchor_bar, {}).get(g_str)
                        if prv is None:
                            report.add_warning(
                                n_loc,
                                f"hopo='destination' at start of branched bar has no preceding note on "
                                f"string {g_str} at end of {b_label} bar {anchor_bar}.",
                            )
                    elif chunk_mode and is_first_beat_of_bar and b_num in coda_target_bars:
                        pass  # Cross-chunk DaCoda -> Coda HOPO validated on full-song assembly
                    else:
                        prv = prev_notes.get(g_str)
                        if prv is None:
                            report.add_warning(
                                n_loc,
                                f"hopo='destination' has no preceding note on string {g_str} in the previous beat.",
                            )

                # Slide continuity check for shift / legato
                if note.get("slide"):
                    try:
                        s_list = [x.lower() for x in _normalize_slides(note["slide"])]
                    except ValueError:
                        s_list = []
                    if any(s in ("shift", "legato") for s in s_list):
                        nxt = next_notes.get(g_str)
                        if nxt is None:
                            report.add_warning(
                                n_loc,
                                f"Slide {s_list} has no following note on string {g_str} in the next beat.",
                            )
                        elif nxt["fret"] == fret:
                            report.add_warning(
                                n_loc,
                                f"Slide {s_list} connects identical frets ({fret} -> {nxt['fret']}).",
                            )

    return report
