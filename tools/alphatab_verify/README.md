# `alphatab_verify`

## Overview

Headless Node.js ESM round-trip verifier and score-to-SVG/PNG renderer for compiled Guitar Pro (`.gp`) files. Parses `.gp` binaries using `@coderline/alphatab`, extracts a structured JSON inspection report (`inspect.json` including `isAnacrusis` and `bounds` from `renderer.boundsLookup`), writes a standalone full-score SVG (`score.svg`), and slices/rasterizes per-system PNG images (`sys_XXX.png`) via `@resvg/resvg-js` for visual diffing against guided source crops.

## Interface

- **Package Manifest (`[package.json:name,version,private,type]`)**:
  - Private ESM package `alphatab-verify` v1.0.0 (`"type": "module"`).
  - Script `[package.json:scripts.verify]`: `"verify": "node verify_render.mjs"`.
  - Dependencies `[package.json:dependencies]`: `@coderline/alphatab`, `@resvg/resvg-js`.
- **CLI Entrypoint (`[verify_render.mjs:main]`, `[verify_render.mjs:parseArgs]`, `[verify_render.mjs:printUsage]`)**:
  - Executable ESM CLI (`node verify_render.mjs <input.gp> --out-dir <dir>`), no module exports.
  - Options: positional `<input.gp>` or `--input`/`-i <path>` (required), `--out-dir`/`-o <dir>` (required), `--bars <1,3-5,12> (discrete list/ranges), --bar-crops (per-bar bar_NNN.png), --no-full-svg (skip score.svg & sys_*.png)`, `--width <px>` (default `1400`), `--scale <float>` (default `1.2`), `--bars-per-row <n>`, `--systems-layout <auto|model>`, `--track <index|all>` (default `"0"`), `-h`/`--help`.
- **Inspection & SVG/PNG Pipeline Helpers (`verify_render.mjs`)**:
  - `[verify_render.mjs:buildInspectReport]`, `[verify_render.mjs:extractBeat]`, `[verify_render.mjs:extractNote]`
  - `[verify_render.mjs:midiToNoteName]`, `[verify_render.mjs:enumName]`, `[verify_render.mjs:keySignatureName]`, `[verify_render.mjs:decodeAlternateEndings]`
  - `[verify_render.mjs:extractInnerSvg]`, `[verify_render.mjs:expandCssFontShorthand]`, `[verify_render.mjs:buildStyledSvg]`, `[verify_render.mjs:renderSvgToPng]`

## Invariants

- **CLI Argument Validation (`[verify_render.mjs:parseArgs]`, `[verify_render.mjs:main]`)**: Requires both `<input.gp>` and `--out-dir`; `--bars` must match `/^(\d+)(?:-(\d+))?$/` with `1 <= barsStart <= barsEnd` and `barsStart <= score.masterBars.length`; `--width >= 200`, `--scale > 0`, `--bars-per-row` integer `>= 1`, `--systems-layout` in `{"auto", "model"}`, `--track` either `"all"` or `0 <= index < score.tracks.length`. Unknown flags or extra positional arguments fail with exit code `1`.
- **Asset & Score Preconditions (`[verify_render.mjs:main]`)**: Both the input `.gp` file and bundled `@coderline/alphatab/font/Bravura.otf` must exist on disk (exit `1` otherwise). `alphaTab.importer.ScoreLoader.loadScoreFromBytes` must parse at least 1 track and 1 master bar (exit `2` otherwise).
- **Layout & Rendering Settings (`[verify_render.mjs:main]`)**: Uses `core.engine = 'svg'`, `core.enableLazyLoading = false`, `core.logLevel = alphaTab.LogLevel.Error`, `display.layoutMode = alphaTab.LayoutMode.Page`, `display.scale = opts.scale`. Systems layout precedence: `--bars-per-row` forces `Automatic` + `barsPerRow`; else `--systems-layout`; else `UseModelLayout` if the score defines `systemsLayout` or `defaultSystemsLayout > 0`, otherwise `Automatic`. Render errors or zero non-empty SVG partials exit with code `3`.
- **String Numbering & Inspection Scope (`[verify_render.mjs:extractNote]`, `[verify_render.mjs:buildInspectReport]`)**: Normalizes string numbers to guitarist convention (`standardString = stringCount - note.string + 1`, `1` = highest) while keeping raw `alphaTabString`. `note.slurOrigin` maps to `isSlurDestination=true` and `note.slurDestination` maps to `isSlurOrigin=true`. Bar/summary extraction inspects only the primary track (`stave 0`, index `0` when `--track all`) and skips empty voices.
- **SVG Compatibility & System Slicing (`[verify_render.mjs:extractInnerSvg]`, `[verify_render.mjs:expandCssFontShorthand]`, `[verify_render.mjs:buildStyledSvg]`, `[verify_render.mjs:renderSvgToPng]`, `[verify_render.mjs:main]`)**: Expands CSS `font:` shorthands to longhand declarations for `resvg/usvg` compatibility; embeds base64 `Bravura.woff2` `@font-face` in `score.svg` only; rasterizes PNGs with `background='#ffffff'`, bundled `Bravura.otf`, and system fonts enabled. Partials with `firstMasterBarIndex >= 0` form `sys_XXX.png` slices (with `PAD_Y = 8` top/bottom padding and 1-based `firstBar`/`lastBar`); header partials (`y < firstSysY`) attach to `sys_001` and footer partials attach to the final system.
- **Exit Codes (`[verify_render.mjs:main]`)**: `0` = success or `--help`; `1` = CLI/validation/precondition/fatal error; `2` = `.gp` parse failure or empty score; `3` = render error or zero SVG partials.

## Side Effects

- **Top-Level Execution (`[verify_render.mjs:main]`)**: Auto-invokes `main()` on module execution and calls `process.exit(0 | 1 | 2 | 3)`.
- **Filesystem Reads (`[verify_render.mjs:main]`, `[verify_render.mjs:renderSvgToPng]`)**: Reads `<input.gp>`, `@coderline/alphatab/package.json`, bundled `Bravura.otf` (and `Bravura.woff2` if present), system fonts via Resvg, and the `outDir` listing.
- **Filesystem Writes & Cleanup (`[verify_render.mjs:main]`)**: Creates `outDir` recursively (`fs.mkdirSync(..., { recursive: true })`), deletes stale `sys_\d+.png` files in `outDir` (`fs.unlinkSync`), and writes `<outDir>/score.svg`, `<outDir>/sys_XXX.png`, and `<outDir>/inspect.json`.
- **Console I/O (`[verify_render.mjs:printUsage]`, `[verify_render.mjs:main]`)**: Writes usage and verification summaries to stdout (`console.log`) and errors/stack traces to stderr (`console.error`).

## Verification

- Run: `npm --prefix tools/alphatab_verify run verify -- <input.gp> --out-dir <out-dir>` (after `npm install --prefix tools/alphatab_verify`)
- Root test suite: `python -m unittest discover -s tests -v`
