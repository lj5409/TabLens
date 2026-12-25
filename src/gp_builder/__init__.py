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
from .validator import ValidationError, ValidationIssue, ValidationReport, validate_score

__all__ = [
    "TUNING_PRESETS",
    "ValidationError",
    "ValidationIssue",
    "ValidationReport",
    "beat_duration_fraction",
    "compile_file",
    "compile_gpif",
    "compile_score",
    "gpif_string_to_guitar",
    "guitar_string_to_gpif",
    "parse_pitch_to_midi",
    "resolve_tuning",
    "transpose_key_signature",
    "validate_score",
]
