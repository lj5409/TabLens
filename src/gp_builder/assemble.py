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

from .music_theory import normalize_triplet_feel
from .score_analysis import extract_voices, find_cross_voice_unisons
from .validator import validate_score


def find_cross_voice_same_string_unisons(
    bars: list[dict[str, Any]],
) -> list[tuple[int, Fraction, int, list[tuple[int, int]]]]:
    """Backward-compatible wrapper returning (bar_number, offset, string, [(voice_idx, fret), ...])."""
    raw = find_cross_voice_unisons(bars, skip_rests=True, skip_grace=False)
    return [
        (item["bar"], item["onset"], item["string"], [(v, f) for v, f, _ in item["hits"]])
        for item in raw
    ]


def count_score_stats(score: dict[str, Any]) -> dict[str, int]:
    """Return exact counts of bars, non-empty voices, beats, rests, and notes."""
    bars = score.get("bars", [])
    voices_count = 0
    beats_count = 0
    rests_count = 0
    notes_count = 0
    for bar in bars:
        voices = extract_voices(bar)
        for blist in voices.values():
            if not blist:
                continue
            voices_count += 1
            for beat in blist:
                beats_count += 1
                if beat.get("rest") or not beat.get("notes"):
                    rests_count += 1
                notes_count += len(beat.get("notes", []))
    return {
        "bars": len(bars),
        "voices": voices_count,
        "beats": beats_count,
        "rests": rests_count,
        "notes": notes_count,
    }


def _norm_key(val: Any) -> tuple[int, str] | None:
    if not isinstance(val, dict) or "accidentals" not in val:
        return None
    return int(val["accidentals"]), str(val.get("mode", "Major") or "Major")


def _norm_tempo(val: Any) -> tuple[float, str] | None:
    if val is None:
        return None
    if isinstance(val, dict):
        bpm = val.get("bpm")
        if bpm is None:
            return None
        return float(bpm), str(val.get("unit", "quarter") or "quarter").lower()
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val), "quarter"
    return None


def _norm_triplet(val: Any) -> str | None:
    if val is None:
        return None
    return normalize_triplet_feel(val)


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
    """Merge ordered chunk JSON files into a single validated score dictionary.

    Enforces cross-chunk state continuity:
    - Bar-level properties are the single source of truth for mid-song changes.
    - For chunks[i > 0], explicitly declared top-level ``time_signature``, ``key``,
      ``tempo``, or ``triplet_feel`` that conflicts with the effective state at the end
      of the previous chunk raises ``ValueError`` unless ``bars[0]`` explicitly overrides it.
    - Explicitly declared ``default_dynamic`` changes on chunks[i > 0] are injected into
      beat 0 of each active voice of the chunk's first bar (when beat 0 has no explicit dynamic).
    """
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

    # Effective state tracking across chunks
    cur_ts = str(assembled.get("time_signature", "4/4")).strip()
    cur_key = _norm_key(assembled.get("key", {"accidentals": 0, "mode": "Major"}))
    cur_tempo = _norm_tempo(assembled.get("tempo", 120))
    cur_triplet = _norm_triplet(assembled.get("triplet_feel", "None"))
    cur_dyn = str(assembled.get("default_dynamic", "MF")).upper()

    merged_bars: list[dict[str, Any]] = []
    for ch_idx, ch in enumerate(chunks):
        ch_bars = ch.get("bars", [])
        if not isinstance(ch_bars, list) or not ch_bars:
            raise ValueError(f"Chunk {chunk_paths[ch_idx]} has no bars.")

        first_bar_raw = ch_bars[0] if isinstance(ch_bars[0], dict) else {}
        if ch_idx > 0:
            # Validate explicit top-level headers against running state
            if ch.get("time_signature") is not None and first_bar_raw.get("time_signature") is None:
                ch_ts = str(ch["time_signature"]).strip()
                if ch_ts != cur_ts:
                    raise ValueError(
                        f"Chunk {chunk_paths[ch_idx]} declares top-level time_signature={ch_ts!r}, "
                        f"conflicting with running state {cur_ts!r} without overriding bars[0].time_signature."
                    )
            if ch.get("key") is not None and first_bar_raw.get("key") is None:
                ch_key = _norm_key(ch["key"])
                if ch_key is not None and ch_key != cur_key:
                    raise ValueError(
                        f"Chunk {chunk_paths[ch_idx]} declares top-level key={ch['key']!r}, "
                        f"conflicting with running state {cur_key!r} without overriding bars[0].key."
                    )
            if ch.get("tempo") is not None and first_bar_raw.get("tempo") is None:
                ch_tempo = _norm_tempo(ch["tempo"])
                if ch_tempo is not None and ch_tempo != cur_tempo:
                    raise ValueError(
                        f"Chunk {chunk_paths[ch_idx]} declares top-level tempo={ch['tempo']!r}, "
                        f"conflicting with running state {cur_tempo!r} without overriding bars[0].tempo."
                    )
            if ch.get("triplet_feel") is not None and first_bar_raw.get("triplet_feel") is None:
                ch_trip = _norm_triplet(ch["triplet_feel"])
                if ch_trip is not None and ch_trip != cur_triplet:
                    raise ValueError(
                        f"Chunk {chunk_paths[ch_idx]} declares top-level triplet_feel={ch['triplet_feel']!r}, "
                        f"conflicting with running state {cur_triplet!r} without overriding bars[0].triplet_feel."
                    )

        inject_dyn: str | None = None
        if ch_idx > 0 and ch.get("default_dynamic") is not None:
            ch_dyn = str(ch["default_dynamic"]).upper()
            if ch_dyn != cur_dyn:
                inject_dyn = ch_dyn

        for b_local_idx, b in enumerate(ch_bars):
            expected_num = len(merged_bars) + 1
            b_copy = copy.deepcopy(b)
            orig_num = b_copy.get("number")
            if orig_num is not None and int(orig_num) != expected_num:
                raise ValueError(
                    f"Bar numbering discontinuity in {chunk_paths[ch_idx]}: "
                    f"expected bar {expected_num}, found number={orig_num}."
                )
            b_copy["number"] = expected_num

            if b_local_idx == 0 and inject_dyn is not None:
                voices = extract_voices(b_copy)
                for blist in voices.values():
                    if isinstance(blist, list) and blist and isinstance(blist[0], dict):
                        if blist[0].get("dynamic") is None:
                            blist[0]["dynamic"] = inject_dyn
                cur_dyn = inject_dyn

            # Update running states from bar-level changes
            if b_copy.get("time_signature") is not None:
                cur_ts = str(b_copy["time_signature"]).strip()
            if b_copy.get("key") is not None:
                nk = _norm_key(b_copy["key"])
                if nk is not None:
                    cur_key = nk
            if b_copy.get("tempo") is not None:
                nt = _norm_tempo(b_copy["tempo"])
                if nt is not None:
                    cur_tempo = nt
            if b_copy.get("triplet_feel") is not None:
                cur_triplet = _norm_triplet(b_copy["triplet_feel"])
            # Track effective dynamic from voice 0 beats
            voices = extract_voices(b_copy)
            for bt in voices.get(0, []):
                if isinstance(bt, dict) and bt.get("dynamic") is not None:
                    cur_dyn = str(bt["dynamic"]).upper()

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
