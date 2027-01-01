# `tools`

## Overview

Machine-local setup, environment diagnostics, Guitar Pro 8 template bootstrapping, and headless `.gp` round-trip verification utilities supporting the TabLens workflow.

## Interface

- **Setup & Diagnostics CLI (`tools/tablens_setup.py`)**:
  - Entrypoint: `[tablens_setup.py:main]` (`python tools/tablens_setup.py [--config <path>] <subcommand>`), with top-level option `[tablens_setup.py:--config]`.
  - Subcommands:
    - `[tablens_setup.py:init]` (`[tablens_setup.py:cmd_init]`, optional `[tablens_setup.py:--non-interactive]`): Initializes local config interactively or from defaults.
    - `[tablens_setup.py:show]` (`[tablens_setup.py:cmd_show]`): Prints resolved config path, existence status, and all config keys.
    - `[tablens_setup.py:set]` (`[tablens_setup.py:cmd_set]`): Sets a single key/value pair (`key`, `value`) and saves config.
    - `[tablens_setup.py:bootstrap-template]` (`[tablens_setup.py:cmd_bootstrap_template]`, required `[tablens_setup.py:--from]`, optional `[tablens_setup.py:--out]`, `[tablens_setup.py:--style-gps]`): Extracts GP8 template binaries from a user-supplied seed `.gp` archive.
    - `[tablens_setup.py:doctor]` (`[tablens_setup.py:cmd_doctor]`): Checks Python version, Pillow/NumPy/PyMuPDF imports, Node.js, `alphatab_verify` dependencies, Guitar Pro 8 executable, template directory, and config file.
  - Public helpers & constants: `[tablens_setup.py:REPO_ROOT]`, `[tablens_setup.py:DEFAULT_CONFIG_PATHS]`, `[tablens_setup.py:DEFAULT_CONFIG]`, `[tablens_setup.py:CONFIG_KEYS]`, `[tablens_setup.py:config_path]`, `[tablens_setup.py:load_config]`, `[tablens_setup.py:save_config]`, `[tablens_setup.py:detect_gp8]`.
- **Subdirectories**:
  - `alphatab_verify`: [`./alphatab_verify/README.md`](./alphatab_verify/README.md) - Headless Node.js ESM `.gp` round-trip parser verifier, `inspect.json` reporter, and per-system SVG/PNG renderer powered by `@coderline/alphatab` and `@resvg/resvg-js`.

## Invariants

- **Config Resolution Precedence (`[tablens_setup.py:config_path]`, `[tablens_setup.py:DEFAULT_CONFIG_PATHS]`)**: Resolves strictly in order: explicit `--config` > existing `$TABLENS_CONFIG` > existing `<REPO_ROOT>/tablens.config.json` > existing `~/.tablens/config.json` > fallback `~/.tablens/config.json`.
- **Config Schema & Merging (`[tablens_setup.py:load_config]`, `[tablens_setup.py:cmd_set]`, `[tablens_setup.py:CONFIG_KEYS]`)**: Only the 7 keys in `CONFIG_KEYS` (`toolchain_root`, `workspace_root`, `output_dir`, `tabber`, `model`, `gp8_exe`, `python`) are accepted by `set` (unknown keys return exit code `2` without writing). Existing config files must be valid UTF-8 JSON (invalid JSON terminates via `SystemExit`); missing keys inherit defaults from `DEFAULT_CONFIG`.
- **GP8 Auto-Detection (`[tablens_setup.py:detect_gp8]`)**: Returns `""` on non-Windows platforms; on Windows checks only `C:\Program Files\Arobas Music\Guitar Pro 8\GuitarPro.exe` and `C:\Program Files (x86)\Arobas Music\Guitar Pro 8\GuitarPro.exe`.
- **Template Extraction Filter (`[tablens_setup.py:cmd_bootstrap_template]`)**: Requires `--from` to point to an existing valid `.gp` ZIP archive (returns exit code `2` if missing); skips directory entries, `Content/score.gpif`, and any `*.gps` stylesheet (case-insensitive) when extracting into `<REPO_ROOT>/src/gp_builder/template` (or `--out`).
- **Doctor Exit Code (`[tablens_setup.py:cmd_doctor]`)**: Always returns exit code `0` after printing check statuses; flags issues for Python `< 3.12`, missing `PIL`/`numpy`/`fitz`, missing `node` on `PATH`, missing `tools/alphatab_verify/node_modules`, missing `src/gp_builder/template`, or missing config file (missing GP8 logs `[--]` without failing overall readiness).

## Side Effects

- **Environment & Filesystem Reads (`[tablens_setup.py:DEFAULT_CONFIG_PATHS]`, `[tablens_setup.py:load_config]`, `[tablens_setup.py:detect_gp8]`, `[tablens_setup.py:cmd_doctor]`)**: Reads `TABLENS_CONFIG` at import time, stats candidate config/GP8/template/node_modules paths, reads UTF-8 config JSON, dynamically imports `PIL`, `numpy`, and `fitz`, and searches `PATH` for `node` via `shutil.which`.
- **Filesystem Writes (`[tablens_setup.py:save_config]`, `[tablens_setup.py:cmd_bootstrap_template]`)**: Creates parent directories (`mkdir(parents=True, exist_ok=True)`), writes/overwrites UTF-8 config JSON, extracts binary template members from the seed `.gp` ZIP archive to disk, and optionally copies `--style-gps` via `shutil.copy2`.
- **Interactive Stdin, Stdout & Exit Codes (`[tablens_setup.py:_ask]`, `[tablens_setup.py:main]`)**: Reads interactive prompts from stdin during `init` (unless `--non-interactive`), prints status/diagnostics to stdout, and exits via `SystemExit(main())` (`0` on success/`doctor`, `2` on invalid key, missing seed file, or CLI parse errors).

## Verification

- Run: `python tools/tablens_setup.py doctor`
- Root test suite: `python -m unittest discover -s tests -v`
