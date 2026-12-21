# TabLens

**EN:** TabLens: An AI Agent skill that converts guitar tab images and PDFs into Guitar Pro files.
**中文：** TabLens：基于视觉 AI 的吉他谱（图片/PDF）转 Guitar Pro 自动化 Skill。

Turn scanned or photographed guitar tablature into genuine, playable **Guitar Pro 8 (`.gp`)** files —
verified mechanically, not just "looks about right".

- **EN:** Converts guitar tab **PDFs and images** into native Guitar Pro 8 scores, with a deterministic
  CV string audit, a headless round-trip renderer and real Guitar Pro 8 ground-truth verification.
- **中文：** 把吉他谱 **PDF 与图片**转成原生 Guitar Pro 8 曲谱，配套确定性弦位审计、无头渲染复核，
  以及真机 Guitar Pro 8 终验。

> Tested with both PDF and image input. · 已用 PDF 与图片两种输入实测通过。
> Tested models: **Gemini Neon**, **MiniMax M3.1 Flash** · Tested app: **Guitar Pro 8 v8.0.0**

---

## Table of contents / 目录

- [What makes TabLens different / 核心差异](#what-makes-tablens-different--核心差异)
- [Quick start / 快速开始](#quick-start--快速开始)
- [How the workflow runs / 工作流](#how-the-workflow-runs--工作流)
- [Model selection notes / 模型选择注意事项](#model-selection-notes--模型选择注意事项)
- [Dependencies & environment / 依赖与环境](#dependencies--environment--依赖与环境)
- [Does testing need Computer Use? / 测试是否需要 Computer Use](#does-testing-need-computer-use--测试是否需要-computer-use)
- [Third-party projects & licences / 第三方项目与许可](#third-party-projects--licences--第三方项目与许可)
- [Tested environments / 已测试环境](#tested-environments--已测试环境)
- [Repository layout / 仓库结构](#repository-layout--仓库结构)
- [Limitations / 已知限制](#limitations--已知限制)
- [Copyright & licence / 版权与许可](#copyright--licence--版权与许可)

---

## What makes TabLens different / 核心差异

Most "AI tab transcription" output is a best guess. TabLens wraps the model in **three mechanical
gates** that decide whether a score is actually correct:

1. **Color-coded guided crops + deterministic CV string audit**
   Each grand-staff system is sliced losslessly and re-rendered with a colour per guitar string
   (1 = red … 6 = purple) plus bold string numbers. A pixel-level auditor then compares the
   score's per-measure, per-string ink occupancy against the source image and reports
   `HIGH / MEDIUM / SHIFT` mismatches. A score may not ship with anything but
   `0 HIGH / 0 MEDIUM / 0 SHIFT`.

2. **Headless round-trip render + visual diff**
   The compiled `.gp` is parsed and rendered back to per-system PNGs by
   [alphaTab](https://www.alphaTab.com/) and compared, system by system, against the guided crops.

3. **Real Guitar Pro 8 ground truth**
   The file is opened in Guitar Pro 8, `F4` (Check Bar Duration) must report every bar filled, and
   harmonics / `8va` / slides / grace notes / fermatas are inspected in the app itself — because
   alphaTab cannot see GP8-specific harmonic pitch bugs.

Plus a set of hard-won notation rules (see [`SKILL.md`](SKILL.md)) that encode what the printed book
actually means: `CIV` barre spans, artificial-harmonic physics, capo-relative TAB, `A.H.` encoding,
Hammer/Pull slurs vs ties, and multi-bar markings that GP8 cannot draw as a spanning rule.

大多数「AI 转谱」的结果只是猜测。TabLens 把模型包在**三道机械关卡**里，由机器而不是感觉决定对错：
① 彩色 1–6 弦引导图 + 确定性 CV 弦位审计；② alphaTab 无头回环渲染逐行比对；③ 真机 Guitar Pro 8 验收。
再加上 `SKILL.md` 里沉淀的记谱规则（CIV 横按分段、泛音物理、变调夹、H/P 与延音线区分、
GP8 画不出的跨小节标记该怎么处理等）。

---

## Quick start / 快速开始

### 1. Get the code / 获取代码

```bash
git clone https://github.com/lj5409/TabLens.git
cd TabLens
```

### 2. Install the toolchain / 安装工具链

```bash
python -m venv .venv
.venv/Scripts/pip install pillow numpy pymupdf       # Windows
# .venv/bin/pip install pillow numpy pymupdf        # macOS / Linux
npm install --prefix tools/alphatab_verify          # alphaTab + resvg (headless renderer)
```

`pymupdf` is only needed for **PDF input** and for the optional book rebuild; image input works
without it. / `pymupdf` 仅 PDF 输入与整书重建需要，纯图片输入可不装。

### 3. Register the skill with your agent / 把技能装进你的 Agent

| Agent | Destination |
|---|---|
| Claude Code | `~/.claude/skills/tablens/SKILL.md` |
| Codex / Cursor / generic `.agents` agents | `~/.agents/skills/tablens/SKILL.md` |
| Gemini CLI / Antigravity | `~/.gemini/skills/tablens/SKILL.md` |
| Orca bot | `<bot home>/skills/tablens/SKILL.md` |

Copy this repository's `SKILL.md` into that folder (keep the name `SKILL.md`; the `name:` field inside
may stay `pdf-guitarpro` or be renamed to `tablens`).

### 4. First-run setup / 首次运行配置

The skill never hardcodes your paths or your name. On first run it asks for them once and stores
them in **your own** config file (`./tablens.config.json` or `~/.tablens/config.json`):

```bash
python tools/tablens_setup.py init      # interactive: paths, workspace, output dir, tabber credit, model, GP8 exe
python tools/tablens_setup.py show     # print resolved config
python tools/tablens_setup.py doctor   # check python/node/GP8/template status
```

**EN:** the agent should ask the user for these values and never hardcode them.
**中文：** 这些信息由使用者首次运行时提供并存入他自己的配置文件，技能本体不含任何本地隐私。

### 5. Bootstrap the Guitar Pro 8 template / 生成 Guitar Pro 8 模板

```bash
# In Guitar Pro 8: create a new empty score and save it as seed.gp, then:
python tools/tablens_setup.py bootstrap-template --from /path/to/seed.gp
```

The compiler needs Guitar Pro 8's score-view/stylesheet binaries to produce a `.gp` that the app
opens cleanly. They are extracted **from your own install** and are **not** redistributed with this
repository (see [Licences](#third-party-projects--licences--第三方项目与许可)).

### 6. Use the skill / 使用技能

Ask your agent for the job, e.g. *"Convert these tab scans into Guitar Pro files"* — the skill
describes the full six-stage workflow (indexing → guided crops → transcription → mechanical diff →
assembly + CV audit → real GP8 verification) and the toolchain performs the rest.

---

## How the workflow runs / 工作流

| Stage | What happens | Tool |
|---|---|---|
| 1 Index & slice | Inspect the PDF/image, split every grand staff (staff + TAB) into lossless PNGs, generate colour-coded `1–6` guided PNGs, record tuning/capo/key/bar map | `src/pdf_tools/inspect_pdf.py`, `render_pages.py`, `slice_systems.py`, `tab_string_guard.py guide` |
| 2 Transcribe | Read the guided crops with a high-precision vision model, cross-check every TAB digit against the staff notehead, encode technique (H/P, slides, bends, harmonics, `8va`, grace notes, `CIV`) | agent + `src/gp_builder/schema.json` |
| 3 Diff per chunk | Validate rhythm math, compile, render back to PNG, compare against the guided crops until zero differences | `src.gp_builder validate/build`, `tools/alphatab_verify/verify_render.mjs` |
| 4 Assemble & audit | Merge chunks, validate, run the deterministic CV string audit until `0 HIGH / 0 MEDIUM / 0 SHIFT`, harmonise repeated sections | `src/gp_builder/assemble.py`, `tab_string_guard.py audit` |
| 5 Ground truth | Open in Guitar Pro 8, `F4` bar-duration check, visually verify every special technique, export a PDF proof, close cleanly | Guitar Pro 8 (GUI) |
| 6 Optional book rebuild | Replace scanned score pages with vector GP8 pages while keeping the book's page count, covers, TOC and bookmarks | `src/pdf_tools/rebuild_book_pdf.py` |

---

## Model selection notes / 模型选择注意事项

**The model reads the score; the gates decide whether it was right.**
模型负责「读」，三道关卡负责「判对错」。

- **Use the highest-precision vision model you have.** A 752-bar benchmark on a published fingerstyle
  book measured a **9.39 %** TAB string-row shift rate for a medium-effort Gemini model versus
  **0.31 %** for a flagship high-precision model (~**30× worse**), and the weaker model repeatedly
  failed to notice its own ±1 line vertical offset during visual self-diffing.
  **EN:** never downgrade to a medium/low-effort model for 6-line TAB reading.
  **中文：** 六线谱识别绝不使用中低精度模型，实测串行错位率相差约 30 倍。
- **Validated models:** `Gemini Neon` (reference) and `MiniMax M3.1 Flash` — the latter produced a
  **note-for-note identical** result to the former on a 94-bar score (two independent transcriptions
  agreed on 100 % of strings, frets and rhythms).
- **Do not trust the model's self-review alone.** Keep the CV audit and the rendered diff; they are
  model-independent.
- **Resolution matters.** Digits of `3/8`, `5/6`, `1/4/7` and diamond harmonic heads are small.
  Vector PDFs should be rendered at ≥ 300 DPI; for 1280 px-wide page scans, zoom in per bar.
- **If your agent cannot drive a GUI**, say so and mark the delivery as *not ground-truth verified in
  Guitar Pro 8* instead of implying the check happened.

---

## Dependencies & environment / 依赖与环境

| Requirement | Why | Notes |
|---|---|---|
| Python ≥ 3.12 (3.14 tested) | validator + GP8 compiler (stdlib only), slicer, CV auditor | `pillow`, `numpy`, `pymupdf` |
| Node.js (18+ tested) | headless `.gp` round-trip check & PNG rendering | `npm install` in `tools/alphatab_verify` |
| Guitar Pro 8 (Windows) | **Stage 5 ground truth**, template source, vector PDF export | proprietary, not bundled |
| A vision-capable agent | Stage 2 transcription & visual diff | any high-precision model works |

---

## Does testing need Computer Use? / 测试是否需要 Computer Use

**Yes for Stage 5 — the real Guitar Pro 8 check needs GUI automation.**
**是的，Stage 5 需要 Computer Use（或等价的 GUI 自动化能力）。**

- Stage 1–4 (slicing, guided crops, transcription, validation, CV audit, alphaTab render) are
  **fully headless** — pure CLI, no GUI, no screenshots.
- Stage 5 opens Guitar Pro 8 (`--open "<file>"`), presses `F4` and reads the result
  (`检验完成，全部小节已填满。`), optionally exports a PDF proof and closes the app. That needs
  keyboard/screenshot control of a desktop app.
- The shipped unit tests (`python -m unittest discover -s tests -v`) are headless and need no GUI.

---

## Third-party projects & licences / 第三方项目与许可

This repository contains **our own** code (MIT, see [LICENSE](LICENSE)). It builds on the following
third-party projects, which stay under their own licences and are **not** vendored here:

| Project | Role | Licence |
|---|---|---|
| [alphaTab](https://www.alphaTab.com/) (`@coderline/alphaTab`) | headless `.gp` parsing + score rendering used by `verify_render.mjs` | **MPL-2.0** (file-level copyleft) |
| [resvg-js](https://github.com/yisibl/resvg-js) (`@resvg/resvg-js`) | SVG → PNG rasterisation for the headless renderer | **MPL-2.0** |
| [Pillow](https://python-pillow.org/) | image I/O, cropping, upscaling | MIT-CMU |
| [NumPy](https://numpy.org/) | ink masks in the CV string auditor | BSD-3-Clause |
| [PyMuPDF](https://pymupdf.readthedocs.io/) | PDF page rendering & vector book composition | **AGPL-3.0 or Artifex Commercial** — see note |
| [Guitar Pro 8](https://www.arobasmusic.com/) | target application + ground truth (proprietary) | proprietary, **not redistributed** |
| Node.js, npm | runtime for the headless verifier | MIT / respective |

**Notes**

- **alphaTab / resvg are MPL-2.0.** They are installed from npm and used as unmodified libraries;
  their source and licence files ship with the npm packages. MPL requires that modifications to
  those files themselves be published — we make none, so the obligation is minimal.
- **PyMuPDF is AGPL-3.0** (or commercial). It is an optional dependency used only for PDF input and
  the optional book rebuild; it is not vendored into this repository. If your project needs a
  permissive licence, use the Artifex commercial licence or swap the PDF rasterisation step for
  a permissively licensed renderer (`pypdfium2`, Poppler `pdftoppm`, …).
- **Guitar Pro 8 is proprietary.** This repository contains **no** Guitar Pro binaries: the score
  template and stylesheet binaries are extracted from *your own* installation at setup time
  (`bootstrap-template`) and live in the git-ignored `src/gp_builder/template/` folder.
  The personal stylesheet used in the original private workflow is a **user** asset and is
  not part of this project.
- Full attribution details: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

## Tested environments / 已测试环境

| Component | Version tested |
|---|---|
| OS | Windows 11 (x64) |
| Python | 3.14 (stdlib-only compiler; Pillow 13, NumPy 2.5, PyMuPDF 2.3) |
| Node.js | 18+ with `@coderline/alphaTab` 1.9 and `@resvg/resvg-js` 2.6 |
| Guitar Pro 8 | **v8.0.0 (Build 18)** — all GPIF quirks were verified live in this version |
| Vision models | **Gemini Neon**, **MiniMax M3.1 Flash** (identical results) |
| Input | scanned **PDF** pages and **PNG/JPG images** (both validated) |
| Output | native `.gp` (Guitar Pro 8), optional pure-vector PDF book |

> If you use a different Guitar Pro 8 version, re-verify the GPIF quirks documented in
> [`src/gp_builder/GP8_SCHEMA.md`](src/gp_builder/GP8_SCHEMA.md) before trusting them.

---

## Repository layout / 仓库结构

```
TabLens/
├── SKILL.md                       # the agent skill (portable, no local paths)
├── README.md                      # this file (bilingual)
├── THIRD_PARTY_NOTICES.md         # attribution & licence details
├── LICENSE                        # MIT for this project's own code
├── config/                        # example configuration
├── src/
│   ├── gp_builder/                # score schema, validator, native .gp compiler
│   │   ├── schema.json            # intermediate score format
│   │   ├── compiler.py            # JSON  →  GPIF  →  .gp
│   │   ├── validator.py           # rhythm / notation validation
│   │   ├── assemble.py            # chunk merger
│   │   └── GP8_SCHEMA.md          # reverse-engineered GPIF notes + quirks
│   └── pdf_tools/                 # inspection, slicing, CV string guard, book rebuild
│       └── tab_string_guard.py    # guided crops + deterministic string audit
├── tools/
│   ├── tablens_setup.py           # init / show / set / bootstrap-template / doctor
│   └── alphatab_verify/           # headless .gp verifier & PNG renderer (Node)
└── tests/                         # headless unit tests + synthetic smoke score
```

---

## Limitations / 已知限制

- **Guitar Pro 8 is required for the last mile.** Without it, the CV audit and the alphaTab render
  are your only automatic checks — and alphaTab cannot validate GP8 harmonic pitches.
- **Very low-resolution scans** limit digit recognition; the CV auditor reports those as false
  positives rather than fixing them, so a human/agent must judge them.
- **Printed typos in books are faithfully reproduced** in some places and corrected in others —
  the skill asks for a decision on every staff-vs-TAB disagreement.
- **Language**: the workflow, schema and tooling are language-agnostic; the skill text is English.

---

## Copyright & licence / 版权与许可

- **This project's own code** (skill, compiler, validator, CV tools, setup helper, tests) is released
  under the **MIT** licence — see [LICENSE](LICENSE).
- **Third-party components keep their own licences** — see
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **Source material is the user's responsibility.** TabLens processes *your* scans; do not
  redistribute copyrighted tab books or the `.gp` files generated from them. The repository ships no
  scanned pages, no book content and no Guitar Pro binaries — only synthetic test fixtures.
- TabLens is not affiliated with or endorsed by Arobas Music, CoderLine or the resvg authors.

---

## Contributing / 贡献

Issues and pull requests are welcome. Please keep in mind:

- no absolute user paths, personal names, copyrighted content or proprietary binaries in the tree;
- new notation rules belong in `SKILL.md` (with the empirical evidence that produced them);
- run `python -m unittest discover -s tests -v` before opening a PR.
