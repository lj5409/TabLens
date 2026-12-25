# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Targeted self-repair Markdown feedback generator for transcribed guitar scores.

Combines:
  1. Strict music-theory / rational-rhythm validation (`src.gp_builder.validator`)
  2. Exact per-bar per-voice duration sum math
  3. Cross-voice same-string unison detection (`src.gp_builder.grid_shorthand`)
  4. Deterministic CV TAB-string / blob-count / onset-shift audit (`string_audit.json`)
  5. Direct paths to 1-bar zoomed alignment PNGs (`bars_guided/bar_NNN.png`)

Lists ONLY failing/flagged bars so an LLM repair pass can focus 100% on exact defects.

CLI usage:
    python -m src.pdf_tools.audit_feedback \
        --score-json work/<Album>/<slug>/<slug>_full.json \
        --string-audit work/<Album>/<slug>/string_audit.json \
        --bars-guided-dir work/<Album>/<slug>/bars_guided \
        [--analysis work/<Album>/<slug>/analysis.json] \
        [--chunk-mode] \
        -o work/<Album>/<slug>/repair_feedback.md
"""

from __future__ import annotations

import argparse
from fractions import Fraction
import json
from pathlib import Path
import re
from typing import Any

from src.gp_builder.grid_shorthand import detect_cross_voice_unisons
from src.gp_builder.music_theory import beat_duration_fraction, parse_time_signature
from src.gp_builder.validator import ValidationReport, _extract_voices, validate_score
from src.pdf_tools.tab_string_guard import _format_bar_badge, _resolve_display_bar_offset

_BAR_LOC_RE = re.compile(r"\bbar\s+(\d+)\b", flags=re.IGNORECASE)


def _compute_voice_sums_by_bar(score: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Compute exact rational duration sums per voice for every bar in the score."""
    cur_ts = str(score.get("time_signature", "4/4"))
    try:
        _, _, cur_dur = parse_time_signature(cur_ts)
    except ValueError:
        cur_dur = Fraction(1, 1)

    out: dict[int, dict[str, Any]] = {}
    for idx, bar in enumerate(score.get("bars") or []):
        bnum = int(bar.get("number", idx + 1))
        if bar.get("time_signature"):
            cur_ts = str(bar["time_signature"])
            try:
                _, _, cur_dur = parse_time_signature(cur_ts)
            except ValueError:
                pass
        try:
            vmap = _extract_voices(bar)
        except ValueError:
            vmap = {}

        v_sums: dict[int, Fraction] = {}
        for v_idx, beats in sorted(vmap.items()):
            if not isinstance(beats, list) or not beats:
                continue
            tot = Fraction(0, 1)
            for bt in beats:
                if not isinstance(bt, dict) or not bt.get("duration"):
                    continue
                try:
                    tot += beat_duration_fraction(
                        bt["duration"],
                        dots=int(bt.get("dots", 0)),
                        tuplet=bt.get("tuplet"),
                        grace=bt.get("grace"),
                    )
                except ValueError:
                    pass
            v_sums[v_idx] = tot

        out[bnum] = {
            "time_signature": cur_ts,
            "expected": cur_dur,
            "anacrusis": bool(bar.get("anacrusis", False)),
            "free_time": bool(bar.get("free_time", False)),
            "voices": v_sums,
        }
    return out


def _extract_bar_num_from_location(location: str) -> int | None:
    m = _BAR_LOC_RE.search(location or "")
    return int(m.group(1)) if m else None


def generate_audit_feedback(
    score_json_path: str | Path,
    string_audit_path: str | Path | None = None,
    bars_guided_dir: str | Path | None = None,
    analysis_path: str | Path | None = None,
    chunk_mode: bool = False,
    include_low_onset: bool = False,
    out_md_path: str | Path | None = None,
) -> dict[str, Any]:
    """Build a targeted self-repair Markdown report listing only failing/flagged bars."""
    score_p = Path(score_json_path)
    score = json.loads(score_p.read_text(encoding="utf-8"))
    val_report: ValidationReport = validate_score(score, chunk_mode=chunk_mode)
    unisons = detect_cross_voice_unisons(score)
    voice_sums = _compute_voice_sums_by_bar(score)

    analysis_data: dict[str, Any] | None = None
    if analysis_path is not None and Path(analysis_path).is_file():
        analysis_data = json.loads(Path(analysis_path).read_text(encoding="utf-8"))
    disp_offset = _resolve_display_bar_offset(analysis_data)

    audit_data: dict[str, Any] | None = None
    audit_by_bar: dict[int, dict[str, Any]] = {}
    if string_audit_path is not None and Path(string_audit_path).is_file():
        audit_data = json.loads(Path(string_audit_path).read_text(encoding="utf-8"))
        for b in audit_data.get("bars") or []:
            if "bar" in b:
                audit_by_bar[int(b["bar"])] = b

    # Organize issues per bar
    global_errors: list[str] = []
    global_warnings: list[str] = []
    bar_val_errors: dict[int, list[str]] = {}
    bar_val_warnings: dict[int, list[str]] = {}
    bar_unisons: dict[int, list[str]] = {}

    for e in val_report.errors:
        bn = _extract_bar_num_from_location(e.location)
        if bn is None:
            global_errors.append(str(e))
        else:
            bar_val_errors.setdefault(bn, []).append(f"({e.location}) {e.message}")

    for w in val_report.warnings:
        bn = _extract_bar_num_from_location(w.location)
        if bn is None:
            global_warnings.append(str(w))
        else:
            bar_val_warnings.setdefault(bn, []).append(f"({w.location}) {w.message}")

    for u in unisons:
        if u.bar is not None:
            bar_unisons.setdefault(u.bar, []).append(u.message)

    # Determine failing/flagged bar set
    failing_bars: set[int] = set(bar_val_errors.keys()) | set(bar_val_warnings.keys()) | set(bar_unisons.keys())
    for bn, ab in audit_by_bar.items():
        sev = ab.get("severity", "OK")
        onset_sev = (ab.get("onset_alignment") or {}).get("shift_severity")
        if sev in ("HIGH", "MEDIUM"):
            failing_bars.add(bn)
        elif include_low_onset and onset_sev == "LOW":
            failing_bars.add(bn)

    sorted_failing = sorted(failing_bars)
    title = (score.get("meta") or {}).get("title") or score_p.stem
    total_bars = len(score.get("bars") or [])
    bg_dir = Path(bars_guided_dir) if bars_guided_dir is not None else (score_p.parent / "bars_guided")

    lines: list[str] = []
    lines.append(f"# Self-Repair Audit Feedback — {title}")
    lines.append("")
    lines.append(f"- **Score JSON**: `{score_p.as_posix()}` ({total_bars} bars)")
    if string_audit_path is not None:
        lines.append(f"- **CV String Audit**: `{Path(string_audit_path).as_posix()}`")
    lines.append(
        f"- **Summary**: **{len(sorted_failing)} bar(s) need attention** | "
        f"Validator: {len(val_report.errors)} error(s), {len(val_report.warnings)} warning(s) | "
        f"Cross-voice unisons: {len(unisons)}"
    )
    if audit_data is not None:
        s = audit_data.get("summary") or {}
        lines.append(
            f"- **CV Audit Totals**: HIGH={s.get('high_count', 0)}, MEDIUM={s.get('medium_count', 0)}, "
            f"SHIFT={s.get('shift_candidate_count', 0)}, barline_mismatches={s.get('barline_mismatch_systems', 0)}"
        )
    lines.append("")

    if global_errors or global_warnings:
        lines.append("## Score-Level Issues")
        lines.append("")
        for g in global_errors:
            lines.append(f"- {g}")
        for g in global_warnings:
            lines.append(f"- {g}")
        lines.append("")

    if not sorted_failing and not global_errors and not global_warnings:
        lines.append("## Result")
        lines.append("")
        lines.append("All bars passed validation, unison checks, and CV string/cluster auditing with **0 issues**.")
        lines.append("")
    else:
        lines.append("## Failing / Flagged Bars (Inspect & Fix Only These)")
        lines.append("")
        for bn in sorted_failing:
            badge = _format_bar_badge(bn, bn - 1, display_bar_offset=disp_offset)
            ab = audit_by_bar.get(bn) or {}
            sev_tags: list[str] = []
            if bn in bar_val_errors:
                sev_tags.append("VAL_ERROR")
            if bn in bar_val_warnings:
                sev_tags.append("VAL_WARN")
            if bn in bar_unisons:
                sev_tags.append("UNISON")
            if ab.get("severity") in ("HIGH", "MEDIUM"):
                sev_tags.append(f"CV_{ab['severity']}")
            elif include_low_onset and (ab.get("onset_alignment") or {}).get("shift_severity") == "LOW":
                sev_tags.append("CV_ONSET_LOW")

            lines.append(f"### Bar {bn} ({badge}) — `{' | '.join(sev_tags)}`")
            bar_png = bg_dir / f"bar_{bn:03d}.png"
            lines.append(f"- **Zoomed 1-Bar Guide**: `{bar_png.as_posix()}`")
            if ab.get("system_path"):
                lines.append(f"- **System Crop**: `{Path(ab['system_path']).as_posix()}`")

            # Exact voice duration sum math
            vs = voice_sums.get(bn)
            if vs is not None:
                exp = vs["expected"]
                v_parts: list[str] = []
                for vi, tot in sorted(vs["voices"].items()):
                    diff = tot - exp
                    if vs["anacrusis"]:
                        status = "anacrusis"
                    elif vs["free_time"]:
                        status = "free_time"
                    elif diff == 0:
                        status = "OK"
                    else:
                        status = f"DIFF {diff:+}"
                    v_parts.append(f"`v{vi}={tot}` ({status})")
                lines.append(f"- **Voice Duration Math** (`{vs['time_signature']}`, expected `{exp}`): " + ", ".join(v_parts))

            # Validator errors & warnings
            for msg in bar_val_errors.get(bn, []):
                lines.append(f"- **Validator Error**: {msg}")
            for msg in bar_val_warnings.get(bn, []):
                lines.append(f"- **Validator Warning**: {msg}")

            # Cross-voice unisons
            for msg in bar_unisons.get(bn, []):
                lines.append(f"- **Cross-Voice Unison**: {msg}")

            # CV string / blob-count / onset findings
            if ab:
                extra_s = ab.get("extra_json_strings") or []
                miss_s = ab.get("missing_json_strings") or []
                if extra_s:
                    lines.append(
                        f"- **Extra JSON Strings (blank on PDF)**: strings `{extra_s}` — verify whether these notes belong on another string or are tied (add `tie_end: true`) rather than re-plucked."
                    )
                if miss_s:
                    lines.append(
                        f"- **Missing Strings (ink detected on PDF)**: strings `{miss_s}` — inspect zoomed bar guide and add missing notes."
                    )
                sh = ab.get("shift") or {}
                if sh.get("is_shift_candidate"):
                    detail = f" ({sh['partial_shift_detail']})" if sh.get("partial_shift_detail") else ""
                    lines.append(
                        f"- **String Shift Hint**: recommended delta `{sh['recommended_delta']:+d}`{detail}."
                    )
                for bcm in ab.get("blob_count_mismatches") or []:
                    lines.append(
                        f"- **Blob Count Mismatch [{bcm['severity']}]**: string `{bcm['string']}` "
                        f"(`PDF≈{bcm['detected_blobs']}` vs `JSON={bcm['json_attacks']}` attacks / `{bcm['json_all']}` total, gap={bcm['gap']})."
                    )
                oa = ab.get("onset_alignment") or {}
                if oa.get("shift_severity") in ("MEDIUM", "LOW") and (
                    oa.get("shift_severity") == "MEDIUM" or include_low_onset
                ):
                    lines.append(
                        f"- **Onset Alignment Hint [{oa['shift_severity']}]**: max_rel_dev=`{oa.get('max_rel_dev')}` "
                        f"(PDF x_norm={oa.get('detected_onset_columns')} vs JSON onsets={oa.get('json_onset_ratios')})."
                    )
            lines.append("")

    md_text = "\n".join(lines)
    if out_md_path is not None:
        out_p = Path(out_md_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(md_text, encoding="utf-8")

    return {
        "markdown": md_text,
        "failing_bars": sorted_failing,
        "summary": {
            "total_bars": total_bars,
            "failing_bar_count": len(sorted_failing),
            "validator_errors": len(val_report.errors),
            "validator_warnings": len(val_report.warnings),
            "cross_voice_unisons": len(unisons),
            "cv_high": (audit_data.get("summary") or {}).get("high_count", 0) if audit_data else 0,
            "cv_medium": (audit_data.get("summary") or {}).get("medium_count", 0) if audit_data else 0,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.pdf_tools.audit_feedback",
        description="Generate a concise Markdown self-repair prompt listing only failing/flagged bars.",
    )
    parser.add_argument("--score-json", required=True, help="Path to score JSON file")
    parser.add_argument(
        "--string-audit",
        "--audit-json",
        dest="string_audit",
        default=None,
        help="Optional path to string_audit.json",
    )
    parser.add_argument(
        "--bars-guided-dir",
        "--bars-dir",
        dest="bars_guided_dir",
        default=None,
        help="Optional directory containing bar_NNN.png zoomed guides (defaults to <score_dir>/bars_guided)",
    )
    parser.add_argument("--analysis", default=None, help="Optional analysis.json for display_bar_start labels")
    parser.add_argument("--chunk-mode", action="store_true", help="Run validator in chunk mode")
    parser.add_argument("--include-low-onset", action="store_true", help="Also include LOW onset-shift hints")
    parser.add_argument(
        "-o",
        "--output",
        "--out-md",
        dest="output",
        default=None,
        help="Optional output Markdown path (prints to stdout if omitted)",
    )
    args = parser.parse_args(argv)

    result = generate_audit_feedback(
        score_json_path=args.score_json,
        string_audit_path=args.string_audit,
        bars_guided_dir=args.bars_guided_dir,
        analysis_path=args.analysis,
        chunk_mode=args.chunk_mode,
        include_low_onset=args.include_low_onset,
        out_md_path=args.output,
    )
    if args.output:
        s = result["summary"]
        print(
            f"Wrote feedback -> {Path(args.output).resolve()} "
            f"({s['failing_bar_count']}/{s['total_bars']} bars flagged | "
            f"val_err={s['validator_errors']} unisons={s['cross_voice_unisons']} "
            f"cv_high={s['cv_high']} cv_med={s['cv_medium']})"
        )
    else:
        print(result["markdown"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
