# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Offline deterministic benchmark evaluator for TabLens (Phase 0).

Usage:
    python -m src.eval.benchmark eval --ref <score.json|inspect.json> --pred <score.json> [options]
    python -m src.eval.benchmark freeze-baseline --eval-json <report.json> --label <name> -o <baseline.json>
"""

from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
import json
import pathlib
import sys
from typing import Any

from src.gp_builder.music_theory import (
    beat_duration_fraction,
    normalize_harmonic_fret,
)
from src.gp_builder.score_analysis import iter_bar_voice_events

# ---------------------------------------------------------------------------
# inspect.json -> normalized score.json adapter
# ---------------------------------------------------------------------------

_INSPECT_DURATION_MAP = {
    "QuadrupleWhole": "whole",
    "DoubleWhole": "whole",
    "Whole": "whole",
    "Half": "half",
    "Quarter": "quarter",
    "Eighth": "eighth",
    "Sixteenth": "16th",
    "ThirtySecond": "32nd",
    "SixtyFourth": "64th",
}


def is_inspect_json(data: dict[str, Any]) -> bool:
    """Detect whether a loaded JSON dict is an alphaTab inspect.json report."""
    if not isinstance(data, dict):
        return False
    if "parser" in data and isinstance(data.get("bars"), list):
        return True
    bars = data.get("bars")
    if isinstance(bars, list) and bars and isinstance(bars[0], dict) and "barNumber" in bars[0]:
        return True
    return False


def adapt_inspect_to_score(inspect_data: dict[str, Any]) -> dict[str, Any]:
    """Convert an alphaTab inspect.json dict into score.json-compatible structure."""
    bars_out: list[dict[str, Any]] = []
    for idx, ibar in enumerate(inspect_data.get("bars") or [], 1):
        bar_num = int(ibar.get("barNumber", idx))
        voices_out: dict[str, list[dict[str, Any]]] = {}
        for v in ibar.get("voices") or []:
            v_idx = str(v.get("index", 0))
            beats_out: list[dict[str, Any]] = []
            for b in v.get("beats") or []:
                raw_dur = str(b.get("duration", "Quarter"))
                dur = _INSPECT_DURATION_MAP.get(raw_dur, raw_dur.lower())
                beat_obj: dict[str, Any] = {
                    "duration": dur,
                    "dots": int(b.get("dots", 0) or 0),
                }
                tup = b.get("tuplet")
                if isinstance(tup, dict) and tup.get("numerator") and tup.get("denominator"):
                    beat_obj["tuplet"] = {
                        "numerator": int(tup["numerator"]),
                        "denominator": int(tup["denominator"]),
                    }
                gtype = b.get("graceType")
                if gtype and str(gtype).lower() != "none":
                    beat_obj["grace"] = "on-beat" if "on" in str(gtype).lower() else "before-beat"
                if b.get("isRest"):
                    beat_obj["rest"] = True
                    beat_obj["notes"] = []
                else:
                    notes_out: list[dict[str, Any]] = []
                    for n in b.get("notes") or []:
                        n_obj: dict[str, Any] = {
                            "string": int(n["string"]),
                            "fret": int(n["fret"]),
                        }
                        if n.get("isTieOrigin"):
                            n_obj["tie_start"] = True
                        if n.get("isTieDestination"):
                            n_obj["tie_end"] = True
                        if n.get("isDead"):
                            n_obj["dead"] = True
                        if n.get("isGhost"):
                            n_obj["ghost"] = True
                        hopo_o = bool(n.get("isHammerPullOrigin"))
                        hopo_d = bool(n.get("isHammerPullDestination"))
                        if hopo_o and hopo_d:
                            n_obj["hopo"] = "both"
                        elif hopo_o:
                            n_obj["hopo"] = "origin"
                        elif hopo_d:
                            n_obj["hopo"] = "destination"
                        slides: list[str] = []
                        s_out = str(n.get("slideOut") or "")
                        if "Shift" in s_out:
                            slides.append("shift")
                        elif "Legato" in s_out:
                            slides.append("legato")
                        elif "OutDown" in s_out:
                            slides.append("out_down")
                        elif "OutUp" in s_out:
                            slides.append("out_up")
                        s_in = str(n.get("slideIn") or "")
                        if "Below" in s_in:
                            slides.append("into_from_below")
                        elif "Above" in s_in:
                            slides.append("into_from_above")
                        if slides:
                            n_obj["slide"] = slides if len(slides) > 1 else slides[0]
                        harm = n.get("harmonic")
                        if isinstance(harm, dict):
                            htype = str(harm.get("type", "Natural")).lower()
                            n_obj["harmonic"] = {
                                "type": htype,
                                "fret": harm.get("value"),
                            }
                        notes_out.append(n_obj)
                    beat_obj["notes"] = notes_out
                    if not notes_out:
                        beat_obj["rest"] = True
                beats_out.append(beat_obj)
            voices_out[v_idx] = beats_out

        bar_obj: dict[str, Any] = {
            "number": bar_num,
            "time_signature": ibar.get("timeSignature", "4/4"),
            "voices": voices_out,
        }
        if ibar.get("isAnacrusis"):
            bar_obj["anacrusis"] = True
        if ibar.get("isFreeTime"):
            bar_obj["free_time"] = True
        bars_out.append(bar_obj)

    return {
        "track": {"capo": int(inspect_data.get("capo", 0) or 0)},
        "bars": bars_out,
    }


def load_normalized_score(path: pathlib.Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if is_inspect_json(data):
        return adapt_inspect_to_score(data)
    return data


# ---------------------------------------------------------------------------
# Event extraction & F1 helpers
# ---------------------------------------------------------------------------

AttackEvent = tuple[int, int, int, Fraction, bool]  # (bar, string, fret, onset, is_dead)
TechEvent = tuple[int, int, Fraction, str]  # (bar, string, onset, tech_kind)


def _format_norm_harmonic_fret(fret_val: Any) -> str:
    if fret_val is None:
        return "12"
    norm = normalize_harmonic_fret(float(fret_val))
    if abs(norm - round(norm)) < 1e-6:
        return str(int(round(norm)))
    return f"{norm:.1f}"


def _extract_score_events(
    score: dict[str, Any],
    *,
    pdf_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract main attacks, grace attacks, techniques, multiset items, and rest/duration sequences."""
    overrides_bars = (pdf_overrides or {}).get("bars", {}) if isinstance(pdf_overrides, dict) else {}

    attacks_by_bar: dict[int, list[AttackEvent]] = {}
    grace_by_bar: dict[int, list[AttackEvent]] = {}
    techs_by_bar: dict[int, list[TechEvent]] = {}
    rhythm_by_bar: dict[int, dict[int, list[tuple[Fraction, Fraction, bool]]]] = {}

    for idx, orig_bar in enumerate(score.get("bars") or [], 1):
        if not isinstance(orig_bar, dict):
            continue
        bar_num = int(orig_bar.get("number", idx))
        ov = overrides_bars.get(str(bar_num)) if isinstance(overrides_bars, dict) else None
        bar = ov["replace_bar"] if (isinstance(ov, dict) and isinstance(ov.get("replace_bar"), dict)) else orig_bar

        events_by_v = iter_bar_voice_events(bar)
        bar_attacks: list[AttackEvent] = []
        bar_grace: list[AttackEvent] = []
        bar_techs: list[TechEvent] = []
        bar_rhythm: dict[int, list[tuple[Fraction, Fraction, bool]]] = {}

        for v_idx, events in sorted(events_by_v.items()):
            seq: list[tuple[Fraction, Fraction, bool]] = []
            for ev in events:
                onset: Fraction = ev["onset"]
                dur: Fraction = ev["duration"]
                is_rest: bool = bool(ev["is_rest"])
                is_grace: bool = bool(ev["is_grace"])
                if not is_grace:
                    seq.append((onset, dur, is_rest))
                if is_rest:
                    continue
                for note in ev["notes"]:
                    s = note.get("string")
                    f = note.get("fret")
                    if not isinstance(s, int) or not isinstance(f, int):
                        continue
                    is_dead = bool(note.get("dead", False))
                    if not note.get("tie_end"):
                        atk: AttackEvent = (bar_num, s, f, onset, is_dead)
                        if is_grace:
                            bar_grace.append(atk)
                        else:
                            bar_attacks.append(atk)

                    # Technique tags
                    if note.get("tie_start"):
                        bar_techs.append((bar_num, s, onset, "tie_origin"))
                    hopo = str(note.get("hopo") or "").lower()
                    if hopo in ("hammer", "pull", "origin", "both"):
                        bar_techs.append((bar_num, s, onset, "hopo_origin"))
                    if hopo in ("destination", "both"):
                        bar_techs.append((bar_num, s, onset, "hopo_dest"))
                    sl = note.get("slide")
                    if sl:
                        sl_list = [sl] if isinstance(sl, str) else list(sl)
                        sl_low = [str(x).lower() for x in sl_list]
                        if "shift" in sl_low:
                            bar_techs.append((bar_num, s, onset, "slide_shift"))
                        if "legato" in sl_low:
                            bar_techs.append((bar_num, s, onset, "slide_legato"))
                    harm = note.get("harmonic")
                    if harm:
                        if isinstance(harm, dict):
                            hf = harm.get("fret", harm.get("value", f))
                        else:
                            hf = f
                        norm_s = _format_norm_harmonic_fret(hf if hf is not None else f)
                        bar_techs.append((bar_num, s, onset, f"harmonic:{norm_s}"))
            bar_rhythm[v_idx] = seq

        # Apply drop_events / add_events overrides if present
        if isinstance(ov, dict):
            for ev_spec in ov.get("drop_events") or []:
                target = _parse_override_event(bar_num, ev_spec)
                if target in bar_attacks:
                    bar_attacks.remove(target)
            for ev_spec in ov.get("add_events") or []:
                bar_attacks.append(_parse_override_event(bar_num, ev_spec))

        attacks_by_bar[bar_num] = bar_attacks
        grace_by_bar[bar_num] = bar_grace
        techs_by_bar[bar_num] = bar_techs
        rhythm_by_bar[bar_num] = bar_rhythm

    return {
        "attacks_by_bar": attacks_by_bar,
        "grace_by_bar": grace_by_bar,
        "techs_by_bar": techs_by_bar,
        "rhythm_by_bar": rhythm_by_bar,
    }


def _parse_override_event(bar_num: int, spec: dict[str, Any]) -> AttackEvent:
    onset_raw = spec.get("onset", 0)
    if isinstance(onset_raw, str):
        onset = Fraction(onset_raw)
    elif isinstance(onset_raw, (list, tuple)) and len(onset_raw) == 2:
        onset = Fraction(int(onset_raw[0]), int(onset_raw[1]))
    else:
        onset = Fraction(onset_raw)
    return (
        int(spec.get("bar", bar_num)),
        int(spec["string"]),
        int(spec["fret"]),
        onset,
        bool(spec.get("is_dead", False)),
    )


def _counter_prf(ref_counter: Counter, pred_counter: Counter) -> dict[str, float | int]:
    tp = sum((ref_counter & pred_counter).values())
    ref_n = sum(ref_counter.values())
    pred_n = sum(pred_counter.values())
    if ref_n == 0 and pred_n == 0:
        return {"tp": 0, "ref": 0, "pred": 0, "precision": 1.0, "recall": 1.0, "f1": 1.0}
    prec = tp / pred_n if pred_n > 0 else 0.0
    rec = tp / ref_n if ref_n > 0 else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return {
        "tp": tp,
        "ref": ref_n,
        "pred": pred_n,
        "precision": round(prec, 6),
        "recall": round(rec, 6),
        "f1": round(f1, 6),
    }


def _compute_string_shift_count(
    ref_events: list[AttackEvent],
    pred_events: list[AttackEvent],
) -> int:
    """Count net additional matches gained by shifting unmatched pred notes by ±1/±2 strings."""
    ref_c = Counter(ref_events)
    pred_c = Counter(pred_events)
    unmatched_ref = ref_c - pred_c
    unmatched_pred = pred_c - ref_c
    if not unmatched_ref or not unmatched_pred:
        return 0
    best_gain = 0
    for delta in (-2, -1, 1, 2):
        shifted = Counter()
        for (b, s, f, onset, is_dead), cnt in unmatched_pred.items():
            ns = s + delta
            if 1 <= ns <= 6:
                shifted[(b, ns, f, onset, is_dead)] += cnt
        gain = sum((unmatched_ref & shifted).values())
        if gain > best_gain:
            best_gain = gain
    return best_gain


# ---------------------------------------------------------------------------
# Disk image pixel load & token cost calculators
# ---------------------------------------------------------------------------

def _scan_work_dir_pixels(work_dir: pathlib.Path | None) -> dict[str, Any]:
    out = {
        "systems_guided_count": 0,
        "systems_guided_pixels": 0,
        "bars_guided_count": 0,
        "bars_guided_pixels": 0,
        "review_strips_count": 0,
        "review_strips_pixels": 0,
        "total_image_count": 0,
        "total_image_pixels": 0,
    }
    if work_dir is None or not work_dir.is_dir():
        return out

    # 1. systems_manifest.json
    for cand in (work_dir / "systems_manifest.json", work_dir / "systems" / "systems_manifest.json"):
        if cand.is_file():
            try:
                sm = json.loads(cand.read_text(encoding="utf-8"))
                for s in sm.get("systems") or []:
                    w = int(s.get("crop_width", s.get("width", 0)) or 0)
                    h = int(s.get("crop_height", s.get("height", 0)) or 0)
                    out["systems_guided_count"] += 1
                    out["systems_guided_pixels"] += w * h
            except Exception:
                pass
            break

    # 2. bars_guided_manifest.json
    for cand in (work_dir / "bars_guided" / "bars_guided_manifest.json", work_dir / "bars_guided_manifest.json"):
        if cand.is_file():
            try:
                bm = json.loads(cand.read_text(encoding="utf-8"))
                for b in bm.get("bars") or []:
                    w = int(b.get("width", 0) or 0)
                    h = int(b.get("height", 0) or 0)
                    out["bars_guided_count"] += 1
                    out["bars_guided_pixels"] += w * h
            except Exception:
                pass
            break

    # 3. review_strips/*.png
    strips_dir = work_dir / "review_strips"
    if strips_dir.is_dir():
        pngs = sorted(strips_dir.glob("bar_*_compare.png"))
        for p in pngs:
            out["review_strips_count"] += 1
            try:
                # Read PNG IHDR dimensions without requiring PIL (bytes 16..24)
                hdr = p.read_bytes()[:24]
                if len(hdr) >= 24 and hdr[:8] == b"\x89PNG\r\n\x1a\n":
                    w = int.from_bytes(hdr[16:20], "big")
                    h = int.from_bytes(hdr[20:24], "big")
                    out["review_strips_pixels"] += w * h
            except Exception:
                pass

    out["total_image_count"] = (
        out["systems_guided_count"] + out["bars_guided_count"] + out["review_strips_count"]
    )
    out["total_image_pixels"] = (
        out["systems_guided_pixels"] + out["bars_guided_pixels"] + out["review_strips_pixels"]
    )
    return out


def _compute_token_costs(
    tokens_data: dict[str, Any] | None,
    *,
    w_cache_override: float | None = None,
    w_out_override: float | None = None,
) -> dict[str, Any]:
    if not isinstance(tokens_data, dict):
        return {
            "model": None,
            "w_cache": w_cache_override if w_cache_override is not None else 0.25,
            "w_out": w_out_override if w_out_override is not None else 4.0,
            "uncached_input_tokens": 0,
            "cached_input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "image_tokens": 0,
            "effective_cost": 0.0,
            "estimated_usd": None,
            "stages": {},
        }

    pricing = tokens_data.get("pricing") if isinstance(tokens_data.get("pricing"), dict) else {}
    w_cache = float(w_cache_override if w_cache_override is not None else pricing.get("w_cache", 0.25))
    w_out = float(w_out_override if w_out_override is not None else pricing.get("w_out", 4.0))
    usd_per_1m = pricing.get("input_usd_per_1m")

    totals = {
        "uncached_input_tokens": 0,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "image_tokens": 0,
    }
    stages_out: dict[str, Any] = {}
    for stage_name, st in (tokens_data.get("stages") or {}).items():
        if not isinstance(st, dict):
            continue
        u_in = int(st.get("uncached_input_tokens", 0) or 0)
        c_in = int(st.get("cached_input_tokens", 0) or 0)
        out_t = int(st.get("output_tokens", 0) or 0)
        reas_t = int(st.get("reasoning_tokens", 0) or 0)
        img_t = int(st.get("image_tokens", 0) or 0)
        eff = u_in * 1.0 + c_in * w_cache + (out_t + reas_t) * w_out
        stages_out[stage_name] = {
            "uncached_input_tokens": u_in,
            "cached_input_tokens": c_in,
            "output_tokens": out_t,
            "reasoning_tokens": reas_t,
            "image_tokens": img_t,
            "effective_cost": round(eff, 4),
        }
        totals["uncached_input_tokens"] += u_in
        totals["cached_input_tokens"] += c_in
        totals["output_tokens"] += out_t
        totals["reasoning_tokens"] += reas_t
        totals["image_tokens"] += img_t

    total_eff = (
        totals["uncached_input_tokens"] * 1.0
        + totals["cached_input_tokens"] * w_cache
        + (totals["output_tokens"] + totals["reasoning_tokens"]) * w_out
    )
    est_usd = (
        round((total_eff / 1_000_000.0) * float(usd_per_1m), 6)
        if usd_per_1m is not None
        else None
    )
    return {
        "model": tokens_data.get("model"),
        "w_cache": w_cache,
        "w_out": w_out,
        **totals,
        "effective_cost": round(total_eff, 4),
        "estimated_usd": est_usd,
        "stages": stages_out,
    }


# ---------------------------------------------------------------------------
# Core evaluation routine
# ---------------------------------------------------------------------------

def evaluate_run(
    ref_score: dict[str, Any],
    pred_score: dict[str, Any],
    *,
    audit_data: dict[str, Any] | None = None,
    work_dir: pathlib.Path | None = None,
    tokens_data: dict[str, Any] | None = None,
    w_cache: float | None = None,
    w_out: float | None = None,
    baseline_data: dict[str, Any] | None = None,
    dedup_ref: bool = False,
    pdf_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute all Phase 0 deterministic evaluation metrics."""
    ref_ext = _extract_score_events(ref_score, pdf_overrides=pdf_overrides)
    pred_ext = _extract_score_events(pred_score)

    all_bars = sorted(set(ref_ext["attacks_by_bar"].keys()) | set(pred_ext["attacks_by_bar"].keys()))
    total_bars = len(all_bars)

    ref_attacks_all: Counter = Counter()
    pred_attacks_all: Counter = Counter()
    ref_grace_all: Counter = Counter()
    pred_grace_all: Counter = Counter()
    ref_techs_all: Counter = Counter()
    pred_techs_all: Counter = Counter()
    ref_multiset_all: Counter = Counter()
    pred_multiset_all: Counter = Counter()

    rhythm_exact_bars = 0
    total_shift_notes = 0
    error_bars: set[int] = set()

    for b in all_bars:
        r_atk = ref_ext["attacks_by_bar"].get(b, [])
        if dedup_ref:
            r_atk = list(dict.fromkeys(r_atk))
        p_atk = pred_ext["attacks_by_bar"].get(b, [])

        r_c = Counter(r_atk)
        p_c = Counter(p_atk)
        ref_attacks_all.update(r_c)
        pred_attacks_all.update(p_c)

        bar_atk_prf = _counter_prf(r_c, p_c)
        if bar_atk_prf["f1"] < 1.0:
            total_shift_notes += _compute_string_shift_count(r_atk, p_atk)

        r_gr = ref_ext["grace_by_bar"].get(b, [])
        p_gr = pred_ext["grace_by_bar"].get(b, [])
        ref_grace_all.update(r_gr)
        pred_grace_all.update(p_gr)

        r_tc = ref_ext["techs_by_bar"].get(b, [])
        p_tc = pred_ext["techs_by_bar"].get(b, [])
        ref_techs_all.update(r_tc)
        pred_techs_all.update(p_tc)

        ref_multiset_all.update((b, s, f, is_d) for (_, s, f, _, is_d) in r_atk)
        pred_multiset_all.update((b, s, f, is_d) for (_, s, f, _, is_d) in p_atk)

        r_rhy = ref_ext["rhythm_by_bar"].get(b, {})
        p_rhy = pred_ext["rhythm_by_bar"].get(b, {})
        rhy_match = (r_rhy == p_rhy)
        if rhy_match:
            rhythm_exact_bars += 1

        if bar_atk_prf["f1"] < 1.0 or not rhy_match:
            error_bars.add(b)

    exact_attack = _counter_prf(ref_attacks_all, pred_attacks_all)
    grace_attack = _counter_prf(ref_grace_all, pred_grace_all)
    technique = _counter_prf(ref_techs_all, pred_techs_all)
    bar_multiset = _counter_prf(ref_multiset_all, pred_multiset_all)
    rest_duration_acc = round(rhythm_exact_bars / total_bars, 6) if total_bars > 0 else 1.0
    ref_total_attacks = sum(ref_attacks_all.values())
    shift_rate = round(total_shift_notes / ref_total_attacks, 6) if ref_total_attacks > 0 else 0.0

    # Audit metrics (fault-exposure recall & escalated bar ratio)
    flagged_bars: set[int] = set()
    waived_bars: set[int] = set()
    skip_counts: dict[str, Any] = {}
    if isinstance(audit_data, dict):
        skip_counts = dict(audit_data.get("skip_counts") or {})
        for b_entry in audit_data.get("bars") or []:
            if not isinstance(b_entry, dict):
                continue
            b_num = b_entry.get("bar")
            if not isinstance(b_num, int):
                continue
            sev = str(b_entry.get("severity") or "").upper()
            has_shift = bool(b_entry.get("shift_candidate"))
            if sev == "WAIVED":
                waived_bars.add(b_num)
                continue
            if sev in ("HIGH", "MEDIUM") or has_shift:
                flagged_bars.add(b_num)

    flagged_error_bars = sorted(error_bars & flagged_bars)
    fault_exposure_recall = (
        round(len(flagged_error_bars) / len(error_bars), 6) if error_bars else 1.0
    )
    escalated_bar_ratio = round(len(flagged_bars) / total_bars, 6) if total_bars > 0 else 0.0

    pixels = _scan_work_dir_pixels(work_dir)
    token_breakdown = _compute_token_costs(tokens_data, w_cache_override=w_cache, w_out_override=w_out)

    baseline_comparison: dict[str, Any] | None = None
    if isinstance(baseline_data, dict):
        base_cost = float(baseline_data.get("effective_cost") or 0.0)
        new_cost = float(token_breakdown["effective_cost"])
        cost_ratio = round(new_cost / base_cost, 6) if base_cost > 0 else None
        base_f1 = float(baseline_data.get("exact_attack_f1") or 0.0)
        f1_delta = round(float(exact_attack["f1"]) - base_f1, 6)
        base_px = int(baseline_data.get("total_image_pixels") or 0)
        px_ratio = round(pixels["total_image_pixels"] / base_px, 6) if base_px > 0 else None
        baseline_comparison = {
            "baseline_label": baseline_data.get("label"),
            "effective_cost_ratio": cost_ratio,
            "meets_3x_cost_target": (cost_ratio is not None and cost_ratio <= (1.0 / 3.0 + 1e-9)),
            "exact_attack_f1_delta": f1_delta,
            "meets_zero_regression_f1": f1_delta >= -1e-9,
            "pixel_load_ratio": px_ratio,
        }

    return {
        "schema_version": "1.0",
        "total_bars": total_bars,
        "exact_attack": exact_attack,
        "grace_attack": grace_attack,
        "technique": technique,
        "bar_multiset": bar_multiset,
        "rest_duration_exact_accuracy": rest_duration_acc,
        "string_shift_rate": shift_rate,
        "string_shift_notes": total_shift_notes,
        "error_bars": sorted(error_bars),
        "flagged_bars": sorted(flagged_bars),
        "waived_bars": sorted(waived_bars),
        "fault_exposure_recall": fault_exposure_recall,
        "escalated_bar_ratio": escalated_bar_ratio,
        "skip_counts": skip_counts,
        "pixels": pixels,
        "token_breakdown": token_breakdown,
        "baseline_comparison": baseline_comparison,
    }


def format_eval_markdown(report: dict[str, Any]) -> str:
    """Format an evaluation report dict as a concise Markdown summary."""
    ea = report["exact_attack"]
    tc = report["technique"]
    bm = report["bar_multiset"]
    px = report["pixels"]
    tk = report["token_breakdown"]

    lines = [
        "# TabLens Offline Evaluation Report",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| Total Bars | {report['total_bars']} |",
        f"| Exact Attack F1 | {ea['f1'] * 100:.2f}% (P={ea['precision'] * 100:.2f}%, R={ea['recall'] * 100:.2f}%) |",
        f"| Technique F1 | {tc['f1'] * 100:.2f}% |",
        f"| Bar-Multiset F1 | {bm['f1'] * 100:.2f}% |",
        f"| Rest & Duration Exact Accuracy | {report['rest_duration_exact_accuracy'] * 100:.2f}% |",
        f"| String Shift Rate (±1/±2) | {report['string_shift_rate'] * 100:.2f}% ({report['string_shift_notes']} notes) |",
        f"| Bar-Level Fault-Exposure Recall | {report['fault_exposure_recall'] * 100:.2f}% ({len(report['error_bars'])} error bars) |",
        f"| Escalated Bar Ratio | {report['escalated_bar_ratio'] * 100:.2f}% ({len(report['flagged_bars'])} flagged) |",
        f"| Total Image Pixels | {px['total_image_pixels']:,} ({px['total_image_count']} images) |",
        f"| Effective Weighted Token Cost | {tk['effective_cost']:,.2f} |",
    ]
    if tk.get("estimated_usd") is not None:
        lines.append(f"| Estimated USD | ${tk['estimated_usd']:.4f} |")

    bc = report.get("baseline_comparison")
    if isinstance(bc, dict):
        lines.extend(
            [
                "",
                f"## Baseline Comparison (`{bc.get('baseline_label')}`)",
                "",
                f"- Effective Cost Ratio: `{bc['effective_cost_ratio']}` (<= 1/3 target: `{bc['meets_3x_cost_target']}`)",
                f"- Exact Attack F1 Delta: `{bc['exact_attack_f1_delta']:+.6f}` (zero regression: `{bc['meets_zero_regression_f1']}`)",
                f"- Pixel Load Ratio: `{bc['pixel_load_ratio']}`",
            ]
        )
    return "\n".join(lines) + "\n"


def build_frozen_baseline(report: dict[str, Any], label: str) -> dict[str, Any]:
    """Extract the canonical frozen baseline snapshot from an eval report."""
    return {
        "schema_version": "1.0",
        "label": label,
        "exact_attack_f1": report["exact_attack"]["f1"],
        "technique_f1": report["technique"]["f1"],
        "shift_rate": report["string_shift_rate"],
        "escalated_bar_ratio": report["escalated_bar_ratio"],
        "total_image_pixels": report["pixels"]["total_image_pixels"],
        "effective_cost": report["token_breakdown"]["effective_cost"],
        "token_breakdown": report["token_breakdown"],
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _add_eval_arguments(p: argparse.ArgumentParser, *, required_ref_pred: bool) -> None:
    p.add_argument("--ref", required=required_ref_pred, help="Reference score.json or inspect.json.")
    p.add_argument("--pred", required=required_ref_pred, help="Predicted score.json.")
    p.add_argument("--audit-json", default=None, help="Optional string_audit.json path.")
    p.add_argument("--work-dir", default=None, help="Optional track work directory for image manifests.")
    p.add_argument("--tokens-json", default=None, help="Optional session tokens JSON path.")
    p.add_argument("--w-cache", type=float, default=None, help="Cached input token weight (default: 0.25).")
    p.add_argument("--w-out", type=float, default=None, help="Output/reasoning token weight (default: 4.0).")
    p.add_argument("--baseline", default=None, help="Optional frozen_baseline.json for comparison.")
    p.add_argument("--dedup-ref", action="store_true", help="Deduplicate simultaneous same-string ref attacks.")
    p.add_argument("--pdf-overrides", default=None, help="Optional pdf_overrides.json path.")


def _run_eval_from_args(args: argparse.Namespace) -> dict[str, Any]:
    ref_score = load_normalized_score(pathlib.Path(args.ref))
    pred_score = load_normalized_score(pathlib.Path(args.pred))
    audit_data = (
        json.loads(pathlib.Path(args.audit_json).read_text(encoding="utf-8"))
        if args.audit_json
        else None
    )
    work_dir = pathlib.Path(args.work_dir) if args.work_dir else None
    tokens_data = (
        json.loads(pathlib.Path(args.tokens_json).read_text(encoding="utf-8"))
        if args.tokens_json
        else None
    )
    baseline_data = (
        json.loads(pathlib.Path(args.baseline).read_text(encoding="utf-8"))
        if args.baseline
        else None
    )
    pdf_overrides = (
        json.loads(pathlib.Path(args.pdf_overrides).read_text(encoding="utf-8"))
        if args.pdf_overrides
        else None
    )
    return evaluate_run(
        ref_score,
        pred_score,
        audit_data=audit_data,
        work_dir=work_dir,
        tokens_data=tokens_data,
        w_cache=args.w_cache,
        w_out=args.w_out,
        baseline_data=baseline_data,
        dedup_ref=bool(args.dedup_ref),
        pdf_overrides=pdf_overrides,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.eval.benchmark",
        description="Offline deterministic benchmark evaluator for TabLens.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_eval = sub.add_parser("eval", help="Evaluate predicted score against reference and optional baseline.")
    _add_eval_arguments(p_eval, required_ref_pred=True)
    p_eval.add_argument("--out-json", default=None, help="Output JSON report path.")
    p_eval.add_argument("--out-md", default=None, help="Output Markdown report path.")

    p_freeze = sub.add_parser("freeze-baseline", help="Freeze a baseline snapshot JSON.")
    p_freeze.add_argument("--eval-json", default=None, help="Existing eval_report.json to freeze.")
    _add_eval_arguments(p_freeze, required_ref_pred=False)
    p_freeze.add_argument("--label", required=True, help="Human-readable baseline label.")
    p_freeze.add_argument("-o", "--out", required=True, help="Output frozen_baseline.json path.")

    args = parser.parse_args(argv)

    if args.command == "eval":
        report = _run_eval_from_args(args)
        md = format_eval_markdown(report)
        if args.out_json:
            out_j = pathlib.Path(args.out_json)
            out_j.parent.mkdir(parents=True, exist_ok=True)
            out_j.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if args.out_md:
            out_m = pathlib.Path(args.out_md)
            out_m.parent.mkdir(parents=True, exist_ok=True)
            out_m.write_text(md, encoding="utf-8")
        print(md, end="")
        return 0

    if args.command == "freeze-baseline":
        if args.eval_json:
            report = json.loads(pathlib.Path(args.eval_json).read_text(encoding="utf-8"))
        else:
            if not args.ref or not args.pred:
                print("Error: freeze-baseline requires either --eval-json or both --ref and --pred.", file=sys.stderr)
                return 2
            report = _run_eval_from_args(args)
        frozen = build_frozen_baseline(report, args.label)
        out_p = pathlib.Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(frozen, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Frozen baseline '{args.label}' written to {out_p}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
