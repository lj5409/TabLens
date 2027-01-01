# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Guitar Pro 8 (.gp) JSON-to-GPIF compiler and music-theory validator."""

from .compiler import compile_file, compile_gpif, compile_score
from .music_theory import (
    TUNING_PRESETS,
    beat_duration_fraction,
    gpif_string_to_guitar,
    guitar_string_to_gpif,
    parse_pitch_to_midi,
    resolve_tuning,
    transpose_key_signature,
)
from .score_analysis import (
    check_analysis_score_parity,
    compute_bar_canonical_hash,
    compute_voice_duration_sums,
    extract_bar_attack_and_rest_profile,
    extract_voices,
    find_cross_voice_unisons,
    iter_bar_voice_events,
)
from .validator import ValidationError, ValidationIssue, ValidationReport, validate_score

__all__ = [
    "TUNING_PRESETS",
    "ValidationError",
    "ValidationIssue",
    "ValidationReport",
    "beat_duration_fraction",
    "check_analysis_score_parity",
    "compile_file",
    "compile_gpif",
    "compile_score",
    "compute_bar_canonical_hash",
    "compute_voice_duration_sums",
    "extract_bar_attack_and_rest_profile",
    "extract_voices",
    "find_cross_voice_unisons",
    "gpif_string_to_guitar",
    "guitar_string_to_gpif",
    "iter_bar_voice_events",
    "parse_pitch_to_midi",
    "resolve_tuning",
    "transpose_key_signature",
    "validate_score",
]
