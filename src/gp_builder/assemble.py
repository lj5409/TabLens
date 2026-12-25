# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Reusable chunk assembler & cross-voice unison auditor for JSON fingerstyle scores.

Usage:
    python -m src.gp_builder.assemble <chunk1.json> <chunk2.json> ... -o <full.json>
        [--key-accidentals 3] [--key-mode Major] [--bars-per-line 3] [--no-validate]
"""

from __future__ import annotations

import argparse
import copy
from fractions import Fraction
import json
import pathlib
import sys
from typing import Any

from .music_theory import beat_duration_fraction
from .validator import _extract_voices, validate_score


def find_cross_voice_same_string_unisons(
    bars: list[dict[str, Any]],
) -> list[tuple[int, Fraction, int, list[tuple[int, int]]]]:
    """Return list of (bar_number, offset_whole_notes, string, [(voice_idx, fret), ...])
    where multiple voices attack the exact same string at the exact same beat offset.
    """
    findings: list[tuple[int, Fraction, int, list[tuple[int, int]]]] = []
    for idx, bar in enumerate(bars, 1):
        bar_num = int(bar.get("number", idx))
        voices = _extract_voices(bar)
        at: dict[tuple[Fraction, int], list[tuple[int, int]]] = {}
        for v_idx, beats in sorted(voices.items()):
            pos = Fraction(0, 1)
            for beat in beats:
                for note in beat.get("notes", []):
                    g_str = int(note["string"])
                    fret = int(note["fret"])
                    at.setdefault((pos, g_str), []).append((v_idx, fret))
                pos += beat_duration_fraction(
                    beat["duration"],
                    int(beat.get("dots", 0)),
                    beat.get("tuplet"),
                    beat.get("grace"),
                )
        for (pos, g_str), hits in sorted(at.items()):
            if len({v for v, _ in hits}) > 1:
                findings.append((bar_num, pos, g_str, hits))
    return findings


def count_score_stats(score: dict[str, Any]) -> dict[str, int]:
    """Return exact counts of bars, non-empty voices, beats, rests, and notes."""
    bars = score.get("bars", [])
    voices_count = 0
    beats_count = 0
    rests_count = 0
    notes_count = 0
    for bar in bars:
        voices = _extract_voices(bar)
        for blist in voices.values():
            if not blist:
                continue
            voices_count += 1
            for beat in blist:
                beats_count += 1
                if beat.get("rest"):
                    rests_count += 1
                notes_count += len(beat.get("notes", []))
    return {
        "bars": len(bars),
        "voices": voices_count,
        "beats": beats_count,
        "rests": rests_count,
        "notes": notes_count,
    }


def assemble_chunks(
    chunk_paths: list[str | pathlib.Path],
    *,
    meta_overrides: dict[str, Any] | None = None,
    track_overrides: dict[str, Any] | None = None,
    key_override: dict[str, Any] | None = None,
    tempo_override: Any | None = None,
    time_signature_override: str | None = None,
    bars_per_line: int | None = None,
) -> dict[str, Any]:
    """Merge ordered chunk JSON files into a single validated score dictionary."""
    if not chunk_paths:
        raise ValueError("At least one chunk JSON path is required.")

    chunks: list[dict[str, Any]] = []
    for cp in chunk_paths:
        p = pathlib.Path(cp)
        if not p.is_file():
            raise FileNotFoundError(f"Chunk file not found: {p}")
        chunks.append(json.loads(p.read_text(encoding="utf-8")))

    base = chunks[0]
    assembled: dict[str, Any] = {}

    for top_key in ("meta", "track", "layout", "time_signature", "key", "tempo", "triplet_feel", "default_dynamic"):
        if top_key in base:
            assembled[top_key] = copy.deepcopy(base[top_key])

    # Merge any explicit chords registry across chunks
    merged_chords: list[Any] = []
    seen_chord_names: set[str] = set()
    for ch in chunks:
        for cdef in ch.get("chords", []):
            cname = cdef.strip() if isinstance(cdef, str) else str(cdef.get("name", "")).strip()
            if cname and cname not in seen_chord_names:
                seen_chord_names.add(cname)
                merged_chords.append(copy.deepcopy(cdef))
    if merged_chords:
        assembled["chords"] = merged_chords

    # Apply overrides
    if meta_overrides:
        assembled.setdefault("meta", {}).update(meta_overrides)
    if track_overrides:
        assembled.setdefault("track", {}).update(track_overrides)
    if key_override is not None:
        assembled["key"] = copy.deepcopy(key_override)
    if tempo_override is not None:
        assembled["tempo"] = copy.deepcopy(tempo_override)
    if time_signature_override is not None:
        assembled["time_signature"] = time_signature_override
    if bars_per_line is not None:
        assembled.setdefault("layout", {})["bars_per_line"] = int(bars_per_line)

    # Concatenate bars and verify contiguous numbering
    merged_bars: list[dict[str, Any]] = []
    for ch_idx, ch in enumerate(chunks):
        ch_bars = ch.get("bars", [])
        if not isinstance(ch_bars, list) or not ch_bars:
            raise ValueError(f"Chunk {chunk_paths[ch_idx]} has no bars.")
        for b in ch_bars:
            expected_num = len(merged_bars) + 1
            b_copy = copy.deepcopy(b)
            orig_num = b_copy.get("number")
            if orig_num is not None and int(orig_num) != expected_num:
                raise ValueError(
                    f"Bar numbering discontinuity in {chunk_paths[ch_idx]}: "
                    f"expected bar {expected_num}, found number={orig_num}."
                )
            b_copy["number"] = expected_num
            merged_bars.append(b_copy)

    assembled["bars"] = merged_bars
    return assembled


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.gp_builder.assemble",
        description="Assemble ordered chunk JSON files into a single full-song JSON score.",
    )
    parser.add_argument("chunks", nargs="+", help="Ordered chunk JSON files.")
    parser.add_argument("-o", "--output", required=True, help="Output assembled JSON path.")
    parser.add_argument("--key-accidentals", type=int, help="Override written key signature accidentals (-7..7).")
    parser.add_argument("--key-mode", choices=["Major", "Minor"], help="Override key signature mode.")
    parser.add_argument("--bars-per-line", type=int, help="Override layout.bars_per_line.")
    parser.add_argument("--no-validate", action="store_true", help="Skip strict score validation.")
    parser.add_argument(
        "--fail-on-unison",
        action="store_true",
        help="Return non-zero if any cross-voice same-string simultaneous unisons are found.",
    )
    args = parser.parse_args(argv)

    key_override = None
    if args.key_accidentals is not None or args.key_mode is not None:
        first = json.loads(pathlib.Path(args.chunks[0]).read_text(encoding="utf-8"))
        base_key = dict(first.get("key", {"accidentals": 0, "mode": "Major"}))
        if args.key_accidentals is not None:
            base_key["accidentals"] = args.key_accidentals
        if args.key_mode is not None:
            base_key["mode"] = args.key_mode
        key_override = base_key

    assembled = assemble_chunks(
        args.chunks,
        key_override=key_override,
        bars_per_line=args.bars_per_line,
    )

    unisons = find_cross_voice_same_string_unisons(assembled["bars"])
    if unisons:
        print(f"WARNING: Found {len(unisons)} cross-voice same-string unison(s):", file=sys.stderr)
        for bar_num, pos, g_str, hits in unisons:
            print(f"  bar {bar_num}, offset {pos}, string {g_str}: {hits}", file=sys.stderr)
        if args.fail_on_unison:
            return 1

    if not args.no_validate:
        report = validate_score(assembled)
        print(report.format_summary())
        if not report.ok:
            print(
                f"FAILED: {len(report.errors)} error(s), {len(report.warnings)} warning(s)",
                file=sys.stderr,
            )
            return 1

    out_path = pathlib.Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(assembled, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    stats = count_score_stats(assembled)
    print(
        f"Assembled {out_path} from {len(args.chunks)} chunks: "
        f"{stats['bars']} bars, {stats['voices']} voices, {stats['beats']} beats "
        f"({stats['rests']} rests), {stats['notes']} notes, {len(unisons)} cross-voice unisons."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
