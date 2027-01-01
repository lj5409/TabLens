# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Deterministic blind auditor for fingerstyle guitar TAB scores.

Compares system PNGs, score JSON, analysis.json, and optional alphaTab inspect.json
(with boundsLookup optical coordinates) to flag:
  - BARLINE_COUNT_MISMATCH / ANALYSIS_SCORE_MISMATCH / ALPHATAB_INSPECT_MISMATCH
  - MISSING_BAR_IN_JSON / STRING_SHIFT / MISSING_JSON_STRING / EXTRA_JSON_STRING
  - BLOB_COUNT_MISMATCH (with visually verified sl_in / gr_c / ah_c exemptions)
  - TIE_END_UNEXPECTED_ATTACK (non-parenthesized large blob on tie-end-only string)
  - VERTICAL_VOICE_MISALIGNMENT (simultaneous multi-voice column string-set Jaccard < 0.50)
  - ONSET_SHIFT_MEDIUM / ONSET_SHIFT_LOW (boundsLookup DP or linear fallback)
  - LEADING_REST_GAP / TRAILING_REST_GAP / REST_GAP_MISMATCH
  - Human-authored audit_waivers.json with score_bar_sha256 staleness tracking
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from src.gp_builder.music_theory import (
    normalize_harmonic_fret,
    parse_time_signature,
    resolve_tuning,
)
from src.gp_builder.score_analysis import (
    check_analysis_score_parity,
    compute_bar_canonical_hash,
    extract_bar_attack_and_rest_profile,
    extract_voices,
    iter_bar_voice_events,
)
from src.pdf_tools.cv_primitives import (
    bridge_runs_1d,
    connected_components_2d,
    find_runs_1d,
    keep_horizontal_runs,
)
from src.pdf_tools.staff_geometry import (
    MeasureSpan,
    TabGeometry,
    detect_tab_geometry,
    load_analysis_systems,
)

UNWAIVABLE_RULES: frozenset[str] = frozenset(
    {
        "BARLINE_COUNT_MISMATCH",
        "ANALYSIS_SCORE_MISMATCH",
        "ALPHATAB_INSPECT_MISMATCH",
    }
)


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
# 1. Per-Measure Per-String Ink-Occupancy & Digit-Blob Detector
# ---------------------------------------------------------------------------


def _mask_wavy_arpeggio_rolls(
    gray: np.ndarray,
    geom: TabGeometry,
    x_a: int,
    x_b: int,
) -> np.ndarray:
    """Return a copy of the measure's TAB region with strum/brush arrows and wavy rolls erased."""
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

    min_h_run = max(14, int(round(0.55 * dy)))
    horiz = keep_horizontal_runs(dark, min_run_len=min_h_run)

    xs_abs = np.arange(x_a, x_b + 1, dtype=np.float64)
    col_idx = np.arange(sw, dtype=np.int32)
    for s in range(1, 7):
        ys_line = np.rint(geom.intercepts[s - 1] + geom.slope * xs_abs).astype(np.int32) - y_top
        valid = (ys_line >= 3) & (ys_line <= sh - 4)
        if not np.any(valid):
            continue
        vc = col_idx[valid]
        vy = ys_line[valid]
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
        fx0 = max(0, sx0 - 1)
        fx1 = min(sw - 1, sx1 + 1)
        roll_mask[sy0 : sy1 + 1, fx0 : fx1 + 1] |= non_line[sy0 : sy1 + 1, fx0 : fx1 + 1]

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

    rem_non_line = non_line & ~roll_mask
    if np.any(rem_non_line):
        conn = rem_non_line.copy()
        line_bridge = max(4, int(round(0.16 * dy)))
        if sh > 2 * line_bridge + 2:
            r_h = rem_non_line.copy()
            if sw > 2:
                r_h[:, 1:] |= rem_non_line[:, :-1]
                r_h[:, :-1] |= rem_non_line[:, 1:]
            has_above = np.zeros((sh, sw), dtype=np.bool_)
            has_below = np.zeros((sh, sw), dtype=np.bool_)
            for d in range(1, line_bridge + 1):
                has_above[d:, :] |= r_h[:-d, :]
                has_below[:-d, :] |= r_h[d:, :]
            conn |= horiz & dark & has_above & has_below

        max_w_tall = 1.2 * dy
        min_h_tall = 3.0 * dy
        max_w_med = 0.72 * dy
        min_h_med = 2.0 * dy

        for comp in connected_components_2d(conn, connectivity=8, return_coords=True):
            cc_w = comp["width"]
            cc_h = comp["height"]
            if (cc_w < max_w_tall and cc_h >= min_h_tall) or (cc_w < max_w_med and cc_h >= min_h_med):
                found_roll = True
                for cy, cx in comp["coords"]:
                    if rem_non_line[cy, cx]:
                        roll_mask[cy, cx] = True

    if not found_roll:
        return gray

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
    """Detect TAB digit/symbol blobs on each string 1..6 inside a single measure."""
    h, w = gray.shape
    dy = geom.dy

    margin = max(6, int(round(0.30 * dy)))
    x_a = measure.x_start + margin
    if measure.tab_clef_end_x is not None:
        x_a = max(x_a, measure.tab_clef_end_x)
    x_b = measure.x_end - margin

    blobs_by_string: dict[int, list[DigitBlob]] = {s: [] for s in range(1, 7)}
    near_ink_by_string: dict[int, int] = {s: 0 for s in range(1, 7)}

    if x_b <= x_a + 6:
        return blobs_by_string, near_ink_by_string

    work_gray = _mask_wavy_arpeggio_rolls(gray, geom, x_a, x_b)

    strip_r = max(7, int(round(0.46 * dy)))
    line_clear = max(4, int(round(0.15 * dy)))
    band_outer = max(line_clear + 3, int(round(0.43 * dy)))

    xs = np.arange(x_a, x_b + 1, dtype=np.int32)
    width_m = xs.size

    y_offset_curve = np.zeros((6, width_m), dtype=np.float32)
    if width_m >= 30:
        m_y0 = max(0, int(np.floor(min(geom.y_at(1, x_a), geom.y_at(1, x_b)) - 12)))
        m_y1 = min(h, int(np.ceil(max(geom.y_at(6, x_a), geom.y_at(6, x_b)) + 13)))
        sub_ink = work_gray[m_y0:m_y1, x_a : x_b + 1] < 192
        sub_h = keep_horizontal_runs(sub_ink, min_run_len=min(14, max(8, width_m // 18)))
        probe_offs = np.arange(-5, 6, dtype=np.int32)[:, None]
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
        offsets = np.arange(-strip_r, strip_r + 1, dtype=np.int32)[:, None]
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

        raw_runs = find_runs_1d(non_line_col >= 1)
        bridge_px = max(4, int(round(0.32 * dy)))
        runs = bridge_runs_1d(raw_runs, max_gap=bridge_px)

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
# 2. Tightened Visual Exemption Checks (sl_in, gr_c, ah_c, tie_end_only)
# ---------------------------------------------------------------------------


def _extract_string_nonline_mask(
    gray: np.ndarray,
    geom: TabGeometry,
    string: int,
    x_a: int,
    x_b: int,
) -> np.ndarray:
    """Extract binary non-staff-line mask in the rectified strip around string ``string``."""
    h, w = gray.shape
    dy = geom.dy
    xa = max(0, x_a)
    xb = min(w - 1, x_b)
    if xb <= xa:
        return np.zeros((1, 1), dtype=np.bool_)
    strip_r = max(7, int(round(0.46 * dy)))
    line_clear = max(3, int(round(0.14 * dy)))
    xs = np.arange(xa, xb + 1, dtype=np.int32)
    yc = np.rint(geom.intercepts[string - 1] + geom.slope * xs).astype(np.int32)
    offs = np.arange(-strip_r, strip_r + 1, dtype=np.int32)[:, None]
    ys_grid = np.clip(yc[None, :] + offs, 0, h - 1)
    xs_grid = np.broadcast_to(xs[None, :], ys_grid.shape)
    dark = gray[ys_grid, xs_grid] < 185
    # Zero out the horizontal staff-line core
    r_mid = strip_r
    dark[max(0, r_mid - line_clear + 1) : min(dark.shape[0], r_mid + line_clear), :] = False
    return dark


def _count_verified_slide_in_strokes(
    gray: np.ndarray,
    geom: TabGeometry,
    string: int,
    blobs: list[DigitBlob],
    x_a: int,
    x_b: int,
) -> int:
    """Count detected digit blobs on string that have a diagonal slide-in stroke in [x0 - 0.7*dy, x0]."""
    if not blobs:
        return 0
    dy = geom.dy
    h, w = gray.shape
    matched = 0
    win_w = max(5, int(round(0.7 * dy)))
    min_dx = max(2, int(round(0.18 * dy)))
    min_vspan = max(4, int(round(0.25 * dy)))
    strip_r = max(7, int(round(0.45 * dy)))
    line_clear = max(2, int(round(0.12 * dy)))

    for b in blobs:
        lx0 = max(x_a, b.x0 - win_w)
        lx1 = max(lx0, b.x0 - 1)
        if lx1 - lx0 + 1 < min_dx:
            continue
        xs = np.arange(lx0, lx1 + 1, dtype=np.int32)
        yc = np.rint(geom.intercepts[string - 1] + geom.slope * xs).astype(np.int32)
        offs = np.arange(-strip_r, strip_r + 1, dtype=np.int32)[:, None]
        ys_grid = np.clip(yc[None, :] + offs, 0, h - 1)
        xs_grid = np.broadcast_to(xs[None, :], ys_grid.shape)
        patch = gray[ys_grid, xs_grid] < 190
        r_mid = strip_r
        patch[max(0, r_mid - line_clear + 1) : min(patch.shape[0], r_mid + line_clear), :] = False
        for comp in connected_components_2d(patch, connectivity=8):
            if comp["width"] >= min_dx and comp["height"] >= min_vspan:
                matched += 1
                break
    return matched


def _count_verified_grace_exemptions(
    gray: np.ndarray,
    geom: TabGeometry,
    string: int,
    blobs: list[DigitBlob],
    x_a: int,
    x_b: int,
    median_digit_ink: float,
    median_digit_w: float,
) -> int:
    """Verify grace-note visual evidence: adjacent small CC (<0.45*med_ink within 0.8*dy) or fused wide blob (>=1.35*med_w)."""
    if not blobs:
        return 0
    dy = geom.dy
    matched = 0
    # Check fused wide blobs first
    for b in blobs:
        bw = b.x1 - b.x0 + 1
        if median_digit_w > 0 and bw >= 1.35 * median_digit_w:
            matched += 1

    # Check small adjacent CCs in raw unfiltered strip within 0.8*dy
    mask = _extract_string_nonline_mask(gray, geom, string, x_a, x_b)
    comps = connected_components_2d(mask, connectivity=8)
    max_dist = 0.8 * dy
    for comp in comps:
        if median_digit_ink > 0 and comp["area"] < 0.45 * median_digit_ink and comp["area"] >= 4:
            cx_abs = x_a + 0.5 * (comp["min_x"] + comp["max_x"])
            # Must be outside main blobs but within 0.8*dy of one
            for b in blobs:
                if b.x0 <= cx_abs <= b.x1:
                    break
                dist = min(abs(cx_abs - b.x0), abs(cx_abs - b.x1))
                if dist <= max_dist:
                    matched += 1
                    break
    return matched


def _count_verified_ah_pairs(blobs: list[DigitBlob], dy: float) -> int:
    """Count adjacent blob pairs on a string with center horizontal spacing <= 2.5*dy."""
    if len(blobs) < 2:
        return 0
    ordered = sorted(blobs, key=lambda b: b.x_center)
    pairs = 0
    i = 0
    max_dist = 2.5 * dy
    while i + 1 < len(ordered):
        if (ordered[i + 1].x_center - ordered[i].x_center) <= max_dist:
            pairs += 1
            i += 2
        else:
            i += 1
    return pairs


def _is_blob_parenthesized(
    gray: np.ndarray,
    geom: TabGeometry,
    string: int,
    blob: DigitBlob,
    x_a: int,
    x_b: int,
) -> bool:
    """Return True if thin vertical parenthesis arcs (width <= 0.18*dy) flank blob within 0.45*dy."""
    dy = geom.dy
    h, w = gray.shape
    win = max(4, int(round(0.45 * dy)))
    max_arc_w = max(2, int(round(0.18 * dy)))
    min_arc_h = max(5, int(round(0.35 * dy)))
    strip_r = max(7, int(round(0.46 * dy)))
    line_clear = max(2, int(round(0.12 * dy)))

    def has_thin_arc(sx0: int, sx1: int) -> bool:
        sx0 = max(x_a, sx0)
        sx1 = min(x_b, sx1)
        if sx1 < sx0:
            return False
        xs = np.arange(sx0, sx1 + 1, dtype=np.int32)
        yc = np.rint(geom.intercepts[string - 1] + geom.slope * xs).astype(np.int32)
        offs = np.arange(-strip_r, strip_r + 1, dtype=np.int32)[:, None]
        ys_grid = np.clip(yc[None, :] + offs, 0, h - 1)
        xs_grid = np.broadcast_to(xs[None, :], ys_grid.shape)
        patch = gray[ys_grid, xs_grid] < 190
        r_mid = strip_r
        patch[max(0, r_mid - line_clear + 1) : min(patch.shape[0], r_mid + line_clear), :] = False
        for comp in connected_components_2d(patch, connectivity=8):
            if comp["width"] <= max_arc_w and comp["height"] >= min_arc_h:
                return True
        return False

    return has_thin_arc(blob.x0 - win, blob.x0 - 1) and has_thin_arc(blob.x1 + 1, blob.x1 + win)


# ---------------------------------------------------------------------------
# 3. JSON Adapter, Onset Columns, Optical DP Alignment & Voice Alignment
# ---------------------------------------------------------------------------


def _extract_bar_json_strings(
    bar: dict[str, Any],
    bar_duration: Fraction | None = None,
) -> dict[str, Any]:
    """Backward-compatible adapter delegating to score_analysis.extract_bar_attack_and_rest_profile."""
    return extract_bar_attack_and_rest_profile(bar, bar_duration=bar_duration)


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


def _dp_align_sequences(
    cv_xs: list[float],
    exp_xs: list[float],
    gap_cost: float = 0.25,
) -> list[tuple[int, int]]:
    """Monotonic sequence DP aligning CV onset x_norms with expected optical x_norms."""
    n = len(cv_xs)
    m = len(exp_xs)
    if n == 0 or m == 0:
        return []
    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    back: list[list[tuple[int, int, str] | None]] = [[None] * (m + 1) for _ in range(n + 1)]

    for i in range(1, n + 1):
        dp[i][0] = i * gap_cost
        back[i][0] = (i - 1, 0, "del")
    for j in range(1, m + 1):
        dp[0][j] = j * gap_cost
        back[0][j] = (0, j - 1, "ins")

    for i in range(1, n + 1):
        for j in range(1, m + 1):
            c_match = dp[i - 1][j - 1] + abs(cv_xs[i - 1] - exp_xs[j - 1])
            c_del = dp[i - 1][j] + gap_cost
            c_ins = dp[i][j - 1] + gap_cost
            if c_match <= c_del and c_match <= c_ins:
                dp[i][j] = c_match
                back[i][j] = (i - 1, j - 1, "match")
            elif c_del <= c_ins:
                dp[i][j] = c_del
                back[i][j] = (i - 1, j, "del")
            else:
                dp[i][j] = c_ins
                back[i][j] = (i, j - 1, "ins")

    pairs: list[tuple[int, int]] = []
    i, j = n, m
    while i > 0 or j > 0:
        step = back[i][j]
        if step is None:
            break
        pi, pj, op = step
        if op == "match":
            pairs.append((i - 1, j - 1))
        i, j = pi, pj
    pairs.reverse()
    return pairs


def _build_expected_optical_columns(
    jinfo: dict[str, Any],
    bar_bounds: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], bool]:
    """Build expected onset columns E = [{onset, x_exp, strings}] using boundsLookup or linear fallback.

    Returns ``(expected_cols, used_bounds)``.
    """
    raw_cols: list[tuple[Fraction, frozenset[int]]] = jinfo.get("onset_columns") or []
    if not raw_cols:
        return [], False

    if isinstance(bar_bounds, dict) and isinstance(bar_bounds.get("beats"), list) and bar_bounds["beats"]:
        # Map rational onset -> list of optical x_norm from non-grace, non-rest beats
        x_by_onset: dict[Fraction, list[float]] = {}
        for bt in bar_bounds["beats"]:
            if not isinstance(bt, dict):
                continue
            if bt.get("is_grace") or bt.get("is_rest"):
                continue
            on_num = bt.get("onset_num")
            on_den = bt.get("onset_den")
            xn = bt.get("x_norm")
            if isinstance(on_num, int) and isinstance(on_den, int) and on_den > 0 and isinstance(xn, (int, float)):
                x_by_onset.setdefault(Fraction(on_num, on_den), []).append(float(xn))

        if x_by_onset:
            cols: list[dict[str, Any]] = []
            for onset_f, strings_f in raw_cols:
                xs = x_by_onset.get(onset_f)
                if xs:
                    cols.append(
                        {
                            "onset": onset_f,
                            "x_exp": sum(xs) / float(len(xs)),
                            "strings": set(strings_f),
                        }
                    )
            if cols:
                return cols, True

    # Fallback: linear bar_onset_ratios
    ratios = jinfo.get("bar_onset_ratios") or []
    if len(ratios) == len(raw_cols):
        return (
            [
                {"onset": onset_f, "x_exp": float(r), "strings": set(strings_f)}
                for (onset_f, strings_f), r in zip(raw_cols, ratios)
            ],
            False,
        )
    return [], False


def _has_leading_rest(jinfo: dict[str, Any]) -> bool:
    """Return True if any active voice begins with a rest at onset 0 (or bar starts with a rest)."""
    rest_spans = jinfo.get("rest_spans_by_voice") or {}
    for spans in rest_spans.values():
        for sp in spans:
            if sp.get("onset") == Fraction(0, 1):
                return True
    onset_cols = jinfo.get("onset_columns") or []
    if onset_cols and onset_cols[0][0] > Fraction(0, 1):
        return True
    return False


def _has_trailing_rest(jinfo: dict[str, Any], bar_dur: Fraction | None) -> bool:
    """Return True if any active voice ends with a rest reaching bar end."""
    rest_spans = jinfo.get("rest_spans_by_voice") or {}
    for spans in rest_spans.values():
        for sp in spans:
            on = sp.get("onset")
            dur = sp.get("duration")
            if isinstance(on, Fraction) and isinstance(dur, Fraction):
                if bar_dur is not None and on + dur >= bar_dur:
                    return True
    return False


def _compute_onset_and_voice_alignment(
    blobs_by_s: dict[int, list[DigitBlob]],
    jinfo: dict[str, Any],
    onset_cols: list[dict[str, Any]],
    bar_bounds: dict[str, Any] | None = None,
    bar_duration: Fraction | None = None,
    exclude_strings_for_voice: set[int] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compare CV onset columns against alphaTab boundsLookup (or linear fallback) via monotonic DP.

    Returns ``(onset_alignment_dict, findings_list)``.
    """
    det_x_norms_by_s = {str(s): [b.x_norm for b in blobs_by_s[s]] for s in range(1, 7)}
    json_ratios_by_s = jinfo["onset_ratios_by_string"]
    det_col_norms = [c["x_norm"] for c in onset_cols]
    json_col_ratios = jinfo["bar_onset_ratios"]

    exp_cols, used_bounds = _build_expected_optical_columns(jinfo, bar_bounds)
    findings: list[dict[str, Any]] = []
    shift_level: str | None = None
    max_dev = 0.0
    rest_gap_flags: list[str] = []
    voice_misaligned = False
    min_jaccard = 1.0

    if onset_cols and exp_cols:
        cv_xs = [float(c["x_norm"]) for c in onset_cols]
        exp_xs = [float(e["x_exp"]) for e in exp_cols]
        pairs = _dp_align_sequences(cv_xs, exp_xs, gap_cost=0.25)

        if pairs:
            if used_bounds:
                devs = [abs(cv_xs[ci] - exp_xs[ei]) for ci, ei in pairs]
                max_dev = max(devs)
            else:
                # Linear fallback without boundsLookup: compare relative internal spacing when >= 3 matched columns
                if len(pairs) >= 3:
                    c_matched = [cv_xs[ci] for ci, _ in pairs]
                    e_matched = [exp_xs[ei] for _, ei in pairs]
                    c_span = c_matched[-1] - c_matched[0]
                    e_span = e_matched[-1] - e_matched[0]
                    if c_span > 0.15 and e_span > 0.15:
                        devs = [
                            abs(((cx - c_matched[0]) / c_span) - ((ex - e_matched[0]) / e_span))
                            for cx, ex in zip(c_matched, e_matched)
                        ]
                        max_dev = max(devs)
            if max_dev >= 0.14:
                shift_level = "MEDIUM"
                findings.append(
                    {
                        "rule_code": "ONSET_SHIFT_MEDIUM",
                        "severity": "MEDIUM",
                        "string": None,
                        "message": f"Optical onset deviation max={max_dev:.3f} >= 0.14 ({'boundsLookup' if used_bounds else 'linear fallback'})",
                        "waived": False,
                        "waiver_reason": None,
                    }
                )
            elif max_dev >= 0.08:
                shift_level = "LOW"
                findings.append(
                    {
                        "rule_code": "ONSET_SHIFT_LOW",
                        "severity": "LOW",
                        "string": None,
                        "message": f"Optical onset deviation max={max_dev:.3f} >= 0.08 ({'boundsLookup' if used_bounds else 'linear fallback'})",
                        "waived": False,
                        "waiver_reason": None,
                    }
                )

            if used_bounds:
                # Leading rest gap check
                if (cv_xs[0] - exp_xs[0]) >= 0.12 and not _has_leading_rest(jinfo):
                    rest_gap_flags.append("LEADING_REST_GAP")
                    findings.append(
                        {
                            "rule_code": "LEADING_REST_GAP",
                            "severity": "MEDIUM",
                            "string": None,
                            "message": f"Leading whitespace gap on PDF (x_cv={cv_xs[0]:.3f} vs x_exp={exp_xs[0]:.3f}) with no leading rest in JSON",
                            "waived": False,
                            "waiver_reason": None,
                        }
                    )
                # Trailing rest gap check
                if (exp_xs[-1] - cv_xs[-1]) >= 0.12 and not _has_trailing_rest(jinfo, bar_duration):
                    rest_gap_flags.append("TRAILING_REST_GAP")
                    findings.append(
                        {
                            "rule_code": "TRAILING_REST_GAP",
                            "severity": "MEDIUM",
                            "string": None,
                            "message": f"Trailing whitespace gap on PDF (x_cv={cv_xs[-1]:.3f} vs x_exp={exp_xs[-1]:.3f}) with no trailing rest in JSON",
                            "waived": False,
                            "waiver_reason": None,
                        }
                    )
                # Mid-bar adjacent gap diff check
                for k in range(len(pairs) - 1):
                    c0, e0 = pairs[k]
                    c1, e1 = pairs[k + 1]
                    if c1 == c0 + 1 and e1 == e0 + 1:
                        gap_diff = abs((cv_xs[c1] - cv_xs[c0]) - (exp_xs[e1] - exp_xs[e0]))
                        if gap_diff >= 0.16:
                            rest_gap_flags.append("REST_GAP_MISMATCH")
                            findings.append(
                                {
                                    "rule_code": "REST_GAP_MISMATCH",
                                    "severity": "MEDIUM",
                                    "string": None,
                                    "message": f"Mid-bar onset spacing mismatch diff={gap_diff:.3f} >= 0.16 between cols {c0 + 1}-{c1 + 1}",
                                    "waived": False,
                                    "waiver_reason": None,
                                }
                            )
                            break

            # Multi-voice vertical string-set alignment (Jaccard < 0.50)
            excl = exclude_strings_for_voice or set()
            for ci, ei in pairs:
                cv_s = set(onset_cols[ci]["strings"]) - excl
                exp_s = set(exp_cols[ei]["strings"]) - excl
                if not cv_s or not exp_s:
                    continue
                if len(cv_s) >= 2 or len(exp_s) >= 2:
                    union_n = len(cv_s | exp_s)
                    jacc = len(cv_s & exp_s) / float(union_n) if union_n > 0 else 1.0
                    if jacc < min_jaccard:
                        min_jaccard = jacc
                    if jacc < 0.50:
                        voice_misaligned = True

            if voice_misaligned:
                findings.append(
                    {
                        "rule_code": "VERTICAL_VOICE_MISALIGNMENT",
                        "severity": "MEDIUM",
                        "string": None,
                        "message": f"Simultaneous vertical onset string-set Jaccard={min_jaccard:.2f} < 0.50 (possible cross-voice onset split/merge)",
                        "waived": False,
                        "waiver_reason": None,
                    }
                )

    alignment_dict = {
        "mode": "bounds_dp" if used_bounds else "linear_dp",
        "detected_x_norms_by_string": det_x_norms_by_s,
        "json_onset_ratios_by_string": json_ratios_by_s,
        "detected_onset_columns": det_col_norms,
        "json_onset_ratios": json_col_ratios,
        "expected_optical_columns": [round(e["x_exp"], 4) for e in exp_cols],
        "max_rel_dev": round(max_dev, 3),
        "shift_severity": shift_level,
        "rest_gap_flags": rest_gap_flags,
        "vertical_voice_misaligned": voice_misaligned,
        "min_column_jaccard": round(min_jaccard, 3),
    }
    return alignment_dict, findings


# ---------------------------------------------------------------------------
# 4. Cross-Artifact Parity: score.json <-> alphaTab inspect.json
# ---------------------------------------------------------------------------


def check_alphatab_inspect_parity(
    score: dict[str, Any],
    inspect_data: dict[str, Any],
) -> list[dict[str, Any]]:
    """Verify structural roundtrip parity between score.json and alphaTab inspect.json."""
    mismatches: list[dict[str, Any]] = []

    def _add(field: str, expected: Any, actual: Any, bar: int | None = None) -> None:
        loc = f"bar {bar} " if bar is not None else ""
        mismatches.append(
            {
                "rule_code": "ALPHATAB_INSPECT_MISMATCH",
                "severity": "HIGH",
                "bar": bar,
                "field": field,
                "expected": expected,
                "actual": actual,
                "message": f"{loc}{field}: score.json={expected!r} vs inspect.json={actual!r}",
            }
        )

    score_bars = score.get("bars") or []
    insp_bars = inspect_data.get("bars") or []
    if len(score_bars) != len(insp_bars):
        _add("bar_count", len(score_bars), len(insp_bars))

    track = score.get("track") or {}
    if "tuning" in track and isinstance(inspect_data.get("tuning"), dict):
        try:
            midi_l2h, _ = resolve_tuning(track["tuning"])
            exp_h2l = list(reversed(midi_l2h))
            act_h2l = inspect_data["tuning"].get("midiHighToLow")
            if isinstance(act_h2l, list) and exp_h2l != act_h2l:
                _add("tuning.midiHighToLow", exp_h2l, act_h2l)
        except ValueError:
            pass

    if "capo" in track and "capo" in inspect_data:
        if int(track.get("capo", 0)) != int(inspect_data.get("capo", 0)):
            _add("capo", int(track.get("capo", 0)), int(inspect_data.get("capo", 0)))

    insp_by_num: dict[int, dict[str, Any]] = {}
    for idx, ib in enumerate(insp_bars):
        if isinstance(ib, dict):
            bn = int(ib.get("bar", ib.get("number", idx + 1)))
            insp_by_num[bn] = ib

    for idx, bar in enumerate(score_bars):
        bnum = int(bar.get("number", idx + 1))
        ib = insp_by_num.get(bnum)
        if ib is None:
            continue

        # Aggregate score.json counts for this bar
        try:
            vmap = extract_voices(bar)
        except ValueError:
            continue

        s_non_empty_voices = 0
        s_beat_count = 0
        s_rest_count = 0
        s_note_count = 0
        s_tie_origins = 0
        s_slide_notes = 0
        s_nat_harmonics: list[tuple[int, float]] = []

        for _vi, beats in sorted(vmap.items()):
            if not beats:
                continue
            s_non_empty_voices += 1
            for bt in beats:
                if not isinstance(bt, dict):
                    continue
                s_beat_count += 1
                notes = bt.get("notes") or []
                is_rest = bool(bt.get("rest")) or len(notes) == 0
                if is_rest:
                    s_rest_count += 1
                    continue
                for n in notes:
                    if not isinstance(n, dict):
                        continue
                    s_note_count += 1
                    if n.get("tie_start"):
                        s_tie_origins += 1
                    sl = n.get("slide")
                    if sl:
                        s_slide_notes += 1
                    harm = n.get("harmonic")
                    if harm:
                        ht = harm.lower() if isinstance(harm, str) else str(harm.get("type", "")).lower()
                        if ht == "natural":
                            raw_hf = harm.get("fret") if isinstance(harm, dict) else n.get("fret")
                            if raw_hf is not None:
                                s_nat_harmonics.append((int(n.get("string", 0)), float(normalize_harmonic_fret(raw_hf))))

        # Aggregate inspect.json counts for this bar
        i_voices = ib.get("voices") or []
        i_non_empty_voices = 0
        i_beat_count = 0
        i_rest_count = 0
        i_note_count = 0
        i_tie_origins = 0
        i_slide_notes = 0
        i_nat_harmonics: list[tuple[int, float]] = []

        for iv in i_voices:
            if not isinstance(iv, dict):
                continue
            ibeats = iv.get("beats") or []
            if not ibeats:
                continue
            # Ignore alphaTab empty placeholder voices that contain only a single bar rest when score has fewer voices
            if iv.get("isEmpty"):
                continue
            i_non_empty_voices += 1
            for ibt in ibeats:
                if not isinstance(ibt, dict):
                    continue
                i_beat_count += 1
                inotes = ibt.get("notes") or []
                if ibt.get("isRest") or len(inotes) == 0:
                    i_rest_count += 1
                    continue
                for inn in inotes:
                    if not isinstance(inn, dict):
                        continue
                    i_note_count += 1
                    if inn.get("isTieOrigin"):
                        i_tie_origins += 1
                    if inn.get("slideIn") or inn.get("slideOut") or inn.get("slideInType") or inn.get("slideOutType"):
                        i_slide_notes += 1
                    iharm = inn.get("harmonic")
                    if isinstance(iharm, dict):
                        iht = str(iharm.get("type", "")).lower()
                        if iht == "natural":
                            hval = iharm.get("value", iharm.get("fret"))
                            if hval is not None:
                                # alphaTab string is 1..6 high-to-low or GP 1..6; match string if present
                                istr = int(inn.get("string", 0))
                                i_nat_harmonics.append((istr, float(normalize_harmonic_fret(hval))))

        if i_non_empty_voices != s_non_empty_voices:
            _add("non_empty_voices", s_non_empty_voices, i_non_empty_voices, bar=bnum)
        if i_beat_count != s_beat_count:
            _add("beat_count", s_beat_count, i_beat_count, bar=bnum)
        if i_rest_count != s_rest_count:
            _add("rest_count", s_rest_count, i_rest_count, bar=bnum)
        if i_note_count != s_note_count:
            _add("note_count", s_note_count, i_note_count, bar=bnum)
        if i_tie_origins != s_tie_origins:
            _add("tie_origin_count", s_tie_origins, i_tie_origins, bar=bnum)
        if i_slide_notes != s_slide_notes:
            _add("slide_note_count", s_slide_notes, i_slide_notes, bar=bnum)
        if sorted(s_nat_harmonics) != sorted(i_nat_harmonics):
            _add("natural_harmonics", sorted(s_nat_harmonics), sorted(i_nat_harmonics), bar=bnum)

    return mismatches


# ---------------------------------------------------------------------------
# 5. Shift Candidates, Waivers & Full Track/Album Audit
# ---------------------------------------------------------------------------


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
    """Check whether shifting JSON strings by -1 (up) or +1 (down) explains the discrepancy."""
    base_f1 = _set_f1(json_attack, detected)
    best_global_delta: int | None = None
    best_global_f1 = base_f1

    for delta in (-1, +1):
        shifted_valid = {s + delta for s in json_attack if 1 <= s + delta <= 6}
        inter = len(shifted_valid & detected)
        denom = len(json_attack) + len(detected)
        f1 = (2.0 * inter / float(denom)) if denom > 0 else 1.0
        if f1 > best_global_f1 + 1e-6:
            best_global_f1 = f1
            best_global_delta = delta

    partial_delta: int | None = None
    partial_explain: str | None = None
    if extra_json and missing_json:
        can_minus_1 = False
        explained_pairs_m1: list[str] = []
        for e in sorted(extra_json):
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


def _load_waivers(waivers_path: str | Path | None) -> list[dict[str, Any]]:
    if waivers_path is None:
        return []
    wp = Path(waivers_path)
    if not wp.is_file():
        return []
    raw = json.loads(wp.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return [w for w in raw if isinstance(w, dict)]
    if isinstance(raw, dict) and isinstance(raw.get("waivers"), list):
        return [w for w in raw["waivers"] if isinstance(w, dict)]
    return []


def audit_track(
    systems_dir: str | Path,
    score_json_path: str | Path,
    analysis_path: str | Path,
    track_slug: str | None = None,
    *,
    inspect_json_path: str | Path | None = None,
    waivers_path: str | Path | None = None,
) -> dict[str, Any]:
    """Audit all systems and bars of a single track against its *_full.json."""
    systems_dir = Path(systems_dir)
    score_json_path = Path(score_json_path)
    analysis_path = Path(analysis_path)

    score = json.loads(score_json_path.read_text(encoding="utf-8"))
    analysis_data = json.loads(analysis_path.read_text(encoding="utf-8"))
    systems_map = load_analysis_systems(analysis_path)

    inspect_data: dict[str, Any] | None = None
    if inspect_json_path is not None and Path(inspect_json_path).is_file():
        inspect_data = json.loads(Path(inspect_json_path).read_text(encoding="utf-8"))

    waivers_list = _load_waivers(waivers_path)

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
    bar_hash_by_num: dict[int, str] = {}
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
        bar_hash_by_num[bnum] = compute_bar_canonical_hash(bar)

    # Global cross-artifact parity checks (unwaivable)
    global_findings: list[dict[str, Any]] = []
    for m in check_analysis_score_parity(analysis_data, score):
        global_findings.append(
            {
                "rule_code": m["rule_code"],
                "severity": "HIGH",
                "bar": m.get("bar"),
                "field": m.get("field"),
                "expected": m.get("expected"),
                "actual": m.get("actual"),
                "message": f"{m.get('field')}: analysis={m.get('expected')!r} vs score={m.get('actual')!r}",
            }
        )

    if inspect_data is not None:
        global_findings.extend(check_alphatab_inspect_parity(score, inspect_data))

    bounds_map: dict[str, Any] = (
        inspect_data.get("bounds") if isinstance(inspect_data, dict) and isinstance(inspect_data.get("bounds"), dict) else {}
    )

    # Validate waivers against current canonical bar hashes
    stale_waivers: list[dict[str, Any]] = []
    active_waivers: dict[tuple[int, str, int | None], str] = {}
    for w in waivers_list:
        rc = str(w.get("rule_code", ""))
        if rc in UNWAIVABLE_RULES:
            stale_waivers.append({**w, "stale_reason": "unwaivable_global_rule"})
            continue
        w_bar = w.get("bar")
        w_hash = w.get("score_bar_sha256")
        if not isinstance(w_bar, int) or w_bar not in bar_hash_by_num:
            stale_waivers.append({**w, "stale_reason": "bar_not_found"})
            continue
        cur_hash = bar_hash_by_num[w_bar]
        if w_hash != cur_hash:
            stale_waivers.append(
                {**w, "stale_reason": "score_bar_sha256_mismatch", "current_sha256": cur_hash}
            )
            continue
        w_str = w.get("string")
        w_str_int = int(w_str) if isinstance(w_str, int) else None
        active_waivers[(w_bar, rc, w_str_int)] = str(w.get("reason", "human-waived"))

    system_reports: list[dict[str, Any]] = []
    bar_reports: list[dict[str, Any]] = []
    barline_mismatch_systems: list[str] = []
    skip_counts = {
        "skipped_count_mismatch": 0,
        "skipped_barline_mismatch": 0,
        "skipped_unparseable": 0,
    }

    for sys_entry in systems_map:
        sys_file = sys_entry["file"]
        sys_path = systems_dir / sys_file
        bar_start = int(sys_entry["bar_start"])
        bar_end = int(sys_entry["bar_end"])
        bar_count = int(sys_entry["bar_count"])

        try:
            geom = detect_tab_geometry(
                sys_path,
                expected_bar_count=bar_count,
                bar_start=bar_start,
            )
        except Exception as exc:
            skip_counts["skipped_unparseable"] += bar_count
            global_findings.append(
                {
                    "rule_code": "BARLINE_COUNT_MISMATCH",
                    "severity": "HIGH",
                    "bar": bar_start,
                    "field": "system_geometry",
                    "expected": bar_count,
                    "actual": 0,
                    "message": f"{sys_file}: geometry detection failed ({exc})",
                }
            )
            barline_mismatch_systems.append(sys_file)
            continue

        if not geom.barline_count_match:
            barline_mismatch_systems.append(sys_file)
            skip_counts["skipped_barline_mismatch"] += bar_count
            global_findings.append(
                {
                    "rule_code": "BARLINE_COUNT_MISMATCH",
                    "severity": "HIGH",
                    "bar": bar_start,
                    "field": "barline_count",
                    "expected": bar_count,
                    "actual": len(geom.measures),
                    "message": f"{sys_file} (bars {bar_start}-{bar_end}): detected {len(geom.measures)} bars vs expected {bar_count}",
                }
            )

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
            for bnum in range(bar_start, bar_end + 1):
                bar_reports.append(
                    {
                        "bar": bnum,
                        "system_file": sys_file,
                        "system_path": str(sys_path),
                        "severity": "HIGH",
                        "categories": ["BARLINE_COUNT_MISMATCH"],
                        "findings": [
                            {
                                "rule_code": "BARLINE_COUNT_MISMATCH",
                                "severity": "HIGH",
                                "string": None,
                                "message": f"Barline detector found {len(geom.measures)} vs expected {bar_count}",
                                "waived": False,
                                "waiver_reason": None,
                            }
                        ],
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
                        "findings": [
                            {
                                "rule_code": "MISSING_BAR_IN_JSON",
                                "severity": "HIGH",
                                "string": None,
                                "message": f"Mapped bar {bnum} missing from score.json",
                                "waived": False,
                                "waiver_reason": None,
                            }
                        ],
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

            # Compute bar-level median digit ink area and width for tightened exemptions
            all_bar_blobs = [b for s in range(1, 7) for b in blobs_by_s[s]]
            bar_median_ink = (
                float(np.median([b.top_px + b.bot_px for b in all_bar_blobs])) if all_bar_blobs else 0.0
            )
            bar_median_w = (
                float(np.median([b.x1 - b.x0 + 1 for b in all_bar_blobs])) if all_bar_blobs else 0.0
            )

            onset_cols = _cluster_onset_columns(blobs_by_s, geom.dy, x_a, x_b)
            # Exclude tie-end-only strings & artificial harmonic strings from vertical voice check
            excl_voice_strings = set(jinfo.get("tie_end_only_strings") or []) | {
                s for s in range(1, 7) if jinfo.get("ah_counts", {}).get(str(s), 0) > 0
            }
            bar_bounds = bounds_map.get(str(bnum))
            onset_alignment, onset_findings = _compute_onset_and_voice_alignment(
                blobs_by_s,
                jinfo,
                onset_cols,
                bar_bounds=bar_bounds,
                bar_duration=bar_dur_by_num.get(bnum),
                exclude_strings_for_voice=excl_voice_strings,
            )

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

            bar_findings: list[dict[str, Any]] = []
            categories: list[str] = []

            if extra_json:
                categories.append("EXTRA_JSON_STRING")
                for s in extra_json:
                    sev_s = "HIGH" if (jinfo["attack_counts"][str(s)] >= 2 or near_ink_by_s[s] < 8) else "MEDIUM"
                    bar_findings.append(
                        {
                            "rule_code": "EXTRA_JSON_STRING",
                            "severity": sev_s,
                            "string": s,
                            "message": f"String {s} has JSON attack(s) but no detected ink on PDF",
                            "waived": False,
                            "waiver_reason": None,
                        }
                    )
            if missing_json:
                categories.append("MISSING_JSON_STRING")
                for s in missing_json:
                    is_str_strong = s in missing_strong and (
                        strong_counts[str(s)] >= 2
                        or any(
                            (b.top_px + b.bot_px) >= 28 and b.top_px >= 9 and b.bot_px >= 9
                            for b in blobs_by_s[s]
                        )
                    )
                    sev_s = "HIGH" if is_str_strong else "MEDIUM"
                    bar_findings.append(
                        {
                            "rule_code": "MISSING_JSON_STRING",
                            "severity": sev_s,
                            "string": s,
                            "message": f"String {s} has detected ink on PDF ({len(blobs_by_s[s])} blob(s)) but no JSON notes",
                            "waived": False,
                            "waiver_reason": None,
                        }
                    )
            if shift_info["is_shift_candidate"]:
                categories.append(f"SHIFT_CANDIDATE({shift_info['recommended_delta']:+d})")
                bar_findings.append(
                    {
                        "rule_code": "STRING_SHIFT",
                        "severity": "HIGH",
                        "string": None,
                        "message": f"Likely string shift delta={shift_info['recommended_delta']:+d}",
                        "waived": False,
                        "waiver_reason": None,
                    }
                )

            # Tie-end-only unexpected attack check (non-parenthesized large blob >= 0.55 * bar_median_ink)
            for s in jinfo.get("tie_end_only_strings") or []:
                if not blobs_by_s[s] or bar_median_ink <= 0:
                    continue
                for b in blobs_by_s[s]:
                    if (b.top_px + b.bot_px) >= 0.55 * bar_median_ink:
                        if not _is_blob_parenthesized(gray, geom, s, b, x_a, x_b):
                            categories.append("TIE_END_UNEXPECTED_ATTACK")
                            bar_findings.append(
                                {
                                    "rule_code": "TIE_END_UNEXPECTED_ATTACK",
                                    "severity": "MEDIUM",
                                    "string": s,
                                    "message": f"String {s} is tie-end-only in JSON but has non-parenthesized large blob (area={b.top_px + b.bot_px}, median={bar_median_ink:.1f})",
                                    "waived": False,
                                    "waiver_reason": None,
                                }
                            )
                            break

            # Per-string digit-cluster count comparison with tightened visual exemptions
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

                verified_sl_in = (
                    min(sl_in, _count_verified_slide_in_strokes(gray, geom, s, blobs_by_s[s], x_a, x_b))
                    if sl_in > 0
                    else 0
                )
                verified_gr = (
                    min(
                        _count_verified_grace_exemptions(
                            gray, geom, s, blobs_by_s[s], x_a, x_b, bar_median_ink, bar_median_w
                        ),
                        gr_c,
                        1,
                    )
                    if gr_c > 0
                    else 0
                )
                verified_ah = min(ah_c, _count_verified_ah_pairs(blobs_by_s[s], geom.dy)) if ah_c > 0 else 0

                min_exp = max(1, att_c - sl_conn - verified_gr)
                max_exp = all_c + verified_sl_in + verified_ah
                if det_c < min_exp:
                    gap = min_exp - det_c
                elif det_c > max_exp:
                    gap = det_c - max_exp
                else:
                    gap = 0
                if gap >= 1:
                    if gap > max_blob_gap:
                        max_blob_gap = gap
                    sev_bcm = "HIGH" if gap >= 2 else "MEDIUM"
                    blob_count_mismatches.append(
                        {
                            "string": s,
                            "detected_blobs": det_c,
                            "json_attacks": att_c,
                            "json_all": all_c,
                            "gap": gap,
                            "severity": sev_bcm,
                        }
                    )
                    bar_findings.append(
                        {
                            "rule_code": "BLOB_COUNT_MISMATCH",
                            "severity": sev_bcm,
                            "string": s,
                            "message": f"String {s} blob count={det_c} outside [{min_exp}, {max_exp}] (JSON attacks={att_c}, all={all_c})",
                            "waived": False,
                            "waiver_reason": None,
                        }
                    )

            if blob_count_mismatches:
                categories.append("BLOB_COUNT_MISMATCH")

            # Append onset / rest gap / vertical voice alignment findings
            bar_findings.extend(onset_findings)
            if onset_alignment.get("shift_severity") is not None:
                categories.append("ONSET_CLUSTER_SHIFT")
            for rg in onset_alignment.get("rest_gap_flags") or []:
                categories.append(rg)
            if onset_alignment.get("vertical_voice_misaligned"):
                categories.append("VERTICAL_VOICE_MISALIGNMENT")

            # Within-occupied-set adjacent-string count swaps
            count_swaps: list[str] = []
            diffs_by_s = {s: len(blobs_by_s[s]) - jinfo["attack_counts"][str(s)] for s in range(1, 7)}
            for s in range(1, 6):
                d_cur = diffs_by_s[s]
                d_nxt = diffs_by_s[s + 1]
                if (d_cur <= -2 and d_nxt >= 2) or (d_cur >= 2 and d_nxt <= -2):
                    count_swaps.append(f"str {s}({d_cur:+d})<->str {s + 1}({d_nxt:+d})")
            if count_swaps and not shift_info["is_shift_candidate"]:
                categories.append("COUNT_SWAP_CANDIDATE")
                severe_swap = any(
                    (diffs_by_s[s] <= -3 and diffs_by_s[s + 1] >= 3)
                    or (diffs_by_s[s] >= 3 and diffs_by_s[s + 1] <= -3)
                    for s in range(1, 6)
                )
                first_s = next(
                    s
                    for s in range(1, 6)
                    if (diffs_by_s[s] <= -2 and diffs_by_s[s + 1] >= 2)
                    or (diffs_by_s[s] >= 2 and diffs_by_s[s + 1] <= -2)
                )
                shift_info["is_shift_candidate"] = True
                shift_info["recommended_delta"] = +1 if diffs_by_s[first_s] < 0 else -1
                shift_info["partial_shift_detail"] = "count-swap: " + ", ".join(count_swaps)
                bar_findings.append(
                    {
                        "rule_code": "STRING_SHIFT",
                        "severity": "HIGH" if severe_swap else "MEDIUM",
                        "string": None,
                        "message": f"Adjacent-string count swap ({shift_info['partial_shift_detail']})",
                        "waived": False,
                        "waiver_reason": None,
                    }
                )

            # Apply active human waivers to bar_findings
            for f in bar_findings:
                key = (bnum, f["rule_code"], f.get("string"))
                if key in active_waivers:
                    f["waived"] = True
                    f["waiver_reason"] = active_waivers[key]

            # Derive effective bar severity from unwaived findings
            unwaived_high = any(f["severity"] == "HIGH" and not f["waived"] for f in bar_findings)
            unwaived_med = any(f["severity"] == "MEDIUM" and not f["waived"] for f in bar_findings)
            unwaived_shift = any(f["rule_code"] == "STRING_SHIFT" and not f["waived"] for f in bar_findings)
            has_any_nonlow = any(f["severity"] in ("HIGH", "MEDIUM") for f in bar_findings)
            all_nonlow_waived = has_any_nonlow and not unwaived_high and not unwaived_med

            if unwaived_high:
                severity = "HIGH"
            elif unwaived_med:
                severity = "MEDIUM"
            elif all_nonlow_waived:
                severity = "WAIVED"
            else:
                severity = "OK"

            if not unwaived_shift and severity == "WAIVED":
                shift_info["is_shift_candidate"] = False

            bar_reports.append(
                {
                    "bar": bnum,
                    "score_bar_sha256": bar_hash_by_num.get(bnum),
                    "system_file": sys_file,
                    "system_path": str(sys_path),
                    "severity": severity,
                    "categories": list(dict.fromkeys(categories)),
                    "findings": bar_findings,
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
    waived_bars = [b for b in bar_reports if b["severity"] == "WAIVED"]
    shift_bars = [
        b
        for b in bar_reports
        if b["severity"] != "WAIVED" and (b.get("shift") or {}).get("is_shift_candidate")
    ]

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
            "waived_count": len(waived_bars),
            "ok_count": len(bar_reports) - len(high_bars) - len(med_bars) - len(waived_bars),
            "shift_candidate_count": len(shift_bars),
            "global_finding_count": len(global_findings),
            "high_bars": [b["bar"] for b in high_bars],
            "medium_bars": [b["bar"] for b in med_bars],
            "waived_bars": [b["bar"] for b in waived_bars],
            "shift_candidate_bars": [b["bar"] for b in shift_bars],
        },
        "global_findings": global_findings,
        "stale_waivers": stale_waivers,
        "skip_counts": skip_counts,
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
    lines.append("# Deterministic CV TAB-String Occupancy Audit Report")
    lines.append("")
    tot = album_report["totals"]
    lines.append("## Executive Summary")
    lines.append("")
    lines.append(
        f"- **Total tracks audited**: {tot['tracks']} ({tot['total_systems']} systems, {tot['total_bars']} bars)"
    )
    lines.append(
        f"- **Barline geometry matches**: {tot['total_systems'] - tot['barline_mismatch_systems']}/{tot['total_systems']} systems"
    )
    lines.append("")
    lines.append(
        "| Track | Model Used | Systems | Total Bars | Barline Mismatches | High | Medium | Shift |"
    )
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    for tr in album_report["tracks"]:
        s = tr["summary"]
        lines.append(
            f"| `{tr['track_slug']}` ({tr['title']}) | {tr['model_used']} | "
            f"{s['total_systems']} | {s['total_bars']} | {s['barline_mismatch_systems']} | "
            f"**{s['high_count']}** | {s['medium_count']} | {s['shift_candidate_count']} |"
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
        inspect_cand = track_dir / "render" / "inspect.json"
        waivers_cand = track_dir / "audit_waivers.json"
        tr = audit_track(
            systems_dir=sys_dir,
            score_json_path=full_json,
            analysis_path=analysis_json,
            track_slug=track_dir.name,
            inspect_json_path=inspect_cand if inspect_cand.is_file() else None,
            waivers_path=waivers_cand if waivers_cand.is_file() else None,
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

    for stats in by_model.values():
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
