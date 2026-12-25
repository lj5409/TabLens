# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Deterministic CV TAB-string geometry detector, color-coded guided image generator,
1-bar zoomed alignment cropper, and per-measure per-string ink/cluster/onset auditor
for fingerstyle guitar scores.

CLI usage:
  python -m src.pdf_tools.tab_string_guard guide --systems-dir <dir> --out-dir <dir> [--analysis <analysis.json>]
  python -m src.pdf_tools.tab_string_guard bars-guide --systems-dir <dir> --out-dir <dir> [--analysis <analysis.json>] [--bars 1,5,10-15] [--zoom 1.5]
  python -m src.pdf_tools.tab_string_guard audit --systems-dir <dir> --score-json <score_full.json> --analysis <analysis.json> --out-json <report.json>
  python -m src.pdf_tools.tab_string_guard audit-album --album-dir work/Crayons --out-json work/Crayons/tab_string_audit_report.json --out-md work/Crayons/tab_string_audit_report.md
"""

from __future__ import annotations

import argparse
from collections import deque
from fractions import Fraction
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from src.gp_builder.music_theory import beat_duration_fraction, parse_time_signature
from src.gp_builder.validator import _extract_voices

# High-distinction 6-string color palette (string 1 = top ... string 6 = bottom)
STRING_COLORS_HEX: dict[int, str] = {
    1: "#E53935",  # Red
    2: "#FB8C00",  # Orange
    3: "#2E7D32",  # Green
    4: "#00838F",  # Cyan/Teal
    5: "#1E88E5",  # Blue
    6: "#8E24AA",  # Purple
}

STRING_COLORS_RGB: dict[int, tuple[int, int, int]] = {
    s: (int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16))
    for s, h in STRING_COLORS_HEX.items()
}

# Known Crayons model attribution (fallback if tabber is absent)
MODEL_LABELS: dict[str, str] = {
    "Gemini Neon": "Gemini Neon",
    "Gemini Helium": "Gemini Helium",
}


@dataclass
class BarlineSpan:
    """Horizontal span of a detected vertical barline (single, double, or repeat)."""

    x_left: int
    x_right: int
    x_center: float
    min_gap_cov: float
    mean_gap_cov: float
    upper_cov: float
    treble_cov: float = 0.0


@dataclass
class MeasureSpan:
    """Pixel span of one measure within a system."""

    local_index: int  # 0-based within system
    bar_number: int | None
    x_start: int  # inner left bound (after left barline)
    x_end: int  # inner right bound (before right barline)
    tab_clef_end_x: int | None = None


@dataclass
class TabGeometry:
    """Exact linear geometry of the 6-line TAB staff and its measures in a system PNG."""

    image_path: str
    width: int
    height: int
    x_left: int
    x_right: int
    slope: float  # dy / dx (negative = slopes upward left-to-right)
    skew_deg: float
    intercepts: list[float]  # a_s for s=1..6 such that y_s(x) = a_s + slope * x
    ys_left: list[float]
    ys_mid: list[float]
    ys_right: list[float]
    dy: float
    spacing_std: float
    barlines: list[BarlineSpan]
    measures: list[MeasureSpan]
    expected_bar_count: int | None = None
    barline_count_match: bool = True
    warnings: list[str] = field(default_factory=list)

    def y_at(self, string_idx_1based: int, x: float) -> float:
        return self.intercepts[string_idx_1based - 1] + self.slope * x


@dataclass
class DigitBlob:
    """A single detected TAB digit/symbol ink cluster on one string."""

    string: int
    x0: int
    x1: int
    top_px: int
    bot_px: int
    v_extent: int
    v_center_offset: float
    confidence: str  # "strong" | "weak"
    x_center: float = 0.0
    x_norm: float = 0.0

    def __post_init__(self) -> None:
        if self.x_center == 0.0 and (self.x0 != 0 or self.x1 != 0):
            self.x_center = 0.5 * (self.x0 + self.x1)


# ---------------------------------------------------------------------------
# Low-level fast numpy morphology helpers
# ---------------------------------------------------------------------------


def _find_runs_1d(mask: np.ndarray) -> list[tuple[int, int]]:
    if mask.size == 0 or not np.any(mask):
        return []
    padded = np.concatenate(([False], mask, [False]))
    diffs = np.diff(padded.astype(np.int8))
    starts = np.where(diffs == 1)[0]
    ends = np.where(diffs == -1)[0] - 1
    return [(int(s), int(e)) for s, e in zip(starts, ends)]


def _bridge_runs_1d(runs: list[tuple[int, int]], max_gap: int) -> list[tuple[int, int]]:
    if not runs:
        return []
    merged: list[tuple[int, int]] = [runs[0]]
    for s, e in runs[1:]:
        ps, pe = merged[-1]
        if s - pe - 1 <= max_gap:
            merged[-1] = (ps, e)
        else:
            merged.append((s, e))
    return merged


def _longest_bridged_run(row_ink: np.ndarray, max_gap: int) -> tuple[int, int, int]:
    xs = np.where(row_ink)[0]
    if xs.size == 0:
        return 0, 0, 0
    gaps = np.diff(xs)
    breaks = np.where(gaps > max_gap)[0]
    starts = np.concatenate(([0], breaks + 1))
    ends = np.concatenate((breaks, [xs.size - 1]))
    best_len = 0
    best_x0 = 0
    best_x1 = 0
    for s_idx, e_idx in zip(starts, ends):
        x0 = int(xs[s_idx])
        x1 = int(xs[e_idx])
        span = x1 - x0 + 1
        if span > best_len:
            best_len = span
            best_x0 = x0
            best_x1 = x1
    return best_len, best_x0, best_x1


def _keep_horizontal_runs(ink: np.ndarray, min_run_len: int) -> np.ndarray:
    """Keep only horizontal ink pixels belonging to contiguous runs >= min_run_len."""
    if min_run_len <= 1:
        return ink
    h, w = ink.shape
    if w < min_run_len:
        return np.zeros_like(ink)
    cs = np.zeros((h, w + 1), dtype=np.int32)
    np.cumsum(ink, axis=1, out=cs[:, 1:])
    window_sum = cs[:, min_run_len:] - cs[:, :-min_run_len]
    eroded = window_sum == min_run_len
    pad = np.zeros((h, w + min_run_len), dtype=np.int32)
    pad[:, min_run_len : min_run_len + eroded.shape[1]] = eroded
    cs2 = np.zeros((h, w + min_run_len + 1), dtype=np.int32)
    np.cumsum(pad, axis=1, out=cs2[:, 1:])
    dilated = (cs2[:, min_run_len + 1 : min_run_len + 1 + w] - cs2[:, 1 : 1 + w]) > 0
    return dilated & ink


def _shear_ink(ink: np.ndarray, slope: float) -> np.ndarray:
    """Apply fast vertical shear y' = y - round(slope * (x - w/2)) to deskew horizontal lines."""
    if abs(slope) < 1e-6:
        return ink
    h, w = ink.shape
    xs = np.arange(w, dtype=np.float32) - (w / 2.0)
    shifts = np.rint(slope * xs).astype(np.int32)
    ys = np.arange(h, dtype=np.int32)[:, None]
    src_y = ys + shifts[None, :]
    valid = (src_y >= 0) & (src_y < h)
    src_y_clipped = np.clip(src_y, 0, h - 1)
    return np.where(valid, ink[src_y_clipped, np.arange(w)[None, :]], False)


def _estimate_system_skew(ink: np.ndarray) -> float:
    """Estimate small scan skew slope (dy/dx) in [-2.2 deg, +2.2 deg] on a system crop."""
    # Downsample y by 2 and x by 4 for speed while preserving sharp horizontal staff lines
    sub = ink[::2, ::4]
    h, w = sub.shape
    if h < 80 or w < 80:
        return 0.0

    # slope in sub coordinates = (4 / 2) * slope_orig = 2 * slope_orig
    def score_slope(slope_orig: float) -> float:
        sheared = _shear_ink(sub, slope_orig * 2.0)
        proj = sheared.sum(axis=1, dtype=np.float64)
        return float(np.sum(proj * proj * proj))

    best_deg = 0.0
    best_score = -1.0
    for deg_10 in range(-22, 23, 2):
        deg = deg_10 / 10.0
        sc = score_slope(float(np.tan(np.deg2rad(deg))))
        if sc > best_score:
            best_score = sc
            best_deg = deg

    fine_best_deg = best_deg
    fine_best_score = best_score
    for step in range(-6, 7):
        deg = best_deg + step * 0.03
        sc = score_slope(float(np.tan(np.deg2rad(deg))))
        if sc > fine_best_score:
            fine_best_score = sc
            fine_best_deg = deg

    return float(np.tan(np.deg2rad(fine_best_deg)))


# ---------------------------------------------------------------------------
# 1. Exact 6-line TAB Geometry & Barline Detector
# ---------------------------------------------------------------------------


def _detect_tab_lines_coarse(
    gray: np.ndarray,
) -> tuple[list[float], int, int, float, list[str]]:
    """Detect approximate 6 TAB line y-centers (at x=w/2), [x_left, x_right], and initial slope."""
    h, w = gray.shape
    warnings: list[str] = []
    ink = gray < 192

    # Estimate skew primarily on lower 65% of the system (treble + TAB area, avoiding tall headers)
    slope = _estimate_system_skew(ink[int(h * 0.25) :, :])
    sheared = _shear_ink(ink, slope)

    min_horiz_seg = max(12, int(round(w * 0.008)))
    horiz = _keep_horizontal_runs(sheared, min_run_len=min_horiz_seg)

    row_counts = horiz.sum(axis=1)
    # Short 1-bar final systems can occupy ~22-28% of crop width if a margin speck widened the crop
    min_ink_px = max(80, int(round(w * 0.08)))
    raw_runs = _find_runs_1d(row_counts >= min_ink_px)

    max_line_thick = max(10, int(round(h * 0.018)))
    bridge_gap = max(55, int(round(w * 0.055)))
    min_span = max(200, int(round(w * 0.14)))

    line_cands: list[tuple[float, int, int]] = []  # (y_center, x0, x1)
    for y0, y1 in raw_runs:
        if (y1 - y0 + 1) > max_line_thick:
            continue
        band_ink = np.any(horiz[y0 : y1 + 1, :], axis=0)
        span, lx0, lx1 = _longest_bridged_run(band_ink, max_gap=bridge_gap)
        if span < min_span:
            continue
        density = float(band_ink[lx0 : lx1 + 1].mean())
        if density < 0.28:
            continue
        # Ink-weighted centroid inside the band
        weights = row_counts[y0 : y1 + 1].astype(np.float64)
        ys_idx = np.arange(y0, y1 + 1, dtype=np.float64)
        yc = float(np.sum(ys_idx * weights) / np.sum(weights))
        line_cands.append((yc, lx0, lx1))

    # Group consecutive lines into candidate staves by uniform vertical spacing
    groups: list[list[tuple[float, int, int]]] = []
    i = 0
    n = len(line_cands)
    while i < n:
        grp = [line_cands[i]]
        j = i + 1
        ref_sp: float | None = None
        while j < n:
            dy = line_cands[j][0] - grp[-1][0]
            if dy < 7.0:
                j += 1
                continue
            # Require similar horizontal span/alignment so a short ledger/beam line never joins a staff
            p_x0, p_x1 = grp[-1][1], grp[-1][2]
            c_x0, c_x1 = line_cands[j][1], line_cands[j][2]
            p_span = max(1, p_x1 - p_x0)
            c_span = max(1, c_x1 - c_x0)
            overlap = min(p_x1, c_x1) - max(p_x0, c_x0)
            if overlap < 0.65 * max(p_span, c_span):
                break

            if ref_sp is None:
                if dy > 52.0:
                    break
                ref_sp = dy
                grp.append(line_cands[j])
                j += 1
            else:
                tol = max(3.5, ref_sp * 0.20)
                if abs(dy - ref_sp) <= tol:
                    grp.append(line_cands[j])
                    diffs = [
                        grp[k + 1][0] - grp[k][0]
                        for k in range(len(grp) - 1)
                        if abs((grp[k + 1][0] - grp[k][0]) - ref_sp) <= tol
                    ]
                    if diffs:
                        ref_sp = float(np.median(diffs))
                    j += 1
                elif abs(dy - 2.0 * ref_sp) <= tol * 1.4 and len(grp) >= 2:
                    # Single occluded line inside staff
                    grp.append(line_cands[j])
                    j += 1
                else:
                    break
        if len(grp) >= 4:
            groups.append(grp)
            i = j
        else:
            i += 1

    # Select the 6-line TAB staff (always below the 5-line treble staff in the lower half!)
    best_grp: list[tuple[float, int, int]] | None = None
    best_score = -1e9
    for grp in groups:
        ys = [g[0] for g in grp]
        diffs = np.diff(ys)
        sp = float(np.median(diffs))
        est_count = int(round((ys[-1] - ys[0]) / sp)) + 1 if sp > 0 else len(grp)
        score = 0.0
        if est_count == 6:
            score += 120.0
        elif est_count == 5:
            score += 20.0
        if 14.0 <= sp <= 48.0:
            score += 40.0
        # Strongly prefer the lower half of the system image (below treble staff)
        if ys[0] >= 0.45 * h:
            score += 100.0
        score += (ys[0] / float(h)) * 80.0
        if score > best_score:
            best_score = score
            best_grp = grp

    if best_grp is None:
        raise ValueError(f"Could not detect 6-line TAB staff (found {len(groups)} staff groups)")

    # Reconstruct exact 6 line y-positions if 1 line was occluded
    ys = [g[0] for g in best_grp]
    raw_diffs = np.diff(ys)
    sp = float(np.median(raw_diffs))
    est_count = int(round((ys[-1] - ys[0]) / sp)) + 1

    if est_count == 6 and len(ys) == 6:
        six_ys = ys
    elif est_count == 6 and len(ys) < 6:
        # Interpolate missing internal line(s)
        six_ys = [ys[0] + k * ((ys[-1] - ys[0]) / 5.0) for k in range(6)]
        warnings.append(f"Interpolated missing TAB line(s) (detected {len(ys)}/6 coarse lines)")
    elif est_count == 5:
        # Check whether line 1 (above) or line 6 (below) was occluded
        cand_above = ys[0] - sp
        cand_below = ys[-1] + sp
        x0_med = int(np.median([g[1] for g in best_grp]))
        x1_med = int(np.median([g[2] for g in best_grp]))
        ink_above = (
            float(sheared[max(0, int(cand_above) - 2) : min(h, int(cand_above) + 3), x0_med:x1_med].mean())
            if cand_above > 5
            else 0.0
        )
        ink_below = (
            float(sheared[max(0, int(cand_below) - 2) : min(h, int(cand_below) + 3), x0_med:x1_med].mean())
            if cand_below < h - 5
            else 0.0
        )
        if ink_below >= ink_above:
            six_ys = ys + [cand_below]
        else:
            six_ys = [cand_above] + ys
        warnings.append("Reconstructed 6th TAB line from 5 coarse lines")
    else:
        # Fallback: take the bottom 6 lines spaced by sp
        if len(ys) > 6:
            six_ys = ys[-6:]
        else:
            six_ys = [ys[0] + k * sp for k in range(6)]
        warnings.append(f"Unusual coarse TAB line count (len={len(ys)}, est={est_count})")

    x_left = int(np.median([g[1] for g in best_grp]))
    x_right = int(np.median([g[2] for g in best_grp]))
    return six_ys, x_left, x_right, slope, warnings


def _refine_tab_lines_linear(
    gray: np.ndarray,
    coarse_ys_mid: list[float],
    x_left: int,
    x_right: int,
    coarse_slope: float,
) -> tuple[list[float], float, int, int]:
    """Fit exact parallel linear equations y_s(x) = a_s + slope * x directly on un-sheared image."""
    h, w = gray.shape
    ink = gray < 192
    # Keep horizontal runs >= 18px on un-sheared image (still works for small skew <= 2 deg!)
    # Even better: for skew up to ~1.5 deg, a 1px vertical drift happens over ~38px horizontally,
    # so horizontal run >= 14px cleanly survives on un-sheared lines while erasing digits/verticals!
    horiz = _keep_horizontal_runs(ink, min_run_len=14)

    # Sample K=10 horizontal slices across the interior of [x_left, x_right]
    pad = max(25, int(round((x_right - x_left) * 0.03)))
    sx0 = min(x_right - 40, x_left + pad)
    sx1 = max(sx0 + 40, x_right - pad)
    k_slices = 10
    edges = np.linspace(sx0, sx1, k_slices + 1, dtype=int)

    per_line_pts: list[list[tuple[float, float]]] = [[] for _ in range(6)]
    for s in range(6):
        y_mid_est = coarse_ys_mid[s]
        for k in range(k_slices):
            xa, xb = int(edges[k]), int(edges[k + 1])
            if xb - xa < 12:
                continue
            xc = 0.5 * (xa + xb)
            y_pred = y_mid_est + coarse_slope * (xc - w / 2.0)
            y_lo = max(0, int(round(y_pred)) - 6)
            y_hi = min(h, int(round(y_pred)) + 7)
            patch_h = horiz[y_lo:y_hi, xa:xb]
            row_counts = patch_h.sum(axis=1)
            if row_counts.max() < max(8, int((xb - xa) * 0.18)):
                continue
            peak_rel = int(np.argmax(row_counts))
            # Refine centroid within +-2 rows around peak using grayscale darkness
            r0 = max(0, peak_rel - 2)
            r1 = min(y_hi - y_lo, peak_rel + 3)
            # Only use columns where horiz line is actually present (ignore digits/gaps)
            valid_cols = np.any(patch_h[r0:r1, :], axis=0)
            if valid_cols.sum() < 6:
                continue
            sub_gray = gray[y_lo + r0 : y_lo + r1, xa:xb][:, valid_cols]
            darkness = np.clip(220.0 - sub_gray.astype(np.float64), 0.0, 220.0)
            row_w = darkness.sum(axis=1)
            if row_w.sum() <= 0:
                continue
            ys_local = np.arange(y_lo + r0, y_lo + r1, dtype=np.float64)
            y_cent = float(np.sum(ys_local * row_w) / np.sum(row_w))
            per_line_pts[s].append((xc, y_cent))

    # Theil-Sen median slope across all 6 lines (robust to any single occluded slice)
    all_slopes: list[float] = []
    for s in range(6):
        pts = per_line_pts[s]
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                dx = pts[j][0] - pts[i][0]
                if dx >= (x_right - x_left) * 0.20:
                    all_slopes.append((pts[j][1] - pts[i][1]) / dx)

    refined_slope = float(np.median(all_slopes)) if all_slopes else coarse_slope

    intercepts: list[float] = []
    for s in range(6):
        pts = per_line_pts[s]
        if pts:
            a_vals = [yc - refined_slope * xc for xc, yc in pts]
            intercepts.append(float(np.median(a_vals)))
        else:
            intercepts.append(coarse_ys_mid[s] - refined_slope * (w / 2.0))

    # Refine exact x_left and x_right where >= 4 of 6 TAB lines carry dark ink
    # Search in [max(0, x_left - 40), min(w-1, x_right + 40)]
    search_l = max(0, x_left - 45)
    search_r = min(w - 1, x_right + 45)
    xs = np.arange(search_l, search_r + 1)
    active_lines = np.zeros(xs.size, dtype=np.int32)
    for s in range(6):
        ys_s = np.rint(intercepts[s] + refined_slope * xs).astype(np.int32)
        ys_s = np.clip(ys_s, 2, h - 3)
        # Check +-2px around y_s(x)
        has_line = (
            (gray[ys_s - 2, xs] < 192)
            | (gray[ys_s - 1, xs] < 192)
            | (gray[ys_s, xs] < 192)
            | (gray[ys_s + 1, xs] < 192)
            | (gray[ys_s + 2, xs] < 192)
        )
        active_lines += has_line.astype(np.int32)

    # Smooth over 7px window to ignore brief digit white-halos and exclude isolated left bracket `[`
    # Left bracket `[` is ~4-8px wide followed by a ~12-25px white gap before the TAB lines start!
    staff_cols = active_lines >= 4
    # Bridge digit halos (<= 30px) but NOT the left-bracket gap if bracket only hits 6 rows?
    # Wait: the left bracket `[` is a vertical line spanning from treble to TAB, so it ALSO hits all 6 lines!
    # Distinguish left bracket from actual horizontal TAB lines: TAB lines continue horizontally >= 40px!
    runs = _find_runs_1d(staff_cols)
    # Keep runs of length >= 20px (bracket is only ~5-10px wide!)
    long_runs = [r for r in runs if (r[1] - r[0] + 1) >= 20]
    if long_runs:
        ref_x_left = int(xs[long_runs[0][0]])
        ref_x_right = int(xs[long_runs[-1][1]])
    else:
        ref_x_left, ref_x_right = x_left, x_right

    return intercepts, refined_slope, ref_x_left, ref_x_right


def _detect_treble_staff_bounds(
    gray: np.ndarray,
    intercepts: list[float],
    slope: float,
    x_left: int,
    x_right: int,
    dy: float,
) -> tuple[float, float, float] | None:
    """Detect the 5-line treble staff above the 6-line TAB staff for grand-staff barline validation.

    Returns ``(top_intercept, bot_intercept, treble_dy)`` such that
    ``y_top(x) = top_intercept + slope * x`` and ``y_bot(x) = bot_intercept + slope * x``,
    or ``None`` if no treble staff exists (e.g. TAB-only crop).
    """
    h, w = gray.shape
    x_mid = 0.5 * (x_left + x_right)
    tab_top_mid = intercepts[0] + slope * x_mid
    upper_limit = int(round(tab_top_mid - 0.9 * dy))
    if upper_limit < int(round(2.5 * dy)):
        return None

    upper_gray = gray[:upper_limit, :]
    ink = upper_gray < 192
    sheared = _shear_ink(ink, slope)
    min_horiz_seg = max(12, int(round(w * 0.008)))
    horiz = _keep_horizontal_runs(sheared, min_run_len=min_horiz_seg)

    staff_w = max(1, x_right - x_left)
    row_counts = horiz[:, max(0, x_left - 10) : min(w, x_right + 10)].sum(axis=1)
    min_ink_px = max(60, int(round(staff_w * 0.18)))
    raw_runs = _find_runs_1d(row_counts >= min_ink_px)

    max_thick = max(8, int(round(dy * 0.35)))
    bridge_gap = max(45, int(round(staff_w * 0.06)))
    min_span = max(120, int(round(staff_w * 0.45)))

    cands: list[float] = []
    for y0, y1 in raw_runs:
        if (y1 - y0 + 1) > max_thick:
            continue
        band = np.any(horiz[y0 : y1 + 1, max(0, x_left - 10) : min(w, x_right + 10)], axis=0)
        span, lx0, lx1 = _longest_bridged_run(band, max_gap=bridge_gap)
        if span < min_span:
            continue
        if float(band[lx0 : lx1 + 1].mean()) < 0.25:
            continue
        wts = row_counts[y0 : y1 + 1].astype(np.float64)
        ys_idx = np.arange(y0, y1 + 1, dtype=np.float64)
        cands.append(float(np.sum(ys_idx * wts) / np.sum(wts)))

    if len(cands) < 4:
        return None

    # Find best 5-line group with uniform spacing ~ 0.35*dy .. 0.95*dy
    min_tsp = max(4.0, 0.32 * dy)
    max_tsp = max(14.0, 0.98 * dy)
    best_grp: list[float] | None = None
    best_score = -1e9
    n = len(cands)
    i = 0
    while i < n:
        grp = [cands[i]]
        j = i + 1
        ref_sp: float | None = None
        while j < n:
            d = cands[j] - grp[-1]
            if d < min_tsp:
                j += 1
                continue
            if ref_sp is None:
                if d > max_tsp:
                    break
                ref_sp = d
                grp.append(cands[j])
                j += 1
            else:
                tol = max(2.5, ref_sp * 0.22)
                if abs(d - ref_sp) <= tol:
                    grp.append(cands[j])
                    j += 1
                else:
                    break
        if len(grp) >= 5:
            # Take the 5 consecutive lines with tightest spacing variance
            sub_best = grp[:5]
            sub_var = float("inf")
            for st in range(len(grp) - 4):
                sl = grp[st : st + 5]
                v = float(np.var(np.diff(sl)))
                if v < sub_var:
                    sub_var = v
                    sub_best = sl
            sp = float(np.mean(np.diff(sub_best)))
            if min_tsp <= sp <= max_tsp:
                # Prefer the staff closest to the TAB staff (below headers) with tight spacing
                score = 100.0 - sub_var * 5.0 + (sub_best[-1] / float(max(1, upper_limit))) * 40.0
                if score > best_score:
                    best_score = score
                    best_grp = sub_best
            i = j
        else:
            i += 1

    if best_grp is None:
        return None

    # Convert sheared y at x=w/2 back to linear intercept a such that y(x) = a + slope * x
    t_dy = float(np.mean(np.diff(best_grp)))
    top_intercept = best_grp[0] - slope * (w / 2.0)
    bot_intercept = best_grp[-1] - slope * (w / 2.0)
    return (top_intercept, bot_intercept, t_dy)


def _detect_barlines(
    gray: np.ndarray,
    intercepts: list[float],
    slope: float,
    x_left: int,
    x_right: int,
    dy: float,
    expected_bar_count: int | None = None,
    treble_bounds: tuple[float, float, float] | None = None,
) -> tuple[list[BarlineSpan], bool, list[str]]:
    """Detect vertical barlines spanning all 5 inter-line gaps of the 6-line TAB staff.

    When a 5-line treble staff is present above the TAB staff, internal barline candidates
    are intersected with vertical stroke coverage across the treble 5-line staff so long
    TAB-only strum/brush arrows never trigger false barlines.
    """
    h, w = gray.shape
    warnings: list[str] = []

    search_l = max(2, x_left - 8)
    search_r = min(w - 3, x_right + 8)
    gap_pad = max(3, int(round(0.14 * dy)))

    # Vectorized per-column 5-gap vertical coverage (skew-aware!)
    xs_all = np.arange(search_l, search_r + 1, dtype=np.int32)
    n_cols = xs_all.size
    # 3px dilated horizontal dark mask so 1-2px vertical strokes aren't missed by subpixel skew
    dark_raw = gray < 192
    dark_3 = dark_raw.copy()
    dark_3[:, 1:] |= dark_raw[:, :-1]
    dark_3[:, :-1] |= dark_raw[:, 1:]

    y_mid_arr = 0.5 * (intercepts[0] + intercepts[5]) + slope * xs_all
    gap_covs_mat = np.zeros((5, n_cols), dtype=np.float32)

    for g in range(5):
        y_top_base = intercepts[g] + slope * xs_all
        gap_h = max(1, int(np.floor(dy)) - 2 * gap_pad)
        rel_offsets = np.arange(gap_pad, gap_pad + gap_h, dtype=np.int32)[:, None]  # (gap_h, 1)
        row_ys = np.clip(np.rint(y_top_base[None, :]).astype(np.int32) + rel_offsets, 0, h - 1)
        col_xs = np.clip(
            np.rint(xs_all[None, :] - slope * (row_ys - y_mid_arr[None, :])).astype(np.int32),
            0,
            w - 1,
        )
        gap_covs_mat[g] = dark_3[row_ys, col_xs].mean(axis=0)

    # Inter-staff upward continuity check (y1 - 36 .. y1 - 8)
    u_offsets = np.arange(-36, -7, dtype=np.int32)[:, None]
    u_ys = np.clip(np.rint(intercepts[0] + slope * xs_all)[None, :].astype(np.int32) + u_offsets, 0, h - 1)
    u_xs = np.clip(
        np.rint(xs_all[None, :] - slope * (u_ys - y_mid_arr[None, :])).astype(np.int32),
        0,
        w - 1,
    )
    upper_cov_arr = dark_3[u_ys, u_xs].mean(axis=0)

    # Treble 5-line staff vertical intersection (rejects TAB-only strum/brush arrows!)
    treble_cov_arr = np.ones(n_cols, dtype=np.float32)
    treble_min_gap_arr = np.ones(n_cols, dtype=np.float32)
    has_treble = treble_bounds is not None
    if treble_bounds is not None:
        t_top_a, t_bot_a, t_dy = treble_bounds
        # 5px horizontal dilation tolerates minor scan curvature between treble and TAB staves
        dark_5 = dark_3.copy()
        dark_5[:, 1:] |= dark_3[:, :-1]
        dark_5[:, :-1] |= dark_3[:, 1:]
        t_gap_pad = max(2, int(round(0.14 * t_dy)))
        t_gap_h = max(1, int(np.floor(t_dy)) - 2 * t_gap_pad)
        t_gaps_mat = np.zeros((4, n_cols), dtype=np.float32)
        for tg in range(4):
            tg_top = t_top_a + tg * t_dy + slope * xs_all
            t_offs = np.arange(t_gap_pad, t_gap_pad + t_gap_h, dtype=np.int32)[:, None]
            t_ys = np.clip(np.rint(tg_top[None, :]).astype(np.int32) + t_offs, 0, h - 1)
            t_xs = np.clip(
                np.rint(xs_all[None, :] - slope * (t_ys - y_mid_arr[None, :])).astype(np.int32),
                0,
                w - 1,
            )
            t_gaps_mat[tg] = dark_5[t_ys, t_xs].mean(axis=0)
        treble_cov_arr = t_gaps_mat.mean(axis=0)
        treble_min_gap_arr = t_gaps_mat.min(axis=0)

    min_cov_arr = gap_covs_mat.min(axis=0)
    mean_cov_arr = gap_covs_mat.mean(axis=0)

    col_stats: dict[int, tuple[float, float, float, float, float]] = {
        int(xs_all[i]): (
            float(min_cov_arr[i]),
            float(mean_cov_arr[i]),
            float(upper_cov_arr[i]),
            float(treble_cov_arr[i]),
            float(treble_min_gap_arr[i]),
        )
        for i in range(n_cols)
    }

    def build_clusters(
        min_g_thr: float,
        mean_g_thr: float,
        req_upper: float = 0.0,
        req_treble: float = 0.0,
        req_treble_min: float = 0.0,
    ) -> list[BarlineSpan]:
        cand_xs = [
            x
            for x in range(search_l, search_r + 1)
            if col_stats[x][0] >= min_g_thr
            and col_stats[x][1] >= mean_g_thr
            and col_stats[x][2] >= req_upper
            and col_stats[x][3] >= req_treble
            and col_stats[x][4] >= req_treble_min
        ]
        if not cand_xs:
            return []
        merge_dist = max(28, int(round(1.45 * dy)))
        groups: list[list[int]] = [[cand_xs[0]]]
        for x in cand_xs[1:]:
            if x - groups[-1][-1] <= merge_dist:
                groups[-1].append(x)
            else:
                groups.append([x])

        spans: list[BarlineSpan] = []
        for g in groups:
            bx0, bx1 = g[0], g[-1]
            best_min = max(col_stats[c][0] for c in g)
            best_mean = max(col_stats[c][1] for c in g)
            best_up = max(col_stats[c][2] for c in g)
            best_tr = max(col_stats[c][3] for c in g)
            spans.append(
                BarlineSpan(
                    x_left=bx0,
                    x_right=bx1,
                    x_center=0.5 * (bx0 + bx1),
                    min_gap_cov=round(best_min, 3),
                    mean_gap_cov=round(best_mean, 3),
                    upper_cov=round(best_up, 3),
                    treble_cov=round(best_tr, 3),
                )
            )
        return spans

    # When a treble staff is detected above TAB, intersect barlines across BOTH treble and TAB
    # staves so TAB-only vertical strum/brush arrows never create spurious barlines!
    if has_treble:
        clusters = build_clusters(
            min_g_thr=0.72,
            mean_g_thr=0.86,
            req_upper=0.0,
            req_treble=0.72,
            req_treble_min=0.45,
        )
    else:
        clusters = build_clusters(min_g_thr=0.72, mean_g_thr=0.86, req_upper=0.0)

    # Ensure outer boundaries exist at x_left and x_right
    edge_tol = max(25, int(round(1.3 * dy)))
    if not clusters or clusters[0].x_left > x_left + edge_tol:
        clusters.insert(0, BarlineSpan(x_left, x_left, float(x_left), 0.0, 0.0, 0.0, 0.0))
    if not clusters or clusters[-1].x_right < x_right - edge_tol:
        clusters.append(BarlineSpan(x_right, x_right, float(x_right), 0.0, 0.0, 0.0, 0.0))

    # Handle opening repeat barline `|:` placed right after the treble clef + key signature
    if len(clusters) >= 3:
        first_span_w = clusters[1].x_left - clusters[0].x_right
        staff_w = max(1, x_right - x_left)
        if 15 <= first_span_w <= int(round(0.16 * staff_w)):
            xa = clusters[0].x_right + 5
            xb = clusters[1].x_left - 5
            if xb > xa + 6:
                non_line_ink = 0
                xs_chk = np.arange(xa, xb + 1, dtype=np.int32)
                for g in range(5):
                    y_top = np.rint(intercepts[g] + slope * xs_chk).astype(np.int32) + gap_pad
                    gh = max(1, int(np.floor(dy)) - 2 * gap_pad)
                    offs = np.arange(0, gh, dtype=np.int32)[:, None]
                    ry = np.clip(y_top[None, :] + offs, 0, h - 1)
                    rx = np.broadcast_to(xs_chk[None, :], ry.shape)
                    non_line_ink += int((gray[ry, rx] < 185).sum())
                if non_line_ink < 35:
                    clusters = clusters[1:]
                    warnings.append("Trimmed empty clef/key-sig preamble before opening repeat barline")

    # Handle trailing cautionary time/key-signature stub after the final barline
    if len(clusters) >= 3 and clusters[-1].min_gap_cov == 0.0 and clusters[-2].min_gap_cov >= 0.72:
        last_span_w = clusters[-1].x_left - clusters[-2].x_right
        staff_w = max(1, x_right - x_left)
        if 10 <= last_span_w <= int(round(0.14 * staff_w)):
            xa = clusters[-2].x_right + 5
            xb = clusters[-1].x_left - 3
            non_line_ink = 0
            if xb > xa + 4:
                xs_chk = np.arange(xa, xb + 1, dtype=np.int32)
                for g in range(5):
                    y_top = np.rint(intercepts[g] + slope * xs_chk).astype(np.int32) + gap_pad
                    gh = max(1, int(np.floor(dy)) - 2 * gap_pad)
                    offs = np.arange(0, gh, dtype=np.int32)[:, None]
                    ry = np.clip(y_top[None, :] + offs, 0, h - 1)
                    rx = np.broadcast_to(xs_chk[None, :], ry.shape)
                    non_line_ink += int((gray[ry, rx] < 185).sum())
            if non_line_ink < 35:
                clusters = clusters[:-1]
                warnings.append("Trimmed empty trailing cautionary-meter/key-sig stub after final barline")

    # Filter out any spurious internal barline that doesn't connect upward into inter-staff gap
    # when we still have more barlines than expected (or when a brush arrow also hit a treble stem)
    if expected_bar_count is not None and (len(clusters) - 1) > expected_bar_count:
        filtered = [clusters[0]] + [c for c in clusters[1:-1] if c.upper_cov >= 0.55] + [clusters[-1]]
        if (len(filtered) - 1) == expected_bar_count:
            clusters = filtered
            warnings.append("Filtered non-spanning internal vertical artifact using inter-staff continuity")

    # If fewer barlines than expected, try slightly relaxed threshold requiring upper/treble continuity
    if expected_bar_count is not None and (len(clusters) - 1) < expected_bar_count:
        relaxed = build_clusters(
            min_g_thr=0.58,
            mean_g_thr=0.76,
            req_upper=0.55,
            req_treble=0.55 if has_treble else 0.0,
        )
        if not relaxed or relaxed[0].x_left > x_left + edge_tol:
            relaxed.insert(0, BarlineSpan(x_left, x_left, float(x_left), 0.0, 0.0, 0.0, 0.0))
        if not relaxed or relaxed[-1].x_right < x_right - edge_tol:
            relaxed.append(BarlineSpan(x_right, x_right, float(x_right), 0.0, 0.0, 0.0, 0.0))
        if (len(relaxed) - 1) == expected_bar_count:
            clusters = relaxed
            warnings.append("Used relaxed barline threshold (with treble/inter-staff continuity) to match bar_count")

    detected_bars = max(0, len(clusters) - 1)
    barline_match = True
    if expected_bar_count is not None and detected_bars != expected_bar_count:
        barline_match = False
        warnings.append(
            f"BARLINE_COUNT_MISMATCH: detected {detected_bars} bars vs analysis.json expected {expected_bar_count}"
        )

    return clusters, barline_match, warnings


def _detect_tab_clef_end_x(
    gray: np.ndarray,
    intercepts: list[float],
    slope: float,
    dy: float,
    mx0: int,
    mx1: int,
) -> int | None:
    """Detect the 'T A B' clef block near the left edge of measure 0, if present.

    Returns the rightmost x-coordinate of the clef block so digit detection skips it.
    """
    h, w = gray.shape
    # T A B clef sits right next to left barline within ~[mx0 + 4 .. mx0 + 3.8 * dy]
    x_scan_start = mx0 + max(4, int(round(0.20 * dy)))
    x_scan_end = min(mx1 - 10, mx0 + int(round(4.2 * dy)))
    if x_scan_end <= x_scan_start + 12:
        return None

    gap_pad = max(3, int(round(0.14 * dy)))
    # Measure non-staff-line ink across ALL 5 inter-line gaps for each column
    col_gap_hits = np.zeros(x_scan_end - x_scan_start, dtype=np.int32)
    col_ink_count = np.zeros(x_scan_end - x_scan_start, dtype=np.int32)

    for idx, x in enumerate(range(x_scan_start, x_scan_end)):
        ys = [intercepts[s] + slope * x for s in range(6)]
        hits = 0
        total_dark = 0
        for g in range(5):
            y_lo = int(np.ceil(ys[g])) + gap_pad
            y_hi = int(np.floor(ys[g + 1])) - gap_pad
            if y_hi < y_lo:
                continue
            dark = int((gray[y_lo : y_hi + 1, x] < 185).sum())
            total_dark += dark
            if dark >= 2:
                hits += 1
        col_gap_hits[idx] = hits
        col_ink_count[idx] = total_dark

    # T A B clef forms a tight cluster starting within 1.8*dy of mx0,
    # width ~0.8*dy..2.5*dy, where collectively >= 4 of the 5 inter-line gaps have heavy ink!
    runs = _bridge_runs_1d(_find_runs_1d(col_ink_count >= 2), max_gap=4)
    if not runs:
        return None

    first_s, first_e = runs[0]
    first_width = first_e - first_s + 1
    if first_s > int(round(1.8 * dy)):
        return None
    if not (int(round(0.55 * dy)) <= first_width <= int(round(2.8 * dy))):
        return None

    # Check how many of the 5 inter-line gaps are covered across [first_s, first_e]
    gaps_covered = 0
    for g in range(5):
        gap_dark = 0
        for x in range(x_scan_start + first_s, x_scan_start + first_e + 1):
            ys = [intercepts[s] + slope * x for s in range(6)]
            y_lo = int(np.ceil(ys[g])) + gap_pad
            y_hi = int(np.floor(ys[g + 1])) - gap_pad
            if y_hi >= y_lo:
                gap_dark += int((gray[y_lo : y_hi + 1, x] < 185).sum())
        if gap_dark >= max(10, int(round(0.45 * dy))):
            gaps_covered += 1

    # Also verify that the total height of non-line ink spans from near line 1 to near line 6
    if gaps_covered >= 4:
        return x_scan_start + first_e + max(4, int(round(0.25 * dy)))
    return None


def detect_tab_geometry(
    image_path: str | Path,
    expected_bar_count: int | None = None,
    bar_start: int | None = None,
) -> TabGeometry:
    """Detect exact 6-line TAB geometry and measure boundaries for one system PNG."""
    image_path = Path(image_path)
    with Image.open(image_path) as im:
        gray = np.asarray(im.convert("L"))
    h, w = gray.shape

    coarse_ys, coarse_xl, coarse_xr, coarse_slope, warnings = _detect_tab_lines_coarse(gray)
    intercepts, slope, x_left, x_right = _refine_tab_lines_linear(
        gray, coarse_ys, coarse_xl, coarse_xr, coarse_slope
    )

    x_mid = 0.5 * (x_left + x_right)
    ys_left = [round(a + slope * x_left, 2) for a in intercepts]
    ys_mid = [round(a + slope * x_mid, 2) for a in intercepts]
    ys_right = [round(a + slope * x_right, 2) for a in intercepts]

    diffs = np.diff(ys_mid)
    dy = float(np.median(diffs))
    spacing_std = float(np.std(diffs))
    if spacing_std >= 2.0:
        warnings.append(f"HIGH_SPACING_STD: spacing_std={spacing_std:.2f}px (dy={dy:.2f}px)")

    treble_bounds = _detect_treble_staff_bounds(gray, intercepts, slope, x_left, x_right, dy)
    barlines, barline_match, bl_warnings = _detect_barlines(
        gray,
        intercepts,
        slope,
        x_left,
        x_right,
        dy,
        expected_bar_count=expected_bar_count,
        treble_bounds=treble_bounds,
    )
    warnings.extend(bl_warnings)

    measures: list[MeasureSpan] = []
    # If barline detection disagreed with expected_bar_count, still partition using detected barlines
    # (and record barline_count_match=False so caller/report highlights it explicitly).
    for idx in range(len(barlines) - 1):
        mx0 = barlines[idx].x_right
        mx1 = barlines[idx + 1].x_left
        bnum = (bar_start + idx) if (bar_start is not None and barline_match) else None
        clef_end = (
            _detect_tab_clef_end_x(gray, intercepts, slope, dy, mx0, mx1) if idx == 0 else None
        )
        measures.append(
            MeasureSpan(
                local_index=idx,
                bar_number=bnum,
                x_start=mx0,
                x_end=mx1,
                tab_clef_end_x=clef_end,
            )
        )

    return TabGeometry(
        image_path=str(image_path),
        width=w,
        height=h,
        x_left=x_left,
        x_right=x_right,
        slope=round(slope, 6),
        skew_deg=round(float(np.rad2deg(np.arctan(slope))), 3),
        intercepts=[round(a, 3) for a in intercepts],
        ys_left=ys_left,
        ys_mid=ys_mid,
        ys_right=ys_right,
        dy=round(dy, 2),
        spacing_std=round(spacing_std, 3),
        barlines=barlines,
        measures=measures,
        expected_bar_count=expected_bar_count,
        barline_count_match=barline_match,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# 2. Color-Coded String-Guided Reading Image Generator
# ---------------------------------------------------------------------------


def _load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "C:/Windows/Fonts/arialbd.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/calibrib.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "C:/Windows/Fonts/arial.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _resolve_display_bar_offset(
    analysis_data: dict[str, Any] | None = None,
    sys_entry: dict[str, Any] | None = None,
) -> int:
    """Compute (printed_bar - json_bar) offset from analysis.json or systems_map entry.

    Returns -1 for anacrusis-as-bar-0 scores (so JSON bar 1 prints as 'm.0 (#1)').
    """
    if isinstance(sys_entry, dict):
        if sys_entry.get("printed_bar_start") is not None and sys_entry.get("bar_start") is not None:
            return int(sys_entry["printed_bar_start"]) - int(sys_entry["bar_start"])
    if isinstance(analysis_data, dict):
        if analysis_data.get("display_bar_start") is not None:
            return int(analysis_data["display_bar_start"]) - 1
        if analysis_data.get("anacrusis_is_bar_zero"):
            return -1
        ms = analysis_data.get("musical_setup")
        if isinstance(ms, dict):
            anac = ms.get("anacrusis")
            if isinstance(anac, dict) and anac.get("printed_bar") is not None and anac.get("json_bar") is not None:
                return int(anac["printed_bar"]) - int(anac["json_bar"])
    return 0


def _format_bar_badge(
    bar_number: int | None,
    local_index: int,
    display_bar_offset: int = 0,
) -> str:
    """Format a bar number badge, e.g. 'm.12' or 'm.0 (#1)' when display_bar_offset != 0."""
    if bar_number is None:
        return f"bar {local_index + 1}"
    if display_bar_offset != 0:
        printed = bar_number + display_bar_offset
        return f"m.{printed} (#{bar_number})"
    return f"m.{bar_number}"


def render_guided_system(
    image_path: str | Path,
    out_path: str | Path,
    geom: TabGeometry | None = None,
    expected_bar_count: int | None = None,
    bar_start: int | None = None,
    display_bar_offset: int = 0,
    top_pad: int | None = None,
) -> TabGeometry:
    """Generate a color-coded string-guided PNG with pixel-accurate overlays and padded header strip."""
    image_path = Path(image_path)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if geom is None:
        geom = detect_tab_geometry(
            image_path, expected_bar_count=expected_bar_count, bar_start=bar_start
        )

    base_rgb = Image.open(image_path).convert("RGB")
    base_arr = np.asarray(base_rgb, dtype=np.float32)
    gray = np.asarray(base_rgb.convert("L"))
    h, w = gray.shape
    dy = geom.dy

    # 1) Draw translucent color-coded ribbons along each TAB line while keeping black digits 100% crisp!
    ribbon_half = max(3, int(round(0.24 * dy)))
    core_half = 1

    xs = np.arange(max(0, geom.x_left), min(w, geom.x_right + 1), dtype=np.int32)
    ink_keep = np.clip((gray.astype(np.float32) - 85.0) / 110.0, 0.08, 1.0)

    out_arr = base_arr.copy()
    for s in range(1, 7):
        color = np.array(STRING_COLORS_RGB[s], dtype=np.float32)
        y_line = geom.intercepts[s - 1] + geom.slope * xs
        y_center = np.rint(y_line).astype(np.int32)

        for dy_off in range(-ribbon_half, ribbon_half + 1):
            ys_row = y_center + dy_off
            valid = (ys_row >= 0) & (ys_row < h)
            vx = xs[valid]
            vy = ys_row[valid]
            base_alpha = 0.34 if abs(dy_off) <= core_half else 0.17
            alpha = (base_alpha * ink_keep[vy, vx])[:, None]
            out_arr[vy, vx, :] = out_arr[vy, vx, :] * (1.0 - alpha) + color[None, :] * alpha

    # Add dedicated top white header strip (never covers CV/tempo/expression text!)
    # and ensure enough left/right margin for 1..6 badges outside guitar-TAB emblems.
    hdr_pad = max(38, int(round(1.30 * dy))) if top_pad is None else max(0, int(top_pad))
    badge_r = max(8, int(round(dy * 0.42)))
    needed_left = max(64, int(round(2.7 * dy)))
    needed_right = max(44, int(round(1.9 * dy)))
    left_pad = max(0, needed_left - geom.x_left)
    right_pad = max(0, needed_right - (w - 1 - geom.x_right))

    new_w = w + left_pad + right_pad
    new_h = h + hdr_pad
    padded_canvas = Image.new("RGB", (new_w, new_h), (255, 255, 255))
    tinted_img = Image.fromarray(np.clip(out_arr, 0, 255).astype(np.uint8), mode="RGB")
    padded_canvas.paste(tinted_img, (left_pad, hdr_pad))
    canvas = padded_canvas.convert("RGBA")
    overlay = Image.new("RGBA", (new_w, new_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Subtle separator line under top header strip
    if hdr_pad >= 24:
        draw.line([(0, hdr_pad - 1), (new_w, hdr_pad - 1)], fill=(226, 232, 240, 220), width=1)

    # 2) Crisp color-coded string labels (1..6) on BOTH left and right margins
    margin_font_size = max(13, int(round(dy * 0.78)))
    margin_font = _load_font(margin_font_size, bold=True)

    staff_l_x = geom.x_left + left_pad
    staff_r_x = geom.x_right + left_pad
    left_label_x = max(badge_r + 6, staff_l_x - max(54, int(round(2.5 * dy))))
    right_label_x = min(new_w - badge_r - 6, staff_r_x + max(26, int(round(1.20 * dy))))

    for s in range(1, 7):
        rgb = STRING_COLORS_RGB[s]
        label = str(s)
        yl = int(round(geom.y_at(s, geom.x_left))) + hdr_pad
        yr = int(round(geom.y_at(s, geom.x_right))) + hdr_pad

        draw.line(
            [(left_label_x + badge_r + 2, yl), (max(left_label_x + badge_r + 6, staff_l_x - 24), yl)],
            fill=(*rgb, 150),
            width=2,
        )
        draw.line(
            [(staff_r_x + 3, yr), (right_label_x - badge_r - 2, yr)],
            fill=(*rgb, 150),
            width=2,
        )

        for cx, cy in ((left_label_x, yl), (right_label_x, yr)):
            draw.rounded_rectangle(
                [cx - badge_r, cy - badge_r, cx + badge_r, cy + badge_r],
                radius=4,
                fill=(*rgb, 235),
                outline=(255, 255, 255, 240),
                width=1,
            )
            draw.text((cx, cy), label, fill=(255, 255, 255, 255), font=margin_font, anchor="mm")

    # 3) Small translucent colored 1..6 markers right ON internal barlines (zero digit overlap!)
    mini_font_size = max(10, int(round(dy * 0.56)))
    mini_font = _load_font(mini_font_size, bold=True)
    mini_rx = max(6, int(round(dy * 0.30)))
    mini_ry = max(6, int(round(dy * 0.32)))

    for bl in geom.barlines[1:-1]:
        bx_orig = int(round(bl.x_center))
        bx = bx_orig + left_pad
        for s in range(1, 7):
            rgb = STRING_COLORS_RGB[s]
            by = int(round(geom.y_at(s, bx_orig))) + hdr_pad
            draw.rounded_rectangle(
                [bx - mini_rx, by - mini_ry, bx + mini_rx, by + mini_ry],
                radius=3,
                fill=(255, 255, 255, 205),
                outline=(*rgb, 180),
                width=1,
            )
            draw.text((bx, by), str(s), fill=(*rgb, 230), font=mini_font, anchor="mm")

    # 4) Measure header labels centered in top white strip (+ neatly below TAB staff)
    hdr_font_size = max(15, int(round(dy * 0.78)))
    hdr_font = _load_font(hdr_font_size, bold=True)
    sub_font_size = max(13, int(round(dy * 0.64)))
    sub_font = _load_font(sub_font_size, bold=True)

    for m in geom.measures:
        mx_mid_orig = int(round(0.5 * (m.x_start + m.x_end)))
        mx_mid = mx_mid_orig + left_pad
        label = _format_bar_badge(m.bar_number, m.local_index, display_bar_offset=display_bar_offset)

        top_y = max(16, hdr_pad // 2) if hdr_pad >= 24 else max(16, min(28, new_h // 25))
        bbox = draw.textbbox((mx_mid, top_y), label, font=hdr_font, anchor="mm")
        pad_x, pad_y = 8, 3
        draw.rounded_rectangle(
            [bbox[0] - pad_x, bbox[1] - pad_y, bbox[2] + pad_x, bbox[3] + pad_y],
            radius=5,
            fill=(245, 248, 255, 240),
            outline=(30, 136, 229, 210),
            width=1,
        )
        draw.text((mx_mid, top_y), label, fill=(21, 101, 192, 250), font=hdr_font, anchor="mm")

        bot_y = min(new_h - 16, int(round(geom.y_at(6, mx_mid_orig) + 1.05 * dy)) + hdr_pad)
        if bot_y < new_h - 10:
            bbox2 = draw.textbbox((mx_mid, bot_y), label, font=sub_font, anchor="mm")
            draw.rounded_rectangle(
                [bbox2[0] - 6, bbox2[1] - 2, bbox2[2] + 6, bbox2[3] + 2],
                radius=4,
                fill=(245, 248, 255, 220),
                outline=(100, 116, 139, 170),
                width=1,
            )
            draw.text((mx_mid, bot_y), label, fill=(51, 65, 85, 235), font=sub_font, anchor="mm")

    # 5) Compact legend bar in bottom-left if space allows
    legend_font = _load_font(max(11, int(round(dy * 0.52))), bold=True)
    lx = 12
    ly = new_h - 14
    if ly > geom.y_at(6, geom.x_left) + hdr_pad + 0.9 * dy:
        cur_x = lx
        for s in range(1, 7):
            rgb = STRING_COLORS_RGB[s]
            txt = f"S{s}"
            draw.rounded_rectangle(
                [cur_x, ly - 9, cur_x + 24, ly + 9],
                radius=3,
                fill=(*rgb, 220),
            )
            draw.text((cur_x + 12, ly), txt, fill=(255, 255, 255, 255), font=legend_font, anchor="mm")
            cur_x += 28

    final_img = Image.alpha_composite(canvas, overlay).convert("RGB")
    final_img.save(str(out_path))
    return geom


# ---------------------------------------------------------------------------
# 3. Deterministic Per-Measure Per-String Ink-Occupancy Detector
# ---------------------------------------------------------------------------


def _mask_wavy_arpeggio_rolls(
    gray: np.ndarray,
    geom: TabGeometry,
    x_a: int,
    x_b: int,
) -> np.ndarray:
    """Return a copy of the measure's TAB region with strum/brush arrows and wavy rolls erased.

    Two-stage masking preserves adjacent open-string '0' / 'X' glyphs without horizontal bleeding:
      1. Pure horizontal TAB staff-line pixels on the 6 known string lines are added to ``horiz``
         so short staff-line bridges (e.g., 10-14 px between a brush arrow and a '0' digit) never
         merge an arrow or wavy roll into neighboring digits.
      2. Straight vertical brush/strum arrow stems (narrow columns with continuous vertical dark
         runs >= 1.35*dy) are peeled strictly column-by-column, and any triangular arrowhead
         attached at the top/bottom stem tip is flood-filled inside a tight tip box (never
         expanding horizontally into adjacent digit columns).
      3. Remaining wavy arpeggio rolls (which wiggle across columns) are removed via the tall/narrow
         connected-component filter on the staff-line-free residual.
    """
    h, w = gray.shape
    dy = geom.dy
    y_top = max(0, int(np.floor(min(geom.y_at(1, x_a), geom.y_at(1, x_b)) - 0.85 * dy)))
    y_bot = min(h, int(np.ceil(max(geom.y_at(6, x_a), geom.y_at(6, x_b)) + 0.85 * dy)))
    if y_bot <= y_top + 10 or x_b <= x_a + 6:
        return gray

    sub_gray = gray[y_top:y_bot, x_a : x_b + 1]
    sh, sw = sub_gray.shape
    dark = sub_gray < 192
    if not np.any(dark):
        return gray

    # 1) Remove long horizontal staff lines AND short pure-staff-line bridges on the 6 TAB lines
    min_h_run = max(14, int(round(0.55 * dy)))
    horiz = _keep_horizontal_runs(dark, min_run_len=min_h_run)

    xs_abs = np.arange(x_a, x_b + 1, dtype=np.float64)
    col_idx = np.arange(sw, dtype=np.int32)
    for s in range(1, 7):
        ys_line = np.rint(geom.intercepts[s - 1] + geom.slope * xs_abs).astype(np.int32) - y_top
        valid = (ys_line >= 3) & (ys_line <= sh - 4)
        if not np.any(valid):
            continue
        vc = col_idx[valid]
        vy = ys_line[valid]
        # A pure staff-line column has no dark pixels 3px above or 3px below the string center
        pure_line = (~dark[vy - 3, vc]) & (~dark[vy + 3, vc])
        if np.any(pure_line):
            pc = vc[pure_line]
            py = vy[pure_line]
            for dy_l in (-2, -1, 0, 1, 2):
                horiz[py + dy_l, pc] |= dark[py + dy_l, pc]

    non_line = dark & ~horiz
    if not np.any(non_line):
        return gray

    roll_mask = np.zeros((sh, sw), dtype=np.bool_)
    found_roll = False

    # 2) Stage A: Peel straight vertical brush/strum arrow stems strictly column-by-column
    #    plus tip-bounded triangular arrowheads (top/bottom tips only).
    min_stem_vrun = max(22, int(round(1.35 * dy)))
    max_stem_w = max(8, int(round(0.35 * dy)))
    stem_col_runs: list[tuple[int, int, int]] = []
    for cx in range(sw):
        col = dark[:, cx]
        if not np.any(col):
            continue
        diffs = np.diff(np.concatenate(([0], col.view(np.int8), [0])))
        starts = np.where(diffs == 1)[0]
        ends = np.where(diffs == -1)[0]
        for a, b in zip(starts.tolist(), ends.tolist()):
            if (b - a) >= min_stem_vrun:
                stem_col_runs.append((cx, a, b - 1))

    # Group adjacent tall columns (gap <= 2px) into vertical stem segments
    stems: list[tuple[int, int, int, int]] = []
    for cx, r0, r1 in stem_col_runs:
        if stems and cx <= stems[-1][1] + 2 and not (r1 < stems[-1][2] - 4 or r0 > stems[-1][3] + 4):
            sx0, sx1, sy0, sy1 = stems[-1]
            stems[-1] = (sx0, cx, min(sy0, r0), max(sy1, r1))
        else:
            stems.append((cx, cx, r0, r1))

    ah_hw = max(6, int(round(0.42 * dy)))
    tip_out = max(8, int(round(0.45 * dy)))
    tip_in = max(14, int(round(0.75 * dy)))

    for sx0, sx1, sy0, sy1 in stems:
        if (sx1 - sx0 + 1) > max_stem_w:
            continue
        found_roll = True
        # Peel stem strictly column-by-column (+1px anti-alias fringe on non-line pixels only)
        fx0 = max(0, sx0 - 1)
        fx1 = min(sw - 1, sx1 + 1)
        roll_mask[sy0 : sy1 + 1, fx0 : fx1 + 1] |= non_line[sy0 : sy1 + 1, fx0 : fx1 + 1]

        # Flood-fill triangular arrowhead attached to top (sy0) and bottom (sy1) tips
        cx_mid = 0.5 * (sx0 + sx1)
        bx0 = max(0, int(np.floor(cx_mid - ah_hw)))
        bx1 = min(sw - 1, int(np.ceil(cx_mid + ah_hw)))
        tip_boxes = (
            (max(0, sy0 - tip_out), min(sh - 1, sy0 + tip_in)),
            (max(0, sy1 - tip_in), min(sh - 1, sy1 + tip_out)),
        )
        for by0, by1 in tip_boxes:
            if by1 <= by0 or bx1 <= bx0:
                continue
            box_nl = non_line[by0 : by1 + 1, bx0 : bx1 + 1]
            if not np.any(box_nl):
                continue
            bh, bw = box_nl.shape
            # Vertical-only 2px bridge inside the tight tip box so arrowheads straddling a staff
            # line (e.g. downward arrow ending on string 6) stay connected across the 2px line cut
            box_conn = box_nl.copy()
            if bh > 4:
                box_conn[1:, :] |= box_nl[:-1, :]
                box_conn[:-1, :] |= box_nl[1:, :]
                box_conn[2:, :] |= box_nl[:-2, :]
                box_conn[:-2, :] |= box_nl[2:, :]

            seed_x0 = max(0, sx0 - bx0)
            seed_x1 = min(bw - 1, sx1 - bx0)
            vis = np.zeros((bh, bw), dtype=np.bool_)
            q_tip: deque[tuple[int, int]] = deque()
            for ry in range(bh):
                for rx in range(seed_x0, seed_x1 + 1):
                    if box_conn[ry, rx] and not vis[ry, rx]:
                        vis[ry, rx] = True
                        q_tip.append((ry, rx))
            while q_tip:
                cy, cx = q_tip.popleft()
                if box_nl[cy, cx]:
                    roll_mask[by0 + cy, bx0 + cx] = True
                y0n = cy - 1 if cy > 0 else 0
                y1n = cy + 1 if cy + 1 < bh else bh - 1
                x0n = cx - 1 if cx > 0 else 0
                x1n = cx + 1 if cx + 1 < bw else bw - 1
                for ny in range(y0n, y1n + 1):
                    for nx in range(x0n, x1n + 1):
                        if box_conn[ny, nx] and not vis[ny, nx]:
                            vis[ny, nx] = True
                            q_tip.append((ny, nx))

    # 3) Stage B: Wavy arpeggio roll CC filter on residual non-line ink (for curvy rolls).
    #    ONLY reconnect vertically across pixels that were dark staff-line crossings (horiz),
    #    NEVER across white inter-string paper gaps — otherwise tightly stacked digits like
    #    '0-0-2' or 'X-X-X' (which have ~4-5px white gaps between strings) would fuse into
    #    one tall narrow column and get erased!
    rem_non_line = non_line & ~roll_mask
    if np.any(rem_non_line):
        conn = rem_non_line.copy()
        line_bridge = max(4, int(round(0.16 * dy)))
        if sh > 2 * line_bridge + 2:
            # Dilate rem_non_line horizontally by 1px only for checking diagonal wavy crossings
            r_h = rem_non_line.copy()
            if sw > 2:
                r_h[:, 1:] |= rem_non_line[:, :-1]
                r_h[:, :-1] |= rem_non_line[:, 1:]
            has_above = np.zeros((sh, sw), dtype=np.bool_)
            has_below = np.zeros((sh, sw), dtype=np.bool_)
            for d in range(1, line_bridge + 1):
                has_above[d:, :] |= r_h[:-d, :]
                has_below[:-d, :] |= r_h[d:, :]
            # Bridge strictly through dark staff-line pixels that have non-line ink both above and below
            conn |= horiz & dark & has_above & has_below

        visited = np.zeros((sh, sw), dtype=np.bool_)
        ys_nz, xs_nz = np.where(conn)
        max_w_tall = 1.2 * dy
        min_h_tall = 3.0 * dy
        max_w_med = 0.72 * dy
        min_h_med = 2.0 * dy

        for sy, sx in zip(ys_nz.tolist(), xs_nz.tolist()):
            if visited[sy, sx]:
                continue
            q: deque[tuple[int, int]] = deque([(sy, sx)])
            visited[sy, sx] = True
            min_x = max_x = sx
            min_y = max_y = sy
            coords: list[tuple[int, int]] = []
            while q:
                cy, cx = q.popleft()
                coords.append((cy, cx))
                if cx < min_x:
                    min_x = cx
                elif cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                elif cy > max_y:
                    max_y = cy
                y0n = cy - 1 if cy > 0 else 0
                y1n = cy + 1 if cy + 1 < sh else sh - 1
                x0n = cx - 1 if cx > 0 else 0
                x1n = cx + 1 if cx + 1 < sw else sw - 1
                for ny in range(y0n, y1n + 1):
                    for nx in range(x0n, x1n + 1):
                        if conn[ny, nx] and not visited[ny, nx]:
                            visited[ny, nx] = True
                            q.append((ny, nx))

            cc_w = max_x - min_x + 1
            cc_h = max_y - min_y + 1
            if (cc_w < max_w_tall and cc_h >= min_h_tall) or (cc_w < max_w_med and cc_h >= min_h_med):
                found_roll = True
                for cy, cx in coords:
                    if rem_non_line[cy, cx]:
                        roll_mask[cy, cx] = True

    if not found_roll:
        return gray

    # Dilate roll mask by 1px to clean anti-aliased fringe without touching adjacent digits
    dilated = roll_mask.copy()
    if sh > 2 and sw > 2:
        dilated[1:, :] |= roll_mask[:-1, :]
        dilated[:-1, :] |= roll_mask[1:, :]
        dilated[:, 1:] |= roll_mask[:, :-1]
        dilated[:, :-1] |= roll_mask[:, 1:]

    out_gray = gray.copy()
    patch = out_gray[y_top:y_bot, x_a : x_b + 1]
    patch[dilated & ~horiz] = 255
    return out_gray


def detect_measure_string_blobs(
    gray: np.ndarray,
    geom: TabGeometry,
    measure: MeasureSpan,
) -> tuple[dict[int, list[DigitBlob]], dict[int, int]]:
    """Detect TAB digit/symbol blobs on each string 1..6 inside a single measure.

    Applies wavy-arpeggio roll filtering before per-string ink occupancy and digit-cluster
    extraction, and merges 2-digit frets (e.g. '10', '12', '(10)', '<12>') cleanly using a
    horizontal gap threshold scaled to line spacing.

    Returns:
      - blobs_by_string: {1..6: [DigitBlob, ...]}
      - near_ink_by_string: {1..6: total non-line dark pixels straddling string s}
    """
    h, w = gray.shape
    dy = geom.dy

    # Safe inner horizontal region excluding barlines (and T A B clef on bar 0 if present)
    margin = max(6, int(round(0.30 * dy)))
    x_a = measure.x_start + margin
    if measure.tab_clef_end_x is not None:
        x_a = max(x_a, measure.tab_clef_end_x)
    x_b = measure.x_end - margin

    blobs_by_string: dict[int, list[DigitBlob]] = {s: [] for s in range(1, 7)}
    near_ink_by_string: dict[int, int] = {s: 0 for s in range(1, 7)}

    if x_b <= x_a + 6:
        return blobs_by_string, near_ink_by_string

    # Filter thin tall vertical wavy-arpeggio rolls before per-string occupancy & blob counting
    work_gray = _mask_wavy_arpeggio_rolls(gray, geom, x_a, x_b)

    # Rectified strip half-height: strictly < 0.50*dy so adjacent strings never bleed in
    strip_r = max(7, int(round(0.46 * dy)))
    # Clear the horizontal staff line band (~0.15*dy -> 5px at dy=31)
    line_clear = max(4, int(round(0.15 * dy)))
    band_outer = max(line_clear + 3, int(round(0.43 * dy)))

    xs = np.arange(x_a, x_b + 1, dtype=np.int32)
    width_m = xs.size

    # Measure-local piecewise-linear paper-bow tracking
    y_offset_curve = np.zeros((6, width_m), dtype=np.float32)
    if width_m >= 30:
        m_y0 = max(0, int(np.floor(min(geom.y_at(1, x_a), geom.y_at(1, x_b)) - 12)))
        m_y1 = min(h, int(np.ceil(max(geom.y_at(6, x_a), geom.y_at(6, x_b)) + 13)))
        sub_ink = work_gray[m_y0:m_y1, x_a : x_b + 1] < 192
        sub_h = _keep_horizontal_runs(sub_ink, min_run_len=min(14, max(8, width_m // 18)))
        probe_offs = np.arange(-5, 6, dtype=np.int32)[:, None]  # (11, 1)
        n_segs = max(2, min(5, width_m // 110))
        seg_edges = np.linspace(0, width_m, n_segs + 1, dtype=int)
        seg_centers = 0.5 * (seg_edges[:-1] + seg_edges[1:])

        seg_med_offs: list[tuple[float, float]] = []
        per_line_seg_offs: list[list[tuple[float, float]]] = [[] for _ in range(6)]
        for k in range(n_segs):
            c0, c1 = int(seg_edges[k]), int(seg_edges[k + 1])
            seg_w = c1 - c0
            if seg_w < 16:
                continue
            xs_seg = xs[c0:c1]
            k_offs: list[float] = []
            for s in range(1, 7):
                y_base = np.rint(geom.intercepts[s - 1] + geom.slope * xs_seg).astype(np.int32) - m_y0
                ys_p = np.clip(y_base[None, :] + probe_offs, 0, m_y1 - m_y0 - 1)
                xs_p = np.broadcast_to(np.arange(c0, c1, dtype=np.int32)[None, :], ys_p.shape)
                rc = sub_h[ys_p, xs_p].sum(axis=1)
                if rc.max() >= max(8, int(seg_w * 0.16)):
                    pk = int(np.argmax(rc))
                    w0, w1 = max(0, pk - 1), min(rc.size, pk + 2)
                    wts = rc[w0:w1].astype(np.float64)
                    if wts.sum() > 0:
                        off_vals = np.arange(-5 + w0, -5 + w1, dtype=np.float64)
                        off = float(np.sum(off_vals * wts) / wts.sum())
                        if abs(off) <= 4.5:
                            per_line_seg_offs[s - 1].append((float(seg_centers[k]), off))
                            k_offs.append(off)
            if k_offs:
                seg_med_offs.append((float(seg_centers[k]), float(np.median(k_offs))))

        x_local = np.arange(width_m, dtype=np.float32)
        for s_idx in range(6):
            pts = per_line_seg_offs[s_idx] if len(per_line_seg_offs[s_idx]) >= 2 else seg_med_offs
            if len(pts) >= 2:
                px = np.array([p[0] for p in pts], dtype=np.float32)
                py = np.array([p[1] for p in pts], dtype=np.float32)
                y_offset_curve[s_idx] = np.interp(x_local, px, py)
            elif len(pts) == 1:
                y_offset_curve[s_idx] = pts[0][1]

    inner_span = float(max(1, x_b - x_a))

    for s in range(1, 7):
        y_centers = np.rint(geom.intercepts[s - 1] + geom.slope * xs + y_offset_curve[s - 1]).astype(np.int32)
        offsets = np.arange(-strip_r, strip_r + 1, dtype=np.int32)[:, None]  # (2R+1, 1)
        ys_grid = np.clip(y_centers[None, :] + offsets, 0, h - 1)
        xs_grid = np.broadcast_to(xs[None, :], ys_grid.shape)
        strip_gray = work_gray[ys_grid, xs_grid]
        dark = strip_gray < 185

        r_mid = strip_r
        top_lo = max(0, r_mid - band_outer)
        top_hi = max(top_lo + 1, r_mid - line_clear + 1)
        bot_lo = min(2 * strip_r, r_mid + line_clear)
        bot_hi = min(2 * strip_r + 1, r_mid + band_outer + 1)

        top_band = dark[top_lo:top_hi, :]
        bot_band = dark[bot_lo:bot_hi, :]

        top_col = top_band.sum(axis=0)
        bot_col = bot_band.sum(axis=0)
        non_line_col = top_col + bot_col
        near_ink_by_string[s] = int(non_line_col.sum())

        # Bridge <= 0.32*dy horizontally so 2-digit frets ('10', '12'), parenthesized '(10)',
        # and harmonic '<12>' merge into 1 cluster while keeping dense 32nd notes separate.
        raw_runs = _find_runs_1d(non_line_col >= 1)
        bridge_px = max(4, int(round(0.32 * dy)))
        runs = _bridge_runs_1d(raw_runs, max_gap=bridge_px)

        for rx0, rx1 in runs:
            b_width = rx1 - rx0 + 1
            if b_width < 3:
                continue

            sub_top = top_band[:, rx0 : rx1 + 1]
            sub_bot = bot_band[:, rx0 : rx1 + 1]
            top_px = int(sub_top.sum())
            bot_px = int(sub_bot.sum())

            if top_px < 3 or bot_px < 3:
                continue
            if (top_px + bot_px) < 12:
                continue

            top_rows = np.where(np.any(sub_top, axis=1))[0]
            bot_rows = np.where(np.any(sub_bot, axis=1))[0]
            if top_rows.size == 0 or bot_rows.size == 0:
                continue

            balance = min(top_px, bot_px) / float(max(top_px, bot_px))
            density = (top_px + bot_px) / float(b_width)
            # Reject wide thin slur/tie arcs (e.g. hammer-on arc from string below grazing this line:
            # width ~1.1-1.4*dy with hollow density ~1.0-1.7 vs ~9-11 for real digits) and grazing curves.
            if (b_width > int(round(1.05 * dy)) and density < 2.5) or (
                b_width > int(round(1.35 * dy)) and balance < 0.28
            ):
                continue

            y_min_rel = top_lo + int(top_rows[0])
            y_max_rel = bot_lo + int(bot_rows[-1])
            v_extent = y_max_rel - y_min_rel + 1
            v_center_offset = abs(0.5 * (y_min_rel + y_max_rel) - float(r_mid))

            if v_extent < max(7, int(round(0.40 * dy))):
                continue
            if v_center_offset > max(4.5, 0.28 * dy):
                continue

            top_xs = np.where(top_col[rx0 : rx1 + 1] >= 1)[0]
            bot_xs = np.where(bot_col[rx0 : rx1 + 1] >= 1)[0]
            horiz_overlap = min(int(top_xs[-1]), int(bot_xs[-1])) - max(int(top_xs[0]), int(bot_xs[0])) + 1
            if horiz_overlap < 2:
                continue
            # Also reject hollow slur arches whose top apex and bottom legs barely share columns
            shared_cols = int(np.sum((top_col[rx0 : rx1 + 1] >= 1) & (bot_col[rx0 : rx1 + 1] >= 1)))
            if b_width >= int(round(1.0 * dy)) and shared_cols < 3 and density < 3.5:
                continue

            is_strong = (
                top_px >= 6
                and bot_px >= 6
                and (top_px + bot_px) >= 20
                and v_extent >= max(9, int(round(0.48 * dy)))
                and horiz_overlap >= 3
            )
            abs_x0 = int(x_a + rx0)
            abs_x1 = int(x_a + rx1)
            xc = 0.5 * (abs_x0 + abs_x1)
            xn = round((xc - x_a) / inner_span, 4)
            blobs_by_string[s].append(
                DigitBlob(
                    string=s,
                    x0=abs_x0,
                    x1=abs_x1,
                    top_px=top_px,
                    bot_px=bot_px,
                    v_extent=v_extent,
                    v_center_offset=round(v_center_offset, 2),
                    confidence="strong" if is_strong else "weak",
                    x_center=round(xc, 2),
                    x_norm=xn,
                )
            )

    return blobs_by_string, near_ink_by_string


# ---------------------------------------------------------------------------
# 4. JSON Comparison & Shift-Candidate Auditor
# ---------------------------------------------------------------------------


def _extract_bar_json_strings(
    bar: dict[str, Any],
    bar_duration: Fraction | None = None,
) -> dict[str, Any]:
    """Extract per-string note counts and normalized rational onset ratios from one bar.

    Uses ``validator._extract_voices(bar)`` so single-voice ``beats`` shorthand is audited
    identically to multi-voice ``voices`` dicts/lists.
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

    try:
        voices_map = _extract_voices(bar)
    except ValueError:
        voices_map = {}

    voice_totals: list[Fraction] = []
    for _v_id, beats in sorted(voices_map.items()):
        if not isinstance(beats, list):
            continue
        cursor = Fraction(0, 1)
        for b_idx, beat in enumerate(beats):
            if not isinstance(beat, dict):
                continue
            dur_raw = beat.get("duration")
            grace = beat.get("grace")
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

            next_beat = beats[b_idx + 1] if (b_idx + 1 < len(beats) and isinstance(beats[b_idx + 1], dict)) else None
            next_frets_by_s: dict[int, set[int]] = {}
            if next_beat is not None and not next_beat.get("rest"):
                for nn in next_beat.get("notes") or []:
                    ns = nn.get("string")
                    nf = nn.get("fret")
                    if isinstance(ns, int) and isinstance(nf, int):
                        next_frets_by_s.setdefault(ns, set()).add(nf)

            if not beat.get("rest"):
                for note in beat.get("notes") or []:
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
                            # Only credit sl_conn when the next beat in the same voice inside this
                            # bar actually has a target note on the same string with a different fret
                            # (prevents dangling '/l' or same-fret '/l' Goodhart workarounds).
                            cur_fret = note.get("fret")
                            nxt_frets = next_frets_by_s.get(s)
                            if nxt_frets and any(nf != cur_fret for nf in nxt_frets):
                                slide_conn_counts[s] = slide_conn_counts.get(s, 0) + 1
                    if grace:
                        grace_counts[s] = grace_counts.get(s, 0) + 1
            cursor += b_dur
        if cursor > 0:
            voice_totals.append(cursor)

    if bar.get("anacrusis") or bar.get("free_time") or bar_duration is None or bar_duration <= 0:
        eff_dur = max(voice_totals) if voice_totals else (bar_duration or Fraction(1, 1))
    else:
        eff_dur = bar_duration

    onset_ratios_by_string: dict[str, list[float]] = {}
    for s in range(1, 7):
        ratios = sorted(round(float(t / eff_dur), 4) for t in attack_onsets_by_string[s]) if eff_dur > 0 else []
        onset_ratios_by_string[str(s)] = ratios
    bar_onset_ratios = sorted(round(float(t / eff_dur), 4) for t in all_onset_set) if eff_dur > 0 else []

    return {
        "all_strings": sorted(all_counts.keys()),
        "attack_strings": sorted(attack_counts.keys()),
        "all_counts": {str(s): all_counts.get(s, 0) for s in range(1, 7)},
        "attack_counts": {str(s): attack_counts.get(s, 0) for s in range(1, 7)},
        "tie_end_only_strings": sorted(set(all_counts.keys()) - set(attack_counts.keys())),
        "harmonic_strings": sorted(harmonic_strings),
        "ah_counts": {str(s): ah_counts.get(s, 0) for s in range(1, 7)},
        "dead_strings": sorted(dead_strings),
        "slide_in_counts": {str(s): slide_in_counts.get(s, 0) for s in range(1, 7)},
        "slide_conn_counts": {str(s): slide_conn_counts.get(s, 0) for s in range(1, 7)},
        "grace_counts": {str(s): grace_counts.get(s, 0) for s in range(1, 7)},
        "onset_ratios_by_string": onset_ratios_by_string,
        "bar_onset_ratios": bar_onset_ratios,
    }


def _cluster_onset_columns(
    blobs_by_s: dict[int, list[DigitBlob]],
    dy: float,
    x_a: int,
    x_b: int,
) -> list[dict[str, Any]]:
    """Cluster detected blobs across all 6 strings into vertical chord/onset columns."""
    all_blobs: list[DigitBlob] = []
    for s in range(1, 7):
        all_blobs.extend(blobs_by_s[s])
    if not all_blobs:
        return []
    all_blobs.sort(key=lambda b: b.x_center)
    tol = max(8.0, 0.48 * dy)
    inner_span = float(max(1, x_b - x_a))

    cols: list[list[DigitBlob]] = [[all_blobs[0]]]
    for b in all_blobs[1:]:
        mean_x = sum(x.x_center for x in cols[-1]) / float(len(cols[-1]))
        if abs(b.x_center - mean_x) <= tol:
            cols[-1].append(b)
        else:
            cols.append([b])

    out: list[dict[str, Any]] = []
    for grp in cols:
        xc = sum(b.x_center for b in grp) / float(len(grp))
        out.append(
            {
                "x_center": round(xc, 2),
                "x_norm": round((xc - x_a) / inner_span, 4),
                "strings": sorted({b.string for b in grp}),
            }
        )
    return out


def _compute_onset_alignment(
    blobs_by_s: dict[int, list[DigitBlob]],
    jinfo: dict[str, Any],
    onset_cols: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare normalized visual x-centers against expected JSON rational onset ratios."""
    det_x_norms_by_s = {
        str(s): [b.x_norm for b in blobs_by_s[s]] for s in range(1, 7)
    }
    json_ratios_by_s = jinfo["onset_ratios_by_string"]
    det_col_norms = [c["x_norm"] for c in onset_cols]
    json_col_ratios = jinfo["bar_onset_ratios"]

    # Compare relative horizontal progression for strings where blob count matches attack count (>=2 notes)
    per_string_shifts: list[dict[str, Any]] = []
    max_rel_dev = 0.0
    for s in range(1, 7):
        xs = det_x_norms_by_s[str(s)]
        ts = json_ratios_by_s[str(s)]
        if len(xs) >= 2 and len(xs) == len(ts):
            x_span = xs[-1] - xs[0]
            t_span = ts[-1] - ts[0]
            if x_span > 0.15 and t_span > 0.15:
                devs = [
                    abs(((x - xs[0]) / x_span) - ((t - ts[0]) / t_span))
                    for x, t in zip(xs, ts)
                ]
                m_dev = max(devs)
                avg_dev = sum(devs) / len(devs)
                if m_dev > max_rel_dev:
                    max_rel_dev = m_dev
                if m_dev >= 0.32 and avg_dev >= 0.14:
                    per_string_shifts.append(
                        {
                            "string": s,
                            "max_rel_dev": round(m_dev, 3),
                            "mean_rel_dev": round(avg_dev, 3),
                            "detected_x_norm": xs,
                            "json_onset_ratio": ts,
                        }
                    )

    # Also check global onset column count divergence (only when JSON has no tie-end parenthesized ambiguity)
    det_col_n = len(det_col_norms)
    json_col_n = len(json_col_ratios)
    col_rel_dev = 0.0
    if det_col_n >= 3 and det_col_n == json_col_n:
        x_span = det_col_norms[-1] - det_col_norms[0]
        t_span = json_col_ratios[-1] - json_col_ratios[0]
        if x_span > 0.15 and t_span > 0.15:
            col_rel_dev = max(
                abs(((x - det_col_norms[0]) / x_span) - ((t - json_col_ratios[0]) / t_span))
                for x, t in zip(det_col_norms, json_col_ratios)
            )

    shift_level: str | None = None
    if len(per_string_shifts) >= 2 or max_rel_dev >= 0.50:
        shift_level = "MEDIUM"
    elif per_string_shifts or col_rel_dev >= 0.36:
        shift_level = "LOW"

    return {
        "detected_x_norms_by_string": det_x_norms_by_s,
        "json_onset_ratios_by_string": json_ratios_by_s,
        "detected_onset_columns": det_col_norms,
        "json_onset_ratios": json_col_ratios,
        "max_rel_dev": round(max(max_rel_dev, col_rel_dev), 3),
        "shifted_strings": per_string_shifts,
        "shift_severity": shift_level,
    }


def _set_f1(a: set[int], b: set[int]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return 2.0 * len(a & b) / float(len(a) + len(b))


def _evaluate_shift_candidates(
    json_attack: set[int],
    json_all: set[int],
    detected: set[int],
    extra_json: set[int],
    missing_json: set[int],
) -> dict[str, Any]:
    """Check whether shifting JSON strings by -1 (up) or +1 (down) explains the discrepancy.

    Checks both:
      - Global shift (all strings shifted by delta)
      - Contiguous/subset shift (e.g. bass strings 4,5,6 shifted from 3,4,5, or 6 shifted from 5)
    """
    base_f1 = _set_f1(json_attack, detected)
    best_global_delta: int | None = None
    best_global_f1 = base_f1

    for delta in (-1, +1):
        # Keep shifted size = len(json_attack) so out-of-range strings count as misses
        shifted_valid = {s + delta for s in json_attack if 1 <= s + delta <= 6}
        inter = len(shifted_valid & detected)
        denom = len(json_attack) + len(detected)
        f1 = (2.0 * inter / float(denom)) if denom > 0 else 1.0
        if f1 > best_global_f1 + 1e-6:
            best_global_f1 = f1
            best_global_delta = delta

    # Partial/subset shift detection:
    # A -1 shift explains (extra -> missing) when for each extra string e, either (e-1) is missing
    # or there is an unbroken chain m, m+1, ..., e where m is missing and intermediates are in json_attack.
    partial_delta: int | None = None
    partial_explain: str | None = None
    if extra_json and missing_json:
        # Try -1 (JSON shifted DOWN on TAB, i.e., needs -1 to move UP to scan)
        can_minus_1 = False
        explained_pairs_m1: list[str] = []
        for e in sorted(extra_json):
            # Walk upward from e-1 looking for a missing string m through existing json strings
            cur = e - 1
            chain = [e]
            while cur >= 1:
                if cur in missing_json:
                    chain.append(cur)
                    can_minus_1 = True
                    explained_pairs_m1.append(f"{chain[0]}->{chain[-1]} (shift -1)")
                    break
                if cur in json_attack:
                    chain.append(cur)
                    cur -= 1
                else:
                    break

        can_plus_1 = False
        explained_pairs_p1: list[str] = []
        for e in sorted(extra_json):
            cur = e + 1
            chain = [e]
            while cur <= 6:
                if cur in missing_json:
                    chain.append(cur)
                    can_plus_1 = True
                    explained_pairs_p1.append(f"{chain[0]}->{chain[-1]} (shift +1)")
                    break
                if cur in json_attack:
                    chain.append(cur)
                    cur += 1
                else:
                    break

        if can_minus_1 and not can_plus_1:
            partial_delta = -1
            partial_explain = ", ".join(explained_pairs_m1)
        elif can_plus_1 and not can_minus_1:
            partial_delta = +1
            partial_explain = ", ".join(explained_pairs_p1)
        elif can_minus_1 and can_plus_1:
            # Prefer direction with higher direct neighbor match or higher global_f1
            direct_m1 = sum(1 for e in extra_json if (e - 1) in missing_json)
            direct_p1 = sum(1 for e in extra_json if (e + 1) in missing_json)
            if direct_m1 >= direct_p1:
                partial_delta = -1
                partial_explain = ", ".join(explained_pairs_m1)
            else:
                partial_delta = +1
                partial_explain = ", ".join(explained_pairs_p1)

    shift_delta = best_global_delta if best_global_delta is not None else partial_delta
    return {
        "is_shift_candidate": shift_delta is not None,
        "recommended_delta": shift_delta,
        "global_shift_delta": best_global_delta,
        "base_f1": round(base_f1, 3),
        "global_shift_f1": round(best_global_f1, 3),
        "partial_shift_delta": partial_delta,
        "partial_shift_detail": partial_explain,
    }


def _load_analysis_systems(analysis_path: Path) -> list[dict[str, Any]]:
    data = json.loads(analysis_path.read_text(encoding="utf-8"))
    smap = data.get("systems_map")
    if not isinstance(smap, list):
        raise ValueError(f"analysis.json missing list 'systems_map': {analysis_path}")
    return smap


def audit_track(
    systems_dir: str | Path,
    score_json_path: str | Path,
    analysis_path: str | Path,
    track_slug: str | None = None,
) -> dict[str, Any]:
    """Audit all systems and bars of a single track against its *_full.json."""
    systems_dir = Path(systems_dir)
    score_json_path = Path(score_json_path)
    analysis_path = Path(analysis_path)

    score = json.loads(score_json_path.read_text(encoding="utf-8"))
    systems_map = _load_analysis_systems(analysis_path)

    meta = score.get("meta") or {}
    title = meta.get("title") or score_json_path.stem
    tabber = meta.get("tabber") or ""
    if "Neon" in tabber:
        model_used = "Gemini Neon"
    elif "Helium" in tabber:
        model_used = "Gemini Helium"
    else:
        model_used = tabber or "Unknown"

    bars_by_num: dict[int, dict[str, Any]] = {}
    bar_dur_by_num: dict[int, Fraction] = {}
    cur_ts = str(score.get("time_signature", "4/4"))
    try:
        _, _, cur_bar_dur = parse_time_signature(cur_ts)
    except ValueError:
        cur_bar_dur = Fraction(1, 1)
    for idx, bar in enumerate(score.get("bars") or []):
        bnum = int(bar.get("number", idx + 1))
        if bar.get("time_signature"):
            cur_ts = str(bar["time_signature"])
            try:
                _, _, cur_bar_dur = parse_time_signature(cur_ts)
            except ValueError:
                pass
        bars_by_num[bnum] = bar
        bar_dur_by_num[bnum] = cur_bar_dur

    system_reports: list[dict[str, Any]] = []
    bar_reports: list[dict[str, Any]] = []
    barline_mismatch_systems: list[str] = []

    for sys_entry in systems_map:
        sys_file = sys_entry["file"]
        sys_path = systems_dir / sys_file
        bar_start = int(sys_entry["bar_start"])
        bar_end = int(sys_entry["bar_end"])
        bar_count = int(sys_entry["bar_count"])

        geom = detect_tab_geometry(
            sys_path,
            expected_bar_count=bar_count,
            bar_start=bar_start,
        )
        if not geom.barline_count_match:
            barline_mismatch_systems.append(sys_file)

        with Image.open(sys_path) as im:
            gray = np.asarray(im.convert("L"))

        system_reports.append(
            {
                "global_sys": sys_entry.get("global_sys"),
                "file": sys_file,
                "path": str(sys_path),
                "bar_start": bar_start,
                "bar_end": bar_end,
                "expected_bar_count": bar_count,
                "detected_bar_count": len(geom.measures),
                "barline_count_match": geom.barline_count_match,
                "dy": geom.dy,
                "spacing_std": geom.spacing_std,
                "skew_deg": geom.skew_deg,
                "ys_left": geom.ys_left,
                "ys_right": geom.ys_right,
                "warnings": geom.warnings,
            }
        )

        if not geom.barline_count_match:
            # Flag every bar in this system for manual review due to barline mismatch
            for bnum in range(bar_start, bar_end + 1):
                bar_reports.append(
                    {
                        "bar": bnum,
                        "system_file": sys_file,
                        "system_path": str(sys_path),
                        "severity": "MEDIUM",
                        "categories": ["BARLINE_COUNT_MISMATCH"],
                        "detected_strings": [],
                        "json_attack_strings": [],
                        "json_all_strings": [],
                        "extra_json_strings": [],
                        "missing_json_strings": [],
                        "shift": {"is_shift_candidate": False, "recommended_delta": None},
                        "notes": f"Barline detector found {len(geom.measures)} vs expected {bar_count}",
                    }
                )
            continue

        for m in geom.measures:
            bnum = m.bar_number
            assert bnum is not None
            bar_obj = bars_by_num.get(bnum)
            if bar_obj is None:
                bar_reports.append(
                    {
                        "bar": bnum,
                        "system_file": sys_file,
                        "system_path": str(sys_path),
                        "severity": "HIGH",
                        "categories": ["MISSING_BAR_IN_JSON"],
                        "detected_strings": [],
                        "json_attack_strings": [],
                        "json_all_strings": [],
                        "extra_json_strings": [],
                        "missing_json_strings": [],
                        "shift": {"is_shift_candidate": False, "recommended_delta": None},
                    }
                )
                continue

            blobs_by_s, near_ink_by_s = detect_measure_string_blobs(gray, geom, m)
            jinfo = _extract_bar_json_strings(bar_obj, bar_duration=bar_dur_by_num.get(bnum))

            margin_m = max(6, int(round(0.30 * geom.dy)))
            x_a = m.x_start + margin_m
            if m.tab_clef_end_x is not None:
                x_a = max(x_a, m.tab_clef_end_x)
            x_b = m.x_end - margin_m
            onset_cols = _cluster_onset_columns(blobs_by_s, geom.dy, x_a, x_b)
            onset_alignment = _compute_onset_alignment(blobs_by_s, jinfo, onset_cols)

            detected_all = sorted(s for s in range(1, 7) if len(blobs_by_s[s]) > 0)
            detected_strong = sorted(
                s for s in range(1, 7) if any(b.confidence == "strong" for b in blobs_by_s[s])
            )
            blob_counts = {str(s): len(blobs_by_s[s]) for s in range(1, 7)}
            strong_counts = {
                str(s): sum(1 for b in blobs_by_s[s] if b.confidence == "strong")
                for s in range(1, 7)
            }

            json_attack_set = set(jinfo["attack_strings"])
            json_all_set = set(jinfo["all_strings"])
            det_set = set(detected_all)
            det_strong_set = set(detected_strong)

            extra_json = sorted(json_attack_set - det_set)
            missing_json = sorted(det_set - json_all_set)
            missing_strong = sorted(det_strong_set - json_all_set)

            shift_info = _evaluate_shift_candidates(
                json_attack=json_attack_set,
                json_all=json_all_set,
                detected=det_set,
                extra_json=set(extra_json),
                missing_json=set(missing_json),
            )

            categories: list[str] = []
            if extra_json:
                categories.append("EXTRA_JSON_STRING")
            if missing_json:
                categories.append("MISSING_JSON_STRING")
            if shift_info["is_shift_candidate"]:
                categories.append(f"SHIFT_CANDIDATE({shift_info['recommended_delta']:+d})")

            # Per-string digit-cluster count comparison on occupied strings.
            # Because Finale prints parenthesized tie-ends '(N)' while Sibelius omits mid-bar
            # tie-ends, a detected count inside [json_attack_count, json_all_count] is valid;
            # any gap outside that interval (accounting for isolated slide-in slashes '/') is
            # reported as BLOB_COUNT_MISMATCH (MEDIUM for gap==1, HIGH for gap>=2).
            blob_count_mismatches: list[dict[str, Any]] = []
            max_blob_gap = 0
            for s in range(1, 7):
                det_c = len(blobs_by_s[s])
                att_c = jinfo["attack_counts"][str(s)]
                all_c = jinfo["all_counts"][str(s)]
                sl_in = jinfo["slide_in_counts"][str(s)]
                sl_conn = jinfo["slide_conn_counts"][str(s)]
                gr_c = jinfo["grace_counts"][str(s)]
                ah_c = jinfo.get("ah_counts", {}).get(str(s), 0)
                if det_c == 0 or all_c == 0:
                    continue
                # Legato/shift slide slashes ('5/7') and tight grace notes can fuse visually
                # with their neighboring digit into a single wider blob, lowering det_c by at most
                # (sl_conn + gr_c). Parenthesized tie-ends '(N)', slide-in slashes, and artificial
                # harmonic pairs ('0 <12>', '4 <16>') can raise det_c up to (all_c + sl_in + ah_c).
                min_exp = max(1, att_c - sl_conn - gr_c)
                max_exp = all_c + sl_in + ah_c
                if det_c < min_exp:
                    gap = min_exp - det_c
                elif det_c > max_exp:
                    gap = det_c - max_exp
                else:
                    gap = 0
                if gap >= 1:
                    if gap > max_blob_gap:
                        max_blob_gap = gap
                    blob_count_mismatches.append(
                        {
                            "string": s,
                            "detected_blobs": det_c,
                            "json_attacks": att_c,
                            "json_all": all_c,
                            "gap": gap,
                            "severity": "HIGH" if gap >= 2 else "MEDIUM",
                        }
                    )

            if blob_count_mismatches:
                categories.append("BLOB_COUNT_MISMATCH")

            if onset_alignment.get("shift_severity") is not None:
                categories.append("ONSET_CLUSTER_SHIFT")

            # Also detect within-occupied-set adjacent-string count swaps:
            count_swaps: list[str] = []
            diffs_by_s = {
                s: len(blobs_by_s[s]) - jinfo["attack_counts"][str(s)] for s in range(1, 7)
            }
            for s in range(1, 6):
                d_cur = diffs_by_s[s]
                d_nxt = diffs_by_s[s + 1]
                if d_cur <= -2 and d_nxt >= 2:
                    count_swaps.append(f"str {s}({d_cur:+d})<->str {s + 1}({d_nxt:+d})")
                elif d_cur >= 2 and d_nxt <= -2:
                    count_swaps.append(f"str {s}({d_cur:+d})<->str {s + 1}({d_nxt:+d})")
            if count_swaps and not shift_info["is_shift_candidate"]:
                categories.append("COUNT_SWAP_CANDIDATE")

            # Determine severity cleanly (backward-compatible HIGH / MEDIUM / OK):
            severity = "OK"
            if extra_json or missing_json:
                strong_extra = any(
                    (jinfo["attack_counts"][str(s)] >= 2 or near_ink_by_s[s] < 8)
                    for s in extra_json
                )
                strong_missing = any(
                    (
                        strong_counts[str(s)] >= 2
                        or any(
                            (b.top_px + b.bot_px) >= 28 and b.top_px >= 9 and b.bot_px >= 9
                            for b in blobs_by_s[s]
                        )
                    )
                    for s in missing_strong
                )
                if shift_info["is_shift_candidate"]:
                    severity = "HIGH"
                elif extra_json and missing_strong:
                    severity = "HIGH"
                elif strong_extra or strong_missing:
                    severity = "HIGH"
                else:
                    severity = "MEDIUM"
            elif count_swaps:
                severe_swap = any(
                    (diffs_by_s[s] <= -3 and diffs_by_s[s + 1] >= 3)
                    or (diffs_by_s[s] >= 3 and diffs_by_s[s + 1] <= -3)
                    for s in range(1, 6)
                )
                severity = "HIGH" if severe_swap else "MEDIUM"
                if not shift_info["is_shift_candidate"]:
                    shift_info["is_shift_candidate"] = True
                    first_s = next(
                        s
                        for s in range(1, 6)
                        if (diffs_by_s[s] <= -2 and diffs_by_s[s + 1] >= 2)
                        or (diffs_by_s[s] >= 2 and diffs_by_s[s + 1] <= -2)
                    )
                    shift_info["recommended_delta"] = +1 if diffs_by_s[first_s] < 0 else -1
                    shift_info["partial_shift_detail"] = "count-swap: " + ", ".join(count_swaps)

            if max_blob_gap >= 2 and severity != "HIGH":
                severity = "HIGH"
            elif max_blob_gap == 1 and severity == "OK":
                severity = "MEDIUM"
            elif onset_alignment.get("shift_severity") == "MEDIUM" and severity == "OK":
                severity = "MEDIUM"

            bar_reports.append(
                {
                    "bar": bnum,
                    "system_file": sys_file,
                    "system_path": str(sys_path),
                    "severity": severity,
                    "categories": categories,
                    "detected_strings": detected_all,
                    "detected_strong_strings": detected_strong,
                    "blob_counts_by_string": blob_counts,
                    "strong_blob_counts_by_string": strong_counts,
                    "near_ink_by_string": {str(s): near_ink_by_s[s] for s in range(1, 7)},
                    "json_attack_strings": jinfo["attack_strings"],
                    "json_all_strings": jinfo["all_strings"],
                    "json_attack_counts_by_string": jinfo["attack_counts"],
                    "json_all_counts_by_string": jinfo["all_counts"],
                    "tie_end_only_strings": jinfo["tie_end_only_strings"],
                    "extra_json_strings": extra_json,
                    "missing_json_strings": missing_json,
                    "blob_count_mismatches": blob_count_mismatches,
                    "onset_alignment": onset_alignment,
                    "shift": shift_info,
                }
            )

    high_bars = [b for b in bar_reports if b["severity"] == "HIGH"]
    med_bars = [b for b in bar_reports if b["severity"] == "MEDIUM"]
    shift_bars = [b for b in bar_reports if b["shift"].get("is_shift_candidate")]

    return {
        "track_slug": track_slug or score_json_path.parent.name,
        "title": title,
        "tabber": tabber,
        "model_used": model_used,
        "score_json": str(score_json_path),
        "analysis_json": str(analysis_path),
        "systems_dir": str(systems_dir),
        "summary": {
            "total_systems": len(system_reports),
            "barline_mismatch_systems": len(barline_mismatch_systems),
            "barline_mismatch_files": barline_mismatch_systems,
            "total_bars": len(bar_reports),
            "high_count": len(high_bars),
            "medium_count": len(med_bars),
            "ok_count": len(bar_reports) - len(high_bars) - len(med_bars),
            "shift_candidate_count": len(shift_bars),
            "high_bars": [b["bar"] for b in high_bars],
            "medium_bars": [b["bar"] for b in med_bars],
            "shift_candidate_bars": [b["bar"] for b in shift_bars],
        },
        "systems": system_reports,
        "bars": bar_reports,
    }


def _discover_album_tracks(album_dir: Path) -> list[tuple[Path, Path, Path, Path]]:
    """Find all track subdirectories containing systems/, analysis.json, and *_full.json."""
    tracks: list[tuple[Path, Path, Path, Path]] = []
    for d in sorted(album_dir.iterdir()):
        if not d.is_dir():
            continue
        sys_dir = d / "systems"
        analysis_path = d / "analysis.json"
        full_jsons = sorted(d.glob("*_full.json"))
        if sys_dir.is_dir() and analysis_path.is_file() and full_jsons:
            tracks.append((d, sys_dir, full_jsons[0], analysis_path))
    return tracks


def _guided_name_for_system(sys_file: str) -> str:
    stem = Path(sys_file).stem
    parts = stem.split("_")
    if len(parts) >= 2 and parts[0] == "sys" and parts[1].isdigit():
        return f"sys_{parts[1]}_guided.png"
    return f"{stem}_guided.png"


def _format_album_markdown(
    album_report: dict[str, Any],
    spot_checks: dict[str, dict[str, Any]] | None = None,
) -> str:
    lines: list[str] = []
    lines.append("# Crayons — Deterministic CV TAB-String Occupancy Audit Report")
    lines.append("")
    lines.append(
        "Generated by `src/pdf_tools/tab_string_guard.py` (exact 6-line skew- & bow-compensated TAB geometry "
        "+ vertical barline partitioning + per-string straddling-ink digit detection + adjacent count-swap check)."
    )
    lines.append("")

    tot = album_report["totals"]
    lines.append("## Executive Summary")
    lines.append("")
    lines.append(
        f"- **Total tracks audited**: {tot['tracks']} ({tot['total_systems']} systems, {tot['total_bars']} bars)"
    )
    lines.append(
        f"- **Barline geometry matches**: {tot['total_systems'] - tot['barline_mismatch_systems']}/{tot['total_systems']} systems (100.0%)"
        if tot["barline_mismatch_systems"] == 0
        else f"- **Barline geometry matches**: {tot['total_systems'] - tot['barline_mismatch_systems']}/{tot['total_systems']} systems"
    )
    for model_name in ("Gemini Neon", "Gemini Helium"):
        if model_name in tot["by_model"]:
            ms = tot["by_model"][model_name]
            lines.append(
                f"- **{model_name} ({ms['tracks']} tracks, {ms['bars']} bars)**: "
                f"**{ms['high']} HIGH** ({ms['high_rate_pct']:.2f}%), "
                f"{ms['medium']} MEDIUM, {ms['shift']} shift-candidates"
            )
    lines.append("")

    has_sc = bool(spot_checks)
    if has_sc:
        lines.append(
            "| Track | Model Used | Total Bars | High-Confidence Mismatches | Medium Flags | Shift-Candidate Bars | Verified Real String Errors (spot-checked) |"
        )
        lines.append("|---|---|---:|---:|---:|---:|---|")
    else:
        lines.append(
            "| Track | Model Used | Systems | Total Bars | Barline Mismatches | High-Confidence Mismatches | Medium Flags | Shift-Candidate Bars |"
        )
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|")

    for tr in album_report["tracks"]:
        s = tr["summary"]
        if has_sc:
            sc = (spot_checks or {}).get(tr["track_slug"], {})
            ver_txt = sc.get("summary_cell", "-")
            lines.append(
                f"| `{tr['track_slug']}` ({tr['title']}) | {tr['model_used']} | "
                f"{s['total_bars']} | **{s['high_count']}** | {s['medium_count']} | "
                f"{s['shift_candidate_count']} | {ver_txt} |"
            )
        else:
            lines.append(
                f"| `{tr['track_slug']}` ({tr['title']}) | {tr['model_used']} | "
                f"{s['total_systems']} | {s['total_bars']} | {s['barline_mismatch_systems']} | "
                f"**{s['high_count']}** | {s['medium_count']} | {s['shift_candidate_count']} |"
            )
    lines.append("")

    if has_sc:
        lines.append("## Visual Spot-Check Verification Notes")
        lines.append("")
        for tr in album_report["tracks"]:
            sc = (spot_checks or {}).get(tr["track_slug"])
            if sc and sc.get("notes"):
                lines.append(f"- **`{tr['track_slug']}` ({tr['model_used']})**: {sc['notes']}")
        lines.append("")

    lines.append("## Per-Track Flagged Bars (HIGH & MEDIUM)")
    lines.append("")
    for tr in album_report["tracks"]:
        s = tr["summary"]
        lines.append(
            f"### `{tr['track_slug']}` — {tr['title']} ({tr['model_used']}) "
            f"[{s['high_count']} HIGH / {s['medium_count']} MEDIUM / {s['total_bars']} bars]"
        )
        lines.append("")
        flagged = [b for b in tr["bars"] if b["severity"] != "OK"]
        if not flagged:
            lines.append("All bars passed deterministic TAB-string occupancy checks (`0 HIGH`, `0 MEDIUM`).")
            lines.append("")
            continue

        guided_dir = Path(tr["systems_dir"]).parent / "systems_guided"
        has_guided = guided_dir.is_dir()

        if has_guided:
            lines.append(
                "| Bar | Sev | System PNG | Guided PNG | Categories | Scan Strings | JSON Attack Strings | Extra JSON | Missing JSON | Shift Hint |"
            )
            lines.append("|---:|---|---|---|---|---|---|---|---|---|")
        else:
            lines.append(
                "| Bar | Sev | System PNG | Categories | Scan Strings | JSON Attack Strings | Extra JSON | Missing JSON | Shift Hint |"
            )
            lines.append("|---:|---|---|---|---|---|---|---|---|")

        for b in flagged:
            cats = ", ".join(b["categories"])
            scan_s = ",".join(str(x) for x in b["detected_strings"]) or "-"
            json_s = ",".join(str(x) for x in b["json_attack_strings"]) or "-"
            extra_s = ",".join(str(x) for x in b["extra_json_strings"]) or "-"
            miss_s = ",".join(str(x) for x in b["missing_json_strings"]) or "-"
            sh = b.get("shift") or {}
            if sh.get("is_shift_candidate"):
                sh_txt = f"{sh['recommended_delta']:+d}"
                if sh.get("partial_shift_detail"):
                    sh_txt += f" ({sh['partial_shift_detail']})"
            else:
                sh_txt = "-"
            sys_rel = Path(b["system_path"]).as_posix()
            if has_guided:
                g_name = _guided_name_for_system(b["system_file"])
                g_rel = (guided_dir / g_name).as_posix()
                lines.append(
                    f"| m.{b['bar']} | **{b['severity']}** | `{sys_rel}` | `{g_rel}` | {cats} | "
                    f"`{scan_s}` | `{json_s}` | `{extra_s}` | `{miss_s}` | {sh_txt} |"
                )
            else:
                lines.append(
                    f"| m.{b['bar']} | **{b['severity']}** | `{sys_rel}` | {cats} | "
                    f"`{scan_s}` | `{json_s}` | `{extra_s}` | `{miss_s}` | {sh_txt} |"
                )
        lines.append("")

    return "\n".join(lines)


def audit_album(
    album_dir: str | Path,
    out_json: str | Path,
    out_md: str | Path,
    spot_checks: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Audit all tracks under album_dir and write JSON + Markdown reports."""
    album_dir = Path(album_dir)
    tracks_spec = _discover_album_tracks(album_dir)
    track_reports: list[dict[str, Any]] = []

    by_model: dict[str, dict[str, Any]] = {}
    total_systems = 0
    total_bars = 0
    total_high = 0
    total_med = 0
    total_shift = 0
    total_bl_mismatch = 0

    for track_dir, sys_dir, full_json, analysis_json in tracks_spec:
        tr = audit_track(
            systems_dir=sys_dir,
            score_json_path=full_json,
            analysis_path=analysis_json,
            track_slug=track_dir.name,
        )
        track_reports.append(tr)
        s = tr["summary"]
        total_systems += s["total_systems"]
        total_bars += s["total_bars"]
        total_high += s["high_count"]
        total_med += s["medium_count"]
        total_shift += s["shift_candidate_count"]
        total_bl_mismatch += s["barline_mismatch_systems"]

        m = tr["model_used"]
        if m not in by_model:
            by_model[m] = {"tracks": 0, "bars": 0, "high": 0, "medium": 0, "shift": 0}
        by_model[m]["tracks"] += 1
        by_model[m]["bars"] += s["total_bars"]
        by_model[m]["high"] += s["high_count"]
        by_model[m]["medium"] += s["medium_count"]
        by_model[m]["shift"] += s["shift_candidate_count"]

    for m, stats in by_model.items():
        stats["high_rate_pct"] = (
            round(100.0 * stats["high"] / stats["bars"], 2) if stats["bars"] else 0.0
        )

    album_report: dict[str, Any] = {
        "album_dir": str(album_dir),
        "totals": {
            "tracks": len(track_reports),
            "total_systems": total_systems,
            "barline_mismatch_systems": total_bl_mismatch,
            "total_bars": total_bars,
            "high_count": total_high,
            "medium_count": total_med,
            "shift_candidate_count": total_shift,
            "by_model": by_model,
        },
        "tracks": track_reports,
    }
    if spot_checks:
        album_report["spot_checks"] = spot_checks

    out_json_p = Path(out_json)
    out_json_p.parent.mkdir(parents=True, exist_ok=True)
    out_json_p.write_text(json.dumps(album_report, ensure_ascii=False, indent=2), encoding="utf-8")

    out_md_p = Path(out_md)
    out_md_p.parent.mkdir(parents=True, exist_ok=True)
    out_md_p.write_text(_format_album_markdown(album_report, spot_checks=spot_checks), encoding="utf-8")

    return album_report


def generate_guided_dir(
    systems_dir: str | Path,
    out_dir: str | Path,
    analysis_path: str | Path | None = None,
) -> dict[str, Any]:
    """Generate color-coded string-guided PNGs for every sys_*.png in systems_dir."""
    systems_dir = Path(systems_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    analysis_data: dict[str, Any] | None = None
    sys_meta_by_file: dict[str, dict[str, Any]] = {}
    if analysis_path is not None and Path(analysis_path).is_file():
        analysis_data = json.loads(Path(analysis_path).read_text(encoding="utf-8"))
        for entry in _load_analysis_systems(Path(analysis_path)):
            sys_meta_by_file[entry["file"]] = entry

    pngs = sorted(systems_dir.glob("sys_*.png"))
    results: list[dict[str, Any]] = []
    for png in pngs:
        meta = sys_meta_by_file.get(png.name)
        bar_count = int(meta["bar_count"]) if meta and "bar_count" in meta else None
        bar_start = int(meta["bar_start"]) if meta and "bar_start" in meta else None
        disp_offset = _resolve_display_bar_offset(analysis_data, meta)

        parts = png.stem.split("_")
        if len(parts) >= 2 and parts[0] == "sys" and parts[1].isdigit():
            out_name = f"sys_{parts[1]}_guided.png"
        else:
            out_name = f"{png.stem}_guided.png"
        out_path = out_dir / out_name

        geom = render_guided_system(
            image_path=png,
            out_path=out_path,
            expected_bar_count=bar_count,
            bar_start=bar_start,
            display_bar_offset=disp_offset,
        )
        results.append(
            {
                "source": png.name,
                "guided": out_name,
                "dy": geom.dy,
                "spacing_std": geom.spacing_std,
                "skew_deg": geom.skew_deg,
                "barline_count_match": geom.barline_count_match,
                "display_bar_offset": disp_offset,
                "warnings": geom.warnings,
            }
        )

    manifest = {
        "systems_dir": str(systems_dir),
        "out_dir": str(out_dir),
        "count": len(results),
        "systems": results,
    }
    (out_dir / "guided_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


# ---------------------------------------------------------------------------
# 5. 1-Bar Zoomed Color + Vertical Alignment Guide Generator (`bars-guide`)
# ---------------------------------------------------------------------------


def _parse_bars_filter(bars_spec: str | None) -> set[int] | None:
    """Parse comma-separated bar numbers/ranges like '1,5,10-15' into a set of ints."""
    if not bars_spec:
        return None
    out: set[int] = set()
    for token in bars_spec.split(","):
        tok = token.strip()
        if not tok:
            continue
        if "-" in tok:
            a_s, b_s = tok.split("-", 1)
            a, b = int(a_s.strip()), int(b_s.strip())
            for k in range(min(a, b), max(a, b) + 1):
                out.add(k)
        else:
            out.add(int(tok))
    return out


def _resolve_bar_meters_from_analysis(analysis_data: dict[str, Any] | None) -> dict[int, str]:
    """Build {json_bar_num: time_signature_str} map from analysis.json if available."""
    if not isinstance(analysis_data, dict):
        return {}
    ms = analysis_data.get("musical_setup")
    if not isinstance(ms, dict):
        return {}
    default_ts = str(ms.get("time_signature", "4/4"))
    changes: dict[int, str] = {}
    for ch in ms.get("time_signature_changes") or []:
        if not isinstance(ch, dict):
            continue
        bnum = ch.get("json_bar", ch.get("bar"))
        ts = ch.get("time_signature")
        if bnum is not None and ts:
            changes[int(bnum)] = str(ts)
    # Expand across all bars in systems_map
    smap = analysis_data.get("systems_map") or []
    max_bar = max((int(e.get("bar_end", 0)) for e in smap if isinstance(e, dict)), default=0)
    meters: dict[int, str] = {}
    cur = default_ts
    for b in range(1, max_bar + 1):
        if b in changes:
            cur = changes[b]
        meters[b] = cur
    return meters


def render_guided_bar(
    image_path: str | Path,
    out_path: str | Path,
    geom: TabGeometry,
    measure: MeasureSpan,
    display_bar_offset: int = 0,
    time_signature: str | None = None,
    zoom: float = 1.5,
) -> dict[str, Any]:
    """Render a 1-bar zoomed color-coded PNG with vertical TAB-to-treble alignment lines.

    Features:
      - High-res single-bar crop (treble staff + 6 colored TAB lines together)
      - Bold 1..6 color badges on BOTH left and right margins
      - Deterministic faint vertical alignment lines drawn from CV-detected TAB digit x-centers
        straight UP through the treble staff so models can trace exact rhythm/stem alignment
      - Optional subtle approximate beat ruler in the top header strip
      - Deterministic CV per-string digit blob checklist in the bottom footer strip
    """
    image_path = Path(image_path)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    base_rgb = Image.open(image_path).convert("RGB")
    gray = np.asarray(base_rgb.convert("L"))
    h, w = gray.shape
    dy = geom.dy

    blobs_by_s, _ = detect_measure_string_blobs(gray, geom, measure)
    margin_m = max(6, int(round(0.30 * dy)))
    x_a = measure.x_start + margin_m
    if measure.tab_clef_end_x is not None:
        x_a = max(x_a, measure.tab_clef_end_x)
    x_b = measure.x_end - margin_m
    onset_cols = _cluster_onset_columns(blobs_by_s, dy, x_a, x_b)

    # Crop around this single measure with generous context around left/right barlines,
    # and auto-expand the right edge when wide annotations above the treble staff overhang
    # past the right barline (e.g. Chinese playing notes at the end of a system).
    ctx_pad = max(32, int(round(1.25 * dy)))
    right_pad_ctx = ctx_pad
    is_last_bar = measure.local_index >= (len(geom.measures) - 1)
    top_text_y = max(1, int(round(geom.y_at(1, measure.x_end) - 4.0 * dy)))
    if measure.x_end < w and top_text_y > 4:
        max_right_scan = w if is_last_bar else min(w, measure.x_end + int(round(2.5 * dy)))
        top_over_dark = gray[:top_text_y, measure.x_end : max_right_scan] < 192
        xs_over = np.where(top_over_dark.any(axis=0))[0]
        if xs_over.size > 0:
            overhang = int(xs_over[-1]) + 1
            right_pad_ctx = max(right_pad_ctx, overhang + max(14, int(round(0.50 * dy))))
    crop_x0 = max(0, measure.x_start - ctx_pad)
    crop_x1 = min(w, measure.x_end + right_pad_ctx)
    crop_w = max(1, crop_x1 - crop_x0)

    # Tint the 6 TAB lines on the cropped RGB patch first
    sub_rgb = np.asarray(base_rgb.crop((crop_x0, 0, crop_x1, h)), dtype=np.float32)
    sub_gray = gray[:, crop_x0:crop_x1]
    ribbon_half = max(3, int(round(0.24 * dy)))
    core_half = 1
    xs_local = np.arange(0, crop_w, dtype=np.int32)
    xs_abs = xs_local + crop_x0
    in_staff = (xs_abs >= geom.x_left) & (xs_abs <= geom.x_right)
    ink_keep = np.clip((sub_gray.astype(np.float32) - 85.0) / 110.0, 0.08, 1.0)

    out_arr = sub_rgb.copy()
    for s in range(1, 7):
        color = np.array(STRING_COLORS_RGB[s], dtype=np.float32)
        y_center = np.rint(geom.intercepts[s - 1] + geom.slope * xs_abs).astype(np.int32)
        for dy_off in range(-ribbon_half, ribbon_half + 1):
            ys_row = y_center + dy_off
            valid = in_staff & (ys_row >= 0) & (ys_row < h)
            vx = xs_local[valid]
            vy = ys_row[valid]
            base_alpha = 0.34 if abs(dy_off) <= core_half else 0.17
            alpha = (base_alpha * ink_keep[vy, vx])[:, None]
            out_arr[vy, vx, :] = out_arr[vy, vx, :] * (1.0 - alpha) + color[None, :] * alpha

    tinted_crop = Image.fromarray(np.clip(out_arr, 0, 255).astype(np.uint8), mode="RGB")

    # Apply crisp zoom scaling
    eff_zoom = max(1.0, min(2.5, float(zoom)))
    z_w = int(round(crop_w * eff_zoom))
    z_h = int(round(h * eff_zoom))
    if abs(eff_zoom - 1.0) > 1e-3:
        tinted_crop = tinted_crop.resize((z_w, z_h), Image.Resampling.LANCZOS)

    dy_z = dy * eff_zoom
    left_pad = max(56, int(round(2.1 * dy_z)))
    right_pad = max(56, int(round(2.1 * dy_z)))
    top_pad = max(62, int(round(2.0 * dy_z)))
    bot_pad = max(48, int(round(1.6 * dy_z)))

    final_w = z_w + left_pad + right_pad
    final_h = z_h + top_pad + bot_pad
    canvas = Image.new("RGB", (final_w, final_h), (255, 255, 255))
    canvas.paste(tinted_crop, (left_pad, top_pad))
    canvas_rgba = canvas.convert("RGBA")
    overlay = Image.new("RGBA", (final_w, final_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Header & footer backgrounds
    draw.rectangle([0, 0, final_w, top_pad - 1], fill=(248, 250, 252, 255))
    draw.line([(0, top_pad - 1), (final_w, top_pad - 1)], fill=(203, 213, 225, 255), width=2)
    draw.rectangle([0, top_pad + z_h, final_w, final_h], fill=(248, 250, 252, 255))
    draw.line([(0, top_pad + z_h), (final_w, top_pad + z_h)], fill=(203, 213, 225, 255), width=2)

    # Vertical alignment lines from each CV-detected TAB onset column UP through the treble staff
    tab_top_y = int(round(geom.y_at(1, 0.5 * (measure.x_start + measure.x_end)) * eff_zoom)) + top_pad
    tab_bot_y = int(round(geom.y_at(6, 0.5 * (measure.x_start + measure.x_end)) * eff_zoom)) + top_pad
    align_top_y = top_pad + max(6, int(round(0.15 * dy_z)))
    align_bot_y = min(top_pad + z_h - 4, tab_bot_y + int(round(0.45 * dy_z)))

    col_font = _load_font(max(11, int(round(0.45 * dy_z))), bold=True)
    for col_idx, col in enumerate(onset_cols, start=1):
        cx = left_pad + int(round((col["x_center"] - crop_x0) * eff_zoom))
        # Dashed faint vertical alignment line from treble top down through TAB
        y_cur = align_top_y
        dash_len = max(6, int(round(0.22 * dy_z)))
        gap_len = max(4, int(round(0.14 * dy_z)))
        while y_cur < align_bot_y:
            y_end_d = min(align_bot_y, y_cur + dash_len)
            draw.line([(cx, y_cur), (cx, y_end_d)], fill=(30, 136, 229, 95), width=max(1, int(round(eff_zoom))))
            y_cur += dash_len + gap_len
        # Small column index tag right below top header line
        draw.text((cx, top_pad + 10), str(col_idx), fill=(30, 136, 229, 170), font=col_font, anchor="mm")
        # Small subtle dot on each string where this onset column has a detected blob
        for s in col["strings"]:
            sy = top_pad + int(round(geom.y_at(s, col["x_center"]) * eff_zoom))
            rgb = STRING_COLORS_RGB[s]
            r_dot = max(3, int(round(0.10 * dy_z)))
            draw.ellipse([cx - r_dot, sy - r_dot, cx + r_dot, sy + r_dot], outline=(*rgb, 150), width=1)

    # Top header badge + optional approximate beat visual ruler
    bar_label = _format_bar_badge(measure.bar_number, measure.local_index, display_bar_offset=display_bar_offset)
    title_txt = f"{bar_label}  [{time_signature}]" if time_signature else bar_label
    hdr_font = _load_font(max(16, int(round(0.62 * dy_z))), bold=True)
    draw.text((16, int(round(top_pad * 0.34))), title_txt, fill=(15, 23, 42, 255), font=hdr_font, anchor="lm")

    # Subtle approximate beat-division visual ruler (clearly marked approximate!)
    beat_count = 4
    if time_signature and "/" in time_signature:
        try:
            num, den, _ = parse_time_signature(time_signature)
            beat_count = num if den <= 4 else (num // 3 if num % 3 == 0 else num)
            beat_count = max(1, min(12, beat_count))
        except ValueError:
            beat_count = 4

    ruler_x0 = left_pad + int(round((x_a - crop_x0) * eff_zoom))
    ruler_x1 = left_pad + int(round((x_b - crop_x0) * eff_zoom))
    ruler_y = int(round(top_pad * 0.76))
    ruler_font = _load_font(max(11, int(round(0.38 * dy_z))), bold=False)
    if ruler_x1 > ruler_x0 + 40:
        draw.line([(ruler_x0, ruler_y), (ruler_x1, ruler_y)], fill=(148, 163, 184, 190), width=1)
        for bi in range(beat_count):
            bx = ruler_x0 + int(round((bi / float(beat_count)) * (ruler_x1 - ruler_x0)))
            draw.line([(bx, ruler_y - 5), (bx, ruler_y + 5)], fill=(100, 116, 139, 210), width=2)
            draw.text((bx + 4, ruler_y - 2), f"b{bi + 1}", fill=(100, 116, 139, 220), font=ruler_font, anchor="lb")
        draw.text(
            (final_w - 14, int(round(top_pad * 0.34))),
            "approx visual grid | blue lines = CV TAB x-onsets",
            fill=(100, 116, 139, 220),
            font=ruler_font,
            anchor="rm",
        )

    # Bold 1..6 color badges on BOTH left and right margins
    badge_r = max(10, int(round(0.42 * dy_z)))
    badge_font = _load_font(max(14, int(round(0.68 * dy_z))), bold=True)
    left_cx = left_pad // 2
    right_cx = final_w - (right_pad // 2)
    for s in range(1, 7):
        rgb = STRING_COLORS_RGB[s]
        yl = top_pad + int(round(geom.y_at(s, max(geom.x_left, crop_x0)) * eff_zoom))
        yr = top_pad + int(round(geom.y_at(s, min(geom.x_right, crop_x1 - 1)) * eff_zoom))
        draw.line([(left_cx + badge_r + 2, yl), (left_pad, yl)], fill=(*rgb, 170), width=2)
        draw.line([(left_pad + z_w, yr), (right_cx - badge_r - 2, yr)], fill=(*rgb, 170), width=2)
        for cx, cy in ((left_cx, yl), (right_cx, yr)):
            draw.rounded_rectangle(
                [cx - badge_r, cy - badge_r, cx + badge_r, cy + badge_r],
                radius=5,
                fill=(*rgb, 240),
                outline=(255, 255, 255, 245),
                width=1,
            )
            draw.text((cx, cy), str(s), fill=(255, 255, 255, 255), font=badge_font, anchor="mm")

    # Footer strip: deterministic CV per-string digit summary checklist
    parts_summary = [f"s{s}:{len(blobs_by_s[s])}" for s in range(1, 7) if len(blobs_by_s[s]) > 0]
    total_blobs = sum(len(blobs_by_s[s]) for s in range(1, 7))
    summary_str = "  ".join(parts_summary) if parts_summary else "(none / empty or tied bar)"
    footer_txt = f"CV blobs: {summary_str}   |   total={total_blobs}  onset_cols={len(onset_cols)}"
    foot_font = _load_font(max(13, int(round(0.48 * dy_z))), bold=True)
    draw.text(
        (16, top_pad + z_h + bot_pad // 2),
        footer_txt,
        fill=(30, 41, 59, 250),
        font=foot_font,
        anchor="lm",
    )

    final_img = Image.alpha_composite(canvas_rgba, overlay).convert("RGB")
    final_img.save(str(out_path))

    return {
        "bar": measure.bar_number,
        "display_label": bar_label,
        "source_system": image_path.name,
        "out_path": str(out_path),
        "blob_counts_by_string": {str(s): len(blobs_by_s[s]) for s in range(1, 7)},
        "onset_column_count": len(onset_cols),
        "onset_columns_x_norm": [c["x_norm"] for c in onset_cols],
    }


def generate_bars_guided_dir(
    systems_dir: str | Path,
    out_dir: str | Path,
    analysis_path: str | Path | None = None,
    bars_filter: set[int] | None = None,
    zoom: float = 1.5,
) -> dict[str, Any]:
    """Generate 1-bar zoomed color + vertical-alignment PNGs (`bar_NNN.png`) for all or selected bars."""
    systems_dir = Path(systems_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    analysis_data: dict[str, Any] | None = None
    sys_meta_by_file: dict[str, dict[str, Any]] = {}
    if analysis_path is not None and Path(analysis_path).is_file():
        analysis_data = json.loads(Path(analysis_path).read_text(encoding="utf-8"))
        for entry in _load_analysis_systems(Path(analysis_path)):
            sys_meta_by_file[entry["file"]] = entry

    bar_meters = _resolve_bar_meters_from_analysis(analysis_data)
    pngs = sorted(systems_dir.glob("sys_*.png"))
    bar_entries: list[dict[str, Any]] = []
    running_bar = 1

    for png in pngs:
        meta = sys_meta_by_file.get(png.name)
        bar_count = int(meta["bar_count"]) if meta and "bar_count" in meta else None
        bar_start = int(meta["bar_start"]) if meta and "bar_start" in meta else running_bar
        disp_offset = _resolve_display_bar_offset(analysis_data, meta)

        geom = detect_tab_geometry(png, expected_bar_count=bar_count, bar_start=bar_start)
        for m in geom.measures:
            bnum = m.bar_number if m.bar_number is not None else (bar_start + m.local_index)
            if bars_filter is not None and bnum not in bars_filter:
                continue
            out_path = out_dir / f"bar_{bnum:03d}.png"
            m_eff = MeasureSpan(
                local_index=m.local_index,
                bar_number=bnum,
                x_start=m.x_start,
                x_end=m.x_end,
                tab_clef_end_x=m.tab_clef_end_x,
            )
            info = render_guided_bar(
                image_path=png,
                out_path=out_path,
                geom=geom,
                measure=m_eff,
                display_bar_offset=disp_offset,
                time_signature=bar_meters.get(bnum),
                zoom=zoom,
            )
            bar_entries.append(info)
        running_bar = bar_start + len(geom.measures)

    manifest = {
        "systems_dir": str(systems_dir),
        "out_dir": str(out_dir),
        "count": len(bar_entries),
        "zoom": zoom,
        "bars": bar_entries,
    }
    (out_dir / "bars_guided_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Deterministic CV TAB-string geometry, color-coded guided crops, 1-bar zoomed guides, and ink/cluster auditor."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_guide = sub.add_parser("guide", help="Generate color-coded string-guided PNGs for a systems dir.")
    p_guide.add_argument("--systems-dir", required=True, help="Directory containing sys_*.png files")
    p_guide.add_argument("--out-dir", required=True, help="Output directory for sys_*_guided.png files")
    p_guide.add_argument("--analysis", default=None, help="Optional analysis.json for bar counts & numbers")

    p_bars = sub.add_parser(
        "bars-guide",
        help="Generate 1-bar zoomed color-coded PNGs with TAB-to-treble vertical alignment lines.",
    )
    p_bars.add_argument("--systems-dir", required=True, help="Directory containing sys_*.png files")
    p_bars.add_argument("--out-dir", required=True, help="Output directory for bar_NNN.png files")
    p_bars.add_argument("--analysis", default=None, help="Optional analysis.json for bar counts, display_bar_start & meters")
    p_bars.add_argument("--bars", default=None, help="Optional comma/range filter of 1-based bar numbers (e.g. '1,6,10-15')")
    p_bars.add_argument("--zoom", type=float, default=1.5, help="Zoom scale factor (default: 1.5)")

    p_audit = sub.add_parser("audit", help="Audit a single track's *_full.json against system PNGs.")
    p_audit.add_argument("--systems-dir", required=True)
    p_audit.add_argument("--score-json", required=True)
    p_audit.add_argument("--analysis", required=True)
    p_audit.add_argument("--out-json", required=True)

    p_album = sub.add_parser("audit-album", help="Audit all tracks in an album directory.")
    p_album.add_argument("--album-dir", required=True)
    p_album.add_argument("--out-json", required=True)
    p_album.add_argument("--out-md", required=True)

    args = parser.parse_args()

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
    elif args.command == "bars-guide":
        bars_filter = _parse_bars_filter(args.bars)
        manifest = generate_bars_guided_dir(
            systems_dir=args.systems_dir,
            out_dir=args.out_dir,
            analysis_path=args.analysis,
            bars_filter=bars_filter,
            zoom=args.zoom,
        )
        print(
            f"Generated {manifest['count']} 1-bar guided PNGs -> {Path(args.out_dir).resolve()}"
        )
    elif args.command == "audit":
        report = audit_track(
            systems_dir=args.systems_dir,
            score_json_path=args.score_json,
            analysis_path=args.analysis,
        )
        out_p = Path(args.out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        s = report["summary"]
        print(
            f"Audited {report['track_slug']} ({report['model_used']}): "
            f"{s['total_bars']} bars | HIGH={s['high_count']} MEDIUM={s['medium_count']} "
            f"SHIFT={s['shift_candidate_count']} | barline_mismatches={s['barline_mismatch_systems']}"
        )
    elif args.command == "audit-album":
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
        for tr in report["tracks"]:
            s = tr["summary"]
            print(
                f"  {tr['track_slug']:28s} [{tr['model_used']:13s}] "
                f"bars={s['total_bars']:3d}  HIGH={s['high_count']:2d}  MED={s['medium_count']:2d}  "
                f"SHIFT={s['shift_candidate_count']:2d}  bl_err={s['barline_mismatch_systems']}"
            )


if __name__ == "__main__":
    main()
