# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Inspect a PDF's structure: pages, dimensions, embedded images, vectors, text layer, and TOC."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pymupdf


def inspect_pdf(pdf_path: str | Path) -> dict[str, Any]:
    """Return structured metadata about a PDF file."""
    pdf_path = Path(pdf_path)
    doc = pymupdf.open(pdf_path)
    try:
        toc = doc.get_toc()
        metadata = doc.metadata or {}
        pages_info: list[dict[str, Any]] = []

        size_counter: Counter[tuple[float, float]] = Counter()
        image_res_counter: Counter[tuple[int, int]] = Counter()
        dpi_values: list[float] = []
        pages_with_text = 0
        pages_with_vectors = 0
        pages_with_images = 0

        for idx in range(len(doc)):
            page = doc[idx]
            rect = page.rect
            w_pt = round(rect.width, 2)
            h_pt = round(rect.height, 2)
            size_counter[(w_pt, h_pt)] += 1

            text = page.get_text("text").strip()
            text_len = len(text)
            if text_len > 0:
                pages_with_text += 1

            drawings = page.get_drawings()
            drawing_count = len(drawings)
            if drawing_count > 0:
                pages_with_vectors += 1

            images = page.get_images(full=True)
            img_details: list[dict[str, Any]] = []
            if images:
                pages_with_images += 1
            for img in images:
                xref = img[0]
                img_w = img[2]
                img_h = img[3]
                bpc = img[4]
                colorspace = img[5]
                image_res_counter[(img_w, img_h)] += 1

                # Compute effective DPI on the page
                rects = page.get_image_rects(xref)
                eff_dpi_x = None
                eff_dpi_y = None
                if rects:
                    r = rects[0]
                    if r.width > 0 and r.height > 0:
                        eff_dpi_x = round(img_w / (r.width / 72.0), 1)
                        eff_dpi_y = round(img_h / (r.height / 72.0), 1)
                        dpi_values.append(max(eff_dpi_x, eff_dpi_y))
                else:
                    eff_dpi_x = round(img_w / (rect.width / 72.0), 1)
                    eff_dpi_y = round(img_h / (rect.height / 72.0), 1)
                    dpi_values.append(max(eff_dpi_x, eff_dpi_y))

                img_details.append(
                    {
                        "xref": xref,
                        "width_px": img_w,
                        "height_px": img_h,
                        "bpc": bpc,
                        "colorspace": colorspace,
                        "effective_dpi_x": eff_dpi_x,
                        "effective_dpi_y": eff_dpi_y,
                    }
                )

            pages_info.append(
                {
                    "pdf_page": idx + 1,
                    "width_pt": w_pt,
                    "height_pt": h_pt,
                    "rotation": page.rotation,
                    "text_chars": text_len,
                    "drawing_count": drawing_count,
                    "image_count": len(images),
                    "images": img_details,
                }
            )

        is_scanned_raster = (
            pages_with_images == len(doc)
            and pages_with_vectors == 0
            and pages_with_text == 0
        )
        recommended_dpi = 300
        if dpi_values:
            max_native = max(dpi_values)
            recommended_dpi = max(300, int(round(max_native)))

        summary = {
            "file": str(pdf_path.resolve()),
            "file_size_bytes": pdf_path.stat().st_size,
            "page_count": len(doc),
            "metadata": metadata,
            "toc_entries": len(toc),
            "toc": toc,
            "pages_with_text": pages_with_text,
            "pages_with_vectors": pages_with_vectors,
            "pages_with_images": pages_with_images,
            "likely_type": (
                "scanned_raster"
                if is_scanned_raster
                else (
                    "raster_with_ocr_or_overlay"
                    if pages_with_images >= len(doc) * 0.8 and pages_with_vectors < len(doc) * 0.2
                    else "vector_or_hybrid"
                )
            ),
            "page_sizes_pt": [
                {"width_pt": k[0], "height_pt": k[1], "count": v}
                for k, v in size_counter.most_common()
            ],
            "native_image_resolutions": [
                {"width_px": k[0], "height_px": k[1], "count": v}
                for k, v in image_res_counter.most_common(15)
            ],
            "min_effective_dpi": min(dpi_values) if dpi_values else None,
            "max_effective_dpi": max(dpi_values) if dpi_values else None,
            "recommended_render_dpi": recommended_dpi,
            "pages": pages_info,
        }
        return summary
    finally:
        doc.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect a PDF file.")
    parser.add_argument("pdf", help="Path to PDF file")
    parser.add_argument("-o", "--output", help="Optional JSON output path")
    args = parser.parse_args()

    info = inspect_pdf(args.pdf)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

    compact = {k: v for k, v in info.items() if k != "pages"}
    print(json.dumps(compact, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
