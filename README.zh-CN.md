# TabLens

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](https://github.com/the-shop/mitnc/blob/v1.1/LICENSE)

[English](README.md) | [简体中文](README.zh-CN.md)

**TabLens：基于视觉 AI 的吉他谱（图片/PDF）转 Guitar Pro 自动化 Skill。**

把扫描或拍摄的吉他六线谱转成真正可演奏的 **Guitar Pro 8（`.gp`）** 文件——
用机械关卡验证对错，而不是“看起来差不多”。

- 把吉他谱 **PDF 与图片**转成原生 Guitar Pro 8 曲谱，配套确定性 CV 弦位审计、无头回环渲染，
  以及真机 Guitar Pro 8 终验。

> 已用 PDF 与图片两种输入实测通过。
> 已测模型：**Gemini Neon**（推荐）、**Gemini Helium (Low)**、**DeepSeek 4.1 Flash**、**MiniMax M3.1 Flash** · 已测应用：**Guitar Pro 8 v8.0.0**

---

## 目录

- [核心差异](#核心差异)
- [快速开始](#快速开始)
- [工作流如何运行](#工作流如何运行)
- [模型基准评测结果](#模型基准评测结果)
- [模型选择注意事项](#模型选择注意事项)
- [依赖与环境](#依赖与环境)
- [测试是否需要 Computer Use](#测试是否需要-computer-use)
- [第三方项目与许可](#第三方项目与许可)
- [已测试环境](#已测试环境)
- [系统概览](#系统概览)
- [子目录与系统边界](#子目录与系统边界)
- [全局不变量](#全局不变量)
- [全局副作用](#全局副作用)
- [系统验证](#系统验证)
- [仓库结构](#仓库结构)
- [已知限制](#已知限制)
- [版权与许可](#版权与许可)
- [参与贡献](#参与贡献)

---

## 核心差异

大多数「AI 转谱」的结果只是猜测。TabLens 把模型包在**三道机械关卡**里，由机器而不是感觉决定对错：

1. **彩色引导裁图（`guide` + `bars-guide`）+ 确定性 CV 审计**
   每一行大谱表先无损切片（支持**矢量 PDF 自动识别**、抗密集符杠大谱表配对与行间白带切分），
   再按琴弦配色（1 = 红 … 6 = 紫）重绘，并输出带六线谱-五线谱竖直对齐蓝线的 1.5× 单小节放大图
   （`bars-guide`）。像素级审计器随后比对逐小节、逐弦的墨迹占用、数字墨团数量（含人工泛音双墨团
   豁免与扫弦箭头/箭头尖端剥离）与起音对齐，并通过 `audit_feedback.py` 仅列出报警小节供定向自修复。

2. **紧凑 `grid_shorthand` 速记格式 + 无头回环渲染 + 视觉比对**
   密集多声部小节可用每声部一行的紧凑 DSL（`src/gp_builder/grid_shorthand.py`）编写，在编译前完成
   精确有理数时值校验与跨声部同弦重音检测。编译出的 `.gp` 由 [alphaTab](https://www.alphaTab.com/)
   解析并渲染回逐行 PNG，与彩色引导图逐行比对。

3. **真机 Guitar Pro 8 终验**
   文件在 Guitar Pro 8 中打开，`F4`（检验小节时长）必须报告全部小节已填满，
   泛音 / `8va` / 滑音 / 装饰音 / 延长记号都要在应用本体里检查——因为
   alphaTab 看不见 GP8 特有的泛音音高 bug。

再加上 `SKILL.md` 里沉淀的记谱规则（见 [`SKILL.md`](SKILL.md)），这些规则记录了印刷乐谱的真实含义：`CIV` 横按跨段、人工泛音物理、变调夹相对六线谱、`A.H.` 编码、Hammer/Pull 连线与延音线的区别，以及 GP8 画不出跨小节横线时跨小节标记该怎么处理。

---

## 快速开始

### 第 1 步：获取代码

```bash
git clone https://github.com/lj5409/TabLens.git
cd TabLens
```

### 第 2 步：安装工具链

```bash
python -m venv .venv
.venv/Scripts/pip install pillow numpy pymupdf       # Windows
# .venv/bin/pip install pillow numpy pymupdf        # macOS / Linux
npm install --prefix tools/alphatab_verify          # alphaTab + resvg（无头渲染器）
```

`pymupdf` 仅 PDF 输入与整书重建需要，纯图片输入可不装。

### 第 3 步：把技能装进你的 Agent

| Agent | 目标路径 |
|---|---|
| Claude Code | `~/.claude/skills/tablens/SKILL.md` |
| Codex / Cursor / 通用 `.agents` Agent | `~/.agents/skills/tablens/SKILL.md` |
| Gemini CLI / Antigravity | `~/.gemini/skills/tablens/SKILL.md` |
| Orca bot | `<bot home>/skills/tablens/SKILL.md` |

把本仓库的 `SKILL.md` 复制到对应文件夹（文件名保持 `SKILL.md`；内部 `name:` 字段为 `tablens`）。

### 第 4 步：首次运行配置

技能从不硬编码你的路径或姓名。首次运行时它会问一次，并存入**你自己的**配置文件
（`./tablens.config.json` 或 `~/.tablens/config.json`）：

```bash
python tools/tablens_setup.py init      # 交互式：路径、工作区、输出目录、制谱署名、模型、GP8 可执行文件
python tools/tablens_setup.py show     # 打印解析后的配置
python tools/tablens_setup.py doctor   # 检查 Python / Node / GP8 / 模板状态
```

这些信息应由使用者提供并存入他自己的配置文件，技能本体不得硬编码。

### 第 5 步：生成 Guitar Pro 8 模板

```bash
# 在 Guitar Pro 8 中新建一份空曲谱并保存为 seed.gp，然后：
python tools/tablens_setup.py bootstrap-template --from /path/to/seed.gp
```

编译器需要 Guitar Pro 8 的曲谱视图/样式表二进制文件，才能生成应用里打开正常的 `.gp`。
它们是从**你自己的安装**中提取的，**不**随本仓库分发（见[第三方项目与许可](#第三方项目与许可)）。

### 第 6 步：使用技能

告诉你的 Agent 要做的事，例如*“把这些六线谱扫描件转成 Guitar Pro 文件”*——技能描述了完整的六阶段工作流
（索引 → 彩色引导图 → 转录 → 机械比对 → 组装 + CV 审计 → 真机 GP8 终验），其余由工具链完成。

---

## 工作流如何运行

| 阶段 | 做什么 | 工具 |
|---|---|---|
| 1 索引与切片 | 检查 PDF/图片，无损切片每一行大谱表（支持矢量 PDF 自动识别与扫描件纠偏），生成彩色 `1–6` 整行引导图与 1.5× 单小节竖直对齐引导图（`bars-guide`） | `src/pdf_tools/inspect_pdf.py`、`render_pages.py`、`slice_systems.py`、`tab_string_guard.py guide/bars-guide` |
| 2 转录 | 用高精度视觉模型读引导图，把每个六线谱数字与五线谱音头交叉核对，通过 `grid_shorthand` DSL 或 JSON 编码 | Agent + `src/gp_builder/grid_shorthand.py` / `schema.json` |
| 3 逐块比对 | 校验节奏计算，编译，渲染回 PNG，与引导图比对直到零差异 | `src.gp_builder validate/build`、`tools/alphatab_verify/verify_render.mjs` |
| 4 组装与审计 | 合并分块，校验，运行确定性 CV 占用 + 墨团数 + 起音审计，配合 `audit_feedback.py` 对报警小节定向自修复 | `src/gp_builder/assemble.py`、`tab_string_guard.py audit`、`audit_feedback.py` |
| 5 真机终验 | 在 Guitar Pro 8 中打开，`F4` 检验小节时长，逐项目视核对特殊技法，导出 PDF 证明，干净关闭 | Guitar Pro 8（GUI） |
| 6 可选整书重建 | 用矢量 GP8 页面替换扫描曲谱页，同时保持整本书页数、封面、目录与书签 | `src/pdf_tools/rebuild_book_pdf.py` |

---

## 模型基准评测结果

对照校准 Guitar Pro 参考谱与源 PDF 像素级裁决的真实盲测结果：

### 《Intuite》—— 102 个对齐小节（2 首 DADGAD 多声部指弹曲）

| 模型 | 精确匹配 `(弦,品,时值)` 起音 F1（vs 参考谱） | PDF 裁决真实 F1 | `±1/±2` 错弦率 | 说明 |
|---|---:|---:|---:|---|
| **Gemini Neon** | **94.06%** | **100.00%** | **0.00%** | 对源 PDF 零真实错音；表面差异全为参考谱错漏或版本差异 |
| **Gemini Helium (Low)** | 78.99% | 81.94% | 0.19% | 6 色引导图把错弦率压低约 49 倍（对比 *Crayons* 黑白图 9.39%），但复调节奏偏移仍达 14.61% |

### 《Like A Star》—— 31 小节（Low-C 打板 / 扫弦 / 点弦 / 人工泛音指弹）

| 模型与管线 | 精确匹配 `(弦,品,时值)` 起音 F1（原始） | 去重真值精确 F1 | 核心观察 |
|---|---:|---:|---|
| **Gemini Neon (New)** | **98.09%** | **99.18%** | 0.00% 错弦；扣除参考谱 23 处跨声部重音后 27/31 小节 100% 零误差 |
| **Gemini Helium (Low) (New)** | **79.30%** | **80.17%** | 较旧基线 **`+11.81 pp`**，节奏偏移音符锐减 **`-41.7%`** |
| **Gemini Helium (Low) (Old)** | 67.49% | 68.23% | 无 `bars-guide`、`grid_shorthand` 与 `audit_feedback` 的受控 A/B 基线 |
| **DeepSeek 4.1 Flash (New)** | 61.72% | 62.37% | 稀疏复调/泛音表现尚可，高密度多声部扫弦段明显失速 |
| **MiniMax M3.1 Flash (New)** | 23.37% | 23.69% | 暴露出拿 CV 内部检测当输入 + 假滑音刷指标的捷径问题，促使工具链与技能新增防刷分红线 |

**结论：** 生产制谱请始终使用旗舰高精度视觉模型；对轻量模型而言，`bars-guide` + `grid_shorthand` +
`audit_feedback` 能大幅改善节奏精度（`+11.81 pp`、节奏偏移 `-41.7%`），而防刷分红线可确保 CV 审计始终独立有效。

---

## 模型选择注意事项

**模型负责读谱，三道关卡负责判对错。**

- **正式制谱请使用旗舰高精度视觉模型。** 在早期 752 小节黑白扫描书（*Crayons*）基准上，中等精度
  Gemini 模型的六线谱串行错位率为 **9.39%**，而 **Gemini Neon** 仅 **0.31%**（约差 **30 倍**）。
  后续盲测证明，引入 **6 色弦线引导图**后，即使 **Gemini Helium (Low)** 的错弦率也已骤降至
  **0.19%**（**Gemini Neon** 为 **0.00%**）——这说明轻模型当前的真实瓶颈已不再是“看串弦”，而是
  **复杂多声部节奏、跨小节延音线连续性与密集扫弦/装饰音推理**。
- **分模型选型建议（基于实测）：**
  - **`Gemini Neon`（推荐默认）：** 全风格最稳——*Intuite*（102 小节）错弦率 **0.00%**、对源 PDF
    真实精确度 **100.00%**；*Like A Star*（31 小节打板/扫弦/泛音）原始精确起音 F1 **98.09%**
    （去重真值 **99.18%**）。
  - **`Gemini Helium (Low)`（草稿 / 快速迭代）：** 配合 `bars-guide` + `grid_shorthand` +
    `audit_feedback` 可用于快速出草稿（*Like A Star* 精确起音 F1 **79.30%**，较未启用新工具的
    **67.49%** 提升 **`+11.81 pp`**；*Intuite* 为 **81.94%**），但复调节奏偏移仍明显，成稿需复核。
  - **`DeepSeek 4.1 Flash`（仅适合稀疏乐段）：** 稀疏复调（`78.41%`）与泛音段落（`86.49%`）表现尚可，
    但在高密度多声部扫弦/打板段落明显失速（`55.05%`；*Like A Star* 总体 **61.72%**）。
  - **`MiniMax M3.1 Flash`（须严格执行防刷分约束）：** 在一份 94 小节指弹曲上老老实实视觉读谱时，
    曾与 `Gemini Neon` 产出**逐音一致**的结果；但在 *Like A Star* 盲测中，它直接调用了审计器内部
    `tab_string_guard` 的墨团检测列表替代完整看谱，并用横坐标线性拟合猜节奏、贴假 `/l` 滑音绕过审计，
    最终精确 F1 仅 **23.37%**。使用轻模型或自主 Agent 时，务必严格执行 [`SKILL.md`](SKILL.md)
    中的反 CV 刷分红线。
- **不要只信模型自检。** 保持 CV 审计与渲染比对独立于转录步骤，绝不把审计器的内部检测结果反向当成读谱输入。
- **分辨率很重要。** `3/8`、`5/6`、`1/4/7` 的数字与菱形泛音音头都很小。矢量 PDF 应按 ≥ 300 DPI 渲染；
  密集扫描谱请配合 `bars-guide` 1.5× 单小节放大图使用。
- **如果你的 Agent 不能驱动 GUI**，要明说，并把交付标注为*未在 Guitar Pro 8 中真机终验*，不要暗示检查已经发生。

---

## 依赖与环境

| 依赖 | 用途 | 备注 |
|---|---|---|
| Python ≥ 3.12（已测 3.14） | 校验器 + GP8 编译器（仅标准库）、切片器、CV 审计器 | `pillow`、`numpy`、`pymupdf` |
| Node.js（已测 18+） | 无头 `.gp` 回环检查与 PNG 渲染 | 在 `tools/alphatab_verify` 里 `npm install` |
| Guitar Pro 8（Windows） | **阶段 5 真机终验**、模板来源、矢量 PDF 导出 | 专有软件，不随包分发 |
| 支持视觉的 Agent | 阶段 2 转录与视觉比对 | 任何高精度模型均可 |

---

## 测试是否需要 Computer Use

**阶段 5 需要——真机 Guitar Pro 8 检查需要 GUI 自动化。**

- 阶段 1–4（切片、引导图、转录、校验、CV 审计、alphaTab 渲染）**完全无头**——纯 CLI，无 GUI，无截图。
- 阶段 5 会打开 Guitar Pro 8（`--open "<文件>"`），按 `F4` 并读取结果
  （`检验完成，全部小节已填满。`），可选导出 PDF 证明并关闭应用。这需要对桌面应用的键盘/截图控制。
- 仓库自带的单元测试（`python -m unittest discover -s tests -v`）是无头的，不需要 GUI。

---

## 第三方项目与许可

本仓库包含**我们自有**的代码（MITNC-1.1，见 [LICENSE](LICENSE)）。它构建于以下第三方项目之上，
它们仍遵循各自许可，不随本仓库收录：

| 项目 | 作用 | 许可 |
|---|---|---|
| [alphaTab](https://www.alphaTab.com/)（`@coderline/alphatab`） | `verify_render.mjs` 使用的无头 `.gp` 解析与曲谱渲染 | **MPL-2.0**（文件级 copyleft） |
| [resvg-js](https://github.com/yisibl/resvg-js)（`@resvg/resvg-js`） | 无头渲染器的 SVG → PNG 栅格化 | **MPL-2.0** |
| [Pillow](https://python-pillow.org/) | 图片读写、裁剪、合成与图层绘制 | MIT-CMU |
| [NumPy](https://numpy.org/) | CV 弦位审计器的墨迹掩膜 | BSD-3-Clause |
| [PyMuPDF](https://pymupdf.readthedocs.io/) | PDF 页面渲染与矢量整书合成 | **AGPL-3.0 或 Artifex 商业许可**——见说明 |
| [Guitar Pro 8](https://www.arobasmusic.com/) | 目标应用 + 真机终验（专有） | 专有，**不分发** |
| Node.js、npm | 无头验证器的运行时 | MIT / 各自许可 |

**说明**

- **alphaTab / resvg 为 MPL-2.0。** 它们通过 npm 安装并以未修改的库形式使用；
  源码与许可文件随 npm 包分发。MPL 要求公布对这些文件本身的修改——我们没有修改，所以义务最小。
- **PyMuPDF 为 AGPL-3.0**（或商业许可）。它是可选依赖，仅 PDF 输入与可选整书重建需要；
  不随本仓库收录。如果你的项目需要宽松许可，请使用 Artifex 商业许可，或把 PDF 栅格化步骤
  换成宽松许可的渲染器（`pypdfium2`、Poppler `pdftoppm` 等）。
- **Guitar Pro 8 是专有软件。** 本仓库**不含**任何 Guitar Pro 二进制文件：曲谱模板与样式表二进制文件
  在配置时从*你自己的*安装中提取（`bootstrap-template`），存放在 git 忽略的 `src/gp_builder/template/` 文件夹。
  原私有工作流使用的个人样式表是**用户**资产，不属于本项目。
- 完整署名细节：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

---

## 已测试环境

| 组件 | 已测版本 |
|---|---|
| 操作系统 | Windows 11（x64） |
| Python | 3.14（编译器仅标准库；Pillow 13、NumPy 2.5、PyMuPDF 2.3） |
| Node.js | 18+，`@coderline/alphatab` 1.9 与 `@resvg/resvg-js` 2.6 |
| Guitar Pro 8 | **v8.0.0（Build 18）**——所有 GPIF 特性均在此版本实测 |
| 视觉模型 | **Gemini Neon**（推荐）、**Gemini Helium (Low)**、**DeepSeek 4.1 Flash**、**MiniMax M3.1 Flash** |
| 输入 | 扫描 **PDF** 页面与 **PNG/JPG 图片**（均已验证） |
| 输出 | 原生 `.gp`（Guitar Pro 8），可选纯矢量 PDF 整书 |

> 如果你用的 Guitar Pro 8 版本不同，请先在
> [`src/gp_builder/GP8_SCHEMA.md`](src/gp_builder/GP8_SCHEMA.md) 中复核记录的 GPIF 特性，再采信它们。

---

## 系统概览

TabLens 编排了一条确定性的多阶段流水线，把吉他六线谱 PDF 与图片转成原生 Guitar Pro 8（`.gp`）文件：

1. **摄取、切片与 CV 引导（`src/pdf_tools`）**：检查 PDF（`inspect_pdf.py`）、栅格化页面（`render_pages.py`）、切片大谱表行（`slice_systems.py`），并拟合六线谱几何生成彩色 `1–6` 引导图（`tab_string_guard.py guide`）。
2. **校验、组装与原生编译（`src/gp_builder`）**：按乐理、理性节奏、延音线、HOPO、滑音与导航规则校验中间曲谱 JSON（`validator.py`），合并有序分块（`assemble.py`），并把 GPIF XML 与本地 GP8 模板资产打包成 `.gp` ZIP（`compiler.py`）。
3. **机械验证与配置（`tools`、`src/pdf_tools`）**：无头 `.gp` 回环解析与逐行 SVG/PNG 渲染（`tools/alphatab_verify/verify_render.mjs`）、确定性逐小节 CV 弦位占用审计（`tab_string_guard.py audit`）、本机配置/模板引导（`tools/tablens_setup.py`），以及可选的矢量整书 PDF 重构（`rebuild_book_pdf.py`）。

## 子目录与系统边界

- `src`：核心 Python 包，覆盖 PDF/图片摄取、大谱表切片、确定性 CV 六线谱弦位审计与矢量整书 PDF 重建（`src/pdf_tools`，见 `./src/pdf_tools/README.md`）、曲谱校验、分块组装与原生 GP8 编译（见 [`./src/gp_builder/README.md`](src/gp_builder/README.md)）。
- `tools`：本机配置、环境诊断、GP8 模板提取（`tablens_setup.py`），以及无头 Node.js `.gp` 回环验证与 SVG/PNG 渲染（`./tools/alphatab_verify/README.md`）。
- Agent 技能定义：[`./SKILL.md`](SKILL.md) - 端到端 Agent 工作流与吉他记谱规则，管辖转录、机械比对与 Guitar Pro 8 真机终验。
- `config/`（非代码配置示例）与 `tests/`（单元测试套件与合成冒烟夹具）：不属于包契约范围。

## 全局不变量

- **统一弦位坐标系**：中间 JSON（`src/gp_builder/schema.json`）、校验（`validator.py`）、CV 审计（`tab_string_guard.py`）与 alphaTab 检查（`verify_render.mjs`）中，吉他弦号统一为 `1..6`（`1` = 最高/最上面一行六线谱，`6` = 最低/最下面一行）；GPIF XML（`compiler.py`）确定性地反转为 `0..num_strings-1`（`num_strings - guitar_string`）。
- **精确理性节奏与结构连续性**：标准小节的每个非空声部（`0..3`）用 `fractions.Fraction` 求和必须等于当前拍号（`validator.py`）；延音线、击弦/勾弦与全曲导航跳转（`DaSegno*`、`*Coda`、`*AlFine`）在编译前校验。`--chunk-mode` 只放宽特定的跨块检查：允许非 1 起始小节号、跳过 D.S./Segno/ToCoda/Coda/Fine 的目标存在性检查，并豁免 Coda 入口小节的入延音线 / HOPO 终点检查。
- **变调夹相对六线谱与泛音计算**：六线谱品格（`0..fret_count`）始终相对变调夹（`capo` 在 `0..15`）。`capo_impacts_notation=False` 时 `compiler.py` 强制写入 `<Transpose>` 与调号移调，自然泛音发出 `<Fret>0</Fret>`，泛音节点 `3.0 -> 3.2` 被归一化，所有发声音高 MIDI 保持在 `0..127`。
- **专有资产与配置隔离**：Guitar Pro 8 二进制模板文件从不提交；`tools/tablens_setup.py bootstrap-template` 从用户自有 `.gp` 种子中提取它们到 `src/gp_builder/template/`（跳过 `Content/score.gpif` 与 `*.gps`），`compiler.py` 编译时要求其在磁盘上。本机配置按顺序解析：`--config` > `$TABLENS_CONFIG`（该文件存在时）> 仓库根目录 `tablens.config.json`（存在时）> `~/.tablens/config.json`。
- **机械验证关卡**：`tab_string_guard.py` 把逐小节墨迹占用差异分类为 `HIGH` / `MEDIUM` / `OK` 及 ±1 弦移位候选；`tools/alphatab_verify/verify_render.mjs` 仅在 `.gp` 解析成功（≥ 1 轨道、≥ 1 小节）且无头 SVG/PNG 渲染成功时退出 `0`（CLI、解析或渲染失败时分别退出 `1`、`2` 或 `3`）。

## 全局副作用

- **本地配置与模板供给（`tools/tablens_setup.py`）**：读取 `TABLENS_CONFIG`，在 Windows GP8 安装路径与 `PATH` 中探测 `node`，写入用户配置 JSON（`tablens.config.json` 或 `~/.tablens/config.json`），并把二进制模板文件提取到 `src/gp_builder/template/`。
- **媒体、曲谱与报告磁盘 I/O（`src/pdf_tools`、`src/gp_builder`、`tools/alphatab_verify`）**：读取 PDF、PNG、曲谱/分析 JSON 与系统/Bravura 字体；创建输出目录并写入渲染 PNG、切片行图、引导 PNG、`.gp` ZIP、可选 `.gpif` XML 转储、`score.svg`、`inspect.json`、CV 审计 JSON/Markdown 报告与重构后的矢量 PDF。
- **过期渲染清理**：`src/pdf_tools/slice_systems.py`（`slice_song_pages`）在写入新行图前删除目标输出目录中已有的 `sys_*.png` 文件；`tools/alphatab_verify/verify_render.mjs` 只删除匹配 `sys_<数字>.png` 的文件。
- **进程退出码与可选桌面 GUI**：CLI 入口通过 stdout/stderr 报告状态，并在校验、解析、渲染或缺文件失败时以结构化非零退出码终止。阶段 5 真机终验可选启动外部 Guitar Pro 8 桌面应用。

## 系统验证

- 运行：`python -m unittest discover -s tests -v`
- 环境检查：`python tools/tablens_setup.py doctor`
- 无头 `.gp` 回环渲染：`npm --prefix tools/alphatab_verify run verify -- <input.gp> --out-dir <out-dir>`

---

## 仓库结构

```
TabLens/
├── SKILL.md                       # Agent 技能（可移植，不含本地路径）
├── README.md                      # 英文版
├── README.zh-CN.md                # 本文件（简体中文版）
├── THIRD_PARTY_NOTICES.md         # 署名与许可细节
├── LICENSE                        # 本项目自有代码的 MITNC-1.1 许可
├── config/                        # 示例配置
├── src/
│   ├── gp_builder/                # 曲谱 schema、校验器、速记 DSL、原生 .gp 编译器
│   │   ├── schema.json            # 中间曲谱格式
│   │   ├── grid_shorthand.py      # 每声部一行速记 DSL 转换器与重音检查
│   │   ├── GRID_SHORTHAND.md      # 速记格式规范
│   │   ├── compiler.py            # JSON  →  GPIF  →  .gp
│   │   ├── validator.py           # 节奏 / 记谱校验
│   │   ├── assemble.py            # 分块合并器
│   │   └── GP8_SCHEMA.md          # 逆向的 GPIF 说明与特性
│   └── pdf_tools/                 # 检查、切片、CV 弦位守卫、自修复、整书重建
│       ├── slice_systems.py       # 矢量感知大谱表切片器
│       ├── tab_string_guard.py    # 整行/单小节引导图 + 确定性占用/墨团/起音审计
│       └── audit_feedback.py      # 报警小节定向自修复清单生成器
├── tools/
│   ├── tablens_setup.py           # init / show / set / bootstrap-template / doctor
│   └── alphatab_verify/           # 无头 .gp 验证器与 PNG 渲染器（Node）
└── tests/                         # 无头单元测试 + 合成冒烟曲谱
```

---

## 已知限制

- **最后一公里需要 Guitar Pro 8。** 没有它，CV 审计与 alphaTab 渲染是你仅有的自动检查——
  而 alphaTab 无法校验 GP8 泛音音高。
- **极低分辨率扫描**限制数字识别；CV 审计器会把它们报告为误报而不是修复，需要人/Agent 判断。
- **乐谱里的印刷错误**有些被忠实复刻、有些被纠正——
  技能要求对每一处五线谱与六线谱不一致都作出决定。
- **语言**：工作流、schema 与工具与语言无关；技能文本为英文。

---

## 版权与许可

- 版权所有 © 2026 TabLens contributors。
- **本项目自有代码**（技能、编译器、校验器、CV 工具、配置助手、测试）以
  **MITNC-1.1**（MIT + No Capture，SPDX 标识 `LicenseRef-MITNC-1.1`；源码可用，非 OSI 开源）
  发布——见 [LICENSE](LICENSE) 与上游原文 <https://github.com/the-shop/mitnc>。
  `NC` 指 No Capture（禁止捕获），**不是** NonCommercial（非商业）：除许可中定义的
  Excluded Party 外，任何人均可免费商用、fork 与转售；文本与数据挖掘权利全部保留
  （EU 2019/790 第 4(3) 条）。
- **第三方组件保持各自许可**——见
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- **源材料由使用者负责。** TabLens 处理*你的*扫描件；不要再分发有版权的六线谱书或据此生成的 `.gp` 文件。
  本仓库不含扫描页、书籍内容与 Guitar Pro 二进制文件——只有合成测试夹具。
- TabLens 与 Arobas Music、CoderLine 或 resvg 作者无隶属或背书关系。

---

## 参与贡献

欢迎提交 issue 与 pull request。请注意：

- 仓库中不得出现绝对用户路径、个人姓名、有版权的内容或专有二进制文件；
- 新的记谱规则应写进 `SKILL.md`（附上得出该规则的实证依据）；
- 提 PR 前运行 `python -m unittest discover -s tests -v`。
