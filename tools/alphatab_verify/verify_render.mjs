#!/usr/bin/env node
// Copyright (c) 2026 TabLens contributors
// SPDX-License-Identifier: LicenseRef-MITNC-1.1
// Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

/**
 * Headless Guitar Pro (.gp) Round-Trip Verifier & Score-to-SVG/PNG Renderer
 * Powered by @coderline/alphatab (core) + @resvg/resvg-js (with Bravura.otf)
 *
 * Usage:
 *   node verify_render.mjs <input.gp> --out-dir <dir> [--bars <start-end>] [--width 1400] [--scale 1.2] [--bars-per-row <n>] [--track <index|all>]
 */

import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import * as alphaTab from '@coderline/alphatab/core';
import { Resvg } from '@resvg/resvg-js';

const require = createRequire(import.meta.url);

// ---------------------------------------------------------------------------
// Helpers: MIDI pitch names, enum reverse lookup, CLI parsing
// ---------------------------------------------------------------------------

const NOTE_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'];

function midiToNoteName(midi) {
  if (typeof midi !== 'number' || !Number.isFinite(midi)) return null;
  const pitchClass = ((midi % 12) + 12) % 12;
  const octave = Math.floor(midi / 12) - 1;
  return `${NOTE_NAMES[pitchClass]}${octave}`;
}

function enumName(enumObj, value) {
  if (enumObj == null || value == null) return String(value);
  return enumObj[value] ?? String(value);
}

const KEY_SIGNATURE_MAJOR = {
  [-7]: 'Cb major', [-6]: 'Gb major', [-5]: 'Db major', [-4]: 'Ab major',
  [-3]: 'Eb major', [-2]: 'Bb major', [-1]: 'F major',  [0]: 'C major',
  [1]: 'G major',   [2]: 'D major',   [3]: 'A major',   [4]: 'E major',
  [5]: 'B major',   [6]: 'F# major',  [7]: 'C# major',
};

const KEY_SIGNATURE_MINOR = {
  [-7]: 'Ab minor', [-6]: 'Eb minor', [-5]: 'Bb minor', [-4]: 'F minor',
  [-3]: 'C minor',  [-2]: 'G minor',  [-1]: 'D minor',  [0]: 'A minor',
  [1]: 'E minor',   [2]: 'B minor',   [3]: 'F# minor',  [4]: 'C# minor',
  [5]: 'G# minor',  [6]: 'D# minor',  [7]: 'A# minor',
};

function keySignatureName(ks, ksType) {
  const isMinor = ksType === alphaTab.model.KeySignatureType.Minor;
  const map = isMinor ? KEY_SIGNATURE_MINOR : KEY_SIGNATURE_MAJOR;
  return map[ks] ?? `${ks} (${isMinor ? 'minor' : 'major'})`;
}

function decodeAlternateEndings(bitmask) {
  if (!bitmask) return [];
  const endings = [];
  for (let bit = 0; bit < 32; bit++) {
    if ((bitmask & (1 << bit)) !== 0) {
      endings.push(bit + 1);
    }
  }
  return endings;
}

function printUsage() {
  console.log(`Usage:
  node verify_render.mjs <input.gp> --out-dir <dir> [options]

Options:
  --out-dir <dir>         Output directory for inspect.json, score.svg, sys_XXX.png (required)
  --bars <start-end>      1-based inclusive bar range to render (e.g. 1-8 or 5)
  --width <px>            Target layout width in CSS pixels (default: 1400)
  --scale <float>         Notation display scale factor (default: 1.2)
  --bars-per-row <n>      Force fixed number of bars per system (default: model layout or auto)
  --systems-layout <mode> "auto" or "model" (default: "model" if score defines systemsLayout, else "auto")
  --track <index|all>     0-based track index or "all" (default: 0)
  -h, --help              Show this help message`);
}

function parseArgs(argv) {
  const opts = {
    input: null,
    outDir: null,
    barsStart: null,
    barsEnd: null,
    width: 1400,
    scale: 1.2,
    barsPerRow: null,
    systemsLayout: null,
    track: '0',
    help: false,
  };

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === '-h' || arg === '--help') {
      opts.help = true;
      return opts;
    } else if (arg === '--input' || arg === '-i') {
      opts.input = argv[++i];
    } else if (arg === '--out-dir' || arg === '-o') {
      opts.outDir = argv[++i];
    } else if (arg === '--bars') {
      const val = argv[++i];
      if (!val) throw new Error('--bars requires a value like 1-8 or 5');
      const m = /^(\d+)(?:-(\d+))?$/.exec(val.trim());
      if (!m) throw new Error(`Invalid --bars range "${val}". Expected <start-end> or <bar> (1-based).`);
      opts.barsStart = Number(m[1]);
      opts.barsEnd = m[2] ? Number(m[2]) : opts.barsStart;
      if (opts.barsStart < 1 || opts.barsEnd < opts.barsStart) {
        throw new Error(`Invalid --bars range "${val}": start must be >= 1 and end >= start.`);
      }
    } else if (arg === '--width') {
      opts.width = Number(argv[++i]);
      if (!Number.isFinite(opts.width) || opts.width < 200) {
        throw new Error(`Invalid --width "${opts.width}". Must be a number >= 200.`);
      }
    } else if (arg === '--scale') {
      opts.scale = Number(argv[++i]);
      if (!Number.isFinite(opts.scale) || opts.scale <= 0) {
        throw new Error(`Invalid --scale "${opts.scale}". Must be a positive number.`);
      }
    } else if (arg === '--bars-per-row') {
      opts.barsPerRow = Number(argv[++i]);
      if (!Number.isInteger(opts.barsPerRow) || opts.barsPerRow < 1) {
        throw new Error(`Invalid --bars-per-row "${opts.barsPerRow}". Must be an integer >= 1.`);
      }
    } else if (arg === '--systems-layout') {
      const mode = (argv[++i] || '').toLowerCase();
      if (mode !== 'auto' && mode !== 'model') {
        throw new Error(`Invalid --systems-layout "${mode}". Expected "auto" or "model".`);
      }
      opts.systemsLayout = mode;
    } else if (arg === '--track') {
      opts.track = argv[++i];
      if (opts.track == null) throw new Error('--track requires an index or "all"');
    } else if (arg.startsWith('-')) {
      throw new Error(`Unknown option: ${arg}`);
    } else if (!opts.input) {
      opts.input = arg;
    } else {
      throw new Error(`Unexpected positional argument: ${arg}`);
    }
  }

  if (!opts.input) throw new Error('Missing required <input.gp> argument.');
  if (!opts.outDir) throw new Error('Missing required --out-dir <dir> argument.');
  return opts;
}

// ---------------------------------------------------------------------------
// Score Inspection -> inspect.json
// ---------------------------------------------------------------------------

function extractNote(note, stringCount) {
  const { model } = alphaTab;
  const standardString = stringCount > 0 && note.string > 0
    ? stringCount - note.string + 1
    : note.string;

  const out = {
    string: standardString,
    alphaTabString: note.string,
    fret: note.fret,
    midiPitch: note.realValue,
    pitchName: midiToNoteName(note.realValue),
  };

  if (note.isTieOrigin) out.isTieOrigin = true;
  if (note.isTieDestination) out.isTieDestination = true;
  if (note.isHammerPullOrigin) out.isHammerPullOrigin = true;
  if (note.isHammerPullDestination) out.isHammerPullDestination = true;
  if (note.slurOrigin) out.isSlurDestination = true;
  if (note.slurDestination) out.isSlurOrigin = true;

  if (note.slideInType !== model.SlideInType.None) {
    out.slideIn = enumName(model.SlideInType, note.slideInType);
  }
  if (note.slideOutType !== model.SlideOutType.None) {
    out.slideOut = enumName(model.SlideOutType, note.slideOutType);
  }
  if (note.hasBend || note.bendType !== model.BendType.None) {
    out.bend = {
      type: enumName(model.BendType, note.bendType),
      style: enumName(model.BendStyle, note.bendStyle),
      points: (note.bendPoints ?? []).map((p) => ({ offset: p.offset, value: p.value })),
    };
  }
  if (note.isHarmonic || note.harmonicType !== model.HarmonicType.None) {
    out.harmonic = {
      type: enumName(model.HarmonicType, note.harmonicType),
      value: note.harmonicValue,
    };
  }
  if (note.isDead) out.isDead = true;
  if (note.isGhost) out.isGhost = true;
  if (note.isLetRing) out.isLetRing = true;
  if (note.isPalmMute) out.isPalmMute = true;
  if (note.isStaccato) out.isStaccato = true;
  if (note.vibrato !== model.VibratoType.None) {
    out.vibrato = enumName(model.VibratoType, note.vibrato);
  }
  if (note.accentuated !== model.AccentuationType.None) {
    out.accentuated = enumName(model.AccentuationType, note.accentuated);
  }
  if (note.leftHandFinger !== model.Fingers.NoOrDead && note.leftHandFinger !== model.Fingers.Unknown) {
    out.leftHandFinger = enumName(model.Fingers, note.leftHandFinger);
  }
  if (note.rightHandFinger !== model.Fingers.NoOrDead && note.rightHandFinger !== model.Fingers.Unknown) {
    out.rightHandFinger = enumName(model.Fingers, note.rightHandFinger);
  }
  return out;
}

function extractBeat(beat, staff, stringCount, summary) {
  const { model } = alphaTab;
  summary.beats++;
  if (beat.isRest) summary.rests++;

  const out = {
    index: beat.index,
    duration: enumName(model.Duration, beat.duration),
    dots: beat.dots,
    isRest: beat.isRest,
  };

  if (beat.hasTuplet) {
    out.tuplet = {
      numerator: beat.tupletNumerator,
      denominator: beat.tupletDenominator,
    };
    summary.tuplets++;
  }

  if (beat.brushType !== model.BrushType.None) {
    const brushName = enumName(model.BrushType, beat.brushType);
    out.brushType = brushName;
    if (beat.brushDuration) out.brushDuration = beat.brushDuration;
    if (brushName.startsWith('Arpeggio')) summary.arpeggios++;
    else summary.brushes++;
  }

  if (beat.fermata) {
    out.fermata = {
      type: enumName(model.FermataType, beat.fermata.type),
      length: beat.fermata.length,
    };
    summary.fermatas++;
  }

  if (beat.graceType !== model.GraceType.None) {
    out.graceType = enumName(model.GraceType, beat.graceType);
    summary.graceNotes++;
  }

  if (beat.dynamics != null) {
    out.dynamics = enumName(model.DynamicValue, beat.dynamics);
  }
  if (beat.text) out.text = beat.text;
  if (beat.chordId) {
    const chord = staff.chords?.get(beat.chordId);
    out.chord = chord?.name ?? beat.chordId;
  }
  if (beat.isLetRing) out.isLetRing = true;
  if (beat.isPalmMute) out.isPalmMute = true;
  if (beat.isLegatoOrigin) out.isLegatoOrigin = true;
  if (beat.isLegatoDestination) out.isLegatoDestination = true;
  if (beat.vibrato !== model.VibratoType.None) {
    out.vibrato = enumName(model.VibratoType, beat.vibrato);
  }

  out.notes = beat.notes.map((n) => {
    const extracted = extractNote(n, stringCount);
    summary.notes++;
    if (extracted.isTieOrigin) summary.ties++;
    if (extracted.isHammerPullOrigin) summary.hammerPulls++;
    if (extracted.slideIn || extracted.slideOut) summary.slides++;
    if (extracted.bend) summary.bends++;
    if (extracted.harmonic) summary.harmonics++;
    if (extracted.isDead) summary.deadNotes++;
    if (extracted.isGhost) summary.ghostNotes++;
    if (extracted.isLetRing) summary.letRingNotes++;
    return extracted;
  });

  return out;
}

function buildInspectReport(score, inputFile, primaryTrackIndex, alphaTabVersion) {
  const { model } = alphaTab;
  const primaryTrack = score.tracks[primaryTrackIndex] ?? score.tracks[0];
  const primaryStaff = primaryTrack?.staves?.[0];
  const primaryTuning = primaryStaff?.tuning ? Array.from(primaryStaff.tuning) : [];
  const stringCount = primaryTuning.length;

  const summary = {
    nonEmptyVoices: 0,
    beats: 0,
    rests: 0,
    notes: 0,
    ties: 0,
    hammerPulls: 0,
    slides: 0,
    bends: 0,
    harmonics: 0,
    tuplets: 0,
    arpeggios: 0,
    brushes: 0,
    fermatas: 0,
    graceNotes: 0,
    letRingNotes: 0,
    deadNotes: 0,
    ghostNotes: 0,
    repeatStarts: 0,
    repeatEnds: 0,
    alternateEndings: 0,
  };

  const tracksInfo = score.tracks.map((track) => ({
    index: track.index,
    name: track.name,
    shortName: track.shortName,
    staves: track.staves.map((staff) => {
      const tuningMidi = Array.from(staff.tuning ?? []);
      const tuningHighToLow = tuningMidi.map(midiToNoteName);
      return {
        index: staff.index,
        capo: staff.capo,
        tuning: tuningMidi,
        tuningNotesHighToLow: tuningHighToLow,
        tuningNotesLowToHigh: [...tuningHighToLow].reverse(),
        tuningName: staff.tuningName || null,
        showStandardNotation: staff.showStandardNotation,
        showTablature: staff.showTablature,
        transpositionPitch: staff.transpositionPitch,
        displayTranspositionPitch: staff.displayTranspositionPitch,
      };
    }),
  }));

  const bars = score.masterBars.map((mb, idx) => {
    const staffBar = primaryStaff?.bars?.[idx] ?? null;
    const altEndings = decodeAlternateEndings(mb.alternateEndings);

    if (mb.isRepeatStart) summary.repeatStarts++;
    if (mb.isRepeatEnd) summary.repeatEnds++;
    if (altEndings.length > 0) summary.alternateEndings++;

    const ks = staffBar ? staffBar.keySignature : mb.keySignature;
    const ksType = staffBar ? staffBar.keySignatureType : mb.keySignatureType;

    const tempoAutomations = (mb.tempoAutomations ?? []).map((a) => ({
      value: a.value,
      text: a.text || null,
      ratioPosition: a.ratioPosition,
    }));

    const barFermatas = [];
    if (mb.fermatas) {
      for (const [offset, fermata] of mb.fermatas.entries()) {
        barFermatas.push({
          offset,
          type: enumName(model.FermataType, fermata.type),
          length: fermata.length,
        });
      }
    }

    const voices = [];
    if (staffBar) {
      for (const voice of staffBar.voices) {
        if (voice.isEmpty) continue;
        summary.nonEmptyVoices++;
        const beats = voice.beats.map((b) => extractBeat(b, primaryStaff, stringCount, summary));
        const noteCount = beats.reduce((acc, b) => acc + b.notes.length, 0);
        voices.push({
          index: voice.index,
          beatCount: beats.length,
          noteCount,
          beats,
        });
      }
    }

    const barObj = {
      barNumber: idx + 1,
      index: idx,
      timeSignature: `${mb.timeSignatureNumerator}/${mb.timeSignatureDenominator}`,
      timeSignatureNumerator: mb.timeSignatureNumerator,
      timeSignatureDenominator: mb.timeSignatureDenominator,
      keySignature: ks,
      keySignatureName: keySignatureName(ks, ksType),
      keySignatureType: enumName(model.KeySignatureType, ksType),
      isRepeatStart: mb.isRepeatStart,
      isRepeatEnd: mb.isRepeatEnd,
      repeatCount: mb.repeatCount,
      alternateEndings: altEndings,
      isDoubleBar: mb.isDoubleBar,
      totalVoiceSlots: staffBar?.voices?.length ?? 0,
      voices,
    };

    if (mb.timeSignatureCommon) barObj.timeSignatureCommon = true;
    if (mb.isFreeTime) barObj.isFreeTime = true;
    if (mb.section) {
      barObj.section = { marker: mb.section.marker || null, text: mb.section.text || null };
    }
    if (mb.tripletFeel !== model.TripletFeel.NoTripletFeel) {
      barObj.tripletFeel = enumName(model.TripletFeel, mb.tripletFeel);
    }
    if (tempoAutomations.length > 0) barObj.tempoAutomations = tempoAutomations;
    if (barFermatas.length > 0) barObj.fermatas = barFermatas;

    return barObj;
  });

  const primaryTuningHighToLow = primaryTuning.map(midiToNoteName);

  return {
    inputFile: path.resolve(inputFile),
    parser: {
      name: '@coderline/alphatab',
      version: alphaTabVersion,
    },
    stringNumbering: 'standard (1=highest/top-line .. N=lowest/bottom-line); alphaTabString is raw alphaTab (1=lowest/bottom-line)',
    title: score.title || '',
    subTitle: score.subTitle || '',
    artist: score.artist || '',
    album: score.album || '',
    music: score.music || '',
    words: score.words || '',
    tab: score.tab || '',
    copyright: score.copyright || '',
    instructions: score.instructions || '',
    notices: score.notices || '',
    tempo: score.tempo,
    tempoLabel: score.tempoLabel || '',
    barCount: score.masterBars.length,
    trackCount: score.tracks.length,
    systemsLayout: Array.from(score.systemsLayout ?? []),
    defaultSystemsLayout: score.defaultSystemsLayout,
    tuning: {
      midiHighToLow: primaryTuning,
      notesHighToLow: primaryTuningHighToLow,
      notesLowToHigh: [...primaryTuningHighToLow].reverse(),
      name: primaryStaff?.tuningName || null,
    },
    capo: primaryStaff?.capo ?? 0,
    tracks: tracksInfo,
    summary,
    bars,
  };
}

// ---------------------------------------------------------------------------
// SVG Styling & Rasterization
// ---------------------------------------------------------------------------

function extractInnerSvg(svgText) {
  const openEnd = svgText.indexOf('>');
  const closeStart = svgText.lastIndexOf('</svg>');
  if (openEnd === -1 || closeStart === -1 || closeStart <= openEnd) {
    throw new Error('Unexpected SVG fragment format from alphaTab ScoreRenderer');
  }
  return svgText.slice(openEnd + 1, closeStart);
}

function expandCssFontShorthand(svgFragment) {
  return svgFragment.replace(
    /\bfont\s*:\s*((?:(?:bold|italic)\s+)*)(\d+(?:\.\d+)?)px\s+([^;'"]+)/g,
    (_, modifiers, sizePx, families) => {
      const parts = [];
      if (/\bbold\b/.test(modifiers)) parts.push('font-weight: bold');
      if (/\bitalic\b/.test(modifiers)) parts.push('font-style: italic');
      parts.push(`font-size: ${sizePx}px`);
      parts.push(`font-family: ${families.trim()}`);
      return parts.join('; ');
    }
  );
}

/**
 * Resolve font-size inheritance on `.at` music glyph groups and expand CSS
 * `font:` shorthands (which resvg/usvg does not parse) into longhand CSS
 * properties so both browsers and resvg render Bravura + text fonts at exact
 * target sizes, weights, and styles.
 */
function buildStyledSvg({ width, height, chunks, musicFontSize, embedWoff2Base64 }) {
  const w = Math.ceil(width);
  const h = Math.ceil(height);

  const fontFaceCss = embedWoff2Base64
    ? `@font-face {
  font-family: 'Bravura';
  src: url('data:font/woff2;base64,${embedWoff2Base64}') format('woff2');
  font-weight: normal;
  font-style: normal;
}\n`
    : '';

  const styleBlock = `<style type="text/css"><![CDATA[
${fontFaceCss}.at-surface-svg text {
  dominant-baseline: alphabetic;
  white-space: pre;
}
.at {
  font-family: 'Bravura';
  font-size: ${musicFontSize}px;
  font-style: normal;
  font-weight: normal;
}
]]></style>`;

  const body = chunks
    .map((c) => {
      const inner = expandCssFontShorthand(extractInnerSvg(c.svg));
      const dx = c.offsetX ?? 0;
      const dy = c.offsetY ?? 0;
      if (dx === 0 && dy === 0) return inner;
      return `<g transform="translate(${dx} ${dy})">${inner}</g>`;
    })
    .join('\n');

  return `<svg xmlns="http://www.w3.org/2000/svg" version="1.1" width="${w}px" height="${h}px" viewBox="0 0 ${w} ${h}" class="at-surface-svg">
${styleBlock}
<rect x="0" y="0" width="${w}" height="${h}" fill="#ffffff" />
${body}
</svg>`;
}

function renderSvgToPng(svgString, bravuraOtfPath) {
  const resvg = new Resvg(svgString, {
    background: '#ffffff',
    fitTo: { mode: 'original' },
    font: {
      fontFiles: [bravuraOtfPath],
      loadSystemFonts: true,
      defaultFontFamily: 'Arial',
      sansSerifFamily: 'Arial',
      serifFamily: 'Georgia',
    },
    logLevel: 'error',
  });
  const rendered = resvg.render();
  return {
    png: rendered.asPng(),
    width: rendered.width,
    height: rendered.height,
  };
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------

async function main() {
  let opts;
  try {
    opts = parseArgs(process.argv.slice(2));
  } catch (err) {
    console.error(`Error: ${err.message}\n`);
    printUsage();
    process.exit(1);
  }

  if (opts.help) {
    printUsage();
    process.exit(0);
  }

  const inputPath = path.resolve(opts.input);
  const outDir = path.resolve(opts.outDir);

  if (!fs.existsSync(inputPath)) {
    console.error(`Error: Input file not found: ${inputPath}`);
    process.exit(1);
  }

  // Locate Bravura font files bundled inside @coderline/alphatab
  const bravuraOtfPath = require.resolve('@coderline/alphatab/font/Bravura.otf');
  const bravuraWoff2Path = require.resolve('@coderline/alphatab/font/Bravura.woff2');
  const alphaTabDir = path.resolve(path.dirname(bravuraOtfPath), '..', '..');
  const alphaTabPkgPath = path.join(alphaTabDir, 'package.json');
  const alphaTabVersion = fs.existsSync(alphaTabPkgPath)
    ? JSON.parse(fs.readFileSync(alphaTabPkgPath, 'utf8')).version
    : 'unknown';

  if (!fs.existsSync(bravuraOtfPath)) {
    console.error(`Error: Bundled Bravura.otf not found at ${bravuraOtfPath}`);
    process.exit(1);
  }

  // Step 1: Parse the .gp file via alphaTab ScoreLoader
  const settings = new alphaTab.Settings();
  settings.core.engine = 'svg';
  settings.core.enableLazyLoading = false;
  settings.core.logLevel = alphaTab.LogLevel.Error;
  settings.display.layoutMode = alphaTab.LayoutMode.Page;
  settings.display.scale = opts.scale;

  let score;
  try {
    const fileBytes = new Uint8Array(fs.readFileSync(inputPath));
    score = alphaTab.importer.ScoreLoader.loadScoreFromBytes(fileBytes, settings);
  } catch (err) {
    console.error(`Error: alphaTab failed to parse "${inputPath}": ${err?.message ?? err}`);
    if (err?.stack) console.error(err.stack);
    process.exit(2);
  }

  if (!score || !score.tracks || score.tracks.length === 0 || !score.masterBars || score.masterBars.length === 0) {
    console.error(`Error: Parsed score has no tracks or bars: ${inputPath}`);
    process.exit(2);
  }

  // Resolve track indices
  let trackIndexes;
  let primaryTrackIndex = 0;
  if (opts.track.toLowerCase() === 'all') {
    trackIndexes = score.tracks.map((t) => t.index);
  } else {
    const ti = Number(opts.track);
    if (!Number.isInteger(ti) || ti < 0 || ti >= score.tracks.length) {
      console.error(`Error: Track index ${opts.track} out of range (score has ${score.tracks.length} track(s)).`);
      process.exit(1);
    }
    trackIndexes = [ti];
    primaryTrackIndex = ti;
  }

  // Apply bar range filter if requested
  if (opts.barsStart != null) {
    if (opts.barsStart > score.masterBars.length) {
      console.error(`Error: --bars start (${opts.barsStart}) exceeds score bar count (${score.masterBars.length}).`);
      process.exit(1);
    }
    const clampedEnd = Math.min(opts.barsEnd, score.masterBars.length);
    settings.display.startBar = opts.barsStart;
    settings.display.barCount = clampedEnd - opts.barsStart + 1;
  }

  // Configure systems layout
  if (opts.barsPerRow != null) {
    settings.display.systemsLayoutMode = alphaTab.SystemsLayoutMode.Automatic;
    settings.display.barsPerRow = opts.barsPerRow;
  } else if (opts.systemsLayout === 'auto') {
    settings.display.systemsLayoutMode = alphaTab.SystemsLayoutMode.Automatic;
  } else if (opts.systemsLayout === 'model') {
    settings.display.systemsLayoutMode = alphaTab.SystemsLayoutMode.UseModelLayout;
  } else {
    // Default: respect model's systemsLayout when present, else automatic
    const hasModelLayout = (score.systemsLayout && score.systemsLayout.length > 0) || score.defaultSystemsLayout > 0;
    settings.display.systemsLayoutMode = hasModelLayout
      ? alphaTab.SystemsLayoutMode.UseModelLayout
      : alphaTab.SystemsLayoutMode.Automatic;
  }

  // Step 2: Headless SVG rendering via ScoreRenderer
  const partials = [];
  let renderTotalWidth = 0;
  let renderTotalHeight = 0;
  let renderError = null;

  const renderer = new alphaTab.rendering.ScoreRenderer(settings);
  renderer.width = opts.width;

  renderer.partialRenderFinished.on((e) => {
    if (e && typeof e.renderResult === 'string' && e.renderResult.length > 0) {
      partials.push({
        id: e.id,
        x: e.x,
        y: e.y,
        width: e.width,
        height: e.height,
        firstMasterBarIndex: e.firstMasterBarIndex,
        lastMasterBarIndex: e.lastMasterBarIndex,
        svg: e.renderResult,
      });
    }
  });

  renderer.renderFinished.on((e) => {
    renderTotalWidth = e.totalWidth;
    renderTotalHeight = e.totalHeight;
  });

  renderer.error.on((e) => {
    renderError = e;
  });

  try {
    renderer.renderScore(score, trackIndexes);
  } catch (err) {
    renderError = err;
  }

  if (renderError) {
    console.error(`Error: alphaTab ScoreRenderer failed: ${renderError?.message ?? renderError}`);
    if (renderError?.stack) console.error(renderError.stack);
    process.exit(3);
  }

  if (partials.length === 0) {
    console.error('Error: alphaTab ScoreRenderer produced zero SVG partials.');
    process.exit(3);
  }

  fs.mkdirSync(outDir, { recursive: true });

  const musicFontSize = settings.display.resources.engravingSettings.musicFontSize || 36;
  const woff2Base64 = fs.existsSync(bravuraWoff2Path)
    ? fs.readFileSync(bravuraWoff2Path).toString('base64')
    : null;

  // Step 3: Write complete standalone score.svg (with embedded Bravura WOFF2 for browsers)
  const fullWidth = Math.max(renderTotalWidth, ...partials.map((p) => p.x + p.width));
  const fullHeight = Math.max(renderTotalHeight, ...partials.map((p) => p.y + p.height));

  const fullSvg = buildStyledSvg({
    width: fullWidth,
    height: fullHeight,
    chunks: partials.map((p) => ({ svg: p.svg, offsetX: p.x, offsetY: p.y })),
    musicFontSize,
    embedWoff2Base64: woff2Base64,
  });

  const scoreSvgPath = path.join(outDir, 'score.svg');
  fs.writeFileSync(scoreSvgPath, fullSvg, 'utf8');

  // Step 4: Group partials into per-system PNG images (attach header to sys_001, footer to last sys)
  const systemPartials = partials.filter((p) => p.firstMasterBarIndex >= 0);
  const firstSysY = systemPartials.length > 0 ? Math.min(...systemPartials.map((p) => p.y)) : Infinity;
  const headerPartials = partials.filter((p) => p.firstMasterBarIndex < 0 && p.y < firstSysY);
  const footerPartials = partials.filter((p) => p.firstMasterBarIndex < 0 && p.y >= firstSysY);

  // Clean up any stale sys_*.png in outDir before writing
  for (const existing of fs.readdirSync(outDir)) {
    if (/^sys_\d+\.png$/.test(existing)) {
      fs.unlinkSync(path.join(outDir, existing));
    }
  }

  const renderedSystems = [];
  const systemGroups = systemPartials.length > 0
    ? systemPartials.map((sys, idx) => {
        const group = [];
        if (idx === 0) group.push(...headerPartials);
        group.push(sys);
        if (idx === systemPartials.length - 1) group.push(...footerPartials);
        return {
          systemIndex: idx + 1,
          firstBar: sys.firstMasterBarIndex + 1,
          lastBar: sys.lastMasterBarIndex + 1,
          partials: group,
        };
      })
    : [{
        systemIndex: 1,
        firstBar: null,
        lastBar: null,
        partials,
      }];

  const PAD_Y = 8;

  for (const grp of systemGroups) {
    const minY = Math.min(...grp.partials.map((p) => p.y));
    const maxY = Math.max(...grp.partials.map((p) => p.y + p.height));
    const maxW = Math.max(fullWidth, ...grp.partials.map((p) => p.x + p.width));
    const sliceH = Math.ceil(maxY - minY) + PAD_Y * 2;

    const sliceSvg = buildStyledSvg({
      width: maxW,
      height: sliceH,
      chunks: grp.partials.map((p) => ({
        svg: p.svg,
        offsetX: p.x,
        offsetY: p.y - minY + PAD_Y,
      })),
      musicFontSize,
      embedWoff2Base64: null, // resvg loads Bravura.otf directly via fontFiles
    });

    const { png, width: pngW, height: pngH } = renderSvgToPng(sliceSvg, bravuraOtfPath);
    const filename = `sys_${String(grp.systemIndex).padStart(3, '0')}.png`;
    const pngPath = path.join(outDir, filename);
    fs.writeFileSync(pngPath, png);

    renderedSystems.push({
      file: filename,
      systemIndex: grp.systemIndex,
      firstBar: grp.firstBar,
      lastBar: grp.lastBar,
      width: pngW,
      height: pngH,
    });
  }

  // Step 5: Build & write inspect.json
  const report = buildInspectReport(score, inputPath, primaryTrackIndex, alphaTabVersion);
  report.rendered = {
    width: opts.width,
    scale: opts.scale,
    barsFilter: opts.barsStart != null ? `${opts.barsStart}-${Math.min(opts.barsEnd, score.masterBars.length)}` : 'all',
    tracks: trackIndexes,
    musicFontSize,
    totalWidth: Math.ceil(fullWidth),
    totalHeight: Math.ceil(fullHeight),
    svgFile: 'score.svg',
    systems: renderedSystems,
  };

  const inspectJsonPath = path.join(outDir, 'inspect.json');
  fs.writeFileSync(inspectJsonPath, JSON.stringify(report, null, 2), 'utf8');

  // Concise stdout summary
  console.log(`OK: ${path.basename(inputPath)}`);
  console.log(`  Title:   ${report.title || '(untitled)'} | Artist: ${report.artist || '(none)'}`);
  console.log(`  Tempo:   ${report.tempo} BPM | Capo: ${report.capo} | Tuning: ${report.tuning.notesLowToHigh.join(' ')}`);
  console.log(`  Bars:    ${report.barCount} | Voices: ${report.summary.nonEmptyVoices} | Beats: ${report.summary.beats} | Notes: ${report.summary.notes}`);
  console.log(`  Outputs: ${outDir}`);
  console.log(`    - inspect.json`);
  console.log(`    - score.svg (${Math.ceil(fullWidth)}x${Math.ceil(fullHeight)})`);
  for (const s of renderedSystems) {
    console.log(`    - ${s.file} (bars ${s.firstBar}-${s.lastBar}, ${s.width}x${s.height})`);
  }
}

main().catch((err) => {
  console.error(`Fatal error: ${err?.message ?? err}`);
  if (err?.stack) console.error(err.stack);
  process.exit(1);
});
