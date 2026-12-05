# 调研报告：Agent Skills 标准与生态（面向“AI 生成项目专属测试 SKILL”框架）
调研时间 2026-12-05。方法：search_web 共约 25 次检索，另外读取了本机 Codex 内置的 `~/.codex/skills/.system/skill-creator/`（含 SKILL.md、scripts/quick_validate.py）作为一手资料。
> ⚠️ 来源说明：search_web 只返回 Google 跳转链接（vertexaisearch 重定向）。下面给的“规范 URL”是按检索结果的来源域名还原的官方地址，我没有逐个打开验证。⚠️ 标记表示只有二手资料或多个来源说法不一致，落地前请再核实。

---
## ① 规范要点速查：我们生成的 SKILL 必须满足的硬约束

### A. 开放标准（agentskills.io/specification）
| 项目 | 约束 | 级别 |
|---|---|---|
| 目录 | 一个 skill 就是一个文件夹，必须有 `SKILL.md`；可选 `scripts/`、`references/`、`assets/` | 硬 |
| `name` | 必填。1–64 字符，只能用小写字母、数字和 `-`，不能以 `-` 开头或结尾；Codex 校验器还禁止 `--` 连续。**必须和文件夹名一致**（skills-ref 会检查） | 硬 |
| `description` | 必填。1–1024 字符，不能为空。同时写清“做什么”和“什么时候用” | 硬 |
| `license` | 可选 | — |
| `compatibility` | 可选，最长 500 字符，用来写环境要求 | ⚠️ 见下面 Codex 冲突 |
| `metadata` | 可选，**string→string** 的映射（作者、版本、指纹等放这里） | 软 |
| `allowed-tools` | 可选，实验性字段，用空格分隔的预授权工具列表 | 慎用 |
| 正文长度 | 建议 **< 500 行 / < 5000 tokens** | 强建议 |
| 文件引用 | 用相对 skill 根目录的路径，正斜杠，例如 `references/x.md`。**只引用一层**，不要 A→B→C 链式引用 | 强建议 |
| 校验工具 | `skills-ref validate <dir>`（官方参考库，`uv tool install skills-ref`）⚠️ 包名和安装方式来自二手资料 | — |

### B. 各 Agent 额外的“最严交集”约束（实测或文档）
- **Codex 校验器很严（本机一手资料）**：`quick_validate.py` 只允许这 5 个 frontmatter 键：`name, description, license, allowed-tools, metadata`，**出现其他键直接判失败**（包括标准里的 `compatibility`，以及 Claude 专有的 `disable-model-invocation`、`context` 等）。另外 description **不能含 `<` 或 `>`**，也不能留 `[TODO:` 占位。⚠️ 这是 skill-creator 自带的校验器；Codex 运行时遇到未知键是忽略还是报错，我没有核实。
- **Claude Code**：每个 skill 的 `description`（加上 `when_to_use`）在列表里**超过 1536 字符会被截断**。所有 skill 的描述合计预算约为上下文的 1%（`skillListingBudgetFraction`），超出时最少用的 skill 只保留名字 ⚠️（来自二手博客）。所以**关键触发词要放在第一句**。
- Claude Code 的扩展字段：`disable-model-invocation`、`user-invocable`、`context: fork`、`allowed-tools`、`argument-hint`、`model`、`when_to_use` 等，**不可移植**。
- Codex 的 UI 和调用策略放在 sidecar 文件 `agents/openai.yaml` 里（`interface.display_name/short_description/default_prompt`、`policy.allow_implicit_invocation`、`dependencies.tools[type=mcp]`），不写进 frontmatter，所以不会破坏可移植性。

**→ 生成器的硬规则：frontmatter 只输出 `name` + `description` + 可选 `license` + `metadata`（值全部是字符串）。** description ≤1024 字符（建议 ≤500，关键词前置），不含尖括号和换行模板。各 Agent 专有能力一律放 sidecar，或在安装时按目标 Agent 生成变体。

### C. 官方最佳实践（Anthropic 的 skill 编写指南、agentskills.io、Codex skill-creator）
- **渐进式披露分三层**：①name+description 常驻上下文（约 100 tokens）；②SKILL.md 正文在激活时加载；③references/scripts/assets 按需读取或执行。脚本可以**直接执行，不必读进上下文**。
- description 用第三人称或“Use when…”句式，写清用户意图和触发场景，必要时加排除条件（“Not for …”），防止误触发。不要罗列大量能力，也不要写“什么都管”的描述。
- 命名建议用动名词或动作导向，可以加项目或领域前缀（例如 `acme-shop-testing`）。
- **不要写时效性信息**（日期、“2025 年 8 月前…”）。确实需要的旧做法放进“Legacy”小节。
- 超过约 100 行的 reference 文件开头放目录或搜索关键词。
- 确定性的操作做成脚本（更可靠），脚本要显式处理错误、写明用法。
- “默认 Agent 已经很能干”：只写能改变它决策的、不显而易见的信息（Codex skill-creator 的核心原则）。不要加 README、CHANGELOG 之类附属文档。
- **评估驱动开发**：先观察没有 skill 时 Agent 怎么失败，再写 skill。要在多个模型档位（如 Haiku/Sonnet/Opus）上测试。
- 安全：skill 等同于可执行代码。Snyk 的 “ToxicSkills” 审计称约 36% 的公开 skill 有安全缺陷、13% 为严重级别 ⚠️（数字来自 Snyk 博客）；扫描工具有 `uvx snyk-agent-scan@latest --skills`。生成的 skill 里不能有密钥，不能有隐藏 Unicode 字符或 base64 指令，网络访问要显式声明。

### D. 治理现状 ⚠️
- AGENTS.md（OpenAI）、MCP（Anthropic）、goose（Block）是 2025-12 Linux Foundation 下 **Agentic AI Foundation（AAIF）** 成立时的创始项目（来源：linuxfoundation.org、aaif.io）。
- 检索结果称 **2026-10-22 Anthropic 把 Agent Skills（名称、agentskills GitHub 组织、agentskills.io 域名）捐给了 AAIF**，由多家公司组成的 TSC 治理，规范代码 Apache-2.0、文档 CC BY 4.0，并称已有 70+ 平台采纳 ⚠️。这一条只有搜索摘要，请到 aaif.io 或 anthropic.com/news 核实。如属实，意味着规范会走版本化发布和变更提案流程，我们应跟踪规范版本号。

---
## ② 各 Agent 支持现状与跨 Agent 兼容策略

### 发现路径矩阵（⚠️ 各家迭代很快，以官方文档为准）
| Agent | 项目级 | 用户级 | 调用方式 / 备注 |
|---|---|---|---|
| Claude Code / Claude.ai / API | `.claude/skills/<n>/` | `~/.claude/skills/` | 自动 + `/name`；plugin marketplace（`.claude-plugin/marketplace.json`，`/plugin marketplace add`、`/plugin install x@mkt`）。⚠️ 是否原生读取 `.agents/skills` 未确认 |
| OpenAI Codex（CLI/IDE/App） | `.agents/skills/`（从 cwd 向上一直到仓库根） | `~/.codex/skills`（`$CODEX_HOME`） | 自动 + `$name` 显式调用；`agents/openai.yaml` 控制 UI、策略和 MCP 依赖；内置 skill-creator 和 skill-installer |
| Gemini CLI | `.gemini/skills/` 或 `.agents/skills/` | `~/.gemini/skills/` 或 `~/.agents/skills/` | `/skills list\|reload\|link`；可经 extension 分发；激活时可能需要用户同意 |
| Google Antigravity | `.agents/skills/`（旧版 `.agent/skills/`） | 文档说 `~/.gemini/antigravity/skills/`，部分资料说 `~/.gemini/config/skills/` ⚠️ | 本机实测：工作区用的是 `<workspace>/.agents/skills/`，插件 skill 在 `~/.gemini/config/plugins/<plugin>/skills/` |
| Cursor | `.cursor/skills/`、`.agents/skills/`，也兼容 `.claude/skills/` | `~/.cursor/skills/`、`~/.agents/skills/` | 自动 + `/` 手动选择；和始终加载的 `.cursor/rules` 不同 |
| GitHub Copilot（VS Code agent / CLI / coding agent） | `.github/skills/`，也兼容 `.claude/skills/` | `~/.copilot/skills/` | Copilot CLI 也有 `copilot plugin marketplace add` |
| OpenCode | `.opencode/skills/`（单数 `skill/` 也认）、`.claude/skills/` | `~/.config/opencode/skills/`、`~/.agents/skills/` | 从 cwd 向上走到 git 根 |

**分发工具**：
- `npx skills`（vercel-labs/skills，目录站 skills.sh）：`add <repo> --skill x -a claude-code cursor`、`-g` 全局安装、`list/update/remove/init/find`。用 `skills-lock.json` 锁版本。多个 Agent 共用一份实体放在 `.agents/skills`，其余目录做引用。称支持 70+ Agent ⚠️。
- 其他渠道：Claude/Copilot plugin marketplace、Gemini CLI extensions、Codex skill-installer。

### 兼容策略建议
1. **唯一正本放 `.agents/skills/<proj>-testing/`**：Codex、Gemini CLI、Antigravity、Cursor、OpenCode 都能直接发现。
2. **镜像到 `.claude/skills/<proj>-testing/`**：覆盖 Claude Code，同时 Copilot、Cursor、OpenCode 也读这里。默认用相对软链；Windows 或不支持软链的环境退回“生成副本”，并用 `check_freshness` 校验两份一致。`.github/skills` 作为可选镜像。
3. **frontmatter 只用最严交集**（见 ①B）。Claude 专属能力（`context: fork`、`disable-model-invocation`）不放进正本；有需要时由安装器按目标 Agent 生成 overlay 变体。
4. **在 AGENTS.md 留一个指针**（AGENTS.md 是事实标准）：在 “Testing” 一节写“运行或编写测试前先读 `.agents/skills/<name>/SKILL.md`”。给不支持 skills 或没加载上的 Agent 兜底。Claude Code 2026-09 起据称原生支持 AGENTS.md（默认没有 CLAUDE.md 时才读），也可以在 CLAUDE.md 里写 `@AGENTS.md` ⚠️。
5. **脚本跨平台**：优先用 Python 3 标准库或 Node（项目已有的运行时），不依赖特定 Agent 的工具名。脚本输出结构化 JSON，方便任何 Agent 解析。
6. **分发**：提供 `npx skills add` 兼容的仓库布局，外加 Claude 的 `marketplace.json`，覆盖主流安装渠道。

### Skills、MCP、llms.txt、AGENTS.md 的分工
| 机制 | 定位 | 在本框架中的角色 |
|---|---|---|
| **Skill** | 程序性知识和工作流（怎么测），按需加载，几乎不占上下文 | 核心产物：项目测试方法论、命令、决策树、脚本 |
| **MCP** | 连接外部系统的能力层（手和眼）。工具 schema 通常一次性全部加载，比较占 token | 依赖项：Playwright MCP（基于无障碍树的 Web 操作）、Chrome DevTools MCP（性能/网络/控制台）、mobile-mcp（iOS/Android 模拟器和真机）。skill 里写“有就用、没有就退回 CLI 脚本”；Codex 可以在 `openai.yaml` 的 dependencies 里声明 |
| **AGENTS.md** | 常驻的项目级说明 | 放一句指针，加上全局红线（例如“禁止清空真机数据”） |
| **llms.txt** | 文档站给 LLM 的索引（`llms.txt` + `llms-full.txt`），面向第三方库文档，与搜索排名无关 | 可选输入源：分析阶段抓取被测项目依赖库的 llms.txt，校准 API 用法 |
| “Skills over MCP” | MCP server 可以随工具一起附带 skill ⚠️ | 将来我们的框架可以做成 MCP server，同时附带 skill |

---
## ③ 现有测试类 skill 的不足与机会

| 现有方案 | 结构 / 特点 | 不足 |
|---|---|---|
| **anthropics/skills `webapp-testing`** | SKILL.md 决策树（静态 HTML 还是动态应用）+ `scripts/with_server.py`（管理多服务启停和端口等待）+ Python Playwright 同步脚本，强调先侦察 DOM、截图、看控制台日志 | 通用，不带项目知识（路由、鉴权、测试数据、已有测试套件都不知道）；只覆盖 Web E2E；没有覆盖率模型和风险优先级；不附带 evals |
| **obra/superpowers**（`test-driven-development`、`systematic-debugging`、`writing-skills`） | 强制工程纪律（RED→GREEN、根因追踪），附反模式清单 | 讲流程，不讲具体项目。但 **writing-skills 的“skill 也要 TDD”方法值得借鉴**：先用压力场景观察没有 skill 时 Agent 怎么违规，再写最小规则堵住 |
| **trailofbits/skills**（`property-based-testing`、`mutation-testing`） | 单项技术做得很深：Hypothesis、fast-check、proptest，以及 mewt/muton 变异测试 | 是技术模块，不是项目方案。可以作为我们 references 的“技术插件”，或建议用户另装 |
| testdino-hq/playwright-skill、jaktestowac/awesome-agents-for-quality（qa-core、test-automation）、VoltAgent/awesome-agent-skills | 框架或通用 QA 最佳实践（定位器优先级、web-first 断言、禁止 sleep） | 同样没有项目上下文、没有可执行的验证证据 |
| **Playwright Test Agents**（v1.56+，`npx playwright init-agents --loop=claude\|vscode\|codex\|opencode`） | planner→generator→healer 三个 agent，配一个 `seed.spec.ts` 种子测试 | 只做 Web E2E、只支持 Playwright；产物是 agent 定义不是 skill。**“种子测试 + 计划 Markdown”的模式可以借鉴** |
| **Anthropic skill-creator** | Create/Eval/Improve/Benchmark：`evals/evals.json`（prompt+expectations）、触发评估、description 自动优化、有无 skill 的 A/B 对比（通过率/耗时/tokens，由 Executor/Grader/Comparator 子 agent 执行） | 是通用的元技能，不懂测试领域 |
| **Codex skill-creator**（本机） | 极简主义；`init_skill.py`、`quick_validate.py`、`generate_openai_yaml.py`；推荐“独立子 agent 前向测试”（只给真实请求，不给答案），在隔离临时目录里跑 | 校验器只查格式，“不证明 skill 决策正确”（原文） |
| **Skill Seekers**、**Caliber（ai-setup）** | 把代码库或文档转成 skill/rules；Caliber 做指纹识别和 refresh 防漂移 | 重点是编码规范和文档，不针对测试；生成内容缺少执行验证 ⚠️（二手资料） |

### 关键证据：SkillsBench（arXiv:2602.12670）⚠️ 数字来自摘要
- 人工精选的 skill 平均提升通过率约 +16 个百分点；小模型加 skill 可以追平大模型。
- **模型自己生成的 skill 平均几乎没有收益，有时还是负的**：内容含糊、不完整。
- **聚焦的 skill（2–3 个模块）优于大而全的文档包。**
- → 这对我们是最大风险，也是差异化机会：生成器不能只是“读代码写文档”。每条结论都必须**落地验证**（真的执行过命令，有退出码、耗时、输出摘要作证据），并且要能评测、能对比。

### 机会点（我们的差异化）
1. **项目专属事实**：经过验证的命令（安装/单测/集成/E2E/覆盖率/lint，含所需环境变量和耗时）、测试分层地图、fixtures 和测试数据、鉴权方式、已知不稳定（flaky）测试、历史 bug 热点（git log 统计）。
2. **覆盖率模型**：模块 × 测试类型 × 风险 × 已有测试 × 缺口，形成一张可机读的矩阵，Agent 据此决定“这个 diff 该补哪些测试”。
3. **diff 驱动选测**：`changed_scope` 脚本把 git diff 映射到受影响模块，再给出推荐测试集，日常快检和发版重检分层。
4. **可评估**：除了触发评估和行为评估，再加 **seeded-bug（变异注入）评估**：给代码注入已知 bug，看加载 skill 的 Agent 能不能写出或跑出把它抓住的测试。这是客观的“覆盖能力”指标，比 LLM 打分可靠。
5. **保鲜**：manifest 记录生成时的 commit，以及关键文件指纹（package.json/pyproject、CI 配置、测试配置、测试目录树）；`check_freshness` 在 CI 或会话开始时检测漂移，触发增量再生成。
6. **安全护栏**：测试可能有破坏性（重置数据库、清空模拟器或真机数据、调用付费 API、对生产环境发请求），在 SKILL.md 里写明红线和需要人工确认的步骤。
7. **全平台**：现有 skill 基本只覆盖 Web。移动端（XCTest/Espresso/mobile-mcp）、游戏引擎（Godot 无头模式）、CLI、后端 API 都没人做好。
8. **跨 Agent 原生**：现有 skill 多以 Claude 为中心，我们按最严交集来生成，并附安装器。

---
## ④ 推荐的“项目测试 SKILL”目录结构草案

```text
.agents/skills/<project>-testing/          # 唯一正本；name 必须和目录名一致
├── SKILL.md                     # ≤300 行目标（硬上限 500）：用途/触发、日常快检与发版重检命令、
│                                #   “改动类型→测试层”决策树、标准工作流、安全红线、references 索引
├── references/                  # 只引用一层；>100 行的文件带目录
│   ├── commands.md              # 已验证命令表：用途 | 命令 | 前置条件/环境变量 | 预计耗时 | 最近验证结果
│   ├── test-map.md              # 模块×测试层×已有测试路径×缺口×风险（由 coverage-matrix 渲染）
│   ├── conventions.md           # 测试文件位置/命名、mock 风格、断言风格、可模仿的示例测试路径
│   ├── fixtures-and-data.md     # 测试数据、种子、鉴权、外部依赖替身
│   ├── risk-areas.md            # 关键路径、历史 bug 热点、已知 flaky 测试及处理方式
│   ├── layer-unit.md / layer-integration.md / layer-e2e-web.md / layer-mobile.md / layer-api.md
│   │                            #   （只生成适用于本项目的层）
│   └── troubleshooting.md       # 常见失败及修法（端口占用、模拟器、缓存等）
├── scripts/                     # 确定性操作；Python 标准库或项目运行时；输出 JSON；显式报错
│   ├── detect_env.py            # 检查前置条件（运行时版本、依赖、模拟器/浏览器、端口）
│   ├── run_tests.py             # 统一入口：--layer unit|e2e… --changed --json
│   ├── changed_scope.py         # git diff → 受影响模块 → 推荐测试集
│   ├── coverage_report.py       # 各种覆盖率格式归一成 JSON 摘要
│   └── check_freshness.py       # 对比 manifest 指纹，输出漂移项并建议再生成范围
├── assets/
│   ├── templates/               # 按本项目风格写的测试模板（unit/e2e/api）
│   └── report-template.md       # 测试汇报格式：已跑 / 未覆盖 / 结论
├── evals/                       # 规范之外的扩展目录（skill-creator 也这么做）；不进上下文
│   ├── trigger_evals.json       # 应触发 / 不应触发的 prompt（含相近领域的干扰项）
│   ├── evals.json               # 行为任务 + 断言（优先用脚本判定，其次 LLM grader）
│   └── seeded-bugs/*.patch      # 变异注入用例，检验“抓 bug 能力”
├── manifest.json                # 生成器版本、规范版本、source-commit、关键文件 sha256、
│                                #   各命令验证证据（退出码/耗时/时间戳）；时效信息只放这里，不进 SKILL.md
└── agents/openai.yaml           # 可选：Codex 的 display_name、default_prompt、MCP 依赖

.claude/skills/<project>-testing  → 软链或生成副本（覆盖 Claude Code / Copilot / OpenCode）
AGENTS.md                         → 加一节 “Testing”：指向上面的 SKILL.md，加全局红线
```

**SKILL.md frontmatter 示例（最严交集）：**
```yaml
---
name: acme-shop-testing
description: Runs, writes, fixes and reviews tests for the acme-shop repo (Next.js web, FastAPI api, Playwright e2e). Use when verifying a change before commit, choosing which tests to run for a diff, adding tests for new code, fixing failing or flaky tests, or checking coverage gaps in acme-shop. Not for production load testing.
license: Apache-2.0
metadata:
  generator: "testskill/0.1.0"
  spec-version: "agentskills-1"
  source-commit: "abc1234"
  fingerprint: "sha256:…"
---
```

**SKILL.md 正文建议骨架**：
1. 作用范围与非目标；
2. 快速开始（3–5 条最常用的已验证命令）；
3. 决策树：改了什么 → 跑哪层 → 是否需要补测试；
4. 标准工作流：探测环境 → 定范围 → 跑测试 → 补测试 → 汇报（汇报要说明哪些没跑）；
5. 编写测试的规则（指向 conventions.md 和模板）；
6. 安全红线（禁止的破坏性操作，需要确认的步骤）；
7. 何时读哪个 reference / 何时跑哪个脚本；
8. 保鲜：先跑 `check_freshness.py`，发现漂移就提示重新生成。

**设计取舍建议**：
- 默认**一个项目一个 skill**，内部用 references 做路由。SkillsBench 显示聚焦更好，而且多个 skill 会挤占描述预算。
- 只有大型 monorepo 才按包拆分：在子目录放 `.agents/skills`，Codex 和 OpenCode 会从 cwd 向上发现。
- 跨 skill 引用不可移植，尽量避免。

---
## ⑤ 元技能（生成 skill 的 skill）设计模式：质量、评估、保鲜

**生成流程（建议）**：
1. **侦察（确定性脚本）**：清单文件、CI 配置、测试配置、测试目录、覆盖率产物、git 热点。
2. **假设**：由 LLM 推断测试分层和命令。
3. **执行验证**：每条命令真的跑一遍，失败的不写入，或标记 unverified。
4. **起草**：按模板生成，渐进式披露。
5. **静态校验**：skills-ref 规则、Codex 白名单键、description ≤1024 且无 `<>`、正文 ≤500 行、引用一层且文件真实存在、无密钥和隐藏 Unicode。
6. **行为评估**：
   - 触发评估：should/should-not 各约 10 条以上。Anthropic 的 description 优化器据说会留出测试集防过拟合 ⚠️（未核实）。
   - 有无 skill 的 A/B：通过率、tokens、耗时。
   - seeded-bug 捕获率。
   - 多模型 / 多 Agent 抽测（至少 Claude Code + Codex + Gemini CLI）。
   - 独立子 agent 前向测试：只给真实请求，在隔离的临时工作区里跑。
7. **人工审阅检查点**：risk-areas 和红线由维护者确认。这是针对“自生成 skill 无效”的对策：人工精选的信息保留，生成器负责发现和验证。

**借鉴 superpowers 的做法**：先做基线（RED），观察没有 skill 时 Agent 的典型失误（跑错命令、漏层、乱 mock、用 sleep），只为看到过的失误写规则。避免泛泛的大全。

**保鲜机制**：
- manifest 指纹 + `check_freshness.py`；
- CI job / pre-commit / 会话开始时 hook 检测漂移；
- 按变化的源文件映射到需要重写的 reference，做**增量再生成**，保留人工改过的段落（用标记块区分生成内容和人工内容）；
- 再生成后自动重跑 evals，防止退化；
- PR 模板加一项“测试方式变了吗？要不要更新 skill”；
- 用 `skills-lock.json` 或 git 跟踪版本。

---
## 主要来源（规范 URL 按来源域名还原，未逐一打开）
- Agent Skills 规范：https://agentskills.io/specification ；https://agentskills.io （what-are-skills / integrate）；GitHub agentskills/agentskills（skills-ref）
- Anthropic：https://www.anthropic.com/engineering/equipping-agents-for-the-real-world-with-agent-skills ；https://docs.claude.com/en/docs/agents-and-tools/agent-skills/best-practices ；https://code.claude.com/docs/en/skills ；https://code.claude.com/docs/en/plugin-marketplaces ；https://github.com/anthropics/skills （webapp-testing、skill-creator）
- Codex：https://developers.openai.com/codex/skills ；本机 `~/.codex/skills/.system/skill-creator/{SKILL.md,scripts/quick_validate.py}`（一手）
- Gemini CLI：https://geminicli.com/docs/cli/skills ；Antigravity：https://antigravity.google/docs/skills
- Cursor：https://cursor.com/docs/context/skills ⚠️；Copilot：https://docs.github.com/copilot （agent skills）；OpenCode：https://opencode.ai/docs/skills
- 分发：https://github.com/vercel-labs/skills ，https://skills.sh
- AAIF / AGENTS.md：https://aaif.io ，https://agents.md ，linuxfoundation.org 新闻稿
- 测试类：https://github.com/obra/superpowers ，https://github.com/trailofbits/skills ，https://github.com/testdino-hq/playwright-skill ，https://github.com/jaktestowac/awesome-agents-for-quality ，https://github.com/VoltAgent/awesome-agent-skills ，https://playwright.dev/docs/test-agents ，Playwright MCP（playwright.dev/github microsoft/playwright-mcp），Chrome DevTools MCP，mobile-next/mobile-mcp
- 研究与安全：SkillsBench https://arxiv.org/abs/2602.12670 （skillsbench.ai）；Snyk ToxicSkills / agent-scan（snyk.io）；llms.txt https://llmstxt.org
- 生成器：Skill Seekers（skillseekersweb.com）、Caliber（caliber-ai-org/ai-setup）⚠️

## 待核实清单（落地前建议确认）
1. Agent Skills 2026-10 捐给 AAIF 的细节，以及规范是否已有版本号。
2. Codex 运行时遇到未知 frontmatter 键的行为（目前只知道校验器会拒绝）。
3. Claude Code 是否原生读取 `.agents/skills`；1536 字符上限和 1% 预算的准确数值。
4. Antigravity 用户级 skill 的确切路径（文档写 `~/.gemini/antigravity/skills`，本机看到的是 `~/.gemini/config/plugins/*/skills`）。
5. SkillsBench 的具体数字。
6. Cursor 和 Copilot 的确切发现路径及优先级。