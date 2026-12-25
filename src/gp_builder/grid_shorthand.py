# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Compact tabular / event-list shorthand converter for fingerstyle guitar scores.

Designed to dramatically reduce syntax overhead and rational rhythm math errors for
lightweight LLMs by replacing verbose nested GP8 JSON with a 1-line-per-voice event DSL
(or compact JSON/JSONL), with strict rational accounting, cross-voice same-string unison
detection, optional rest auto-fill, and actionable plain-text fix checklists.

CLI usage:
    python -m src.gp_builder.grid_shorthand convert <in.txt|in.json> -o <out.json> [--auto-fill-rests] [--validate] [--chunk-mode]
    python -m src.gp_builder.grid_shorthand check <in.txt|in.json> [--auto-fill-rests] [--chunk-mode]
    python -m src.gp_builder.grid_shorthand from-json <in.json> -o <out.txt>
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from fractions import Fraction
import json
import pathlib
import re
import shlex
import sys
from typing import Any

from .music_theory import (
    GPIF_NOTE_VALUE_FRACTIONS,
    beat_duration_fraction,
    normalize_note_value,
    normalize_triplet_feel,
    parse_time_signature,
    parse_tuplet,
)
from .validator import ValidationReport, _extract_voices, validate_score

# Canonical rational duration -> (gpif_duration_name, dots, tuplet)
# Covers all standard, dotted, double-dotted, and common tuplet (3:2, 5:4, 6:4, 7:4) durations.
_FRACTION_TO_RHYTHM: dict[Fraction, tuple[str, int, Any]] = {
    Fraction(2, 1): ("double_whole", 0, None),
    Fraction(1, 1): ("whole", 0, None),
    Fraction(3, 2): ("whole", 1, None),
    Fraction(1, 2): ("half", 0, None),
    Fraction(3, 4): ("half", 1, None),
    Fraction(7, 8): ("half", 2, None),
    Fraction(1, 4): ("quarter", 0, None),
    Fraction(3, 8): ("quarter", 1, None),
    Fraction(7, 16): ("quarter", 2, None),
    Fraction(1, 8): ("8th", 0, None),
    Fraction(3, 16): ("8th", 1, None),
    Fraction(7, 32): ("8th", 2, None),
    Fraction(1, 16): ("16th", 0, None),
    Fraction(3, 32): ("16th", 1, None),
    Fraction(7, 64): ("16th", 2, None),
    Fraction(1, 32): ("32nd", 0, None),
    Fraction(3, 64): ("32nd", 1, None),
    Fraction(1, 64): ("64th", 0, None),
    Fraction(1, 128): ("128th", 0, None),
    # Triplets (3:2)
    Fraction(1, 3): ("half", 0, "triplet"),
    Fraction(1, 6): ("quarter", 0, "triplet"),
    Fraction(1, 12): ("8th", 0, "triplet"),
    Fraction(1, 24): ("16th", 0, "triplet"),
    Fraction(1, 48): ("32nd", 0, "triplet"),
    Fraction(1, 96): ("64th", 0, "triplet"),
    # Quintuplets (5:4)
    Fraction(1, 5): ("quarter", 0, [5, 4]),
    Fraction(1, 10): ("8th", 0, [5, 4]),
    Fraction(1, 20): ("16th", 0, [5, 4]),
    Fraction(1, 40): ("32nd", 0, [5, 4]),
    # Septuplets (7:4)
    Fraction(1, 7): ("quarter", 0, [7, 4]),
    Fraction(1, 14): ("8th", 0, [7, 4]),
    Fraction(1, 28): ("16th", 0, [7, 4]),
}

_SHORT_DUR_ALIASES: dict[str, str] = {
    "dw": "double_whole",
    "w": "whole",
    "1": "whole",
    "whole": "whole",
    "h": "half",
    "2": "half",
    "half": "half",
    "q": "quarter",
    "4": "quarter",
    "quarter": "quarter",
    "e": "8th",
    "8": "8th",
    "8th": "8th",
    "eighth": "8th",
    "s": "16th",
    "16": "16th",
    "16th": "16th",
    "sixteenth": "16th",
    "t": "32nd",
    "32": "32nd",
    "32nd": "32nd",
    "64": "64th",
    "64th": "64th",
    "128": "128th",
    "128th": "128th",
}

_SLIDE_SHORTHAND: dict[str, str] = {
    "l": "legato",
    "legato": "legato",
    "s": "shift",
    "shift": "shift",
    "ib": "into_from_below",
    "into_from_below": "into_from_below",
    "ia": "into_from_above",
    "into_from_above": "into_from_above",
    "od": "out_down",
    "out_down": "out_down",
    "ou": "out_up",
    "out_up": "out_up",
}

_REST_DECOMPOSITION_ORDER: list[tuple[Fraction, str, int]] = [
    (Fraction(1, 1), "whole", 0),
    (Fraction(3, 4), "half", 1),
    (Fraction(1, 2), "half", 0),
    (Fraction(3, 8), "quarter", 1),
    (Fraction(1, 4), "quarter", 0),
    (Fraction(3, 16), "8th", 1),
    (Fraction(1, 8), "8th", 0),
    (Fraction(3, 32), "16th", 1),
    (Fraction(1, 16), "16th", 0),
    (Fraction(1, 32), "32nd", 0),
    (Fraction(1, 64), "64th", 0),
]


@dataclass
class ShorthandIssue:
    level: str  # "error" | "warning" | "info"
    bar: int | None
    voice: int | None
    code: str
    message: str

    def format(self) -> str:
        loc_parts: list[str] = []
        if self.bar is not None:
            loc_parts.append(f"bar {self.bar}")
        if self.voice is not None:
            loc_parts.append(f"voice {self.voice}")
        loc = ", ".join(loc_parts) if loc_parts else "header"
        return f"[{self.level.upper()}] ({loc}) {self.code}: {self.message}"


@dataclass
class ConversionResult:
    score: dict[str, Any]
    issues: list[ShorthandIssue] = field(default_factory=list)
    validation_report: ValidationReport | None = None

    @property
    def ok(self) -> bool:
        has_err = any(i.level == "error" for i in self.issues)
        val_ok = self.validation_report.ok if self.validation_report is not None else True
        return (not has_err) and val_ok

    def format_checklist(self) -> str:
        lines: list[str] = []
        errs = [i for i in self.issues if i.level == "error"]
        warns = [i for i in self.issues if i.level == "warning"]
        infos = [i for i in self.issues if i.level == "info"]
        if errs:
            lines.append(f"=== Fix Checklist ({len(errs)} error(s)) ===")
            for idx, item in enumerate(errs, start=1):
                lines.append(f"{idx}. {item.format()}")
        if warns:
            lines.append(f"=== Warnings ({len(warns)}) ===")
            for item in warns:
                lines.append(f"- {item.format()}")
        if infos:
            lines.append(f"=== Auto-Fill / Notes ({len(infos)}) ===")
            for item in infos:
                lines.append(f"- {item.format()}")
        if self.validation_report is not None:
            if self.validation_report.errors:
                lines.append(f"=== Validator Errors ({len(self.validation_report.errors)}) ===")
                for idx, e in enumerate(self.validation_report.errors, start=1):
                    lines.append(f"{idx}. {e}")
            if self.validation_report.warnings:
                lines.append(f"=== Validator Warnings ({len(self.validation_report.warnings)}) ===")
                for w in self.validation_report.warnings:
                    lines.append(f"- {w}")
        if not lines:
            return "OK: 0 conversion errors, 0 cross-voice unisons, 0 validation errors."
        return "\n".join(lines)


def _strip_inline_comment(line: str) -> str:
    """Strip '#' comments outside single/double quotes."""
    in_quote: str | None = None
    for idx, ch in enumerate(line):
        if ch in ("'", '"'):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
        elif ch == "#" and in_quote is None:
            return line[:idx].strip()
    return line.strip()


def _parse_fraction(text: str) -> Fraction:
    s = text.strip()
    if "/" in s:
        a, b = s.split("/", 1)
        return Fraction(int(a.strip()), int(b.strip()))
    return Fraction(int(s), 1)


def _fraction_to_rhythm(frac: Fraction) -> tuple[str, int, Any]:
    if frac in _FRACTION_TO_RHYTHM:
        return _FRACTION_TO_RHYTHM[frac]
    raise ValueError(
        f"Duration fraction '{frac}' cannot be represented as a single standard GP8 note value "
        f"(use tied notes or explicit tuplet like '16*5:4')."
    )


def parse_duration_spec(spec: str) -> tuple[str, int, Any, str | None, Fraction]:
    """Parse a shorthand duration token into (gpif_dur, dots, tuplet, grace, exact_fraction).

    Accepts:
      - Fractions: '1/8', '3/16', '1/12', '1/20'
      - Short names: 'q', '8', '16', '8.', '4..', '16t', '16*5:4', '16*6:4'
      - Grace prefix: 'g16', 'g8', 'g16on' (contributes Fraction(0) to bar sum)
    """
    raw = spec.strip()
    grace: str | None = None
    if raw.lower().startswith("g") and len(raw) >= 2 and (raw[1].isdigit() or raw[1].lower() in ("q", "e", "s", "h", "w")):
        body = raw[1:]
        if body.lower().endswith("on"):
            grace = "on-beat"
            body = body[:-2]
        else:
            grace = "before-beat"
        raw = body

    # Explicit fraction e.g. 1/8, 3/16, 1/12 (optional tuplet override *5:4)
    if "/" in raw and "*" not in raw:
        frac = _parse_fraction(raw)
        dur_name, dots, tuplet = _fraction_to_rhythm(frac)
        eff_frac = Fraction(0, 1) if grace else frac
        return dur_name, dots, tuplet, grace, eff_frac

    # Named/numeric form: <base><dots?><tuplet?> e.g. '8.', '16t', '16*5:4', 'q.'
    m = re.match(r"^([A-Za-z0-9_]+?)(\.{0,2})(?:(t)|\*(\d+:\d+))?$", raw, flags=re.IGNORECASE)
    if not m:
        raise ValueError(f"Unrecognized duration token {spec!r}")
    base_tok = m.group(1).lower()
    dots = len(m.group(2) or "")
    tup_t = m.group(3)
    tup_ratio = m.group(4)
    if base_tok not in _SHORT_DUR_ALIASES:
        raise ValueError(f"Unknown base duration {base_tok!r} in {spec!r}")
    dur_name = _SHORT_DUR_ALIASES[base_tok]
    tuplet: Any = None
    if tup_t:
        tuplet = "triplet"
    elif tup_ratio:
        a, b = tup_ratio.split(":", 1)
        tuplet = [int(a), int(b)]
    eff_frac = beat_duration_fraction(dur_name, dots=dots, tuplet=tuplet, grace=grace)
    return dur_name, dots, tuplet, grace, eff_frac


def _parse_single_note_spec(token: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Parse one note token like '1:5', '~2:3~', '1:<12>', '2:3h5', '1:5/l', '3:x'.

    Returns ``(note_dict, optional_split_second_note_dict)``.
    The second element is non-None only for inline HOPO pairs like ``2:3h5`` or ``2:5p3``,
    which expand cleanly into two equal half-duration beats.
    """
    s = token.strip()
    tie_end = False
    tie_start = False

    if s.startswith("~"):
        tie_end = True
        s = s[1:]
    if s.endswith("~"):
        tie_start = True
        s = s[:-1]

    if ":" not in s:
        raise ValueError(f"Note token {token!r} must be '<string>:<fret>' (e.g. '1:5')")
    str_part, fret_part = s.split(":", 1)
    g_str = int(str_part.strip())
    fp = fret_part.strip()

    if fp.startswith("~"):
        tie_end = True
        fp = fp[1:]
    if fp.endswith("~"):
        tie_start = True
        fp = fp[:-1]

    # Parse trailing slide suffix '/l', '/s', '/ib', '/ia', '/od', '/ou'
    # Peel trailing '>' accent only if it is NOT closing a '<N>' natural harmonic (e.g. '1:<12>' vs '1:<12>>' or '1:5/l>')
    post_accent = False
    if fp.endswith(">") and not re.search(r"<\d+(?:\.\d+)?>$", fp):
        post_accent = True
        fp = fp[:-1]
    slides: list[str] = []
    if "/" in fp:
        parts = fp.split("/")
        fp = parts[0]
        for sl_tok in parts[1:]:
            sl_key = sl_tok.strip().lower()
            if sl_key not in _SLIDE_SHORTHAND:
                m_sl_fret = re.match(r"^(s|l|shift|legato)(\d+)$", sl_key)
                if m_sl_fret:
                    short_sl = "s" if m_sl_fret.group(1).startswith("s") else "l"
                    tgt_f = m_sl_fret.group(2)
                    raise ValueError(
                        f"Slide suffix '/{sl_tok}' in {token!r} must not include target fret '{tgt_f}'; "
                        f"write bare '/{short_sl}' on this note and put fret {tgt_f} on the following beat."
                    )
                raise ValueError(f"Unknown slide suffix '/{sl_tok}' in {token!r}")
            slides.append(_SLIDE_SHORTHAND[sl_key])

    # Parse inline HOPO pair e.g. '3h5' or '5p3'
    m_pair = re.match(r"^(\d+)([hpHP])(\d+)$", fp)
    if m_pair:
        f1 = int(m_pair.group(1))
        kind = "hammer" if m_pair.group(2).lower() == "h" else "pull"
        f2 = int(m_pair.group(3))
        n1: dict[str, Any] = {"string": g_str, "fret": f1, "hopo": kind}
        if tie_end:
            n1["tie_end"] = True
        n2: dict[str, Any] = {"string": g_str, "fret": f2}
        if tie_start:
            n2["tie_start"] = True
        if post_accent:
            n1["accent"] = True
        if slides:
            n2["slide"] = slides[0] if len(slides) == 1 else slides
        return n1, n2

    note: dict[str, Any] = {"string": g_str}

    # Natural harmonic '<12>', '<7>', '<3.2>' (with optional trailing modifiers like '>', 't', 'g')
    m_nh_angle = re.match(r"^<(\d+(?:\.\d+)?)>(.*)$", fp)
    if m_nh_angle:
        hf = float(m_nh_angle.group(1))
        note["fret"] = int(round(hf))
        note["harmonic"] = {"type": "natural", "fret": hf} if not hf.is_integer() else "natural"
        rest_mod = m_nh_angle.group(2).strip()
    elif re.match(r"^x(.*)$", fp, flags=re.IGNORECASE):
        m_dead = re.match(r"^x(.*)$", fp, flags=re.IGNORECASE)
        assert m_dead is not None
        note["fret"] = 0
        note["dead"] = True
        rest_mod = m_dead.group(1).strip()
    else:
        # Standard fret + optional suffixes: nh, ah[N], ho, hd, hb, h, p, g, vw, v, t, >
        m_std = re.match(r"^(\d+)(.*)$", fp)
        if not m_std:
            raise ValueError(f"Cannot parse fret spec {fp!r} in {token!r}")
        fret = int(m_std.group(1))
        rest_mod = m_std.group(2).strip()
        note["fret"] = fret

    # Consume known modifier tokens from rest_mod
    rest = rest_mod
    while rest:
        low = rest.lower()
        if low.startswith("nh"):
            note["harmonic"] = "natural"
            rest = rest[2:]
        elif low.startswith("ah"):
            m_ah = re.match(r"^ah(\d+(?:\.\d+)?)", rest, flags=re.IGNORECASE)
            if m_ah:
                hf = float(m_ah.group(1))
                note["harmonic"] = {"type": "artificial", "fret": hf}
                rest = rest[m_ah.end() :]
            else:
                note["harmonic"] = "artificial"
                rest = rest[2:]
        elif low.startswith("ho"):
            note["hopo"] = "origin"
            rest = rest[2:]
        elif low.startswith("hd"):
            note["hopo"] = "destination"
            rest = rest[2:]
        elif low.startswith("hb"):
            note["hopo"] = "both"
            rest = rest[2:]
        elif low.startswith("h"):
            note["hopo"] = "hammer"
            rest = rest[1:]
        elif low.startswith("p"):
            note["hopo"] = "pull"
            rest = rest[1:]
        elif low.startswith("vw"):
            note["vibrato"] = "wide"
            rest = rest[2:]
        elif low.startswith("v"):
            note["vibrato"] = "slight"
            rest = rest[1:]
        elif low.startswith("g"):
            note["ghost"] = True
            rest = rest[1:]
        elif low.startswith("t"):
            note["tapped"] = True
            rest = rest[1:]
        elif rest.startswith(">"):
            note["accent"] = True
            rest = rest[1:]
        else:
            raise ValueError(f"Unknown note modifier {rest!r} in {token!r}")

    if post_accent:
        note["accent"] = True
    if tie_end:
        note["tie_end"] = True
    if tie_start:
        note["tie_start"] = True
    if slides:
        note["slide"] = slides[0] if len(slides) == 1 else slides
    return note, None


def _parse_beat_attrs(attr_str: str) -> dict[str, Any]:
    """Parse optional beat attribute block '[dyn=mf,arp=down,lr,8va,text=\"CVII\"]'."""
    out: dict[str, Any] = {}
    if not attr_str:
        return out
    # Split on commas outside quotes
    items: list[str] = []
    cur: list[str] = []
    in_q: str | None = None
    for ch in attr_str:
        if ch in ("'", '"'):
            if in_q is None:
                in_q = ch
            elif in_q == ch:
                in_q = None
            cur.append(ch)
        elif ch == "," and in_q is None:
            items.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        items.append("".join(cur).strip())

    for item in items:
        if not item:
            continue
        if "=" in item:
            k, v = item.split("=", 1)
            k = k.strip().lower()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            if k in ("dyn", "dynamic"):
                out["dynamic"] = v.upper()
            elif k in ("arp", "arpeggio"):
                out["arpeggio"] = v.lower()
            elif k == "brush":
                out["brush"] = v.lower()
            elif k in ("hp", "hairpin"):
                out["hairpin"] = v.lower()
            elif k == "ottava":
                out["ottava"] = v
            elif k == "stem":
                out["stem"] = v.lower()
            elif k == "chord":
                out["chord"] = v
            elif k == "text":
                out["text"] = v
            else:
                raise ValueError(f"Unknown beat attribute key {k!r}")
        else:
            flag = item.strip().lower()
            if flag in ("lr", "let_ring"):
                out["let_ring"] = True
            elif flag in ("pm", "palm_mute"):
                out["palm_mute"] = True
            elif flag in ("accent", ">"):
                out["_beat_accent"] = True
            elif flag in ("8va", "8vb", "15ma", "15mb"):
                out["ottava"] = flag
            elif flag in ("cresc", "crescendo", "dim", "decrescendo"):
                out["hairpin"] = flag
            else:
                raise ValueError(f"Unknown beat flag {item!r}")
    return out


def _tokenize_voice_events(text: str) -> list[str]:
    """Split a voice line into event tokens while keeping '(...)' and '[...]' intact."""
    tokens: list[str] = []
    cur: list[str] = []
    depth_paren = 0
    depth_brack = 0
    in_q: str | None = None

    for ch in text:
        if ch in ("'", '"'):
            if in_q is None:
                in_q = ch
            elif in_q == ch:
                in_q = None
            cur.append(ch)
        elif in_q is not None:
            cur.append(ch)
        elif ch == "(":
            depth_paren += 1
            cur.append(ch)
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
            cur.append(ch)
        elif ch == "[":
            depth_brack += 1
            cur.append(ch)
        elif ch == "]":
            depth_brack = max(0, depth_brack - 1)
            cur.append(ch)
        elif (ch.isspace() or ch == "|") and depth_paren == 0 and depth_brack == 0:
            if cur:
                tokens.append("".join(cur))
                cur = []
        else:
            cur.append(ch)
    if cur:
        tokens.append("".join(cur))
    return tokens


_EVENT_RE = re.compile(
    r"^(?:(?P<onset>[0-9]+(?:/[0-9]+)?):)?(?P<dur>[^(\[\s]+)\((?P<notes>[^)]*)\)(?:\[(?P<attrs>[^\]]*)\])?$"
)


def _parse_voice_token(
    tok: str,
) -> tuple[Fraction | None, list[tuple[dict[str, Any], Fraction]]]:
    """Parse one event token into ``(optional_explicit_onset, [(beat_dict, dur_fraction), ...])``."""
    m = _EVENT_RE.match(tok.strip())
    if not m:
        raise ValueError(
            f"Malformed event token {tok!r}; expected '[onset:]dur(notes)[attrs]', "
            f"e.g. '0:1/8(1:5,3:0)' or '1/4(r)'."
        )
    onset = _parse_fraction(m.group("onset")) if m.group("onset") else None
    dur_name, dots, tuplet, grace, frac = parse_duration_spec(m.group("dur"))
    notes_raw = m.group("notes").strip()
    attrs = _parse_beat_attrs(m.group("attrs") or "")
    beat_accent = bool(attrs.pop("_beat_accent", False))

    if not notes_raw or notes_raw.lower() in ("r", "rest", "-"):
        beat: dict[str, Any] = {"duration": dur_name, "rest": True}
        if dots:
            beat["dots"] = dots
        if tuplet is not None:
            beat["tuplet"] = tuplet
        if grace:
            beat["grace"] = grace
        beat.update(attrs)
        return onset, [(beat, frac)]

    note_tokens = [x.strip() for x in notes_raw.split(",") if x.strip()]
    first_notes: list[dict[str, Any]] = []
    second_notes: list[dict[str, Any]] = []
    has_split = False
    for nt in note_tokens:
        n1, n2 = _parse_single_note_spec(nt)
        first_notes.append(n1)
        if n2 is not None:
            has_split = True
            second_notes.append(n2)
        else:
            # If another note in the same chord splits (e.g. 1/8(1:0,2:3h5)), sustain this note across both halves
            second_notes.append(
                {
                    "string": n1["string"],
                    "fret": n1["fret"],
                    "tie_end": True,
                    **({"tie_start": True} if n1.get("tie_start") else {}),
                }
            )

    if not has_split:
        if beat_accent:
            for n in first_notes:
                n["accent"] = True
        beat = {"duration": dur_name, "notes": first_notes}
        if dots:
            beat["dots"] = dots
        if tuplet is not None:
            beat["tuplet"] = tuplet
        if grace:
            beat["grace"] = grace
        beat.update(attrs)
        return onset, [(beat, frac)]

    # Split inline HOPO pair (e.g. 1/8(2:3h5) -> two 1/16 beats)
    half_frac = frac / 2
    if grace:
        half_dur, half_dots, half_tup = dur_name, dots, tuplet
    else:
        half_dur, half_dots, half_tup = _fraction_to_rhythm(half_frac)
    # Mark sustained non-splitting chord notes with tie_start on beat 1
    for n1, n2 in zip(first_notes, second_notes):
        if n2.get("tie_end"):
            n1["tie_start"] = True
    if beat_accent:
        for n1 in first_notes:
            n1["accent"] = True

    b1: dict[str, Any] = {"duration": half_dur, "notes": first_notes}
    b2: dict[str, Any] = {"duration": half_dur, "notes": second_notes}
    for b in (b1, b2):
        if half_dots:
            b["dots"] = half_dots
        if half_tup is not None:
            b["tuplet"] = half_tup
        if grace:
            b["grace"] = grace
    b1.update(attrs)
    return onset, [(b1, Fraction(0, 1) if grace else half_frac), (b2, Fraction(0, 1) if grace else half_frac)]


def _decompose_rest_beats(missing: Fraction) -> list[dict[str, Any]] | None:
    """Decompose a positive missing duration into standard rest beats, or None if non-dyadic."""
    rem = missing
    out: list[dict[str, Any]] = []
    for frac, dur_name, dots in _REST_DECOMPOSITION_ORDER:
        while rem >= frac:
            b: dict[str, Any] = {"duration": dur_name, "rest": True}
            if dots:
                b["dots"] = dots
            out.append(b)
            rem -= frac
    return out if rem == 0 else None


def _parse_key_spec(val: str) -> dict[str, Any]:
    s = val.strip()
    mode = "Minor" if "minor" in s.lower() or s.lower().endswith("m") and "#" not in s and "b" not in s and not s[0].isdigit() else "Major"
    m_num = re.match(r"^([+-]?\d+)\s*(#|b|s|f)?(?:\s+(major|minor))?$", s, flags=re.IGNORECASE)
    if m_num:
        n = int(m_num.group(1))
        sign_ch = (m_num.group(2) or "").lower()
        if sign_ch in ("b", "f") and n > 0:
            n = -n
        if m_num.group(3):
            mode = m_num.group(3).capitalize()
        return {"accidentals": n, "mode": mode}
    raise ValueError(f"Unrecognized key spec {val!r}; expected e.g. '2#', '3b', '0', or '-2 Minor'.")


def _parse_tempo_spec(val: str) -> Any:
    parts = shlex.split(val)
    if not parts:
        return 120
    bpm = float(parts[0]) if "." in parts[0] else int(parts[0])
    if len(parts) == 1:
        return bpm
    out: dict[str, Any] = {"bpm": bpm}
    unit_known = {"eighth", "8th", "quarter", "dotted_quarter", "half", "dotted_half"}
    rest = parts[1:]
    if rest and rest[0].lower() in unit_known:
        out["unit"] = rest[0].lower()
        rest = rest[1:]
    if rest:
        out["text"] = " ".join(rest)
    return out


def detect_cross_voice_unisons(score: dict[str, Any]) -> list[ShorthandIssue]:
    """Detect exact rational onset same-string collisions across different voices in every bar."""
    issues: list[ShorthandIssue] = []
    for bar_idx, bar in enumerate(score.get("bars") or []):
        bnum = int(bar.get("number", bar_idx + 1))
        try:
            voices_map = _extract_voices(bar)
        except ValueError:
            continue
        if len(voices_map) <= 1:
            continue

        # Map (onset_fraction, string) -> list of (voice_idx, fret, is_tie_end)
        events: dict[tuple[Fraction, int], list[tuple[int, int, bool]]] = {}
        for v_idx, beats in sorted(voices_map.items()):
            if not isinstance(beats, list):
                continue
            cursor = Fraction(0, 1)
            for beat in beats:
                if not isinstance(beat, dict):
                    continue
                dur_raw = beat.get("duration")
                grace = beat.get("grace")
                try:
                    b_dur = (
                        beat_duration_fraction(
                            dur_raw,
                            dots=int(beat.get("dots", 0)),
                            tuplet=beat.get("tuplet"),
                            grace=grace,
                        )
                        if dur_raw
                        else Fraction(0, 1)
                    )
                except ValueError:
                    b_dur = Fraction(0, 1)
                if not beat.get("rest") and not grace:
                    for note in beat.get("notes") or []:
                        g_str = note.get("string")
                        fret = note.get("fret")
                        if isinstance(g_str, int) and isinstance(fret, int):
                            events.setdefault((cursor, g_str), []).append(
                                (v_idx, fret, bool(note.get("tie_end", False)))
                            )
                cursor += b_dur

        for (onset, g_str), hits in sorted(events.items()):
            distinct_voices = {h[0] for h in hits}
            if len(distinct_voices) > 1:
                desc = ", ".join(
                    f"v{v}:fret {f}{'(tie)' if te else ''}" for v, f, te in hits
                )
                issues.append(
                    ShorthandIssue(
                        level="warning",
                        bar=bnum,
                        voice=None,
                        code="CROSS_VOICE_UNISON",
                        message=(
                            f"String {g_str} occurs simultaneously at onset {onset} in multiple voices "
                            f"({desc}) — remove duplicate to prevent GP8 double-pluck."
                        ),
                    )
                )
    return issues


def parse_shorthand_text(
    text: str,
    auto_fill_rests: bool = False,
    validate: bool = True,
    chunk_mode: bool = False,
) -> ConversionResult:
    """Parse compact grid-shorthand text into a standard GP8 score JSON + diagnostics."""
    issues: list[ShorthandIssue] = []
    meta: dict[str, Any] = {}
    track: dict[str, Any] = {"tuning": "standard", "capo": 0}
    layout: dict[str, Any] = {}
    score: dict[str, Any] = {
        "meta": meta,
        "track": track,
        "time_signature": "4/4",
        "key": {"accidentals": 0, "mode": "Major"},
        "tempo": 120,
        "bars": [],
    }

    bars_raw: list[dict[str, Any]] = []
    cur_bar: dict[str, Any] | None = None
    cur_voice_idx: int | None = None

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = _strip_inline_comment(raw_line)
        if not line:
            continue

        # Bar header: 'bar N ...'
        if re.match(r"^bar\s+\d+", line, flags=re.IGNORECASE):
            parts = shlex.split(line)
            bnum = int(parts[1])
            cur_bar = {"number": bnum, "_voice_tokens": {}}
            cur_voice_idx = None
            for opt in parts[2:]:
                if "=" in opt:
                    k, v = opt.split("=", 1)
                    kl = k.strip().lower()
                    if kl in ("ts", "time_signature"):
                        cur_bar["time_signature"] = v.strip()
                    elif kl == "key":
                        try:
                            cur_bar["key"] = _parse_key_spec(v)
                        except ValueError as exc:
                            issues.append(ShorthandIssue("error", bnum, None, "PARSE_ERROR", str(exc)))
                    elif kl == "tempo":
                        cur_bar["tempo"] = _parse_tempo_spec(v)
                    elif kl == "triplet_feel":
                        cur_bar["triplet_feel"] = v.strip()
                    elif kl == "repeat_end":
                        cur_bar["repeat_end"] = True
                        cur_bar["repeat_count"] = int(v)
                    elif kl in ("volta", "alternate_endings"):
                        cur_bar["alternate_endings"] = [int(x) for x in v.split(",") if x.strip()]
                    elif kl == "section":
                        if ":" in v:
                            lt, tx = v.split(":", 1)
                            cur_bar["section"] = {"letter": lt.strip(), "text": tx.strip()}
                        else:
                            cur_bar["section"] = v.strip()
                    elif kl == "text":
                        cur_bar["_bar_text"] = v
                    elif kl == "fermata":
                        # e.g. fermata=2/1:medium or fermata=0/1
                        fparts = v.split(":")
                        fm: dict[str, Any] = {"offset": fparts[0].strip(), "type": "Medium"}
                        if len(fparts) >= 2:
                            fm["type"] = fparts[1].strip().capitalize()
                        if len(fparts) >= 3:
                            fm["length"] = float(fparts[2].strip())
                        cur_bar.setdefault("fermatas", []).append(fm)
                    elif kl == "target":
                        cur_bar.setdefault("directions", {}).setdefault("target", []).append(v.strip())
                    elif kl == "jump":
                        cur_bar.setdefault("directions", {}).setdefault("jump", []).append(v.strip())
                    else:
                        issues.append(
                            ShorthandIssue("error", bnum, None, "UNKNOWN_BAR_OPTION", f"Line {line_no}: unknown bar option {opt!r}")
                        )
                else:
                    fl = opt.strip().lower()
                    if fl == "anacrusis":
                        cur_bar["anacrusis"] = True
                    elif fl == "free_time":
                        cur_bar["free_time"] = True
                    elif fl == "repeat_start":
                        cur_bar["repeat_start"] = True
                    elif fl == "repeat_end":
                        cur_bar["repeat_end"] = True
                        cur_bar["repeat_count"] = 2
                    elif fl == "double_bar":
                        cur_bar["double_bar"] = True
                    else:
                        issues.append(
                            ShorthandIssue("error", bnum, None, "UNKNOWN_BAR_FLAG", f"Line {line_no}: unknown bar flag {opt!r}")
                        )
            bars_raw.append(cur_bar)
            continue

        # Voice line: 'v0: ...' or continuation line under an open voice
        m_voice = re.match(r"^v([0-3])\s*:\s*(.*)$", line, flags=re.IGNORECASE)
        if m_voice:
            if cur_bar is None:
                issues.append(
                    ShorthandIssue("error", None, int(m_voice.group(1)), "VOICE_BEFORE_BAR", f"Line {line_no}: voice line appeared before any 'bar N' header.")
                )
                continue
            cur_voice_idx = int(m_voice.group(1))
            toks = _tokenize_voice_events(m_voice.group(2))
            cur_bar["_voice_tokens"].setdefault(cur_voice_idx, []).extend(toks)
            continue

        if cur_bar is not None and cur_voice_idx is not None and (raw_line[0].isspace() or "(" in line):
            cur_bar["_voice_tokens"].setdefault(cur_voice_idx, []).extend(_tokenize_voice_events(line))
            continue

        # Header metadata key: value
        if cur_bar is None and ":" in line:
            k, v = line.split(":", 1)
            kl = k.strip().lower().replace("-", "_").replace(" ", "_")
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            if kl in ("title", "subtitle", "artist", "album", "words", "music", "composer", "words_and_music", "copyright", "tabber", "instructions", "notices"):
                if kl == "composer":
                    meta["music"] = v
                else:
                    meta[kl] = v
            elif kl == "tuning":
                parts_t = [p.strip() for p in re.split(r"[\s,]+", v) if p.strip()]
                track["tuning"] = parts_t if len(parts_t) >= 4 else v
            elif kl == "tuning_label":
                track["tuning_label"] = v
            elif kl == "capo":
                track["capo"] = int(v)
            elif kl == "capo_impacts_notation":
                track["capo_impacts_notation"] = v.lower() in ("true", "1", "yes")
            elif kl == "fret_count":
                track["fret_count"] = int(v)
            elif kl == "key":
                try:
                    score["key"] = _parse_key_spec(v)
                except ValueError as exc:
                    issues.append(ShorthandIssue("error", None, None, "HEADER_ERROR", str(exc)))
            elif kl in ("ts", "time_signature"):
                score["time_signature"] = v
            elif kl == "tempo":
                score["tempo"] = _parse_tempo_spec(v)
            elif kl == "triplet_feel":
                score["triplet_feel"] = v
            elif kl == "default_dynamic":
                score["default_dynamic"] = v.upper()
            elif kl == "bars_per_line":
                layout["bars_per_line"] = int(v)
            else:
                issues.append(
                    ShorthandIssue("warning", None, None, "UNKNOWN_HEADER", f"Line {line_no}: ignored unknown header key {kl!r}")
                )
            continue

        issues.append(
            ShorthandIssue("error", cur_bar["number"] if cur_bar else None, cur_voice_idx, "SYNTAX_ERROR", f"Line {line_no}: could not parse line {line!r}")
        )

    if layout:
        score["layout"] = layout

    # Convert parsed bars & run strict rational duration accounting per bar/voice
    cur_ts_str = str(score.get("time_signature", "4/4"))
    try:
        _, _, cur_bar_dur = parse_time_signature(cur_ts_str)
    except ValueError as exc:
        issues.append(ShorthandIssue("error", None, None, "TIME_SIGNATURE", str(exc)))
        cur_bar_dur = Fraction(1, 1)

    for b_raw in bars_raw:
        bnum = b_raw["number"]
        vtoks: dict[int, list[str]] = b_raw.pop("_voice_tokens")
        bar_text = b_raw.pop("_bar_text", None)

        if b_raw.get("time_signature"):
            cur_ts_str = str(b_raw["time_signature"])
            try:
                _, _, cur_bar_dur = parse_time_signature(cur_ts_str)
            except ValueError as exc:
                issues.append(ShorthandIssue("error", bnum, None, "TIME_SIGNATURE", str(exc)))

        is_anacrusis = bool(b_raw.get("anacrusis", False))
        is_free_time = bool(b_raw.get("free_time", False))
        voices_out: dict[str, list[dict[str, Any]]] = {}

        for v_idx in sorted(vtoks.keys()):
            beats_out: list[dict[str, Any]] = []
            cursor = Fraction(0, 1)
            for tok in vtoks[v_idx]:
                try:
                    exp_onset, parsed_beats = _parse_voice_token(tok)
                except ValueError as exc:
                    issues.append(ShorthandIssue("error", bnum, v_idx, "TOKEN_ERROR", str(exc)))
                    continue

                if exp_onset is not None and exp_onset != cursor:
                    diff = exp_onset - cursor
                    if diff > 0:
                        issues.append(
                            ShorthandIssue(
                                "error",
                                bnum,
                                v_idx,
                                "ONSET_GAP",
                                f"Token {tok!r} starts at onset {exp_onset}, but previous beats ended at {cursor} "
                                f"(missing_duration = {diff}).",
                            )
                        )
                    else:
                        issues.append(
                            ShorthandIssue(
                                "error",
                                bnum,
                                v_idx,
                                "ONSET_OVERLAP",
                                f"Token {tok!r} starts at onset {exp_onset}, but previous beats already reached {cursor} "
                                f"(overflow = {-diff}).",
                            )
                        )

                for bt, b_frac in parsed_beats:
                    # Gentle check: warn if an artificial harmonic HFret looks like an absolute
                    # touch fret (e.g. '4ah16' instead of relative offset '4ah12').
                    if not bt.get("rest"):
                        for nt in bt.get("notes") or []:
                            harm = nt.get("harmonic")
                            if isinstance(harm, dict) and str(harm.get("type", "")).lower() == "artificial":
                                hf = harm.get("fret")
                                fr = nt.get("fret", 0)
                                if isinstance(hf, (int, float)) and isinstance(fr, int) and fr > 0:
                                    hf_r = round(float(hf), 1)
                                    common_offsets = {12.0, 7.0, 5.0, 4.0, 3.0, 3.2, 9.0, 19.0, 24.0}
                                    if hf_r not in common_offsets and (hf_r - fr) in (12.0, 7.0, 5.0):
                                        rel = int(round(hf_r - fr))
                                        issues.append(
                                            ShorthandIssue(
                                                "warning",
                                                bnum,
                                                v_idx,
                                                "SUSPECT_AH_OFFSET",
                                                f"String {nt.get('string')} fret {fr} uses ah{hf:g}, which looks like an "
                                                f"absolute touch fret; ah<offset> takes the relative overtone offset "
                                                f"(did you mean '{nt.get('string')}:{fr}ah{rel}' so GP8 displays '{fr} <{int(round(hf_r))}>'?).",
                                            )
                                        )
                    beats_out.append(bt)
                    cursor += b_frac

            # Strict duration check (never silently mask unless --auto-fill-rests is explicitly set)
            if not is_anacrusis and not is_free_time and beats_out:
                if cursor < cur_bar_dur:
                    missing = cur_bar_dur - cursor
                    if auto_fill_rests:
                        rest_beats = _decompose_rest_beats(missing)
                        if rest_beats is not None:
                            beats_out.extend(rest_beats)
                            issues.append(
                                ShorthandIssue(
                                    "info",
                                    bnum,
                                    v_idx,
                                    "AUTO_FILLED_REST",
                                    f"Auto-filled trailing missing_duration={missing} with {len(rest_beats)} rest beat(s) for {cur_ts_str}.",
                                )
                            )
                        else:
                            issues.append(
                                ShorthandIssue(
                                    "error",
                                    bnum,
                                    v_idx,
                                    "MISSING_DURATION",
                                    f"Voice sum = {cursor}, expected {cur_bar_dur} ({cur_ts_str}): "
                                    f"missing_duration = {missing} (cannot auto-fill non-dyadic remainder).",
                                )
                            )
                    else:
                        issues.append(
                            ShorthandIssue(
                                "error",
                                bnum,
                                v_idx,
                                "MISSING_DURATION",
                                f"Voice sum = {cursor}, expected {cur_bar_dur} ({cur_ts_str}): "
                                f"missing_duration = {missing} (add rest(s) totaling {missing} or pass --auto-fill-rests).",
                            )
                        )
                elif cursor > cur_bar_dur:
                    overflow = cursor - cur_bar_dur
                    issues.append(
                        ShorthandIssue(
                            "error",
                            bnum,
                            v_idx,
                            "OVERFLOW",
                            f"Voice sum = {cursor}, expected {cur_bar_dur} ({cur_ts_str}): "
                            f"overflow = +{overflow} (trim {overflow} from this voice).",
                        )
                    )

            voices_out[str(v_idx)] = beats_out

        # Attach bar-level text to beat 0 of voice 0 if provided on bar header
        if bar_text:
            v0 = voices_out.get("0")
            if v0:
                existing_txt = v0[0].get("text")
                v0[0]["text"] = f"{bar_text} {existing_txt}".strip() if existing_txt else bar_text

        b_raw["voices"] = voices_out
        score["bars"].append(b_raw)

    # Automatic cross-voice same-string unison detection
    issues.extend(detect_cross_voice_unisons(score))

    val_report = validate_score(score, chunk_mode=chunk_mode) if validate else None
    return ConversionResult(score=score, issues=issues, validation_report=val_report)


def parse_shorthand_json(
    data: dict[str, Any],
    auto_fill_rests: bool = False,
    validate: bool = True,
    chunk_mode: bool = False,
) -> ConversionResult:
    """Convert compact JSON shorthand (bars containing 'v0'/'v1' event strings) to full GP8 JSON."""
    lines: list[str] = []
    meta = data.get("meta") or {}
    for k, v in meta.items():
        if v:
            lines.append(f"{k}: {v}")
    for k in ("title", "artist", "composer", "music", "album", "tabber"):
        if k in data and data[k] and k not in meta:
            lines.append(f"{k}: {data[k]}")
    track = data.get("track") or {}
    if "tuning" in track:
        t = track["tuning"]
        lines.append(f"tuning: {' '.join(t) if isinstance(t, list) else t}")
    elif "tuning" in data:
        t = data["tuning"]
        lines.append(f"tuning: {' '.join(t) if isinstance(t, list) else t}")
    for k in ("capo", "capo_impacts_notation", "tuning_label", "fret_count"):
        val = track.get(k, data.get(k))
        if val is not None:
            lines.append(f"{k}: {val}")
    if "key" in data:
        kd = data["key"]
        if isinstance(kd, dict):
            lines.append(f"key: {kd.get('accidentals', 0)} {kd.get('mode', 'Major')}")
        else:
            lines.append(f"key: {kd}")
    if "time_signature" in data or "ts" in data:
        lines.append(f"ts: {data.get('time_signature', data.get('ts'))}")
    if "tempo" in data:
        tp = data["tempo"]
        if isinstance(tp, dict):
            parts = [str(tp.get("bpm", 120))]
            if tp.get("unit"):
                parts.append(str(tp["unit"]))
            if tp.get("text"):
                parts.append(json.dumps(str(tp["text"])))
            lines.append("tempo: " + " ".join(parts))
        else:
            lines.append(f"tempo: {tp}")
    if data.get("triplet_feel"):
        lines.append(f"triplet_feel: {data['triplet_feel']}")
    if data.get("default_dynamic"):
        lines.append(f"default_dynamic: {data['default_dynamic']}")

    for idx, b in enumerate(data.get("bars") or []):
        bnum = int(b.get("number", b.get("bar", idx + 1)))
        hdr = [f"bar {bnum}"]
        for k in ("ts", "time_signature"):
            if b.get(k):
                hdr.append(f"ts={b[k]}")
                break
        if b.get("anacrusis"):
            hdr.append("anacrusis")
        if b.get("free_time"):
            hdr.append("free_time")
        if b.get("repeat_start"):
            hdr.append("repeat_start")
        if b.get("repeat_end"):
            hdr.append(f"repeat_end={int(b.get('repeat_count', 2))}")
        if b.get("double_bar"):
            hdr.append("double_bar")
        if b.get("text"):
            hdr.append(f"text={json.dumps(str(b['text']))}")
        lines.append(" ".join(hdr))
        for vi in range(4):
            vkey = f"v{vi}"
            if vkey in b and b[vkey]:
                val = b[vkey]
                vstr = " ".join(val) if isinstance(val, list) else str(val)
                lines.append(f"  {vkey}: {vstr}")

    return parse_shorthand_text(
        "\n".join(lines),
        auto_fill_rests=auto_fill_rests,
        validate=validate,
        chunk_mode=chunk_mode,
    )


def score_json_to_shorthand(score: dict[str, Any], include_onsets: bool = True) -> str:
    """Export a standard GP8 score JSON into compact grid-shorthand text."""
    lines: list[str] = []
    meta = score.get("meta") or {}
    for k in ("title", "artist", "music", "album", "tabber"):
        if meta.get(k):
            lines.append(f"{k}: {meta[k]}")
    track = score.get("track") or {}
    if track.get("tuning"):
        t = track["tuning"]
        lines.append(f"tuning: {' '.join(t) if isinstance(t, list) else t}")
    if track.get("capo"):
        lines.append(f"capo: {track['capo']}")
    if "capo_impacts_notation" in track:
        lines.append(f"capo_impacts_notation: {str(track['capo_impacts_notation']).lower()}")
    key = score.get("key") or {}
    if key:
        acc = int(key.get("accidentals", 0))
        acc_s = f"{acc}#" if acc > 0 else (f"{abs(acc)}b" if acc < 0 else "0")
        lines.append(f"key: {acc_s} {key.get('mode', 'Major')}")
    lines.append(f"ts: {score.get('time_signature', '4/4')}")
    tp = score.get("tempo", 120)
    if isinstance(tp, dict):
        tparts = [str(tp.get("bpm", 120))]
        if tp.get("unit") and tp.get("unit") != "quarter":
            tparts.append(str(tp["unit"]))
        if tp.get("text"):
            tparts.append(json.dumps(str(tp["text"])))
        lines.append("tempo: " + " ".join(tparts))
    else:
        lines.append(f"tempo: {tp}")
    if score.get("triplet_feel"):
        lines.append(f"triplet_feel: {score['triplet_feel']}")
    lines.append("")

    for idx, bar in enumerate(score.get("bars") or []):
        bnum = int(bar.get("number", idx + 1))
        hdr = [f"bar {bnum}"]
        if bar.get("time_signature"):
            hdr.append(f"ts={bar['time_signature']}")
        if bar.get("anacrusis"):
            hdr.append("anacrusis")
        if bar.get("free_time"):
            hdr.append("free_time")
        if bar.get("repeat_start"):
            hdr.append("repeat_start")
        if bar.get("repeat_end"):
            hdr.append(f"repeat_end={int(bar.get('repeat_count', 2))}")
        if bar.get("alternate_endings"):
            ae = bar["alternate_endings"]
            ae_s = str(ae) if isinstance(ae, int) else ",".join(str(x) for x in ae)
            hdr.append(f"volta={ae_s}")
        if bar.get("double_bar"):
            hdr.append("double_bar")
        lines.append(" ".join(hdr))

        vmap = _extract_voices(bar)
        for v_idx, beats in sorted(vmap.items()):
            if not beats:
                continue
            cursor = Fraction(0, 1)
            toks: list[str] = []
            for bt in beats:
                grace = bt.get("grace")
                dots = int(bt.get("dots", 0))
                tup = bt.get("tuplet")
                b_frac = beat_duration_fraction(bt["duration"], dots=dots, tuplet=tup, grace=grace)
                if grace:
                    base_d = normalize_note_value(bt["duration"])
                    short_map = {"Whole": "1", "Half": "2", "Quarter": "4", "Eighth": "8", "16th": "16", "32nd": "32", "64th": "64"}
                    d_str = f"g{short_map.get(base_d, '16')}{'on' if 'on' in str(grace).lower() else ''}"
                elif b_frac in _FRACTION_TO_RHYTHM:
                    d_str = f"{b_frac.numerator}/{b_frac.denominator}"
                else:
                    base_d = normalize_note_value(bt["duration"])
                    short_map = {"Whole": "1", "Half": "2", "Quarter": "4", "Eighth": "8", "16th": "16", "32nd": "32", "64th": "64"}
                    d_str = short_map.get(base_d, base_d) + ("." * dots)
                    pt = parse_tuplet(tup)
                    if pt:
                        d_str += f"*{pt[0]}:{pt[1]}"

                if bt.get("rest"):
                    n_str = "r"
                else:
                    n_parts: list[str] = []
                    for nt in bt.get("notes") or []:
                        pre = "~" if nt.get("tie_end") else ""
                        suf = ""
                        harm = nt.get("harmonic")
                        if harm:
                            ht = harm.lower() if isinstance(harm, str) else str(harm.get("type", "natural")).lower()
                            if ht == "natural":
                                hf = nt["fret"] if isinstance(harm, str) else harm.get("fret", nt["fret"])
                                core = f"<{hf:g}>" if isinstance(hf, float) else f"<{hf}>"
                            else:
                                hf = 12 if isinstance(harm, str) else harm.get("fret", 12)
                                core = f"{nt['fret']}ah{hf:g}" if isinstance(hf, float) else f"{nt['fret']}ah{hf}"
                        elif nt.get("dead"):
                            core = "x"
                        else:
                            core = str(nt["fret"])
                        hopo = str(nt.get("hopo", "")).lower() if nt.get("hopo") else ""
                        if hopo == "hammer":
                            suf += "h"
                        elif hopo == "pull":
                            suf += "p"
                        elif hopo == "origin":
                            suf += "ho"
                        elif hopo == "destination":
                            suf += "hd"
                        elif hopo == "both":
                            suf += "hb"
                        if nt.get("vibrato"):
                            suf += "vw" if str(nt["vibrato"]).lower() == "wide" else "v"
                        if nt.get("ghost"):
                            suf += "g"
                        if nt.get("tapped"):
                            suf += "t"
                        if nt.get("accent"):
                            suf += ">"
                        if nt.get("slide"):
                            sls = [nt["slide"]] if isinstance(nt["slide"], str) else list(nt["slide"])
                            rev_sl = {"legato": "l", "shift": "s", "into_from_below": "ib", "into_from_above": "ia", "out_down": "od", "out_up": "ou"}
                            for sl in sls:
                                suf += "/" + rev_sl.get(str(sl).lower(), str(sl).lower())
                        if nt.get("tie_start"):
                            suf += "~"
                        n_parts.append(f"{pre}{nt['string']}:{core}{suf}")
                    n_str = ",".join(n_parts) if n_parts else "r"

                attr_parts: list[str] = []
                if bt.get("dynamic"):
                    attr_parts.append(f"dyn={bt['dynamic'].lower()}")
                if bt.get("arpeggio"):
                    attr_parts.append(f"arp={bt['arpeggio'].lower()}")
                if bt.get("brush"):
                    attr_parts.append(f"brush={bt['brush'].lower()}")
                if bt.get("hairpin"):
                    attr_parts.append(f"hp={bt['hairpin'].lower()}")
                if bt.get("ottava"):
                    attr_parts.append(str(bt["ottava"]))
                if bt.get("let_ring"):
                    attr_parts.append("lr")
                if bt.get("text"):
                    attr_parts.append(f"text={json.dumps(str(bt['text']))}")
                attr_s = f"[{','.join(attr_parts)}]" if attr_parts else ""

                prefix = f"{cursor}:" if include_onsets else ""
                toks.append(f"{prefix}{d_str}({n_str}){attr_s}")
                cursor += b_frac
            lines.append(f"  v{v_idx}: " + " ".join(toks))
    return "\n".join(lines) + "\n"


def convert_file(
    in_path: str | pathlib.Path,
    out_path: str | pathlib.Path | None = None,
    auto_fill_rests: bool = False,
    validate: bool = True,
    chunk_mode: bool = False,
) -> ConversionResult:
    """Load a shorthand .txt or compact .json file, convert, validate, and optionally write JSON."""
    src = pathlib.Path(in_path)
    raw_text = src.read_text(encoding="utf-8")
    if src.suffix.lower() == ".json":
        data = json.loads(raw_text)
        res = parse_shorthand_json(
            data,
            auto_fill_rests=auto_fill_rests,
            validate=validate,
            chunk_mode=chunk_mode,
        )
    else:
        res = parse_shorthand_text(
            raw_text,
            auto_fill_rests=auto_fill_rests,
            validate=validate,
            chunk_mode=chunk_mode,
        )
    if out_path is not None:
        out_p = pathlib.Path(out_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(res.score, ensure_ascii=False, indent=2), encoding="utf-8")
    return res


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.gp_builder.grid_shorthand",
        description="Convert compact grid-shorthand TAB notation into validated GP8 score JSON.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_conv = sub.add_parser("convert", help="Convert shorthand text/JSON to full GP8 score JSON.")
    p_conv.add_argument("input", help="Path to shorthand .txt or compact .json file")
    p_conv.add_argument("-o", "--output", required=True, help="Output GP8 score .json path")
    p_conv.add_argument("--auto-fill-rests", action="store_true", help="Auto-fill trailing missing voice durations with standard rests")
    p_conv.add_argument("--no-validate", action="store_true", help="Skip strict gp_builder validation")
    p_conv.add_argument("--chunk-mode", action="store_true", help="Allow non-1 starting bar numbers and cross-chunk directions")

    p_chk = sub.add_parser("check", help="Check shorthand syntax, rational sums, and cross-voice unisons without writing.")
    p_chk.add_argument("input", help="Path to shorthand .txt or compact .json file")
    p_chk.add_argument("--auto-fill-rests", action="store_true")
    p_chk.add_argument("--chunk-mode", action="store_true")

    p_exp = sub.add_parser("from-json", help="Export a standard GP8 score JSON to grid shorthand text.")
    p_exp.add_argument("input", help="Path to full GP8 score .json")
    p_exp.add_argument("-o", "--output", required=True, help="Output shorthand .txt path")
    p_exp.add_argument("--no-onsets", action="store_true", help="Omit explicit onset prefixes")

    args = parser.parse_args(argv)

    if args.command == "from-json":
        src = pathlib.Path(args.input)
        data = json.loads(src.read_text(encoding="utf-8"))
        txt = score_json_to_shorthand(data, include_onsets=not args.no_onsets)
        out_p = pathlib.Path(args.output)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(txt, encoding="utf-8")
        print(f"Exported shorthand -> {out_p}")
        return 0

    if args.command == "convert":
        res = convert_file(
            args.input,
            out_path=args.output,
            auto_fill_rests=args.auto_fill_rests,
            validate=not args.no_validate,
            chunk_mode=args.chunk_mode,
        )
        print(res.format_checklist())
        if res.ok:
            print(f"Wrote validated GP8 JSON -> {args.output} ({len(res.score['bars'])} bars)")
            return 0
        return 1

    if args.command == "check":
        res = convert_file(
            args.input,
            out_path=None,
            auto_fill_rests=args.auto_fill_rests,
            validate=True,
            chunk_mode=args.chunk_mode,
        )
        print(res.format_checklist())
        return 0 if res.ok else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
