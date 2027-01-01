# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Pure visual color-coded guide renderer and side-by-side/stacked review strip composer.

Strict isolation invariant: this module MUST NEVER import ``score_auditor`` or any
CV digit-blob / onset-column detector. All visual guides are purely geometric.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from src.gp_builder.music_theory import parse_time_signature
from src.pdf_tools.staff_geometry import (
    MeasureSpan,
    TabGeometry,
    _format_bar_badge,
    _resolve_display_bar_offset,
    detect_tab_geometry,
    load_analysis_systems,
)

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


def parse_bars_filter(bars_spec: str | None) -> set[int] | None:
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
    src = ms if isinstance(ms, dict) else analysis_data
    default_ts = str(src.get("time_signature", analysis_data.get("time_signature", "4/4")))
    changes: dict[int, str] = {}
    for ch in src.get("time_signature_changes") or []:
        if not isinstance(ch, dict):
            continue
        bnum = ch.get("json_bar", ch.get("bar"))
        ts = ch.get("time_signature")
        if bnum is not None and ts:
            changes[int(bnum)] = str(ts)
    smap = analysis_data.get("systems_map") or []
    max_bar = max((int(e.get("bar_end", 0)) for e in smap if isinstance(e, dict)), default=0)
    meters: dict[int, str] = {}
    cur = default_ts
    for b in range(1, max_bar + 1):
        if b in changes:
            cur = changes[b]
        meters[b] = cur
    return meters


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

    if hdr_pad >= 24:
        draw.line([(0, hdr_pad - 1), (new_w, hdr_pad - 1)], fill=(226, 232, 240, 220), width=1)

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
        for entry in load_analysis_systems(Path(analysis_path)):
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


def render_guided_bar(
    image_path: str | Path,
    out_path: str | Path,
    geom: TabGeometry,
    measure: MeasureSpan,
    display_bar_offset: int = 0,
    time_signature: str | None = None,
    zoom: float = 1.5,
) -> dict[str, Any]:
    """Render a purely geometric 1-bar zoomed color-coded PNG (zero CV blob/onset overlays)."""
    image_path = Path(image_path)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    base_rgb = Image.open(image_path).convert("RGB")
    gray = np.asarray(base_rgb.convert("L"))
    h, w = gray.shape
    dy = geom.dy

    margin_m = max(6, int(round(0.30 * dy)))
    x_a = measure.x_start + margin_m
    if measure.tab_clef_end_x is not None:
        x_a = max(x_a, measure.tab_clef_end_x)
    x_b = measure.x_end - margin_m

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

    eff_zoom = max(1.0, min(2.5, float(zoom)))
    z_w = int(round(crop_w * eff_zoom))
    z_h = int(round(h * eff_zoom))
    if abs(eff_zoom - 1.0) > 1e-3:
        tinted_crop = tinted_crop.resize((z_w, z_h), Image.Resampling.LANCZOS)

    dy_z = dy * eff_zoom
    left_pad = max(56, int(round(2.1 * dy_z)))
    right_pad = max(56, int(round(2.1 * dy_z)))
    top_pad = max(62, int(round(2.0 * dy_z)))
    bot_pad = max(18, int(round(0.6 * dy_z)))

    final_w = z_w + left_pad + right_pad
    final_h = z_h + top_pad + bot_pad
    canvas = Image.new("RGB", (final_w, final_h), (255, 255, 255))
    canvas.paste(tinted_crop, (left_pad, top_pad))
    canvas_rgba = canvas.convert("RGBA")
    overlay = Image.new("RGBA", (final_w, final_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Header background only (zero CV footer strip)
    draw.rectangle([0, 0, final_w, top_pad - 1], fill=(248, 250, 252, 255))
    draw.line([(0, top_pad - 1), (final_w, top_pad - 1)], fill=(203, 213, 225, 255), width=2)

    bar_label = _format_bar_badge(measure.bar_number, measure.local_index, display_bar_offset=display_bar_offset)
    title_txt = f"{bar_label}  [{time_signature}]" if time_signature else bar_label
    hdr_font = _load_font(max(16, int(round(0.62 * dy_z))), bold=True)
    draw.text((16, int(round(top_pad * 0.34))), title_txt, fill=(15, 23, 42, 255), font=hdr_font, anchor="lm")

    # Purely geometric uniform beat-division ruler based only on time_signature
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
            "geometric beat reference grid",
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

    final_img = Image.alpha_composite(canvas_rgba, overlay).convert("RGB")
    final_img.save(str(out_path))

    return {
        "bar": measure.bar_number,
        "display_label": bar_label,
        "source_system": image_path.name,
        "out_path": str(out_path),
        "width_px": final_w,
        "height_px": final_h,
    }


def generate_bars_guided_dir(
    systems_dir: str | Path,
    out_dir: str | Path,
    analysis_path: str | Path | None = None,
    bars_filter: set[int] | None = None,
    zoom: float = 1.5,
) -> dict[str, Any]:
    """Generate purely geometric 1-bar zoomed PNGs (`bar_NNN.png`) for all or selected bars."""
    systems_dir = Path(systems_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    analysis_data: dict[str, Any] | None = None
    sys_meta_by_file: dict[str, dict[str, Any]] = {}
    if analysis_path is not None and Path(analysis_path).is_file():
        analysis_data = json.loads(Path(analysis_path).read_text(encoding="utf-8"))
        for entry in load_analysis_systems(Path(analysis_path)):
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


def compose_review_strips(
    bars_guided_dir: str | Path,
    rendered_bars_dir: str | Path,
    bar_numbers: list[int] | set[int],
    out_dir: str | Path,
) -> dict[str, Any]:
    """Stack original 1-bar guided crops above rendered bar crops into ``bar_NNN_compare.png``."""
    orig_dir = Path(bars_guided_dir)
    rend_dir = Path(rendered_bars_dir)
    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)

    # Clean stale comparison strips before writing
    for stale in out_p.glob("bar_*_compare.png"):
        stale.unlink()

    strips: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    hdr_h = 34
    label_h = 24
    div_h = 6
    hdr_font = _load_font(16, bold=True)
    sub_font = _load_font(13, bold=True)

    for bnum in sorted({int(b) for b in bar_numbers}):
        orig_path = orig_dir / f"bar_{bnum:03d}.png"
        rend_path = rend_dir / f"bar_{bnum:03d}.png"
        if not orig_path.is_file() or not rend_path.is_file():
            missing = []
            if not orig_path.is_file():
                missing.append(str(orig_path))
            if not rend_path.is_file():
                missing.append(str(rend_path))
            skipped.append({"bar": bnum, "reason": f"missing input(s): {', '.join(missing)}"})
            continue

        with Image.open(orig_path) as im_o, Image.open(rend_path) as im_r:
            orig_img = im_o.convert("RGB")
            rend_img = im_r.convert("RGB")

        target_w = max(orig_img.width, rend_img.width)
        if orig_img.width != target_w:
            new_h = max(1, int(round(orig_img.height * (target_w / float(orig_img.width)))))
            orig_img = orig_img.resize((target_w, new_h), Image.Resampling.LANCZOS)
        if rend_img.width != target_w:
            new_h = max(1, int(round(rend_img.height * (target_w / float(rend_img.width)))))
            rend_img = rend_img.resize((target_w, new_h), Image.Resampling.LANCZOS)

        total_h = hdr_h + label_h + orig_img.height + div_h + label_h + rend_img.height
        canvas = Image.new("RGB", (target_w, total_h), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)

        # Top banner
        draw.rectangle([0, 0, target_w, hdr_h - 1], fill=(15, 23, 42))
        draw.text((14, hdr_h // 2), f"Bar {bnum} — Original (Top) vs alphaTab Render (Bottom)", fill=(255, 255, 255), font=hdr_font, anchor="lm")

        # Original section
        y_cur = hdr_h
        draw.rectangle([0, y_cur, target_w, y_cur + label_h - 1], fill=(241, 245, 249))
        draw.text((14, y_cur + label_h // 2), "ORIGINAL SCORE", fill=(30, 41, 59), font=sub_font, anchor="lm")
        y_cur += label_h
        canvas.paste(orig_img, (0, y_cur))
        y_cur += orig_img.height

        # Divider
        draw.rectangle([0, y_cur, target_w, y_cur + div_h - 1], fill=(59, 130, 246))
        y_cur += div_h

        # Rendered section
        draw.rectangle([0, y_cur, target_w, y_cur + label_h - 1], fill=(241, 245, 249))
        draw.text((14, y_cur + label_h // 2), "ALPHATAB RENDER", fill=(30, 41, 59), font=sub_font, anchor="lm")
        y_cur += label_h
        canvas.paste(rend_img, (0, y_cur))

        out_file = out_p / f"bar_{bnum:03d}_compare.png"
        canvas.save(str(out_file))
        strips.append(
            {
                "bar": bnum,
                "out_path": str(out_file),
                "width_px": target_w,
                "height_px": total_h,
            }
        )

    return {
        "out_dir": str(out_p),
        "count": len(strips),
        "strips": strips,
        "skipped": skipped,
    }
