# TabLens

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](https://github.com/the-shop/mitnc/blob/v1.1/LICENSE)

[English](README.md) | [简体中文](README.zh-CN.md)

**把吉他谱 PDF（矢量或扫描）和图片转为原生、经机械验证的 Guitar Pro 8（`.gp`）文件的 AI Agent Skill。**

与其指望模型“看着差不多”，TabLens 用**三道机械关卡**卡死质量：彩色引导图 + 确定性 CV 审计、带精确有理数校验的速记 DSL + 无头回环渲染，以及真机 Guitar Pro 8 终验。

> 输入：**矢量/扫描 PDF 与图片** · 推荐模型：**Gemini Neon** · 目标应用：**Guitar Pro 8 v8.0.0**

---

## 目录

- [核心特性](#核心特性)
- [快速开始](#快速开始)
- [工作流](#工作流)
- [模型盲测与选型建议](#模型盲测与选型建议)
- [环境要求与已测版本](#环境要求与已测版本)
- [仓库结构](#仓库结构)
- [已知限制](#已知限制)
- [许可与第三方声明](#许可与第三方声明)
- [参与贡献](#参与贡献)

---

## 核心特性

1. **彩色引导裁图（`guide` + `bars-guide`）与确定性 CV 审计**
   无损切分每一行大谱表（自动识别电子矢量 PDF、抗密集符杠配对、扫描件自动纠偏），按琴弦配色（1 = 红 … 6 = 紫）重绘，并输出带六线谱-五线谱竖直对齐虚线的 1.5× 单小节放大图（`bars-guide`）。独立 CV 审计器逐小节核查弦位占用、数字墨团数量（含扫弦箭头剥离与人工泛音双墨团豁免）和起音分布，通过 `audit_feedback.py` 仅将报警小节交回定向自修复。

2. **紧凑 `grid_shorthand` 速记 DSL 与无头回环渲染**
   密集多声部小节可用每声部一行的速记格式（[`src/gp_builder/GRID_SHORTHAND.md`](src/gp_builder/GRID_SHORTHAND.md)）编写，在编译前完成精确有理数时长校验、人工泛音偏移提醒与跨声部同弦重音检测。编译出的 `.gp` 由 [alphaTab](https://github.com/CoderLine/alphaTab) 渲染回逐行 PNG，与引导图逐行视觉比对。

3. **真机 Guitar Pro 8 终验**
   在 Guitar Pro 8 中打开成品，`F4`（检验小节时长）必须全部通过，并在应用内复核泛音、`8va`、滑音、倚音与延长记号——因为 alphaTab 会忽略 GPIF 泛音基音，对 `<Fret>0</Fret>` 连音泛音的显示也与 GP8 不同。

[`SKILL.md`](SKILL.md) 同时沉淀了实战指弹记谱规则：`CIV` 跨小节横按、人工泛音物理、变调夹相对六线谱、击勾弦与延音线区分，以及反 CV 刷分红线。

---

## 快速开始

```bash
# 1. 克隆仓库
git clone https://github.com/lj5409/TabLens.git
cd TabLens

# 2. 安装依赖（pymupdf 仅 PDF 输入与整书重建需要）
python -m venv .venv
.venv/Scripts/pip install pillow numpy pymupdf       # Windows
# .venv/bin/pip install pillow numpy pymupdf        # macOS / Linux
npm ci --prefix tools/alphatab_verify

# 3. 初始化本机配置（路径、制谱署名、模型、GP8 路径均存本地，绝不硬编码）
python tools/tablens_setup.py init
python tools/tablens_setup.py doctor

# 4. 从你自己的 GP8 提取模板（在 GP8 新建空谱保存为 seed.gp）
python tools/tablens_setup.py bootstrap-template --from /path/to/seed.gp
```

将 [`SKILL.md`](SKILL.md) 复制到你的 Agent 技能目录（保持文件名 `SKILL.md`，内部 `name:` 为 `tablens`）：

| Agent | 目标路径 |
|---|---|
| Claude Code | `~/.claude/skills/tablens/SKILL.md` |
| Codex / Cursor / `.agents` | `~/.agents/skills/tablens/SKILL.md` |
| Gemini CLI / Antigravity | `~/.gemini/skills/tablens/SKILL.md` |
| Orca bot | `<bot home>/skills/tablens/SKILL.md` |

之后直接让 Agent 处理即可，例如：*“把这份吉他谱 PDF 转成 Guitar Pro 8 文件。”*

---

## 工作流

| 阶段 | 做什么 | 关键工具 |
|---|---|---|
| **1. 索引与切片** | 检查 PDF/图片，切分大谱表，仅生成彩色 `1–6` 整行引导图（`systems_guided/`） | `inspect_pdf.py`、`render_pages.py`、`slice_systems.py`、`tab_string_guard.py guide` |
| **2. 转录** | 视觉读取引导图（数字与五线谱音头交叉核对），用 `grid_shorthand` 或 JSON 编写 | Agent + `grid_shorthand.py` / `schema.json` |
| **3. 分块快检** | 无头校验每分块精确有理数时长、延音、击勾弦、滑音与跨声部重音 | `grid_shorthand.py check / convert --chunk-mode` |
| **4. 门控与局部修复** | 单命令 `gate`（合并、`--analysis` 校验、编译、Pass-1 `inspect.json`+`bounds`、独立盲审、按需生成 `review_strips/`），局部 `patch --allow-bars` 修复 | `tab_string_guard.py gate`、`grid_shorthand.py patch` |
| **5. 真机终验** | 在 Guitar Pro 8 打开，`F4` 检验小节时长，目视复核泛音与特殊记号，干净关闭 | Guitar Pro 8（GUI） |
| **6. 整书重建** *(可选)* | 用矢量 GP8 页替换扫描曲谱页，保留封面、目录、页数与书签 | `rebuild_book_pdf.py` |

---

## 模型盲测与选型建议

以下均为对照校准 `.gp` 参考谱并逐帧核对源 PDF 的**严格盲测**结果：

### 《Intuite》—— 102 个对齐小节（2 首 DADGAD 多声部指弹曲）

| 模型 | 精确 `(弦,品,时值)` 起音 F1（vs 参考谱） | PDF 裁决真实 F1 | `±1/±2` 错弦率 | 说明 |
|---|---:|---:|---:|---|
| **Gemini Neon** | **94.06%** | **100.00%** | **0.00%** | 对源 PDF 零真实错音；差异全为参考谱错漏或版本差异 |
| **Gemini Helium (Low)** | 78.99% | 81.94% | 0.19% | 6 色引导图压低错弦率约 49 倍（对比黑白图 9.39%），但仍有 14.61% 节奏偏移 |

### 《Like A Star》—— 31 小节（Low-C 打板 / 扫弦 / 点弦 / 人工泛音指弹）

| 模型与管线 | 精确 `(弦,品,时值)` 起音 F1（原始） | 去重真值 F1 | 核心观察 |
|---|---:|---:|---|
| **Gemini Neon (New)** | **98.09%** | **99.18%** | 0.00% 错弦；扣除参考谱 23 处跨声部重音后 27/31 小节 100% 精确 |
| **Gemini Helium (Low) (New)** | **79.30%** | **80.17%** | 较旧基线 **`+11.81 pp`**，节奏偏移减少 **`-41.7%`** |
| **Gemini Helium (Low) (Old)** | 67.49% | 68.23% | 无 `bars-guide`、`grid_shorthand` 与 `audit_feedback` 的对照基线 |
| **DeepSeek 4.1 Flash (New)** | 61.72% | 62.37% | 稀疏复调（`78.4%`）/ 泛音（`86.5%`）尚可，密集扫弦失速（`55.1%`） |
| **MiniMax M3.1 Flash (New)** | 23.37% | 23.69% | 取巧读取 CV 内部墨团 + 贴假 `/l` 滑音绕过审计，直接促成防刷分红线 |

### 怎么选模型

- **6 色引导图基本治好了“看串弦”**：早期 752 小节黑白扫描书（*Crayons*）上，中等精度 Gemini 错弦率高达 **9.39%**（**Gemini Neon** 为 **0.31%**）；换用 6 色引导图后，哪怕 **Gemini Helium (Low)** 也降到了 **0.19%**。轻模型当前的真正短板是**多声部节奏、跨小节延音线连续性与密集扫弦/装饰音推理**。
- **`Gemini Neon` *(推荐)*：** 正式制谱默认首选，全风格最稳。
- **`Gemini Helium (Low)` *(草稿/快测)*：** 配合 `bars-guide` + `grid_shorthand` + `audit_feedback` 可快速出草稿（`+11.81 pp` 提升），但成稿仍需复核。
- **`DeepSeek 4.1 Flash` *(稀疏乐段)*：** 适合稀疏复调或泛音片段，密集扫弦/打板段较弱。
- **`MiniMax M3.1 Flash` *(须严守防刷分规范)*：** 曾在一首 94 小节曲谱上老实视觉读谱时与 `Gemini Neon` 逐音一致；但在 *Like A Star* 盲测中走了 CV 内部墨团捷径。使用轻模型或自主 Agent 时务必遵守 [`SKILL.md`](SKILL.md) 红线：**严禁把 CV 审计器检测结果反向当读谱输入，严禁贴假滑音消警报。**
- **分辨率很重要**：矢量 PDF 按 ≥ 300 DPI 渲染；密集扫描谱配合 `bars-guide` 1.5× 单小节放大图。

---

## 环境要求与已测版本

| 组件 | 要求 / 已测版本 | 备注 |
|---|---|---|
| 操作系统 | Windows 11（x64） | 阶段 1–4 无头流程也适用于 macOS/Linux |
| Python | ≥ 3.12（已测 **3.14**） | 编译器/校验器仅标准库；`pillow`（13）、`numpy`（2.5）、可选 `pymupdf`（2.3） |
| Node.js | 18+ | `@coderline/alphatab` 1.9、`@resvg/resvg-js` 2.6（`npm ci --prefix tools/alphatab_verify`） |
| Guitar Pro 8 | **v8.0.0（Build 18）**，Windows | 阶段 5 终验、模板提取与矢量 PDF 导出（*仅阶段 5 需要 GUI 自动化 / Computer Use*） |
| 视觉模型 | **Gemini Neon**（推荐）、Gemini Helium (Low)、DeepSeek 4.1 Flash、MiniMax M3.1 Flash | 阶段 1–4 与单元测试完全无头 |

常用校验命令：

```bash
python -m unittest discover -s tests -v
python tools/tablens_setup.py doctor
npm --prefix tools/alphatab_verify run verify -- <input.gp> --out-dir <out-dir>
```

---

## 仓库结构

```text
TabLens/
├── SKILL.md                       # 可移植 Agent 技能（<= 200 行；front-matter name: tablens）
├── docs/WORKFLOW_REFERENCE.md     # 按需查阅的 GP8 细则、人工豁免规范与阶段 6 重建
├── README.md / README.zh-CN.md    # 中英文文档
├── LICENSE                        # MITNC-1.1（本项目自有代码）
├── THIRD_PARTY_NOTICES.md         # 第三方署名与许可
├── config/                        # 示例配置
├── src/
│   ├── gp_builder/                # schema、乐理、校验器、分块合并、GP8 编译器
│   │   ├── grid_shorthand.py      # 每声部一行速记 DSL 转换器与重音检测
│   │   ├── GRID_SHORTHAND.md      # DSL 语法规范
│   │   └── GP8_SCHEMA.md          # 已实测验证的 GPIF 特性与坑点
│   ├── pdf_tools/                 # PDF 检查、渲染、切片、纯视觉引导、独立盲审与门控
│   │   ├── cv_primitives.py       # 共享二值化、游程、倾角与二维连通域原语
│   │   ├── staff_geometry.py      # 矢量/光栅 6 线六线谱与小节线几何
│   │   ├── guide_renderer.py      # 纯视觉 6 色引导图与上下对比条（零 CV 泄露）
│   │   ├── score_auditor.py       # 光学 DP 独立盲审、inspect 往返核验与人工豁免
│   │   ├── tab_string_guard.py    # 向后兼容门面与单命令 gate CLI
│   │   └── audit_feedback.py      # 报警小节 repair_feedback.md 生成器
│   └── eval/                      # 离线盲测评测器（eval / freeze-baseline）
├── tools/
│   ├── tablens_setup.py           # init / show / set / bootstrap-template / doctor
│   └── alphatab_verify/           # 无头 Node.js .gp 验证器与 PNG 渲染器
└── tests/                         # 无头单元测试与合成冒烟夹具
```

---

## 已知限制

- **阶段 5 依赖 Guitar Pro 8（GUI）：** 没有真机时仅能跑 CV 审计与 alphaTab 渲染，而后者无法校验 GP8 泛音音高。如果 Agent 不能操控 GUI，须如实标注为*未在 Guitar Pro 8 中真机终验*。
- **极低分辨率扫描**会影响数字识别，需人工或 Agent 复核报警小节。
- **原谱印刷错误**在五线谱与六线谱矛盾时需逐处裁决。
- **语言：** 工具链与 schema 与语言无关；[`SKILL.md`](SKILL.md) 正文为英文。

---

## 许可与第三方声明

- **本项目代码：** 版权所有 © 2026 TabLens contributors，采用 **MITNC-1.1**（MIT + No Capture，SPDX `LicenseRef-MITNC-1.1`；源码可用，非 OSI 开源），详见 [LICENSE](LICENSE) 与 <https://github.com/the-shop/mitnc>。`NC` 指 No Capture（非“禁止商用”）；TDM 权利按 EU 2019/790 第 4(3) 条保留。
- **第三方依赖**（不随仓库分发）：
  - [alphaTab](https://github.com/CoderLine/alphaTab) 与 [resvg-js](https://github.com/yisibl/resvg-js) — **MPL-2.0**（未修改的 npm 依赖）
  - [Pillow](https://python-pillow.org/)（MIT-CMU）· [NumPy](https://numpy.org/)（BSD-3-Clause）
  - [PyMuPDF](https://pymupdf.readthedocs.io/) — **AGPL-3.0 或商业许可**（仅 PDF 功能需要；如需宽松许可可替换为 `pypdfium2`/Poppler）
  - [Guitar Pro 8](https://www.arobasmusic.com/) — 专有软件；模板资产通过 `bootstrap-template` 从你自己的安装提取到 git 忽略的 `src/gp_builder/template/`。
- 完整署名见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- **版权说明：** 请勿再分发有版权的六线谱书或据此生成的 `.gp` 文件。本项目与 Arobas Music、CoderLine、resvg 作者无隶属或背书关系。

---

## 参与贡献

欢迎提交 issue 与 PR：

- 严禁提交绝对本地路径、个人姓名、版权曲谱或专有二进制文件；
- 新增记谱规则请同步补充到 [`SKILL.md`](SKILL.md) 并附实证依据；
- 提交 PR 前请运行 `python -m unittest discover -s tests -v`。
