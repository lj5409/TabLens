# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""CLI entry point for src.gp_builder.

Usage:
    python -m src.gp_builder validate <input.json> [--chunk-mode]
    python -m src.gp_builder build <input.json> -o <output.gp> [--dump-gpif <path>] [--chunk-mode] [--no-validate]
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

from .compiler import compile_score
from .validator import ValidationError, validate_score


def _cmd_validate(args: argparse.Namespace) -> int:
    src = pathlib.Path(args.input)
    if not src.is_file():
        print(f"Error: file not found: {src}", file=sys.stderr)
        return 2
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"Error: invalid JSON in {src}: {exc}", file=sys.stderr)
        return 2

    report = validate_score(data, chunk_mode=bool(getattr(args, "chunk_mode", False)))
    print(report.format_summary())
    if report.ok:
        bars = data.get("bars", [])
        print(f"OK: {src.name} ({len(bars)} bars, {len(report.warnings)} warning(s))")
        return 0
    print(
        f"FAILED: {len(report.errors)} error(s), {len(report.warnings)} warning(s)",
        file=sys.stderr,
    )
    return 1


def _cmd_build(args: argparse.Namespace) -> int:
    src = pathlib.Path(args.input)
    if not src.is_file():
        print(f"Error: file not found: {src}", file=sys.stderr)
        return 2
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"Error: invalid JSON in {src}: {exc}", file=sys.stderr)
        return 2

    out = pathlib.Path(args.output) if args.output else src.with_suffix(".gp")
    try:
        if not args.no_validate:
            report = validate_score(data, chunk_mode=bool(getattr(args, "chunk_mode", False)))
            if report.warnings:
                print(report.format_summary())
            if not report.ok:
                print(report.format_summary(), file=sys.stderr)
                return 1
        written = compile_score(
            data,
            out,
            validate=False,
            dump_gpif_path=args.dump_gpif,
        )
    except ValidationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Build error: {exc}", file=sys.stderr)
        return 1

    print(f"Built GP8 archive: {written} ({written.stat().st_size} bytes)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.gp_builder",
        description="Validate and compile JSON fingerstyle guitar scores to native Guitar Pro 8 (.gp).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate a JSON score without building.")
    p_val.add_argument("input", help="Path to input JSON score file.")
    p_val.add_argument(
        "--chunk-mode",
        action="store_true",
        help="Allow non-1 starting bar.number and relax cross-chunk D.S./Segno/Coda checks.",
    )
    p_val.set_defaults(func=_cmd_validate)

    p_bld = sub.add_parser("build", help="Validate and compile a JSON score to a GP8 .gp file.")
    p_bld.add_argument("input", help="Path to input JSON score file.")
    p_bld.add_argument("-o", "--output", help="Output .gp path (default: <input>.gp).")
    p_bld.add_argument("--dump-gpif", help="Optional path to also write raw Content/score.gpif XML.")
    p_bld.add_argument(
        "--chunk-mode",
        action="store_true",
        help="Validate using chunk mode (non-1 starting bar.number, relaxed cross-chunk D.S./Coda).",
    )
    p_bld.add_argument("--no-validate", action="store_true", help="Skip strict validation before compiling.")
    p_bld.set_defaults(func=_cmd_build)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
