#!/usr/bin/env python3
# Copyright (c) 2026 TabLens contributors
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE

"""TabLens setup / configuration helper.

Usage
-----
    python tools/tablens_setup.py init                 # interactive first-run setup
    python tools/tablens_setup.py init --non-interactive
    python tools/tablens_setup.py show
    python tools/tablens_setup.py set <key> <value>
    python tools/tablens_setup.py bootstrap-template --from <seed.gp>
    python tools/tablens_setup.py doctor [--strict]

The configuration is a small JSON file that stores *your* machine-specific
values (toolchain location, workspace, tabber credit, Guitar Pro 8 path...).
Nothing personal is baked into the repository itself.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import platform
import shutil
import sys
import zipfile

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATHS = [
    pathlib.Path(os.environ.get("TABLENS_CONFIG", "")) if os.environ.get("TABLENS_CONFIG") else None,
    REPO_ROOT / "tablens.config.json",
    pathlib.Path.home() / ".tablens" / "config.json",
]

DEFAULT_CONFIG: dict[str, object] = {
    "toolchain_root": str(REPO_ROOT),
    "workspace_root": str(REPO_ROOT / "workspace"),
    "output_dir": str(REPO_ROOT / "output"),
    "tabber": "",
    "model": "",
    "gp8_exe": "",
    "python": sys.executable,
}

CONFIG_KEYS = list(DEFAULT_CONFIG.keys())


# ---------------------------------------------------------------------------
# config helpers
# ---------------------------------------------------------------------------
def config_path(explicit: str | None) -> pathlib.Path:
    if explicit:
        return pathlib.Path(explicit).expanduser().resolve()
    for candidate in DEFAULT_CONFIG_PATHS:
        if candidate and candidate.exists():
            return candidate
    return (pathlib.Path.home() / ".tablens" / "config.json").resolve()


def load_config(path: pathlib.Path) -> dict[str, object]:
    cfg = dict(DEFAULT_CONFIG)
    if path.is_file():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:  # pragma: no cover - user error path
            raise SystemExit(f"Config file is not valid JSON: {path} ({exc})")
        if isinstance(stored, dict):
            cfg.update(stored)
    return cfg


def save_config(path: pathlib.Path, cfg: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Config written to {path}")


def detect_gp8() -> str:
    if platform.system() != "Windows":
        return ""
    for candidate in (
        r"C:\Program Files\Arobas Music\Guitar Pro 8\GuitarPro.exe",
        r"C:\Program Files (x86)\Arobas Music\Guitar Pro 8\GuitarPro.exe",
    ):
        if pathlib.Path(candidate).exists():
            return candidate
    return ""


def _ask(prompt: str, default: str) -> str:
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        answer = ""
    return answer or default


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------
def cmd_init(args: argparse.Namespace) -> int:
    path = config_path(args.config)
    cfg = load_config(path)
    print("TabLens first-run setup")
    print(f"Config file: {path}\n")
    if args.non_interactive:
        cfg.setdefault("gp8_exe", detect_gp8())
        save_config(path, cfg)
        print("Non-interactive mode: kept existing values / defaults.")
        return 0
    cfg["toolchain_root"] = _ask("Toolchain root (this repository)", str(cfg["toolchain_root"]))
    cfg["workspace_root"] = _ask(
        "Workspace root for your tab projects (scans, crops, intermediates)",
        str(cfg["workspace_root"]),
    )
    cfg["output_dir"] = _ask("Where finished .gp files are delivered", str(cfg["output_dir"]))
    cfg["tabber"] = _ask(
        "Tabber credit shown on the score, e.g. 'Your Name w/ Gemini Neon'",
        str(cfg.get("tabber") or ""),
    )
    cfg["model"] = _ask("Default transcription/audit model name", str(cfg.get("model") or ""))
    gp8 = detect_gp8()
    cfg["gp8_exe"] = _ask("Guitar Pro 8 executable (blank if not installed)", str(cfg.get("gp8_exe") or gp8))
    save_config(path, cfg)
    print("\nNext steps:")
    print("  1) python tools/tablens_setup.py doctor")
    print("  2) python tools/tablens_setup.py bootstrap-template --from <seed.gp>")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    path = config_path(args.config)
    cfg = load_config(path)
    print(f"Config file: {path} ({'exists' if path.is_file() else 'not created yet'})")
    for key in CONFIG_KEYS:
        print(f"  {key}: {cfg.get(key)}")
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    path = config_path(args.config)
    cfg = load_config(path)
    if args.key not in CONFIG_KEYS:
        print(f"Unknown key '{args.key}'. Known keys: {', '.join(CONFIG_KEYS)}")
        return 2
    cfg[args.key] = args.value
    save_config(path, cfg)
    return 0


def cmd_bootstrap_template(args: argparse.Namespace) -> int:
    seed = pathlib.Path(args.seed).expanduser().resolve()
    if not seed.is_file():
        print(f"Seed .gp not found: {seed}")
        return 2
    out_dir = pathlib.Path(args.out or (REPO_ROOT / "src" / "gp_builder" / "template"))
    out_dir.mkdir(parents=True, exist_ok=True)
    extracted = 0
    with zipfile.ZipFile(seed) as zf:
        for name in zf.namelist():
            if name.endswith("/"):
                continue
            if name == "Content/score.gpif":
                continue  # generated content, never part of the template
            if name.lower().endswith(".gps"):
                continue  # plain-text stylesheet, not part of a .gp archive
            target = out_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(name))
            extracted += 1
    print(f"Extracted {extracted} template file(s) into {out_dir}")
    if args.style_gps:
        style_src = pathlib.Path(args.style_gps).expanduser()
        if style_src.is_file():
            shutil.copy2(style_src, out_dir / style_src.name)
            print(f"Copied reference stylesheet {style_src.name} into {out_dir}")
        else:
            print(f"Style sheet not found, skipped: {style_src}")
    print("Done. Scores compiled from now on inherit this Guitar Pro 8 template.")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    path = config_path(args.config)
    cfg = load_config(path)
    strict = bool(getattr(args, "strict", False))
    required_ok = True
    optional_ok = True

    print("TabLens doctor")
    print(f"  python        : {sys.version.split()[0]}  ({platform.system()} {platform.machine()})")
    if sys.version_info < (3, 12):
        print("  [!!] Python 3.12+ is required")
        required_ok = False
    else:
        print("  [ok] Python >= 3.12")

    for mod in ("PIL", "numpy"):
        try:
            __import__(mod)
            print(f"  [ok] python package {mod} (required)")
        except Exception:
            print(f"  [!!] python package {mod} not installed (required: pip install pillow numpy)")
            required_ok = False

    try:
        __import__("fitz")
        print("  [ok] python package fitz (optional)")
    except Exception:
        print("  [--] python package fitz (PyMuPDF) not installed (optional: only needed for PDF input and book rebuild)")
        optional_ok = False

    node = shutil.which("node")
    if node:
        print(f"  [ok] node {node} (required)")
        nm = REPO_ROOT / "tools" / "alphatab_verify" / "node_modules"
        if nm.is_dir():
            print("  [ok] alphaTab / resvg node modules installed (required)")
        else:
            print("  [!!] node modules missing (required: run 'npm ci' in tools/alphatab_verify)")
            required_ok = False
    else:
        print("  [!!] node not found (required for the headless .gp verifier/renderer)")
        required_ok = False

    template = REPO_ROOT / "src" / "gp_builder" / "template"
    if template.is_dir():
        print("  [ok] Guitar Pro 8 template bootstrapped (required)")
    else:
        print("  [!!] template missing (required: run 'bootstrap-template --from <seed.gp>')")
        required_ok = False

    gp8 = str(cfg.get("gp8_exe") or "") or detect_gp8()
    if gp8 and pathlib.Path(gp8).exists():
        print(f"  [ok] Guitar Pro 8: {gp8} (optional)")
    else:
        print("  [--] Guitar Pro 8 not found (optional for headless runs; Stage 5 ground-truth verification needs it)")
        optional_ok = False

    if path.is_file():
        print(f"  [ok] config: {path} (optional)")
    else:
        print(f"  [--] config: {path} (optional: not created yet - run init)")
        optional_ok = False

    if not required_ok:
        print("\nResult: FAILED — required dependencies are missing (see [!!])")
        return 1
    if not optional_ok:
        if strict:
            print("\nResult: FAILED (--strict) — optional checks are missing (see [--])")
            return 1
        print("\nResult: OK — all required checks passed; some optional checks are missing (see [--])")
        return 0
    print("\nResult: OK — all required and optional checks passed")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TabLens setup helper")
    parser.add_argument("--config", default=None, help="Config file path (default: ./tablens.config.json or ~/.tablens/config.json)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Interactive first-run setup")
    p_init.add_argument("--non-interactive", action="store_true")
    p_init.set_defaults(func=cmd_init)

    p_show = sub.add_parser("show", help="Print the resolved configuration")
    p_show.set_defaults(func=cmd_show)

    p_set = sub.add_parser("set", help="Set a single configuration value")
    p_set.add_argument("key")
    p_set.add_argument("value")
    p_set.set_defaults(func=cmd_set)

    p_boot = sub.add_parser("bootstrap-template", help="Extract the Guitar Pro 8 template from a .gp you saved")
    p_boot.add_argument("--from", dest="seed", required=True, help="Path to a .gp file saved by Guitar Pro 8")
    p_boot.add_argument("--out", default=None, help="Target template directory")
    p_boot.add_argument("--style-gps", default=None, help="Optional path to your own .gps stylesheet (reference copy)")
    p_boot.set_defaults(func=cmd_bootstrap_template)

    p_doc = sub.add_parser("doctor", help="Check the local environment")
    p_doc.add_argument("--strict", action="store_true", help="Also fail (exit 1) if optional checks are missing")
    p_doc.set_defaults(func=cmd_doctor)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
