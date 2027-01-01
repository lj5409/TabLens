# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Unit tests for Phase 0 offline deterministic benchmark evaluator (src/eval/benchmark.py)."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from PIL import Image

from src.eval.benchmark import (
    adapt_inspect_to_score,
    build_frozen_baseline,
    evaluate_run,
    format_eval_markdown,
    main as benchmark_main,
)


def _sample_score() -> dict:
    return {
        "time_signature": "4/4",
        "track": {"tuning": "standard", "capo": 0},
        "bars": [
            {
                "number": 1,
                "anacrusis": True,
                "voices": {
                    "0": [
                        {
                            "duration": "quarter",
                            "notes": [
                                {"string": 1, "fret": 12, "harmonic": {"type": "natural", "fret": 3}},
                                {"string": 6, "fret": 0, "dead": False},
                            ],
                        }
                    ]
                },
            },
            {
                "number": 2,
                "voices": {
                    "0": [
                        {"duration": "half", "notes": [{"string": 2, "fret": 3, "hopo": "hammer", "tie_start": False}]},
                        {"duration": "half", "notes": [{"string": 2, "fret": 5, "slide": "shift"}]},
                    ],
                    "1": [
                        {"duration": "half", "rest": True},
                        {"duration": "half", "notes": [{"string": 5, "fret": 2, "dead": True}]},
                    ],
                },
            },
        ],
    }


class TestBenchmarkEvaluator(unittest.TestCase):
    def test_exact_match_and_technique_f1(self) -> None:
        ref = _sample_score()
        pred = _sample_score()
        report = evaluate_run(ref, pred)
        self.assertEqual(report["exact_attack"]["f1"], 1.0)
        self.assertEqual(report["technique"]["f1"], 1.0)
        self.assertEqual(report["bar_multiset"]["f1"], 1.0)
        self.assertEqual(report["rest_duration_exact_accuracy"], 1.0)
        self.assertEqual(report["string_shift_rate"], 0.0)
        self.assertEqual(report["error_bars"], [])

    def test_inspect_json_adapter_with_anacrusis_and_harmonic_3_normalization(self) -> None:
        inspect = {
            "parser": {"name": "@coderline/alphatab", "version": "1.9.0"},
            "capo": 0,
            "bars": [
                {
                    "barNumber": 1,
                    "timeSignature": "4/4",
                    "isAnacrusis": True,
                    "voices": [
                        {
                            "index": 0,
                            "beats": [
                                {
                                    "duration": "Quarter",
                                    "dots": 0,
                                    "isRest": False,
                                    "notes": [
                                        {
                                            "string": 1,
                                            "fret": 0,
                                            "harmonic": {"type": "Natural", "value": 3.2},
                                        },
                                        {"string": 6, "fret": 0},
                                    ],
                                }
                            ],
                        }
                    ],
                },
                {
                    "barNumber": 2,
                    "timeSignature": "4/4",
                    "voices": [
                        {
                            "index": 0,
                            "beats": [
                                {
                                    "duration": "Half",
                                    "dots": 0,
                                    "isRest": False,
                                    "notes": [{"string": 2, "fret": 3, "isHammerPullOrigin": True}],
                                },
                                {
                                    "duration": "Half",
                                    "dots": 0,
                                    "isRest": False,
                                    "notes": [
                                        {"string": 2, "fret": 5, "slideOut": "ShiftSlideTo"}
                                    ],
                                },
                            ],
                        },
                        {
                            "index": 1,
                            "beats": [
                                {"duration": "Half", "dots": 0, "isRest": True, "notes": []},
                                {
                                    "duration": "Half",
                                    "dots": 0,
                                    "isRest": False,
                                    "notes": [{"string": 5, "fret": 2, "isDead": True}],
                                },
                            ],
                        },
                    ],
                },
            ],
        }
        adapted = adapt_inspect_to_score(inspect)
        self.assertTrue(adapted["bars"][0].get("anacrusis"))
        # Natural harmonic fret 3.2 matches score harmonic fret 3 -> 3.2
        pred = _sample_score()
        pred["bars"][0]["voices"]["0"][0]["notes"][0]["fret"] = 0
        report = evaluate_run(adapted, pred)
        self.assertEqual(report["exact_attack"]["f1"], 1.0)
        self.assertEqual(report["technique"]["f1"], 1.0)

    def test_shift_rate_fault_exposure_tokens_and_freeze_baseline(self) -> None:
        ref = _sample_score()
        pred = _sample_score()
        # Shift bar 2 notes by +1 string
        pred["bars"][1]["voices"]["0"][0]["notes"][0]["string"] = 3
        pred["bars"][1]["voices"]["0"][1]["notes"][0]["string"] = 3

        audit = {
            "skip_counts": {"skipped_count_mismatch": 0},
            "bars": [
                {"bar": 1, "severity": "WAIVED", "shift_candidate": False},
                {"bar": 2, "severity": "HIGH", "shift_candidate": True},
            ],
        }
        tokens_base = {
            "model": "Gemini Neon",
            "pricing": {"w_cache": 0.25, "w_out": 4.0, "input_usd_per_1m": 2.0},
            "stages": {
                "stage2": {
                    "uncached_input_tokens": 100000,
                    "cached_input_tokens": 40000,
                    "output_tokens": 10000,
                    "reasoning_tokens": 5000,
                    "image_tokens": 60000,
                }
            },
        }
        tokens_new = {
            "model": "Gemini Neon",
            "pricing": {"w_cache": 0.25, "w_out": 4.0, "input_usd_per_1m": 2.0},
            "stages": {
                "stage2": {
                    "uncached_input_tokens": 20000,
                    "cached_input_tokens": 10000,
                    "output_tokens": 2000,
                    "reasoning_tokens": 1000,
                    "image_tokens": 12000,
                }
            },
        }

        with tempfile.TemporaryDirectory() as td:
            wd = pathlib.Path(td)
            (wd / "systems_manifest.json").write_text(
                json.dumps({"systems": [{"crop_width": 1000, "crop_height": 200}]}),
                encoding="utf-8",
            )
            strips = wd / "review_strips"
            strips.mkdir()
            Image.new("RGB", (300, 150), (255, 255, 255)).save(strips / "bar_002_compare.png")

            base_rep = evaluate_run(ref, ref, audit_data=audit, work_dir=wd, tokens_data=tokens_base)
            frozen = build_frozen_baseline(base_rep, "old-neon")

            new_rep = evaluate_run(
                ref,
                pred,
                audit_data=audit,
                work_dir=wd,
                tokens_data=tokens_new,
                baseline_data=frozen,
            )
            self.assertGreater(new_rep["string_shift_rate"], 0.0)
            self.assertEqual(new_rep["fault_exposure_recall"], 1.0)
            self.assertEqual(new_rep["escalated_bar_ratio"], 0.5)
            self.assertEqual(new_rep["waived_bars"], [1])
            self.assertEqual(new_rep["pixels"]["total_image_pixels"], 1000 * 200 + 300 * 150)
            self.assertTrue(new_rep["baseline_comparison"]["meets_3x_cost_target"])
            self.assertIn("TabLens Offline Evaluation Report", format_eval_markdown(new_rep))

            # CLI round-trip for eval + freeze-baseline + pdf_overrides
            ref_p = wd / "ref.json"
            pred_p = wd / "pred.json"
            ov_p = wd / "overrides.json"
            out_j = wd / "eval.json"
            out_m = wd / "eval.md"
            frozen_p = wd / "frozen.json"
            ref_p.write_text(json.dumps(ref), encoding="utf-8")
            pred_p.write_text(json.dumps(pred), encoding="utf-8")
            ov_p.write_text(
                json.dumps({"bars": {"2": {"replace_bar": pred["bars"][1]}}}),
                encoding="utf-8",
            )
            rc = benchmark_main(
                [
                    "eval",
                    "--ref",
                    str(ref_p),
                    "--pred",
                    str(pred_p),
                    "--pdf-overrides",
                    str(ov_p),
                    "--out-json",
                    str(out_j),
                    "--out-md",
                    str(out_m),
                ]
            )
            self.assertEqual(rc, 0)
            eval_loaded = json.loads(out_j.read_text(encoding="utf-8"))
            self.assertEqual(eval_loaded["exact_attack"]["f1"], 1.0)

            rc2 = benchmark_main(
                [
                    "freeze-baseline",
                    "--eval-json",
                    str(out_j),
                    "--label",
                    "test-label",
                    "-o",
                    str(frozen_p),
                ]
            )
            self.assertEqual(rc2, 0)
            self.assertEqual(json.loads(frozen_p.read_text(encoding="utf-8"))["label"], "test-label")


if __name__ == "__main__":
    unittest.main()
