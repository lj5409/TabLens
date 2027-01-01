# `src.eval`

## Overview

Offline deterministic benchmark evaluator for TabLens (`python -m src.eval.benchmark`). Reads reference scores (`score.json` or `inspect.json`), predicted `score.json`, `string_audit.json`, disk image manifests (`systems_manifest.json`, `bars_guided_manifest.json`, `review_strips/`), and optional session token usage JSON to compute accuracy, fault-exposure recall, escalated bar ratio, pixel load, and canonical weighted token cost ratio.

## CLI Usage

```bash
# Evaluate a run against a reference score and optional frozen baseline
python -m src.eval.benchmark eval \
  --ref ref_score.json \
  --pred pred_score.json \
  --audit-json string_audit.json \
  --work-dir workspace/track_dir \
  --tokens-json session_tokens.json \
  --baseline frozen_baseline.json \
  --out-json eval_report.json \
  --out-md eval_report.md

# Freeze a baseline snapshot from an existing eval report (or directly from inputs)
python -m src.eval.benchmark freeze-baseline \
  --eval-json eval_report.json \
  --label "gemini-neon-old-pipeline" \
  -o frozen_baseline.json
```

## Metrics

- **Exact Attack F1**: Multiset exact match on `(bar, string, fret, rational_onset, is_dead)` (supports `--dedup-ref` and `--pdf-overrides`).
- **Technique F1**: Exact match on normalized `(bar, string, rational_onset, tech_kind)` (`harmonic:<norm_fret>`, `hopo_origin`, `hopo_dest`, `slide_shift`, `slide_legato`, `tie_origin`).
- **Bar-Multiset F1**: Per-bar `(string, fret, is_dead)` multiset F1 ignoring onset timing.
- **Rest & Duration Exact Accuracy**: Per-bar, per-voice `(onset, duration, is_rest)` sequence match rate.
- **String Shift Rate (`±1/±2`)**: Fraction of reference attacks explained by a `±1` or `±2` string shift on mismatched bars.
- **Bar-Level Fault-Exposure Recall & Escalated Bar Ratio**: Audit flagging recall on error bars and fraction of total bars flagged (excluding `WAIVED`).
- **Canonical Weighted Token Cost Ratio & Pixel Load**: `effective_cost = uncached_input * 1.0 + cached_input * w_cache + (output + reasoning) * w_out` (with `image_tokens` reported as a diagnostic subset of `uncached_input_tokens`) plus total disk image pixel area.
