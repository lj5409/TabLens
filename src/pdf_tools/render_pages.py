# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Render PDF pages cleanly to lossless PNG at target or native-matched DPI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pymupdf


def parse_page_spec(spec: str, page_count: int) -> list[int]:
    """Parse a 1-based page specification like '1-5,10,12-14' or 'all' into sorted unique page numbers."""
    spec = spec.strip().lower()
    if spec == "all":
        return list(range(1, page_count + 1))

    pages: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_s, end_s = part.split("-", 1)
            start = int(start_s.strip())
            end = int(end_s.strip())
            if start < 1 or end > page_count or start > end:
                raise ValueError(f"Invalid page range '{part}' for {page_count}-page PDF")
            pages.update(range(start, end + 1))
        else:
            p = int(part)
            if p < 1 or p > page_count:
                raise ValueError(f"Invalid page {p} for {page_count}-page PDF")
            pages.add(p)
    return sorted(pages)


def detect_page_native_dpi(page: pymupdf.Page, min_dpi: int = 300, max_dpi: int = 600) -> int:
    """Estimate native raster DPI on a page from embedded images; falls back to min_dpi."""
    dpis: list[float] = []
    rect = page.rect
    for img in page.get_images(full=True):
        xref = img[0]
        img_w, img_h = img[2], img[3]
        rects = page.get_image_rects(xref)
        target_rect = rects[0] if rects else rect
        if target_rect.width > 0 and target_rect.height > 0:
            dpis.append(img_w / (target_rect.width / 72.0))
            dpis.append(img_h / (target_rect.height / 72.0))
    if not dpis:
        return min_dpi
    est = int(round(max(dpis)))
    return max(min_dpi, min(max_dpi, est))


def render_pages(
    pdf_path: str | Path,
    out_dir: str | Path,
    pages: list[int] | None = None,
    dpi: int | str = "auto",
    prefix: str = "page_",
    grayscale: bool = False,
) -> list[dict[str, Any]]:
    """Render selected 1-based PDF pages to lossless PNG files."""
    pdf_path = Path(pdf_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    doc = pymupdf.open(pdf_path)
    results: list[dict[str, Any]] = []
    try:
        target_pages = pages if pages is not None else list(range(1, len(doc) + 1))
        pad = max(3, len(str(len(doc))))
        colorspace = pymupdf.csGRAY if grayscale else pymupdf.csRGB

        for p_num in target_pages:
            page = doc[p_num - 1]
            if isinstance(dpi, str) and dpi.lower() == "auto":
                eff_dpi = detect_page_native_dpi(page)
            else:
                eff_dpi = int(dpi)

            pix = page.get_pixmap(dpi=eff_dpi, colorspace=colorspace, alpha=False)
            out_file = out_dir / f"{prefix}{p_num:0{pad}d}.png"
            pix.save(str(out_file))

            results.append(
                {
                    "pdf_page": p_num,
                    "dpi": eff_dpi,
                    "width_px": pix.width,
                    "height_px": pix.height,
                    "path": str(out_file.resolve()),
                }
            )
    finally:
        doc.close()

    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Render PDF pages to lossless PNG.")
    parser.add_argument("pdf", help="Path to PDF file")
    parser.add_argument("-o", "--out-dir", required=True, help="Directory for output PNGs")
    parser.add_argument(
        "-p", "--pages", default="all", help="1-based page list/ranges (e.g. '1-5,10') or 'all'"
    )
    parser.add_argument(
        "--dpi",
        default="auto",
        help="Target DPI (integer) or 'auto' to match native raster resolution (min 300)",
    )
    parser.add_argument("--prefix", default="page_", help="Filename prefix")
    parser.add_argument("--grayscale", action="store_true", help="Render in grayscale")
    parser.add_argument("--manifest", help="Optional JSON manifest output path")
    args = parser.parse_args()

    doc = pymupdf.open(args.pdf)
    page_count = len(doc)
    doc.close()

    pages = parse_page_spec(args.pages, page_count)
    dpi_val: int | str = args.dpi if str(args.dpi).lower() == "auto" else int(args.dpi)
    results = render_pages(
        pdf_path=args.pdf,
        out_dir=args.out_dir,
        pages=pages,
        dpi=dpi_val,
        prefix=args.prefix,
        grayscale=args.grayscale,
    )

    if args.manifest:
        mpath = Path(args.manifest)
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Rendered {len(results)} pages to {Path(args.out_dir).resolve()}")


if __name__ == "__main__":
    main()
