# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Detect guitar grand-staff systems on score pages and slice them into generously padded PNGs.

Designed for fingerstyle guitar scores (5-line treble staff paired with 6-line TAB staff),
handling:
- Slight page scan skew (via fast numpy shear deskewing during line detection)
- Short trailing systems (e.g., 1-bar endings)
- Spiral-bound scans with left/right margin punch-hole or tick artifacts
- Tall above/below annotations (tuning/capo headers, rehearsal boxes, voltas, triplets,
  chord names/diagrams, slurs, harmonics, tempo markings, dynamics, and footnotes)
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

try:
    import pymupdf  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - optional when slicing PNG-only
    pymupdf = None


def _parse_margin_frac(
    margin_frac: tuple[float, float] | list[float] | float | str | None,
) -> tuple[float, float] | None:
    """Parse margin_frac specification into (left_frac, right_frac) in (0..0.45, 0.55..1.0)."""
    if margin_frac is None:
        return None
    if isinstance(margin_frac, (int, float)):
        v = float(margin_frac)
        if not (0.0 <= v < 0.45):
            raise ValueError(f"margin_frac scalar must be in [0, 0.45), got {v}")
        return (v, 1.0 - v)
    if isinstance(margin_frac, str):
        parts = [p.strip() for p in margin_frac.split(",") if p.strip()]
        if len(parts) == 1:
            return _parse_margin_frac(float(parts[0]))
        if len(parts) == 2:
            ml, mr = float(parts[0]), float(parts[1])
            if not (0.0 <= ml < mr <= 1.0):
                raise ValueError(f"Invalid margin_frac range: {margin_frac!r}")
            return (ml, mr)
        raise ValueError(f"Invalid margin_frac string: {margin_frac!r}")
    if isinstance(margin_frac, (tuple, list)) and len(margin_frac) == 2:
        ml, mr = float(margin_frac[0]), float(margin_frac[1])
        if not (0.0 <= ml < mr <= 1.0):
            raise ValueError(f"Invalid margin_frac tuple: {margin_frac!r}")
        return (ml, mr)
    raise ValueError(f"Unsupported margin_frac: {margin_frac!r}")


def _is_clean_digital_page(gray: np.ndarray) -> bool:
    """Detect clean digital/vector rendered pages (white outer 2% margins, no spiral punch holes)."""
    h, w = gray.shape
    strip_w = max(4, int(round(w * 0.02)))
    left_dark = float((gray[:, :strip_w] < 180).mean())
    right_dark = float((gray[:, w - strip_w :] < 180).mean())
    return left_dark < 0.004 and right_dark < 0.004


def detect_vector_staff_bands(
    pdf_path: str | Path,
    pdf_page: int,
    image_width: int,
    image_height: int,
) -> list[StaffBand]:
    """Extract exact 5-line treble and 6-line TAB staves from PDF vector drawings via PyMuPDF."""
    if pymupdf is None:
        return []
    pdf_p = Path(pdf_path)
    if not pdf_p.is_file() or pdf_page < 1:
        return []

    doc = pymupdf.open(str(pdf_p))
    try:
        if pdf_page > len(doc):
            return []
        page = doc[pdf_page - 1]
        page_w = float(page.rect.width)
        page_h = float(page.rect.height)
        if page_w <= 0 or page_h <= 0:
            return []
        scale_x = image_width / page_w
        scale_y = image_height / page_h
        # Allow short 1-bar final systems (>= 18% page width) while filtering out tiny beams/ledgers
        min_line_w = page_w * 0.18

        hlines: list[tuple[float, float, float]] = []  # (y_pt, x0_pt, x1_pt)
        for d in page.get_drawings():
            r = d.get("rect")
            if r is not None and r.width >= min_line_w and r.height <= 2.5:
                hlines.append((0.5 * (r.y0 + r.y1), float(r.x0), float(r.x1)))
            else:
                for item in d.get("items", []):
                    if item[0] == "l":
                        p1, p2 = item[1], item[2]
                        if abs(p1.y - p2.y) <= 0.5 and abs(p2.x - p1.x) >= min_line_w:
                            hlines.append(
                                (0.5 * (p1.y + p2.y), min(float(p1.x), float(p2.x)), max(float(p1.x), float(p2.x)))
                            )
                    elif item[0] == "re":
                        rr = item[1]
                        if rr.width >= min_line_w and rr.height <= 2.5:
                            hlines.append((0.5 * (rr.y0 + rr.y1), float(rr.x0), float(rr.x1)))
    finally:
        doc.close()

    if not hlines:
        return []

    # Deduplicate nearly identical y coordinates (within 0.9 pt)
    hlines.sort(key=lambda t: t[0])
    merged: list[list[float]] = []
    for y, x0, x1 in hlines:
        if merged and abs(y - merged[-1][0]) <= 0.9:
            merged[-1][1] = min(merged[-1][1], x0)
            merged[-1][2] = max(merged[-1][2], x1)
        else:
            merged.append([y, x0, x1])

    # Group consecutive lines of matching span and uniform spacing into 5/6-line staves
    staves: list[StaffBand] = []
    i = 0
    n = len(merged)
    while i < n:
        grp = [merged[i]]
        j = i + 1
        ref_sp: float | None = None
        while j < n:
            dy = merged[j][0] - grp[-1][0]
            if dy < 2.2:
                j += 1
                continue
            p_x0, p_x1 = grp[-1][1], grp[-1][2]
            c_x0, c_x1 = merged[j][1], merged[j][2]
            p_span = max(1.0, p_x1 - p_x0)
            c_span = max(1.0, c_x1 - c_x0)
            overlap = min(p_x1, c_x1) - max(p_x0, c_x0)
            if overlap < 0.65 * max(p_span, c_span):
                break
            if ref_sp is None:
                if dy > 16.0:
                    break
                ref_sp = dy
                grp.append(merged[j])
                j += 1
            else:
                if abs(dy - ref_sp) <= max(0.8, ref_sp * 0.14):
                    grp.append(merged[j])
                    j += 1
                else:
                    break
        if len(grp) in (5, 6) and ref_sp is not None:
            ys_px = [int(round(g[0] * scale_y)) for g in grp]
            x0_px = int(round(min(g[1] for g in grp) * scale_x))
            x1_px = int(round(max(g[2] for g in grp) * scale_x))
            staves.append(
                StaffBand(
                    y_top=ys_px[0],
                    y_bot=ys_px[-1],
                    x_left=x0_px,
                    x_right=x1_px,
                    line_ys=ys_px,
                    line_count=len(grp),
                    avg_spacing=float(np.mean(np.diff(ys_px))),
                )
            )
            i = j
        else:
            i += 1

    return staves


@dataclass
class StaffBand:
    """A single detected staff (either 5-line treble or 6-line TAB)."""

    y_top: int
    y_bot: int
    x_left: int
    x_right: int
    line_ys: list[int]
    line_count: int
    avg_spacing: float


@dataclass
class SystemCrop:
    """Metadata for a single cropped grand-staff system."""

    global_system_index: int
    page_system_index: int
    pdf_page: int | None
    printed_page: int | None
    source_image: str
    crop_path: str
    crop_bbox: list[int]  # [x0, y0, x1, y1] in source image pixels
    crop_width_px: int
    crop_height_px: int
    detected_skew_deg: float
    treble_y_range: list[int]
    tab_y_range: list[int] | None
    staff_x_range: list[int]


def _find_runs_1d(mask: np.ndarray) -> list[tuple[int, int]]:
    """Return inclusive (start, end) index runs where 1D boolean mask is True."""
    if not np.any(mask):
        return []
    padded = np.concatenate(([False], mask, [False]))
    diffs = np.diff(padded.astype(np.int8))
    starts = np.where(diffs == 1)[0]
    ends = np.where(diffs == -1)[0] - 1
    return [(int(s), int(e)) for s, e in zip(starts, ends)]


def _longest_bridged_run(row_ink: np.ndarray, max_gap: int) -> tuple[int, int, int]:
    """Find the longest horizontal ink span in a 1D row, bridging gaps <= max_gap.

    Returns (length, start_x, end_x).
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


def _shear_ink(ink: np.ndarray, slope: float) -> np.ndarray:
    """Apply a fast vertical shear y' = y - round(slope * (x - w/2)) to deskew horizontal lines."""
    if abs(slope) < 1e-6:
        return ink
    h, w = ink.shape
    xs = np.arange(w, dtype=np.float32) - (w / 2.0)
    shifts = np.rint(slope * xs).astype(np.int32)
    out = np.zeros_like(ink)
    ys = np.arange(h, dtype=np.int32)[:, None]
    src_y = ys + shifts[None, :]
    valid = (src_y >= 0) & (src_y < h)
    src_y_clipped = np.clip(src_y, 0, h - 1)
    out = np.where(valid, ink[src_y_clipped, np.arange(w)[None, :]], False)
    return out


def estimate_skew_slope(ink_interior: np.ndarray) -> float:
    """Estimate small scan skew slope (dy/dx) in [-2.5 deg, +2.5 deg] by maximizing row-projection sharpness."""
    # Downsample by 4x horizontally and 2x vertically for speed while preserving thin lines
    sub = ink_interior[::2, ::4]
    h, w = sub.shape
    if h < 100 or w < 100:
        return 0.0

    # Because we subsampled y by 2 and x by 4, slope_sub = slope_orig * (4 / 2) = 2 * slope_orig
    def score_slope(slope_orig: float) -> float:
        sheared = _shear_ink(sub, slope_orig * 2.0)
        proj = sheared.sum(axis=1, dtype=np.float64)
        # Emphasize sharp high-density horizontal lines (cube/square energy)
        return float(np.sum(proj * proj))

    # Coarse search: -2.0 deg to +2.0 deg in 0.2 deg steps
    best_deg = 0.0
    best_score = -1.0
    for deg_10 in range(-20, 21, 2):
        deg = deg_10 / 10.0
        slope = float(np.tan(np.deg2rad(deg)))
        sc = score_slope(slope)
        if sc > best_score:
            best_score = sc
            best_deg = deg

    # Fine search around best_deg in 0.04 deg steps
    fine_best_deg = best_deg
    fine_best_score = best_score
    for step in range(-5, 6):
        deg = best_deg + step * 0.04
        slope = float(np.tan(np.deg2rad(deg)))
        sc = score_slope(slope)
        if sc > fine_best_score:
            fine_best_score = sc
            fine_best_deg = deg

    return float(np.tan(np.deg2rad(fine_best_deg)))


def _keep_horizontal_runs(ink: np.ndarray, min_run_len: int) -> np.ndarray:
    """Keep only horizontal ink pixels belonging to contiguous runs >= min_run_len.

    This cleanly strips isolated noteheads, stems, dots, and fret digits while preserving
    long horizontal staff lines so dense chords never merge adjacent staff lines.
    """
    if min_run_len <= 1:
        return ink
    h, w = ink.shape
    # Fast vectorized horizontal opening via cumulative sums:
    # 1) Erosion: True at x if ink[:, x:x+min_run_len] are all True
    cs = np.zeros((h, w + 1), dtype=np.int32)
    np.cumsum(ink, axis=1, out=cs[:, 1:])
    window_sum = cs[:, min_run_len:] - cs[:, :-min_run_len]
    eroded = window_sum == min_run_len  # shape (h, w - min_run_len + 1)

    # 2) Dilation back by min_run_len using prefix sums on padded eroded mask
    pad = np.zeros((h, w + min_run_len), dtype=np.int32)
    pad[:, min_run_len : min_run_len + eroded.shape[1]] = eroded
    cs2 = np.zeros((h, w + min_run_len + 1), dtype=np.int32)
    np.cumsum(pad, axis=1, out=cs2[:, 1:])
    # Pixel x is covered if any eroded start s in [x - min_run_len + 1, x] is True
    # In pad coordinates, s is shifted by +min_run_len -> [x + 1, x + min_run_len]
    dilated = (cs2[:, min_run_len + 1 : min_run_len + 1 + w] - cs2[:, 1 : 1 + w]) > 0
    return dilated & ink


def detect_staff_bands(
    gray: np.ndarray,
    margin_frac: tuple[float, float] | float | str | None = None,
) -> tuple[list[StaffBand], float]:
    """Detect individual 5-line and 6-line staves on a grayscale score page.

    Returns (staves, skew_degrees).
    """
    h, w = gray.shape
    parsed_mf = _parse_margin_frac(margin_frac)
    if parsed_mf is not None:
        ml_frac, mr_frac = parsed_mf
    elif _is_clean_digital_page(gray):
        ml_frac, mr_frac = 0.02, 0.98
    else:
        ml_frac, mr_frac = 0.09, 0.92
    margin_l = int(w * ml_frac)
    margin_r = int(w * mr_frac)
    interior = gray[:, margin_l:margin_r]
    ink_raw = interior < 190

    slope = estimate_skew_slope(ink_raw)
    skew_deg = float(np.rad2deg(np.arctan(slope)))
    ink = _shear_ink(ink_raw, slope)

    # Strip noteheads/stems/digits by keeping horizontal runs >= ~1.1% of page width (~30px at 333 DPI)
    min_horiz_seg = max(14, int(round(w * 0.011)))
    horiz_ink = _keep_horizontal_runs(ink, min_run_len=min_horiz_seg)

    # Row projection on deskewed horizontal-line-only mask
    row_counts = horiz_ink.sum(axis=1)
    min_ink_px = int(w * 0.14)
    candidate_rows = row_counts >= min_ink_px
    raw_runs = _find_runs_1d(candidate_rows)

    max_line_thickness = max(10, int(round(h * 0.0055)))
    bridge_gap = max(45, int(round(w * 0.036)))  # bridge fret digits / noteheads on staff lines
    min_span = int(w * 0.20)

    line_candidates: list[tuple[int, int, int]] = []  # (y_center, x_left, x_right)
    for y0, y1 in raw_runs:
        if (y1 - y0 + 1) > max_line_thickness:
            continue
        band_ink = np.any(horiz_ink[y0 : y1 + 1, :], axis=0)
        span, lx0, lx1 = _longest_bridged_run(band_ink, max_gap=bridge_gap)
        if span < min_span:
            continue
        density = float(band_ink[lx0 : lx1 + 1].mean())
        if density < 0.35:
            continue
        y_center = (y0 + y1) // 2
        line_candidates.append((y_center, lx0 + margin_l, lx1 + margin_l))

    if not line_candidates:
        return [], skew_deg

    # Group consecutive staff lines into staves based on uniform vertical spacing and matching width.
    # Requiring each line in a staff to match >=65% of the group's staff width prevents dense treble
    # beams/ledgers from inflating a 5-line treble staff into 6-7 lines.
    min_sp = max(6, int(round(h * 0.0035)))
    max_sp = max(25, int(round(h * 0.016)))

    staves: list[StaffBand] = []
    i = 0
    n = len(line_candidates)
    while i < n:
        group = [line_candidates[i]]
        j = i + 1
        ref_spacing: float | None = None
        while j < n:
            dy = line_candidates[j][0] - group[-1][0]
            if dy < min_sp:
                j += 1
                continue
            prev_x0, prev_x1 = group[-1][1], group[-1][2]
            cur_x0, cur_x1 = line_candidates[j][1], line_candidates[j][2]
            prev_span = max(1, prev_x1 - prev_x0)
            cur_span = max(1, cur_x1 - cur_x0)
            max_grp_span = max(max(1, g[2] - g[1]) for g in group)
            overlap = min(prev_x1, cur_x1) - max(prev_x0, cur_x0)
            if overlap < min_span * 0.55:
                break
            # Reject narrow beams/ledger clusters (< 65% of full staff width)
            if min(cur_span, prev_span) < 0.65 * max(cur_span, prev_span, max_grp_span):
                if dy <= max_sp * 1.35:
                    # Skip the short beam row without breaking a valid staff continuation
                    j += 1
                    continue
                break

            if ref_spacing is None:
                if dy > max_sp:
                    break
                ref_spacing = float(dy)
                group.append(line_candidates[j])
                j += 1
            else:
                tol = max(4.5, ref_spacing * 0.24)
                if abs(dy - ref_spacing) <= tol:
                    group.append(line_candidates[j])
                    ys = [g[0] for g in group]
                    diffs = [d for d in np.diff(ys) if abs(d - ref_spacing) <= tol]
                    if diffs:
                        ref_spacing = float(np.mean(diffs))
                    j += 1
                elif abs(dy - 2.0 * ref_spacing) <= tol * 1.4 and len(group) >= 2:
                    # Tolerate a single occluded staff line inside a staff
                    group.append(line_candidates[j])
                    j += 1
                else:
                    break

        # Compute effective line span in multiples of ref_spacing
        if len(group) >= 4 and ref_spacing is not None:
            # Trim outer spurious beam lines if a 6-7 line group has narrower top/bottom edge lines
            while len(group) > 5:
                spans = [g[2] - g[1] for g in group]
                med_span = float(np.median(spans))
                if spans[0] < 0.85 * med_span and spans[0] <= spans[-1]:
                    group = group[1:]
                elif spans[-1] < 0.85 * med_span:
                    group = group[:-1]
                else:
                    break
            ys = [g[0] for g in group]
            total_span = ys[-1] - ys[0]
            est_line_count = int(round(total_span / ref_spacing)) + 1
            if 4 <= est_line_count <= 7:
                x0 = int(np.median([g[1] for g in group]))
                x1 = int(np.median([g[2] for g in group]))
                # Account for skew vertical drift across the staff width when mapping back
                drift = int(np.ceil(abs(slope) * (x1 - x0) * 0.5))
                staves.append(
                    StaffBand(
                        y_top=max(0, ys[0] - drift),
                        y_bot=min(h - 1, ys[-1] + drift),
                        x_left=x0,
                        x_right=x1,
                        line_ys=ys,
                        line_count=est_line_count,
                        avg_spacing=ref_spacing,
                    )
                )
                i = j
                continue
        i += 1

    return staves, skew_deg


def _trim_inflated_treble_band(treble: StaffBand) -> StaffBand:
    """If dense beams inflated a treble staff to 6-7 lines, trim outer lines back to 5 lines."""
    if treble.line_count <= 5 or len(treble.line_ys) <= 5:
        return treble
    # Keep the 5 consecutive lines with minimal spacing variance (preferring middle 5 for 7 lines,
    # or lower/upper 5 with tightest spacing for 6 lines)
    ys = treble.line_ys
    best_slice = ys[:5]
    best_var = float("inf")
    for start in range(len(ys) - 5 + 1):
        cand = ys[start : start + 5]
        var = float(np.var(np.diff(cand)))
        if var < best_var - 1e-6:
            best_var = var
            best_slice = cand
    sp = float(np.mean(np.diff(best_slice))) if len(best_slice) >= 2 else treble.avg_spacing
    return StaffBand(
        y_top=best_slice[0],
        y_bot=best_slice[-1],
        x_left=treble.x_left,
        x_right=treble.x_right,
        line_ys=list(best_slice),
        line_count=5,
        avg_spacing=sp,
    )


def pair_grand_staves(staves: list[StaffBand], page_height: int) -> list[tuple[StaffBand, StaffBand | None]]:
    """Pair each standard treble staff with the TAB staff directly beneath it.

    Resists dense treble beams that inflate treble line_count to 6-7 by checking spacing
    ratio (TAB spacing is typically 1.25x-1.85x treble spacing) in addition to 5+6 counts.
    """
    systems: list[tuple[StaffBand, StaffBand | None]] = []
    # Internal treble-to-TAB gap is typically 4-7% of page height; inter-system gap is >= 11%.
    max_pair_gap = int(round(page_height * 0.095))
    i = 0
    while i < len(staves):
        cur = staves[i]
        if i + 1 < len(staves):
            nxt = staves[i + 1]
            gap = nxt.y_top - cur.y_bot
            x_overlap = min(cur.x_right, nxt.x_right) - max(cur.x_left, nxt.x_left)
            min_w = min(cur.x_right - cur.x_left, nxt.x_right - nxt.x_left)
            sp_ratio = nxt.avg_spacing / max(cur.avg_spacing, 1.0)
            looks_like_treble_tab = (
                (cur.line_count == 5 and nxt.line_count == 6)
                or (1.15 <= sp_ratio <= 2.15 and 4 <= cur.line_count <= 7 and 5 <= nxt.line_count <= 6)
            )
            if 0 < gap <= max_pair_gap and x_overlap > min_w * 0.65 and looks_like_treble_tab:
                paired_treble = _trim_inflated_treble_band(cur) if cur.line_count > 5 else cur
                systems.append((paired_treble, nxt))
                i += 2
                continue
        systems.append((cur, None))
        i += 1
    return systems


def _find_whitespace_split(
    ink_region: np.ndarray, y_start: int, y_end: int, min_row_ink: int = 3
) -> int:
    """Find the first clean whitespace band below the upper TAB staff in [y_start, y_end).

    Because fingerstyle guitar scores place headings (CV/CII/renforcer/tempo) ABOVE the
    treble staff and almost nothing below TAB, cutting inside the first >=10px clean white
    band below the upper TAB staff prevents headings from bleeding into the upper system.
    """
    if y_end <= y_start:
        return y_start
    sub = ink_region[y_start:y_end, :]
    row_sum = sub.sum(axis=1)
    is_white = row_sum <= min_row_ink
    white_runs = _find_runs_1d(is_white)
    good_runs = [r for r in white_runs if (r[1] - r[0] + 1) >= 10]
    if good_runs:
        first = good_runs[0]
        return y_start + min((first[0] + first[1]) // 2, first[0] + 18)
    if white_runs:
        best = max(
            white_runs,
            key=lambda r: (r[1] - r[0], -abs((r[0] + r[1]) / 2 - len(row_sum) / 2)),
        )
        return y_start + (best[0] + best[1]) // 2
    rel_min = int(np.argmin(row_sum))
    return y_start + rel_min


def _scan_outward_for_annotations(
    ink_region: np.ndarray,
    anchor_y: int,
    direction: int,
    max_reach: int,
    max_blank_gap: int,
    min_row_ink: int = 4,
    extra_pad: int = 40,
) -> int:
    """Walk upward (direction=-1) or downward (direction=+1) from anchor_y.

    Captures contiguous annotation blocks (tuning/capo/tempo headers, section boxes, voltas,
    footnotes) separated by whitespace smaller than max_blank_gap, then stops before
    farther page headers/footers/page numbers/photos.
    """
    h = ink_region.shape[0]
    row_sums = ink_region.sum(axis=1)
    last_ink_y = anchor_y
    blank_run = 0
    step_count = 0
    y = anchor_y + direction

    while 0 <= y < h and step_count < max_reach:
        if row_sums[y] >= min_row_ink:
            last_ink_y = y
            blank_run = 0
        else:
            blank_run += 1
            if blank_run >= max_blank_gap:
                break
        y += direction
        step_count += 1

    target = last_ink_y + direction * extra_pad
    return max(0, min(h - 1, target))


def slice_page_systems(
    image_path: str | Path,
    out_dir: str | Path,
    global_start_index: int = 1,
    pdf_page: int | None = None,
    printed_page: int | None = None,
    file_prefix: str = "sys_",
    pdf_path: str | Path | None = None,
    margin_frac: tuple[float, float] | float | str | None = None,
) -> list[SystemCrop]:
    """Detect and crop all grand-staff systems on a single page image.

    Supports vector PDF auto-detection via PyMuPDF ``page.get_drawings()`` when ``pdf_path``
    and ``pdf_page`` are supplied, plus optional ``margin_frac`` override (and automatic
    wide margins on clean digital renders so vector scores are never clipped).
    """
    image_path = Path(image_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    img = Image.open(image_path)
    gray = np.asarray(img.convert("L"))
    h, w = gray.shape

    used_vector = False
    staves: list[StaffBand] = []
    skew_deg = 0.0
    if pdf_path is not None and pdf_page is not None:
        vec_staves = detect_vector_staff_bands(pdf_path, pdf_page, w, h)
        if len(vec_staves) >= 2:
            staves = vec_staves
            skew_deg = 0.0
            used_vector = True

    if not staves:
        staves, skew_deg = detect_staff_bands(gray, margin_frac=margin_frac)

    systems = pair_grand_staves(staves, page_height=h)
    if not systems:
        return []

    parsed_mf = _parse_margin_frac(margin_frac)
    if parsed_mf is not None:
        ml_frac, mr_frac = parsed_mf
    elif used_vector or (abs(skew_deg) <= 0.15 and _is_clean_digital_page(gray)):
        ml_frac, mr_frac = 0.02, 0.98
    else:
        ml_frac, mr_frac = 0.095, 0.915

    margin_l = int(w * ml_frac)
    margin_r = int(w * mr_frac)
    ink_interior = gray[:, margin_l:margin_r] < 200
    # Exclude outer 10% bracket columns when finding inter-system horizontal splits
    split_l = max(margin_l, int(w * 0.10))
    split_r = min(margin_r, int(w * 0.90))
    ink_split = gray[:, split_l:split_r] < 200 if split_r > split_l + 20 else ink_interior

    min_staff_x0 = min(
        min(s[0].x_left, s[1].x_left if s[1] is not None else s[0].x_left) for s in systems
    )
    max_staff_x1 = max(
        max(s[0].x_right, s[1].x_right if s[1] is not None else s[0].x_right) for s in systems
    )

    pad_x_left = max(80, int(round(w * 0.045)))
    pad_x_right = max(80, int(round(w * 0.045)))
    extra_v_pad = max(36, int(round(h * 0.011)))

    inter_splits: list[int] = []
    for idx in range(len(systems) - 1):
        upper_bot = systems[idx][1].y_bot if systems[idx][1] is not None else systems[idx][0].y_bot
        lower_top = systems[idx + 1][0].y_top
        split_y = _find_whitespace_split(ink_split, upper_bot + 14, lower_top - 10, min_row_ink=2)
        inter_splits.append(split_y)

    crops: list[SystemCrop] = []
    cur_global = global_start_index

    for idx, (treble, tab) in enumerate(systems):
        sys_top_line = treble.y_top
        sys_bot_line = tab.y_bot if tab is not None else treble.y_bot
        sys_x_left = min(treble.x_left, tab.x_left) if tab is not None else treble.x_left
        sys_x_right = max(treble.x_right, tab.x_right) if tab is not None else treble.x_right

        if idx == 0:
            y0 = _scan_outward_for_annotations(
                ink_interior,
                anchor_y=sys_top_line,
                direction=-1,
                max_reach=int(round(h * 0.14)),
                max_blank_gap=int(round(h * 0.052)),
                min_row_ink=5,
                extra_pad=extra_v_pad,
            )
            min_headroom = int(round(h * 0.055))
            y0 = min(y0, max(0, sys_top_line - min_headroom))
        else:
            y0 = max(0, inter_splits[idx - 1] - 4)

        if idx == len(systems) - 1:
            max_down_reach = min(int(round(h * 0.095)), max(0, int(h * 0.875) - sys_bot_line))
            y1 = _scan_outward_for_annotations(
                ink_interior,
                anchor_y=sys_bot_line,
                direction=+1,
                max_reach=max(int(round(h * 0.035)), max_down_reach),
                max_blank_gap=int(round(h * 0.032)),
                min_row_ink=5,
                extra_pad=extra_v_pad,
            )
            min_footroom = int(round(h * 0.035))
            y1 = max(y1, min(h - 1, sys_bot_line + min_footroom))
        else:
            y1 = min(h - 1, inter_splits[idx] + 4)

        band_ink = gray[y0 : y1 + 1, margin_l:margin_r] < 200
        col_sums = band_ink.sum(axis=0)
        ink_cols = np.where(col_sums >= 3)[0]
        if ink_cols.size > 0:
            content_x0 = int(ink_cols[0]) + margin_l
            content_x1 = int(ink_cols[-1]) + margin_l
        else:
            content_x0 = sys_x_left
            content_x1 = sys_x_right

        # Never clip inward past detected staff extents
        crop_floor_l = min(margin_l, max(0, sys_x_left - pad_x_left))
        crop_ceil_r = max(margin_r, min(w, sys_x_right + pad_x_right))
        x0 = max(crop_floor_l, min(sys_x_left, content_x0, min_staff_x0) - pad_x_left)
        if (sys_x_right - sys_x_left) >= 0.75 * (max_staff_x1 - min_staff_x0):
            x1 = min(crop_ceil_r, max(sys_x_right, content_x1, max_staff_x1) + pad_x_right)
        else:
            x1 = min(crop_ceil_r, max(sys_x_right, content_x1) + pad_x_right)

        cropped = img.crop((x0, y0, x1, y1))
        page_tag = (
            f"p{printed_page:02d}"
            if printed_page is not None
            else (f"pdf{pdf_page:03d}" if pdf_page is not None else image_path.stem)
        )
        out_name = f"{file_prefix}{cur_global:03d}_{page_tag}_s{idx + 1}.png"
        out_path = out_dir / out_name
        cropped.save(str(out_path))

        crops.append(
            SystemCrop(
                global_system_index=cur_global,
                page_system_index=idx + 1,
                pdf_page=pdf_page,
                printed_page=printed_page,
                source_image=str(image_path.resolve()),
                crop_path=str(out_path.resolve()),
                crop_bbox=[int(x0), int(y0), int(x1), int(y1)],
                crop_width_px=int(x1 - x0),
                crop_height_px=int(y1 - y0),
                detected_skew_deg=round(skew_deg, 3),
                treble_y_range=[int(treble.y_top), int(treble.y_bot)],
                tab_y_range=[int(tab.y_top), int(tab.y_bot)] if tab is not None else None,
                staff_x_range=[int(sys_x_left), int(sys_x_right)],
            )
        )
        cur_global += 1

    return crops


def slice_song_pages(
    page_entries: list[dict[str, Any]],
    out_dir: str | Path,
    manifest_path: str | Path | None = None,
    song_title: str | None = None,
    pdf_path: str | Path | None = None,
    margin_frac: tuple[float, float] | float | str | None = None,
) -> dict[str, Any]:
    """Slice all pages of a song sequentially, maintaining multi-page system continuity."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Clean stale system PNGs from previous runs in the same target directory
    for old_png in out_dir.glob("sys_*.png"):
        old_png.unlink()

    all_crops: list[SystemCrop] = []
    next_global = 1
    per_page_summary: list[dict[str, Any]] = []

    for entry in page_entries:
        img_path = Path(entry["path"])
        pdf_page = entry.get("pdf_page")
        printed_page = entry.get("printed_page")
        page_crops = slice_page_systems(
            image_path=img_path,
            out_dir=out_dir,
            global_start_index=next_global,
            pdf_page=pdf_page,
            printed_page=printed_page,
            pdf_path=entry.get("pdf_path", pdf_path),
            margin_frac=margin_frac,
        )
        all_crops.extend(page_crops)
        per_page_summary.append(
            {
                "pdf_page": pdf_page,
                "printed_page": printed_page,
                "source_image": str(img_path.resolve()),
                "system_count": len(page_crops),
                "global_system_range": (
                    [page_crops[0].global_system_index, page_crops[-1].global_system_index]
                    if page_crops
                    else []
                ),
            }
        )
        next_global += len(page_crops)

    manifest = {
        "song_title": song_title,
        "total_pages": len(page_entries),
        "total_systems": len(all_crops),
        "pages": per_page_summary,
        "systems": [asdict(c) for c in all_crops],
    }

    if manifest_path:
        mpath = Path(manifest_path)
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    return manifest


def _infer_pdf_page_from_name(path: Path) -> int | None:
    digits = "".join(ch for ch in path.stem if ch.isdigit())
    return int(digits) if digits else None


def main() -> None:
    parser = argparse.ArgumentParser(description="Slice score pages into per-system high-res PNGs.")
    parser.add_argument(
        "input_dir",
        help="Directory containing rendered page PNGs (or a single PNG file)",
    )
    parser.add_argument("-o", "--out-dir", required=True, help="Output directory for system PNGs")
    parser.add_argument(
        "--manifest",
        help="Path to write systems_manifest.json (defaults to <out-dir>/systems_manifest.json)",
    )
    parser.add_argument(
        "--printed-offset",
        type=int,
        default=0,
        help="Offset added to pdf_page to compute printed_page (e.g. -1 if pdf page 5 = printed page 4)",
    )
    parser.add_argument("--title", default=None, help="Optional song title stored in manifest")
    parser.add_argument(
        "--pdf",
        default=None,
        help="Optional source PDF path for vector staff-line auto-detection via PyMuPDF.",
    )
    parser.add_argument(
        "--margin-frac",
        default=None,
        help="Optional horizontal margin fraction override: '0.02' or '0.02,0.98'.",
    )
    args = parser.parse_args()

    inp = Path(args.input_dir)
    if inp.is_file():
        files = [inp]
    else:
        files = sorted(inp.glob("*.png"))

    entries: list[dict[str, Any]] = []
    for f in files:
        pdf_p = _infer_pdf_page_from_name(f)
        printed_p = (pdf_p + args.printed_offset) if pdf_p is not None else None
        entries.append({"path": str(f), "pdf_page": pdf_p, "printed_page": printed_p})

    manifest_path = (
        Path(args.manifest) if args.manifest else (Path(args.out_dir) / "systems_manifest.json")
    )
    manifest = slice_song_pages(
        page_entries=entries,
        out_dir=args.out_dir,
        manifest_path=manifest_path,
        song_title=args.title,
        pdf_path=args.pdf,
        margin_frac=args.margin_frac,
    )
    print(
        f"Sliced {manifest['total_systems']} systems across {manifest['total_pages']} pages -> {manifest_path.resolve()}"
    )
    for p in manifest["pages"]:
        print(
            f"  pdf p.{p['pdf_page']} (printed p.{p['printed_page']}): {p['system_count']} systems {p['global_system_range']}"
        )


if __name__ == "__main__":
    main()
