# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Low-level deterministic CV primitives shared across pdf_tools modules.

Dependencies: NumPy only (pure array morphology, skew estimation, connected components).
"""

from __future__ import annotations

from collections import deque
from typing import Any

import numpy as np


def binarize_ink(gray: np.ndarray, threshold: int = 192) -> np.ndarray:
    """Return boolean ink mask (True where pixel intensity < threshold)."""
    return gray < threshold


def find_runs_1d(mask: np.ndarray) -> list[tuple[int, int]]:
    """Return inclusive (start, end) index runs where a 1D boolean mask is True."""
    if mask.size == 0 or not np.any(mask):
        return []
    padded = np.concatenate(([False], mask, [False]))
    diffs = np.diff(padded.astype(np.int8))
    starts = np.where(diffs == 1)[0]
    ends = np.where(diffs == -1)[0] - 1
    return [(int(s), int(e)) for s, e in zip(starts, ends)]


def bridge_runs_1d(runs: list[tuple[int, int]], max_gap: int) -> list[tuple[int, int]]:
    """Merge consecutive 1D runs whose separating gap is <= max_gap."""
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


def longest_bridged_run(row_ink: np.ndarray, max_gap: int) -> tuple[int, int, int]:
    """Find the longest horizontal ink span in a 1D row, bridging gaps <= max_gap.

    Returns ``(length, start_x, end_x)``.
    """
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


def keep_horizontal_runs(ink: np.ndarray, min_run_len: int) -> np.ndarray:
    """Keep only horizontal ink pixels belonging to contiguous runs >= min_run_len.

    Vectorized horizontal morphological opening via prefix sums; cleanly strips isolated
    noteheads, stems, dots, and fret digits while preserving long horizontal staff lines.
    """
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


def shear_ink(ink: np.ndarray, slope: float) -> np.ndarray:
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


def estimate_skew_slope(
    ink: np.ndarray,
    *,
    min_height_px: int = 160,
    min_width_px: int = 320,
    energy_power: int = 3,
    max_deg: float = 2.2,
    fine_step: float = 0.03,
) -> float:
    """Estimate small scan skew slope (dy/dx) by maximizing row-projection sharpness.

    Size guards ``min_height_px`` and ``min_width_px`` are evaluated on the original
    ``ink.shape`` before ``[::2, ::4]`` downsampling.
    """
    orig_h, orig_w = ink.shape
    if orig_h < min_height_px or orig_w < min_width_px:
        return 0.0

    sub = ink[::2, ::4]
    if sub.shape[0] == 0 or sub.shape[1] == 0:
        return 0.0

    # Because we subsampled y by 2 and x by 4, slope_sub = (4 / 2) * slope_orig = 2 * slope_orig
    def score_slope(slope_orig: float) -> float:
        sheared = shear_ink(sub, slope_orig * 2.0)
        proj = sheared.sum(axis=1, dtype=np.float64)
        if energy_power == 2:
            return float(np.sum(proj * proj))
        if energy_power == 3:
            return float(np.sum(proj * proj * proj))
        return float(np.sum(np.power(proj, energy_power)))

    coarse_step_10 = 2  # 0.2 deg
    max_deg_10 = int(round(max_deg * 10))
    best_deg = 0.0
    best_score = -1.0
    for deg_10 in range(-max_deg_10, max_deg_10 + 1, coarse_step_10):
        deg = deg_10 / 10.0
        sc = score_slope(float(np.tan(np.deg2rad(deg))))
        if sc > best_score:
            best_score = sc
            best_deg = deg

    fine_steps = max(1, int(round(0.2 / max(fine_step, 1e-4))))
    fine_best_deg = best_deg
    fine_best_score = best_score
    for step in range(-fine_steps, fine_steps + 1):
        deg = best_deg + step * fine_step
        sc = score_slope(float(np.tan(np.deg2rad(deg))))
        if sc > fine_best_score:
            fine_best_score = sc
            fine_best_deg = deg

    return float(np.tan(np.deg2rad(fine_best_deg)))


def connected_components_2d(
    mask: np.ndarray,
    *,
    connectivity: int = 8,
    return_coords: bool = False,
) -> list[dict[str, Any]]:
    """Pure-NumPy/Python 2D connected component labeling on a boolean mask.

    Returns a list of dicts: ``{min_x, max_x, min_y, max_y, width, height, area}``
    (plus ``coords: list[tuple[int, int]]`` when ``return_coords=True``).
    """
    if mask.size == 0 or not np.any(mask):
        return []
    h, w = mask.shape
    visited = np.zeros((h, w), dtype=np.bool_)
    ys_nz, xs_nz = np.where(mask)
    components: list[dict[str, Any]] = []

    if connectivity == 4:
        neighbors = ((-1, 0), (1, 0), (0, -1), (0, 1))
    else:
        neighbors = (
            (-1, -1),
            (-1, 0),
            (-1, 1),
            (0, -1),
            (0, 1),
            (1, -1),
            (1, 0),
            (1, 1),
        )

    for sy, sx in zip(ys_nz.tolist(), xs_nz.tolist()):
        if visited[sy, sx]:
            continue
        visited[sy, sx] = True
        q: deque[tuple[int, int]] = deque([(sy, sx)])
        min_x = max_x = sx
        min_y = max_y = sy
        area = 0
        coords: list[tuple[int, int]] = []
        while q:
            cy, cx = q.popleft()
            area += 1
            if return_coords:
                coords.append((cy, cx))
            if cx < min_x:
                min_x = cx
            elif cx > max_x:
                max_x = cx
            if cy < min_y:
                min_y = cy
            elif cy > max_y:
                max_y = cy
            for dy_n, dx_n in neighbors:
                ny = cy + dy_n
                nx = cx + dx_n
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not visited[ny, nx]:
                    visited[ny, nx] = True
                    q.append((ny, nx))
        comp: dict[str, Any] = {
            "min_x": min_x,
            "max_x": max_x,
            "min_y": min_y,
            "max_y": max_y,
            "width": max_x - min_x + 1,
            "height": max_y - min_y + 1,
            "area": area,
        }
        if return_coords:
            comp["coords"] = coords
        components.append(comp)
    return components
