#!/usr/bin/env python3
# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Rebuild a pure-vector HD Guitar Pro PDF edition of a scanned songbook.

Preserves front/back matter and photo pages verbatim from the original PDF,
replaces score pages with pure-vector Guitar Pro 8 PDF exports matching the
book page-for-page and system-for-system, redacts GP8's `i/N` page footers,
stamps authentic bottom-centered book page numbers, composites hybrid
score+photo pages cleanly, and repacks any track whose GP8 page breaks differ
from the book purely in vector space (zero rasterization).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

import pymupdf

A4_W = 595.276
A4_H = 841.890

FOOTER_RE = re.compile(r"^\d+/\d+$")
BOOK_PAGE_FONT = "helv"
BOOK_PAGE_SIZE = 9.0
BOOK_PAGE_BASELINE_Y = 828.5  # Clear of GP8 copyright (ends ~813.5) & page edge (841.89)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def stamp_book_page_number(page: pymupdf.Page, printed_page: int) -> None:
    """Stamp a crisp vector printed page number bottom-centered on the page."""
    label = str(printed_page)
    text_w = pymupdf.get_text_length(label, fontname=BOOK_PAGE_FONT, fontsize=BOOK_PAGE_SIZE)
    x = (page.rect.width - text_w) / 2.0
    page.insert_text(
        pymupdf.Point(x, BOOK_PAGE_BASELINE_Y),
        label,
        fontname=BOOK_PAGE_FONT,
        fontsize=BOOK_PAGE_SIZE,
        color=(0, 0, 0),
    )


def redact_gp8_page_footer(page: pymupdf.Page) -> list[str]:
    """Redact GP8's bottom-right `i/N` footer without rasterizing vectors."""
    removed: list[str] = []
    for w in page.get_text("words"):
        x0, y0, x1, y1, word = w[:5]
        if y0 > 760 and x0 > 450 and FOOTER_RE.match(word):
            rect = pymupdf.Rect(x0 - 1.5, y0 - 1.0, x1 + 1.5, y1 + 1.0)
            page.add_redact_annot(rect, fill=(1, 1, 1))
            removed.append(word)
    if removed:
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        )
    return removed


def _clean_cut_y(page: pymupdf.Page, g0: float, g1: float) -> float:
    """Return the midpoint of the longest zero-ink horizontal strip in [g0, g1]."""
    y_start = int(g0)
    y_end = max(y_start + 1, int(g1) + 1)
    occ = [0] * (y_end - y_start)

    for dr in page.get_drawings():
        r = dr["rect"]
        # Skip compound staff-line paths that span multiple systems vertically.
        if r.height >= 150 or r.y1 <= g0 or r.y0 >= g1:
            continue
        for y in range(max(y_start, int(r.y0)), min(y_end, int(r.y1) + 1)):
            occ[y - y_start] += 1

    for b in page.get_text("dict")["blocks"]:
        if b.get("type") != 0:
            continue
        for line in b["lines"]:
            for span in line["spans"]:
                if not span["text"].strip():
                    continue
                r = span["bbox"]
                if r[3] <= g0 or r[1] >= g1:
                    continue
                for y in range(max(y_start, int(r[1])), min(y_end, int(r[3]) + 1)):
                    occ[y - y_start] += 1

    best_len = 0
    best_s = None
    cur_len = 0
    cur_s = 0
    for idx, val in enumerate(occ):
        if val == 0:
            if cur_len == 0:
                cur_s = idx
            cur_len += 1
            if cur_len > best_len:
                best_len = cur_len
                best_s = cur_s
        else:
            cur_len = 0

    if best_s is not None and best_len > 0:
        return float(y_start + best_s + best_len / 2.0)
    return float((g0 + g1) / 2.0)


def _tight_y_bounds(page: pymupdf.Page, y_lo: float, y_hi: float, pad: float = 2.0) -> tuple[float, float]:
    """Find tight ink vertical bounds inside [y_lo, y_hi], padded slightly."""
    min_y = y_hi
    max_y = y_lo
    found = False

    for dr in page.get_drawings():
        r = dr["rect"]
        if r.height >= 150:
            continue
        if r.y0 >= y_lo and r.y1 <= y_hi:
            min_y = min(min_y, r.y0)
            max_y = max(max_y, r.y1)
            found = True

    for b in page.get_text("dict")["blocks"]:
        if b.get("type") != 0:
            continue
        for line in b["lines"]:
            for span in line["spans"]:
                if not span["text"].strip():
                    continue
                r = span["bbox"]
                if r[1] >= y_lo and r[3] <= y_hi:
                    min_y = min(min_y, r[1])
                    max_y = max(max_y, r[3])
                    found = True

    if not found:
        return y_lo, y_hi
    return max(y_lo, min_y - pad), min(y_hi, max_y + pad)


def extract_track_system_clips(
    gp_doc: pymupdf.Document, audit_track: dict[str, Any]
) -> tuple[tuple[int, pymupdf.Rect], tuple[int, pymupdf.Rect], list[dict[str, Any]]]:
    """Extract header rect, copyright rect (no i/N), and per-system clip rects."""
    p0 = gp_doc[0]
    p0_bands = audit_track["pages"][0]["system_bands_pt"]
    header_cut = _clean_cut_y(p0, 130.0, p0_bands[0]["y_top"])
    header_rect = pymupdf.Rect(0.0, 0.0, p0.rect.width, header_cut)

    # Copyright text sits at x=203..393, y=796..814; GP8 i/N is at x=535..553.
    copyright_rect = pymupdf.Rect(40.0, 792.0, 500.0, 818.0)

    systems: list[dict[str, Any]] = []
    for p_idx, pg_audit in enumerate(audit_track["pages"]):
        page = gp_doc[p_idx]
        bands = pg_audit["system_bands_pt"]
        bns = pg_audit["detected_bar_numbers"]

        top_bound = header_cut if p_idx == 0 else 5.0
        bot_bound = 785.0

        cuts = [top_bound]
        for i in range(len(bands) - 1):
            cut = _clean_cut_y(page, bands[i]["y_bottom"], bands[i + 1]["y_top"])
            cuts.append(cut)
        cuts.append(bot_bound)

        for i, band in enumerate(bands):
            ty0, ty1 = _tight_y_bounds(page, cuts[i], cuts[i + 1], pad=2.5)
            # Ensure we always cover the audit's detected staff band plus a margin.
            y0 = min(ty0, band["y_top"] - 2.0)
            y1 = max(ty1, band["y_bottom"] + 2.0)
            y0 = max(cuts[i], y0)
            y1 = min(cuts[i + 1], y1)
            clip = pymupdf.Rect(0.0, y0, page.rect.width, y1)
            first_bar = bns[i]["bar"] if i < len(bns) else None
            systems.append(
                {
                    "src_page_idx": p_idx,
                    "clip": clip,
                    "first_bar": first_bar,
                    "height": clip.height,
                    "width": clip.width,
                }
            )
    return (0, header_rect), (0, copyright_rect), systems


def compose_repacked_pages(
    out_doc: pymupdf.Document,
    gp_doc: pymupdf.Document,
    audit_track: dict[str, Any],
    book_pages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Repack a track's pure-vector systems onto book pages matching systems_per_page."""
    (hdr_pg, hdr_rect), (cpr_pg, cpr_rect), systems = extract_track_system_clips(gp_doc, audit_track)

    expected_total = sum(len(bp["systems"]) for bp in book_pages)
    if len(systems) != expected_total:
        raise ValueError(
            f"Track {audit_track['track_num']}: detected {len(systems)} systems, "
            f"expected {expected_total}"
        )

    # Verify bar sequence matches book page_map.
    expected_bars = [s["start_bar"] for bp in book_pages for s in bp["systems"]]
    actual_bars = [s["first_bar"] for s in systems]
    if actual_bars != expected_bars:
        raise ValueError(
            f"Track {audit_track['track_num']}: bar sequence mismatch!\n"
            f"  expected: {expected_bars}\n"
            f"  actual:   {actual_bars}"
        )

    repack_log: list[dict[str, Any]] = []
    sys_cursor = 0
    for bp_idx, bp in enumerate(book_pages):
        n_sys = len(bp["systems"])
        page_sys = systems[sys_cursor : sys_cursor + n_sys]
        sys_cursor += n_sys

        page = out_doc.new_page(width=A4_W, height=A4_H)
        is_first = bp_idx == 0
        is_last = bp_idx == len(book_pages) - 1

        top_margin = 0.0 if is_first else 26.0
        bottom_limit = 786.0  # Keep clear whitespace above copyright at y=792.

        items: list[tuple[int, pymupdf.Rect]] = []
        if is_first:
            items.append((hdr_pg, hdr_rect))
        for s in page_sys:
            items.append((s["src_page_idx"], s["clip"]))

        raw_h = sum(r.height for _, r in items)
        min_gap = 12.0 if not is_first else 10.0
        avail_h = bottom_limit - top_margin

        # Compute uniform scale only if items + minimal gaps overflow printable height.
        needed_h = raw_h + min_gap * max(0, len(items) - 1)
        scale = 1.0
        if needed_h > avail_h:
            scale = avail_h / needed_h

        scaled_total_h = raw_h * scale
        free_h = max(0.0, avail_h - scaled_total_h)

        if is_last and n_sys <= 2:
            # Avoid stretching final sparse page; use natural, comfortable spacing.
            gap = min(38.0, free_h / max(1, len(items) - 1)) if len(items) > 1 else 0.0
            cur_y = top_margin + 18.0
        elif len(items) > 1:
            gap = free_h / (len(items) - 1)
            # Cap overly wide gaps slightly while keeping balanced distribution.
            if not is_first and gap > 46.0:
                gap = 46.0
                used = scaled_total_h + gap * (len(items) - 1)
                cur_y = top_margin + (avail_h - used) * 0.25
            else:
                cur_y = top_margin
        else:
            gap = 0.0
            cur_y = top_margin

        placed: list[dict[str, Any]] = []
        for idx_item, (src_pg, clip) in enumerate(items):
            dw = clip.width * scale
            dh = clip.height * scale
            dx = (A4_W - dw) / 2.0
            dest = pymupdf.Rect(dx, cur_y, dx + dw, cur_y + dh)
            page.show_pdf_page(dest, gp_doc, src_pg, clip=clip)
            placed.append(
                {
                    "src_page": src_pg + 1,
                    "clip_y": [round(clip.y0, 1), round(clip.y1, 1)],
                    "dest_y": [round(dest.y0, 1), round(dest.y1, 1)],
                    "scale": round(scale, 4),
                }
            )
            cur_y += dh + (gap if idx_item < len(items) - 1 else 0.0)

        # Place copyright footer verbatim from GP8 PDF (excluding i/N).
        cpr_dest = pymupdf.Rect(cpr_rect.x0, cpr_rect.y0, cpr_rect.x1, cpr_rect.y1)
        page.show_pdf_page(cpr_dest, gp_doc, cpr_pg, clip=cpr_rect)

        stamp_book_page_number(page, bp["printed_page"])
        repack_log.append(
            {
                "pdf_page": bp["pdf_page"],
                "printed_page": bp["printed_page"],
                "system_count": n_sys,
                "bars": [s["first_bar"] for s in page_sys],
                "scale": round(scale, 4),
                "gap_pt": round(gap, 2),
                "placed": placed,
            }
        )
    return repack_log


def compose_hybrid_page(
    out_doc: pymupdf.Document,
    orig_doc: pymupdf.Document,
    gp_doc: pymupdf.Document,
    orig_page_idx: int,
    gp_page_idx: int,
    printed_page: int,
    photo_bbox_norm: list[float],
) -> None:
    """Compose hybrid page: pure-vector score top half + original B&W photo bottom half."""
    page = out_doc.new_page(width=A4_W, height=A4_H)

    # Top half: pure vector score from GP8 (excluding GP8 footer/copyright).
    src_gp = gp_doc[gp_page_idx]
    max_ink_y = 0.0
    for dr in src_gp.get_drawings():
        if dr["rect"].y1 < 760:
            max_ink_y = max(max_ink_y, dr["rect"].y1)
    for w in src_gp.get_text("words"):
        if w[3] < 760:
            max_ink_y = max(max_ink_y, w[3])
    top_cut_y = min(400.0, max_ink_y + 22.0)

    top_clip = pymupdf.Rect(0.0, 0.0, src_gp.rect.width, top_cut_y)
    top_dest = pymupdf.Rect(0.0, 14.0, src_gp.rect.width, 14.0 + top_cut_y)
    page.show_pdf_page(top_dest, gp_doc, gp_page_idx, clip=top_clip)

    # Bottom half: original B&W artist photo tightly cropped to exclude scan specks & old page number.
    src_orig = orig_doc[orig_page_idx]
    ow, oh = src_orig.rect.width, src_orig.rect.height
    px0, py0, px1, py1 = photo_bbox_norm
    pad_x = 0.015
    pad_y_top = 0.008
    pad_y_bot = 0.008
    photo_clip = pymupdf.Rect(
        max(0.0, (px0 - pad_x) * ow),
        max(0.0, (py0 - pad_y_top) * oh),
        min(ow, (px1 + pad_x) * ow),
        min(oh, (py1 + pad_y_bot) * oh),
    )
    # Place photo centered in the lower half below the score with balanced vertical spacing.
    photo_dest = pymupdf.Rect(
        (A4_W - photo_clip.width) / 2.0,
        photo_clip.y0,
        (A4_W + photo_clip.width) / 2.0,
        photo_clip.y1,
    )
    page.show_pdf_page(photo_dest, orig_doc, orig_page_idx, clip=photo_clip)

    # Stamp authentic crisp vector book page number bottom-centered.
    stamp_book_page_number(page, printed_page)


def build_toc(page_map: dict[str, Any]) -> list[list[Any]]:
    """Build 15-entry clickable PDF outline (Cover, Copyright, Contents, 11 Tracks, Colophon)."""
    toc: list[list[Any]] = [
        [1, "Cover", 1],
        [1, "Copyright & Credits", 2],
        [1, "Contents", 4],
    ]
    for t in page_map["tracks"]:
        num = t["track_num"]
        en = t["title_en"]
        ja = t.get("title_ja")
        title = f"{num:02d}. {ja} ({en})" if ja else f"{num:02d}. {en}"
        start_pdf = t["pdf_page_range"][0]
        toc.append([1, title, start_pdf])
    toc.append([1, "Colophon", page_map["page_count"]])
    return toc


def rebuild_book(
    source_pdf: Path,
    page_map_path: Path,
    audit_path: Path,
    gp8_dir: Path,
    output_pdf: Path,
    mirror_pdf: Path | None = None,
) -> dict[str, Any]:
    page_map = json.loads(page_map_path.read_text(encoding="utf-8"))
    audit = json.loads(audit_path.read_text(encoding="utf-8"))

    repack_tracks = set(audit.get("tracks_need_repacking", []))
    audit_by_track = {t["track_num"]: t for t in audit["tracks"]}

    orig_doc = pymupdf.open(str(source_pdf))
    gp_docs: dict[int, pymupdf.Document] = {
        t: pymupdf.open(str(gp8_dir / f"{t:02d}.pdf")) for t in range(1, len(page_map["tracks"]) + 1)
    }

    out_doc = pymupdf.open()
    out_doc.set_metadata(
        {
            "title": "Crayons - Shun Komatsubara (HD GuitarPro Edition)",
            "author": "Shun Komatsubara",
            "subject": "Pure-vector HD Guitar Pro 8 edition matching original songbook page-for-page",
            "creator": "TabLens rebuild_book_pdf.py",
        }
    )

    pages = page_map["pages"]
    idx = 0
    repack_logs: dict[int, list[dict[str, Any]]] = {}
    redacted_footers_total = 0

    while idx < len(pages):
        pg = pages[idx]
        pdf_page = pg["pdf_page"]
        kind = pg["kind"]

        if kind == "original_keep":
            out_doc.insert_pdf(orig_doc, from_page=pdf_page - 1, to_page=pdf_page - 1)
            idx += 1
        elif kind == "hybrid_score_plus_photo":
            tnum = pg["track_num"]
            sp_idx = pg["song_page_index"] - 1
            compose_hybrid_page(
                out_doc=out_doc,
                orig_doc=orig_doc,
                gp_doc=gp_docs[tnum],
                orig_page_idx=pdf_page - 1,
                gp_page_idx=sp_idx,
                printed_page=pg["printed_page"],
                photo_bbox_norm=page_map["hybrid_page_20_inset_photo"]["photo_bbox_norm"],
            )
            idx += 1
        elif kind == "score":
            tnum = pg["track_num"]
            if tnum in repack_tracks:
                book_pages = []
                while idx < len(pages) and pages[idx].get("track_num") == tnum:
                    book_pages.append(pages[idx])
                    idx += 1
                repack_logs[tnum] = compose_repacked_pages(
                    out_doc=out_doc,
                    gp_doc=gp_docs[tnum],
                    audit_track=audit_by_track[tnum],
                    book_pages=book_pages,
                )
            else:
                sp_idx = pg["song_page_index"] - 1
                out_doc.insert_pdf(gp_docs[tnum], from_page=sp_idx, to_page=sp_idx)
                new_page = out_doc[-1]
                removed = redact_gp8_page_footer(new_page)
                redacted_footers_total += len(removed)
                stamp_book_page_number(new_page, pg["printed_page"])
                idx += 1
        else:
            raise ValueError(f"Unknown page kind {kind!r} at PDF page {pdf_page}")

    toc = build_toc(page_map)
    out_doc.set_toc(toc)

    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    out_doc.save(str(output_pdf), garbage=4, deflate=True)
    out_doc.close()
    orig_doc.close()
    for d in gp_docs.values():
        d.close()

    if mirror_pdf is not None:
        mirror_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(output_pdf), str(mirror_pdf))

    out_sha = sha256_file(output_pdf)
    mirror_sha = sha256_file(mirror_pdf) if mirror_pdf is not None else None
    return {
        "output_pdf": str(output_pdf),
        "output_size_bytes": output_pdf.stat().st_size,
        "output_sha256": out_sha,
        "mirror_pdf": str(mirror_pdf) if mirror_pdf is not None else None,
        "mirror_sha256": mirror_sha,
        "byte_identical": (out_sha == mirror_sha) if mirror_pdf is not None else True,
        "source_size_bytes": source_pdf.stat().st_size,
        "page_count": len(pages),
        "redacted_direct_footers": redacted_footers_total,
        "repack_logs": repack_logs,
        "toc_count": len(toc),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compose pure-vector HD Guitar Pro PDF songbook.")
    parser.add_argument("--source-pdf", type=Path, required=True, help="Original scanned book PDF")
    parser.add_argument(
        "--page-map",
        type=Path,
        required=True,
        help="JSON mapping every PDF page to keep_original / replace_score / hybrid_score_photo",
    )
    parser.add_argument(
        "--audit",
        type=Path,
        default=None,
        help="Optional GP8 export audit JSON (written next to the page map when omitted)",
    )
    parser.add_argument(
        "--gp8-dir",
        type=Path,
        required=True,
        help="Directory holding the pure-vector PDFs exported from Guitar Pro 8",
    )
    parser.add_argument(
        "--output-pdf",
        type=Path,
        required=True,
        help="Path of the rebuilt HD vector book PDF",
    )
    parser.add_argument(
        "--mirror-pdf",
        type=Path,
        default=None,
        help="Optional copy of the rebuilt PDF written to a second location",
    )
    args = parser.parse_args()

    result = rebuild_book(
        source_pdf=args.source_pdf,
        page_map_path=args.page_map,
        audit_path=args.audit,
        gp8_dir=args.gp8_dir,
        output_pdf=args.output_pdf,
        mirror_pdf=args.mirror_pdf,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
