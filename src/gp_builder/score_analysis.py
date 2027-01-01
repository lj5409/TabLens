# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Pure-stdlib shared score traversal, onset/rest profiling, hashing, and parity checks."""

from __future__ import annotations

from fractions import Fraction
import hashlib
import json
import re
from typing import Any

from .music_theory import beat_duration_fraction, resolve_tuning

_BARRE_LABEL_RE = re.compile(r"^C\.?[IVX]+", re.IGNORECASE)


def extract_voices(bar: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
    """Normalize bar voices into {voice_idx: [beat, ...]} supporting dict, list, or 'beats' shorthand."""
    raw = bar.get("voices")
    if raw is None:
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


def iter_bar_voice_events(bar: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
    """Expand each voice of a bar into exact rational onset/duration event dicts.

    Empty ``notes: []`` is treated identically to ``rest: True`` (``is_rest=True``).
    Grace beats carry ``duration = Fraction(0, 1)`` and ``is_grace = True``.
    """
    try:
        voices_map = extract_voices(bar)
    except ValueError:
        return {}

    result: dict[int, list[dict[str, Any]]] = {}
    for v_idx, beats in sorted(voices_map.items()):
        if not isinstance(beats, list):
            continue
        events: list[dict[str, Any]] = []
        cursor = Fraction(0, 1)
        for beat in beats:
            if not isinstance(beat, dict):
                continue
            dur_raw = beat.get("duration")
            grace = beat.get("grace")
            is_grace = bool(grace)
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

            raw_notes = beat.get("notes")
            notes = list(raw_notes) if isinstance(raw_notes, list) else []
            is_rest = bool(beat.get("rest", False)) or (len(notes) == 0)
            events.append(
                {
                    "onset": cursor,
                    "duration": b_dur,
                    "is_rest": is_rest,
                    "is_grace": is_grace,
                    "notes": notes,
                    "beat": beat,
                }
            )
            cursor += b_dur
        result[v_idx] = events
    return result


def compute_voice_duration_sums(score: dict[str, Any]) -> dict[int, dict[int, Fraction]]:
    """Return {bar_number: {voice_idx: total_whole_notes}} for every bar in a score."""
    sums: dict[int, dict[int, Fraction]] = {}
    bars = score.get("bars", [])
    if not isinstance(bars, list):
        return sums
    for idx, bar in enumerate(bars, 1):
        if not isinstance(bar, dict):
            continue
        bar_num = int(bar.get("number", idx))
        events_by_v = iter_bar_voice_events(bar)
        v_sums: dict[int, Fraction] = {}
        for v_idx, events in events_by_v.items():
            if not events:
                continue
            total = Fraction(0, 1)
            for ev in events:
                total += ev["duration"]
            v_sums[v_idx] = total
        sums[bar_num] = v_sums
    return sums


def extract_bar_attack_and_rest_profile(
    bar: dict[str, Any],
    bar_duration: Fraction | None = None,
) -> dict[str, Any]:
    """Extract per-string attack/technique counts, rational onset columns, and rest spans.

    Preserves all legacy keys from ``_extract_bar_json_strings`` while adding
    ``strings``, ``whole_counts``, ``rest_spans_by_voice``, ``is_full_rest``,
    ``has_rest``, ``active_voices``, and ``onset_columns``.
    """
    all_counts: dict[int, int] = {}
    attack_counts: dict[int, int] = {}
    tie_end_counts: dict[int, int] = {}
    harmonic_strings: set[int] = set()
    ah_counts: dict[int, int] = {}
    dead_strings: set[int] = set()
    slide_in_counts: dict[int, int] = {}
    slide_conn_counts: dict[int, int] = {}
    grace_counts: dict[int, int] = {}
    attack_onsets_by_string: dict[int, list[Fraction]] = {s: [] for s in range(1, 7)}
    all_onset_set: set[Fraction] = set()
    onset_to_strings: dict[Fraction, set[int]] = {}
    rest_spans_by_voice: dict[int, list[tuple[Fraction, Fraction]]] = {}
    active_voices: list[int] = []
    voice_totals: list[Fraction] = []

    events_by_v = iter_bar_voice_events(bar)
    for v_id, events in sorted(events_by_v.items()):
        if not events:
            continue
        active_voices.append(v_id)
        v_rests: list[tuple[Fraction, Fraction]] = []
        v_total = Fraction(0, 1)
        for ev_idx, ev in enumerate(events):
            cursor: Fraction = ev["onset"]
            b_dur: Fraction = ev["duration"]
            v_total += b_dur
            is_grace = bool(ev["is_grace"])
            if ev["is_rest"]:
                if b_dur > 0:
                    v_rests.append((cursor, cursor + b_dur))
                continue

            next_ev = events[ev_idx + 1] if (ev_idx + 1 < len(events)) else None
            next_frets_by_s: dict[int, set[int]] = {}
            if next_ev is not None and not next_ev["is_rest"]:
                for nn in next_ev["notes"]:
                    ns = nn.get("string")
                    nf = nn.get("fret")
                    if isinstance(ns, int) and isinstance(nf, int):
                        next_frets_by_s.setdefault(ns, set()).add(nf)

            for note in ev["notes"]:
                s = note.get("string")
                if not isinstance(s, int) or not (1 <= s <= 6):
                    continue
                all_counts[s] = all_counts.get(s, 0) + 1
                if note.get("tie_end"):
                    tie_end_counts[s] = tie_end_counts.get(s, 0) + 1
                else:
                    attack_counts[s] = attack_counts.get(s, 0) + 1
                    attack_onsets_by_string[s].append(cursor)
                    all_onset_set.add(cursor)
                    if not is_grace:
                        onset_to_strings.setdefault(cursor, set()).add(s)
                harm = note.get("harmonic")
                if harm:
                    harmonic_strings.add(s)
                    ht = (
                        harm.lower()
                        if isinstance(harm, str)
                        else (str(harm.get("type", "")).lower() if isinstance(harm, dict) else "")
                    )
                    if ht == "artificial":
                        ah_counts[s] = ah_counts.get(s, 0) + 1
                if note.get("dead"):
                    dead_strings.add(s)
                sl = note.get("slide")
                if sl:
                    sl_list = [sl] if isinstance(sl, str) else list(sl)
                    sl_low = [str(x).lower() for x in sl_list]
                    if any("into" in x for x in sl_low):
                        slide_in_counts[s] = slide_in_counts.get(s, 0) + 1
                    if any(x in ("legato", "shift") for x in sl_low):
                        cur_fret = note.get("fret")
                        nxt_frets = next_frets_by_s.get(s)
                        if nxt_frets and any(nf != cur_fret for nf in nxt_frets):
                            slide_conn_counts[s] = slide_conn_counts.get(s, 0) + 1
                if is_grace:
                    grace_counts[s] = grace_counts.get(s, 0) + 1

        if v_rests:
            rest_spans_by_voice[v_id] = v_rests
        if v_total > 0:
            voice_totals.append(v_total)

    if bar.get("anacrusis") or bar.get("free_time") or bar_duration is None or bar_duration <= 0:
        eff_dur = max(voice_totals) if voice_totals else (bar_duration or Fraction(1, 1))
    else:
        eff_dur = bar_duration

    onset_ratios_by_string: dict[str, list[float]] = {}
    for s in range(1, 7):
        ratios = sorted(round(float(t / eff_dur), 4) for t in attack_onsets_by_string[s]) if eff_dur > 0 else []
        onset_ratios_by_string[str(s)] = ratios
    bar_onset_ratios = sorted(round(float(t / eff_dur), 4) for t in all_onset_set) if eff_dur > 0 else []

    onset_columns: list[tuple[Fraction, frozenset[int]]] = [
        (onset, frozenset(strs)) for onset, strs in sorted(onset_to_strings.items())
    ]
    has_rest = any(bool(v) for v in rest_spans_by_voice.values())
    is_full_rest = (len(all_counts) == 0) and (len(active_voices) > 0)

    all_counts_map = {str(s): all_counts.get(s, 0) for s in range(1, 7)}
    attack_counts_map = {str(s): attack_counts.get(s, 0) for s in range(1, 7)}

    return {
        "strings": sorted(attack_counts.keys()),
        "all_strings": sorted(all_counts.keys()),
        "attack_strings": sorted(attack_counts.keys()),
        "whole_counts": dict(all_counts_map),
        "all_counts": all_counts_map,
        "attack_counts": attack_counts_map,
        "tie_end_only_strings": sorted(set(all_counts.keys()) - set(attack_counts.keys())),
        "harmonic_strings": sorted(harmonic_strings),
        "ah_counts": {str(s): ah_counts.get(s, 0) for s in range(1, 7)},
        "dead_strings": sorted(dead_strings),
        "slide_in_counts": {str(s): slide_in_counts.get(s, 0) for s in range(1, 7)},
        "slide_conn_counts": {str(s): slide_conn_counts.get(s, 0) for s in range(1, 7)},
        "grace_counts": {str(s): grace_counts.get(s, 0) for s in range(1, 7)},
        "onset_ratios_by_string": onset_ratios_by_string,
        "bar_onset_ratios": bar_onset_ratios,
        "rest_spans_by_voice": rest_spans_by_voice,
        "is_full_rest": is_full_rest,
        "has_rest": has_rest,
        "active_voices": active_voices,
        "onset_columns": onset_columns,
    }


def find_cross_voice_unisons(
    bars: list[dict[str, Any]],
    *,
    skip_rests: bool = True,
    skip_grace: bool = True,
) -> list[dict[str, Any]]:
    """Detect simultaneous multi-voice notes on the exact same string and onset.

    Returns records ``{"bar": int, "onset": Fraction, "string": int,
    "hits": [(voice_idx, fret, is_tie_end), ...]}``.
    """
    findings: list[dict[str, Any]] = []
    for idx, bar in enumerate(bars, 1):
        if not isinstance(bar, dict):
            continue
        bar_num = int(bar.get("number", idx))
        events_by_v = iter_bar_voice_events(bar)
        at: dict[tuple[Fraction, int], list[tuple[int, int, bool]]] = {}
        for v_idx, events in sorted(events_by_v.items()):
            for ev in events:
                if skip_rests and ev["is_rest"]:
                    continue
                if skip_grace and ev["is_grace"]:
                    continue
                pos: Fraction = ev["onset"]
                for note in ev["notes"]:
                    g_str = note.get("string")
                    fret = note.get("fret")
                    if not isinstance(g_str, int) or not isinstance(fret, int):
                        continue
                    is_tie_end = bool(note.get("tie_end", False))
                    at.setdefault((pos, g_str), []).append((v_idx, fret, is_tie_end))
        for (pos, g_str), hits in sorted(at.items()):
            if len({v for v, _, _ in hits}) > 1:
                findings.append(
                    {
                        "bar": bar_num,
                        "onset": pos,
                        "string": g_str,
                        "hits": hits,
                    }
                )
    return findings


def compute_bar_canonical_hash(bar: dict[str, Any]) -> str:
    """Compute a deterministic 16-hex-char SHA-256 hash of a bar excluding 'number'."""
    bar_without_number = {k: v for k, v in bar.items() if k != "number"}
    payload = json.dumps(
        bar_without_number,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _get_analysis_field(analysis: dict[str, Any], field: str) -> tuple[bool, Any]:
    """Read a metadata field from top-level analysis or nested v1 musical_setup."""
    ms = analysis.get("musical_setup")
    if isinstance(ms, dict) and field in ms and ms[field] is not None:
        return True, ms[field]
    if field in analysis and analysis[field] is not None:
        return True, analysis[field]
    return False, None


def _normalize_key_dict(raw: Any) -> tuple[int, str] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        acc = raw.get("accidentals")
        if acc is None:
            return None
        mode = str(raw.get("mode", "Major") or "Major")
        return int(acc), mode
    if isinstance(raw, int) and not isinstance(raw, bool):
        return int(raw), "Major"
    return None


def _parse_bar_span(spec: Any) -> list[int]:
    if isinstance(spec, int) and not isinstance(spec, bool):
        return [spec]
    if isinstance(spec, list):
        out: list[int] = []
        for item in spec:
            out.extend(_parse_bar_span(item))
        return sorted(set(out))
    if isinstance(spec, str):
        out = []
        for tok in spec.split(","):
            tok = tok.strip()
            if not tok:
                continue
            if "-" in tok:
                a_s, b_s = tok.split("-", 1)
                a, b = int(a_s.strip()), int(b_s.strip())
                out.extend(range(min(a, b), max(a, b) + 1))
            else:
                out.append(int(tok))
        return sorted(set(out))
    return []


def _bar_first_beat_texts(bar: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    try:
        voices = extract_voices(bar)
    except ValueError:
        return texts
    for beats in voices.values():
        if isinstance(beats, list) and beats:
            first = beats[0]
            if isinstance(first, dict) and first.get("text"):
                texts.append(str(first["text"]).strip())
    return texts


def check_analysis_score_parity(
    analysis: dict[str, Any],
    score: dict[str, Any],
) -> list[dict[str, Any]]:
    """Verify metadata and barre-span parity between analysis.json and score.json.

    Returns a list of finding dicts:
    ``{"rule_code": "ANALYSIS_SCORE_MISMATCH", "field": str, "expected": Any, "actual": Any, "bar": int | None}``.
    """
    findings: list[dict[str, Any]] = []
    if not isinstance(analysis, dict) or not isinstance(score, dict):
        return findings

    track = score.get("track") if isinstance(score.get("track"), dict) else {}
    bars = score.get("bars") if isinstance(score.get("bars"), list) else []
    bar_by_num: dict[int, dict[str, Any]] = {}
    for idx, b in enumerate(bars, 1):
        if isinstance(b, dict):
            bar_by_num[int(b.get("number", idx))] = b

    # 1. tuning
    has_tuning, exp_tuning_raw = _get_analysis_field(analysis, "tuning")
    if has_tuning:
        try:
            exp_pitches, _ = resolve_tuning(exp_tuning_raw)
        except ValueError:
            exp_pitches = None
        try:
            act_pitches, _ = resolve_tuning(track.get("tuning", "standard"))
        except ValueError:
            act_pitches = None
        if exp_pitches is not None and act_pitches != exp_pitches:
            findings.append(
                {
                    "rule_code": "ANALYSIS_SCORE_MISMATCH",
                    "field": "tuning",
                    "expected": exp_pitches,
                    "actual": act_pitches,
                    "bar": None,
                }
            )

    # 2. capo
    has_capo, exp_capo = _get_analysis_field(analysis, "capo")
    act_capo = track.get("capo", 0)
    if has_capo:
        if int(act_capo) != int(exp_capo):
            findings.append(
                {
                    "rule_code": "ANALYSIS_SCORE_MISMATCH",
                    "field": "capo",
                    "expected": int(exp_capo),
                    "actual": act_capo,
                    "bar": None,
                }
            )

    # 3. capo_impacts_notation
    schema_version = str(analysis.get("schema_version") or "")
    has_cin, exp_cin = _get_analysis_field(analysis, "capo_impacts_notation")
    effective_capo = int(exp_capo) if has_capo else int(act_capo or 0)
    if has_cin:
        act_cin = track.get("capo_impacts_notation")
        if act_cin is None or bool(act_cin) != bool(exp_cin):
            findings.append(
                {
                    "rule_code": "ANALYSIS_SCORE_MISMATCH",
                    "field": "capo_impacts_notation",
                    "expected": bool(exp_cin),
                    "actual": act_cin,
                    "bar": None,
                }
            )
    elif schema_version == "2.0" and effective_capo > 0:
        findings.append(
            {
                "rule_code": "ANALYSIS_SCORE_MISMATCH",
                "field": "capo_impacts_notation",
                "expected": "explicit boolean required in analysis.json v2.0 when capo > 0",
                "actual": None,
                "bar": None,
            }
        )

    # 4. key
    has_key, exp_key_raw = _get_analysis_field(analysis, "key")
    if has_key:
        exp_key = _normalize_key_dict(exp_key_raw)
        act_key = _normalize_key_dict(score.get("key", {"accidentals": 0, "mode": "Major"}))
        if exp_key is not None and act_key != exp_key:
            findings.append(
                {
                    "rule_code": "ANALYSIS_SCORE_MISMATCH",
                    "field": "key",
                    "expected": {"accidentals": exp_key[0], "mode": exp_key[1]},
                    "actual": (
                        {"accidentals": act_key[0], "mode": act_key[1]}
                        if act_key is not None
                        else score.get("key")
                    ),
                    "bar": None,
                }
            )

    # 5. time_signature
    has_ts, exp_ts = _get_analysis_field(analysis, "time_signature")
    if has_ts:
        act_ts = score.get("time_signature", "4/4")
        if str(act_ts).strip() != str(exp_ts).strip():
            findings.append(
                {
                    "rule_code": "ANALYSIS_SCORE_MISMATCH",
                    "field": "time_signature",
                    "expected": str(exp_ts).strip(),
                    "actual": act_ts,
                    "bar": None,
                }
            )

    # 6. display_bar_start == 0 requires bars[0]["anacrusis"] is True
    has_dbs, exp_dbs = _get_analysis_field(analysis, "display_bar_start")
    if has_dbs and int(exp_dbs) == 0:
        first_anacrusis = bool(bars[0].get("anacrusis") is True) if bars and isinstance(bars[0], dict) else False
        if not first_anacrusis:
            findings.append(
                {
                    "rule_code": "ANALYSIS_SCORE_MISMATCH",
                    "field": "display_bar_start",
                    "expected": "bars[0].anacrusis == True when display_bar_start == 0",
                    "actual": bars[0].get("anacrusis") if bars and isinstance(bars[0], dict) else None,
                    "bar": 1,
                }
            )

    # 7. civ_barre_spans
    has_civ, civ_spans = _get_analysis_field(analysis, "civ_barre_spans")
    if has_civ and isinstance(civ_spans, list):
        for span in civ_spans:
            if not isinstance(span, dict):
                continue
            span_bars = _parse_bar_span(span.get("bars"))
            text_bar = span.get("text_bar")
            if isinstance(text_bar, int) and not isinstance(text_bar, bool):
                target_bars = [b for b in span_bars if b >= text_bar] if span_bars else [text_bar]
            else:
                target_bars = span_bars
            label = str(span.get("label") or "").strip()
            for b_num in target_bars:
                bar_obj = bar_by_num.get(b_num)
                if bar_obj is None:
                    findings.append(
                        {
                            "rule_code": "ANALYSIS_SCORE_MISMATCH",
                            "field": "civ_barre_spans",
                            "expected": label or "C[IVX]+ barre text",
                            "actual": "bar missing",
                            "bar": b_num,
                        }
                    )
                    continue
                texts = _bar_first_beat_texts(bar_obj)
                matched = False
                for t in texts:
                    if label and label.lower() in t.lower():
                        matched = True
                        break
                    if _BARRE_LABEL_RE.search(t):
                        matched = True
                        break
                if not matched:
                    findings.append(
                        {
                            "rule_code": "ANALYSIS_SCORE_MISMATCH",
                            "field": "civ_barre_spans",
                            "expected": label or "C[IVX]+ barre text on beat 1",
                            "actual": texts,
                            "bar": b_num,
                        }
                    )

    return findings
