# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Backward-compatible CLI facade and single-command Stage 4 ``gate`` entrypoint.

Delegates cleanly to the acyclic modules:
  - ``src.pdf_tools.staff_geometry``
  - ``src.pdf_tools.guide_renderer``
  - ``src.pdf_tools.score_auditor``
  - ``src.pdf_tools.audit_feedback``
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

from src.gp_builder.assemble import assemble_chunks
from src.gp_builder.compiler import compile_score
from src.gp_builder.score_analysis import check_analysis_score_parity
from src.gp_builder.validator import validate_score
from src.pdf_tools.audit_feedback import generate_audit_feedback
from src.pdf_tools.guide_renderer import (
    STRING_COLORS_HEX,
    STRING_COLORS_RGB,
    compose_review_strips,
    generate_bars_guided_dir,
    generate_guided_dir,
    parse_bars_filter,
    render_guided_bar,
    render_guided_system,
)
from src.pdf_tools.score_auditor import (
    DigitBlob,
    _cluster_onset_columns,
    _extract_bar_json_strings,
    audit_album,
    audit_track,
    check_alphatab_inspect_parity,
    detect_measure_string_blobs,
)
from src.pdf_tools.staff_geometry import (
    BarlineSpan,
    MeasureSpan,
    TabGeometry,
    _format_bar_badge,
    _resolve_display_bar_offset,
    detect_tab_geometry,
)

__all__ = [
    # 9 explicit backward-compatibility symbols
    "_extract_bar_json_strings",
    "_format_bar_badge",
    "_resolve_display_bar_offset",
    "audit_track",
    "detect_measure_string_blobs",
    "detect_tab_geometry",
    "generate_bars_guided_dir",
    "render_guided_system",
    "render_guided_bar",
    # Additional exported helpers & types
    "STRING_COLORS_HEX",
    "STRING_COLORS_RGB",
    "BarlineSpan",
    "DigitBlob",
    "MeasureSpan",
    "TabGeometry",
    "audit_album",
    "check_alphatab_inspect_parity",
    "compose_review_strips",
    "generate_guided_dir",
    "run_gate",
]

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_VERIFY_RENDER_MJS = _REPO_ROOT / "tools" / "alphatab_verify" / "verify_render.mjs"


def _sorted_chunk_paths(chunks_dir: Path) -> list[Path]:
    """Return chunk_*.json files sorted ascending by bars[0]['number']."""
    paths = sorted(chunks_dir.glob("chunk_*.json"))
    if not paths:
        raise FileNotFoundError(f"No chunk_*.json files found in {chunks_dir}")

    def _first_bar_num(p: Path) -> tuple[int, str]:
        data = json.loads(p.read_text(encoding="utf-8"))
        bars = data.get("bars") or []
        if bars and isinstance(bars[0], dict) and "number" in bars[0]:
            return (int(bars[0]["number"]), p.name)
        return (10**9, p.name)

    return sorted(paths, key=_first_bar_num)


def _prioritize_flagged_bars(audit_report: dict[str, Any], max_bars: int) -> tuple[list[int], str | None]:
    """Select unwaived HIGH/SHIFT/MEDIUM bars prioritized HIGH > SHIFT > MEDIUM, capped at max_bars."""
    high_set: set[int] = set()
    shift_set: set[int] = set()
    med_set: set[int] = set()
    for b in audit_report.get("bars") or []:
        sev = b.get("severity")
        if sev == "WAIVED":
            continue
        bn = int(b["bar"])
        is_shift = bool((b.get("shift") or {}).get("is_shift_candidate"))
        if sev == "HIGH":
            high_set.add(bn)
        elif is_shift:
            shift_set.add(bn)
        elif sev == "MEDIUM":
            med_set.add(bn)

    ordered = sorted(high_set) + sorted(shift_set - high_set) + sorted(med_set - high_set - shift_set)
    if max_bars > 0 and len(ordered) > max_bars:
        truncated = ordered[:max_bars]
        notice = (
            f"Truncated review strips from {len(ordered)} flagged bars to --max-bars={max_bars} "
            f"(prioritized HIGH > SHIFT > MEDIUM); remaining bars: {ordered[max_bars:]}"
        )
        return sorted(truncated), notice
    return sorted(ordered), None


def run_gate(
    *,
    systems_dir: str | Path,
    analysis_path: str | Path,
    score_json_path: str | Path | None = None,
    chunks_dir: str | Path | None = None,
    work_dir: str | Path | None = None,
    out_gp: str | Path | None = None,
    waivers_path: str | Path | None = None,
    max_bars: int = 25,
    verify_script: str | Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run the deterministic Stage 4 gate: assemble -> validate -> compile -> render -> audit -> strips."""
    if bool(score_json_path) == bool(chunks_dir):
        raise ValueError("Provide exactly one of --score-json or --chunks-dir")

    analysis_p = Path(analysis_path)
    systems_p = Path(systems_dir)
    if work_dir is not None:
        work_p = Path(work_dir)
    elif score_json_path is not None:
        work_p = Path(score_json_path).parent
    else:
        work_p = analysis_p.parent
    work_p.mkdir(parents=True, exist_ok=True)
    slug = work_p.name or "score"

    # 1) Assemble if --chunks-dir
    if chunks_dir is not None:
        chunk_files = _sorted_chunk_paths(Path(chunks_dir))
        score_p = work_p / f"{slug}_full.json"
        try:
            assemble_chunks(chunk_files, score_p)
        except Exception as exc:
            print(f"[gate] assemble failed: {exc}", file=sys.stderr)
            return 1, {"stage": "assemble", "error": str(exc)}
    else:
        assert score_json_path is not None
        score_p = Path(score_json_path)

    # 2) Validate score + analysis parity
    try:
        score_data = json.loads(score_p.read_text(encoding="utf-8"))
        analysis_data = json.loads(analysis_p.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[gate] failed to read JSON input: {exc}", file=sys.stderr)
        return 1, {"stage": "load", "error": str(exc)}

    val_report = validate_score(score_data)
    if not val_report.ok:
        print(f"[gate] validation failed:\n{val_report.summary()}", file=sys.stderr)
        return 1, {"stage": "validate", "errors": [str(e) for e in val_report.errors]}

    # 3) Compile .gp
    gp_p = Path(out_gp) if out_gp is not None else (work_p / f"{slug}.gp")
    try:
        compile_score(score_data, gp_p, validate=False)
    except Exception as exc:
        print(f"[gate] compile failed: {exc}", file=sys.stderr)
        return 1, {"stage": "compile", "error": str(exc)}

    # 4) Pass 1 headless alphaTab inspect + bounds (--no-full-svg)
    render_dir = work_p / "render"
    render_dir.mkdir(parents=True, exist_ok=True)
    v_script = Path(verify_script) if verify_script is not None else _VERIFY_RENDER_MJS
    cmd1 = [
        "node",
        str(v_script),
        str(gp_p),
        "--out-dir",
        str(render_dir),
        "--no-full-svg",
    ]
    proc1 = subprocess.run(cmd1, capture_output=True, text=True)
    if proc1.returncode != 0:
        if proc1.stderr:
            print(proc1.stderr, file=sys.stderr, end="")
        return 1, {"stage": "render_pass1", "returncode": proc1.returncode, "stderr": proc1.stderr}

    inspect_p = render_dir / "inspect.json"
    eff_waivers: Path | None = None
    if waivers_path is not None:
        eff_waivers = Path(waivers_path)
    elif (work_p / "audit_waivers.json").is_file():
        eff_waivers = work_p / "audit_waivers.json"

    # 5) Blind audit with inspect.json bounds & parity + waivers
    audit_report = audit_track(
        systems_dir=systems_p,
        score_json_path=score_p,
        analysis_path=analysis_p,
        track_slug=slug,
        inspect_json_path=inspect_p if inspect_p.is_file() else None,
        waivers_path=eff_waivers,
    )
    audit_json_p = work_p / "string_audit.json"
    audit_json_p.write_text(json.dumps(audit_report, ensure_ascii=False, indent=2), encoding="utf-8")

    # 6) Check flagged bars & generate on-demand review strips
    flagged_bars, trunc_notice = _prioritize_flagged_bars(audit_report, max_bars=max_bars)
    has_global_blockers = len(audit_report.get("global_findings") or []) > 0
    bars_guided_dir = work_p / "bars_guided"
    render_bars_dir = work_p / "render_bars"
    review_strips_dir = work_p / "review_strips"

    if flagged_bars:
        generate_bars_guided_dir(
            systems_dir=systems_p,
            out_dir=bars_guided_dir,
            analysis_path=analysis_p,
            bars_filter=set(flagged_bars),
            zoom=1.5,
        )
        bars_csv = ",".join(str(b) for b in flagged_bars)
        cmd2 = [
            "node",
            str(v_script),
            str(gp_p),
            "--out-dir",
            str(render_bars_dir),
            "--bars",
            bars_csv,
            "--bar-crops",
            "--no-full-svg",
        ]
        proc2 = subprocess.run(cmd2, capture_output=True, text=True)
        if proc2.returncode != 0:
            if proc2.stderr:
                print(proc2.stderr, file=sys.stderr, end="")
            return 1, {"stage": "render_pass2", "returncode": proc2.returncode, "stderr": proc2.stderr}

        compose_review_strips(
            bars_guided_dir=bars_guided_dir,
            rendered_bars_dir=render_bars_dir,
            bar_numbers=flagged_bars,
            out_dir=review_strips_dir,
        )

    # 7) Generate repair_feedback.md
    feedback_p = work_p / "repair_feedback.md"
    generate_audit_feedback(
        score_json_path=score_p,
        string_audit_path=audit_json_p,
        bars_guided_dir=bars_guided_dir,
        analysis_path=analysis_p,
        out_md_path=feedback_p,
        review_strips_dir=review_strips_dir,
        emit_commands=False,
        truncated_notice=trunc_notice,
    )

    s = audit_report["summary"]
    needs_repair = (
        s.get("high_count", 0) > 0
        or s.get("medium_count", 0) > 0
        or s.get("shift_candidate_count", 0) > 0
        or has_global_blockers
    )
    exit_code = 2 if needs_repair else 0
    return exit_code, {
        "exit_code": exit_code,
        "score_json": str(score_p),
        "out_gp": str(gp_p),
        "audit_json": str(audit_json_p),
        "feedback_md": str(feedback_p),
        "flagged_bars": flagged_bars,
        "summary": s,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic CV TAB-string geometry, color-coded guided crops, blind auditor, and Stage 4 gate."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_guide = sub.add_parser("guide", help="Generate color-coded string-guided PNGs for a systems dir.")
    p_guide.add_argument("--systems-dir", required=True, help="Directory containing sys_*.png files")
    p_guide.add_argument("--out-dir", required=True, help="Output directory for sys_*_guided.png files")
    p_guide.add_argument("--analysis", default=None, help="Optional analysis.json for bar counts & numbers")

    p_bars = sub.add_parser("bars-guide", help="Generate purely geometric 1-bar zoomed color-coded PNGs.")
    p_bars.add_argument("--systems-dir", required=True, help="Directory containing sys_*.png files")
    p_bars.add_argument("--out-dir", required=True, help="Output directory for bar_NNN.png files")
    p_bars.add_argument("--analysis", default=None, help="Optional analysis.json")
    p_bars.add_argument("--bars", default=None, help="Optional comma/range filter of 1-based bar numbers (e.g. '1,6,10-15')")
    p_bars.add_argument("--zoom", type=float, default=1.5, help="Zoom scale factor (default: 1.5)")

    p_audit = sub.add_parser("audit", help="Audit a single track's *_full.json against system PNGs.")
    p_audit.add_argument("--systems-dir", required=True)
    p_audit.add_argument("--score-json", required=True)
    p_audit.add_argument("--analysis", required=True)
    p_audit.add_argument("--out-json", required=True)
    p_audit.add_argument("--inspect-json", default=None, help="Optional alphaTab inspect.json for optical bounds & parity")
    p_audit.add_argument("--waivers", default=None, help="Optional human-authored audit_waivers.json")

    p_album = sub.add_parser("audit-album", help="Audit all tracks in an album directory.")
    p_album.add_argument("--album-dir", required=True)
    p_album.add_argument("--out-json", required=True)
    p_album.add_argument("--out-md", required=True)

    p_strips = sub.add_parser("review-strips", help="Compose vertical [Original / Render] comparison strips.")
    p_strips.add_argument("--bars-guided-dir", required=True)
    p_strips.add_argument("--rendered-bars-dir", required=True)
    p_strips.add_argument("--bars", required=True, help="Comma/range bar numbers (e.g. '3,7,12-14')")
    p_strips.add_argument("--out-dir", required=True)

    p_gate = sub.add_parser("gate", help="Single-command Stage 4 assemble -> validate -> compile -> inspect -> audit -> strips.")
    g_src = p_gate.add_mutually_exclusive_group(required=True)
    g_src.add_argument("--score-json", default=None, help="Path to assembled *_full.json")
    g_src.add_argument("--chunks-dir", default=None, help="Directory of chunk_*.json files to assemble")
    p_gate.add_argument("--systems-dir", required=True)
    p_gate.add_argument("--analysis", required=True)
    p_gate.add_argument("--work-dir", default=None)
    p_gate.add_argument("--out-gp", default=None)
    p_gate.add_argument("--waivers", default=None)
    p_gate.add_argument("--max-bars", type=int, default=25)

    args = parser.parse_args(argv)

    if args.command == "guide":
        manifest = generate_guided_dir(
            systems_dir=args.systems_dir,
            out_dir=args.out_dir,
            analysis_path=args.analysis,
        )
        mismatches = sum(1 for s in manifest["systems"] if not s["barline_count_match"])
        print(
            f"Generated {manifest['count']} guided PNGs -> {Path(args.out_dir).resolve()} "
            f"(barline mismatches: {mismatches})"
        )
        return 0
    if args.command == "bars-guide":
        bars_filter = parse_bars_filter(args.bars)
        manifest = generate_bars_guided_dir(
            systems_dir=args.systems_dir,
            out_dir=args.out_dir,
            analysis_path=args.analysis,
            bars_filter=bars_filter,
            zoom=args.zoom,
        )
        print(f"Generated {manifest['count']} 1-bar guided PNGs -> {Path(args.out_dir).resolve()}")
        return 0
    if args.command == "audit":
        report = audit_track(
            systems_dir=args.systems_dir,
            score_json_path=args.score_json,
            analysis_path=args.analysis,
            inspect_json_path=args.inspect_json,
            waivers_path=args.waivers,
        )
        out_p = Path(args.out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        s = report["summary"]
        print(
            f"Audited {report['track_slug']} ({report['model_used']}): "
            f"{s['total_bars']} bars | HIGH={s['high_count']} MEDIUM={s['medium_count']} "
            f"SHIFT={s['shift_candidate_count']} WAIVED={s.get('waived_count', 0)} | "
            f"barline_mismatches={s['barline_mismatch_systems']}"
        )
        return 0
    if args.command == "audit-album":
        report = audit_album(
            album_dir=args.album_dir,
            out_json=args.out_json,
            out_md=args.out_md,
        )
        t = report["totals"]
        print(
            f"Audited {t['tracks']} tracks ({t['total_systems']} systems, {t['total_bars']} bars): "
            f"HIGH={t['high_count']}, MEDIUM={t['medium_count']}, SHIFT={t['shift_candidate_count']}, "
            f"barline_mismatches={t['barline_mismatch_systems']}"
        )
        return 0
    if args.command == "review-strips":
        bar_set = parse_bars_filter(args.bars) or set()
        res = compose_review_strips(
            bars_guided_dir=args.bars_guided_dir,
            rendered_bars_dir=args.rendered_bars_dir,
            bar_numbers=sorted(bar_set),
            out_dir=args.out_dir,
        )
        print(f"Generated {res['count']} review strip(s) -> {Path(args.out_dir).resolve()} (skipped={len(res['skipped'])})")
        return 0
    if args.command == "gate":
        code, info = run_gate(
            systems_dir=args.systems_dir,
            analysis_path=args.analysis,
            score_json_path=args.score_json,
            chunks_dir=args.chunks_dir,
            work_dir=args.work_dir,
            out_gp=args.out_gp,
            waivers_path=args.waivers,
            max_bars=args.max_bars,
        )
        if code in (0, 2):
            s = info["summary"]
            print(
                f"[gate] exit={code} | HIGH={s['high_count']} MEDIUM={s['medium_count']} "
                f"SHIFT={s['shift_candidate_count']} WAIVED={s.get('waived_count', 0)} "
                f"global={s.get('global_finding_count', 0)} | feedback={info['feedback_md']}"
            )
        return code
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
