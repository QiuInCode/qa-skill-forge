# 调研总结与架构草案（v0.1，2026-12-05）

> 项目：**qa-skill-forge**（仓库 https://github.com/QiuInCode/qa-skill-forge ）。本文汇总 4 份调研的结论，并给出第一版架构草案。
>
> 原始报告：
> - [01 工具与产品全景](01-tools-landscape.md)
> - [02 Agent Skills 标准与生态](02-agent-skills-ecosystem.md)
> - [03 测试方法论知识库](03-test-methodology.md)
> - [04 学术与工业研究](04-academic-research.md)
>
> 标 ⚠️ 的数据来自二手资料，引用前需要核实。

---

## 1. 一句话定位

**这是一个"测试 SKILL 编译器"。** 它读入任意项目（Web / 移动 / 后端 / 游戏），产出一个**项目专属、跨 Agent 可加载、带证据、可评测、能保鲜**的测试 SKILL。任何 Agent 加载这个 SKILL 后，都能按项目自己的风险、规则和判定标准去做功能、业务、交互和玩法测试。

它不是新的执行引擎。Playwright、Maestro、mobile-mcp、Godot 无头模式这些执行层已经成熟，我们负责的是把它们**编排成某个具体项目的测试打法**。

## 2. 调研核心发现（决定设计的 8 条）

| # | 发现 | 来源 | 对设计的影响 |
|---|---|---|---|
| 1 | **目前没有直接竞品**。最接近的三个各差一块：skill-creator（形态对，但没有测试领域知识）、TestSprite（领域对，但闭源绑云）、Playwright Planner（思路对，但只做 Web E2E） | 01 | 空位存在。差异化在于：全栈多形态 + 可移植 SKILL + oracle 优先 + 玩法/交互 |
| 2 | **模型自生成的 skill 平均几乎没有收益**；人工精选的 skill 约 +16pp；聚焦的 skill 胜过大而全 ⚠️ | 02（SkillsBench） | 生成器不能只"读代码写文档"。每条事实要么被**执行验证过**，要么标出来源和置信度；并设置人工确认检查点 |
| 3 | **Oracle 是最大瓶颈**。LLM 写的断言大多照抄现有实现（会把 bug 固化成预期）；GUI agent 会"幻觉通过"；VLM 识别游戏 glitch 的能力很差 | 03、04 | 判定按可信度分层（见 §4.3）。每个 oracle 标注来源是文档还是代码，两者冲突时作为发现上报 |
| 4 | **覆盖率要区分"执行到"和"验证过"**，有效性用变异分数 / 注入 bug 检出率衡量 | 03、04 | 多维覆盖账本，按风险加权，并报告"覆盖全集"本身的置信度 |
| 5 | **用便宜的探索器打底，覆盖停滞时才调用 LLM**，可以大幅降低成本（CodaMosa、LLMDroid、ChatAFL） | 04 | 运行时分两档：确定性脚本 / 爬取为主，LLM 负责规划、补洞和判定 |
| 6 | **玩法平衡要靠模拟统计，不能问 LLM 意见**。LLM 评"好不好玩"有乐观偏差 | 03、04 | 游戏模块 = 求解器（可解性）+ 多 persona 蒙特卡洛 + 经济流量分析；乐趣类结论一律标为"需人工" |
| 7 | **跨 Agent 兼容需要按最严交集来写**：frontmatter 只用 `name` / `description` / `license` / `metadata`；正本放 `.agents/skills/`，镜像到 `.claude/skills/`，并在 AGENTS.md 留指针 | 02 | 生成器内置 linter，按 Codex 校验器加 agentskills 规范检查 |
| 8 | **"先选测试设计技术，再写用例"** 能有效对抗 LLM 只测 happy path | 03、04 | 知识库写成"Profile 特征 → 技术"规则，每条用例都要标注所用技术和对应的需求锚点 |

## 3. 总体架构

```mermaid
flowchart LR
  subgraph KB["知识库（框架核心资产）"]
    R1["技术选择规则：Profile特征 → 测试技术"]
    R2["Oracle 阶梯与反作弊规则"]
    R3["UX / 玩法 / a11y 检查清单"]
    R4["平台驱动适配：Web / 移动 / Godot / Swift / API"]
  end
  subgraph PIPE["生成流水线（元技能 + 确定性脚本）"]
    A["1 侦察 Recon：清单 / CI / 路由 / 场景 / git 热点"] --> B["2 建模 Model：填 Test Profile（带来源与置信度）"]
    B --> C["3 验证 Verify：真跑命令，探测测试钩子，列出待确认问题"]
    C --> D["4 规划 Plan：覆盖全集 + 风险排序 + 技术 + oracle"]
    D --> E["5 产出 Emit：SKILL 包"]
    E --> F["6 评测 Eval：lint + 触发 + 注入 bug + 跨 Agent"]
  end
  KB --> PIPE
  E --> S["项目测试 SKILL"]
  S --> G["任意 Agent 执行：快检 / 功能 / 探索 / UX / 玩法 / 发版回归"]
  G -->|"覆盖账本与新发现回写"| S
  H["7 保鲜 Refresh：指纹漂移 → 增量再生成"] --> S
```

### 3.1 框架本身的形态

- **元技能**（`skills/qa-skill-forge/SKILL.md`）：任何 Agent 都能加载，用来驱动生成流程。
- **零依赖 CLI**：负责侦察、验证、lint、评测、保鲜等确定性步骤，输出 JSON，方便 Agent 调用。
- **知识库**（`kb/`）：方法论规则、检查清单、平台驱动模板，按需进入生成的 SKILL。

### 3.2 核心数据模型

- **Test Profile**（草案见 03 §②）：项目类型、技术栈、测试钩子、模块、功能、业务规则、数据域、状态机、UI 模型、游戏模型、风险、oracle、环境与禁止操作、待确认问题（open_questions）。**每条事实都带 `source` 和 `confidence`。**
- **Coverage Ledger**：覆盖项全集 × 覆盖强度 c ∈ {0, 0.3, 0.7, 1.0} × 风险权重。产出两组数字："执行到 / 验证过"和"残余风险"。

## 4. 产出物：项目测试 SKILL（草案）

```text
.agents/skills/<project>-testing/        # 正本；.claude/skills/ 下放镜像；AGENTS.md 里留指针
├── SKILL.md            # ≤300 行：范围、快速命令、"改了什么→测什么"决策树、测试模式、红线、索引
├── references/         # 只引用一层，只生成适用于本项目的部分
│   ├── profile.md          # Test Profile 的人类可读版
│   ├── commands.md         # 已验证命令（附退出码、耗时、验证时间）
│   ├── coverage-map.md     # 功能 / 规则 / 状态 / 页面 × 已有测试 × 缺口 × 风险
│   ├── business-rules.md   # 决策表、不变量、状态机
│   ├── oracles.md          # 各功能的判定方式与可信度等级
│   ├── charters.md         # 探索式测试 charter（按风险排序）
│   ├── ux-audit.md         # 定制版 UX / a11y 清单（[A]/[J]/[H] 分级）
│   ├── gameplay-audit.md   # 仅游戏：可解性、难度、经济、引导、反馈
│   └── driver-<platform>.md  # 怎么驱动本项目（Playwright / Maestro / Godot 无头 / XCTest…）
├── scripts/            # run_tests、changed_scope、coverage_ledger、check_freshness、simulate（游戏）
├── assets/             # 按项目风格写的测试模板、报告模板
├── evals/              # 触发评测、行为评测、seeded-bugs/*.patch
└── manifest.json       # 生成器版本、源 commit、关键文件指纹、命令验证证据
```

### 4.1 SKILL 内置的测试模式

1. **快检**：根据 git diff 定位受影响的模块，再选出相应测试。
2. **功能 / 业务**：按覆盖账本补测试，并且必须标注所用技术。
3. **探索**：按 charter 开会话，记录会话笔记。
4. **UX 审查**：认知走查加清单检查。
5. **玩法审查**：求解、模拟，以及 persona 试玩。
6. **发版回归**：全量跑一遍并给出平台矩阵。

### 4.2 统一汇报格式

每次汇报都包括：已跑、未覆盖、证据，以及"执行到 / 验证过"的覆盖数字。

### 4.3 Oracle 阶梯

按可信度从高到低：

1. 硬信号：崩溃、报错、5xx、ANR
2. 规格断言
3. 不变量 / 属性
4. 蜕变关系
5. 差分 / 基线
6. 快照
7. LLM/VLM 判定：必须附证据，并且采样多次
8. 人工

配套的反作弊规则：
- 禁止为了让测试变绿而放松断言；
- 没有证据就不能判为通过；
- 写代码的 Agent 和写测试的 Agent 要隔离上下文。

### 4.4 额外产出：可测性缺口报告

很多项目没有 SKILL 发挥作用所需的测试钩子，比如 Canvas 游戏缺少状态查询 API、随机数不能设种子、规则引擎不能无头调用。框架要把这些列成**改造建议**，因为它们决定了 SKILL 的上限。

## 5. 本机验证样本（dogfooding 矩阵）

| 项目 | 形态 | 能检验的框架能力 |
|---|---|---|
| `cozy-crumbs` | Vite/TS/PixiJS + Capacitor 休闲游戏，已有 vitest | Canvas 游戏驱动、玩法审查、Web + 移动 |
| `What-If-Chronicle` | SwiftUI 卡牌，有 Engine 包和 UITests | 规则引擎属性测试、平衡模拟、Swift 驱动 |
| `color-quarry` | Capacitor 3D 消除，多端 + IAP | 关卡可解性、商业化路径风险、多平台矩阵 |
| `shanheji` | Android + iOS 内容型 App，测试工具较多 | 内容 / 数据一致性、i18n、移动端 UX |
| `pixel-city-chronicles` | Godot 城市模拟 | 无头长局模拟、经济平衡 |
| `QiuInCode.github.io` | 静态站，没有测试 | 冷启动（从零建立测试） |

**效果评测**（04 §④）：在每个样本里注入分层缺陷，包括代码变异、业务规则违例、数值失衡、关卡不可解、UI 遮挡、交互反直觉。然后做四组对比：

- **基线**：①裸 Agent；②通用测试提示词。
- **主角**：③我们生成的 SKILL。
- **参照**：④人工测试套件。

比较指标：按类别分的检出率、误报率、每个 bug 的成本，以及同一份 SKILL 在不同模型 / Agent 上的结果方差。

## 6. 建议路线图

| 阶段 | 目标 | 交付 |
|---|---|---|
| P0 规格（约 1 周） | 冻结数据模型与产出格式 | Test Profile schema、Coverage Ledger schema、SKILL 模板、知识库规则 v0、linter |
| P1 手动通路 | 用元技能 + 人工辅助为 **1 个样本**生成 SKILL，并建立它的注入 bug 评测 | 第一个可用的 `<project>-testing` 和对比数据（检验发现 #2 的风险） |
| P2 自动化 | 侦察器、验证执行器、产出器；覆盖 3 个样本（Web 游戏 / Swift / 原生移动） | CLI v0.1 |
| P3 深度模块 | UX 审查、玩法审查（求解 + 模拟模板）、探索 charter、覆盖账本回写 | 游戏与交互能力 |
| P4 开源发布 | 保鲜 / 增量再生成、跨 Agent 评测、npx skills / marketplace 分发、文档 | v0.x 公开版 |

## 7. 待你拍板的问题

1. ~~**项目名**~~：✅ 已定为 `qa-skill-forge`。
2. **实现语言**：Python 标准库（零依赖，各平台都有）还是 TypeScript（npx 分发更顺，Web 生态更近）。
3. **P1 首个样本**：建议 `cozy-crumbs` 或 `What-If-Chronicle`，两者都有现成测试和游戏规则，能同时检验"功能 + 玩法"。
4. **License**：建议 Apache-2.0，与 agentskills 规范和 Playwright 一致。
5. ~~**目录位置**~~：✅ 已迁入 `~/workspace/qa-skill-forge`，远程为 `QiuInCode/qa-skill-forge`。

## 8. 待核实清单（汇总）

- SkillsBench 的具体数字。
- Agent Skills 是否已捐给 AAIF，规范有没有版本号。
- Claude Code 是否原生读 `.agents/skills`。
- Codex 运行时如何处理未知的 frontmatter 键。
- Chrome DevTools MCP / Appium MCP / GdUnit4 的 License。
- Qodo Cover 的归档状态。
- 04 里标 ⚠️ 的论文编号。
- 去 GitHub 再搜一轮 "testing skill generator" 一类项目，排查小型竞品。
