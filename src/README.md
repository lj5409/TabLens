# `src`

## Overview

Core Python source packages powering the TabLens transcription pipeline: PDF/image ingestion, grand-staff slicing, deterministic CV TAB-string auditing, score validation/chunk assembly, native Guitar Pro 8 (`.gp`) compilation, and vector book PDF reconstruction.

## Subdirectories & Boundaries

- `gp_builder`: [`./gp_builder/README.md`](./gp_builder/README.md) - Zero-dependency Python stdlib music-theory library, intermediate JSON schema (`schema.json`), pre-compilation validator, multi-chunk score assembler, and native Guitar Pro 8 GPIF XML / `.gp` archive compiler.
- `pdf_tools`: [`./pdf_tools/README.md`](./pdf_tools/README.md) - PyMuPDF/Pillow/NumPy toolchain for PDF inspection, page rendering, grand-staff system slicing, color-coded 1–6 string guided crop generation, deterministic CV TAB-string auditing, and vector book PDF rebuilding.
