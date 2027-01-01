# TabLens 预处理重构、审计加固与 3× Token 降本管线

*   **Author:** lj5409
*   **Status:** Proposed
*   **Date:** 2027-01-01

--------------------------------------------------------------------------------

## Overview

TabLens 是一套面向通用 AI Agent 的吉他指弹谱转录技能（[SKILL.md](../../SKILL.md)）与本地工具链（本地 Python：`Pillow + NumPy`，PDF 处理可选 `PyMuPDF`；Node.js：`@coderline/alphatab` + `@resvg/resvg-js`），用于将矢量或扫描 PDF/图片谱面转为原生 Guitar Pro 8（`.gp`）文件。目前旗舰视觉模型（`Gemini Neon`）在五线谱加六线谱（Grand Staff）盲测基准上达到 `99.18%–100.00%` Exact Attack F1（*Intuite* PDF-verified `100.00%`、*Like A Star* Dedup-Ref `99.18%`，弦位偏移 `0.00%`），但全流程多模态与多轮会话 Token 消耗偏高；轻量模型 `Gemini Helium (Low)` 在六色弦线引导下已将 *Intuite* 弦位偏移降至 `0.19%`，但因多声部节奏偏移（`14.61%`）、休止符漏读与跨分块状态丢失，Exact Attack F1 仍停留在 `67.49%–81.94%`（见 [SKILL.md](../../SKILL.md) 实测数据）。

本设计面向作者（`lj5409`）及具备基础 AI Agent 操作能力、本地已安装 Guitar Pro 8 的制谱者，在不绑定特定 Agent Harness、不引入外部 ML 运行时、保留 Guitar Pro 8 Stage 5 终审的前提下，完成两项关联改造：

1.  **单模型精简流程与按需局部复核**：停止全曲前置生成与发送 1.5× 单小节图，取消每分块全量视觉 Diff，改为离线结构校验、独立盲审与单命令复合门控（`gate`），仅对审计告警小节生成上下拼接的单小节对比条交由同一旗舰视觉模型定向修补；目标是在相同 Grand Staff 基准上将加权总 Token 成本降至 Phase 0 冻结 `Gemini Neon` 基线的 `<= 1/3`，且 Exact Attack F1 零降级。
2.  **先评测、后分级加固（Phase 0 → Tier 1）与存量工具链治理**：交付离线确定性评测器，清除引导图像与 manifest 中的 CV 泄露，基于 `alphaTab` 排版坐标统一非线性起音与首尾休止符审计，封堵未核验豁免与跨分块状态缺陷，并将单体 `tab_string_guard.py` 拆分为单向无环模块。

### 背景、工作流阶段映射与术语表

现行 [SKILL.md](../../SKILL.md) 定义了 6 阶段工作流，本设计保留 6 阶段编号并将 Stage 3 收拢为轻量分块校验：

| 阶段 | 现行流程 | 本设计更新后 |
| :--- | :--- | :--- |
| **Stage 1** | 书目索引、整页切片（`slice_systems.py`）、生成 `systems_guided/` 与全曲 100% 1.5× `bars_guided/`，人工/Agent 编写 `analysis.json` | 仅切片并生成 `systems_guided/`（不预生成全曲 `bars_guided/`），写入 `analysis.json`（显式声明 `capo_impacts_notation`） |
| **Stage 2** | 按约 20–25 小节分块（`--chunk-mode`），同时发送整行引导图与全曲 1.5× 单小节图，用 [GRID_SHORTHAND.md](../../src/gp_builder/GRID_SHORTHAND.md)（紧凑文本谱 DSL）转录 | 仅发送 `systems_guided/` 整行引导图，用 `grid_shorthand` 分块转录 |
| **Stage 3** | 每分块单独执行 `validate` → `build <chunk>.gp` → `verify_render.mjs` 并做全量视觉 Diff | 收拢为每分块纯标准库 `grid_shorthand check --chunk-mode`（不做分块 `.gp` 编译与渲染） |
| **Stage 4** | 合并全曲（`assemble.py`）、独立盲审（`tab_string_guard.py audit`）、生成 `repair_feedback.md` 并手工多轮修复 | 单命令复合门控 `tab_string_guard gate`（`assemble -> validate -> build -> verify_render -> audit -> audit_feedback -> 按需 bars-guide/review-strips`），模型用 `grid_shorthand patch` 定向修补告警小节（上限 3 轮） |
| **Stage 5** | 在本地 Guitar Pro 8 中打开最终 `.gp`，执行 `F4`（小节时值完整性检查）与人工/GUI 泛音/8va 核验 | 保持不变（必选终审真值） |
| **Stage 6（可选）** | 重建纯矢量高清 PDF 曲集 | 保持不变 |

*   **核心术语与基线机制**：
    *   **Grand Staff**：五线谱（旋律与节奏）加六线谱（弦位与品位）上下配对的吉他指弹记谱版面。
    *   **`seed.gp` / `bootstrap-template`**：用户从本地 Guitar Pro 8 保存的空白 `.gp` 模板，通过 `tablens_setup.py bootstrap-template` 提取至本地 `.gitignore` 目录 `src/gp_builder/template/`，供 `compiler.py` 打包原生 `.gp` 归档（GPIF 为 Guitar Pro Internal Format XML，RSE 为 Realistic Sound Engine）。
    *   **`SKILL.md` 黄金法则 2（读写隔离）**：CV 盲审器仅用于 Stage 4 独立校验，禁止将其连通域/起音检测输出回灌至 Stage 2 读谱输入，也不得用伪造滑音/倚音规避告警。
    *   **`capo_impacts_notation`**：控制变调夹（`capo > 0`）下五线谱音高与调号口径的布尔字段：`false` 表示相对变调夹记谱（谱面按未夹变调夹指型记谱），`true` 表示实音记谱（谱面直接写出夹变调夹后的实际音高与调号）；`compiler.py` 依据该字段生成 GPIF 音高与调号。
    *   **`dy`**：六线谱相邻两根弦线之间的垂直像素间距。
    *   **`SHIFT`**：`0 HIGH / 0 MEDIUM / 0 SHIFT` 门控中的 `SHIFT` 指整小节疑似 `±1/±2` 弦位错行告警计数（`STRING_SHIFT`）。
    *   **`civ_barre_spans`**：`analysis.json` 中记录原谱跨小节横按记号（如 `C.IV` 表示第 4 品横按）覆盖的小节区间。
    *   **`PDF-verified` / `Dedup-Ref`**：*Intuite* 基准中经原谱 PDF 人工逐音核验后的真值口径（`PDF-verified`）与 *Like A Star* 基准中对参考谱重复声部同音去重后的真值口径（`Dedup-Ref`）。
    *   **`Bar-Multiset F1`**：忽略小节内起音时刻、仅按小节内 `(string, fret)` 多重集合计算的精确率/召回率调和均值。
    *   **`hopo`**：击弦/勾弦（Hammer-On / Pull-Off）。

--------------------------------------------------------------------------------

## The Problem

当前 TabLens 生产工作流存在三类可复现的工程与成本问题：

1.  **现行流程的多模态图像与回合冗余推高单曲 Token 成本**
    *   Stage 1 预先为全曲 `100%` 的小节生成 1.5× 放大的单小节对齐图（`bars_guided/bar_NNN.png`，像素面积约为原图 `2.25×`），Stage 2 将整行系统图（`systems_guided/`）与全部单小节图重复发送给视觉模型。
    *   Stage 3 对每个分块单独编译 `.gp`、渲染全部 `alphaTab` 系统图并执行全量视觉 Diff，即使多数小节首遍已准确；修复阶段又将校验、编译、渲染、审计与裁剪拆成 5–7 个串行命令行回合，导致长对话上下文与思考 Token 反复回放。
    *   仓库缺少可复现的 Token 构成统计（未缓存输入、缓存输入、输出、思考、图像 Token 子集）与本地确定性评测脚本，优化缺少量化基线。

2.  **确定性审计存在盲审泄露、未核验豁免与多声部/休止符盲区**
    *   **盲审泄露**：`tab_string_guard.py` 的 `render_guided_bar()` 调用 `detect_measure_string_blobs()` 与 `_cluster_onset_columns()`，将 `CV blobs: s1:...` 页脚、蓝色虚线 CV 起音对齐线、列序号与弦位圆点印在 `bars_guided/bar_NNN.png` 上，并把 `blob_counts_by_string`、`onset_column_count` 与 `onset_columns_x_norm` 写入 `bars_guided_manifest.json`，违反读写隔离原则。
    *   **多声部节奏与休止符盲区**：`_compute_onset_alignment()` 对单弦首尾起音做 `[0, 1]` 归一化，导致首尾漏休止符时偏差恒为 `0.0`、2 音符弦被跳过；未利用 `_cluster_onset_columns()` 产出的 `col["strings"]` 核对多声部垂直同时起音（`Gemini Helium (Low)` 在 *Intuite* 上 `14.61%` 节奏偏移的主要成因）；`_extract_bar_json_strings()` 跳过休止符，无法发现漏写休止符或时值合并错误。
    *   **未核验计数豁免与元数据未交叉校验**：`audit_track()` 对 `sl_in`（入滑音）、`gr_c`（倚音）、`ah_c`（人工泛音）和 `tie_end_only_strings` 存在无视觉核对的计数放宽；`validator.py` 对无目标音符的悬空 `shift`/`legato` 滑音仅报警告；`schema.json`、`validator.py` 与 `compiler.py` 在 `capo > 0` 时静默默认 `capo_impacts_notation = true`，容易引发记谱口径混淆；审计器未核对 `score.json` 与 `analysis.json` 中的调弦、变调夹、调号与 `civ_barre_spans`，也未核对 `alphaTab` `inspect.json` 往返结构。

3.  **单体耦合与存量缺陷阻碍演进与排错**
    *   `tab_string_guard.py` 达 3,146 行且混杂几何检测、图像渲染与盲审 3 类职责，并与 `slice_systems.py` 重复实现形态学与倾斜辅助函数。
    *   `assemble.py` 仅从 `chunks[0]` 拷贝顶层曲目状态，且 `grid_shorthand.py` 在省略头部键时无条件填入 `4/4` / C 大调 / `120`，导致跨分块状态静默丢失或被重置；`validator.py --chunk-mode` 误报正常的跨分块延音线、击勾弦（`hammer`/`pull`/`both`/`origin`）与滑音；`tools/tablens_setup.py doctor` 在必选依赖缺失时仍返回退出码 `0`；缺少人工核验过的原谱排版怪癖持久化豁免清单。

--------------------------------------------------------------------------------

## Goals

1.  **3× Token 降本且精度零降级**
    *   在 Grand Staff 基准（*Intuite* 102 小节、*Like A Star* 31 小节）上，单模型 `Gemini Neon` 新精简管线的加权总 Token 成本（按 Technical Plan §4.1 统一口径统计）降至 Phase 0 冻结旧基线的 `<= 1/3`，审计触发的复核小节占比控制在 `<= 15%–20%`。
    *   Exact Attack F1 相比冻结基线零降级（*Intuite* PDF-verified `100.00%`，*Like A Star* Dedup-Ref `>= 99.18%`，弦位偏移 `0.00%`）。
2.  **先评测、后加固的可验证质量门控**
    *   交付离线确定性评测器（`src/eval/benchmark.py`），输出 Exact Attack F1、Technique F1、Bar-Multiset F1、休止符/时值准确率、弦位偏移率、小节级错误暴露召回率、复核小节占比、图像像素负载与加权 Token 成本比。
    *   完成 Tier 1 审计加固（清除 `guide_renderer` 全部 CV 泄露、将 `alphaTab` `boundsLookup` 纳入 Tier 1 统一非线性起音与首尾休止符检测、多声部垂直起音核对、收紧未核验豁免、`analysis.json ↔ score.json` 与 `score.json ↔ inspect.json` 零视觉 Token 结构比对），并以 Phase 0 基线对比量化记录 `Gemini Helium (Low)` 在 *Intuite* / *Like A Star* 上的 Exact Attack F1 净提升与残余漏报分布。
3.  **Harness 无关的无环模块化内核与向后兼容**
    *   将 `tab_string_guard.py` 拆分为单向无环模块（`cv_primitives`、`staff_geometry`、`guide_renderer`、`score_auditor`）加兼容 CLI 门面；收敛共享乐谱遍历逻辑至纯标准库 `src/gp_builder/score_analysis.py`；新增复合 `gate` 命令与最小化 `grid_shorthand patch --allow-bars`。
    *   修复 `assemble.py`、`validator.py`、`capo_impacts_notation`、`verify_render.mjs` 及 `tablens_setup.py doctor` 存量缺陷，新增人工专属 `audit_waivers.json`，并保持对存量工作目录及旧 CLI/函数接口的向后兼容。
    *   Python 必选依赖保持 `Pillow + NumPy`（PDF 输入与重编书稿可选 `PyMuPDF`），`src/gp_builder/` 保持纯 Python 标准库零第三方依赖。

--------------------------------------------------------------------------------

## Non-Goals

*   **纯六线谱输入与纯六线谱 `.gp` 输出（含带符干与无符干纯六线谱）以及纯五线谱输入/输出**：本轮仅面向五线谱加六线谱（Grand Staff）指弹谱；纯六线谱或单谱表支持待完成真实样本收集与 GP8 纯六线谱视图实机核验后另行立项。
*   **本地 Web 审校 UI 或交互式桌面制谱编辑器**（类 Dolce 交互式制谱产品形态）：留待后续独立周期。
*   **通用乐谱中间表示（Notation IR）、MusicXML 4.0 导出、钢琴大谱表或简谱 OMR**：不在本轮范围内。
*   **替代 Guitar Pro 8 Stage 5 终审或 `seed.gp` 模板引导**：核查本地 `@coderline/alphatab` `1.9.0` 及上游 `v1.10.0` `GpifParser.ts` 均忽略 GPIF 泛音基音字段；GP8 仍为必选终审真值。
*   **引入外部 ML/OMR 运行时（`homr`、`oemer`、`MuSViT`、PyTorch）** 或 **手写纯 NumPy/Pillow 光栅级符杠/符尾/休止符分类器（Tier 3）**。
*   **绑定特定 Agent Harness 专有插件或 Hook，或在 Python 工具链内嵌 LLM API 客户端与密钥管理**。
*   **本轮实施 Tier 2 高阶 CV 检测器（数字原型 NCC、跨小节视觉复现分歧、`VectorObservationExtractor`）或跨模型 `escalation_pack` 路由**：仅在 Phase 0 + Tier 1 实测暴露明确残余缺口后于后续周期按需立项。

--------------------------------------------------------------------------------

## Open Questions

*   **Question 1（Stage 2 无 `bars_guided` 下的密集小节首遍召回率）**：移除 Stage 2 全曲 1.5× `bars_guided` 后，`Gemini Neon` 在极端密集多声部小节（如十六分音符密集段落）的首遍准确率与触发复核占比需通过 Phase 0 实测确认；若复核占比超过 `20%` 或出现静态审计未捕获的静默误读，将按 §1 预案启用纯几何高密度小节前置裁剪。
*   **Question 2（后续 Tier 2 扩展项的实测准入）**：Phase 0 冻结基线与 Tier 1 实测完成后，根据残余漏报分类决定是否在后续周期立项数字原型 NCC 离群检测、跨小节视觉复现分歧检测或矢量 PDF 文本层审计后端（`VectorObservationExtractor`）。

--------------------------------------------------------------------------------

## Critical User Journeys (CUJs)

### CUJ 1: Grand Staff 单模型精简 3× 降本高精度转录

*   **Given**：用户本地已运行 `tablens_setup.py init`、`bootstrap-template` 与 `doctor`（退出码 `0`），在任意 Agent Harness 中使用旗舰视觉模型（如 `Gemini Neon`），输入一份 Grand Staff 矢量或扫描 PDF 指弹谱。
*   **When**：Agent 执行精简流程：
    1.  Stage 1 运行 `slice_systems.py` 与 `tab_string_guard.py guide`，仅生成 `systems_guided/sys_NNN_guided.png`（不预生成全曲 1.5× `bars_guided`），编写 `analysis.json` 并显式声明 `capo_impacts_notation`。
    2.  Stage 2 仅向模型发送 `systems_guided/` 整行引导图并按块用 `grid_shorthand` 转录；Stage 3 对每块运行纯标准库 `grid_shorthand check --chunk-mode`（不做分块 `.gp` 编译与渲染）。
    3.  Stage 4 调用单条复合门控命令 `tab_string_guard gate`：一次性离线完成 `assemble` → `validate` → `compile .gp` → `verify_render.mjs`（输出含 `boundsLookup` 坐标的 `inspect.json`）→ `score_auditor` 盲审 → 生成 `repair_feedback.md`；若存在告警小节，同一命令自动按需调用 `bars-guide --bars`、`verify_render.mjs --bars --bar-crops` 与 `review-strips` 生成等宽上下拼接对比条 `review_strips/bar_NNN_compare.png`。
    4.  模型仅复核少量告警小节对比条并通过 `grid_shorthand patch --allow-bars` 提交局部补丁，重跑 `gate` 直至 `0 HIGH / 0 MEDIUM / 0 SHIFT`（上限 3 轮）。
    5.  Stage 5 在 Guitar Pro 8 中打开最终 `.gp`，执行 `F4` 校验并完成人工/GUI 泛音与记号核验。
*   **Then**：加权总 Token 成本降至旧 `Gemini Neon` 基线的 `<= 1/3`，Exact Attack F1 相比冻结基线零降级。

### CUJ 2: Phase 0 离线确定性评测与基线对比

*   **Given**：作者本地已有校准后的参考 `score.json` / `inspect.json`、待评测转录产物（`score.json`、`string_audit.json`、`systems_manifest.json`、可选 `bars_guided_manifest.json`）及会话导出的 Token 统计 JSON。
*   **When**：作者运行 `python -m src.eval.benchmark eval`，对比冻结的旧基线快照与新管线（或 `Gemini Helium (Low)` 修复前后）。
*   **Then**：评测器输出结构化 JSON 与 Markdown 报告，包含 Exact Attack F1、Technique F1、Bar-Multiset F1、休止符/时值准确率、弦位偏移率、小节级错误暴露召回率、复核小节占比、图像像素面积与加权 Token 成本比。

### CUJ 3: 人工核验后的原谱排版怪癖持久化豁免

*   **Given**：某小节存在原谱印刷错位或非常规排版，导致审计持续触发告警，且经作者对照原图确认转录结果无误。
*   **When**：作者人工将该小节的告警规则、作用弦号（小节级为 `null`）、小节哈希与核验原因写入工作目录 `audit_waivers.json`，重新执行 `gate`。
*   **Then**：审计器将该告警标记为 `WAIVED`（留痕可追溯、不静默删除），不再阻断 `0 HIGH / 0 MEDIUM / 0 SHIFT` 门控；若后续该小节被重新编辑导致哈希变化，旧豁免自动失效。

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

本节定义新管线的端到端数据流、无环模块拆分、数据契约、Phase 0 评测与 Tier 1 盲审加固架构，以及存量缺陷修复方案。所有核心工具保持本地 Python（`Pillow + NumPy`，可选 `PyMuPDF`）与 Node.js（`@coderline/alphatab` + `@resvg/resvg-js`），与具体 Agent Harness 解耦。

### 1. 端到端管线与 3× Token 降本架构

3× Token 降本依赖三项协同措施：
1.  **消除图像冗余**：停止 Stage 1/2 为 `100%` 小节前置生成与发送 1.5× `bars_guided` 单小节图；取消 Stage 3 全曲系统图视觉 Diff，仅对审计告警小节（目标占比 `<= 15%–20%`）按需生成上下拼接的 `[原图 / 渲染图]` 单小节对比条。
2.  **压缩会话回合与上下文回放**：取消 Stage 3 分块 `.gp` 编译与渲染；将 Stage 4 的组装、校验、编译、渲染、盲审、清单生成与按需对比条合成合并为单条 `gate` 命令（把每轮修复的 5–7 次串行工具回合压缩为 1 次）；用 `grid_shorthand patch --allow-bars` 替代整块重写，缩短输出与思考 Token。
3.  **设置回路上限与退路预案**：修复循环设置硬上限 `max_repair_rounds = 3`（超限后停止自动重试并输出未收敛清单交由人工 Stage 5 复核）；若 Phase 0 实测表明完全移除 Stage 2 `bars_guided` 会导致复核占比超 `20%` 或首遍精度下降，则启用按纯几何高密度指标（如窄小节宽或高原始墨迹占比，零 CV 连通域泄露）前置裁剪最密集 ~5%–10% 小节的自适应预案。

```mermaid
flowchart TD
    S0["PDF / 图片输入 (Grand Staff)"] --> S1["Stage 1 切片与整行引导\nslice_systems -> systems_guided/ (零 CV 泄露)\n+ 人工/Agent 编写 analysis.json"]
    S1 --> S2["Stage 2 单模型分块转录\n仅发送 systems_guided/ -> grid_shorthand DSL\n(显式声明 capo_impacts_notation)"]
    S2 --> S3["Stage 3 分块纯标准库快检\ngrid_shorthand check --chunk-mode\n(无分块 .gp 编译与渲染)"]
    S3 --> S4["Stage 4 单命令复合门控 (tab_string_guard gate)\nassemble -> validate -> build .gp -> verify_render (inspect.json + boundsLookup)\n-> score_auditor (Tier 1 + 人工 audit_waivers.json) -> repair_feedback.md"]

    S4 -->|"0 HIGH / 0 MEDIUM / 0 SHIFT"| S5["Stage 5 Guitar Pro 8 实机终审\n(F4 检查 + 泛音/8va 核验)"]
    S4 -->|"存在告警小节 (目标 <= 15%-20%)\n且 rounds < 3"| STRIP["gate 自动按需生成\nbars-guide --bars + verify_render --bar-crops\n-> 上下对比条 review_strips/bar_NNN_compare.png"]
    STRIP --> FIX["视觉模型复核对比条\ngrid_shorthand patch --allow-bars 局部修补"]
    FIX --> S4
    S4 -->|"达到 max_repair_rounds = 3"| STOP["中止自动循环\n输出残余告警清单交由人工 Stage 5 复核"]
```

#### 1.1 新旧管线 Token 消耗结构对比（Phase 0 实测前分析估算）

| 管线阶段 | 现行基线（旧流程） | 新精简管线（主路径） | 预期降本机理（待 Phase 0 实测验证） |
| :--- | :--- | :--- | :--- |
| **Stage 1 预处理** | 生成全部 `systems_guided` + 全曲 `100%` 1.5× `bars_guided` | 仅生成 `systems_guided` | 消除全曲 1.5× 单小节图生成 |
| **Stage 2 初稿转录** | 每块发送整行图 + 全部 1.5× 单小节图（2.25× 像素面积） | 仅发送 `systems_guided` 整行引导图，使用 `grid_shorthand` | 按 2.25× 面积比估算，预计减少约 65%–70% 视觉图像像素输入 |
| **Stage 3/4 校验与复核** | 每分块编译 `.gp` + 全量 `alphaTab` 视觉 Diff + 5–7 次串行修复命令 + 整块重写 | 分块仅做标准库快检；全曲单命令 `gate` + 仅告警小节上下对比条 + `patch` 局部修补 | 按 `<= 15%–20%` 复核占比目标估算，预计减少约 80%–85% 无异常小节视觉复核，并将每轮修复回合从 5–7 轮压至 1 轮 |
| **提示词上下文** | `SKILL.md`（347 行）全量加载 | 瘦身 `SKILL.md`（`<= 200` 行，细则外移按需参考文档），`repair_feedback.md` 仅列失败小节 | 降低每轮系统提示与修复上下文固定开销 |

### 2. 无环模块拆分与职责边界

将 3,146 行的 `src/pdf_tools/tab_string_guard.py` 拆分为 4 个单向无环模块加 1 个兼容 CLI 门面，并将 `src/gp_builder/` 的共享乐谱遍历与 `analysis.json ↔ score.json` 校验收敛到纯标准库模块 `src/gp_builder/score_analysis.py`。依赖严格单向（`src/pdf_tools` → `src/gp_builder`，严禁反向依赖）：

```text
src/pdf_tools/
├── cv_primitives.py        <-- Pillow/NumPy 底层原语：1D 游程、倾斜估计、水平滤波、二值化与连通域
├── staff_geometry.py       <-- 依赖 cv_primitives (+ 可选 PyMuPDF)；无状态按需谱表/小节线几何提取 + 公共 bar badge/offset 辅助
├── slice_systems.py        <-- 依赖 cv_primitives；Grand Staff 页面切片与 systems_manifest.json 输出
├── guide_renderer.py       <-- 依赖 staff_geometry；纯视觉引导渲染与上下对比条合成，严禁导入 score_auditor 或任何连通域检测函数
├── score_auditor.py        <-- 依赖 cv_primitives + staff_geometry + src.gp_builder.score_analysis；独立盲审器 + 豁免匹配 + inspect.json 校验
├── audit_feedback.py       <-- 依赖 src.gp_builder.score_analysis + staff_geometry；生成聚焦 repair_feedback.md
└── tab_string_guard.py     <-- 薄兼容 CLI 门面 (guide / bars-guide / audit / audit-album / review-strips / gate)，转发至上述模块

src/gp_builder/             <-- 严格纯 Python 标准库（零第三方依赖）
├── score_analysis.py       <-- 共享乐谱遍历、有理数起音与休止符事件流、跨声部同音检测、小节规范哈希、analysis↔score 校验
├── music_theory.py         <-- 既有音高与调号标准库模块（保持不变）
├── validator.py            <-- 依赖 score_analysis + music_theory；强制 capo_impacts_notation、修复 chunk-mode、严禁悬空滑音
├── assemble.py             <-- 依赖 score_analysis + validator；修复跨块状态继承与冲突报错
├── grid_shorthand.py       <-- 依赖 score_analysis + music_theory；chunk-mode 省略未声明默认值 + 最小化 patch --allow-bars
└── compiler.py             <-- 依赖 score_analysis + music_theory + validator（更新 _extract_voices 导入，编译路径保持不变）

src/eval/
└── benchmark.py            <-- Phase 0 离线确定性评测器（只读汇总磁盘产物与外部会话 Token JSON）
```

**读写隔离不变量**：
`guide_renderer.py` 在导入图上禁止导入 `score_auditor.py`、`detect_measure_string_blobs` 或 `_cluster_onset_columns`。`render_guided_bar()` 移除全部由 CV 连通域派生的叠加物——包括 `CV blobs:` 页脚、蓝色虚线 CV 起音对齐线、列序号、弦位圆点、`blue lines = CV TAB x-onsets` 标题文案，以及 `bars_guided_manifest.json` 中的 `blob_counts_by_string`、`onset_column_count` 与 `onset_columns_x_norm` 字段；仅保留纯几何六色弦线、小节线边界及基于 `time_signature` 的均匀节拍参考刻度。

### 3. 精简数据契约（复用既有产物，不增设持久化缓存文件）

不新增持久化 `geometry.json`、运行时 `telemetry.json` 边车或独立 `bounds.json`，改为最小化扩展既有文件并保持对无 `schema_version` 存量目录的零迁移兼容：

#### 3.1 `systems_manifest.json`（增量扩展，兼容无版本号 v1）

在现有 `SystemCrop` 字段外，每条 `systems[]` 新增 `page_width_px`、`page_height_px`（用于 PDF 点坐标到切片像素坐标的精确映射，无须重开整页 PNG），顶层新增：
*   `schema_version`: `"1.0"`
*   `source_pdf`: `string | null`（相对 `systems_manifest.json` 所在父目录的 POSIX 路径，兼容绝对路径回退，供 `staff_geometry.py` 按需提取精准矢量谱线与小节线；缺失时自动回退至光栅路径）

`staff_geometry.py` 保持无状态按需计算（单曲耗时仅约 1–2 秒），避免缓存过期与 Stage 1 ↔ `analysis.json` 的顺序循环依赖；`global_bar` 与 `barline_match` 仅在 Stage 4 传入 `analysis.json` 后动态绑定。

#### 3.2 `analysis.json`（对齐现行 `systems_map` / `musical_setup` 结构，兼容 v1）

严格沿用代码库现行结构（顶层 `systems_map`、嵌套 `musical_setup`、可选 `display_bar_start` 与 `civ_barre_spans`），仅新增：
*   `schema_version`: `"2.0"`（可选，缺失按 v1 解析）
*   `musical_setup.capo_impacts_notation`: `boolean`（当 `capo > 0` 且 `schema_version == "2.0"` 时必填；对省略字段的旧 v1 夹具按缺省跳过校验，确保既有单测兼容）

#### 3.3 `inspect.json`（`verify_render.mjs` 增量扩展）

在现有 `inspect.json` 中新增：
*   每小节 `bars[]` 上当 `mb.isAnacrusis === true` 时写入 `"isAnacrusis": true`。
*   顶层 `bounds` 对象（源自 `@coderline/alphatab@1.9.0` 渲染期内存已有的 `renderer.boundsLookup`），按字符串化 1-based 小节号索引：
    ```json
    "bounds": {
      "1": {
        "content_x_range": [128.4, 412.0],
        "beats": [{"onset_num": 0, "onset_den": 1, "x_norm": 0.04, "voice": 0, "is_rest": false, "is_grace": false}]
      }
    }
    ```
    提取规则：Grand Staff 中 `MasterBarBounds.bars` 含五线谱与六线谱两条 `BarBounds`，仅取末端 TAB `BarBounds`（`mb.bars[mb.bars.length - 1]`）避免重复；`content_x_range` 推导为 `[min(bb.realBounds.x), mb.realBounds.x + mb.realBounds.w]`（天然扣除行首小节 `preBeatGlyphs` 谱号/调号/拍号前导宽）；每拍 `x_norm` 以 `bb.onNotesX` 对 `content_x_range` 归一化并裁剪至 `[0.0, 1.0]`；`onset_num`/`onset_den` 按 `beat.duration`、`dots`、`tupletNumerator`/`tupletDenominator` 逐拍累计精确有理数（全音符 = `1`，四分音符 = `1/4`，避免 MIDI tick 截断七连音）。
*   `rendered.bars`: `[{"bar": 3, "file": "bar_003.png", "width": 640, "height": 320}]`；开启 `--no-full-svg` 时 `rendered.svgFile = null`、`rendered.systems = []`。

#### 3.4 `audit_waivers.json`（人工专属，禁止 Agent 写入）

仅允许人工在对照原图确认排版怪癖后编辑，**禁止转录 Agent 自动写入**（Agent 如怀疑原谱印刷瑕疵，仅在总结中列出待人工 Stage 5 复核，不可自我豁免）；全局跨产物一致性规则（`ANALYSIS_SCORE_MISMATCH`、`ALPHATAB_INSPECT_MISMATCH`、`BARLINE_COUNT_MISMATCH`）不可豁免：

```json
{
  "schema_version": "1.0",
  "waivers": [
    {
      "bar": 14,
      "rule_code": "ONSET_SHIFT_MEDIUM",
      "string": 3,
      "score_bar_sha256": "<16-char sha256>",
      "reason": "原谱第 14 小节第 3 拍印刷左移，经人工对照原图确认时值无误",
      "verified_by": "lj5409",
      "verified_at": "2027-01-01"
    }
  ]
}
```

*   `string`: 弦级规则填 `1..6`，小节级规则填 `null`。
*   `score_bar_sha256`: `compute_bar_canonical_hash(bar)` 计算为 `sha256(json.dumps(bar_without_number, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")).hexdigest()[:16]`；小节内容被修改导致哈希变化时旧豁免自动失效并记入 `string_audit.json["stale_waivers"]`。

### 4. 先评测、后加固架构（Phase 0 → Tier 1）

#### 4.1 Phase 0：离线确定性评测器（`src/eval/benchmark.py`）

只读汇总参考真值（`score.json` 或 `inspect.json`）、待测 `score.json`、`string_audit.json`、磁盘图像清单（`systems_manifest.json`、`bars_guided_manifest.json`、`review_strips/`）以及可选外部会话 Token JSON（`--tokens-json`），计算：

*   **Exact Attack F1**：基于 `score_analysis.py` 展开的 `(bar, string, fret, rational_onset, is_dead)` 起音事件精确匹配（`is_dead` 区分闷音 `dead: true` 与空弦 `0`；忽略 `tie_end` 重复起音；排除装饰性倚音于主起音集并单列统计；默认按多重集合 `Counter` 匹配）。支持 `--dedup-ref`（对参考谱同小节跨声部同弦同时刻重音去重为集合）与 `--pdf-overrides <json>`（复现 `PDF-verified` 口径）。
*   **Technique F1**：按 `(bar, string, rational_onset, tech_kind)` 核对规范化技法标签：`harmonic:<norm_fret>`（经 `normalize_harmonic_fret()` 统一 `3 -> 3.2`）、`hopo_origin`（`hammer`/`pull`/`origin`/`both` → `isHammerPullOrigin`）、`hopo_dest`（`destination`/`both` → `isHammerPullDestination`）、`slide_shift`（`shift` ↔ `ShiftSlideTo`）、`slide_legato`（`legato` ↔ `LegatoSlideTo`）、`tie_origin`（`tie_start` ↔ `isTieOrigin`）。
*   **Bar-Multiset F1**、**Rest & Duration Exact Accuracy**（按小节逐声部比对含休止符在内的 `(onset, duration, is_rest)` 序列）、**String Shift Rate (`±1/±2`)**（分母为参考总起音数，分子为在每个存在错配的小节中、使 `(string + delta, fret, onset)`（`delta in {-2, -1, +1, +2}`）匹配数净增的偏移音符总数）。
*   **Bar-Level Fault-Exposure Recall**：`flagged_error_bars / total_error_bars`（其中 `error_bar` 定义为 Attack F1 `< 1.0` 或 Rest/Duration 不匹配的小节；`flagged_bar` 为被 `HIGH`/`MEDIUM`/`STRING_SHIFT` 标记且未被 `WAIVED` 豁免的小节）。
*   **Escalated Bar Ratio**：`flagged_bars / total_bars`（控制误报膨胀，避免复核开销抵消精简管线收益）。
*   **Canonical Token Cost Ratio（主验收口径）与 Pixel Load（伴随诊断口径）**：
    *   `session_tokens` 按每阶段记录 `uncached_input_tokens`、`cached_input_tokens`、`output_tokens`、`reasoning_tokens` 以及作为 `uncached_input_tokens` 诊断子集的 `image_tokens`（不重复累加）。
    *   加权成本公式：`effective_cost = uncached_input_tokens * 1.0 + cached_input_tokens * w_cache + (output_tokens + reasoning_tokens) * w_out`（默认按所测模型公开定价倍率配置，例如 `w_cache = 0.25`、`w_out = 4.0`，并同时输出分项原始 Token 表与总美元折算值）。`<= 1/3` 主目标按 `effective_cost_new / effective_cost_baseline <= 1/3` 判定；`total_image_pixels` 作为确定性伴随诊断指标随报告输出。

#### 4.2 Tier 1：确定性盲审加固与零视觉 Token 结构校验

1.  **移除引导侧全部 CV 泄露**：按 §2 读写隔离不变量清理 `guide_renderer.py` 与 `bars_guided_manifest.json`。
2.  **以 `alphaTab` `boundsLookup` 统一非线性起音与休止符审计（`score_auditor.py`）**：
    *   **单引擎光学对齐**：主路径直接消费 `inspect.json` 中的 `bounds` 光学拍横坐标，替代原先对单弦首尾做 `[0, 1]` 归一化的线性启发式。因为 `alphaTab` 已按真实乐谱对数间距排版并扣除了行首谱号/调号/拍号前导宽，该比对天然兼容 `2/4`、`6/8`、密集十六分音符、2 音符弦及首尾休止符空隙（`LEADING_REST_GAP` / `TRAILING_REST_GAP` / `REST_GAP_MISMATCH`），无须在 Tier 1 维护大量魔术像素常数，也不再需要单独的 Tier 2a 模块。仅在离线独立调用 `audit` 且未传入 `--inspect-json` 时保留基于小节列序秩的轻量回退比对。
    *   **多声部垂直起音弦集对齐**：将 `_cluster_onset_columns()` 提取的每列弦集 `col["strings"]` 与 JSON 按有理数起音时刻聚合的多声部同期攻击弦集做顺序动态规划对齐（排除括号延音终点与人工泛音双连通域干扰）；当垂直同列起音被错拆至不同拍位（或反向错合）时触发 `VERTICAL_VOICE_MISALIGNMENT`（`MEDIUM`），针对 `Gemini Helium (Low)` 在 *Intuite* 上 `14.61%` 多声部节奏偏移的成因进行检测。
    *   **休止符事件提取与反馈透传**：`score_analysis.py` 显式提取每声部休止符区间与全休止标记；含休止符或多声部交错的小节在 `repair_feedback.md` 中自动暴露 `LOW` 级起音偏移；`BARLINE_COUNT_MISMATCH` 作为最高优先级阻断块置于 `repair_feedback.md` 顶部。
3.  **收紧未核验的计数豁免**：
    *   `sl_in`（入滑音）：仅当目标数字左侧邻近窗口内存在斜向滑音笔画连通域时允许放宽上界，且单弦上限不超过实测斜向笔画数。
    *   `gr_c`（倚音）：仅在目标数字紧邻位置存在明显小于主数字面积的倚音连通域时允许放宽下界，且单弦豁免上限锁定为 `min(matched_small_blobs, gr_c, 1)`。
    *   `ah_c`（人工泛音）：仅当目标弦存在邻近双连通域对时放行双块豁免。
    *   `tie_end_only_strings`：当该弦在 JSON 中仅含延音终点时，若原图对应弦带存在未加括号且面积达到同小节品位数字中位面积 `>= 0.55` 的独立连通域，标 `MEDIUM`。
    *   `validator.py`：将无相邻同弦目标音符的悬空 `shift` / `legato` 滑音从 `warning` 升级为 `error`（同品位滑音保持 `warning`）。
4.  **跨产物一致性与零视觉 Token `alphaTab` 往返结构比对**：
    *   `analysis.json ↔ score.json`（实现于纯标准库 `score_analysis.py`）：核对 `tuning`、`capo`、`capo_impacts_notation`、`key`、`time_signature`、`display_bar_start` 与 `civ_barre_spans`（兼容 v1 `musical_setup` 嵌套路径，未声明字段跳过不报错）。
    *   `capo > 0` 显式声明：移除 `schema.json` 中 `capo_impacts_notation` 的 `"default": true`；当 `track.capo > 0` 且未显式声明该字段时，`validator.py` 报 `error`。
    *   `score.json ↔ inspect.json` 往返结构比对（`score_auditor.py`）：在规范化已知格式差异后核对小节数、调弦（反转比对 `inspect.json` 的 `tuning.midiHighToLow`）、变调夹、每小节非空声部数、拍数、休止符数（`notes: []` 视为 `isRest=true`）、音符数、延音起点数（`isTieOrigin`）、滑音音符数（`slideIn || slideOut` 按每音符计 1）、自然泛音（`<Fret>0</Fret>` + `normalize_harmonic_fret()` 对齐 `3 -> 3.2` 与 `harmonic.value`）及忽略编译器自动补全的 `HopoDestination`，以检出编译器 XML 属性丢失。

#### 4.3 Tier 1 规范规则码、判定阈值与豁免作用域

| 规则码 (`rule_code`) | 默认级别 | `audit_waivers.json` `string` 作用域 | 说明（含存量类别映射） |
| :--- | :--- | :--- | :--- |
| `BARLINE_COUNT_MISMATCH` | `HIGH` | 不可豁免 | 系统实测小节线数与 `analysis.json` `systems_map` 不一致 |
| `ANALYSIS_SCORE_MISMATCH` | `HIGH` | 不可豁免 | `analysis.json` 与 `score.json` 元数据或横按标注不一致 |
| `ALPHATAB_INSPECT_MISMATCH` | `HIGH` | 不可豁免 | `score.json` 与 `alphaTab` `inspect.json` 往返结构不一致 |
| `MISSING_BAR_IN_JSON` | `HIGH` | `null` | 映射小节在 `score.json` 中缺失（沿用存量类别） |
| `STRING_SHIFT` | `HIGH` (`SHIFT`) | `null` | 整小节疑似 `±1/±2` 弦位错行（兼容原 `COUNT_SWAP_CANDIDATE` 映射） |
| `MISSING_JSON_STRING` / `EXTRA_JSON_STRING` | `HIGH` | `1..6` | 单弦有墨迹但 JSON 无音符（或反向） |
| `BLOB_COUNT_MISMATCH` | `HIGH` / `MEDIUM` | `1..6` | 单弦起音数超出收紧后的允许区间 |
| `TIE_END_UNEXPECTED_ATTACK` | `MEDIUM` | `1..6` | 仅延音终点弦上出现非括号高面积新起音块 |
| `VERTICAL_VOICE_MISALIGNMENT` | `MEDIUM` | `null` | 多声部垂直起音弦集与 JSON 同期起音错位 |
| `ONSET_SHIFT_MEDIUM` / `ONSET_SHIFT_LOW` | `MEDIUM` / `LOW` | `null` | 基于 `boundsLookup`（或列序回退）的小节起音横坐标偏移 |
| `LEADING_REST_GAP` / `TRAILING_REST_GAP` / `REST_GAP_MISMATCH` | `MEDIUM` | `null` | 小节首尾或中段休止符空隙与光学排版不匹配 |

#### 4.4 单次渲染按需裁切与 `[原图 / 渲染图]` 上下对比条

当 `gate` 发现存在告警小节集合 `F` 时（无需重渲多遍孤立小节，避免破坏跨小节延音线与重绘谱号）：
1.  `guide_renderer.py`（`bars-guide --bars <F>`）仅对 `F` 生成纯几何 1.5× 引导裁剪图（无 CV 叠加）。
2.  `verify_render.mjs --bars <F> --bar-crops --no-full-svg` 保持完整谱面排版（跳过 `settings.display.startBar`/`barCount`），按 `mb.realBounds.x`/`mb.realBounds.w`（水平）与对应系统 partial 的 `partial.y`/`partial.height`（垂直，避免 `topPadding` 偏移）通过 SVG `viewBox` 裁出 `bar_NNN.png`（写入前清理旧 `bar_*.png`），输出至独立目录 `render_bars/`（不覆盖首遍 `render/inspect.json`）。
3.  `guide_renderer.py`（`review-strips`）将同一小节原图裁剪与 `alphaTab` 渲染图按 `max(orig_w, rend_w)` 等宽缩放后上下垂直拼接（上方原图、下方渲染图，附 `Bar N` 顶栏），输出 `review_strips/bar_NNN_compare.png`。

### 5. 存量缺陷修复

1.  **`assemble.py` 跨分块状态继承与冲突拦截**：不再向不存在的 `bar.default_dynamic` 字段写入；对后续分块显式声明的 `default_dynamic` 变更（相对前块头/末尾生效力度），单列注入至该分块首小节各活跃声部第 0 拍的 `beat["dynamic"]`（未显式设力度时）。`grid_shorthand.py --chunk-mode` 省略未显式声明的顶层 `time_signature`、`key`、`tempo` 与 `track` 键；`assemble.py` 将小节级属性视为曲中状态变更的唯一真源，仅对 `time_signature`、`key`（省略 `mode` 视为 `"Major"`）、`tempo`（规范化数字与 `{bpm, unit}`）与 `triplet_feel` 执行冲突检查（不校验未声明 `track` 且豁免 `default_dynamic`）：若后续分块显式声明的顶层状态与前块末尾生效状态冲突且首小节未显式覆写，直接报错阻断。
2.  **`validator.py --chunk-mode` 边界修复**：在 `chunk_mode=True` 下，仅当 `b_num == base_bar_num and base_bar_num > 1` 时放行首小节首个非倚音拍（`non_grace[0]`）的 `tie_end` 与首拍的 `hopo in ("destination", "both")`（全曲模式下同步为 `hopo == "both"` 补齐前驱校验）；仅当 `b_num == base_bar_num + len(bars) - 1` 时放行末小节末拍的 `tie_start`、`hopo in ("origin", "both", "hammer", "pull")` 与 `slide in ("shift", "legato")`；完整跨块配对校验由 `assemble.py` 合并后全曲模式执行。
3.  **`grid_shorthand.py` 最小化 `patch --allow-bars`**：新增 `python -m src.gp_builder.grid_shorthand patch <base.json> <patch.grid.txt> --allow-bars <list> -o <out.json>`（`<list>` 支持 `3,7,12-14` 离散与区间语法）。解析补丁小节时按小节号逐小节从 `<base.json>` 注入当时生效的拍号/调号/速度/调弦/变调夹；允许整小节替换 `allow-bars` 内小节；对相邻锁定小节 `bar ± 1` 仅在边界拍（`bar - 1` 末非倚音拍、`bar + 1` 首非倚音拍）校验其余 DSL 字段未变后原位合并 `tie_start`/`tie_end`（保留 `<base.json>` 中非 DSL 字段如指法/推弦/和弦）；若含越界小节号、顶层头变更、非允许小节改动或合并后全曲 `validate_score()` 失败，均以退出码 `1` 拒绝且不写出 `-o`。
4.  **`tools/tablens_setup.py doctor` 退出码分级**：将 `python >= 3.12`、`PIL`、`numpy`、`node`、`tools/alphatab_verify/node_modules`、`src/gp_builder/template` 划为必选依赖（任一缺失返回退出码 `1`）；将 `config` 文件、`fitz`（PyMuPDF）与 `gp8_exe` 划为带提示的可选检查（默认退出码 `0`，仅在 `--strict` 时返回 `1`）。
5.  **`tools/alphatab_verify/package.json` 精确锁版**：将 `@coderline/alphatab` 精确锁定为已验证版本 `"1.9.0"`、`@resvg/resvg-js` 锁定为 `"2.6.2"` 并同步更新 `package-lock.json`。

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: 将 TabLens 改造成特定 Agent Harness 专有插件

*   **Pros**：可借助宿主生命周期 Hook 或自定义 UI 减少 `SKILL.md` 流程指令。
*   **Cons**：各 Harness 插件规范不兼容，绑定单一平台会丧失跨平台可移植性，且宿主 Hook 无法替代底层确定性乐理与几何校验。
*   **Reason for Rejection**：确定性校验与编排应下沉至与 Harness 无关的 Python/Node CLI，通用 `SKILL.md` 作为跨平台入口。

### Alternative B: 引入 `homr` / `oemer` 等外部 ML/OMR 运行时提取五线谱节奏骨架

*   **Pros**：理论上可从五线谱光栅图提取 MusicXML 节奏骨架，缓解轻量模型时值负担。
*   **Cons**：`liebharc/homr` 包含 AGPL-3.0 代码与 CC BY-SA 4.0 权重，默认按钢琴大谱表分组且连音/拍号误差较高；引入 PyTorch/ONNX 显著增加部署负担，带误差的骨架还会锚定误导读谱模型。
*   **Reason for Rejection**：许可协议、部署重量与连音/拍号误差均不可接受，不引入外部 ML 运行时。

### Alternative C: 用纯 NumPy/Pillow 编写光栅级符杠、符尾与休止符形态学分类器（Tier 3）

*   **Pros**：无外部 ML 依赖，本地零 Token 识别时值。
*   **Cons**：不同出版社字体、扫描噪点与倾斜畸变会导致纯形态学启发式跨版面鲁棒性低、阈值维护成本高；误判回灌读谱端还会引发循环确认。
*   **Reason for Rejection**：改用 `alphaTab` `boundsLookup` 合成光学坐标比对与确定性起音/休止符空隙审计，不手写光栅 OMR 符号分类器。

### Alternative D: 在 Python 工具链中内嵌多厂商 LLM API 客户端实现自动跨模型路由

*   **Pros**：脚本可自动用低价模型跑初稿、再将异常小节路由至旗舰模型。
*   **Cons**：破坏与 Agent Harness 解耦的定位，引入额外 API Key 安全、计费与 SDK 维护负担。
*   **Reason for Rejection**：Python/Node 工具链严格保持离线确定性，不内嵌 LLM API 客户端。

### Alternative E: 放弃 Guitar Pro 8 Stage 5，改用 `alphaTab` 与自建 Web 审校 UI

*   **Pros**：无本地 GUI 依赖。
*   **Cons**：`alphaTab` 忽略 GPIF 泛音基音字段（见 Non-Goals），无法检出 GP8 泛音偏移与等音拼写错误；目标用户本就以 `.gp` 为交付物并已安装 GP8，自建 Web UI 也会明显拉长周期。
*   **Reason for Rejection**：Guitar Pro 8 保留为 Stage 5 必选终审真值；Web 审校 UI 留待后续周期。

### Alternative F: 保留全曲 1.5× `bars_guided` 与 Stage 3 全量视觉 Diff，仅压缩文字提示词

*   **Pros**：图像流程零改动。
*   **Cons**：图像像素冗余与多回合分块渲染是主要成本来源，仅删减文字提示无法把总成本压至 `<= 1/3`。
*   **Reason for Rejection**：必须同时削减图像发送面积、消除分块编译渲染与压缩修复回合数。

### Alternative G: 将“轻量模型全曲初稿 + 旗舰模型选择性升级”作为 3× 降本主路径

*   **Pros**：单次初稿调用单价更低，在单声部稀疏曲目上有理论成本优势。
*   **Cons**：按 `Gemini Helium (Low)` 在 *Intuite* 上 `14.61%` 的音符级节奏偏移测算，在独立错误假设下每小节 6–12 个起音对应约 `61%–85%` 的小节至少含一处缺陷（即便存在同小节聚集，仍有大量小节需升级）；收紧门控会导致返工与多轮上下文总成本反超单模型旗舰精简流程，放宽门控则会拉低 Exact Attack F1；且主流通用 Agent Harness 无法在单会话内动态切换模型。
*   **Reason for Rejection**：3× 降本主路径锁定为单模型旗舰精简 + 按需局部复核。

### Alternative H: 持久化 `geometry.json` 缓存并同步落地 Tier 2 CV 检测器与 `chunk_boundary` 协议

*   **Pros**：理论上减少重复几何计算，一步覆盖数字原型离群与跨块显式状态声明。
*   **Cons**：`geometry.json` 与 `systems_manifest.json` 重叠约 60% 且引入缓存失效负担与 Stage 1 ↔ `analysis.json` 循环依赖；`chunk_boundary` 重复了边界拍已有信息并破坏并行分块；未跑 Phase 0 就实现 Tier 2b/2c 无法评估净召回与误报代价。
*   **Reason for Rejection**：本轮采用无状态 `staff_geometry` + 现有 `systems_manifest.json`、简化 `--chunk-mode` 边界放行，并将 Tier 2b/2c 留待 Phase 0 数据证实缺口后再立项。

--------------------------------------------------------------------------------

## Risks & Limits

*   **移除 Stage 2 `bars_guided` 后的静默误读风险**：若旗舰模型在密集小节上出现品位数字误读（如 `3/5/6/8`）且该小节起音数与光学位置均正确，Tier 1 确定性审计无法检出。**缓解**：Phase 0 在 *Intuite* 与 *Like A Star* 上做严格 A/B 验收；若 Exact Attack F1 出现任何降级，启用 §1 的纯几何高密度小节前置裁剪预案，并在后续周期评估数字原型 NCC 或矢量文本层审计后端。
*   **多轮上下文与思考 Token 占比高于预期导致未达 `<= 1/3`**：若 Phase 0 剖析显示会话成本由多轮文本/思考主导而非图像像素，仅削减图像无法达成 3× 降本。**缓解**：本设计已同步纳入 Stage 3 去分块编译、Stage 4 单命令 `gate`（压缩至 1 回合）、`grid_shorthand patch` 局部补丁与 `SKILL.md` 瘦身；必要时在 `SKILL.md` 中引导按分块/修复阶段使用短上下文子任务。
*   **审计误报率超标（复核占比 `> 20%`）或修复振荡**：过多误报会导致局部复核成本反超基线。**缓解**：以 `alphaTab` `boundsLookup` 替代脆弱的线性魔术常数，设置 `max_repair_rounds = 3` 硬熔断，并通过 Phase 0 评测器直接监控 `Escalated Bar Ratio`。
*   **适用边界与已知限制**：本轮工具链面向单轨 6 弦 Grand Staff 吉他指弹谱，基准测试覆盖 `30–120` 小节单曲、本地可信工作目录输入；不覆盖纯六线谱/纯五线谱、非 6 弦乐器或多轨合奏；Guitar Pro 8 Stage 5 仍为泛音与记号的最终人工/GUI 真值，离线流程不可替代。

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy（安全、隐私与版权隔离）**
    *   仓库内严禁提交个人绝对路径、个人姓名、用户 `.gps` 样式表二进制、Guitar Pro 8 模板资产或任何受版权保护的谱面扫描件与参考 `.gp`；本地基准样本与运行产物全部留存于 `.gitignore` 覆盖的 `workspace/` / `output/` 目录。
    *   工具链完全离线运行，不收集遥测外传，不读取或保存任何 LLM API Key。
*   **Performance & Token Budget（性能与 Token 预算约束）**
    *   **Token 预算**：在 Grand Staff 基准上，单模型精简管线按 §4.1 统一口径计算的加权总 Token 成本降至 Phase 0 冻结 `Gemini Neon` 基线的 `<= 1/3`，审计触发的复核小节占比 `<= 15%–20%`。
    *   **本地运行时延**：在常规桌面/笔记本 CPU 上，100 小节单曲的 Stage 1 切片与引导图生成、以及单次 Stage 4 `gate` 全流程离线执行时间均应 `<= 15 s`。
    *   **依赖上限**：Python 必选依赖保持 `Pillow + NumPy`（PDF 输入与重编书稿可选 `PyMuPDF`）；`src/gp_builder/` 严格仅依赖 Python 标准库。
*   **Backward Compatibility & Rollback（向后兼容与回退策略）**
    *   存量工作目录（无 `schema_version` 的 `analysis.json` 与 `systems_manifest.json`）保持零迁移兼容。
    *   `src/pdf_tools/tab_string_guard.py` 保留既有全部子命令与公开/测试导入符号（详见 Detailed Plan #11），作为无环拆分模块的兼容门面。
    *   `validator.py` 对 `capo > 0` 缺少 `capo_impacts_notation` 报硬错误是唯一有意引入的严格校验变更；存量脚本在 `track` 中显式补充 `"capo_impacts_notation": false|true` 即可通过。

--------------------------------------------------------------------------------

## Additional Resources

*   仓库核心文档：[SKILL.md](../../SKILL.md)、[GP8_SCHEMA.md](../../src/gp_builder/GP8_SCHEMA.md)、[GRID_SHORTHAND.md](../../src/gp_builder/GRID_SHORTHAND.md)、[schema.json](../../src/gp_builder/schema.json)
*   外部代码与议题核实：[CoderLine/alphaTab](https://github.com/CoderLine/alphaTab)（本地已验证 `1.9.0` 及上游 `v1.10.0` `GpifParser.ts` / `BoundsLookup`）；[liebharc/homr](https://github.com/liebharc/homr)（README 及 Issues #18 / #193）。

## Future Improvements

*   **纯六线谱（带符干 `tab-only-stemmed`）支持**：待完成 1–2 首真实样本收集与 GP8 纯六线谱视图（`PartConfiguration` / `score.gpss`）实机核验后，另行立项支持印刷带符干纯六线谱输入与纯六线谱 `.gp` 输出。
*   **Phase-0 数据门控的高阶零 ML 审计项**：若 Phase 0 + Tier 1 实测显示静默品位误读或重复段偶发遗漏超过阈值，再独立立项同谱数字原型 NCC 离群检测、跨小节视觉复现分歧检测，以及针对矢量 PDF 独立盲审器的 `VectorObservationExtractor` 文本层后端。
*   **`grid_shorthand.py` 额外技法语法扩展**：按需补齐 `bend`（GP8 单位 `50 = 1 semitone`）、`staccato`、`tenuto`、`heavy_accent`、`pitch_override`、左右手指法（`right_finger` 小写 `p/i/m/a/c`）与 `tap/pinch/semi/feedback` 泛音等往返语法，并配合带分隔符的词法规范避免与 `#` 注释或修饰符冲突。
*   **可选跨模型交接与本地 Web 审校 UI**：在单模型主路径稳定后，再评估独立文件交接包、轻量本地审校界面与 MusicXML 4.0 导出。

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Phase Execution & Checkpoint Table

严格按 **Phase 0 → Phase 1 → Phase 2** 顺序交付，每个阶段结束均对应可独立运行的绿色验证检查点：

| 阶段 | 范围与目标文件 | 阶段验收检查点（必须全绿） |
| :--- | :--- | :--- |
| **Phase 0（评测基线与底层依赖固定）** | #1 `score_analysis.py`、#2 `src/eval/benchmark.py`、#3 `package.json` + `package-lock.json`、#4 `verify_render.mjs`（`boundsLookup` 嵌入 `inspect.json` + 离散 `--bar-crops`）、#5 `tablens_setup.py`、#13 `compiler.py`（更新 `_extract_voices` 导入）、#16 `tests/test_eval.py` | `npm ci` + `python -m unittest tests/test_gp_builder.py tests/test_eval.py` + `python tools/tablens_setup.py doctor` 通过；冻结 *Intuite* / *Like A Star* 旧基线 `frozen_baseline.json` |
| **Phase 1（无环解耦、Tier 1 盲审加固与存量修复）** | #6 `cv_primitives.py`、#7 `staff_geometry.py`、#8 `slice_systems.py`、#9 `guide_renderer.py`、#10 `score_auditor.py`、#11 `tab_string_guard.py`（含 `gate` & `review-strips`）、#12 `audit_feedback.py`、#14 `schema.json` + `validator.py` + `assemble.py` + `grid_shorthand.py`（`patch --allow-bars`）、#15 `gp_builder/__init__.py` + `__main__.py` + `pdf_tools/__init__.py`、#16 全部单测与夹具更新 | `python -m unittest discover -s tests -v` 全绿（含 AST 模块隔离断言与纯标准库断言）；`verify_render.mjs --bars 1,3-4 --bar-crops` 退出码 `0` |
| **Phase 2（精简流程文档同步与 E2E 基准验收）** | #17 `SKILL.md` + `docs/WORKFLOW_REFERENCE.md`、#18 `GRID_SHORTHAND.md` + `README*.md` + 子目录 `README.md` | `SKILL.md <= 200` 行；`git status --short` + `git diff` 卫生检查通过；在 *Intuite* / *Like A Star* 上跑通 `benchmark.py eval` 验收 `<= 1/3` 加权成本与 F1 零降级 |

### Target Files to Create/Modify

#### 1. `src/gp_builder/score_analysis.py` (Create) — Phase 0

*   **Type / Scope**: Python 标准库共享模块（零第三方依赖）
*   **Proposed Changes**:
    1.  收敛共享乐谱遍历与起音分析：
        *   `extract_voices(bar) -> dict[int, list[dict]]`（统一单声部 `beats` 简写与多声部 `voices`）。
        *   `iter_bar_voice_events(bar) -> dict[int, list[dict]]`（每事件返回 `{onset: Fraction, duration: Fraction, is_rest: bool, is_grace: bool, notes: list[dict]}`，空 `notes: []` 视为 `is_rest=True`）。
        *   `compute_voice_duration_sums(score) -> dict[int, dict[int, Fraction]]`。
        *   `extract_bar_attack_and_rest_profile(bar, bar_duration) -> dict`（完整包含原 `_extract_bar_json_strings` 的 `strings`、`attack_counts`、`whole_counts`、`slide_in_counts`、`slide_conn_counts`、`grace_counts`、`ah_counts`、`tie_end_only_strings`，并新增 `rest_spans_by_voice`、`is_full_rest` 与 `onset_columns: list[tuple[Fraction, frozenset[int]]]`）。
    2.  统一跨声部同弦同音检测 `find_cross_voice_unisons(bars, *, skip_rests=True, skip_grace=True) -> list[dict]`（每条记录含 `bar`、`onset`、`string`、`hits: list[tuple[int, int, bool]]`，依次为 `(voice_idx, fret, is_tie_end)`，兼容 `assemble.py` 与 `grid_shorthand.py`）。
    3.  提供 `compute_bar_canonical_hash(bar) -> str`（移除 `number` 后 `json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=True)` 做 SHA-256 取前 16 位）与纯标准库 `check_analysis_score_parity(analysis, score) -> list[dict]`（返回 `{rule_code: "ANALYSIS_SCORE_MISMATCH", field, expected, actual, bar}`）：
        *   兼容顶层及 v1 `musical_setup` 嵌套路径，未声明字段跳过不报错。
        *   `tuning` 经 `music_theory.resolve_tuning()` 规范化为 6 弦 MIDI 列表比对；`key` 规范化 `accidentals` 与 `mode`（省略 `mode` 默认 `"Major"`）；`capo` 与 `time_signature` 精确比对；`capo_impacts_notation` 仅当 `analysis` 显式声明或 `schema_version == "2.0"` 且 `capo > 0` 时强制比对；`display_bar_start == 0` 要求 `bars[0].get("anacrusis") is True`；`civ_barre_spans` 接受 `{"bars": "start-end", "text_bar": N, "label"?: "CIV"}` 格式，检查区间内每小节首拍（或 `text_bar` 起始各小节）含非空横按文本（匹配 `label` 或正则 `^C[IVX]+`）。
*   **Rationale**: 消除 `assemble.py` / `grid_shorthand.py` 的跨声部同音检测重复与 `tab_string_guard.py` `_extract_bar_json_strings()` 的休止符盲区，并确保 `gp_builder/__main__.py` 与 `pdf_tools/score_auditor.py` 共用元数据校验而不产生跨包循环依赖。

#### 2. `src/eval/__init__.py`, `src/eval/benchmark.py` & `src/eval/README.md` (Create) — Phase 0

*   **Type / Scope**: Python Phase 0 离线确定性评测包与 CLI（`python -m src.eval.benchmark`）
*   **Proposed Changes**:
    1.  提供两个显式子命令：
        *   `eval`：参数 `--ref <score.json|inspect.json>`、`--pred <score.json>`、`--audit-json <string_audit.json>`、`--work-dir <track_dir>`、`--tokens-json <tokens.json>`、`--w-cache <float=0.25>`、`--w-out <float=4.0>`、`--baseline <frozen_baseline.json>`、`--dedup-ref`、`--pdf-overrides <json>`、`--out-json`、`--out-md`。
        *   `freeze-baseline`：参数 `--eval-json <eval_report.json>`（或复用全部 `eval` 参数）、`--label <str>`、`-o/--out <frozen_baseline.json>`，固化 `{schema_version: "1.0", label, exact_attack_f1, technique_f1, shift_rate, escalated_bar_ratio, total_image_pixels, effective_cost, token_breakdown}`。
    2.  定义输入契约：
        *   `tokens.json`：`{"model": "...", "pricing": {"w_cache": 0.25, "w_out": 4.0, "input_usd_per_1m": null}, "stages": {"stage1": {"uncached_input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "image_tokens": 0}, ...}}`（CLI `--w-cache`/`--w-out` 覆盖文件值）。
        *   `pdf_overrides.json`：`{"bars": {"14": {"replace_bar": {...}} | {"drop_events": [...], "add_events": [...]}}}`，用于在离线计算 `PDF-verified` 口径时覆写参考事件。
    3.  内置 `inspect.json -> score_analysis` 适配器（处理 `tuplet: {numerator, denominator}`、`isRest`、`isTieDestination`、`graceType` 与 `isAnacrusis` 弱起小节时长）；只读扫描 `--work-dir` 中的 `systems_manifest.json`、`bars_guided_manifest.json`、`review_strips/` 与 `string_audit.json` 汇总图像张数、总像素面积、告警/豁免与跳过原因统计；按 §4.1 计算全部 F1、Shift Rate、Fault-Exposure Recall 与加权成本比。
*   **Rationale**: 用只读离线评测器替代跨模块运行时遥测边车，以客观指标验证 `<= 1/3` 成本目标与零降级底线。

#### 3. `tools/alphatab_verify/package.json` & `tools/alphatab_verify/package-lock.json` (Modify) — Phase 0

*   **Type / Scope**: Node.js 依赖清单与锁文件
*   **Proposed Changes**: 将 `"@coderline/alphatab": "latest"` 精确锁定为 `"1.9.0"`、将 `"@resvg/resvg-js": "latest"` 精确锁定为 `"2.6.2"`，并同步更新 `package-lock.json`（使用 `npm ci` 验证）。
*   **Rationale**: 防止 `latest` 静默升级破坏 `renderer.boundsLookup` 与离线渲染一致性。

#### 4. `tools/alphatab_verify/verify_render.mjs` (Modify) — Phase 0

*   **Type / Scope**: Node.js 无头 `.gp` 校验与渲染 CLI
*   **Proposed Changes**:
    1.  在 `inspect.json` 的 `bars[]` 导出中，若 `mb.isAnacrusis === true` 则写入 `"isAnacrusis": true`。
    2.  在单次 `ScoreRenderer` 渲染后遍历 `renderer.boundsLookup`：取 Grand Staff 末端 TAB `BarBounds`（`mb.bars[mb.bars.length - 1]`），以 `content_x_range = [min(bb.realBounds.x), mb.realBounds.x + mb.realBounds.w]` 与 `bb.onNotesX` 归一化各拍横坐标，按 `beat.duration`/`dots`/`tupletNumerator`/`tupletDenominator` 累计精确有理数 `onset_num`/`onset_den`（含 `voice`、`is_rest`、`is_grace`），写入 `inspect.json["bounds"]`。
    3.  扩展 `--bars` 参数支持逗号分隔的离散小节与区间混合格式（如 `3,7,12-14`）；未传 `--bar-crops` 时按外接跨度渲染系统图。
    4.  新增 `--bar-crops` 与 `--no-full-svg`：`--bar-crops` 强制完整谱面排版（跳过 `settings.display.startBar`/`barCount`，未传 `--bars` 时裁切全部小节），按 `mb.realBounds.x`/`mb.realBounds.w` 与对应系统 partial 的 `partial.y`/`partial.height` 构造单小节 SVG `viewBox` 并经 `@resvg/resvg-js` 渲染 `bar_NNN.png`（写入前清理残留 `bar_*.png`）；`--no-full-svg` 时不写整页 SVG 与 `sys_*.png`（不删除其他目录文件），在 `inspect.json` 中置 `rendered.svgFile = null`、`rendered.systems = []` 并记录 `rendered.bars`。
*   **Rationale**: 以一次离线渲染同时为 Tier 1 光学起音对齐提供坐标、为 Stage 4 局部对比条提供保真单小节渲染图。

#### 5. `tools/tablens_setup.py` (Modify) — Phase 0

*   **Type / Scope**: Python 环境配置与体检 CLI
*   **Proposed Changes**: 在 `doctor` 子解析器新增 `--strict` 选项，修正 `cmd_doctor()` 退出码与尾部提示文案：将 `python >= 3.12`、`PIL`、`numpy`、`node`、`tools/alphatab_verify/node_modules`、`src/gp_builder/template` 划为必选依赖（任一缺失打印必选失败提示并返回退出码 `1`）；将 `config` 配置文件、`fitz`（PyMuPDF）与 `gp8_exe` 划为可选检查（缺失时打印可选告警，默认返回退出码 `0`，`--strict` 时返回 `1`）。
*   **Rationale**: 修复 `doctor` 缺必选依赖仍返回 `0` 的存量缺陷，同时确保未执行 `init` 的 CI/新环境体检可预测通过。

#### 6. `src/pdf_tools/cv_primitives.py` (Create) — Phase 1

*   **Type / Scope**: Python CV 底层原语模块（仅依赖 `Pillow` + `NumPy`）
*   **Proposed Changes**: 抽取并统一 `slice_systems.py` 与 `tab_string_guard.py` 重复实现的底层函数：`find_runs_1d`、`bridge_runs_1d`、`longest_bridged_run`、`keep_horizontal_runs`、`shear_ink`、`estimate_skew_slope(ink, *, min_height_px=160, min_width_px=320, energy_power=3, max_deg=2.2, fine_step=0.03)`（在 `[::2, ::4]` 下采样前对原始 `ink.shape` 做尺寸保护；`slice_systems.py` 传入 `min_height_px=200, min_width_px=400, energy_power=2, max_deg=2.0, fine_step=0.04`）、`binarize_ink` 与纯 NumPy 连通域标记辅助函数。
*   **Rationale**: 消除两份大文件间的代码拷贝与算法漂移，并保持与现行两处下采样门槛完全等价。

#### 7. `src/pdf_tools/staff_geometry.py` (Create) — Phase 1

*   **Type / Scope**: Python 无状态几何提取与公共标号模块（仅依赖 `cv_primitives` + 可选 `PyMuPDF`）
*   **Proposed Changes**:
    1.  迁移 `TabGeometry`、`detect_tab_geometry(image_path, ..., manifest_entry=None, source_pdf=None)`、倾斜估计、TAB 谱号末端与小节线检测逻辑，保持无状态按需计算（未显式传入 `manifest_entry` 时自动查找同目录 `systems_manifest.json`）。
    2.  当 `systems_manifest.json` 提供 `source_pdf`（相对 `systems_manifest.json` 父目录解析，兼容绝对路径）与 `page_width_px`/`page_height_px` 且本机可用 `PyMuPDF` 时，优先通过 `page.get_drawings()` 提取 6 根 TAB 谱线与同时贯通五线谱与六线谱垂直跨度的矢量小节线（排除仅跨 6 弦的矢量扫弦箭头），`tab_clef_end_x` 复用现有光栅检测；任一条件缺失时自动回退至 `cv_primitives` 光栅路径。
    3.  承接 `_format_bar_badge` 与 `_resolve_display_bar_offset` 作为公共叶子辅助函数，供 `guide_renderer`、`score_auditor`、`audit_feedback` 共用。
*   **Rationale**: 隔离几何计算职责，利用矢量坐标提升精度，同时避免跨阶段缓存失效问题与 `audit_feedback.py` 反向导入 CLI 门面。

#### 8. `src/pdf_tools/slice_systems.py` (Modify) — Phase 1

*   **Type / Scope**: Python 页面切片与 Stage 1 CLI（依赖 `cv_primitives`）
*   **Proposed Changes**:
    1.  复用 `cv_primitives` 删除重复形态学与倾斜辅助函数（保持 `len(vec_staves) >= 2` 矢量保护不变，确保单系统 Grand Staff 2 条谱表正常走矢量路径且混合扫描页误检单条 5 线时安全回退光栅）。
    2.  在 `SystemCrop` 中补充 `page_width_px` 与 `page_height_px`，并在 `systems_manifest.json` 顶层写入 `schema_version: "1.0"` 与可选 `source_pdf`（相对 `systems_manifest.json` 父目录的 POSIX 路径）。
*   **Rationale**: 消除代码重复，并为下游 `staff_geometry.py` 矢量坐标映射提供完整页面像素尺寸与 PDF 路径。

#### 9. `src/pdf_tools/guide_renderer.py` (Create) — Phase 1

*   **Type / Scope**: Python 纯视觉引导与对比条渲染模块（仅依赖 `staff_geometry` + `Pillow`/`NumPy`，**禁止导入 `score_auditor` 或任何连通域检测函数**）
*   **Proposed Changes**:
    1.  迁移 `render_guided_system()`、`generate_guided_dir()`、`render_guided_bar()` 与 `generate_bars_guided_dir()`（保留已有 `--bars` 离散小节过滤支持）。
    2.  **清除全部 CV 泄露**：从 `render_guided_bar()` 移除 `detect_measure_string_blobs()`、`_cluster_onset_columns()`、蓝色虚线 CV 起音对齐线、列序号、弦位圆点、`blue lines = CV TAB x-onsets` 标题文案及 `CV blobs:` 页脚，仅保留纯几何六色弦线、小节线与基于 `time_signature` 的均匀节拍参考刻度；从 `render_guided_bar()` 返回值与 `bars_guided_manifest.json` 删除 `blob_counts_by_string`、`onset_column_count` 与 `onset_columns_x_norm` 全部三项字段。
    3.  新增 `compose_review_strips(bars_guided_dir, rendered_bars_dir, bar_numbers, out_dir)`：写入前清理目标目录旧 `bar_*_compare.png`，将指定告警小节的原图裁剪与 `verify_render.mjs --bar-crops` 渲染图按 `max(orig_w, rend_w)` 等宽缩放后上下拼接为 `review_strips/bar_NNN_compare.png`（缺失任一输入 PNG 时记录告警并跳过该小节）。
*   **Rationale**: 通过模块级隔离消除引导产物中的 CV 计数与起音泄露，并落地按需单小节上下对比条。

#### 10. `src/pdf_tools/score_auditor.py` (Create) — Phase 1

*   **Type / Scope**: Python 独立盲审引擎（依赖 `cv_primitives` + `staff_geometry` + `src.gp_builder.score_analysis`）
*   **Proposed Changes**:
    1.  迁移 `detect_measure_string_blobs()`、`audit_track()`、`audit_album()`，在 `string_audit.json` 中保留既有摘要字段并增量输出结构化 `bars[].findings[]`（`{rule_code, severity, string, message, waived, waiver_reason}`）、顶层 `global_findings[]`、`stale_waivers[]` 与 `skip_counts{}`（`skipped_count_mismatch`、`skipped_barline_mismatch`、`skipped_unparseable`）。
    2.  **确定性光学起音、休止符与多声部对齐**：
        *   **光学起音与休止符（传入 `--inspect-json`）**：将 `inspect.json["bounds"][bar]["beats"]` 中非倚音、非纯延音终点拍按 `(onset_num, onset_den)` 跨声部合并为预期起音列 `E`（记录 `x_exp` 与 `strings_exp`），用单调序列 DP 将 CV 起音列 `C`（`_cluster_onset_columns()`）与 `E` 对齐（插/删代价 `0.25`，匹配代价 `|x_cv - x_exp|`）；单列偏差 `>= 0.14` 触发 `ONSET_SHIFT_MEDIUM`、`>= 0.08` 触发 `ONSET_SHIFT_LOW`（作用域 `string=null`）；若首个起音列 `x_cv - x_exp_first >= 0.12` 且 JSON 首拍无前导休止符触发 `LEADING_REST_GAP`；若末起音列 `x_exp_last - x_cv >= 0.12` 且 JSON 末拍无尾休止符触发 `TRAILING_REST_GAP`；中段相邻起音列归一化间距差 `>= 0.16` 触发 `REST_GAP_MISMATCH`。未传 `--inspect-json` 时回退为列序秩线性间距比对（同 `0.14`/`0.08` 阈值）。
        *   **多声部垂直起音（`VERTICAL_VOICE_MISALIGNMENT`）**：在同上 DP 对齐（排除括号延音终点与人工泛音双块）后，对每对对齐列比较 `col["strings"]` 与 `strings_exp`；当同小节存在同期起音被拆至不同 CV 列或反向合并导致弦集 Jaccard `< 0.50` 时触发 `MEDIUM`。
    3.  **收紧未核验豁免（确定性视觉阈值）**：
        *   `sl_in`：仅当目标数字左侧 `[x0 - 0.7 * dy, x0]` 窗口存在斜向笔画连通域（`dx >= 0.18 * dy` 且垂直跨度 `>= 0.25 * dy`）时放宽上界，上限 `<= 实测斜向笔画数`。
        *   `gr_c`：在过滤前原始弦带中检测到紧邻主数字 `<= 0.8 * dy` 的小连通域（面积 `< 0.45 * median_digit_ink_px`）或主数字因粘连宽度 `>= 1.35 * median_digit_w` 时放宽下界，单弦上限 `min(matched, gr_c, 1)`。
        *   `ah_c`：目标弦存在邻近双连通域对且中心水平间距 `<= 2.5 * dy`（兼容现行单测 `2.0 * dy`）时放行双块豁免。
        *   `tie_end_only_strings`：排除左右两侧 `0.45 * dy` 内存在细竖弧括号（宽 `<= 0.18 * dy`）的连通域后，若仍存在墨迹像素面积（`top_px + bot_px`）`>= 0.55 * bar_median_digit_ink_px` 的独立连通域，标 `TIE_END_UNEXPECTED_ATTACK`（`MEDIUM`）。
    4.  **跨产物一致性核验**：调用 `score_analysis.check_analysis_score_parity(analysis, score)`；新增 `check_alphatab_inspect_parity(score, inspect_json)`（含 `normalize_harmonic_fret()` 统一 `3 -> 3.2`，按 §4.2 第 4 点规范化比对）。
    5.  **人工专属 `audit_waivers.json` 匹配**：仅对小节/弦级规则按 `(bar, rule_code, string, score_bar_sha256)` 匹配标 `WAIVED`；某小节全部告警均 `WAIVED` 时，`bar["severity"] = "WAIVED"` 且不计入 `summary.high_count`/`medium_count`/`shift_candidate_count`；哈希失配项记入 `stale_waivers[]`。
*   **Rationale**: 补齐 Tier 1 全部审计盲区，以单一光学对齐引擎取代脆弱线性常量，并确保所有阈值与单测契约完全确定。

#### 11. `src/pdf_tools/tab_string_guard.py` (Modify) — Phase 1

*   **Type / Scope**: Python 向后兼容 CLI 门面与复合门控入口
*   **Proposed Changes**:
    1.  精简为薄门面，保留 `guide`、`bars-guide`（含 `--bars`）、`audit`（新增 `--inspect-json`、`--waivers`）、`audit-album` 子命令，并显式保留既有 9 个测试/脚本导入符号的向后兼容导出：`_extract_bar_json_strings`（适配 `score_analysis.extract_bar_attack_and_rest_profile`）、`_format_bar_badge`、`_resolve_display_bar_offset`、`audit_track`、`detect_measure_string_blobs`、`detect_tab_geometry`、`generate_bars_guided_dir`、`render_guided_system`、`render_guided_bar`。
    2.  新增 `review-strips` 子命令（`--bars-guided-dir`、`--rendered-bars-dir`、`--bars`、`--out-dir`）。
    3.  新增复合 `gate` 子命令：
        *   **参数**：二选一输入 `--score-json <path>` 或 `--chunks-dir <dir>`（匹配 `chunk_*.json` 并按各分块 `bars[0]["number"]` 升序合并，写出 `<work_dir>/<slug>_full.json`）、`--systems-dir <dir>`、`--analysis <path>`、`--work-dir <dir>`（默认 `--score-json` 或 `--analysis` 所在父目录）、`--out-gp <path>`（默认 `<work_dir>/<slug>.gp`）、`--waivers <path>`（默认 `<work_dir>/audit_waivers.json` 存在即加载）、`--max-bars <int=25>`（单轮最多生成对比条的小节数，超限时按 `HIGH > SHIFT > MEDIUM` 优先级截断并在报告提示）。
        *   **固定产物布局与执行流**：`assemble`（若传 `--chunks-dir`）→ `validate --analysis` → `compile .gp` → Pass 1 调用 `node tools/alphatab_verify/verify_render.mjs <out.gp> --out-dir <work_dir>/render --no-full-svg`（仅生成 `inspect.json` + `bounds`，满足 `<= 15 s` 时延）→ `score_auditor` 写出 `<work_dir>/string_audit.json` → `audit_feedback` 写出 `<work_dir>/repair_feedback.md` → 若存在未豁免 `HIGH`/`MEDIUM`/`SHIFT` 小节集合 `F`（受 `--max-bars` 截断），自动调用 `bars-guide --bars <F>` 至 `<work_dir>/bars_guided`、Pass 2 调用 `verify_render.mjs --bars <F> --bar-crops --no-full-svg --out-dir <work_dir>/render_bars`（不覆盖 Pass 1 `inspect.json`）及 `review-strips` 至 `<work_dir>/review_strips`。
        *   **退出码真值表**：`0` = `0 HIGH / 0 MEDIUM / 0 SHIFT`（`ONSET_SHIFT_LOW` 与 validator warning 不阻断）；`2` = 存在未豁免的 `HIGH` / `MEDIUM` / `SHIFT` 告警（已生成对比条与 `repair_feedback.md`）；`1` = `assemble`/`validate`/`compile` 报错或 `node`/`verify_render.mjs` 子进程异常（透传 stderr）。
*   **Rationale**: 保持 100% 向后兼容，同时用单条确定性 `gate` 命令把 Stage 4 修复循环的 5–7 次串行工具回合压为 1 次。

#### 12. `src/pdf_tools/audit_feedback.py` (Modify) — Phase 1

*   **Type / Scope**: Python 定向修复清单生成器（标准输出文件名统一为 `repair_feedback.md`）
*   **Proposed Changes**:
    1.  复用 `src.gp_builder.score_analysis`（替换本地 `_compute_voice_sums_by_bar()` 与第 37 行 `_extract_voices` 导入），将 `_format_bar_badge` / `_resolve_display_bar_offset` 导入源改为 `src.pdf_tools.staff_geometry`。
    2.  从 `string_audit.json` 读取并在 `repair_feedback.md` 顶部置顶输出 `BARLINE_COUNT_MISMATCH`、`ANALYSIS_SCORE_MISMATCH` 与 `ALPHATAB_INSPECT_MISMATCH` 阻断块。
    3.  当小节满足明确谓词 `has_rest or len(active_voices) >= 2` 时自动暴露 `ONSET_SHIFT_LOW`；展示 `VERTICAL_VOICE_MISALIGNMENT`、`LEADING_REST_GAP`、`TRAILING_REST_GAP`、`REST_GAP_MISMATCH` 及 `WAIVED` 摘要。
    4.  新增可选 `--review-strips-dir`（默认 `<score_dir>/review_strips`）与 `emit_commands: bool = True`（`gate` 已自动生成对比条时传 `False`）；优先链接已存在的 `review_strips/bar_NNN_compare.png`，未生成时输出含 `bars-guide --bars`、`verify_render.mjs --bars --bar-crops --no-full-svg` 与 `review-strips` 的完整建议命令。
*   **Rationale**: 让模型在修复回合只读取最小必要失败清单与局部上下对比条。

#### 13. `src/gp_builder/compiler.py` (Modify) — Phase 0

*   **Type / Scope**: Python 原生 GP8 `.gp` 编译器
*   **Proposed Changes**: 拆分第 29 行导入，将 `_extract_voices` 改为 `from .score_analysis import extract_voices`（保留 `ValidationError, _normalize_slides, validate_score` 来自 `.validator`），并更新第 530 与 681 行调用点；其余编译逻辑与 `validate=False` 兼容行为不变。
*   **Rationale**: 避免重构 `validator.py` 后产生 `ImportError`。

#### 14. `src/gp_builder/schema.json`, `validator.py`, `assemble.py` & `grid_shorthand.py` (Modify) — Phase 1

*   **Type / Scope**: Python 纯标准库乐谱 Schema、校验、合并与 DSL 工具
*   **Proposed Changes**:
    1.  `schema.json`：移除 `track.capo_impacts_notation` 的 `"default": true` 关键字并更新 `description`，注明 `capo > 0` 时必须显式声明。
    2.  `validator.py`：复用 `score_analysis.extract_voices`（保留 `_extract_voices = extract_voices` 兼容别名）；`track.capo > 0` 且缺少 `capo_impacts_notation` 报 `error`；无目标音符的悬空 `shift`/`legato` 滑音升为 `error`（同品位滑音保持 `warning`）；全曲模式同步为 `hopo == "both"` 补齐前驱校验；`chunk_mode=True` 严格绑定边界小节号守卫——仅当 `b_num == base_bar_num and base_bar_num > 1` 时放行首小节 `non_grace[0]` 的 `tie_end` 与首拍的 `hopo in ("destination", "both")`，仅当 `b_num == base_bar_num + len(bars) - 1` 时放行末小节末拍的 `tie_start`、`hopo in ("origin", "both", "hammer", "pull")` 与 `slide in ("shift", "legato")`。
    3.  `assemble.py`：复用 `score_analysis.find_cross_voice_unisons`（保留 `find_cross_voice_same_string_unisons` 兼容包装）；按 §5 第 1 点处理跨块显式 `default_dynamic`（注入活跃声部第 0 拍 `beat["dynamic"]`），并对显式声明且冲突的顶层 `time_signature`/`key`/`tempo`/`triplet_feel` 报错拦截。
    4.  `grid_shorthand.py`：复用 `score_analysis.find_cross_voice_unisons`（保留 `detect_cross_voice_unisons` 兼容包装供 `audit_feedback.py:35` 导入）；在 `convert --chunk-mode` 与 `check --chunk-mode` 中省略未显式声明的顶层 `time_signature`/`key`/`tempo` 与 `track` 键；按 §5 第 3 点新增最小化 `patch <base.json> <patch.grid.txt> --allow-bars <list> -o <out.json>`（逐小节继承 `<base.json>` 生效拍号/状态、对 `bar ± 1` 仅在边界拍原位合并 `tie_start`/`tie_end` 保留非 DSL 字段、合并后执行全曲 `validate_score()`，失败退出码 `1`）。
*   **Rationale**: 修复变调夹隐式反相、分块模式误报、悬空滑音豁免与跨块状态重置缺陷，并用局部 `patch` 支撑 3× 降本修复循环。

#### 15. `src/gp_builder/__init__.py`, `src/gp_builder/__main__.py` & `src/pdf_tools/__init__.py` (Modify) — Phase 1

*   **Type / Scope**: Python 包导出与 CLI 入口
*   **Proposed Changes**: `src/gp_builder/__init__.py` 的 `__all__` 显式导出 `extract_voices`、`iter_bar_voice_events`、`compute_voice_duration_sums`、`extract_bar_attack_and_rest_profile`、`find_cross_voice_unisons`、`compute_bar_canonical_hash`、`check_analysis_score_parity`；`src/gp_builder/__main__.py` 的 `validate` 命令新增可选 `--analysis <analysis.json>` 参数（文件缺失或非法 JSON 时返回退出码 `2`，与 `input` 行为一致；存在元数据不一致时返回退出码 `1`）；更新 `src/pdf_tools/__init__.py` 包文档字符串。
*   **Rationale**: 提供单命令元数据预检入口并保持 `src/gp_builder/` 零第三方依赖。

#### 16. `tests/smoke_fingerstyle.json`, `tests/test_gp_builder.py`, `tests/test_toolchain_upgrades.py` (Modify) & `tests/test_eval.py` (Create) — Phase 0, Phase 1 & Phase 2

*   **Type / Scope**: 合成夹具与自动化回归测试套件
*   **Proposed Changes**:
    1.  `tests/smoke_fingerstyle.json`：在 `track` 中显式补充 `"capo_impacts_notation": true`（匹配其既有 4 升号 E 大调实音记谱）。
    2.  `tests/test_gp_builder.py`（Phase 1）：更新 `capo=2` 用例并新增缺失 `capo_impacts_notation` 报错测试；新增悬空滑音报错、同品位滑音警告、`validate --chunk-mode` 边界小节号守卫（含 `base_bar_num == 1` 与块中声部延迟进入反例、`hammer`/`pull`/`both`/滑音/前导倚音）、`assemble.py` 跨块 `beat["dynamic"]` 注入与顶层头冲突报错、`validate --analysis`（退出码 `0`/`1`/`2`）、`grid_shorthand patch --allow-bars`（多拍号继承、`bar ± 1` 原位延音合并保留非 DSL 字段、锁定小节拒改），以及 **AST 静态断言**验证 `src/gp_builder/` 仅导入 Python 标准库。
    3.  `tests/test_toolchain_upgrades.py`（Phase 1）：更新第 239 行夹具（为 `display_bar_start: 0` 同步设置 `bars[0]["anacrusis"] = True`），替换第 268 行 `blob_counts_by_string` 断言为零泄露断言（覆盖 `blob_counts_by_string`、`onset_column_count`、`onset_columns_x_norm` 及零蓝线/零页脚），新增 **AST 静态断言**（验证 `guide_renderer.py` 不导入 `score_auditor`、`detect_measure_string_blobs` 或 `_cluster_onset_columns`）；新增 `tab_string_guard` 9 符号门面兼容、1 系统 Grand Staff（2 条矢量谱表）切片测试、基于 `inspect.json` `bounds` 的非线性起音与首尾休止符检测、`VERTICAL_VOICE_MISALIGNMENT`、收紧豁免、`inspect.json` 往返核验（含自然泛音 `3 -> 3.2`）、人工 `audit_waivers.json` 生效与改写哈希失效（`stale_waivers`）、`repair_feedback.md` 置顶 `BARLINE_COUNT_MISMATCH`、`tablens_setup.py doctor`（默认与 `--strict`）退出码、`verify_render.mjs` 离散 `--bars --bar-crops --no-full-svg` 与 `gate` / `review-strips` 集成测试。
    4.  `tests/test_eval.py`（Phase 0）：覆盖 `src/eval/benchmark.py`（`eval`、`freeze-baseline`、`tokens.json`/`pdf_overrides.json`、`inspect.json` 含 `isAnacrusis` 适配、Exact/Technique/Multiset F1、休止符准确率、故障暴露召回率、复核占比、加权 Token 成本比）。
    5.  `tests/test_toolchain_upgrades.py`（Phase 2 追加）：在 Phase 2 完成 `SKILL.md` 瘦身（#17）后追加 `SKILL.md <= 200` 行静态测试断言（不提前放在 Phase 1，避免阻断 Phase 1 检查点）。
*   **Rationale**: 用确定性自动化测试验证每项架构不变量与缺陷修复，并确保各阶段检查点独立全绿。

#### 17. `SKILL.md` (Modify) & `docs/WORKFLOW_REFERENCE.md` (Create) — Phase 2

*   **Type / Scope**: 通用 Agent 技能指令与按需参考手册
*   **Proposed Changes**:
    1.  瘦身 `SKILL.md`（目标由 347 行压缩至 `<= 200` 行）：更新 6 阶段工作流——Stage 1 仅生成 `systems_guided/`；Stage 2 仅发送 `systems_guided/` 并要求显式声明 `capo_impacts_notation`；Stage 3 改为分块 `grid_shorthand check --chunk-mode`；Stage 4 改为单命令 `tab_string_guard gate` + 局部对比条 + `grid_shorthand patch --allow-bars`（上限 3 轮，严禁 Agent 写入 `audit_waivers.json`）；保留黄金法则与 GP8 Stage 5 必选终审。
    2.  将低频细则（GP8 谱面记号方向、泛音基音、Ottavia 规则、人工 `audit_waivers.json` 规范与 Stage 6 PDF 重建细节）外移至 `docs/WORKFLOW_REFERENCE.md` 按需查阅。
*   **Rationale**: 降低每轮 Agent 会话的固定提示词上下文 Token 开销。

#### 18. `src/gp_builder/GRID_SHORTHAND.md`, `README.md`, `README.zh-CN.md` & 子目录 `README.md` (Modify) — Phase 2

*   **Type / Scope**: 项目与子目录文档（`src/README.md`、`src/gp_builder/README.md`、`src/pdf_tools/README.md`、`tools/README.md`、`tools/alphatab_verify/README.md`）
*   **Proposed Changes**: 在 `GRID_SHORTHAND.md` 补充 `patch --allow-bars` 与 `--chunk-mode` 行为说明；在各 README 中更新架构树、单模型精简流程、离线评测器用法与新增 CLI 标志；Phase 0 实测完成后补充新旧基线对比表。
*   **Rationale**: 保持仓库面向用户与后续 Agent 的文档与代码实现一致。

### Verification Plan

*   **Unit & Integration Tests（全量无头回归）**：
    *   `cd tools/alphatab_verify && npm ci`（验证精确锁版可复现安装）。
    *   `python -m unittest discover -s tests -v`（覆盖 `test_gp_builder.py`、`test_toolchain_upgrades.py`、`test_eval.py`，要求 100% 通过；Phase 1 含 `guide_renderer` 与 `src/gp_builder` AST 静态导入图断言，Phase 2 追加 `SKILL.md <= 200` 行检查）。
    *   可选开发环境覆盖率检查（若已安装 `coverage`）：`coverage run --branch -m unittest discover -s tests && coverage report --include="src/gp_builder/score_analysis.py,src/eval/benchmark.py,src/pdf_tools/cv_primitives.py,src/pdf_tools/staff_geometry.py,src/pdf_tools/guide_renderer.py,src/pdf_tools/score_auditor.py"`。
    *   `python tools/tablens_setup.py doctor`（环境完备时退出码 `0`；缺失必选包时退出码 `1`）。
    *   `node tools/alphatab_verify/verify_render.mjs <smoke_grand.gp> --out-dir <dir1> --bars 1,3-4 --bar-crops --no-full-svg` 退出码 `0`，确认 `inspect.json` 含 `bounds` 与 `rendered.bars` 且仅写出目标 `bar_NNN.png`。
*   **Repository Hygiene Check（仓库卫生检查）**：
    *   执行 `git status --short` 与 `git diff` 确认零未跟踪垃圾文件、零个人绝对路径、零版权原谱、零 `.gps`/模板二进制入库。
*   **E2E Benchmark & Acceptance（Phase 0 基线对比验收）**：
    *   冻结本地 Grand Staff 基准（*Intuite* 102 小节、*Like A Star* 31 小节）旧流程的 `frozen_baseline.json`。
    *   在新精简单模型 `Gemini Neon` 管线上重跑同基准，通过 `python -m src.eval.benchmark eval` 验证：
        1.  按 §4.1 统一加权公式计算的 `effective_cost` 降至冻结基线的 `<= 1/3`（同时记录 `total_image_pixels` 与各分项 Token 变化）。
        2.  Exact Attack F1 相比冻结基线零降级（*Intuite* PDF-verified `100.00%`，*Like A Star* Dedup-Ref `>= 99.18%`，弦位偏移 `0.00%`）。
        3.  Escalated Bar Ratio `<= 20%`。
    *   在本地 `Gemini Helium (Low)` 的 *Intuite* / *Like A Star* 产物上统计 Tier 1 修复后的 Exact Attack F1、Bar-Level Fault-Exposure Recall 与残余漏报类别，为后续是否立项数字原型 NCC、复现分歧或矢量文本层审计提供实测依据。

--------------------------------------------------------------------------------

*Drafted with EGM*
