# Third-Party Notices / 第三方声明

TabLens (this repository) contains only its own original code. It **uses** the third-party
components listed below; none of them are vendored into this repository.

TabLens（本仓库）只包含自有代码，以下第三方组件均为**依赖引用**，未随仓库分发。

TabLens's own code — Copyright (c) 2026 TabLens contributors — is licensed under
**MITNC-1.1** (`LicenseRef-MITNC-1.1`; see [LICENSE](LICENSE) and
https://github.com/the-shop/mitnc). The third-party components below keep their
own licences; MITNC-1.1 applies only to TabLens's own work and never strips
upstream notices.

TabLens 自有代码——版权所有 © 2026 TabLens contributors——以 **MITNC-1.1** 发布
（见 [LICENSE](LICENSE) 与 https://github.com/the-shop/mitnc）。以下第三方组件
保持各自许可；MITNC-1.1 仅适用于 TabLens 自有代码，不替代任何上游声明。

---

## Runtime dependencies / 运行时依赖

### Python

| Package | Role in TabLens | Licence | Upstream |
|---|---|---|---|
| **Pillow** | image I/O, cropping, upscaling of score pages and guided crops | MIT-CMU | https://python-pillow.org/ |
| **NumPy** | ink masks / blob analysis in the deterministic TAB string auditor (`src/pdf_tools/tab_string_guard.py`) | BSD-3-Clause (bundled third-party licences) | https://numpy.org/ |
| **PyMuPDF** *(optional)* | PDF page rasterisation and pure-vector book composition (`render_pages.py`, `rebuild_book_pdf.py`) | **AGPL-3.0 OR Artifex Commercial License** | https://pymupdf.readthedocs.io/ |

**PyMuPDF / AGPL note** — PyMuPDF is dual-licensed under the GNU AGPL v3 or an Artifex commercial
licence. It is **optional**: it is only required for PDF *input* and for the optional book rebuild;
image input works without it. It is not bundled here — users install it themselves and are
responsible for complying with the AGPL (or obtaining a commercial licence) in their own
distribution. If a permissive licence is required, replace the rasterisation step with a
permissively licensed renderer such as `pypdfium2` or Poppler's `pdftoppm`.

### Node.js

| Package | Role in TabLens | Licence | Upstream |
|---|---|---|---|
| **@coderline/alphaTab** | parses the compiled `.gp` and renders it to SVG/PNG for the headless round-trip check (`tools/alphatab_verify/verify_render.mjs`) | **MPL-2.0** | https://www.alphaTab.com/ · https://github.com/CoderLine/alphaTab |
| **@resvg/resvg-js** | SVG → PNG rasterisation for the headless renderer | **MPL-2.0** | https://github.com/yisibl/resvg-js |

Both packages are installed from npm and are used **unmodified**. Their own source, licence files
and notices ship inside the installed npm packages. MPL-2.0 is a file-level copyleft licence: it
requires modifications *to those files* to be published under MPL — we make none, so the obligation
for this project is limited to preserving the notices that come with the packages.

### Runtime

| Component | Role | Licence |
|---|---|---|
| **Node.js** | runtime for the headless verifier/renderer | MIT (Node.js) + bundled third-party notices |

---

## External applications (not redistributed) / 外部应用（不分发）

| Product | Role | Note |
|---|---|---|
| **Guitar Pro 8** (Arobas Music) | the **target format** and the Stage-5 ground-truth application | Proprietary, commercial software. **No Guitar Pro binaries, score-view templates or stylesheet binaries are included in this repository.** They are extracted from the user's own installation at setup time via `python tools/tablens_setup.py bootstrap-template --from <seed.gp>` and stored in the git-ignored folder `src/gp_builder/template/`. The GP8 file format behaviour documented in `src/gp_builder/GP8_SCHEMA.md` was determined by reverse engineering and by live testing against the user's own licensed copy. |
| **Guitar Pro 8 stylesheets (`.gps`)** | optional user stylesheet applied to generated scores | Proprietary/user-owned; not included. Apply your own in Guitar Pro 8, then re-run the bootstrap step. |

---

## Fonts / 字体

TabLens does **not** embed or redistribute any font. Guitar Pro 8 renders generated scores with the
fonts installed on the user's machine. The original private workflow used a CJK display font for
headers; the public project keeps this configurable and ships no font files.

---

## Content / 内容

No scanned tab book, page image, audio file or other third-party content is included in this
repository. The only fixture is `tests/smoke_fingerstyle.json`, a synthetic score written for the
unit tests.

---

## Attribution summary / 致谢速览

- **alphaTab** — © CoderLine — MPL-2.0 — used for headless `.gp` verification/rendering.
- **resvg-js** — © Yisib — MPL-2.0 — used for SVG → PNG rasterisation.
- **Pillow** — © Python Software Foundation / contributors — MIT-CMU.
- **NumPy** — © NumPy developers — BSD-3-Clause.
- **PyMuPDF** — © Artifex Software — AGPL-3.0 / commercial.
- **Guitar Pro 8** — © Arobas Music — proprietary; not redistributed.

TabLens is an independent project and is not affiliated with, endorsed by, or sponsored by
Arobas Music, CoderLine, Yisib, the Python Software Foundation or the NumPy project.
