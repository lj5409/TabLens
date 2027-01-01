# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Unit tests for src.gp_builder (Python 3.14 standard library unittest)."""

from __future__ import annotations

import contextlib
import copy
from fractions import Fraction
import io
import json
import pathlib
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

from src.gp_builder import (
    ValidationError,
    beat_duration_fraction,
    compile_gpif,
    compile_score,
    gpif_string_to_guitar,
    guitar_string_to_gpif,
    parse_pitch_to_midi,
    resolve_tuning,
    transpose_key_signature,
    validate_score,
)
from src.gp_builder.__main__ import main as cli_main
from src.gp_builder.music_theory import (
    HARMONIC_FRET_SEMITONES,
    harmonic_sounding_midi,
    midi_to_gpif_pitch,
    normalize_triplet_feel,
)

TESTS_DIR = pathlib.Path(__file__).resolve().parent
SMOKE_JSON = TESTS_DIR / "smoke_fingerstyle.json"
TEMPLATE_DIR = pathlib.Path(__file__).resolve().parents[1] / "src" / "gp_builder" / "template"
TEMPLATE_BOOTSTRAPPED = TEMPLATE_DIR.is_dir()


def _minimal_score(**overrides) -> dict:
    base = {
        "meta": {"title": "Unit Test"},
        "track": {"tuning": "dadgad", "capo": 0},
        "time_signature": "4/4",
        "tempo": 100,
        "bars": [
            {
                "number": 1,
                "voices": {
                    "0": [
                        {"duration": "whole", "notes": [{"string": 1, "fret": 0}]},
                    ]
                },
            }
        ],
    }
    base.update(overrides)
    return base


class TestMusicTheory(unittest.TestCase):
    def test_pitch_parsing(self) -> None:
        self.assertEqual(parse_pitch_to_midi("C4"), 60)
        self.assertEqual(parse_pitch_to_midi("D2"), 38)
        self.assertEqual(parse_pitch_to_midi("E2"), 40)
        self.assertEqual(parse_pitch_to_midi("F#3"), 54)
        self.assertEqual(parse_pitch_to_midi("Bb3"), 58)
        self.assertEqual(parse_pitch_to_midi(62), 62)

    def test_string_mapping(self) -> None:
        # Guitarist string 1 (highest) -> GPIF string 5; Guitarist string 6 (lowest) -> GPIF string 0
        self.assertEqual(guitar_string_to_gpif(1), 5)
        self.assertEqual(guitar_string_to_gpif(6), 0)
        self.assertEqual(gpif_string_to_guitar(5), 1)
        self.assertEqual(gpif_string_to_guitar(0), 6)

    def test_gpif_octave_convention(self) -> None:
        # Verified in real GP8: MIDI 60 (Middle C) -> ConcertPitch C5, TransposedPitch C6
        self.assertEqual(midi_to_gpif_pitch(60, octave_shift=0), ("C", "", 5))
        self.assertEqual(midi_to_gpif_pitch(60, octave_shift=1), ("C", "", 6))
        self.assertEqual(midi_to_gpif_pitch(66, octave_shift=0), ("F", "#", 5))

    def test_tuning_resolution(self) -> None:
        pitches, label = resolve_tuning("dadgad")
        self.assertEqual(pitches, [38, 45, 50, 55, 57, 62])
        self.assertEqual(label, "dadgad")
        eb_pitches, _ = resolve_tuning("eb_ab_c_g_bb_c")
        self.assertEqual(eb_pitches, [39, 44, 48, 55, 58, 60])
        dg_pitches, _ = resolve_tuning("d_g_d_g_a_d")
        self.assertEqual(dg_pitches, [38, 43, 50, 55, 57, 62])
        self.assertEqual(resolve_tuning("dgdgad")[0], dg_pitches)

    def test_natural_harmonic_fret_3_0(self) -> None:
        self.assertEqual(HARMONIC_FRET_SEMITONES[3.0], 31)
        self.assertEqual(HARMONIC_FRET_SEMITONES[3.2], 31)
        # Open D4 (62) + Capo 2 + natural harmonic at fret 3.0 -> 62 + 2 + 31 = 95 (B6 sounding)
        self.assertEqual(harmonic_sounding_midi(62, 2, 3, "natural", 3.0), 95)
        self.assertEqual(harmonic_sounding_midi(62, 2, 3, "natural", None), 95)
        self.assertEqual(harmonic_sounding_midi(62, 0, 3, "natural", 3.0), 93)  # A6 written

    def test_normalize_triplet_feel(self) -> None:
        self.assertEqual(normalize_triplet_feel("Triplet8th"), "Triplet8th")
        self.assertEqual(normalize_triplet_feel("swing"), "Triplet8th")
        self.assertEqual(normalize_triplet_feel("swing_8th"), "Triplet8th")
        self.assertEqual(normalize_triplet_feel("8th"), "Triplet8th")
        self.assertEqual(normalize_triplet_feel("Triplet16th"), "Triplet16th")
        self.assertEqual(normalize_triplet_feel("Dotted8th"), "Dotted8th")
        self.assertEqual(normalize_triplet_feel("Dotted16th"), "Dotted16th")
        self.assertEqual(normalize_triplet_feel("Scottish8th"), "Scottish8th")
        self.assertEqual(normalize_triplet_feel("Scottish16th"), "Scottish16th")
        self.assertEqual(normalize_triplet_feel("None"), "None")
        self.assertEqual(normalize_triplet_feel("straight"), "None")
        with self.assertRaises(ValueError):
            normalize_triplet_feel("invalid_feel")

    def test_rational_durations(self) -> None:
        self.assertEqual(beat_duration_fraction("quarter"), Fraction(1, 4))
        self.assertEqual(beat_duration_fraction("quarter", dots=1), Fraction(3, 8))
        self.assertEqual(beat_duration_fraction("quarter", dots=2), Fraction(7, 16))
        self.assertEqual(beat_duration_fraction("8th", tuplet="triplet"), Fraction(1, 12))
        self.assertEqual(beat_duration_fraction("16th", grace="before-beat"), Fraction(0, 1))

    def test_transpose_key_signature(self) -> None:
        self.assertEqual(transpose_key_signature(3, 2), 5)    # A maj + Capo 2 -> B maj
        self.assertEqual(transpose_key_signature(2, 2), 4)    # D maj + Capo 2 -> E maj
        self.assertEqual(transpose_key_signature(-3, 2), -1)  # Eb maj + Capo 2 -> F maj
        self.assertEqual(transpose_key_signature(-3, 4), 1)   # Eb maj + Capo 4 -> G maj
        self.assertEqual(transpose_key_signature(-2, 2), 0)   # G min + Capo 2 -> A min
        self.assertEqual(transpose_key_signature(1, 2), 3)    # G maj + Capo 2 -> A maj
        self.assertEqual(transpose_key_signature(3, 0), 3)    # No shift


class TestValidator(unittest.TestCase):
    def test_smoke_score_valid(self) -> None:
        data = json.loads(SMOKE_JSON.read_text(encoding="utf-8"))
        report = validate_score(data)
        self.assertTrue(report.ok, report.format_summary())
        self.assertEqual(len(report.warnings), 0)

    def test_rhythm_mismatch_detected(self) -> None:
        sc = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {"duration": "quarter", "notes": [{"string": 1, "fret": 0}]},
                            {"duration": "half", "notes": [{"string": 1, "fret": 2}]},
                        ]
                    },
                }
            ]
        )
        report = validate_score(sc)
        self.assertFalse(report.ok)
        self.assertIn("bar 1, voice 0", report.errors[0].location)
        self.assertIn("Rhythm mismatch", report.errors[0].message)

    def test_anacrusis_and_free_time_allowed(self) -> None:
        sc = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "anacrusis": True,
                    "voices": {"0": [{"duration": "quarter", "notes": [{"string": 1, "fret": 0}]}]},
                },
                {
                    "number": 2,
                    "free_time": True,
                    "voices": {
                        "0": [
                            {"duration": "whole", "notes": [{"string": 1, "fret": 0}]},
                            {"duration": "half", "notes": [{"string": 1, "fret": 2}]},
                        ]
                    },
                },
            ]
        )
        report = validate_score(sc)
        self.assertTrue(report.ok, report.format_summary())

    def test_invalid_string_and_fret_rejected(self) -> None:
        sc = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 7, "fret": 0}]},
                            {"duration": "half", "notes": [{"string": 1, "fret": 30}]},
                        ]
                    },
                }
            ]
        )
        report = validate_score(sc)
        self.assertFalse(report.ok)
        self.assertEqual(len(report.errors), 2)

    def test_duplicate_string_in_beat_rejected(self) -> None:
        sc = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {
                                "duration": "whole",
                                "notes": [{"string": 1, "fret": 0}, {"string": 1, "fret": 2}],
                            }
                        ]
                    },
                }
            ]
        )
        report = validate_score(sc)
        self.assertFalse(report.ok)
        self.assertIn("Duplicate note on string 1", report.errors[0].message)

    def test_tie_mismatch_and_dangling_rejected(self) -> None:
        sc = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 1, "fret": 5, "tie_start": True}]},
                            {"duration": "half", "notes": [{"string": 1, "fret": 7, "tie_end": True}]},
                        ]
                    },
                }
            ]
        )
        report = validate_score(sc)
        self.assertFalse(report.ok)
        self.assertTrue(any("does not match tie_start fret" in e.message for e in report.errors))

    def test_volta_second_ending_incoming_tie_validated_against_pre_volta_bar(self) -> None:
        # Bar 1 (pre-volta) ties string 3 fret 3 -> Bar 2 (ending 1), Bar 3 (ending 1 repeat_end),
        # and Bar 4 (ending 2) also ties in from Bar 1 on string 3 fret 3!
        sc = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "repeat_start": True,
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 3, "fret": 2}]},
                            {"duration": "half", "notes": [{"string": 3, "fret": 3, "tie_start": True}]},
                        ]
                    },
                },
                {
                    "number": 2,
                    "alternate_endings": [1],
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 3, "fret": 3, "tie_end": True}]},
                            {"duration": "half", "notes": [{"string": 2, "fret": 0}]},
                        ]
                    },
                },
                {
                    "number": 3,
                    "alternate_endings": [1],
                    "repeat_end": True,
                    "repeat_count": 2,
                    "voices": {
                        "0": [
                            {"duration": "whole", "notes": [{"string": 2, "fret": 2}]},
                        ]
                    },
                },
                {
                    "number": 4,
                    "alternate_endings": [2],
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 3, "fret": 3, "tie_end": True}]},
                            {"duration": "half", "notes": [{"string": 2, "fret": 0}]},
                        ]
                    },
                },
            ]
        )
        report = validate_score(sc)
        self.assertTrue(report.ok, report.format_summary())

        # Wrong fret on volta-2 incoming tie must still be rejected!
        bad_fret = copy.deepcopy(sc)
        bad_fret["bars"][3]["voices"]["0"][0]["notes"][0]["fret"] = 5
        report_bad = validate_score(bad_fret)
        self.assertFalse(report_bad.ok)
        self.assertTrue(any("does not match tie_start fret 3" in e.message for e in report_bad.errors))

        # Wrong string on volta-2 incoming tie must be rejected!
        bad_str = copy.deepcopy(sc)
        bad_str["bars"][3]["voices"]["0"][0]["notes"][0]["string"] = 2
        report_str = validate_score(bad_str)
        self.assertFalse(report_str.ok)
        self.assertTrue(any("pre-volta bar 1" in e.message for e in report_str.errors))

    def test_hopo_same_fret_and_wrong_direction_rejected(self) -> None:
        sc = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {"duration": "quarter", "notes": [{"string": 1, "fret": 5, "hopo": "hammer"}]},
                            {"duration": "quarter", "notes": [{"string": 1, "fret": 2}]},
                            {"duration": "quarter", "notes": [{"string": 1, "fret": 3, "hopo": "origin"}]},
                            {"duration": "quarter", "notes": [{"string": 1, "fret": 3}]},
                        ]
                    },
                }
            ]
        )
        report = validate_score(sc)
        self.assertFalse(report.ok)
        self.assertEqual(len(report.errors), 2)

    def test_ds_coda_missing_target_rejected(self) -> None:
        sc = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "directions": {"jump": "DaSegnoAlCoda"},
                    "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 0}]}]},
                }
            ]
        )
        report = validate_score(sc)
        self.assertFalse(report.ok)
        self.assertEqual(len(report.errors), 2)  # Missing Segno and Coda

    def test_chunk_mode_non_1_bars_and_cross_chunk_directions(self) -> None:
        chunk = _minimal_score(
            bars=[
                {
                    "number": 20,
                    "directions": {"jump": "DaCoda"},
                    "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 0}]}]},
                },
                {
                    "number": 21,
                    "directions": {"jump": "DaSegnoAlCoda"},
                    "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 2}]}]},
                },
            ]
        )
        # Strict full-song validation rejects missing Segno/Coda and warns on bar.number != 1..2
        strict_rep = validate_score(chunk, chunk_mode=False)
        self.assertFalse(strict_rep.ok)
        self.assertEqual(len(strict_rep.warnings), 2)

        # Chunk mode allows sequential starting bar 20..21 with 0 errors and 0 warnings
        chunk_rep = validate_score(chunk, chunk_mode=True)
        self.assertTrue(chunk_rep.ok, chunk_rep.format_summary())
        self.assertEqual(len(chunk_rep.warnings), 0, chunk_rep.format_summary())

        # Out-of-sequence gap inside chunk still warns
        gapped = copy.deepcopy(chunk)
        gapped["bars"][1]["number"] = 25
        gapped_rep = validate_score(gapped, chunk_mode=True)
        self.assertTrue(gapped_rep.ok)
        self.assertEqual(len(gapped_rep.warnings), 1)

        # Cross-chunk Coda bar with incoming hopo='destination' and tie_end passes in chunk_mode
        coda_chunk = _minimal_score(
            bars=[
                {
                    "number": 50,
                    "directions": {"target": "Coda"},
                    "voices": {
                        "0": [
                            {
                                "duration": "whole",
                                "notes": [
                                    {"string": 1, "fret": 5, "hopo": "destination"},
                                    {"string": 2, "fret": 5, "tie_end": True},
                                ],
                            }
                        ]
                    },
                }
            ]
        )
        coda_chunk_rep = validate_score(coda_chunk, chunk_mode=True)
        self.assertTrue(coda_chunk_rep.ok, coda_chunk_rep.format_summary())
        self.assertEqual(len(coda_chunk_rep.warnings), 0, coda_chunk_rep.format_summary())

        # CLI --chunk-mode flag works end-to-end
        with tempfile.TemporaryDirectory() as td:
            chunk_path = pathlib.Path(td) / "chunk.json"
            chunk_path.write_text(json.dumps(chunk), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli_main(["validate", str(chunk_path)]), 1)
                self.assertEqual(cli_main(["validate", str(chunk_path), "--chunk-mode"]), 0)

    def test_full_song_coda_incoming_hopo_and_tie(self) -> None:
        # Mirrors Track 6 m.26 (DaCoda) -> m.27 (linear pass 1) & m.50 (Coda pass 2)
        sc = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "directions": {"target": "Segno"},
                    "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 0}]}]},
                },
                {
                    "number": 2,
                    "directions": {"jump": "DaCoda"},
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 1, "fret": 0}]},
                            {
                                "duration": "half",
                                "notes": [
                                    {"string": 1, "fret": 4, "hopo": "hammer"},
                                    {"string": 2, "fret": 4, "tie_start": True},
                                ],
                            },
                        ]
                    },
                },
                {
                    "number": 3,
                    "voices": {
                        "0": [
                            {
                                "duration": "whole",
                                "notes": [
                                    {"string": 1, "fret": 5, "hopo": "destination"},
                                    {"string": 2, "fret": 4, "tie_end": True},
                                ],
                            }
                        ]
                    },
                },
                {
                    "number": 4,
                    "directions": {"jump": "DaSegnoAlCoda"},
                    "voices": {"0": [{"duration": "whole", "notes": [{"string": 6, "fret": 0}]}]},
                },
                {
                    "number": 5,
                    "directions": {"target": "Coda"},
                    "voices": {
                        "0": [
                            {
                                "duration": "whole",
                                "notes": [
                                    {"string": 1, "fret": 5, "hopo": "destination"},
                                    {"string": 2, "fret": 4, "tie_end": True},
                                ],
                            }
                        ]
                    },
                },
            ]
        )
        rep = validate_score(sc)
        self.assertTrue(rep.ok, rep.format_summary())
        self.assertEqual(len(rep.warnings), 0, rep.format_summary())

        # Wrong tie_end fret on Coda bar must still fail strict validation
        bad_tie = copy.deepcopy(sc)
        bad_tie["bars"][4]["voices"]["0"][0]["notes"][1]["fret"] = 7
        rep_bad = validate_score(bad_tie)
        self.assertFalse(rep_bad.ok)
        self.assertTrue(any("does not match tie_start fret 4" in e.message for e in rep_bad.errors))

        # Missing predecessor note on DaCoda bar for hopo='destination' must warn
        bad_hopo = copy.deepcopy(sc)
        bad_hopo["bars"][4]["voices"]["0"][0]["notes"][0]["string"] = 3
        rep_h = validate_score(bad_hopo)
        self.assertTrue(any("DaCoda bar 2" in w.message for w in rep_h.warnings))

    def test_invalid_triplet_feel_and_pitch_override_rejected(self) -> None:
        sc = _minimal_score(
            triplet_feel="not_a_feel",
            bars=[
                {
                    "number": 1,
                    "triplet_feel": "bogus",
                    "voices": {
                        "0": [
                            {
                                "duration": "whole",
                                "notes": [{"string": 4, "fret": 8, "pitch_override": "Z9"}],
                            }
                        ]
                    },
                }
            ],
        )
        rep = validate_score(sc)
        self.assertFalse(rep.ok)
        self.assertEqual(len(rep.errors), 3)


class TestCompiler(unittest.TestCase):
    @unittest.skipUnless(
        TEMPLATE_BOOTSTRAPPED,
        "Guitar Pro 8 template not bootstrapped - run: python tools/tablens_setup.py bootstrap-template --from <seed.gp>",
    )
    def test_compile_smoke_to_valid_gp_archive(self) -> None:
        data = json.loads(SMOKE_JSON.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            out_gp = pathlib.Path(td) / "out.gp"
            compile_score(data, out_gp)
            self.assertTrue(out_gp.is_file())
            with zipfile.ZipFile(out_gp) as zf:
                names = set(zf.namelist())
                self.assertIn("VERSION", names)
                self.assertIn("meta.json", names)
                self.assertIn("Content/score.gpif", names)
                self.assertIn("Content/BinaryStylesheet", names)
                self.assertIn("Content/PartConfiguration", names)
                self.assertIn("Content/Stylesheets/score.gpss", names)
                # Reference stylesheet files (*.gps) must never be packed into a .gp archive
                self.assertFalse(any(n.lower().endswith(".gps") for n in names))
                # The style-sheet binary comes from the user's own Guitar Pro 8 stylesheet;
                # its content is user specific, so only assert that it is present.
                self.assertTrue(zf.read("Content/BinaryStylesheet"))
                root = ET.fromstring(zf.read("Content/score.gpif"))
                self.assertEqual(root.tag, "GPIF")
                self.assertEqual(root.findtext("GPVersion"), "8.0.0")
                self.assertEqual(len(root.find("MasterBars")), 10)
                self.assertEqual(len(root.find("Bars")), 10)

    def test_capo_impacts_notation_toggle(self) -> None:
        # Missing capo_impacts_notation when capo > 0 must now be rejected
        sc_missing = _minimal_score(
            track={"tuning": "dadgad", "capo": 2},
            key={"accidentals": 4, "mode": "Major"},
        )
        rep_missing = validate_score(sc_missing)
        self.assertFalse(rep_missing.ok)
        self.assertTrue(any("capo_impacts_notation" in e.location for e in rep_missing.errors))

        sc_default = _minimal_score(
            track={"tuning": "dadgad", "capo": 2, "capo_impacts_notation": True},
            key={"accidentals": 4, "mode": "Major"},
        )
        xml_default = compile_gpif(sc_default)
        root_d = ET.fromstring(xml_default)
        self.assertEqual(root_d.findtext(".//Transpose/Chromatic"), "0")
        self.assertEqual(root_d.findtext(".//Transpose/Octave"), "-1")
        self.assertEqual(root_d.findtext(".//MasterBar/Key/AccidentalCount"), "4")
        note0 = root_d.find(".//Notes/Note")
        assert note0 is not None
        # D4 (62) + Capo 2 = E4 (64) -> Concert E5, Transposed E6
        self.assertEqual(note0.findtext('.//Property[@name="Midi"]/Number'), "64")
        self.assertEqual(note0.findtext('.//Property[@name="TransposedPitch"]/Pitch/Step'), "E")

        sc_rel = _minimal_score(
            track={"tuning": "dadgad", "capo": 2, "capo_impacts_notation": False},
            key={"accidentals": 3, "mode": "Major"},
        )
        root_r = ET.fromstring(compile_gpif(sc_rel))
        # Verified live in GP8: Chromatic=+2 (Concert = Written - 12 + 2) and Concert Key = 5 sharps (B major),
        # so GP8 & alphaTab display written key = 3 sharps (A major) + capo-relative written noteheads!
        self.assertEqual(root_r.findtext(".//Transpose/Chromatic"), "2")
        self.assertEqual(root_r.findtext(".//Transpose/Octave"), "-1")
        self.assertEqual(root_r.findtext(".//MasterBar/Key/AccidentalCount"), "5")
        note0_r = root_r.find(".//Notes/Note")
        assert note0_r is not None
        self.assertEqual(note0_r.findtext('.//Property[@name="Midi"]/Number'), "64")
        self.assertEqual(note0_r.findtext('.//Property[@name="TransposedPitch"]/Pitch/Step'), "D")

    def test_compile_rejects_invalid_score(self) -> None:
        bad = _minimal_score(
            bars=[{"number": 1, "voices": {"0": [{"duration": "quarter", "rest": True}]}}]
        )
        with self.assertRaises(ValidationError):
            compile_gpif(bad, validate=True)

    def test_triplet_feel_emission_and_persistence(self) -> None:
        sc = _minimal_score(
            triplet_feel="swing",
            bars=[
                {"number": 1, "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 0}]}]}},
                {"number": 2, "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 2}]}]}},
                {
                    "number": 3,
                    "triplet_feel": "None",
                    "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 4}]}]},
                },
                {"number": 4, "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 5}]}]}},
            ],
        )
        root = ET.fromstring(compile_gpif(sc))
        mbs = root.findall("./MasterBars/MasterBar")
        self.assertEqual(len(mbs), 4)
        self.assertEqual(mbs[0].findtext("TripletFeel"), "Triplet8th")
        self.assertEqual(mbs[1].findtext("TripletFeel"), "Triplet8th")
        self.assertEqual(mbs[2].findtext("TripletFeel"), "NoTripletFeel")
        self.assertEqual(mbs[3].findtext("TripletFeel"), "NoTripletFeel")

        # Score without triplet_feel omits <TripletFeel> completely
        plain_root = ET.fromstring(compile_gpif(_minimal_score()))
        self.assertIsNone(plain_root.find("./MasterBars/MasterBar/TripletFeel"))

    def test_pitch_override_written_capo_and_verbatim_tab(self) -> None:
        # Track 7 m.57 setup: DGDGAD, Capo 2, capo_impacts_notation=False, written C6 on str 4 fret 8
        sc = _minimal_score(
            track={"tuning": "d_g_d_g_a_d", "capo": 2, "capo_impacts_notation": False},
            key={"accidentals": -2, "mode": "Minor"},
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {
                                "duration": "quarter",
                                "notes": [{"string": 4, "fret": 8, "pitch_override": "C6"}],
                            },
                            {
                                "duration": "quarter",
                                "notes": [{"string": 4, "fret": 9, "pitch_override": "B5"}],
                            },
                            {
                                "duration": "half",
                                "notes": [{"string": 3, "fret": 9, "pitch_override": "D6"}],
                            },
                        ]
                    },
                }
            ],
        )
        root = ET.fromstring(compile_gpif(sc))
        notes = root.findall("./Notes/Note")
        self.assertEqual(len(notes), 3)

        # Note 0: pitch_override='C6' (treble staff MIDI 84 -> guitar written MIDI 72, sounding MIDI 74 = D5)
        # TAB fret=8, string=4 (GPIF string 2) preserved verbatim!
        n0 = notes[0]
        self.assertEqual(n0.findtext('.//Property[@name="Fret"]/Fret'), "8")
        self.assertEqual(n0.findtext('.//Property[@name="String"]/String'), "2")
        self.assertEqual(n0.findtext('.//Property[@name="Midi"]/Number'), "74")
        self.assertEqual(n0.findtext('.//Property[@name="ConcertPitch"]/Pitch/Step'), "D")
        self.assertEqual(n0.findtext('.//Property[@name="ConcertPitch"]/Pitch/Octave'), "6")
        self.assertEqual(n0.findtext('.//Property[@name="TransposedPitch"]/Pitch/Step'), "C")
        self.assertEqual(n0.findtext('.//Property[@name="TransposedPitch"]/Pitch/Octave'), "7")

        # Note 1: pitch_override='B5' (written guitar MIDI 71, sounding MIDI 73)
        n1 = notes[1]
        self.assertEqual(n1.findtext('.//Property[@name="Fret"]/Fret'), "9")
        self.assertEqual(n1.findtext('.//Property[@name="Midi"]/Number'), "73")
        self.assertEqual(n1.findtext('.//Property[@name="TransposedPitch"]/Pitch/Step'), "B")
        self.assertEqual(n1.findtext('.//Property[@name="TransposedPitch"]/Pitch/Octave'), "6")

        # Note 2: pitch_override='D6' (written guitar MIDI 74, sounding MIDI 76 = E5)
        n2 = notes[2]
        self.assertEqual(n2.findtext('.//Property[@name="Fret"]/Fret'), "9")
        self.assertEqual(n2.findtext('.//Property[@name="String"]/String'), "3")
        self.assertEqual(n2.findtext('.//Property[@name="Midi"]/Number'), "76")
        self.assertEqual(n2.findtext('.//Property[@name="TransposedPitch"]/Pitch/Step'), "D")
        self.assertEqual(n2.findtext('.//Property[@name="TransposedPitch"]/Pitch/Octave'), "7")

        # When capo_impacts_notation=True, Midi equals written_guitar_midi (no extra +capo)
        sc_sound = copy.deepcopy(sc)
        sc_sound["track"]["capo_impacts_notation"] = True
        root_s = ET.fromstring(compile_gpif(sc_sound))
        n0_s = root_s.find("./Notes/Note")
        assert n0_s is not None
        self.assertEqual(n0_s.findtext('.//Property[@name="Midi"]/Number'), "72")
        self.assertEqual(n0_s.findtext('.//Property[@name="ConcertPitch"]/Pitch/Step'), "C")
        self.assertEqual(n0_s.findtext('.//Property[@name="ConcertPitch"]/Pitch/Octave'), "6")
        self.assertEqual(n0_s.findtext('.//Property[@name="TransposedPitch"]/Pitch/Step'), "C")
        self.assertEqual(n0_s.findtext('.//Property[@name="TransposedPitch"]/Pitch/Octave'), "7")

    def test_natural_harmonic_fret_3_0_compile(self) -> None:
        sc = _minimal_score(
            track={"tuning": "open_d6", "capo": 2, "capo_impacts_notation": False},
            key={"accidentals": 2, "mode": "Major"},
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {
                                "duration": "whole",
                                "ottava": "8va",
                                "notes": [{"string": 1, "fret": 3, "harmonic": "natural"}],
                            }
                        ]
                    },
                }
            ],
        )
        root = ET.fromstring(compile_gpif(sc))
        n0 = root.find("./Notes/Note")
        assert n0 is not None
        # Verified live in GP8: Natural harmonics emit Fret=0 + open-string base pitch
        # (D4=62 written -> D6 GPIF; +Capo 2 = E4=64 concert -> E5 GPIF), and normalize
        # integer harmonic fret 3 -> 3.2 so GP8 applies +31 semitones (A7 written -> A6 under 8va).
        self.assertEqual(n0.findtext('.//Property[@name="Fret"]/Fret'), "0")
        self.assertEqual(n0.findtext('.//Property[@name="Midi"]/Number'), "64")
        self.assertEqual(n0.findtext('.//Property[@name="ConcertPitch"]/Pitch/Step'), "E")
        self.assertEqual(n0.findtext('.//Property[@name="ConcertPitch"]/Pitch/Octave'), "5")
        self.assertEqual(n0.findtext('.//Property[@name="TransposedPitch"]/Pitch/Step'), "D")
        self.assertEqual(n0.findtext('.//Property[@name="TransposedPitch"]/Pitch/Octave'), "6")
        self.assertEqual(n0.findtext('.//Property[@name="HarmonicType"]/HType'), "Natural")
        self.assertEqual(n0.findtext('.//Property[@name="HarmonicFret"]/HFret'), "3.2")
        self.assertEqual(root.findtext("./Beats/Beat/Ottavia"), "8va")

    def test_natural_harmonics_12_7_5_4_capo2_open_pitch_and_flat_spelling(self) -> None:
        # Regression test for Bug A (Kings Park Air <5> + 8va) & Bug B (Hiroshige <7> on Bb3 -> F6, no E#6)
        sc = _minimal_score(
            track={"tuning": "eb_ab_c_g_bb_c", "capo": 2, "capo_impacts_notation": False},
            key={"accidentals": -3, "mode": "Minor"},
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {"duration": "quarter", "notes": [{"string": 1, "fret": 12, "harmonic": "natural"}]},
                            {"duration": "quarter", "notes": [{"string": 1, "fret": 7, "harmonic": "natural"}]},
                            {"duration": "quarter", "notes": [{"string": 2, "fret": 7, "harmonic": "natural"}]},
                            {"duration": "quarter", "ottava": "8va", "notes": [{"string": 1, "fret": 5, "harmonic": "natural"}]},
                        ]
                    },
                },
                {
                    "number": 2,
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 1, "fret": 4, "harmonic": "natural"}]},
                            {"duration": "half", "notes": [{"string": 1, "fret": 2, "harmonic": {"type": "artificial", "fret": 7}}]},
                        ]
                    },
                },
            ],
        )
        root = ET.fromstring(compile_gpif(sc))
        notes = root.findall("./Notes/Note")
        self.assertEqual(len(notes), 6)

        # Notes 0, 1, 3, 4: str 1 (C4=60) natural harmonics at 12, 7, 5, 4
        # All emit Fret=0, Midi=62 (D4 concert), ConcertPitch=D5, TransposedPitch=C6
        for idx, expected_hf in [(0, "12"), (1, "7"), (3, "5"), (4, "4")]:
            n = notes[idx]
            self.assertEqual(n.findtext('.//Property[@name="Fret"]/Fret'), "0")
            self.assertEqual(n.findtext('.//Property[@name="Midi"]/Number'), "62")
            self.assertEqual(n.findtext('.//Property[@name="ConcertPitch"]/Pitch/Step'), "D")
            self.assertEqual(n.findtext('.//Property[@name="ConcertPitch"]/Pitch/Octave'), "5")
            self.assertEqual(n.findtext('.//Property[@name="TransposedPitch"]/Pitch/Step'), "C")
            self.assertEqual(n.findtext('.//Property[@name="TransposedPitch"]/Pitch/Octave'), "6")
            self.assertEqual(n.findtext('.//Property[@name="HarmonicType"]/HType'), "Natural")
            self.assertEqual(n.findtext('.//Property[@name="HarmonicFret"]/HFret'), expected_hf)

        # Note 2: str 2 (Bb3=58) natural harmonic at 7 -> Fret=0, Midi=60 (C4), TransposedPitch=Bb5
        # Flat spelling + Fret=0 ensures GP8 draws clean F6 (never spurious E#6!)
        n2 = notes[2]
        self.assertEqual(n2.findtext('.//Property[@name="Fret"]/Fret'), "0")
        self.assertEqual(n2.findtext('.//Property[@name="Midi"]/Number'), "60")
        self.assertEqual(n2.findtext('.//Property[@name="TransposedPitch"]/Pitch/Step'), "B")
        self.assertEqual(n2.findtext('.//Property[@name="TransposedPitch"]/Pitch/Accidental'), "b")
        self.assertEqual(n2.findtext('.//Property[@name="TransposedPitch"]/Pitch/Octave'), "5")
        self.assertEqual(n2.findtext('.//Property[@name="HarmonicFret"]/HFret'), "7")

        # Note 5: Artificial harmonic fret 2 + HFret 7 on str 1 (C4=60) -> keeps Fret=2 & fretted base pitch (D4=62 written, E4=64 concert)
        n5 = notes[5]
        self.assertEqual(n5.findtext('.//Property[@name="Fret"]/Fret'), "2")
        self.assertEqual(n5.findtext('.//Property[@name="Midi"]/Number'), "64")
        self.assertEqual(n5.findtext('.//Property[@name="ConcertPitch"]/Pitch/Step'), "E")
        self.assertEqual(n5.findtext('.//Property[@name="ConcertPitch"]/Pitch/Octave'), "5")
        self.assertEqual(n5.findtext('.//Property[@name="TransposedPitch"]/Pitch/Step'), "D")
        self.assertEqual(n5.findtext('.//Property[@name="TransposedPitch"]/Pitch/Octave'), "6")
        self.assertEqual(n5.findtext('.//Property[@name="HarmonicType"]/HType'), "Artificial")
        self.assertEqual(n5.findtext('.//Property[@name="HarmonicFret"]/HFret'), "7")

        # Beat 3 carries <Ottavia>8va</Ottavia>
        beats = root.findall("./Beats/Beat")
        self.assertEqual(beats[3].findtext("Ottavia"), "8va")

    def test_explicit_systems_layout_and_hide_page_footer(self) -> None:
        bars = [
            {
                "number": i,
                "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 0}]}]},
            }
            for i in range(1, 8)
        ]
        sc = _minimal_score(
            bars=bars,
            layout={"bars_per_line": 4, "systems_layout": [3, 2, 2], "hide_page_footer": True},
        )
        root = ET.fromstring(compile_gpif(sc))
        self.assertEqual(root.findtext("./Score/ScoreSystemsLayout"), "3 2 2")
        self.assertEqual(root.findtext("./Tracks/Track/SystemsLayout"), "3 2 2")
        self.assertEqual(root.findtext("./Score/FirstPageFooter"), "")
        self.assertEqual(root.findtext("./Score/PageFooter"), "")

        # Sum mismatch must raise ValueError
        bad_sum = copy.deepcopy(sc)
        bad_sum["layout"]["systems_layout"] = [3, 3]
        with self.assertRaises(ValueError):
            compile_gpif(bad_sum)

        # Non-positive value must raise ValueError
        bad_val = copy.deepcopy(sc)
        bad_val["layout"]["systems_layout"] = [3, 0, 4]
        with self.assertRaises(ValueError):
            compile_gpif(bad_val)

        # Default keeps PAGE_FOOTER_HTML
        sc_default = _minimal_score(bars=bars)
        root_d = ET.fromstring(compile_gpif(sc_default))
        self.assertIn("Page %page%/%pages%", root_d.findtext("./Score/PageFooter") or "")
        self.assertEqual(root_d.findtext("./Score/ScoreSystemsLayout"), "4 3")


    def test_cross_voice_dynamic_isolation_and_composer_alias(self) -> None:
        sc = _minimal_score(
            meta={"title": "Dyn Test", "composer": "Sample Composer"},
            default_dynamic="MP",
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 1, "fret": 0}]},
                            {"duration": "half", "dynamic": "MF", "notes": [{"string": 1, "fret": 2}]},
                        ],
                        "1": [
                            {"duration": "whole", "notes": [{"string": 6, "fret": 0}]},
                        ],
                    },
                },
                {
                    "number": 2,
                    "voices": {
                        "0": [
                            {"duration": "whole", "notes": [{"string": 1, "fret": 4}]},
                        ],
                        "1": [
                            {"duration": "half", "notes": [{"string": 6, "fret": 0}]},
                            {"duration": "half", "dynamic": "P", "notes": [{"string": 5, "fret": 0}]},
                        ],
                        "2": [
                            {"duration": "whole", "notes": [{"string": 3, "fret": 0}]},
                        ],
                    },
                },
            ],
        )
        root = ET.fromstring(compile_gpif(sc))
        self.assertEqual(root.findtext("./Score/Music"), "Sample Composer")

        beats_by_id = {int(b.attrib["id"]): b.findtext("Dynamic") for b in root.findall("./Beats/Beat")}
        voices_by_id = {
            int(v.attrib["id"]): [beats_by_id[int(bid)] for bid in (v.findtext("Beats") or "").split()]
            for v in root.findall("./Voices/Voice")
        }
        bars_xml = root.findall("./Bars/Bar")
        b1_vids = [int(x) for x in (bars_xml[0].findtext("Voices") or "").split()]
        b2_vids = [int(x) for x in (bars_xml[1].findtext("Voices") or "").split()]

        self.assertEqual(voices_by_id[b1_vids[0]], ["MP", "MF"])
        self.assertEqual(voices_by_id[b1_vids[1]], ["MP"])
        self.assertEqual(voices_by_id[b2_vids[0]], ["MF"])
        self.assertEqual(voices_by_id[b2_vids[1]], ["MF", "P"])
        self.assertEqual(voices_by_id[b2_vids[2]], ["MF"])

        sc2 = copy.deepcopy(sc)
        sc2["meta"]["music"] = "Explicit Music"
        root2 = ET.fromstring(compile_gpif(sc2))
        self.assertEqual(root2.findtext("./Score/Music"), "Explicit Music")

    def test_final_bar_double_bar_warning(self) -> None:
        sc = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "double_bar": True,
                    "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 0}]}]},
                },
                {
                    "number": 2,
                    "double_bar": True,
                    "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 2}]}]},
                },
            ]
        )
        rep = validate_score(sc, chunk_mode=False)
        self.assertTrue(rep.ok)
        self.assertEqual(len(rep.warnings), 1)
        self.assertEqual(rep.warnings[0].location, "bar 2")
        self.assertIn("double_bar", rep.warnings[0].message)

        rep_chunk = validate_score(sc, chunk_mode=True)
        self.assertTrue(rep_chunk.ok)
        self.assertEqual(len(rep_chunk.warnings), 0)




class TestPhase1GpBuilderUpgrades(unittest.TestCase):
    def test_dangling_slide_error_and_same_fret_warning(self) -> None:
        # Dangling legato slide (no target note on string 1 in next beat) -> error
        sc_dangling = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 1, "fret": 5, "slide": "legato"}]},
                            {"duration": "half", "rest": True},
                        ]
                    },
                }
            ]
        )
        rep = validate_score(sc_dangling)
        self.assertFalse(rep.ok)
        self.assertTrue(any("dangling" in e.message.lower() or "slide" in e.message.lower() for e in rep.errors))

        # Same-fret legato slide -> warning only, still ok
        sc_same = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 1, "fret": 5, "slide": "legato"}]},
                            {"duration": "half", "notes": [{"string": 1, "fret": 5}]},
                        ]
                    },
                }
            ]
        )
        rep_same = validate_score(sc_same)
        self.assertTrue(rep_same.ok, str(rep_same.errors))
        self.assertTrue(any("identical frets" in w.message.lower() for w in rep_same.warnings))

    def test_chunk_mode_boundary_bar_guards(self) -> None:
        # base_bar_num == 1 MUST reject tie_end & hopo destination on bar 1 beat 0
        sc_b1 = _minimal_score(
            bars=[
                {
                    "number": 1,
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 1, "fret": 5, "tie_end": True}]},
                            {"duration": "half", "notes": [{"string": 1, "fret": 7, "hopo": "destination"}]},
                        ]
                    },
                }
            ]
        )
        rep_b1 = validate_score(sc_b1, chunk_mode=True)
        self.assertFalse(rep_b1.ok)

        # base_bar_num == 5 allows tie_end on non_grace[0] (after leading grace) and outgoing slide/tie/hopo on last bar
        sc_b5 = _minimal_score(
            bars=[
                {
                    "number": 5,
                    "voices": {
                        "0": [
                            {"duration": "16th", "grace": "before_beat", "notes": [{"string": 2, "fret": 2}]},
                            {"duration": "half", "notes": [{"string": 1, "fret": 5, "tie_end": True}]},
                            {"duration": "half", "notes": [{"string": 1, "fret": 7, "hopo": "origin"}]},
                        ]
                    },
                },
                {
                    "number": 6,
                    "voices": {
                        "0": [
                            {"duration": "half", "notes": [{"string": 1, "fret": 9, "hopo": "destination"}]},
                            {"duration": "half", "notes": [{"string": 1, "fret": 9, "tie_start": True, "slide": "shift"}]},
                        ]
                    },
                },
            ]
        )
        rep_b5 = validate_score(sc_b5, chunk_mode=True)
        self.assertTrue(rep_b5.ok, str(rep_b5.errors))

        # Delayed voice entry on bar 6 (not first bar of chunk!) must NOT be exempted for dangling tie_end
        sc_mid_delay = _minimal_score(
            bars=[
                {"number": 5, "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 0}]}]}},
                {
                    "number": 6,
                    "voices": {
                        "0": [{"duration": "whole", "notes": [{"string": 1, "fret": 0}]}],
                        "1": [{"duration": "whole", "notes": [{"string": 6, "fret": 0, "tie_end": True}]}],
                    },
                },
            ]
        )
        rep_delay = validate_score(sc_mid_delay, chunk_mode=True)
        self.assertFalse(rep_delay.ok)

    def test_assemble_dynamic_injection_and_header_conflict(self) -> None:
        from src.gp_builder.assemble import assemble_chunks

        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            c1 = _minimal_score(
                default_dynamic="mf",
                bars=[{"number": 1, "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 0}]}]}}],
            )
            c2_dyn = {
                "default_dynamic": "pp",
                "bars": [{"number": 2, "voices": {"0": [{"duration": "whole", "notes": [{"string": 1, "fret": 2}]}]}}],
            }
            p1 = tdir / "chunk_1.json"
            p2 = tdir / "chunk_2.json"
            out_p = tdir / "full.json"
            p1.write_text(json.dumps(c1), encoding="utf-8")
            p2.write_text(json.dumps(c2_dyn), encoding="utf-8")
            merged = assemble_chunks([p1, p2])
            self.assertNotIn("default_dynamic", merged["bars"][1])
            self.assertEqual(merged["bars"][1]["voices"]["0"][0].get("dynamic"), "PP")

            # Conflicting top-level time_signature without bar[0] override must raise ValueError
            c2_conflict = {
                "time_signature": "3/4",
                "bars": [{"number": 2, "voices": {"0": [{"duration": "half", "dots": 1, "notes": [{"string": 1, "fret": 2}]}]}}],
            }
            p2c = tdir / "chunk_2_conflict.json"
            p2c.write_text(json.dumps(c2_conflict), encoding="utf-8")
            with self.assertRaises(ValueError):
                assemble_chunks([p1, p2c])

    def test_cli_validate_with_analysis_exit_codes(self) -> None:
        from src.gp_builder.__main__ import main as gp_main

        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            sc = _minimal_score(
                track={"tuning": "dadgad", "capo": 2, "capo_impacts_notation": False},
                key={"accidentals": 2, "mode": "Major"},
                time_signature="4/4",
            )
            sp = tdir / "score.json"
            sp.write_text(json.dumps(sc), encoding="utf-8")

            an_ok = tdir / "analysis_ok.json"
            an_ok.write_text(
                json.dumps({"tuning": "dadgad", "capo": 2, "capo_impacts_notation": False, "time_signature": "4/4"}),
                encoding="utf-8",
            )
            self.assertEqual(gp_main(["validate", str(sp), "--analysis", str(an_ok)]), 0)

            an_bad = tdir / "analysis_bad.json"
            an_bad.write_text(json.dumps({"capo": 4}), encoding="utf-8")
            self.assertEqual(gp_main(["validate", str(sp), "--analysis", str(an_bad)]), 1)

            # Missing analysis file -> exit 2
            self.assertEqual(gp_main(["validate", str(sp), "--analysis", str(tdir / "missing.json")]), 2)

    def test_grid_shorthand_patch_allow_bars(self) -> None:
        from src.gp_builder.grid_shorthand import main as gs_main

        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            base = _minimal_score(
                bars=[
                    {
                        "number": 1,
                        "voices": {
                            "0": [
                                {
                                    "duration": "whole",
                                    "chord": "D",
                                    "notes": [{"string": 1, "fret": 2, "left_finger": 2}],
                                }
                            ]
                        },
                    },
                    {
                        "number": 2,
                        "time_signature": "3/4",
                        "voices": {
                            "0": [
                                {"duration": "quarter", "notes": [{"string": 1, "fret": 2}]},
                                {"duration": "half", "notes": [{"string": 1, "fret": 4}]},
                            ]
                        },
                    },
                    {
                        "number": 3,
                        "voices": {
                            "0": [
                                {"duration": "half", "dots": 1, "notes": [{"string": 1, "fret": 5}]},
                            ]
                        },
                    },
                ]
            )
            base_p = tdir / "base.json"
            base_p.write_text(json.dumps(base), encoding="utf-8")

            # Patch bar 2 (inheriting 3/4) + add cross-bar tie on bar 1 boundary beat while preserving chord & left_finger
            patch_txt = tdir / "patch.grid.txt"
            patch_txt.write_text(
                "bar 1\n  v0: 1(1:2~)\nbar 2\n  v0: 1/4(~1:2) 1/2(1:7)\n",
                encoding="utf-8",
            )
            out_p = tdir / "patched.json"
            rc = gs_main(["patch", str(base_p), str(patch_txt), "--allow-bars", "2", "-o", str(out_p)])
            self.assertEqual(rc, 0)
            patched = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(patched["bars"][0]["voices"]["0"][0].get("chord"), "D")
            self.assertEqual(patched["bars"][0]["voices"]["0"][0]["notes"][0].get("left_finger"), 2)
            self.assertTrue(patched["bars"][0]["voices"]["0"][0]["notes"][0].get("tie_start"))
            self.assertEqual(patched["bars"][1]["voices"]["0"][1]["notes"][0]["fret"], 7)

            # Attempting to modify locked bar 3 must fail with exit code 1 and not write output
            bad_patch = tdir / "bad_patch.grid.txt"
            bad_patch.write_text("bar 3\n  v0: 1/2(1:9) 1/4(1:5)\n", encoding="utf-8")
            bad_out = tdir / "bad_out.json"
            rc_bad = gs_main(["patch", str(base_p), str(bad_patch), "--allow-bars", "2", "-o", str(bad_out)])
            self.assertEqual(rc_bad, 1)
            self.assertFalse(bad_out.exists())

    def test_gp_builder_stdlib_only_ast(self) -> None:
        import ast
        import sys

        gp_dir = pathlib.Path(__file__).resolve().parent.parent / "src" / "gp_builder"
        stdlib = set(sys.stdlib_module_names)
        for py_file in sorted(gp_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertIn(top, stdlib | {"src"}, f"{py_file.name} imports non-stdlib {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        continue
                    mod = node.module or ""
                    top = mod.split(".")[0]
                    if top == "src":
                        self.assertTrue(mod.startswith("src.gp_builder"), f"{py_file.name} imports outside gp_builder: {mod}")
                    else:
                        self.assertIn(top, stdlib, f"{py_file.name} imports non-stdlib {mod}")


if __name__ == "__main__":
    unittest.main()
