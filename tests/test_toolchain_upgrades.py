# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Unit tests for upgraded PDF-GuitarPro toolchain:
- slice_systems (margin_frac, beam-resistant grand-staff pairing, white-band splitting)
- tab_string_guard (wavy-roll filter, treble+TAB barline intersection vs strum arrows,
  beats shorthand, display_bar_start, 2-digit fret merging, bars-guide)
- grid_shorthand (DSL + compact JSON conversion, round-trip, duration math, unison checks)
- audit_feedback (targeted self-repair Markdown report generation)
"""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from src.gp_builder import compile_gpif, validate_score
from src.gp_builder.grid_shorthand import (
    parse_shorthand_json,
    parse_shorthand_text,
    score_json_to_shorthand,
)
from src.pdf_tools.audit_feedback import generate_audit_feedback, main as audit_feedback_main
from src.pdf_tools.slice_systems import (
    StaffBand,
    _find_whitespace_split,
    _parse_margin_frac,
    pair_grand_staves,
)
from src.pdf_tools.tab_string_guard import (
    _extract_bar_json_strings,
    _format_bar_badge,
    _resolve_display_bar_offset,
    audit_track,
    detect_measure_string_blobs,
    detect_tab_geometry,
    generate_bars_guided_dir,
    render_guided_system,
)

TESTS_DIR = pathlib.Path(__file__).resolve().parent
SMOKE_JSON = TESTS_DIR / "smoke_fingerstyle.json"


def _make_synthetic_grand_staff_system(
    out_path: pathlib.Path,
    *,
    add_wavy_roll_bar1: bool = False,
    add_strum_arrow_bar2: bool = False,
    add_two_digit_bar2: bool = False,
) -> None:
    """Create a crisp synthetic 2-bar grand-staff system PNG (5-line treble + 6-line TAB)."""
    w, h = 1400, 420
    img = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(img)

    x_left, x_mid, x_right = 120, 740, 1280
    # 5-line treble staff (dy = 16)
    treble_ys = [80 + i * 16 for i in range(5)]
    for y in treble_ys:
        draw.line([(x_left, y), (x_right, y)], fill=20, width=2)

    # 6-line TAB staff (dy = 30)
    tab_ys = [220 + i * 30 for i in range(6)]
    for y in tab_ys:
        draw.line([(x_left, y), (x_right, y)], fill=20, width=2)

    # True grand-staff barlines spanning treble top -> TAB bottom
    for bx in (x_left, x_mid, x_right):
        draw.line([(bx, treble_ys[0]), (bx, tab_ys[-1])], fill=10, width=3)

    # Load crisp bold font for TAB fret digits
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont = ImageFont.load_default()
    for fp in ("C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if pathlib.Path(fp).exists():
            font = ImageFont.truetype(fp, size=24)
            break

    def draw_digit(cx: int, string_1based: int, text: str) -> None:
        cy = tab_ys[string_1based - 1]
        bbox = draw.textbbox((cx, cy), text, font=font, anchor="mm")
        draw.rectangle([bbox[0] - 2, bbox[1] - 1, bbox[2] + 2, bbox[3] + 1], fill=255)
        draw.text((cx, cy), text, fill=0, font=font, anchor="mm")

    # Bar 1 notes: string 1 ('5') and string 5 ('3') -> string 2, 3, 4, 6 empty
    draw_digit(320, 1, "5")
    draw_digit(320, 5, "3")
    draw_digit(520, 1, "7")

    if add_wavy_roll_bar1:
        # Thin tall vertical wavy arpeggio roll spanning strings 1..5 (crossing empty strings 2, 3, 4!)
        wx = 285
        pts = []
        for k, yy in enumerate(range(tab_ys[0] - 8, tab_ys[4] + 10, 6)):
            pts.append((wx + (3 if k % 2 == 0 else -3), yy))
        draw.line(pts, fill=10, width=3)

    # Bar 2 notes: string 1 ('0') and optionally 2-digit '12' on string 3
    draw_digit(860, 1, "0")
    if add_two_digit_bar2:
        draw_digit(1020, 3, "12")
    else:
        draw_digit(1020, 3, "5")

    if add_strum_arrow_bar2:
        # Long vertical TAB-only brush/strum arrow spanning ALL 6 TAB lines (must NOT become a barline!)
        ax = 940
        draw.line([(ax, tab_ys[0] - 14), (ax, tab_ys[-1] + 8)], fill=10, width=3)
        # Arrowhead at top above TAB line 1
        draw.polygon([(ax, tab_ys[0] - 22), (ax - 7, tab_ys[0] - 8), (ax + 7, tab_ys[0] - 8)], fill=10)

    img.save(str(out_path))


class TestSliceSystemsUpgrades(unittest.TestCase):
    def test_margin_frac_parsing(self) -> None:
        self.assertEqual(_parse_margin_frac(None), None)
        self.assertEqual(_parse_margin_frac(0.02), (0.02, 0.98))
        self.assertEqual(_parse_margin_frac("0.03"), (0.03, 0.97))
        self.assertEqual(_parse_margin_frac("0.02,0.96"), (0.02, 0.96))
        with self.assertRaises(ValueError):
            _parse_margin_frac("0.9,0.2")

    def test_beam_resistant_grand_staff_pairing(self) -> None:
        # Dense treble beams inflate treble staff to 6 or 7 lines (spacing=18px vs TAB spacing=30px)
        inflated_treble_6 = StaffBand(
            y_top=100, y_bot=190, x_left=100, x_right=2000,
            line_ys=[100, 118, 136, 154, 172, 190], line_count=6, avg_spacing=18.0,
        )
        tab_1 = StaffBand(
            y_top=300, y_bot=450, x_left=100, x_right=2000,
            line_ys=[300, 330, 360, 390, 420, 450], line_count=6, avg_spacing=30.0,
        )
        inflated_treble_7 = StaffBand(
            y_top=700, y_bot=808, x_left=100, x_right=2000,
            line_ys=[700, 718, 736, 754, 772, 790, 808], line_count=7, avg_spacing=18.0,
        )
        tab_2 = StaffBand(
            y_top=920, y_bot=1070, x_left=100, x_right=2000,
            line_ys=[920, 950, 980, 1010, 1040, 1070], line_count=6, avg_spacing=30.0,
        )
        pairs = pair_grand_staves([inflated_treble_6, tab_1, inflated_treble_7, tab_2], page_height=3000)
        self.assertEqual(len(pairs), 2)
        self.assertIsNotNone(pairs[0][1])
        self.assertIsNotNone(pairs[1][1])
        self.assertEqual(pairs[0][0].line_count, 5)
        self.assertEqual(pairs[1][0].line_count, 5)

    def test_whitespace_split_avoids_lower_heading_bleed(self) -> None:
        # Rows 0..200: clean white gap at 20..60, then heading text at 65..85, then another white gap at 90..180
        # Split MUST occur in the FIRST white band (20..60) so heading at 65..85 stays with lower system!
        ink = np.zeros((200, 400), dtype=bool)
        ink[0:15, 50:350] = True     # upper TAB tail
        ink[65:85, 100:220] = True   # 'CVII / renforcer' heading above lower treble
        ink[185:200, 50:350] = True  # lower treble top
        split_y = _find_whitespace_split(ink, 15, 185, min_row_ink=2)
        self.assertLess(split_y, 65)
        self.assertGreaterEqual(split_y, 15)


class TestTabStringGuardUpgrades(unittest.TestCase):
    def test_wavy_roll_strum_arrow_2digit_beats_and_bars_guide(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            sys_dir = tdir / "systems"
            sys_dir.mkdir()
            sys_png = sys_dir / "sys_001_p01_s1.png"
            _make_synthetic_grand_staff_system(
                sys_png,
                add_wavy_roll_bar1=True,
                add_strum_arrow_bar2=True,
                add_two_digit_bar2=True,
            )

            # 1) Barline detection with treble+TAB intersection rejects TAB-only strum arrow!
            geom = detect_tab_geometry(sys_png, expected_bar_count=None, bar_start=1)
            self.assertEqual(len(geom.measures), 2, f"Expected 2 bars (rejecting strum arrow), got {len(geom.measures)}")

            # 2) Wavy roll on Bar 1 does NOT create false blobs on empty strings 2, 3, 4;
            #    2-digit fret '12' on Bar 2 string 3 merges into 1 single digit cluster!
            gray = np.asarray(Image.open(sys_png).convert("L"))
            blobs_b1, _ = detect_measure_string_blobs(gray, geom, geom.measures[0])
            self.assertEqual(len(blobs_b1[1]), 2)  # '5' and '7'
            self.assertEqual(len(blobs_b1[2]), 0)  # wavy roll filtered!
            self.assertEqual(len(blobs_b1[3]), 0)  # wavy roll filtered!
            self.assertEqual(len(blobs_b1[4]), 0)  # wavy roll filtered!
            self.assertEqual(len(blobs_b1[5]), 1)  # '3'
            self.assertEqual(len(blobs_b1[6]), 0)

            blobs_b2, _ = detect_measure_string_blobs(gray, geom, geom.measures[1])
            self.assertEqual(len(blobs_b2[1]), 1)  # '0'
            self.assertEqual(len(blobs_b2[3]), 1)  # '12' merged into ONE cluster (not 2)!
            self.assertEqual(len(blobs_b2[2]), 0)  # strum arrow also filtered!
            self.assertEqual(len(blobs_b2[4]), 0)
            self.assertEqual(len(blobs_b2[5]), 0)
            self.assertEqual(len(blobs_b2[6]), 0)

            # 3) Single-voice 'beats' shorthand audited identically to 'voices'
            score = {
                "meta": {"title": "Synth", "tabber": "TabLens w/ Test"},
                "track": {"tuning": "dadgad"},
                "time_signature": "4/4",
                "tempo": 90,
                "bars": [
                    {
                        "number": 1,
                        "anacrusis": True,
                        "voices": {
                            "0": [
                                {"duration": "half", "notes": [{"string": 1, "fret": 5}]},
                                {"duration": "half", "notes": [{"string": 1, "fret": 7}]},
                            ],
                            "1": [{"duration": "whole", "notes": [{"string": 5, "fret": 3}]}],
                        },
                    },
                    {
                        "number": 2,
                        # Shorthand 'beats' instead of 'voices'!
                        "beats": [
                            {"duration": "half", "notes": [{"string": 1, "fret": 0}]},
                            {"duration": "half", "notes": [{"string": 3, "fret": 12}]},
                        ],
                    },
                ],
            }
            j2 = _extract_bar_json_strings(score["bars"][1])
            self.assertEqual(j2["attack_strings"], [1, 3])
            self.assertEqual(j2["attack_counts"]["3"], 1)

            score_p = tdir / "score.json"
            score_p.write_text(json.dumps(score), encoding="utf-8")
            analysis = {
                "display_bar_start": 0,
                "musical_setup": {"time_signature": "4/4"},
                "systems_map": [
                    {"global_sys": 1, "file": sys_png.name, "bar_start": 1, "bar_end": 2, "bar_count": 2}
                ],
            }
            analysis_p = tdir / "analysis.json"
            analysis_p.write_text(json.dumps(analysis), encoding="utf-8")

            report = audit_track(sys_dir, score_p, analysis_p)
            self.assertEqual(report["summary"]["high_count"], 0)
            self.assertEqual(report["summary"]["medium_count"], 0)
            self.assertEqual(report["summary"]["barline_mismatch_systems"], 0)

            # 4) display_bar_start & header-strip padding on guide
            self.assertEqual(_resolve_display_bar_offset(analysis), -1)
            self.assertEqual(_format_bar_badge(1, 0, display_bar_offset=-1), "m.0 (#1)")
            self.assertEqual(_format_bar_badge(2, 1, display_bar_offset=-1), "m.1 (#2)")
            guided_p = tdir / "sys_001_guided.png"
            render_guided_system(sys_png, guided_p, geom=geom, display_bar_offset=-1)
            with Image.open(guided_p) as gim:
                self.assertGreater(gim.height, 420)  # top white header strip added!

            # 5) bars-guide generation
            bars_out = tdir / "bars_guided"
            bman = generate_bars_guided_dir(sys_dir, bars_out, analysis_path=analysis_p, zoom=1.5)
            self.assertEqual(bman["count"], 2)
            self.assertTrue((bars_out / "bar_001.png").is_file())
            self.assertTrue((bars_out / "bar_002.png").is_file())
            self.assertEqual(bman["bars"][0]["display_label"], "m.0 (#1)")
            for b_entry in bman["bars"]:
                self.assertNotIn("blob_counts_by_string", b_entry)
                self.assertNotIn("onset_column_count", b_entry)
                self.assertNotIn("onset_columns_x_norm", b_entry)

    def test_strum_arrow_preserves_adjacent_stacked_zeros_and_cleans_s6_arrowhead(self) -> None:
        """Tightly stacked 0-0-0-0-0-0 right next to a downward brush arrow must preserve all 6 zeros
        while stripping the arrow shaft and triangular arrowhead crossing string 6."""
        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            sys_png = tdir / "sys_001_p01_s1.png"
            w, h = 900, 420
            img = Image.new("L", (w, h), 255)
            draw = ImageDraw.Draw(img)
            x_left, x_right = 100, 760
            treble_ys = [80 + i * 16 for i in range(5)]
            for y in treble_ys:
                draw.line([(x_left, y), (x_right, y)], fill=20, width=2)
            tab_ys = [220 + i * 28 for i in range(6)]  # dy = 28
            for y in tab_ys:
                draw.line([(x_left, y), (x_right, y)], fill=20, width=2)
            for bx in (x_left, x_right):
                draw.line([(bx, treble_ys[0]), (bx, tab_ys[-1])], fill=10, width=3)

            font: ImageFont.FreeTypeFont | ImageFont.ImageFont = ImageFont.load_default()
            for fp in ("C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
                if pathlib.Path(fp).exists():
                    font = ImageFont.truetype(fp, size=22)
                    break

            # Downward brush arrow at x=300 ending with a triangular arrowhead straddling string 6!
            ax = 300
            draw.line([(ax, tab_ys[0] - 10), (ax, tab_ys[5] + 10)], fill=10, width=3)
            draw.polygon(
                [(ax, tab_ys[5] + 12), (ax - 7, tab_ys[5] - 6), (ax + 7, tab_ys[5] - 6)],
                fill=10,
            )
            # Stacked 0-0-0-0-0 on strings 1..5 only 14px to the right (leaving string 6 empty!)
            cx = ax + 19
            for s_idx in range(5):
                cy = tab_ys[s_idx]
                bbox = draw.textbbox((cx, cy), "0", font=font, anchor="mm")
                draw.rectangle([bbox[0] - 2, bbox[1] - 1, bbox[2] + 2, bbox[3] + 1], fill=255)
                draw.text((cx, cy), "0", fill=0, font=font, anchor="mm")

            # Wide top-right annotation overhanging past x_right (testing bars_guided right-edge padding)
            draw.text((x_right - 10, 24), "WIDE_OVERHANG_TEXT", fill=0, font=font, anchor="lm")

            img.save(str(sys_png))
            geom = detect_tab_geometry(sys_png, expected_bar_count=1, bar_start=1)
            self.assertEqual(len(geom.measures), 1)
            gray = np.asarray(Image.open(sys_png).convert("L"))
            blobs, _ = detect_measure_string_blobs(gray, geom, geom.measures[0])
            for s in range(1, 6):
                self.assertEqual(len(blobs[s]), 1, f"String {s} '0' should survive adjacent brush arrow")
            self.assertEqual(len(blobs[6]), 0, "Downward arrowhead straddling string 6 must leave 0 residue")

            # Verify render_guided_bar expands right crop to preserve overhanging top text
            bar_out = tdir / "bar_001.png"
            from src.pdf_tools.tab_string_guard import render_guided_bar

            render_guided_bar(sys_png, bar_out, geom, geom.measures[0], zoom=1.0)
            with Image.open(bar_out) as bim:
                # Crop must be wider than basic bar_width + 2*left_pad + 2*ctx_pad
                self.assertGreater(bim.width, (x_right - x_left) + 180)

    def test_ah_double_blob_exemption_and_slide_conn_anti_gaming(self) -> None:
        """AH notes raise max_exp by ah_counts; dangling or same-fret slides do NOT credit sl_conn."""
        bar_ah_and_slides = {
            "number": 1,
            "voices": {
                "0": [
                    {
                        "duration": "quarter",
                        "notes": [
                            {"string": 1, "fret": 4, "harmonic": {"type": "artificial", "fret": 12}},
                            {"string": 2, "fret": 5, "slide": "legato"},  # valid slide -> fret 7 next beat
                            {"string": 3, "fret": 2, "slide": "legato"},  # dangling (no str 3 next beat!)
                            {"string": 4, "fret": 9, "slide": "legato"},  # same-fret (str 4 fret 9 next beat!)
                        ],
                    },
                    {
                        "duration": "quarter",
                        "notes": [
                            {"string": 2, "fret": 7},
                            {"string": 4, "fret": 9},
                        ],
                    },
                    {"duration": "half", "rest": True},
                ]
            },
        }
        jinfo = _extract_bar_json_strings(bar_ah_and_slides)
        self.assertEqual(jinfo["ah_counts"]["1"], 1)
        self.assertEqual(jinfo["ah_counts"]["2"], 0)
        # Only string 2 has a valid connected slide to a different fret on the next beat!
        self.assertEqual(jinfo["slide_conn_counts"]["2"], 1)
        self.assertEqual(jinfo["slide_conn_counts"]["3"], 0)
        self.assertEqual(jinfo["slide_conn_counts"]["4"], 0)

        # End-to-end audit: synthetic bar with 2 separated blobs on string 1 ('4' and '<16>') for 1 AH note -> OK!
        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            sys_dir = tdir / "systems"
            sys_dir.mkdir()
            sys_png = sys_dir / "sys_001_p01_s1.png"
            w, h = 900, 420
            img = Image.new("L", (w, h), 255)
            draw = ImageDraw.Draw(img)
            x_left, x_right = 100, 760
            treble_ys = [80 + i * 16 for i in range(5)]
            tab_ys = [220 + i * 30 for i in range(6)]
            for y in treble_ys + tab_ys:
                draw.line([(x_left, y), (x_right, y)], fill=20, width=2)
            for bx in (x_left, x_right):
                draw.line([(bx, treble_ys[0]), (bx, tab_ys[-1])], fill=10, width=3)
            font: ImageFont.FreeTypeFont | ImageFont.ImageFont = ImageFont.load_default()
            for fp in ("C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
                if pathlib.Path(fp).exists():
                    font = ImageFont.truetype(fp, size=24)
                    break
            # Draw two well-separated blobs on string 1: '4' and '<16>' (representing 1 AH note)
            for cx, txt in ((260, "4"), (320, "<16>")):
                cy = tab_ys[0]
                bbox = draw.textbbox((cx, cy), txt, font=font, anchor="mm")
                draw.rectangle([bbox[0] - 2, bbox[1] - 1, bbox[2] + 2, bbox[3] + 1], fill=255)
                draw.text((cx, cy), txt, fill=0, font=font, anchor="mm")
            img.save(str(sys_png))

            score = {
                "meta": {"title": "AH Exempt", "tabber": "Test"},
                "track": {"tuning": "standard"},
                "time_signature": "4/4",
                "tempo": 80,
                "bars": [
                    {
                        "number": 1,
                        "voices": {
                            "0": [
                                {
                                    "duration": "whole",
                                    "notes": [{"string": 1, "fret": 4, "harmonic": {"type": "artificial", "fret": 12}}],
                                }
                            ]
                        },
                    }
                ],
            }
            sp = tdir / "score.json"
            ap = tdir / "analysis.json"
            sp.write_text(json.dumps(score), encoding="utf-8")
            ap.write_text(
                json.dumps(
                    {
                        "musical_setup": {"time_signature": "4/4"},
                        "systems_map": [
                            {"global_sys": 1, "file": sys_png.name, "bar_start": 1, "bar_end": 1, "bar_count": 1}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            rep = audit_track(sys_dir, sp, ap)
            self.assertEqual(rep["summary"]["high_count"], 0)
            self.assertEqual(rep["summary"]["medium_count"], 0)


class TestGridShorthand(unittest.TestCase):
    def test_dsl_conversion_validates_and_compiles_cleanly(self) -> None:
        dsl = """
title: Shorthand Roundtrip
composer: Sample Composer
tabber: TabLens w/ UnitTest
tuning: dadgad
key: 2# Major
ts: 4/4
tempo: 80 "legato"

bar 1
  v0: 0:1/8(1:5,3:0)[dyn=mp,arp=down] 1/8:1/8(2:3h5) | 1/4:1/4(1:<12>~) | 1/2:1/4(~1:<12>) 3/4:1/4(r)
  v1: 0:1/2(6:0)[lr] | 1/2:1/2(5:0)

bar 2 ts=2/4
  v0: 1/4(1:7/l) 1/4(1:9)[dyn=mf]
  v1: 1/2(6:0)
"""
        res = parse_shorthand_text(dsl, validate=True)
        self.assertTrue(res.ok, res.format_checklist())
        self.assertEqual(len(res.issues), 0, res.format_checklist())
        assert res.validation_report is not None
        self.assertEqual(len(res.validation_report.errors), 0)
        self.assertEqual(len(res.validation_report.warnings), 0)
        # Verify inline HOPO 2:3h5 expanded into 2 sixteenth beats
        v0_b1 = res.score["bars"][0]["voices"]["0"]
        self.assertEqual(v0_b1[1]["duration"], "16th")
        self.assertEqual(v0_b1[1]["notes"][0]["hopo"], "hammer")
        self.assertEqual(v0_b1[2]["duration"], "16th")
        self.assertEqual(v0_b1[2]["notes"][0]["fret"], 5)
        # Compiles to valid GPIF XML
        xml = compile_gpif(res.score, validate=True)
        self.assertIn("<GPIF>", xml)

    def test_smoke_json_roundtrip_via_shorthand(self) -> None:
        smoke = json.loads(SMOKE_JSON.read_text(encoding="utf-8"))
        txt = score_json_to_shorthand(smoke, include_onsets=True)
        res = parse_shorthand_text(txt, validate=True)
        self.assertTrue(res.ok, res.format_checklist())
        assert res.validation_report is not None
        self.assertEqual(len(res.validation_report.errors), 0)

    def test_error_diagnostics_and_opt_in_autofill(self) -> None:
        bad_dsl = """
title: Broken Timing
tuning: dadgad
ts: 4/4

bar 1
  v0: 0:1/4(1:5) 1/4:1/2(2:3)
  v1: 0:1/2(1:5) 1/2:3/4(6:0)
"""
        # Default: NO silent masking! Reports MISSING_DURATION, OVERFLOW, and CROSS_VOICE_UNISON
        res = parse_shorthand_text(bad_dsl, auto_fill_rests=False, validate=True)
        self.assertFalse(res.ok)
        codes = {i.code for i in res.issues}
        self.assertIn("MISSING_DURATION", codes)
        self.assertIn("OVERFLOW", codes)
        self.assertIn("CROSS_VOICE_UNISON", codes)
        checklist = res.format_checklist()
        self.assertIn("missing_duration = 1/4", checklist)
        self.assertIn("overflow = +1/4", checklist)
        self.assertIn("CROSS_VOICE_UNISON", checklist)

        # Opt-in --auto-fill-rests fills trailing missing 1/4 on bar 1 voice 0
        short_dsl = """
title: AutoFill Test
tuning: dadgad
ts: 4/4
bar 1
  v0: 0:3/4(1:5)
"""
        res_fill = parse_shorthand_text(short_dsl, auto_fill_rests=True, validate=True)
        self.assertTrue(res_fill.ok, res_fill.format_checklist())
        self.assertTrue(any(i.code == "AUTO_FILLED_REST" for i in res_fill.issues))
        self.assertEqual(res_fill.score["bars"][0]["voices"]["0"][-1]["rest"], True)

    def test_compact_json_shorthand_input(self) -> None:
        compact = {
            "title": "Compact JSON",
            "tuning": "dadgad",
            "ts": "4/4",
            "tempo": 100,
            "bars": [
                {"number": 1, "v0": "0:1/2(1:0) 1/2:1/2(1:2)", "v1": "0:1/1(6:0)"},
            ],
        }
        res = parse_shorthand_json(compact, validate=True)
        self.assertTrue(res.ok, res.format_checklist())

    def test_tapped_accent_ah_warning_and_slide_hint(self) -> None:
        # 1) Note-level 't' (tapped), '>' (accent), and beat-level '[accent]' + round-trip
        dsl = """
title: Modifiers Test
tuning: standard
ts: 4/4
bar 1
  v0: 0:1/4(3:2t,4:4t>) 1/4:1/4(1:5,2:3)[accent,brush=down] 1/2:1/4(3:4ah12) 3/4:1/4(1:<12>>)
"""
        res = parse_shorthand_text(dsl, validate=True)
        self.assertTrue(res.ok, res.format_checklist())
        self.assertEqual(len(res.issues), 0, res.format_checklist())
        b0 = res.score["bars"][0]["voices"]["0"]
        self.assertTrue(b0[0]["notes"][0]["tapped"])
        self.assertTrue(b0[0]["notes"][1]["tapped"])
        self.assertTrue(b0[0]["notes"][1]["accent"])
        self.assertTrue(all(n.get("accent") for n in b0[1]["notes"]))
        self.assertEqual(b0[1]["brush"], "down")
        self.assertTrue(b0[3]["notes"][0]["accent"])
        # Round-trip back to shorthand and re-parse
        rt_txt = score_json_to_shorthand(res.score, include_onsets=True)
        self.assertIn("3:2t", rt_txt)
        self.assertIn("4:4t>", rt_txt)
        self.assertIn("brush=down", rt_txt)
        rt_res = parse_shorthand_text(rt_txt, validate=True)
        self.assertTrue(rt_res.ok, rt_res.format_checklist())

        # 2) Suspect absolute AH touch fret (e.g. '3:4ah16' instead of '3:4ah12') emits warning
        dsl_ah_warn = """
title: AH Warn Test
tuning: standard
ts: 4/4
bar 1
  v0: 0:1/1(3:4ah16)
"""
        res_warn = parse_shorthand_text(dsl_ah_warn, validate=False)
        self.assertTrue(any(i.code == "SUSPECT_AH_OFFSET" and i.level == "warning" for i in res_warn.issues))

        # 3) Writing '/s5' emits clear single-line guidance to use bare '/s'
        dsl_bad_slide = """
title: Bad Slide Test
tuning: standard
ts: 4/4
bar 1
  v0: 0:1/2(1:2/s5) 1/2:1/2(1:5)
"""
        res_sl = parse_shorthand_text(dsl_bad_slide, validate=False)
        self.assertFalse(res_sl.ok)
        self.assertTrue(any("bare '/s'" in i.message for i in res_sl.issues))


class TestAuditFeedback(unittest.TestCase):
    def test_feedback_lists_only_failing_bars_with_exact_details(self) -> None:
        score = {
            "meta": {"title": "Feedback Test"},
            "track": {"tuning": "dadgad"},
            "time_signature": "4/4",
            "tempo": 90,
            "bars": [
                # Bar 1: completely clean!
                {
                    "number": 1,
                    "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 0}]}]},
                },
                # Bar 2: rhythm mismatch (3/4 != 1) + cross-voice unison on string 3
                {
                    "number": 2,
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 3, "fret": 2}]},
                            {"duration": "quarter", "notes": [{"string": 1, "fret": 5}]},
                        ],
                        "1": [
                            {"duration": "whole", "notes": [{"string": 3, "fret": 2}]},
                        ],
                    },
                },
            ],
        }
        string_audit = {
            "summary": {"high_count": 1, "medium_count": 0, "shift_candidate_count": 0, "barline_mismatch_systems": 0},
            "bars": [
                {"bar": 1, "severity": "OK", "extra_json_strings": [], "missing_json_strings": [], "blob_count_mismatches": []},
                {
                    "bar": 2,
                    "severity": "HIGH",
                    "system_path": "systems/sys_001.png",
                    "extra_json_strings": [],
                    "missing_json_strings": [5],
                    "blob_count_mismatches": [
                        {"string": 1, "detected_blobs": 3, "json_attacks": 1, "json_all": 1, "gap": 2, "severity": "HIGH"}
                    ],
                    "shift": {"is_shift_candidate": False},
                },
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            sp = tdir / "score.json"
            ap = tdir / "string_audit.json"
            mp = tdir / "feedback.md"
            sp.write_text(json.dumps(score), encoding="utf-8")
            ap.write_text(json.dumps(string_audit), encoding="utf-8")

            res = generate_audit_feedback(
                score_json_path=sp,
                string_audit_path=ap,
                bars_guided_dir=tdir / "bars_guided",
                out_md_path=mp,
            )
            self.assertEqual(res["failing_bars"], [2])
            md = mp.read_text(encoding="utf-8")
            self.assertNotIn("### Bar 1 ", md)
            self.assertIn("### Bar 2 ", md)
            self.assertIn("bar_002.png", md)
            self.assertIn("DIFF -1/4", md)
            self.assertIn("Cross-Voice Unison", md)
            self.assertIn("PDF≈3", md)

            # Verify CLI flag aliases (--audit-json, --bars-dir, --out-md) work identically
            mp2 = tdir / "feedback_alias.md"
            rc = audit_feedback_main(
                [
                    "--score-json",
                    str(sp),
                    "--audit-json",
                    str(ap),
                    "--bars-dir",
                    str(tdir / "bars_guided"),
                    "--out-md",
                    str(mp2),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(mp2.read_text(encoding="utf-8"), md)



class TestDualTrackPhase1Upgrades(unittest.TestCase):
    def test_guide_renderer_zero_cv_leakage_ast(self) -> None:
        import ast

        gr_path = pathlib.Path(__file__).resolve().parent.parent / "src" / "pdf_tools" / "guide_renderer.py"
        tree = ast.parse(gr_path.read_text(encoding="utf-8"), filename=str(gr_path))
        forbidden = {"score_auditor", "detect_measure_string_blobs", "_cluster_onset_columns"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for bad in forbidden:
                        self.assertNotIn(bad, alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                for bad in forbidden:
                    self.assertNotIn(bad, mod)
                for alias in node.names:
                    self.assertNotIn(alias.name, forbidden)

    def test_tab_string_guard_nine_symbol_facade(self) -> None:
        import src.pdf_tools.tab_string_guard as tsg

        expected_symbols = [
            "_extract_bar_json_strings",
            "_format_bar_badge",
            "_resolve_display_bar_offset",
            "audit_track",
            "detect_measure_string_blobs",
            "detect_tab_geometry",
            "generate_bars_guided_dir",
            "render_guided_system",
            "render_guided_bar",
        ]
        for sym in expected_symbols:
            self.assertTrue(hasattr(tsg, sym), f"Missing backward-compat symbol: {sym}")

    def test_single_system_grand_staff_vector_threshold(self) -> None:
        # 2 staves on a page (1 grand-staff system = 1 treble + 1 TAB) must pair cleanly
        treble = StaffBand(
            y_top=100, y_bot=164, x_left=100, x_right=1800,
            line_ys=[100, 116, 132, 148, 164], line_count=5, avg_spacing=16.0,
        )
        tab = StaffBand(
            y_top=260, y_bot=410, x_left=100, x_right=1800,
            line_ys=[260, 290, 320, 350, 380, 410], line_count=6, avg_spacing=30.0,
        )
        pairs = pair_grand_staves([treble, tab], page_height=2400)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0][0].line_count, 5)
        self.assertIsNotNone(pairs[0][1])

    def test_inspect_bounds_dp_onset_rest_gaps_and_vertical_voice_misalignment(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            sys_dir = tdir / "systems"
            sys_dir.mkdir()
            sys_png = sys_dir / "sys_001_p01_s1.png"

            # Synthetic 1-bar grand staff where notes sit heavily shifted right (simulating missing leading rest)
            # AND string 1 & string 6 are horizontally separated instead of stacked vertically!
            w, h = 1000, 420
            img = Image.new("L", (w, h), 255)
            draw = ImageDraw.Draw(img)
            x_left, x_right = 100, 900  # width = 800
            treble_ys = [80 + i * 16 for i in range(5)]
            tab_ys = [220 + i * 30 for i in range(6)]
            for y in treble_ys + tab_ys:
                draw.line([(x_left, y), (x_right, y)], fill=20, width=2)
            for bx in (x_left, x_right):
                draw.line([(bx, treble_ys[0]), (bx, tab_ys[-1])], fill=10, width=3)

            font: ImageFont.FreeTypeFont | ImageFont.ImageFont = ImageFont.load_default()
            for fp in ("C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
                if pathlib.Path(fp).exists():
                    font = ImageFont.truetype(fp, size=24)
                    break

            def draw_d(cx: int, s1: int, txt: str) -> None:
                cy = tab_ys[s1 - 1]
                bb = draw.textbbox((cx, cy), txt, font=font, anchor="mm")
                draw.rectangle([bb[0] - 2, bb[1] - 1, bb[2] + 2, bb[3] + 1], fill=255)
                draw.text((cx, cy), txt, fill=0, font=font, anchor="mm")

            # First attack at x=420 (x_norm = (420-100)/800 = 0.40) -> far right of expected 0.12 -> LEADING_REST_GAP!
            # Expected col has strings {1, 3, 6} but CV only sees {1} at x=420 (Jaccard 1/3 = 0.33 < 0.50) -> VERTICAL_VOICE_MISALIGNMENT
            draw_d(420, 1, "5")
            draw_d(660, 3, "2")
            draw_d(660, 6, "0")
            img.save(str(sys_png))

            score = {
                "meta": {"title": "Bounds DP Test"},
                "track": {"tuning": "standard"},
                "time_signature": "4/4",
                "tempo": 90,
                "bars": [
                    {
                        "number": 1,
                        "voices": {
                            "0": [{"duration": "whole", "notes": [{"string": 1, "fret": 5}, {"string": 3, "fret": 2}]}],
                            "1": [{"duration": "whole", "notes": [{"string": 6, "fret": 0}]}],
                        },
                    }
                ],
            }
            sp = tdir / "score.json"
            ap = tdir / "analysis.json"
            ip = tdir / "inspect.json"
            sp.write_text(json.dumps(score), encoding="utf-8")
            ap.write_text(
                json.dumps(
                    {
                        "musical_setup": {"time_signature": "4/4", "tuning": "standard"},
                        "systems_map": [
                            {"global_sys": 1, "file": sys_png.name, "bar_start": 1, "bar_end": 1, "bar_count": 1}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            inspect_data = {
                "barCount": 1,
                "tuning": {"midiHighToLow": [64, 59, 55, 50, 45, 40]},
                "capo": 0,
                "bars": [
                    {
                        "number": 1,
                        "isAnacrusis": False,
                        "voices": {
                            "0": [{"duration": "whole", "notes": [{"string": 1, "fret": 5}]}],
                            "1": [{"duration": "whole", "notes": [{"string": 6, "fret": 0}]}],
                        },
                    }
                ],
                "bounds": {
                    "1": {
                        "bar": 1,
                        "beats": [
                            {"voice": 0, "onset_num": 0, "onset_den": 1, "x_norm": 0.12, "is_rest": False, "is_grace": False, "strings": [1, 3]},
                            {"voice": 1, "onset_num": 0, "onset_den": 1, "x_norm": 0.12, "is_rest": False, "is_grace": False, "strings": [6]},
                        ],
                    }
                },
            }
            ip.write_text(json.dumps(inspect_data), encoding="utf-8")

            rep = audit_track(sys_dir, sp, ap, inspect_json_path=ip)
            codes = {f["rule_code"] for f in rep["bars"][0].get("findings", [])}
            self.assertIn("LEADING_REST_GAP", codes)
            self.assertIn("ONSET_SHIFT_MEDIUM", codes)
            self.assertIn("VERTICAL_VOICE_MISALIGNMENT", codes)

    def test_alphatab_inspect_parity_with_harmonic_normalization(self) -> None:
        from src.pdf_tools.score_auditor import check_alphatab_inspect_parity

        score = {
            "meta": {"title": "Harmonic Parity"},
            "track": {"tuning": "standard", "capo": 2, "capo_impacts_notation": False},
            "time_signature": "4/4",
            "tempo": 80,
            "bars": [
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {
                                "duration": "whole",
                                "notes": [{"string": 1, "fret": 3, "harmonic": {"type": "natural", "fret": 3}}],
                            }
                        ]
                    },
                }
            ],
        }
        # alphaTab exports natural harmonic fret 3 as 3.2 -> normalize_harmonic_fret must match cleanly!
        inspect_ok = {
            "barCount": 1,
            "capo": 2,
            "tuning": {"midiHighToLow": [64, 59, 55, 50, 45, 40]},
            "bars": [
                {
                    "bar": 1,
                    "voices": [
                        {
                            "voice": 0,
                            "beats": [
                                {
                                    "isRest": False,
                                    "notes": [{"string": 1, "fret": 3, "harmonic": {"type": "natural", "value": 3.2}}],
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        self.assertEqual(check_alphatab_inspect_parity(score, inspect_ok), [])

        # Mismatched capo must emit ALPHATAB_INSPECT_MISMATCH
        inspect_bad = dict(inspect_ok, capo=4)
        mismatches = check_alphatab_inspect_parity(score, inspect_bad)
        self.assertTrue(any(m["rule_code"] == "ALPHATAB_INSPECT_MISMATCH" for m in mismatches))

    def test_audit_waivers_active_and_stale_hash(self) -> None:
        from src.gp_builder.score_analysis import compute_bar_canonical_hash

        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            sys_dir = tdir / "systems"
            sys_dir.mkdir()
            sys_png = sys_dir / "sys_001_p01_s1.png"
            _make_synthetic_grand_staff_system(sys_png)

            # Bar 1 intentionally omits string 5 so audit raises HIGH missing_json_strings=[5]
            score = {
                "meta": {"title": "Waiver Test"},
                "track": {"tuning": "standard"},
                "time_signature": "4/4",
                "tempo": 90,
                "bars": [
                    {
                        "number": 1,
                        "voices": {
                            "0": [
                                {"duration": "half", "notes": [{"string": 1, "fret": 5}]},
                                {"duration": "half", "notes": [{"string": 1, "fret": 7}]},
                            ]
                        },
                    },
                    {
                        "number": 2,
                        "voices": {
                            "0": [
                                {"duration": "half", "notes": [{"string": 1, "fret": 0}]},
                                {"duration": "half", "notes": [{"string": 3, "fret": 5}]},
                            ]
                        },
                    },
                ],
            }
            sp = tdir / "score.json"
            ap = tdir / "analysis.json"
            wp = tdir / "audit_waivers.json"
            sp.write_text(json.dumps(score), encoding="utf-8")
            ap.write_text(
                json.dumps(
                    {
                        "musical_setup": {"time_signature": "4/4", "tuning": "standard"},
                        "systems_map": [
                            {"global_sys": 1, "file": sys_png.name, "bar_start": 1, "bar_end": 2, "bar_count": 2}
                        ],
                    }
                ),
                encoding="utf-8",
            )

            # First verify it fails without waiver
            rep_raw = audit_track(sys_dir, sp, ap)
            self.assertGreater(rep_raw["summary"]["high_count"], 0)
            bar1_findings = rep_raw["bars"][0]["findings"]
            self.assertTrue(len(bar1_findings) >= 1)

            # Create human waiver matching bar 1 canonical hash
            bar1_sha = compute_bar_canonical_hash(score["bars"][0])
            waivers = {
                "waivers": [
                    {
                        "bar": 1,
                        "rule_code": f["rule_code"],
                        "string": f.get("string"),
                        "score_bar_sha256": bar1_sha,
                        "reason": "Human verified print smudge",
                    }
                    for f in bar1_findings
                ]
            }
            wp.write_text(json.dumps(waivers), encoding="utf-8")
            rep_waived = audit_track(sys_dir, sp, ap, waivers_path=wp)
            self.assertEqual(rep_waived["bars"][0]["severity"], "WAIVED")
            self.assertEqual(rep_waived["summary"]["high_count"], 0)
            self.assertEqual(rep_waived["stale_waivers"], [])

            # Mutate bar 1 -> waiver hash becomes stale and must be reported in stale_waivers!
            score["bars"][0]["voices"]["0"][0]["notes"][0]["fret"] = 9
            sp.write_text(json.dumps(score), encoding="utf-8")
            rep_stale = audit_track(sys_dir, sp, ap, waivers_path=wp)
            self.assertGreater(len(rep_stale["stale_waivers"]), 0)
            self.assertGreater(rep_stale["summary"]["high_count"], 0)

    def test_repair_feedback_hoisting_and_review_strips(self) -> None:
        from src.pdf_tools.guide_renderer import compose_review_strips

        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            guided_dir = tdir / "bars_guided"
            rendered_dir = tdir / "render_bars"
            strips_dir = tdir / "review_strips"
            guided_dir.mkdir()
            rendered_dir.mkdir()
            strips_dir.mkdir()
            # Plant a stale compare strip that must be cleaned up
            stale_strip = strips_dir / "bar_099_compare.png"
            Image.new("RGB", (100, 50), (255, 255, 255)).save(stale_strip)

            Image.new("RGB", (400, 180), (245, 245, 245)).save(guided_dir / "bar_001.png")
            Image.new("RGB", (360, 160), (255, 255, 255)).save(rendered_dir / "bar_001.png")

            written = compose_review_strips(guided_dir, rendered_dir, [1], strips_dir)
            self.assertEqual(written["count"], 1)
            self.assertTrue((strips_dir / "bar_001_compare.png").is_file())
            self.assertFalse(stale_strip.exists())

            score = {
                "meta": {"title": "Hoist Test"},
                "track": {"tuning": "standard"},
                "time_signature": "4/4",
                "tempo": 90,
                "bars": [
                    {
                        "number": 1,
                        "voices": {
                            "0": [
                                {"duration": "half", "rest": True},
                                {"duration": "half", "notes": [{"string": 1, "fret": 5}]},
                            ]
                        },
                    }
                ],
            }
            string_audit = {
                "summary": {
                    "high_count": 0,
                    "medium_count": 0,
                    "shift_candidate_count": 0,
                    "barline_mismatch_systems": 1,
                },
                "global_findings": [
                    {"rule_code": "BARLINE_COUNT_MISMATCH", "severity": "HIGH", "message": "sys_001 detected 3 vs 4"},
                    {"rule_code": "ANALYSIS_SCORE_MISMATCH", "severity": "HIGH", "message": "capo expected 2 got 0"},
                    {"rule_code": "ALPHATAB_INSPECT_MISMATCH", "severity": "HIGH", "message": "barCount 1 vs 2"},
                ],
                "bars": [
                    {
                        "bar": 1,
                        "severity": "OK",
                        "findings": [
                            {
                                "rule_code": "ONSET_SHIFT_LOW",
                                "severity": "LOW",
                                "string": None,
                                "message": "col 0 delta=0.09",
                                "waived": False,
                            }
                        ],
                        "extra_json_strings": [],
                        "missing_json_strings": [],
                        "blob_count_mismatches": [],
                        "shift": {"is_shift_candidate": False},
                    }
                ],
            }
            sp = tdir / "score.json"
            ap = tdir / "string_audit.json"
            mp = tdir / "repair_feedback.md"
            sp.write_text(json.dumps(score), encoding="utf-8")
            ap.write_text(json.dumps(string_audit), encoding="utf-8")

            generate_audit_feedback(
                score_json_path=sp,
                string_audit_path=ap,
                bars_guided_dir=guided_dir,
                out_md_path=mp,
                review_strips_dir=strips_dir,
                emit_commands=False,
            )
            md = mp.read_text(encoding="utf-8")
            self.assertIn("BARLINE_COUNT_MISMATCH", md)
            self.assertIn("ANALYSIS_SCORE_MISMATCH", md)
            self.assertIn("ALPHATAB_INSPECT_MISMATCH", md)
            self.assertIn("CV_ONSET_LOW", md)
            self.assertIn("bar_001_compare.png", md)

    def test_tablens_setup_doctor_default_and_strict_exit_codes(self) -> None:
        from unittest import mock
        import tools.tablens_setup as ts

        with tempfile.TemporaryDirectory() as td:
            fake_root = pathlib.Path(td)
            # Missing node_modules & template (required) -> returns 1
            with mock.patch.object(ts, "REPO_ROOT", fake_root), \
                 mock.patch.object(ts.shutil, "which", return_value="/usr/bin/node"):
                self.assertEqual(ts.main(["--config", str(fake_root / "no_cfg.json"), "doctor"]), 1)

            # Create required node_modules and template dirs, leave optional config & gp8 missing
            (fake_root / "tools" / "alphatab_verify" / "node_modules").mkdir(parents=True)
            (fake_root / "src" / "gp_builder" / "template").mkdir(parents=True)
            with mock.patch.object(ts, "REPO_ROOT", fake_root), \
                 mock.patch.object(ts.sys, "version_info", (3, 12, 0)), \
                 mock.patch.object(ts.shutil, "which", return_value="/usr/bin/node"), \
                 mock.patch.object(ts, "detect_gp8", return_value=""):
                self.assertEqual(ts.main(["--config", str(fake_root / "no_cfg.json"), "doctor"]), 0)
                self.assertEqual(ts.main(["--config", str(fake_root / "no_cfg.json"), "doctor", "--strict"]), 1)

    def test_gate_cli_end_to_end_exit_codes(self) -> None:
        from unittest import mock
        from src.pdf_tools.tab_string_guard import main as tsg_main

        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            sys_dir = tdir / "systems"
            sys_dir.mkdir()
            sys_png = sys_dir / "sys_001_p01_s1.png"
            _make_synthetic_grand_staff_system(sys_png)

            score = {
                "meta": {"title": "Gate Test"},
                "track": {"tuning": "standard"},
                "time_signature": "4/4",
                "tempo": 90,
                "bars": [
                    {
                        "number": 1,
                        "voices": {
                            "0": [
                                {"duration": "half", "notes": [{"string": 1, "fret": 5}]},
                                {"duration": "half", "notes": [{"string": 1, "fret": 7}]},
                            ],
                            "1": [{"duration": "whole", "notes": [{"string": 5, "fret": 3}]}],
                        },
                    },
                    {
                        "number": 2,
                        "voices": {
                            "0": [
                                {"duration": "half", "notes": [{"string": 1, "fret": 0}]},
                                {"duration": "half", "notes": [{"string": 3, "fret": 5}]},
                            ]
                        },
                    },
                ],
            }
            sp = tdir / "score.json"
            ap = tdir / "analysis.json"
            sp.write_text(json.dumps(score), encoding="utf-8")
            ap.write_text(
                json.dumps(
                    {
                        "musical_setup": {"time_signature": "4/4", "tuning": "standard"},
                        "systems_map": [
                            {"global_sys": 1, "file": sys_png.name, "bar_start": 1, "bar_end": 2, "bar_count": 2}
                        ],
                    }
                ),
                encoding="utf-8",
            )

            def fake_compile_score(sc, out_gp, **kwargs):
                pathlib.Path(out_gp).write_bytes(b"PK\x03\x04fakegp")
                return pathlib.Path(out_gp)

            def fake_run(cmd, **kwargs):
                out_dir_idx = cmd.index("--out-dir") + 1
                od = pathlib.Path(cmd[out_dir_idx])
                od.mkdir(parents=True, exist_ok=True)
                insp_bars = []
                for b in score["bars"]:
                    v_list = []
                    for vk, bts in sorted((b.get("voices") or {}).items()):
                        v_list.append({
                            "voice": int(vk),
                            "beats": [{"isRest": bool(bt.get("rest")), "notes": bt.get("notes") or []} for bt in bts],
                        })
                    insp_bars.append({"bar": b["number"], "voices": v_list})
                inspect_payload = {
                    "barCount": len(insp_bars),
                    "capo": 0,
                    "tuning": {"midiHighToLow": [64, 59, 55, 50, 45, 40]},
                    "bars": insp_bars,
                    "bounds": {},
                }
                (od / "inspect.json").write_text(json.dumps(inspect_payload), encoding="utf-8")
                if "--bar-crops" in cmd:
                    Image.new("RGB", (300, 150), (255, 255, 255)).save(od / "bar_001.png")
                res = mock.MagicMock()
                res.returncode = 0
                res.stdout = ""
                res.stderr = ""
                return res

            with mock.patch("src.pdf_tools.tab_string_guard.compile_score", side_effect=fake_compile_score), \
                 mock.patch("src.pdf_tools.tab_string_guard.subprocess.run", side_effect=fake_run):
                rc_ok = tsg_main([
                    "gate",
                    "--score-json", str(sp),
                    "--systems-dir", str(sys_dir),
                    "--analysis", str(ap),
                    "--work-dir", str(tdir),
                ])
                self.assertEqual(rc_ok, 0)
                self.assertTrue((tdir / "string_audit.json").is_file())
                self.assertTrue((tdir / "repair_feedback.md").is_file())

                # Drop string 5 from bar 1 -> gate must exit 2 and generate review_strips/bar_001_compare.png
                score["bars"][0]["voices"].pop("1")
                sp.write_text(json.dumps(score), encoding="utf-8")
                rc_fail = tsg_main([
                    "gate",
                    "--score-json", str(sp),
                    "--systems-dir", str(sys_dir),
                    "--analysis", str(ap),
                    "--work-dir", str(tdir),
                ])
                self.assertEqual(rc_fail, 2)
                self.assertTrue((tdir / "review_strips" / "bar_001_compare.png").is_file())

    def test_skill_md_line_count_under_200(self) -> None:
        skill_path = pathlib.Path(__file__).resolve().parent.parent / "SKILL.md"
        lines = skill_path.read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 200, f"SKILL.md has {len(lines)} lines (must be <= 200)")

if __name__ == "__main__":
    unittest.main()
