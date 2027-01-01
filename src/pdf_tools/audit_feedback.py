# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Targeted self-repair Markdown feedback generator for transcribed guitar scores.

Combines:
  1. Strict music-theory / rational-rhythm validation (`src.gp_builder.validator`)
  2. Exact per-bar per-voice duration sum math (`src.gp_builder.score_analysis`)
  3. Cross-voice same-string unison detection (`src.gp_builder.score_analysis`)
  4. Deterministic blind audit findings (`string_audit.json`)
  5. Direct links to `[Original / Render]` review strips (`review_strips/bar_NNN_compare.png`)

CLI usage:
    python -m src.pdf_tools.audit_feedback \
        --score-json work/<Album>/<slug>/<slug>_full.json \
        --string-audit work/<Album>/<slug>/string_audit.json \
        [--review-strips-dir work/<Album>/<slug>/review_strips] \
        [--bars-guided-dir work/<Album>/<slug>/bars_guided] \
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

from src.gp_builder.music_theory import parse_time_signature
from src.gp_builder.score_analysis import (
    compute_voice_duration_sums,
    extract_bar_attack_and_rest_profile,
    extract_voices,
    find_cross_voice_unisons,
)
from src.gp_builder.validator import ValidationReport, validate_score
from src.pdf_tools.staff_geometry import _format_bar_badge, _resolve_display_bar_offset

_BAR_LOC_RE = re.compile(r"\bbar\s+(\d+)\b", flags=re.IGNORECASE)
_HOISTED_GLOBAL_RULES = (
    "BARLINE_COUNT_MISMATCH",
    "ANALYSIS_SCORE_MISMATCH",
    "ALPHATAB_INSPECT_MISMATCH",
)


def _fmt_signed_fraction(val: Fraction) -> str:
    return f"+{val}" if val > 0 else str(val)


def _compute_voice_meta_by_bar(score: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Compute per-bar expected duration, voice duration sums, active voice count, and rest flag."""
    raw_sums = compute_voice_duration_sums(score)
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
            vmap = extract_voices(bar)
        except ValueError:
            vmap = {}
        active_voices = [vi for vi, bts in vmap.items() if isinstance(bts, list) and len(bts) > 0]
        prof = extract_bar_attack_and_rest_profile(bar, bar_duration=cur_dur)
        has_rest = bool(prof.get("is_full_rest")) or any(
            bool(spans) for spans in (prof.get("rest_spans_by_voice") or {}).values()
        )
        out[bnum] = {
            "time_signature": cur_ts,
            "expected": cur_dur,
            "anacrusis": bool(bar.get("anacrusis", False)),
            "free_time": bool(bar.get("free_time", False)),
            "voices": raw_sums.get(bnum, {}),
            "active_voices": active_voices,
            "has_rest": has_rest,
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
    *,
    review_strips_dir: str | Path | None = None,
    emit_commands: bool = True,
    truncated_notice: str | None = None,
) -> dict[str, Any]:
    """Build a targeted self-repair Markdown report listing only failing/flagged bars."""
    score_p = Path(score_json_path)
    score = json.loads(score_p.read_text(encoding="utf-8"))
    val_report: ValidationReport = validate_score(score, chunk_mode=chunk_mode)
    raw_unisons = find_cross_voice_unisons(score.get("bars") or [])
    voice_meta = _compute_voice_meta_by_bar(score)

    analysis_data: dict[str, Any] | None = None
    if analysis_path is not None and Path(analysis_path).is_file():
        analysis_data = json.loads(Path(analysis_path).read_text(encoding="utf-8"))
    disp_offset = _resolve_display_bar_offset(analysis_data)

    audit_data: dict[str, Any] | None = None
    audit_by_bar: dict[int, dict[str, Any]] = {}
    hoisted_global_findings: list[dict[str, Any]] = []
    waived_bars: list[int] = []
    stale_waivers: list[dict[str, Any]] = []

    if string_audit_path is not None and Path(string_audit_path).is_file():
        audit_data = json.loads(Path(string_audit_path).read_text(encoding="utf-8"))
        for b in audit_data.get("bars") or []:
            if "bar" in b:
                bn = int(b["bar"])
                audit_by_bar[bn] = b
                if b.get("severity") == "WAIVED":
                    waived_bars.append(bn)
        for gf in audit_data.get("global_findings") or []:
            if isinstance(gf, dict) and gf.get("rule_code") in _HOISTED_GLOBAL_RULES:
                hoisted_global_findings.append(gf)
        # Backward compat: synthesize BARLINE_COUNT_MISMATCH if summary reports it without global_findings
        if not any(g.get("rule_code") == "BARLINE_COUNT_MISMATCH" for g in hoisted_global_findings):
            bl_files = (audit_data.get("summary") or {}).get("barline_mismatch_files") or []
            for bf in bl_files:
                hoisted_global_findings.append(
                    {
                        "rule_code": "BARLINE_COUNT_MISMATCH",
                        "severity": "HIGH",
                        "message": f"System {bf} has a barline count mismatch against analysis.json",
                    }
                )
        stale_waivers = list(audit_data.get("stale_waivers") or [])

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

    for u in raw_unisons:
        bn = u.get("bar")
        if bn is not None:
            hits_desc = ", ".join(f"v{vi}:fret {fr}{'(tie)' if te else ''}" for vi, fr, te in u["hits"])
            bar_unisons.setdefault(int(bn), []).append(
                f"Same-string cross-voice unison on string {u['string']} at onset {u['onset']} ({hits_desc})"
            )

    # Determine failing/flagged bar set
    failing_bars: set[int] = set(bar_val_errors.keys()) | set(bar_val_warnings.keys()) | set(bar_unisons.keys())
    auto_low_bars: set[int] = set()
    for bn, ab in audit_by_bar.items():
        sev = ab.get("severity", "OK")
        if sev == "WAIVED":
            continue
        oa = ab.get("onset_alignment") or {}
        onset_sev = oa.get("shift_severity")
        has_low_finding = any(
            f.get("rule_code") == "ONSET_SHIFT_LOW" and not f.get("waived")
            for f in (ab.get("findings") or [])
        )
        vm = voice_meta.get(bn) or {}
        expose_low = include_low_onset or bool(vm.get("has_rest")) or len(vm.get("active_voices") or []) >= 2
        if sev in ("HIGH", "MEDIUM"):
            failing_bars.add(bn)
        elif expose_low and (onset_sev == "LOW" or has_low_finding):
            failing_bars.add(bn)
            auto_low_bars.add(bn)

    sorted_failing = sorted(failing_bars)
    title = (score.get("meta") or {}).get("title") or score_p.stem
    total_bars = len(score.get("bars") or [])
    bg_dir = Path(bars_guided_dir) if bars_guided_dir is not None else (score_p.parent / "bars_guided")
    rs_dir = Path(review_strips_dir) if review_strips_dir is not None else (score_p.parent / "review_strips")

    lines: list[str] = []
    lines.append(f"# Self-Repair Audit Feedback — {title}")
    lines.append("")

    # Hoist top-priority global structural blockers first!
    if hoisted_global_findings:
        lines.append("## Blocking Global Mismatches (Fix Before Bar-Level Edits)")
        lines.append("")
        order_map = {rc: idx for idx, rc in enumerate(_HOISTED_GLOBAL_RULES)}
        for gf in sorted(hoisted_global_findings, key=lambda x: order_map.get(str(x.get("rule_code")), 99)):
            lines.append(f"- **`{gf.get('rule_code')}`**: {gf.get('message', '')}")
        lines.append("")

    lines.append(f"- **Score JSON**: `{score_p.as_posix()}` ({total_bars} bars)")
    if string_audit_path is not None:
        lines.append(f"- **CV String Audit**: `{Path(string_audit_path).as_posix()}`")
    lines.append(
        f"- **Summary**: **{len(sorted_failing)} bar(s) need attention** | "
        f"Validator: {len(val_report.errors)} error(s), {len(val_report.warnings)} warning(s) | "
        f"Cross-voice unisons: {len(raw_unisons)}"
    )
    if audit_data is not None:
        s = audit_data.get("summary") or {}
        lines.append(
            f"- **CV Audit Totals**: HIGH={s.get('high_count', 0)}, MEDIUM={s.get('medium_count', 0)}, "
            f"SHIFT={s.get('shift_candidate_count', 0)}, WAIVED={s.get('waived_count', len(waived_bars))}, "
            f"barline_mismatches={s.get('barline_mismatch_systems', 0)}"
        )
    if waived_bars:
        lines.append(f"- **Human-Waived Bars**: `{sorted(waived_bars)}` (excluded from repair queue)")
    if stale_waivers:
        lines.append(f"- **Stale Waivers**: {len(stale_waivers)} waiver(s) invalidated by bar edits or unwaivable rules")
    if truncated_notice:
        lines.append(f"- **Strip Cap Notice**: {truncated_notice}")
    lines.append("")

    if global_errors or global_warnings:
        lines.append("## Score-Level Issues")
        lines.append("")
        for g in global_errors:
            lines.append(f"- {g}")
        for g in global_warnings:
            lines.append(f"- {g}")
        lines.append("")

    missing_strips: list[int] = []

    if not sorted_failing and not global_errors and not global_warnings and not hoisted_global_findings:
        lines.append("## Result")
        lines.append("")
        lines.append("All bars passed validation, unison checks, and blind auditing with **0 issues**.")
        lines.append("")
    elif sorted_failing:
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
            elif bn in auto_low_bars:
                sev_tags.append("CV_ONSET_LOW")

            lines.append(f"### Bar {bn} ({badge}) — `{' | '.join(sev_tags)}`")
            strip_png = rs_dir / f"bar_{bn:03d}_compare.png"
            bar_png = bg_dir / f"bar_{bn:03d}.png"
            if strip_png.is_file():
                lines.append(f"- **Review Strip (Original / Render)**: `{strip_png.as_posix()}`")
            else:
                missing_strips.append(bn)
                lines.append(f"- **Zoomed 1-Bar Guide**: `{bar_png.as_posix()}`")
            if ab.get("system_path"):
                lines.append(f"- **System Crop**: `{Path(ab['system_path']).as_posix()}`")

            vs = voice_meta.get(bn)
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
                        status = f"DIFF {_fmt_signed_fraction(diff)}"
                    v_parts.append(f"`v{vi}={tot}` ({status})")
                lines.append(f"- **Voice Duration Math** (`{vs['time_signature']}`, expected `{exp}`): " + ", ".join(v_parts))

            for msg in bar_val_errors.get(bn, []):
                lines.append(f"- **Validator Error**: {msg}")
            for msg in bar_val_warnings.get(bn, []):
                lines.append(f"- **Validator Warning**: {msg}")
            for msg in bar_unisons.get(bn, []):
                lines.append(f"- **Cross-Voice Unison**: {msg}")

            if ab:
                extra_s = ab.get("extra_json_strings") or []
                miss_s = ab.get("missing_json_strings") or []
                if extra_s:
                    lines.append(
                        f"- **Extra JSON Strings (blank on PDF)**: strings `{extra_s}` — verify whether notes belong on another string or are tied (`tie_end: true`)."
                    )
                if miss_s:
                    lines.append(
                        f"- **Missing Strings (ink detected on PDF)**: strings `{miss_s}` — inspect review strip and add missing notes."
                    )
                sh = ab.get("shift") or {}
                if sh.get("is_shift_candidate"):
                    detail = f" ({sh['partial_shift_detail']})" if sh.get("partial_shift_detail") else ""
                    lines.append(f"- **String Shift Hint**: recommended delta `{sh['recommended_delta']:+d}`{detail}.")
                for bcm in ab.get("blob_count_mismatches") or []:
                    lines.append(
                        f"- **Blob Count Mismatch [{bcm['severity']}]**: string `{bcm['string']}` "
                        f"(`PDF≈{bcm['detected_blobs']}` vs `JSON={bcm['json_attacks']}` attacks / `{bcm['json_all']}` total, gap={bcm['gap']})."
                    )
                # Structured findings for rest gaps, vertical voice alignment, tie-end unexpected attacks, onset shifts
                for f in ab.get("findings") or []:
                    if f.get("waived"):
                        continue
                    rc = f.get("rule_code")
                    if rc in (
                        "VERTICAL_VOICE_MISALIGNMENT",
                        "LEADING_REST_GAP",
                        "TRAILING_REST_GAP",
                        "REST_GAP_MISMATCH",
                        "TIE_END_UNEXPECTED_ATTACK",
                    ):
                        lines.append(f"- **`{rc}` [{f.get('severity')}]**: {f.get('message')}")
                oa = ab.get("onset_alignment") or {}
                if oa.get("shift_severity") in ("MEDIUM", "LOW") and (
                    oa.get("shift_severity") == "MEDIUM" or bn in auto_low_bars or include_low_onset
                ):
                    lines.append(
                        f"- **Onset Alignment Hint [{oa['shift_severity']}]**: max_rel_dev=`{oa.get('max_rel_dev')}` "
                        f"(mode={oa.get('mode', 'linear')}, PDF x_norm={oa.get('detected_onset_columns')} vs expected={oa.get('expected_optical_columns') or oa.get('json_onset_ratios')})."
                    )
            lines.append("")

        if emit_commands and missing_strips:
            bars_csv = ",".join(str(b) for b in missing_strips)
            sys_dir_hint = (audit_data or {}).get("systems_dir") or str((score_p.parent / "systems").as_posix())
            an_hint = str(Path(analysis_path).as_posix()) if analysis_path else str((score_p.parent / "analysis.json").as_posix())
            gp_hint = str((score_p.parent / f"{score_p.stem}.gp").as_posix())
            rend_bars_hint = str((score_p.parent / "render_bars").as_posix())
            lines.append("## Suggested Commands to Generate Missing Review Strips")
            lines.append("")
            lines.append("```bash")
            lines.append(
                f"python -m src.pdf_tools.tab_string_guard bars-guide --systems-dir {sys_dir_hint} --out-dir {bg_dir.as_posix()} --analysis {an_hint} --bars {bars_csv}"
            )
            lines.append(
                f"node tools/alphatab_verify/verify_render.mjs {gp_hint} --out-dir {rend_bars_hint} --bars {bars_csv} --bar-crops --no-full-svg"
            )
            lines.append(
                f"python -m src.pdf_tools.tab_string_guard review-strips --bars-guided-dir {bg_dir.as_posix()} --rendered-bars-dir {rend_bars_hint} --bars {bars_csv} --out-dir {rs_dir.as_posix()}"
            )
            lines.append("```")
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
            "cross_voice_unisons": len(raw_unisons),
            "global_findings": len(hoisted_global_findings),
            "waived_bars": len(waived_bars),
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
        help="Optional directory containing bar_NNN.png zoomed guides",
    )
    parser.add_argument(
        "--review-strips-dir",
        default=None,
        help="Optional directory containing bar_NNN_compare.png strips (defaults to <score_dir>/review_strips)",
    )
    parser.add_argument("--analysis", default=None, help="Optional analysis.json for display_bar_start labels")
    parser.add_argument("--chunk-mode", action="store_true", help="Run validator in chunk mode")
    parser.add_argument("--include-low-onset", action="store_true", help="Also include LOW onset-shift hints")
    parser.add_argument("--no-commands", action="store_true", help="Suppress suggested strip-generation commands")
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
        review_strips_dir=args.review_strips_dir,
        emit_commands=not args.no_commands,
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
