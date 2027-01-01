# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""Compiler from validated JSON fingerstyle score to native Guitar Pro 8 (.gp) archive."""

from __future__ import annotations

import json
import pathlib
from typing import Any
from xml.sax.saxutils import escape
import zipfile

from .music_theory import (
    TEMPO_UNIT_MAP,
    default_beaming_groups,
    guitar_string_to_gpif,
    midi_to_gpif_pitch,
    normalize_harmonic_fret,
    normalize_note_value,
    normalize_triplet_feel,
    parse_pitch_to_midi,
    parse_time_signature,
    parse_tuplet,
    resolve_tuning,
    transpose_key_signature,
)
from .score_analysis import extract_voices
from .validator import ValidationError, _normalize_slides, validate_score

TEMPLATE_DIR = pathlib.Path(__file__).resolve().parent / "template"

FIRST_PAGE_HEADER_HTML = (
    '<html><head><meta name="qrichtext" content="1" />'
    '<style type="text/css">p, li { white-space: pre-wrap; }</style></head>'
    '<body style=" font-family:\'Times New Roman\'; font-size:16pt; font-weight:400; font-style:normal;">'
    '<p align="center" style=" margin-top:0px; margin-bottom:0px; margin-left:0px; margin-right:0px; '
    '-qt-block-indent:0; text-indent:0px; font-family:\'Sans Serif\'; font-size:10pt;">'
    '<span style=" font-family:\'Times New Roman\'; font-size:35pt;">%TITLE%</span></p>'
    '<p align="center" style=" margin-top:0px; margin-bottom:0px; margin-left:0px; margin-right:0px; '
    '-qt-block-indent:0; text-indent:0px; font-family:\'Sans Serif\'; font-size:10pt;">'
    '<span style=" font-family:\'Times New Roman\'; font-size:16pt;">%SUBTITLE%</span></p>'
    '<p align="center" style=" margin-top:0px; margin-bottom:0px; margin-left:0px; margin-right:0px; '
    '-qt-block-indent:0; text-indent:0px; font-family:\'Sans Serif\'; font-size:10pt;">'
    '<span style=" font-family:\'Times New Roman\'; font-size:16pt;">%ARTIST%</span></p>'
    '<p align="center" style=" margin-top:0px; margin-bottom:0px; margin-left:0px; margin-right:0px; '
    '-qt-block-indent:0; text-indent:0px; font-family:\'Sans Serif\'; font-size:10pt;">'
    '<span style=" font-family:\'Times New Roman\'; font-size:16pt;">%ALBUM%</span></p>'
    '<p align="center" style=" margin-top:0px; margin-bottom:0px; margin-left:0px; margin-right:0px; '
    '-qt-block-indent:0; text-indent:0px; font-family:\'Sans Serif\'; font-size:10pt;">'
    '<span style=" font-family:\'Times New Roman\'; font-size:12pt;">%WORDS&amp;MUSIC%</span></p>'
    "</body></html>"
)

PAGE_FOOTER_HTML = (
    '<html><head><meta name="qrichtext" content="1" />'
    '<style type="text/css">p, li { white-space: pre-wrap; }</style></head>'
    '<body style=" font-family:\'Lucida Grande\'; font-size:13pt; font-weight:400; font-style:normal;">'
    '<p align="right" style=" margin-top:0px; margin-bottom:0px; margin-left:0px; margin-right:0px; '
    '-qt-block-indent:0; text-indent:0px; font-family:\'Times\'; font-size:14pt;">Page %page%/%pages%</p>'
    "</body></html>"
)

MASTER_RSE_XML = """<RSE>
<Master>
<Effect id="M06_DynamicAnalogDynamic">
<Parameters>0.2 0.6 0.35 0.3 0.2 0.6 0.75 0.5</Parameters>
</Effect>
<Effect id="M05_StudioReverbPlatePercussive">
<Parameters>1 0.6 0.3 0.8 0.2</Parameters>
</Effect>
<Effect id="M08_GraphicEQ10Band">
<Parameters>0 1 0.5 0.714286 0.591837 0.530612 0.591837 0.55102 0.387755 0.489796 0.612245 0.673469 0.734694</Parameters>
</Effect>
<Effect id="I01_VolumeAndPan">
<Parameters>0.76 0.5</Parameters>
<Automations>
<Automation>
<Type>DSPParam_00</Type>
<Linear>false</Linear>
<Bar>0</Bar>
<Position>0</Position>
<Visible>true</Visible>
<Value>0.76</Value>
</Automation>
<Automation>
<Type>DSPParam_01</Type>
<Linear>false</Linear>
<Bar>0</Bar>
<Position>0</Position>
<Visible>true</Visible>
<Value>0.5</Value>
</Automation>
</Automations>
</Effect>
</Master>
</RSE>"""

TRACK_STEEL_RSE_XML = """<InstrumentSet>
<Name>Steel Guitar</Name>
<Type>steelGuitar</Type>
<LineCount>5</LineCount>
<Elements>
<Element>
<Name>Pitched</Name>
<Type>pitched</Type>
<SoundbankName />
<Articulations>
<Articulation>
<Name />
<StaffLine>0</StaffLine>
<Noteheads>noteheadBlack noteheadHalf noteheadWhole</Noteheads>
<TechniquePlacement>outside</TechniquePlacement>
<TechniqueSymbol />
<InputMidiNumbers />
<OutputRSESound />
<OutputMidiNumber>0</OutputMidiNumber>
</Articulation>
</Articulations>
</Element>
</Elements>
</InstrumentSet>
<Transpose>
<Chromatic>0</Chromatic>
<Octave>-1</Octave>
</Transpose>
<RSE>
<ChannelStrip version="E56">
<Parameters>0.5 0.5 0.5 0.5 0.5 0.5 0.5 0.5 0.5 0 0.5 0.5 0.76 0.5 0.5 0.5</Parameters>
<Automations>
<Automation>
<Type>DSPParam_11</Type>
<Linear>false</Linear>
<Bar>0</Bar>
<Position>0</Position>
<Visible>true</Visible>
<Value>0.5</Value>
</Automation>
<Automation>
<Type>DSPParam_12</Type>
<Linear>false</Linear>
<Bar>0</Bar>
<Position>0</Position>
<Visible>true</Visible>
<Value>0.76</Value>
</Automation>
</Automations>
</ChannelStrip>
</RSE>
<ForcedSound>-1</ForcedSound>
<Sounds>
<Sound>
<Name>Fingers</Name>
<Label>Fingers</Label>
<Path>Stringed/Acoustic Guitars/Steel Guitar</Path>
<Role>Factory</Role>
<MIDI>
<LSB>0</LSB>
<MSB>0</MSB>
<Program>25</Program>
</MIDI>
<RSE>
<SoundbankPatch>D-Steel</SoundbankPatch>
<ElementsSettings>
</ElementsSettings>
<Pickups>
<OverloudPosition>0</OverloudPosition>
<Volumes>1 1</Volumes>
<Tones>1 1</Tones>
</Pickups>
<EffectChain>
<Effect id="E30_EqGEq">
<Parameters>0.371429 0.628571 0.49 0.742857 0.371429 0.82 0.9 0.4</Parameters>
</Effect>
<Effect id="M07_DynamicClassicDynamic">
<Parameters>0.41 0.5 0.83</Parameters>
</Effect>
<Effect id="M04_StudioReverbRoomAmbience">
<Parameters>0.82 0.58 0.28 0.5 0.09</Parameters>
</Effect>
<Effect id="E30_EqGEq">
<Parameters>0.5 0.5 0.5 0.5 0.5 0.5 0.5 0.8</Parameters>
</Effect>
<Effect id="M05_StudioReverbPlatePercussive">
<Bypass />
<Parameters>1 0.6 0.3 0.8 0.2</Parameters>
</Effect>
</EffectChain>
</RSE>
</Sound>
</Sounds>
<MidiConnection>
<Port>0</Port>
<PrimaryChannel>0</PrimaryChannel>
<SecondaryChannel>1</SecondaryChannel>
<ForeOneChannelPerString>false</ForeOneChannelPerString>
</MidiConnection>
<PlaybackState>Default</PlaybackState>
<AudioEngineState>RSE</AudioEngineState>
<Lyrics dispatched="true">
<Line><Text /><Offset>0</Offset></Line>
<Line><Text /><Offset>0</Offset></Line>
<Line><Text /><Offset>0</Offset></Line>
<Line><Text /><Offset>0</Offset></Line>
<Line><Text /><Offset>0</Offset></Line>
</Lyrics>"""

SLIDE_FLAG_BITS: dict[str, int] = {
    "shift": 1,
    "legato": 2,
    "out_down": 4,
    "out-down": 4,
    "out_up": 8,
    "out-up": 8,
    "into_from_below": 16,
    "into-from-below": 16,
    "into_from_above": 32,
    "into-from-above": 32,
}

# GP8 Accent bitmask (verified via GPCore.dll AccentFlag + live GP8 verification)
ACCENT_FLAG_BITS: dict[str, int] = {
    "staccato": 1,
    "heavy_accent": 4,
    "heavy-accent": 4,
    "marcato": 4,
    "accent": 8,
    "tenuto": 16,
}

HARMONIC_TYPE_MAP: dict[str, str] = {
    "natural": "Natural",
    "artificial": "Artificial",
    "tap": "Tap",
    "pinch": "Pinch",
    "semi": "Semi",
    "feedback": "Feedback",
}

GRACE_MAP: dict[str, str] = {
    "before-beat": "BeforeBeat",
    "before_beat": "BeforeBeat",
    "BeforeBeat": "BeforeBeat",
    "on-beat": "OnBeat",
    "on_beat": "OnBeat",
    "OnBeat": "OnBeat",
}

HAIRPIN_MAP: dict[str, str] = {
    "crescendo": "Crescendo",
    "cresc": "Crescendo",
    "decrescendo": "Decrescendo",
    "dim": "Decrescendo",
    "diminuendo": "Decrescendo",
}

STEM_MAP: dict[str, str] = {
    "up": "Upward",
    "Upward": "Upward",
    "down": "Downward",
    "Downward": "Downward",
    "auto": "Undefined",
    "Undefined": "Undefined",
}

LEFT_FINGER_MAP: dict[str, str] = {
    "0": "Open",
    "Open": "Open",
    "T": "T",
    "Thumb": "T",
    "1": "1",
    "2": "2",
    "3": "3",
    "4": "4",
}

RIGHT_FINGER_MAP: dict[str, str] = {
    "p": "P",
    "P": "P",
    "T": "P",
    "i": "I",
    "I": "I",
    "m": "M",
    "M": "M",
    "a": "A",
    "A": "A",
    "c": "C",
    "C": "C",
}


def _cdata(text: str) -> str:
    safe = text.replace("]]>", "]]]]><![CDATA[>")
    return f"<![CDATA[{safe}]]>"


def _tag_cdata(tag: str, text: str) -> str:
    return f"<{tag}>{_cdata(text)}</{tag}>"


def _compute_systems_layout(bar_count: int, bars_per_line: int = 4) -> str:
    if bar_count <= 0:
        return "1"
    chunks: list[int] = []
    rem = bar_count
    while rem > 0:
        n = min(bars_per_line, rem)
        chunks.append(n)
        rem -= n
    return " ".join(str(c) for c in chunks)


def _resolve_systems_layout(
    bar_count: int,
    bars_per_line: int = 4,
    explicit_layout: list[int] | None = None,
) -> str:
    if explicit_layout is not None:
        if not isinstance(explicit_layout, list) or not explicit_layout:
            raise ValueError("layout.systems_layout must be a non-empty list of positive integers")
        parsed: list[int] = []
        for idx, val in enumerate(explicit_layout):
            if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
                raise ValueError(
                    f"layout.systems_layout[{idx}] must be a positive integer, got {val!r}"
                )
            parsed.append(val)
        total = sum(parsed)
        if total != bar_count:
            raise ValueError(
                f"layout.systems_layout sum ({total}) does not match bar count ({bar_count})"
            )
        return " ".join(str(c) for c in parsed)
    return _compute_systems_layout(bar_count, bars_per_line)


def _format_tempo_value(tempo_spec: Any) -> tuple[str, str | None]:
    """Return ('<bpm> <unit_id>', optional_text_label)."""
    if isinstance(tempo_spec, dict):
        bpm = tempo_spec.get("bpm", 120)
        unit_str = str(tempo_spec.get("unit", "quarter")).lower()
        unit_id = TEMPO_UNIT_MAP.get(unit_str, 2)
        text = tempo_spec.get("text")
        bpm_str = str(int(bpm)) if float(bpm).is_integer() else str(bpm)
        return f"{bpm_str} {unit_id}", text
    bpm_str = str(int(tempo_spec)) if float(tempo_spec).is_integer() else str(tempo_spec)
    return f"{bpm_str} 2", None


def _build_masterbar_xproperties(num: int, den: int) -> str:
    unit, groups = default_beaming_groups(num, den)
    lines = ["<XProperties>"]
    lines.append(f'<XProperty id="1124139010"><Int>{unit}</Int></XProperty>')
    for idx in range(24):
        val = groups[idx] if idx < len(groups) else 0
        lines.append(f'<XProperty id="{1124139264 + idx}"><Int>{val}</Int></XProperty>')
    lines.append("</XProperties>")
    return "\n".join(lines)


def _build_diagram_collection_xml(
    chords_registry: list[dict[str, Any]],
    num_strings: int = 6,
) -> str:
    if not chords_registry:
        return '<Property name="DiagramCollection">\n<Items />\n</Property>'
    lines = ['<Property name="DiagramCollection">', "<Items>"]
    for entry in chords_registry:
        cid = entry["id"]
        name = escape(entry["name"], {'"': "&quot;"})
        frets = entry.get("frets")  # optional list of ints/None per guitar string 6..1 or dict
        base_fret = int(entry.get("base_fret", 0))
        show_diagram = "true" if frets else "false"
        lines.append(f'<Item id="{cid}" name="{name}">')
        lines.append(f'<Diagram stringCount="{num_strings}" fretCount="5" baseFret="{base_fret}">')
        if isinstance(frets, list):
            # Expect list ordered low->high (string 6..1) matching GPIF 0..5, or -1/None for muted
            for s_idx, f_val in enumerate(frets):
                if f_val is not None and f_val >= 0:
                    lines.append(f'<Fret string="{s_idx}" fret="{int(f_val)}" />')
        elif isinstance(frets, dict):
            # Dict mapping guitar string "1".."6" -> fret
            for k, f_val in frets.items():
                if f_val is not None and f_val >= 0:
                    gpif_s = guitar_string_to_gpif(int(k), num_strings)
                    lines.append(f'<Fret string="{gpif_s}" fret="{int(f_val)}" />')
        lines.append(f'<Property name="ShowName" type="bool" value="true" />')
        lines.append(f'<Property name="ShowDiagram" type="bool" value="{show_diagram}" />')
        lines.append('<Property name="ShowFingering" type="bool" value="false" />')
        lines.append("</Diagram>")
        lines.append("</Item>")
    lines.append("</Items>")
    lines.append("</Property>")
    return "\n".join(lines)


def compile_gpif(score: dict[str, Any], validate: bool = True) -> str:
    """Compile a JSON score dictionary into a Guitar Pro 8 Content/score.gpif XML string."""
    if validate:
        report = validate_score(score)
        if not report.ok:
            raise ValidationError(report)

    meta = score.get("meta", {})
    track = score.get("track", {})
    bars_input: list[dict[str, Any]] = score["bars"]
    bar_count = len(bars_input)

    # Track tuning & capo
    tuning_pitches, default_tuning_label = resolve_tuning(track.get("tuning", "standard"))
    num_strings = len(tuning_pitches)
    tuning_label = str(track.get("tuning_label", default_tuning_label or ""))
    show_tuning_label = bool(
        track.get("show_tuning_label", bool(tuning_label and tuning_label.lower() != "standard"))
    )
    capo = int(track.get("capo", 0))
    capo_impacts_notation = bool(track.get("capo_impacts_notation", True))
    # Verified live in Guitar Pro 8 & alphaTab:
    # GPIF <Transpose> encodes (Concert - Written), so standard guitar is Octave=-1, Chromatic=0.
    # For capo-relative written notation (capo_impacts_notation=False), the guitar sounds +capo
    # semitones above its written octave-transposing pitch: Concert = Written - 12 + capo,
    # hence Octave = -1 + (capo // 12), Chromatic = +(capo % 12).
    if capo_impacts_notation or capo == 0:
        transpose_octave = -1
        transpose_chromatic = 0
    else:
        transpose_octave = -1 + (capo // 12)
        transpose_chromatic = capo % 12
    fret_count = int(track.get("fret_count", 24))
    track_name = str(track.get("name", "Acoustic Guitar (Steel)"))
    short_name = str(track.get("short_name", "s.guit."))
    layout_cfg = score.get("layout", {}) or {}
    bars_per_line = int(layout_cfg.get("bars_per_line", 4))
    explicit_systems_layout = layout_cfg.get("systems_layout")
    hide_page_footer = bool(layout_cfg.get("hide_page_footer", False))

    # Pre-register any explicit chord definitions in score.chords
    chords_registry: list[dict[str, Any]] = []
    chord_name_to_id: dict[str, int] = {}

    def register_chord(chord_spec: str | dict[str, Any]) -> int:
        if isinstance(chord_spec, str):
            name = chord_spec.strip()
            if name in chord_name_to_id:
                return chord_name_to_id[name]
            cid = len(chords_registry)
            chord_name_to_id[name] = cid
            chords_registry.append({"id": cid, "name": name})
            return cid
        name = str(chord_spec["name"]).strip()
        if name in chord_name_to_id:
            return chord_name_to_id[name]
        cid = len(chords_registry)
        chord_name_to_id[name] = cid
        entry = {"id": cid, "name": name}
        if "frets" in chord_spec:
            entry["frets"] = chord_spec["frets"]
        if "base_fret" in chord_spec:
            entry["base_fret"] = chord_spec["base_fret"]
        chords_registry.append(entry)
        return cid

    for cdef in score.get("chords", []):
        register_chord(cdef)

    # Rhythm deduplication pool
    rhythm_map: dict[tuple[str, int, tuple[int, int] | None], int] = {}
    rhythms_xml: list[str] = []

    def get_rhythm_id(duration: str, dots: int, tuplet: Any) -> int:
        nv = normalize_note_value(duration)
        tup = parse_tuplet(tuplet)
        key = (nv, int(dots), tup)
        if key in rhythm_map:
            return rhythm_map[key]
        rid = len(rhythms_xml)
        rhythm_map[key] = rid
        r_lines = [f'<Rhythm id="{rid}">', f"<NoteValue>{nv}</NoteValue>"]
        if dots > 0:
            r_lines.append(f'<AugmentationDot count="{int(dots)}" />')
        if tup is not None:
            r_lines.append(f'<PrimaryTuplet num="{tup[0]}" den="{tup[1]}" />')
        r_lines.append("</Rhythm>")
        rhythms_xml.append("\n".join(r_lines))
        return rid

    # MasterTrack tempo automations
    automations_xml: list[str] = []
    init_tempo_val, init_tempo_text = _format_tempo_value(score.get("tempo", 120))
    automations_xml.append(
        "<Automation>\n"
        "<Type>Tempo</Type>\n"
        "<Linear>false</Linear>\n"
        "<Bar>0</Bar>\n"
        "<Position>0</Position>\n"
        "<Visible>true</Visible>\n"
        f"<Value>{init_tempo_val}</Value>\n"
        "</Automation>"
    )

    has_anacrusis = bool(bars_input[0].get("anacrusis", False))

    # Build MasterBars, Bars, Voices, Beats, Notes
    masterbars_xml: list[str] = []
    bars_xml: list[str] = []
    voices_xml: list[str] = []
    beats_xml: list[str] = []
    notes_xml: list[str] = []

    cur_ts = str(score.get("time_signature", "4/4"))
    cur_key = score.get("key", {"accidentals": 0, "mode": "Major"})
    cur_acc = int(cur_key.get("accidentals", 0))
    cur_mode = str(cur_key.get("mode", "Major"))
    bar_start_dynamic = str(score.get("default_dynamic", "MF")).upper()
    voice_dynamics: dict[int, str] = {}
    voice_diverged: set[int] = set()
    cur_triplet_feel = (
        normalize_triplet_feel(score["triplet_feel"])
        if score.get("triplet_feel") is not None
        else "None"
    )
    ever_had_triplet_feel = cur_triplet_feel != "None"

    # Pre-scan beats per voice across all bars so we can auto-mark HopoDestination
    # if user only set hopo="origin"/"hammer"/"pull" on the source note.
    # Structure: (bar_idx, voice_idx, beat_idx, string) -> True
    auto_hopo_dest: set[tuple[int, int, int, int]] = set()
    voice_beat_coords: dict[int, list[tuple[int, int, dict[str, Any]]]] = {}
    for b_idx, bar in enumerate(bars_input):
        vmap = extract_voices(bar)
        for v_idx, blist in vmap.items():
            if not blist:
                continue
            coords = voice_beat_coords.setdefault(v_idx, [])
            for bt_idx, beat in enumerate(blist):
                coords.append((b_idx, bt_idx, beat))

    for v_idx, coords in voice_beat_coords.items():
        for i, (b_idx, bt_idx, beat) in enumerate(coords):
            if i + 1 >= len(coords):
                continue
            nxt_b, nxt_bt, _ = coords[i + 1]
            for note in beat.get("notes", []):
                h = str(note.get("hopo", "")).lower() if note.get("hopo") else ""
                if h in ("origin", "both", "hammer", "pull"):
                    auto_hopo_dest.add((nxt_b, v_idx, nxt_bt, int(note["string"])))

    for bar_idx, bar in enumerate(bars_input):
        if bar.get("time_signature"):
            cur_ts = str(bar["time_signature"])
        ts_num, ts_den, _ = parse_time_signature(cur_ts)

        if bar.get("key"):
            cur_acc = int(bar["key"].get("accidentals", cur_acc))
            cur_mode = str(bar["key"].get("mode", cur_mode))
        if bar.get("triplet_feel") is not None:
            cur_triplet_feel = normalize_triplet_feel(bar["triplet_feel"])
            if cur_triplet_feel != "None":
                ever_had_triplet_feel = True
        # In GPIF, <MasterBar><Key><AccidentalCount> is the CONCERT (sounding) key signature.
        # When capo_impacts_notation is False, JSON key.accidentals specifies the printed
        # (capo-relative written) key signature, so we transpose it up by +capo semitones to
        # the concert key; GP8 & alphaTab then apply <Transpose> (-capo) to display cur_acc!
        concert_acc = (
            cur_acc
            if (capo_impacts_notation or capo == 0)
            else transpose_key_signature(cur_acc, capo)
        )
        prefer_flats = cur_acc < 0
        concert_prefer_flats = concert_acc < 0
        transpose_as = "Flats" if prefer_flats else "Sharps"

        # Mid-song tempo change
        bar_tempo_text: str | None = None
        if bar.get("tempo") is not None:
            t_val, bar_tempo_text = _format_tempo_value(bar["tempo"])
            if bar_idx == 0:
                # Override initial tempo automation
                automations_xml[0] = (
                    "<Automation>\n"
                    "<Type>Tempo</Type>\n"
                    "<Linear>false</Linear>\n"
                    "<Bar>0</Bar>\n"
                    "<Position>0</Position>\n"
                    "<Visible>true</Visible>\n"
                    f"<Value>{t_val}</Value>\n"
                    "</Automation>"
                )
            else:
                automations_xml.append(
                    "<Automation>\n"
                    "<Type>Tempo</Type>\n"
                    "<Linear>false</Linear>\n"
                    f"<Bar>{bar_idx}</Bar>\n"
                    "<Position>0</Position>\n"
                    "<Visible>true</Visible>\n"
                    f"<Value>{t_val}</Value>\n"
                    "</Automation>"
                )
        elif bar_idx == 0 and init_tempo_text:
            bar_tempo_text = init_tempo_text

        # MasterBar XML
        mb_lines = [
            "<MasterBar>",
            "<Key>",
            f"<AccidentalCount>{concert_acc}</AccidentalCount>",
            f"<Mode>{cur_mode}</Mode>",
            f"<TransposeAs>{transpose_as}</TransposeAs>",
            "</Key>",
            f"<Time>{ts_num}/{ts_den}</Time>",
        ]

        if cur_triplet_feel != "None":
            mb_lines.append(f"<TripletFeel>{cur_triplet_feel}</TripletFeel>")
        elif ever_had_triplet_feel:
            mb_lines.append("<TripletFeel>NoTripletFeel</TripletFeel>")

        rep_start = bool(bar.get("repeat_start", False))
        rep_end = bool(bar.get("repeat_end", False))
        if rep_start or rep_end:
            rep_count = int(bar.get("repeat_count", 2 if rep_end else 1))
            mb_lines.append(
                f'<Repeat start="{str(rep_start).lower()}" end="{str(rep_end).lower()}" count="{rep_count}" />'
            )

        if bar.get("alternate_endings") is not None:
            ae = bar["alternate_endings"]
            ae_list = [ae] if isinstance(ae, int) else list(ae)
            mb_lines.append(f"<AlternateEndings>{' '.join(str(int(x)) for x in ae_list)}</AlternateEndings>")

        if bar.get("section"):
            sec = bar["section"]
            if isinstance(sec, str):
                letter, text = sec, ""
            else:
                letter = str(sec.get("letter", ""))
                text = str(sec.get("text", ""))
            mb_lines.append(
                f"<Section><Letter>{_cdata(letter)}</Letter><Text>{_cdata(text)}</Text></Section>"
            )

        if bar.get("double_bar"):
            mb_lines.append("<DoubleBar />")

        if bar.get("free_time"):
            mb_lines.append("<FreeTime />")

        dirs = bar.get("directions")
        if dirs:
            d_lines = ["<Directions>"]
            targets = dirs.get("target") or dirs.get("targets")
            if targets:
                for t in ([targets] if isinstance(targets, str) else list(targets)):
                    d_lines.append(f"<Target>{t}</Target>")
            jumps = dirs.get("jump") or dirs.get("jumps")
            if jumps:
                for j in ([jumps] if isinstance(jumps, str) else list(jumps)):
                    d_lines.append(f"<Jump>{j}</Jump>")
            d_lines.append("</Directions>")
            mb_lines.append("\n".join(d_lines))

        if bar.get("fermatas"):
            f_lines = ["<Fermatas>"]
            for fm in bar["fermatas"]:
                ftype = str(fm.get("type", "Medium")).capitalize()
                offset = str(fm.get("offset", "0/1"))
                length = float(fm.get("length", 0.5))
                f_lines.append(
                    f"<Fermata><Type>{ftype}</Type><Offset>{offset}</Offset><Length>{length}</Length></Fermata>"
                )
            f_lines.append("</Fermatas>")
            mb_lines.append("\n".join(f_lines))

        mb_lines.append(f"<Bars>{bar_idx}</Bars>")
        mb_lines.append(_build_masterbar_xproperties(ts_num, ts_den))
        mb_lines.append("</MasterBar>")
        masterbars_xml.append("\n".join(mb_lines))

        # Voices for this bar
        voices_map = extract_voices(bar)
        active_voice_indices = [vi for vi, blist in voices_map.items() if blist]
        is_multivoice_bar = len(active_voice_indices) > 1
        bar_voice_ids: list[int] = [-1, -1, -1, -1]

        # Determine bar-entry dynamic without allowing mid-bar changes in voice 0
        # to leak backwards onto voice 1+ beat 1.
        v0_beats = voices_map.get(0) or []
        v0_beat0_dyn = (
            str(v0_beats[0]["dynamic"]).upper()
            if v0_beats and v0_beats[0].get("dynamic") is not None
            else None
        )
        bar_entry_dynamic = v0_beat0_dyn if v0_beat0_dyn is not None else bar_start_dynamic
        bar_end_dynamics: dict[int, str] = {}

        for voice_idx in range(4):
            blist = voices_map.get(voice_idx)
            if not blist:
                continue
            vid = len(voices_xml)
            bar_voice_ids[voice_idx] = vid
            beat_ids_in_voice: list[int] = []

            if voice_idx == 0:
                voice_cur_dyn = bar_start_dynamic
            elif (
                voice_idx in voice_diverged
                and v0_beat0_dyn is None
                and voice_idx in voice_dynamics
            ):
                voice_cur_dyn = voice_dynamics[voice_idx]
            else:
                voice_cur_dyn = bar_entry_dynamic

            for beat_idx, beat in enumerate(blist):
                bid = len(beats_xml)
                beat_ids_in_voice.append(bid)

                rid = get_rhythm_id(
                    beat["duration"],
                    int(beat.get("dots", 0)),
                    beat.get("tuplet"),
                )

                if "dynamic" in beat and beat["dynamic"] is not None:
                    dyn = str(beat["dynamic"]).upper()
                    voice_cur_dyn = dyn
                else:
                    dyn = voice_cur_dyn

                # Default stem orientation: multi-voice bar uses Upward for voice 0, Downward for voice 1+
                explicit_stem = beat.get("stem")
                if explicit_stem is not None:
                    stem_dir = STEM_MAP[str(explicit_stem)]
                elif is_multivoice_bar:
                    stem_dir = "Upward" if voice_idx == 0 else "Downward"
                else:
                    stem_dir = "Undefined"

                beat_let_ring = bool(beat.get("let_ring", False))
                beat_palm_mute = bool(beat.get("palm_mute", False))

                # Build Notes for this beat
                note_ids_in_beat: list[int] = []
                for note in beat.get("notes", []):
                    nid = len(notes_xml)
                    note_ids_in_beat.append(nid)

                    g_str = int(note["string"])
                    fret = int(note["fret"])
                    gpif_s = guitar_string_to_gpif(g_str, num_strings)
                    open_midi = tuning_pitches[gpif_s]

                    # Harmonic & pitch_override handling
                    # CRITICAL GP8 CAPO & HARMONIC CONVENTIONS (verified live in GP8 v8.0.0 PDF + MIDI):
                    # - ConcertPitch & Midi = true sounding base pitch (includes +capo)
                    # - TransposedPitch = capo-relative written base pitch (WITHOUT +capo, +1 oct for guitar)
                    # - GP8 computes harmonic overtone pitch ON TOP OF the base pitch stored in
                    #   <Midi>/<ConcertPitch>/<TransposedPitch>:
                    #   * Natural harmonic: GP8 draws TransposedPitch + (HarmonicOffset(HFret) - Fret),
                    #     prints <HarmonicFret> on TAB, and plays (open + capo) + HarmonicOffset(HFret).
                    #     Emitting <Fret>0</Fret> with open-string base pitch avoids BOTH double-offsetting
                    #     (+12 at <7>, +19 at <5>, +28 at <3.2>) AND GP8's sharp-biased (TransposedPitch - Fret)
                    #     respelling (which otherwise turned Bb3 <7> into E#6 instead of F6).
                    #   * Artificial/Tap/Pinch/Semi/Feedback: keep actual fretted <Fret> and emit the
                    #     base fretted pitch so GP8 draws the lower fretted notehead at TransposedPitch
                    #     and the upper diamond at TransposedPitch + HarmonicOffset(HFret).
                    gpif_fret = fret
                    harm_raw = note.get("harmonic")
                    harm_type_gpif: str | None = None
                    harm_fret_val: float | None = None
                    if harm_raw is not None:
                        if isinstance(harm_raw, str):
                            ht_low = harm_raw.strip().lower()
                            harm_type_gpif = HARMONIC_TYPE_MAP[ht_low]
                            harm_fret_val = normalize_harmonic_fret(float(fret if ht_low == "natural" else 12))
                        else:
                            ht_low = str(harm_raw.get("type", "natural")).strip().lower()
                            harm_type_gpif = HARMONIC_TYPE_MAP[ht_low]
                            default_hf = fret if ht_low == "natural" else 12
                            harm_fret_val = normalize_harmonic_fret(float(harm_raw.get("fret", default_hf)))
                        if ht_low == "natural":
                            gpif_fret = 0
                            midi = open_midi + capo
                            written_midi = midi if capo_impacts_notation else open_midi
                        else:
                            midi = open_midi + capo + fret
                            written_midi = midi if capo_impacts_notation else (open_midi + fret)
                    else:
                        midi = open_midi + capo + fret
                        written_midi = midi if capo_impacts_notation else (open_midi + fret)

                    # Optional pitch_override: written treble-staff pitch (e.g. 'C6' = 2 ledger lines
                    # above treble staff, MIDI 84 -> guitar-octave written MIDI 72; sounding MIDI 72 + capo).
                    # Preserves <Fret> and <String> verbatim on TAB while decoupling staff/sounding pitch.
                    override_raw = note.get("pitch_override")
                    override_acc_pref: str | None = None
                    if override_raw is not None:
                        staff_midi = parse_pitch_to_midi(override_raw)
                        written_midi = staff_midi - 12
                        midi = written_midi if capo_impacts_notation else (written_midi + capo)
                        if isinstance(override_raw, str):
                            if "b" in override_raw[1:]:
                                override_acc_pref = "flat"
                            elif "#" in override_raw[1:]:
                                override_acc_pref = "sharp"

                    # Allow explicit accidental preference override per note
                    note_acc_pref = note.get("accidental_style") or override_acc_pref
                    use_flats_written = (
                        True
                        if note_acc_pref == "flat"
                        else (False if note_acc_pref == "sharp" else prefer_flats)
                    )
                    use_flats_concert = (
                        True
                        if note_acc_pref == "flat"
                        else (False if note_acc_pref == "sharp" else concert_prefer_flats)
                    )
                    c_step, c_acc, c_oct = midi_to_gpif_pitch(
                        midi, prefer_flats=use_flats_concert, octave_shift=0
                    )
                    t_step, t_acc, t_oct = midi_to_gpif_pitch(
                        written_midi, prefer_flats=use_flats_written, octave_shift=1
                    )

                    n_lines = [f'<Note id="{nid}">']

                    # Direct child tags of <Note> (matching GPIFWriter order)
                    if bool(note.get("let_ring", False)) or beat_let_ring:
                        n_lines.append("<LetRing />")

                    vib = note.get("vibrato")
                    if vib:
                        vib_val = "Wide" if str(vib).lower() == "wide" else "Slight"
                        n_lines.append(f"<Vibrato>{vib_val}</Vibrato>")

                    accent_mask = 0
                    if note.get("staccato"):
                        accent_mask |= ACCENT_FLAG_BITS["staccato"]
                    if note.get("heavy_accent"):
                        accent_mask |= ACCENT_FLAG_BITS["heavy_accent"]
                    if note.get("accent"):
                        accent_mask |= ACCENT_FLAG_BITS["accent"]
                    if note.get("tenuto"):
                        accent_mask |= ACCENT_FLAG_BITS["tenuto"]
                    for ac in note.get("accents", []) or []:
                        accent_mask |= ACCENT_FLAG_BITS[str(ac).lower()]
                    if accent_mask:
                        n_lines.append(f"<Accent>{accent_mask}</Accent>")

                    if note.get("ghost"):
                        n_lines.append("<AntiAccent>Normal</AntiAccent>")

                    t_origin = bool(note.get("tie_start", False))
                    t_dest = bool(note.get("tie_end", False))
                    if t_origin or t_dest:
                        n_lines.append(
                            f'<Tie origin="{str(t_origin).lower()}" destination="{str(t_dest).lower()}" />'
                        )

                    if note.get("left_finger") is not None:
                        lf = LEFT_FINGER_MAP[str(note["left_finger"])]
                        n_lines.append(f"<LeftFingering>{lf}</LeftFingering>")

                    if note.get("right_finger") is not None:
                        rf = RIGHT_FINGER_MAP[str(note["right_finger"])]
                        n_lines.append(f"<RightFingering>{rf}</RightFingering>")

                    n_lines.append("<InstrumentArticulation>0</InstrumentArticulation>")

                    # <Properties> inside <Note>
                    n_lines.append("<Properties>")
                    c_acc_xml = f"<Accidental>{c_acc}</Accidental>" if c_acc else "<Accidental />"
                    t_acc_xml = f"<Accidental>{t_acc}</Accidental>" if t_acc else "<Accidental />"
                    n_lines.append(
                        f'<Property name="ConcertPitch"><Pitch><Step>{c_step}</Step>{c_acc_xml}'
                        f"<Octave>{c_oct}</Octave></Pitch></Property>"
                    )
                    n_lines.append(f'<Property name="Fret"><Fret>{gpif_fret}</Fret></Property>')
                    n_lines.append(f'<Property name="Midi"><Number>{midi}</Number></Property>')
                    n_lines.append(f'<Property name="String"><String>{gpif_s}</String></Property>')
                    n_lines.append(
                        f'<Property name="TransposedPitch"><Pitch><Step>{t_step}</Step>{t_acc_xml}'
                        f"<Octave>{t_oct}</Octave></Pitch></Property>"
                    )

                    if note.get("dead") or note.get("muted"):
                        n_lines.append('<Property name="Muted"><Enable /></Property>')
                    if note.get("palm_mute") or beat_palm_mute:
                        n_lines.append('<Property name="PalmMuted"><Enable /></Property>')
                    if note.get("tapped"):
                        n_lines.append('<Property name="Tapped"><Enable /></Property>')
                    if note.get("left_hand_tapped"):
                        n_lines.append('<Property name="LeftHandTapped"><Enable /></Property>')

                    hopo = str(note.get("hopo", "")).lower() if note.get("hopo") else ""
                    if hopo in ("origin", "both", "hammer", "pull"):
                        n_lines.append('<Property name="HopoOrigin"><Enable /></Property>')
                    if hopo in ("destination", "both") or (bar_idx, voice_idx, beat_idx, g_str) in auto_hopo_dest:
                        n_lines.append('<Property name="HopoDestination"><Enable /></Property>')

                    if note.get("slide"):
                        s_mask = 0
                        for sl in _normalize_slides(note["slide"]):
                            s_mask |= SLIDE_FLAG_BITS[sl.lower()]
                        if s_mask:
                            n_lines.append(f'<Property name="Slide"><Flags>{s_mask}</Flags></Property>')

                    if harm_type_gpif is not None:
                        n_lines.append('<Property name="Harmonic"><Enable /></Property>')
                        n_lines.append(
                            f'<Property name="HarmonicType"><HType>{harm_type_gpif}</HType></Property>'
                        )
                        hf_str = (
                            str(int(harm_fret_val))
                            if harm_fret_val is not None and float(harm_fret_val).is_integer()
                            else str(harm_fret_val)
                        )
                        n_lines.append(
                            f'<Property name="HarmonicFret"><HFret>{hf_str}</HFret></Property>'
                        )

                    if note.get("bend"):
                        b = note["bend"]
                        # GP8 bend units: 100 = full tone (2 semitones), 50 = half tone (1 semitone)
                        dest_val = float(b.get("destination_value", float(b.get("semitones", 2)) * 50.0))
                        orig_val = float(b.get("origin_value", 0.0))
                        mid_val = float(b.get("middle_value", dest_val / 2.0))
                        orig_off = float(b.get("origin_offset", 0.0))
                        mid_off1 = float(b.get("middle_offset1", 50.0))
                        mid_off2 = float(b.get("middle_offset2", 50.0))
                        dest_off = float(b.get("destination_offset", 100.0))
                        n_lines.append('<Property name="Bended"><Enable /></Property>')
                        n_lines.append(f'<Property name="BendOriginOffset"><Float>{orig_off:g}</Float></Property>')
                        n_lines.append(f'<Property name="BendOriginValue"><Float>{orig_val:g}</Float></Property>')
                        n_lines.append(f'<Property name="BendMiddleOffset1"><Float>{mid_off1:g}</Float></Property>')
                        n_lines.append(f'<Property name="BendMiddleOffset2"><Float>{mid_off2:g}</Float></Property>')
                        n_lines.append(f'<Property name="BendMiddleValue"><Float>{mid_val:g}</Float></Property>')
                        n_lines.append(
                            f'<Property name="BendDestinationOffset"><Float>{dest_off:g}</Float></Property>'
                        )
                        n_lines.append(
                            f'<Property name="BendDestinationValue"><Float>{dest_val:g}</Float></Property>'
                        )

                    n_lines.append("</Properties>")
                    n_lines.append("</Note>")
                    notes_xml.append("\n".join(n_lines))

                # Build <Beat>
                bt_lines = [f'<Beat id="{bid}">']
                if beat.get("grace"):
                    bt_lines.append(f"<GraceNotes>{GRACE_MAP[str(beat['grace'])]}</GraceNotes>")
                bt_lines.append(f"<Dynamic>{dyn}</Dynamic>")
                bt_lines.append(f'<Rhythm ref="{rid}" />')
                bt_lines.append(
                    f"<TransposedPitchStemOrientation>{stem_dir}</TransposedPitchStemOrientation>"
                )
                if explicit_stem is not None and stem_dir != "Undefined":
                    bt_lines.append(
                        f"<UserTransposedPitchStemOrientation>{stem_dir}</UserTransposedPitchStemOrientation>"
                    )
                bt_lines.append("<ConcertPitchStemOrientation>Undefined</ConcertPitchStemOrientation>")

                if beat.get("ottava"):
                    bt_lines.append(f"<Ottavia>{beat['ottava']}</Ottavia>")

                if beat.get("arpeggio"):
                    arp = "Up" if str(beat["arpeggio"]).lower() == "up" else "Down"
                    bt_lines.append(f"<Arpeggio>{arp}</Arpeggio>")

                if beat.get("hairpin"):
                    hp = HAIRPIN_MAP[str(beat["hairpin"]).lower()]
                    bt_lines.append(f"<Hairpin>{hp}</Hairpin>")

                # Combine textual tempo annotation on beat 0 of voice 0 with beat text if both exist
                text_parts: list[str] = []
                if bar_tempo_text and voice_idx == 0 and beat_idx == 0:
                    text_parts.append(bar_tempo_text)
                if beat.get("text"):
                    text_parts.append(str(beat["text"]))
                if text_parts:
                    bt_lines.append(_tag_cdata("FreeText", " ".join(text_parts)))

                if beat.get("chord"):
                    cid = register_chord(beat["chord"])
                    bt_lines.append(_tag_cdata("Chord", str(cid)))

                if note_ids_in_beat:
                    bt_lines.append(f"<Notes>{' '.join(str(x) for x in note_ids_in_beat)}</Notes>")

                # Beat <Properties>
                bt_lines.append("<Properties>")
                if beat.get("brush"):
                    bdir = "Up" if str(beat["brush"]).lower() == "up" else "Down"
                    bt_lines.append(f'<Property name="Brush"><Direction>{bdir}</Direction></Property>')
                if beat.get("pick_stroke"):
                    pdir = "Up" if str(beat["pick_stroke"]).lower() == "up" else "Down"
                    bt_lines.append(f'<Property name="PickStroke"><Direction>{pdir}</Direction></Property>')
                bt_lines.append('<Property name="PrimaryPickupVolume"><Float>0.500000</Float></Property>')
                bt_lines.append('<Property name="PrimaryPickupTone"><Float>0.500000</Float></Property>')
                bt_lines.append("</Properties>")

                if beat.get("arpeggio"):
                    bt_lines.append(
                        "<XProperties>\n"
                        '<XProperty id="687931393"><Int>30</Int></XProperty>\n'
                        '<XProperty id="687931394"><Float>1</Float></XProperty>\n'
                        "</XProperties>"
                    )

                bt_lines.append("</Beat>")
                beats_xml.append("\n".join(bt_lines))

            voices_xml.append(
                f'<Voice id="{vid}">\n'
                f"<Beats>{' '.join(str(b) for b in beat_ids_in_voice)}</Beats>\n"
                "</Voice>"
            )
            bar_end_dynamics[voice_idx] = voice_cur_dyn
            voice_dynamics[voice_idx] = voice_cur_dyn

        primary_voice = 0 if 0 in bar_end_dynamics else (active_voice_indices[0] if active_voice_indices else None)
        if primary_voice is not None:
            next_bar_dyn = bar_end_dynamics[primary_voice]
            if next_bar_dyn != bar_start_dynamic:
                # Primary voice changed dynamic -> resync non-explicitly-diverged voices next bar
                voice_diverged.clear()
            for vi, vd in bar_end_dynamics.items():
                if vi != primary_voice:
                    if vd != next_bar_dyn and any(
                        bt.get("dynamic") is not None for bt in (voices_map.get(vi) or [])
                    ):
                        voice_diverged.add(vi)
                    elif vd == next_bar_dyn:
                        voice_diverged.discard(vi)
            bar_start_dynamic = next_bar_dyn

        bars_xml.append(
            f'<Bar id="{bar_idx}">\n'
            "<Clef>G2</Clef>\n"
            f"<Voices>{' '.join(str(v) for v in bar_voice_ids)}</Voices>\n"
            "</Bar>"
        )

    # Assemble full GPIF XML
    systems_layout = _resolve_systems_layout(bar_count, bars_per_line, explicit_systems_layout)
    footer_html = "" if hide_page_footer else PAGE_FOOTER_HTML
    tuning_pitches_str = " ".join(str(p) for p in tuning_pitches)
    diagram_collection_xml = _build_diagram_collection_xml(chords_registry, num_strings)
    anacrusis_xml = "<Anacrusis />\n" if has_anacrusis else ""

    gpif_parts = [
        '<?xml version="1.0" encoding="utf-8"?>',
        "<GPIF>",
        "<GPVersion>8.0.0</GPVersion>",
        '<GPRevision required="12024" recommended="13000">13001</GPRevision>',
        "<Encoding>",
        "<EncodingDescription>GP8</EncodingDescription>",
        "</Encoding>",
        "<Score>",
        _tag_cdata("Title", str(meta.get("title", ""))),
        _tag_cdata("SubTitle", str(meta.get("subtitle", ""))),
        _tag_cdata("Artist", str(meta.get("artist", ""))),
        _tag_cdata("Album", str(meta.get("album", ""))),
        _tag_cdata("Words", str(meta.get("words", ""))),
        _tag_cdata("Music", str(meta.get("music") or meta.get("composer") or "")),
        _tag_cdata("WordsAndMusic", str(meta.get("words_and_music", ""))),
        _tag_cdata("Copyright", str(meta.get("copyright", ""))),
        _tag_cdata("Tabber", str(meta.get("tabber", ""))),
        _tag_cdata("Instructions", str(meta.get("instructions", ""))),
        _tag_cdata("Notices", str(meta.get("notices", ""))),
        _tag_cdata("FirstPageHeader", FIRST_PAGE_HEADER_HTML),
        _tag_cdata("FirstPageFooter", footer_html),
        _tag_cdata("PageHeader", ""),
        _tag_cdata("PageFooter", footer_html),
        f"<ScoreSystemsDefaultLayout>{bars_per_line}</ScoreSystemsDefaultLayout>",
        f"<ScoreSystemsLayout>{systems_layout}</ScoreSystemsLayout>",
        "<ScoreZoomPolicy>Value</ScoreZoomPolicy>",
        "<ScoreZoom>1</ScoreZoom>",
        "<MultiVoice>1></MultiVoice>",
        "</Score>",
        "<MasterTrack>",
        "<Tracks>0</Tracks>",
        anacrusis_xml.rstrip("\n"),
        "<Automations>",
        "\n".join(automations_xml),
        "</Automations>",
        MASTER_RSE_XML,
        "</MasterTrack>",
        "<Tracks>",
        '<Track id="0">',
        _tag_cdata("Name", track_name),
        _tag_cdata("ShortName", short_name),
        "<Color>237 116 116</Color>",
        f"<SystemsDefautLayout>{bars_per_line}</SystemsDefautLayout>",
        f"<SystemsLayout>{systems_layout}</SystemsLayout>",
        "<AutoBrush />",
        "<PalmMute>0.21</PalmMute>",
        "<AutoAccentuation>0.4</AutoAccentuation>",
        "<PlayingStyle>StringedFinger</PlayingStyle>",
        "<UseOneChannelPerString />",
        "<IconId>1</IconId>",
        TRACK_STEEL_RSE_XML.replace(
            "<Chromatic>0</Chromatic>\n<Octave>-1</Octave>",
            f"<Chromatic>{transpose_chromatic}</Chromatic>\n<Octave>{transpose_octave}</Octave>",
            1,
        ),
        "<Staves>",
        "<Staff>",
        "<Properties>",
        f'<Property name="CapoFret"><Fret>{capo}</Fret></Property>',
        f'<Property name="FretCount"><Number>{fret_count}</Number></Property>',
        '<Property name="PartialCapoFret"><Fret>0</Fret></Property>',
        f'<Property name="PartialCapoStringFlags"><Bitset>{"0" * num_strings}</Bitset></Property>',
        '<Property name="Tuning">',
        f"<Pitches>{tuning_pitches_str}</Pitches>",
        "<Instrument>Guitar</Instrument>",
        _tag_cdata("Label", tuning_label),
        f"<LabelVisible>{str(show_tuning_label).lower()}</LabelVisible>",
        "</Property>",
        '<Property name="ChordCollection"><Items /></Property>',
        '<Property name="ChordWorkingSet"><Items /></Property>',
        diagram_collection_xml,
        '<Property name="DiagramWorkingSet"><Items /></Property>',
        f"<Name>{escape(tuning_label or 'Standard')}</Name>",
        "</Properties>",
        "</Staff>",
        "</Staves>",
        "<Automations>",
        "<Automation>",
        "<Type>Sound</Type>",
        "<Linear>false</Linear>",
        "<Bar>0</Bar>",
        "<Position>0</Position>",
        "<Visible>true</Visible>",
        "<Value>Stringed/Acoustic Guitars/Steel Guitar;Fingers;Factory</Value>",
        "</Automation>",
        "</Automations>",
        "</Track>",
        "</Tracks>",
        "<MasterBars>",
        "\n".join(masterbars_xml),
        "</MasterBars>",
        "<Bars>",
        "\n".join(bars_xml),
        "</Bars>",
        "<Voices>",
        "\n".join(voices_xml),
        "</Voices>",
        "<Beats>",
        "\n".join(beats_xml),
        "</Beats>",
        "<Notes>",
        "\n".join(notes_xml),
        "</Notes>",
        "<Rhythms>",
        "\n".join(rhythms_xml),
        "</Rhythms>",
        "<ScoreViews>",
        '<ScoreView id="1" />',
        '<ScoreView id="2" />',
        "</ScoreViews>",
        "</GPIF>",
    ]

    # Filter out empty optional lines cleanly
    return "\n".join(part for part in gpif_parts if part != "") + "\n"


def compile_score(
    score: dict[str, Any],
    output_path: str | pathlib.Path,
    validate: bool = True,
    dump_gpif_path: str | pathlib.Path | None = None,
) -> pathlib.Path:
    """Compile a JSON score dictionary into a native Guitar Pro 8 .gp ZIP file."""
    gpif_xml = compile_gpif(score, validate=validate)
    out = pathlib.Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    if dump_gpif_path is not None:
        dp = pathlib.Path(dump_gpif_path)
        dp.parent.mkdir(parents=True, exist_ok=True)
        dp.write_text(gpif_xml, encoding="utf-8")

    if not TEMPLATE_DIR.is_dir():
        raise FileNotFoundError(
            "Guitar Pro 8 template directory not found: "
            f"{TEMPLATE_DIR}\n"
            "Bootstrap it once from any .gp file you saved in Guitar Pro 8:\n"
            "    python tools/tablens_setup.py bootstrap-template --from <path/to/seed.gp>\n"
            "See README.md -> 'Bootstrap the Guitar Pro 8 template'."
        )

    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # Write directory entries & template binary/config files cleanly
        # Skip plain-text reference stylesheet files (*.gps) that are not part of .gp archives
        for tpl_file in sorted(TEMPLATE_DIR.rglob("*")):
            if tpl_file.is_dir() or tpl_file.suffix.lower() == ".gps":
                continue
            arcname = tpl_file.relative_to(TEMPLATE_DIR).as_posix()
            zf.writestr(arcname, tpl_file.read_bytes())
        # Write generated Content/score.gpif
        zf.writestr("Content/score.gpif", gpif_xml.encode("utf-8"))

    return out


def compile_file(
    input_json_path: str | pathlib.Path,
    output_gp_path: str | pathlib.Path,
    validate: bool = True,
    dump_gpif_path: str | pathlib.Path | None = None,
) -> pathlib.Path:
    """Load JSON score from file, validate, and compile to .gp archive."""
    src = pathlib.Path(input_json_path)
    data = json.loads(src.read_text(encoding="utf-8"))
    return compile_score(data, output_gp_path, validate=validate, dump_gpif_path=dump_gpif_path)
