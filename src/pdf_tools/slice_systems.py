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


def detect_staff_bands(gray: np.ndarray) -> tuple[list[StaffBand], float]:
    """Detect individual 5-line and 6-line staves on a grayscale score page.

    Returns (staves, skew_degrees).
    """
    h, w = gray.shape
    margin_l = int(w * 0.09)
    margin_r = int(w * 0.92)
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

    # Group consecutive staff lines into staves based on uniform vertical spacing.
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
            overlap = min(prev_x1, cur_x1) - max(prev_x0, cur_x0)
            if overlap < min_span * 0.55:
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


def pair_grand_staves(staves: list[StaffBand], page_height: int) -> list[tuple[StaffBand, StaffBand | None]]:
    """Pair each standard treble staff with the TAB staff directly beneath it."""
    systems: list[tuple[StaffBand, StaffBand | None]] = []
    # Internal treble-to-TAB gap is typically 4-7% of page height; inter-system gap is >= 11%.
    max_pair_gap = int(round(page_height * 0.088))
    i = 0
    while i < len(staves):
        cur = staves[i]
        if i + 1 < len(staves):
            nxt = staves[i + 1]
            gap = nxt.y_top - cur.y_bot
            x_overlap = min(cur.x_right, nxt.x_right) - max(cur.x_left, nxt.x_left)
            min_w = min(cur.x_right - cur.x_left, nxt.x_right - nxt.x_left)
            looks_like_treble_tab = (
                (cur.line_count == 5 and nxt.line_count == 6)
                or (nxt.avg_spacing >= cur.avg_spacing * 1.15 and cur.line_count <= 5 and nxt.line_count >= 5)
            )
            if 0 < gap <= max_pair_gap and x_overlap > min_w * 0.65 and looks_like_treble_tab:
                systems.append((cur, nxt))
                i += 2
                continue
        systems.append((cur, None))
        i += 1
    return systems


def _find_whitespace_split(
    ink_region: np.ndarray, y_start: int, y_end: int, min_row_ink: int = 3
) -> int:
    """Find the center of the widest clean whitespace band in [y_start, y_end)."""
    if y_end <= y_start:
        return y_start
    sub = ink_region[y_start:y_end, :]
    row_sum = sub.sum(axis=1)
    is_white = row_sum <= min_row_ink
    white_runs = _find_runs_1d(is_white)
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
) -> list[SystemCrop]:
    """Detect and crop all grand-staff systems on a single page image."""
    image_path = Path(image_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    img = Image.open(image_path)
    gray = np.asarray(img.convert("L"))
    h, w = gray.shape

    staves, skew_deg = detect_staff_bands(gray)
    systems = pair_grand_staves(staves, page_height=h)
    if not systems:
        return []

    margin_l = int(w * 0.095)
    margin_r = int(w * 0.915)
    ink_interior = gray[:, margin_l:margin_r] < 200

    min_staff_x0 = min(s[0].x_left for s in systems)
    max_staff_x1 = max(s[0].x_right for s in systems)

    pad_x_left = max(80, int(round(w * 0.045)))
    pad_x_right = max(80, int(round(w * 0.045)))
    extra_v_pad = max(36, int(round(h * 0.011)))

    inter_splits: list[int] = []
    for idx in range(len(systems) - 1):
        upper_bot = systems[idx][1].y_bot if systems[idx][1] is not None else systems[idx][0].y_bot
        lower_top = systems[idx + 1][0].y_top
        split_y = _find_whitespace_split(ink_interior, upper_bot + 10, lower_top - 10)
        inter_splits.append(split_y)

    crops: list[SystemCrop] = []
    cur_global = global_start_index

    for idx, (treble, tab) in enumerate(systems):
        sys_top_line = treble.y_top
        sys_bot_line = tab.y_bot if tab is not None else treble.y_bot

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
            y0 = max(0, inter_splits[idx - 1] - int(round(extra_v_pad * 0.35)))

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
            y1 = min(h - 1, inter_splits[idx] + int(round(extra_v_pad * 0.35)))

        band_ink = gray[y0 : y1 + 1, margin_l:margin_r] < 200
        col_sums = band_ink.sum(axis=0)
        ink_cols = np.where(col_sums >= 3)[0]
        if ink_cols.size > 0:
            content_x0 = int(ink_cols[0]) + margin_l
            content_x1 = int(ink_cols[-1]) + margin_l
        else:
            content_x0 = treble.x_left
            content_x1 = treble.x_right

        x0 = max(margin_l, min(treble.x_left, content_x0, min_staff_x0) - pad_x_left)
        if (treble.x_right - treble.x_left) >= 0.75 * (max_staff_x1 - min_staff_x0):
            x1 = min(margin_r, max(treble.x_right, content_x1, max_staff_x1) + pad_x_right)
        else:
            x1 = min(margin_r, max(treble.x_right, content_x1) + pad_x_right)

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
                staff_x_range=[int(treble.x_left), int(treble.x_right)],
            )
        )
        cur_global += 1

    return crops


def slice_song_pages(
    page_entries: list[dict[str, Any]],
    out_dir: str | Path,
    manifest_path: str | Path | None = None,
    song_title: str | None = None,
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
