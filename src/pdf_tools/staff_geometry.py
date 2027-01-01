# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Stateless 6-line TAB staff geometry, barline detection, and bar badge formatting.

Supports optional PyMuPDF vector extraction when ``systems_manifest.json`` provides
``source_pdf`` and ``page_width_px``/``page_height_px``, falling back seamlessly to
deterministic raster geometry via ``cv_primitives``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from src.pdf_tools.cv_primitives import (
    binarize_ink,
    bridge_runs_1d,
    estimate_skew_slope,
    find_runs_1d,
    keep_horizontal_runs,
    longest_bridged_run,
    shear_ink,
)

try:
    import pymupdf  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - optional dependency
    pymupdf = None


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


# ---------------------------------------------------------------------------
# Shared bar badge / display offset helpers (used by guide, auditor, feedback)
# ---------------------------------------------------------------------------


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


def load_analysis_systems(analysis_path: Path) -> list[dict[str, Any]]:
    data = json.loads(analysis_path.read_text(encoding="utf-8"))
    smap = data.get("systems_map")
    if not isinstance(smap, list):
        raise ValueError(f"analysis.json missing list 'systems_map': {analysis_path}")
    return smap


# ---------------------------------------------------------------------------
# Raster 6-line TAB & barline detection
# ---------------------------------------------------------------------------


def _detect_tab_lines_coarse(
    gray: np.ndarray,
) -> tuple[list[float], int, int, float, list[str]]:
    """Detect approximate 6 TAB line y-centers (at x=w/2), [x_left, x_right], and initial slope."""
    h, w = gray.shape
    warnings: list[str] = []
    ink = binarize_ink(gray, 192)

    # Estimate skew primarily on lower 75% of the system (treble + TAB area, avoiding tall headers)
    slope = estimate_skew_slope(
        ink[int(h * 0.25) :, :],
        min_height_px=160,
        min_width_px=320,
        energy_power=3,
        max_deg=2.2,
        fine_step=0.03,
    )
    sheared = shear_ink(ink, slope)

    min_horiz_seg = max(12, int(round(w * 0.008)))
    horiz = keep_horizontal_runs(sheared, min_run_len=min_horiz_seg)

    row_counts = horiz.sum(axis=1)
    min_ink_px = max(80, int(round(w * 0.08)))
    raw_runs = find_runs_1d(row_counts >= min_ink_px)

    max_line_thick = max(10, int(round(h * 0.018)))
    bridge_gap = max(55, int(round(w * 0.055)))
    min_span = max(200, int(round(w * 0.14)))

    line_cands: list[tuple[float, int, int]] = []  # (y_center, x0, x1)
    for y0, y1 in raw_runs:
        if (y1 - y0 + 1) > max_line_thick:
            continue
        band_ink = np.any(horiz[y0 : y1 + 1, :], axis=0)
        span, lx0, lx1 = longest_bridged_run(band_ink, max_gap=bridge_gap)
        if span < min_span:
            continue
        density = float(band_ink[lx0 : lx1 + 1].mean())
        if density < 0.28:
            continue
        weights = row_counts[y0 : y1 + 1].astype(np.float64)
        ys_idx = np.arange(y0, y1 + 1, dtype=np.float64)
        yc = float(np.sum(ys_idx * weights) / np.sum(weights))
        line_cands.append((yc, lx0, lx1))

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
                    grp.append(line_cands[j])
                    j += 1
                else:
                    break
        if len(grp) >= 4:
            groups.append(grp)
            i = j
        else:
            i += 1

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
        if ys[0] >= 0.45 * h:
            score += 100.0
        score += (ys[0] / float(h)) * 80.0
        if score > best_score:
            best_score = score
            best_grp = grp

    if best_grp is None:
        raise ValueError(f"Could not detect 6-line TAB staff (found {len(groups)} staff groups)")

    ys = [g[0] for g in best_grp]
    raw_diffs = np.diff(ys)
    sp = float(np.median(raw_diffs))
    est_count = int(round((ys[-1] - ys[0]) / sp)) + 1

    if est_count == 6 and len(ys) == 6:
        six_ys = ys
    elif est_count == 6 and len(ys) < 6:
        six_ys = [ys[0] + k * ((ys[-1] - ys[0]) / 5.0) for k in range(6)]
        warnings.append(f"Interpolated missing TAB line(s) (detected {len(ys)}/6 coarse lines)")
    elif est_count == 5:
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
    ink = binarize_ink(gray, 192)
    horiz = keep_horizontal_runs(ink, min_run_len=14)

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
            r0 = max(0, peak_rel - 2)
            r1 = min(y_hi - y_lo, peak_rel + 3)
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

    search_l = max(0, x_left - 45)
    search_r = min(w - 1, x_right + 45)
    xs = np.arange(search_l, search_r + 1)
    active_lines = np.zeros(xs.size, dtype=np.int32)
    for s in range(6):
        ys_s = np.rint(intercepts[s] + refined_slope * xs).astype(np.int32)
        ys_s = np.clip(ys_s, 2, h - 3)
        has_line = (
            (gray[ys_s - 2, xs] < 192)
            | (gray[ys_s - 1, xs] < 192)
            | (gray[ys_s, xs] < 192)
            | (gray[ys_s + 1, xs] < 192)
            | (gray[ys_s + 2, xs] < 192)
        )
        active_lines += has_line.astype(np.int32)

    staff_cols = active_lines >= 4
    runs = find_runs_1d(staff_cols)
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
    """Detect the 5-line treble staff above the 6-line TAB staff for grand-staff barline validation."""
    h, w = gray.shape
    x_mid = 0.5 * (x_left + x_right)
    tab_top_mid = intercepts[0] + slope * x_mid
    upper_limit = int(round(tab_top_mid - 0.9 * dy))
    if upper_limit < int(round(2.5 * dy)):
        return None

    upper_gray = gray[:upper_limit, :]
    ink = binarize_ink(upper_gray, 192)
    sheared = shear_ink(ink, slope)
    min_horiz_seg = max(12, int(round(w * 0.008)))
    horiz = keep_horizontal_runs(sheared, min_run_len=min_horiz_seg)

    staff_w = max(1, x_right - x_left)
    row_counts = horiz[:, max(0, x_left - 10) : min(w, x_right + 10)].sum(axis=1)
    min_ink_px = max(60, int(round(staff_w * 0.18)))
    raw_runs = find_runs_1d(row_counts >= min_ink_px)

    max_thick = max(8, int(round(dy * 0.35)))
    bridge_gap = max(45, int(round(staff_w * 0.06)))
    min_span = max(120, int(round(staff_w * 0.45)))

    cands: list[float] = []
    for y0, y1 in raw_runs:
        if (y1 - y0 + 1) > max_thick:
            continue
        band = np.any(horiz[y0 : y1 + 1, max(0, x_left - 10) : min(w, x_right + 10)], axis=0)
        span, lx0, lx1 = longest_bridged_run(band, max_gap=bridge_gap)
        if span < min_span:
            continue
        if float(band[lx0 : lx1 + 1].mean()) < 0.25:
            continue
        wts = row_counts[y0 : y1 + 1].astype(np.float64)
        ys_idx = np.arange(y0, y1 + 1, dtype=np.float64)
        cands.append(float(np.sum(ys_idx * wts) / np.sum(wts)))

    if len(cands) < 4:
        return None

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
                score = 100.0 - sub_var * 5.0 + (sub_best[-1] / float(max(1, upper_limit))) * 40.0
                if score > best_score:
                    best_score = score
                    best_grp = sub_best
            i = j
        else:
            i += 1

    if best_grp is None:
        return None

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
    """Detect vertical barlines spanning all 5 inter-line gaps of the 6-line TAB staff."""
    h, w = gray.shape
    warnings: list[str] = []

    search_l = max(2, x_left - 8)
    search_r = min(w - 3, x_right + 8)
    gap_pad = max(3, int(round(0.14 * dy)))

    xs_all = np.arange(search_l, search_r + 1, dtype=np.int32)
    n_cols = xs_all.size
    dark_raw = gray < 192
    dark_3 = dark_raw.copy()
    dark_3[:, 1:] |= dark_raw[:, :-1]
    dark_3[:, :-1] |= dark_raw[:, 1:]

    y_mid_arr = 0.5 * (intercepts[0] + intercepts[5]) + slope * xs_all
    gap_covs_mat = np.zeros((5, n_cols), dtype=np.float32)

    for g in range(5):
        y_top_base = intercepts[g] + slope * xs_all
        gap_h = max(1, int(np.floor(dy)) - 2 * gap_pad)
        rel_offsets = np.arange(gap_pad, gap_pad + gap_h, dtype=np.int32)[:, None]
        row_ys = np.clip(np.rint(y_top_base[None, :]).astype(np.int32) + rel_offsets, 0, h - 1)
        col_xs = np.clip(
            np.rint(xs_all[None, :] - slope * (row_ys - y_mid_arr[None, :])).astype(np.int32),
            0,
            w - 1,
        )
        gap_covs_mat[g] = dark_3[row_ys, col_xs].mean(axis=0)

    u_offsets = np.arange(-36, -7, dtype=np.int32)[:, None]
    u_ys = np.clip(np.rint(intercepts[0] + slope * xs_all)[None, :].astype(np.int32) + u_offsets, 0, h - 1)
    u_xs = np.clip(
        np.rint(xs_all[None, :] - slope * (u_ys - y_mid_arr[None, :])).astype(np.int32),
        0,
        w - 1,
    )
    upper_cov_arr = dark_3[u_ys, u_xs].mean(axis=0)

    treble_cov_arr = np.ones(n_cols, dtype=np.float32)
    treble_min_gap_arr = np.ones(n_cols, dtype=np.float32)
    has_treble = treble_bounds is not None
    if treble_bounds is not None:
        t_top_a, _t_bot_a, t_dy = treble_bounds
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

    edge_tol = max(25, int(round(1.3 * dy)))
    if not clusters or clusters[0].x_left > x_left + edge_tol:
        clusters.insert(0, BarlineSpan(x_left, x_left, float(x_left), 0.0, 0.0, 0.0, 0.0))
    if not clusters or clusters[-1].x_right < x_right - edge_tol:
        clusters.append(BarlineSpan(x_right, x_right, float(x_right), 0.0, 0.0, 0.0, 0.0))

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

    if expected_bar_count is not None and (len(clusters) - 1) > expected_bar_count:
        filtered = [clusters[0]] + [c for c in clusters[1:-1] if c.upper_cov >= 0.55] + [clusters[-1]]
        if (len(filtered) - 1) == expected_bar_count:
            clusters = filtered
            warnings.append("Filtered non-spanning internal vertical artifact using inter-staff continuity")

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
    """Detect the 'T A B' clef block near the left edge of measure 0, if present."""
    x_scan_start = mx0 + max(4, int(round(0.20 * dy)))
    x_scan_end = min(mx1 - 10, mx0 + int(round(4.2 * dy)))
    if x_scan_end <= x_scan_start + 12:
        return None

    gap_pad = max(3, int(round(0.14 * dy)))
    col_ink_count = np.zeros(x_scan_end - x_scan_start, dtype=np.int32)

    for idx, x in enumerate(range(x_scan_start, x_scan_end)):
        ys = [intercepts[s] + slope * x for s in range(6)]
        total_dark = 0
        for g in range(5):
            y_lo = int(np.ceil(ys[g])) + gap_pad
            y_hi = int(np.floor(ys[g + 1])) - gap_pad
            if y_hi < y_lo:
                continue
            total_dark += int((gray[y_lo : y_hi + 1, x] < 185).sum())
        col_ink_count[idx] = total_dark

    runs = bridge_runs_1d(find_runs_1d(col_ink_count >= 2), max_gap=4)
    if not runs:
        return None

    first_s, first_e = runs[0]
    first_width = first_e - first_s + 1
    if first_s > int(round(1.8 * dy)):
        return None
    if not (int(round(0.55 * dy)) <= first_width <= int(round(2.8 * dy))):
        return None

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

    if gaps_covered >= 4:
        return x_scan_start + first_e + max(4, int(round(0.25 * dy)))
    return None


# ---------------------------------------------------------------------------
# Optional PyMuPDF vector geometry extractor
# ---------------------------------------------------------------------------


def _auto_discover_manifest_entry(
    image_path: Path,
) -> tuple[dict[str, Any] | None, Path | None]:
    """Look up image_path in a sibling systems_manifest.json, returning (entry, resolved_pdf)."""
    manifest_p = image_path.parent / "systems_manifest.json"
    if not manifest_p.is_file():
        return None, None
    try:
        data = json.loads(manifest_p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None

    src_pdf_raw = data.get("source_pdf")
    resolved_pdf: Path | None = None
    if isinstance(src_pdf_raw, str) and src_pdf_raw.strip():
        cand = Path(src_pdf_raw)
        if not cand.is_absolute():
            cand = (manifest_p.parent / cand).resolve()
        if cand.is_file():
            resolved_pdf = cand

    img_name = image_path.name
    for entry in data.get("systems") or []:
        if not isinstance(entry, dict):
            continue
        cp = entry.get("crop_path")
        if cp and Path(str(cp)).name == img_name:
            return entry, resolved_pdf
    return None, resolved_pdf


def _try_detect_vector_geometry(
    image_path: Path,
    gray: np.ndarray,
    manifest_entry: dict[str, Any],
    source_pdf: Path,
    expected_bar_count: int | None = None,
    bar_start: int | None = None,
) -> TabGeometry | None:
    """Attempt exact vector 6-line TAB + grand-staff barline extraction via PyMuPDF."""
    if pymupdf is None or not source_pdf.is_file():
        return None
    pdf_page = manifest_entry.get("pdf_page")
    crop_bbox = manifest_entry.get("crop_bbox")
    page_w_px = manifest_entry.get("page_width_px")
    page_h_px = manifest_entry.get("page_height_px")
    if (
        not isinstance(pdf_page, int)
        or pdf_page < 1
        or not isinstance(crop_bbox, list)
        or len(crop_bbox) != 4
        or not page_w_px
        or not page_h_px
    ):
        return None

    cx0, cy0, cx1, cy1 = (int(v) for v in crop_bbox)
    h, w = gray.shape
    doc = pymupdf.open(str(source_pdf))
    try:
        if pdf_page > len(doc):
            return None
        page = doc[pdf_page - 1]
        pw_pt = float(page.rect.width)
        ph_pt = float(page.rect.height)
        if pw_pt <= 0 or ph_pt <= 0:
            return None
        sx = float(page_w_px) / pw_pt
        sy = float(page_h_px) / ph_pt

        hlines: list[tuple[float, float, float]] = []  # (y_crop, x0_crop, x1_crop)
        vlines: list[tuple[float, float, float]] = []  # (x_crop, y0_crop, y1_crop)
        min_hline_w = max(80.0, w * 0.14)

        for d in page.get_drawings():
            r = d.get("rect")
            if r is not None:
                rx0 = r.x0 * sx - cx0
                rx1 = r.x1 * sx - cx0
                ry0 = r.y0 * sy - cy0
                ry1 = r.y1 * sy - cy0
                rw = rx1 - rx0
                rh = ry1 - ry0
                if rw >= min_hline_w and rh <= 6.0 and 0 <= ry0 <= h and 0 <= ry1 <= h:
                    hlines.append((0.5 * (ry0 + ry1), max(0.0, rx0), min(float(w - 1), rx1)))
                elif rh >= 30.0 and rw <= 8.0 and -20 <= ry0 <= h + 20 and -20 <= ry1 <= h + 20:
                    vlines.append((0.5 * (rx0 + rx1), ry0, ry1))
            for item in d.get("items", []):
                kind = item[0]
                if kind == "l":
                    p1, p2 = item[1], item[2]
                    x1c, y1c = p1.x * sx - cx0, p1.y * sy - cy0
                    x2c, y2c = p2.x * sx - cx0, p2.y * sy - cy0
                    if abs(y1c - y2c) <= 2.0 and abs(x2c - x1c) >= min_hline_w:
                        yc = 0.5 * (y1c + y2c)
                        if 0 <= yc <= h:
                            hlines.append((yc, max(0.0, min(x1c, x2c)), min(float(w - 1), max(x1c, x2c))))
                    elif abs(x1c - x2c) <= 2.5 and abs(y2c - y1c) >= 30.0:
                        xc = 0.5 * (x1c + x2c)
                        if 0 <= xc <= w:
                            vlines.append((xc, min(y1c, y2c), max(y1c, y2c)))
                elif kind == "re":
                    rr = item[1]
                    rx0, ry0 = rr.x0 * sx - cx0, rr.y0 * sy - cy0
                    rx1, ry1 = rr.x1 * sx - cx0, rr.y1 * sy - cy0
                    if (rx1 - rx0) >= min_hline_w and (ry1 - ry0) <= 6.0 and 0 <= ry0 <= h:
                        hlines.append((0.5 * (ry0 + ry1), max(0.0, rx0), min(float(w - 1), rx1)))
                    elif (ry1 - ry0) >= 30.0 and (rx1 - rx0) <= 8.0 and 0 <= rx0 <= w:
                        vlines.append((0.5 * (rx0 + rx1), ry0, ry1))
    finally:
        doc.close()

    if len(hlines) < 6:
        return None

    hlines.sort(key=lambda t: t[0])
    merged: list[list[float]] = []
    for y, x0, x1 in hlines:
        if merged and abs(y - merged[-1][0]) <= 2.5:
            merged[-1][1] = min(merged[-1][1], x0)
            merged[-1][2] = max(merged[-1][2], x1)
        else:
            merged.append([y, x0, x1])

    staves: list[list[list[float]]] = []
    i = 0
    n = len(merged)
    while i < n:
        grp = [merged[i]]
        j = i + 1
        ref_sp: float | None = None
        while j < n:
            dy_c = merged[j][0] - grp[-1][0]
            if dy_c < 5.0:
                j += 1
                continue
            if ref_sp is None:
                if dy_c > 55.0:
                    break
                ref_sp = dy_c
                grp.append(merged[j])
                j += 1
            else:
                if abs(dy_c - ref_sp) <= max(2.5, ref_sp * 0.16):
                    grp.append(merged[j])
                    j += 1
                else:
                    break
        if len(grp) in (5, 6):
            staves.append(grp)
            i = j
        else:
            i += 1

    tab_grp = None
    treble_grp = None
    for grp in staves:
        if len(grp) == 6:
            tab_grp = grp
        elif len(grp) == 5 and tab_grp is None:
            treble_grp = grp
    if tab_grp is None:
        return None

    intercepts = [float(g[0]) for g in tab_grp]
    x_left = int(round(min(g[1] for g in tab_grp)))
    x_right = int(round(max(g[2] for g in tab_grp)))
    dy = float(np.median(np.diff(intercepts)))
    spacing_std = float(np.std(np.diff(intercepts)))
    tab_top = intercepts[0]
    tab_bot = intercepts[-1]
    treble_top = float(treble_grp[0][0]) if treble_grp is not None else None
    treble_bot = float(treble_grp[-1][0]) if treble_grp is not None else None

    # Filter vertical barlines: must span TAB (and when treble present, also span treble to exclude TAB-only strum arrows)
    bl_xs: list[float] = []
    for vx, vy0, vy1 in vlines:
        if vx < x_left - 8 or vx > x_right + 8:
            continue
        spans_tab = vy0 <= tab_top + 0.5 * dy and vy1 >= tab_bot - 0.5 * dy
        if not spans_tab:
            continue
        if treble_top is not None and treble_bot is not None:
            spans_treble = vy0 <= treble_top + 0.5 * dy and vy1 >= treble_bot - 0.5 * dy
            if not spans_treble:
                continue
        bl_xs.append(vx)

    if len(bl_xs) < 2:
        return None
    bl_xs.sort()
    merge_dist = max(24.0, 1.35 * dy)
    clusters_x: list[list[float]] = [[bl_xs[0]]]
    for vx in bl_xs[1:]:
        if vx - clusters_x[-1][-1] <= merge_dist:
            clusters_x[-1].append(vx)
        else:
            clusters_x.append([vx])

    barlines = [
        BarlineSpan(
            x_left=int(round(min(g))),
            x_right=int(round(max(g))),
            x_center=round(0.5 * (min(g) + max(g)), 2),
            min_gap_cov=1.0,
            mean_gap_cov=1.0,
            upper_cov=1.0,
            treble_cov=1.0 if treble_grp is not None else 0.0,
        )
        for g in clusters_x
    ]

    edge_tol = max(25, int(round(1.3 * dy)))
    if barlines[0].x_left > x_left + edge_tol:
        barlines.insert(0, BarlineSpan(x_left, x_left, float(x_left), 0.0, 0.0, 0.0, 0.0))
    if barlines[-1].x_right < x_right - edge_tol:
        barlines.append(BarlineSpan(x_right, x_right, float(x_right), 0.0, 0.0, 0.0, 0.0))

    warnings: list[str] = []
    detected_bars = max(0, len(barlines) - 1)
    barline_match = True
    if expected_bar_count is not None and detected_bars != expected_bar_count:
        barline_match = False
        warnings.append(
            f"BARLINE_COUNT_MISMATCH: detected {detected_bars} bars vs analysis.json expected {expected_bar_count}"
        )

    measures: list[MeasureSpan] = []
    for idx in range(len(barlines) - 1):
        mx0 = barlines[idx].x_right
        mx1 = barlines[idx + 1].x_left
        bnum = (bar_start + idx) if (bar_start is not None and barline_match) else None
        clef_end = _detect_tab_clef_end_x(gray, intercepts, 0.0, dy, mx0, mx1) if idx == 0 else None
        measures.append(
            MeasureSpan(
                local_index=idx,
                bar_number=bnum,
                x_start=mx0,
                x_end=mx1,
                tab_clef_end_x=clef_end,
            )
        )

    ys_rounded = [round(a, 2) for a in intercepts]
    return TabGeometry(
        image_path=str(image_path),
        width=w,
        height=h,
        x_left=x_left,
        x_right=x_right,
        slope=0.0,
        skew_deg=0.0,
        intercepts=[round(a, 3) for a in intercepts],
        ys_left=ys_rounded,
        ys_mid=ys_rounded,
        ys_right=ys_rounded,
        dy=round(dy, 2),
        spacing_std=round(spacing_std, 3),
        barlines=barlines,
        measures=measures,
        expected_bar_count=expected_bar_count,
        barline_count_match=barline_match,
        warnings=warnings,
    )


def detect_tab_geometry(
    image_path: str | Path,
    expected_bar_count: int | None = None,
    bar_start: int | None = None,
    *,
    manifest_entry: dict[str, Any] | None = None,
    source_pdf: str | Path | None = None,
) -> TabGeometry:
    """Detect exact 6-line TAB geometry and measure boundaries for one system PNG.

    Automatically uses PyMuPDF vector coordinates when a sibling ``systems_manifest.json``
    (or explicit ``manifest_entry`` + ``source_pdf``) supplies PDF geometry; otherwise
    falls back transparently to the raster CV detector.
    """
    image_path = Path(image_path)
    with Image.open(image_path) as im:
        gray = np.asarray(im.convert("L"))
    h, w = gray.shape

    eff_entry = manifest_entry
    eff_pdf = Path(source_pdf) if source_pdf is not None else None
    if eff_entry is None:
        auto_entry, auto_pdf = _auto_discover_manifest_entry(image_path)
        eff_entry = auto_entry
        if eff_pdf is None:
            eff_pdf = auto_pdf

    if eff_entry is not None and eff_pdf is not None and eff_pdf.is_file():
        vec_geom = _try_detect_vector_geometry(
            image_path=image_path,
            gray=gray,
            manifest_entry=eff_entry,
            source_pdf=eff_pdf,
            expected_bar_count=expected_bar_count,
            bar_start=bar_start,
        )
        if vec_geom is not None and (expected_bar_count is None or vec_geom.barline_count_match):
            return vec_geom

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
    for idx in range(len(barlines) - 1):
        mx0 = barlines[idx].x_right
        mx1 = barlines[idx + 1].x_left
        bnum = (bar_start + idx) if (bar_start is not None and barline_match) else None
        clef_end = _detect_tab_clef_end_x(gray, intercepts, slope, dy, mx0, mx1) if idx == 0 else None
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
