# `src`

## Overview

Core Python source packages powering the TabLens transcription pipeline: PDF/image ingestion, grand-staff slicing, pure visual guided-crop rendering, deterministic blind CV TAB-string auditing, score analysis/validation/chunk assembly, native Guitar Pro 8 (`.gp`) compilation, offline benchmark evaluation, and vector book PDF reconstruction.

## Subdirectories & Boundaries

- `gp_builder`: [`./gp_builder/README.md`](./gp_builder/README.md) - Zero-dependency Python stdlib music-theory library, canonical score analysis (`score_analysis.py`), intermediate JSON schema (`schema.json`), pre-compilation validator (`--analysis`), multi-chunk score assembler, `grid_shorthand` DSL (`check`/`convert`/`patch`), and native Guitar Pro 8 GPIF XML / `.gp` archive compiler.
- `pdf_tools`: [`./pdf_tools/README.md`](./pdf_tools/README.md) - PyMuPDF/Pillow/NumPy toolchain split into `cv_primitives.py`, `staff_geometry.py`, pure-visual `guide_renderer.py` (zero CV leakage), independent blind `score_auditor.py`, thin `tab_string_guard.py` facade (`guide`, `bars-guide`, `review-strips`, `audit`, `gate`), `audit_feedback.py`, and vector book PDF rebuilding.
- `eval`: [`./eval/README.md`](./eval/README.md) - Offline blind benchmark evaluator (`python -m src.eval.benchmark eval | freeze-baseline`) computing Exact/Technique/Multiset F1, rest/duration accuracy, string shift rate, fault-exposure recall, escalated bar ratio, and weighted token cost.
