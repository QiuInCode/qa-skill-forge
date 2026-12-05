# AI 驱动测试工具与产品全景调研（截至 2026-12）

> 调研方法：search_web 约 35 次检索（结果汇总自官方文档、GitHub、arXiv 和技术博客）。搜索工具只返回重定向链接，下文给出的是**官方仓库/官网的规范 URL**，不是逐条原文链接。License 和“归档/活跃”这类易变信息都标了核实程度，【待核实】表示只有单一二手来源或是我根据已有知识推断的。

---

## 0. 一句话结论

- **执行层已经商品化**：浏览器、移动端、游戏引擎都有成熟的 MCP/CLI/SDK，可以让 Agent “看到并操作”应用（Playwright MCP/CLI、Chrome DevTools MCP、Midscene、Maestro MCP、mobile-mcp、Unity/Godot MCP）。
- **生成层大多锁在单一形态或 SaaS 里**：Playwright Test Agents 只管 Web E2E 代码，Qodo Cover/Diffblue 只管单测，modl.ai/nunu.ai 只做游戏 QA 的 SaaS，TestSprite/QA.tech 是云端 Agent。
- **“为某个项目生成可移植的测试 SKILL”这个位置基本没人占**：最接近的是 Anthropic `skill-creator`（通用的造 skill 工具，不懂测试）、Anthropic `webapp-testing` 和 qaskills.sh（通用测试 skill，**不是项目专属**）、Playwright `seed.spec.ts` + Planner（项目上下文只限于 Web E2E），以及 TestSprite（会自动推断 PRD，但闭源且绑定其云端）。
- **业界公认的最大难题是 Oracle（判定）**：GUI Agent 常出现“幻觉通过”（hallucinated pass）。谁能把“项目专属的业务不变量/判定规则”写进 SKILL，谁就拿到了差异化。

---

## 1. E2E / GUI 测试 Agent

### 1.1 Playwright Test Agents（Planner / Generator / Healer）
- **定位**：Playwright 官方自带的三段式测试 Agent（v1.56+），用 `npx playwright init-agents --loop=claude|vscode|opencode…` 为不同宿主生成 agent 定义、`.mcp.json` 和 `tests/seed.spec.ts`。
- **机制**：
  - 理解项目：**seed.spec.ts**（环境、登录、fixture）+ 可选 PRD + 在真实浏览器里探索。
  - 生成：Planner 输出 **Markdown 测试计划**（specs/*.md）→ Generator 边操作边校验 locator，再落成 `.spec.ts`。
  - 判定：Playwright 的标准断言（expect），失败后 Healer 读 trace、日志、截图来修补测试。
- **开源**：Apache-2.0（Playwright 主仓）。
- **优点**：官方维护；产物是标准 Playwright 代码，没有锁定；“计划用 Markdown”这一层可审阅。**它的三段式和 Markdown 计划最接近我们想要的中间产物。**
- **局限**：只做 Web；Healer 有“把断言改松让测试变绿”的风险【业界普遍担忧，未见官方量化】；不覆盖单测/API/业务不变量/游戏；项目知识沉淀在测试计划里，不是一个可复用的 Agent SKILL。
- URL：https://playwright.dev/docs/test-agents

### 1.2 Playwright MCP 与 playwright-cli
- **Playwright MCP**：默认用**可访问性树快照**，每个元素带 `ref`，模型按 ref 点击；有可选的 vision/坐标模式。Apache-2.0。https://github.com/microsoft/playwright-mcp
- **playwright-cli（@playwright/cli）+ Skills**：面向 Coding Agent 的命令行形态，`snapshot` / `click e15`，状态写到磁盘，号称 token 比 MCP 少数倍；可以 `install --skills` 把用法装成 SKILL.md。【具体版本号与“约 4 倍 token 节省”出自第三方博客，待核实】
- **对我们的意义**：Web 执行层可以直接复用；**CLI + Skill 的形态和我们“产出 SKILL”的定位天然契合**。

### 1.3 Chrome DevTools MCP（Google 官方）
- **定位**：让 Agent 拿到完整的 DevTools 能力，底层是 Puppeteer/CDP。
- **能力**：点击/输入/导航，**console（含 source-map 堆栈）、网络请求/响应体**、性能 trace（LCP 等）、Lighthouse（a11y/SEO/性能）、`--autoConnect` 复用已登录的会话。
- **Oracle 价值**：console 报错、网络 4xx/5xx、性能阈值、a11y 分数都是**确定性判定**，可以用来对冲 LLM 判定的幻觉。
- 开源：Apache-2.0【大概率，待核实】。https://github.com/ChromeDevTools/chrome-devtools-mcp

### 1.4 browser-use
- Python 浏览器 Agent 库，以 DOM/可访问性树为主、视觉为辅，**MIT**。适合做“自由探索型”的测试执行器，但它本身不是测试框架（没有断言/报告/回放体系）。https://github.com/browser-use/browser-use

### 1.5 Stagehand（Browserbase）
- 三个原语 `act / extract(Zod schema) / observe`，AI 和确定性代码混写；`observe` 的结果可以缓存后直接喂给 `act`，绕过 LLM 走确定性回放。**MIT**。
- 可借鉴：**“首次用 AI 发现，之后确定性回放”**的缓存模式，以及 extract + Zod 作为结构化 oracle。https://github.com/browserbase/stagehand

### 1.6 Midscene.js（字节 Web Infra）
- 纯视觉 VLM 驱动，覆盖 Web（Playwright/Puppeteer）、**Android（ADB）、iOS（WebDriverAgent）**；API 有 `aiAction / aiAssert / aiWaitFor / aiQuery`，支持 YAML 脚本；模型可选 Qwen-VL、UI-TARS、Gemini、GPT 等，可私有部署。**MIT**。
- 优点：跨端统一，Canvas/游戏/自绘 UI 也能测，**对玩法/交互类测试最友好**。局限：视觉断言本身就是 LLM 判定，有幻觉风险；速度慢、成本高。
- https://github.com/web-infra-dev/midscene ・ https://midscenejs.com

### 1.7 Shortest（Antiwork）
- 用自然语言写 E2E（`shortest("Login to the app…")`），Playwright + Claude 执行，支持 callback 自定义断言。一条检索称仓库**未归档**，但活跃度没有核实【待核实】；License 我推断是 MIT【待核实】。https://github.com/antiwork/shortest

### 1.8 Magnitude
- 视觉优先（像素坐标定位，不用 set-of-marks），**Planner + Executor 双 Agent**，首轮规划后缓存“plan-and-replay”，UI 变了再回退到 planner 自愈。**Apache-2.0**。需要视觉 grounding 能力强的模型（Claude Sonnet、Qwen2.5-VL-72B 等）。https://github.com/magnitudedev/magnitude

### 1.9 Skyvern
- 视觉优先的工作流自动化平台（表单、后台流程），**AGPL-3.0**，定位偏 RPA 而不是测试。集成要注意 AGPL 的传染性。https://github.com/Skyvern-AI/skyvern

### 1.10 TestZeus Hercules
- 开源测试 Agent，输入 Gherkin(.feature) 或自然语言，覆盖 UI/API/a11y/安全/视觉，**AGPL-3.0**。和我们的相似点是“规格 → Agent 执行”。https://github.com/test-zeus-ai/testzeus-hercules

### 1.11 商业 SaaS（均闭源）
| 产品 | 定位 | 理解项目 | 生成 | Oracle | 局限 |
|---|---|---|---|---|---|
| **QA Wolf** | AI + 人工 QA 的托管服务，承诺覆盖率（如 4 个月 80%） | 人工 + AI 建测试矩阵 | 原生 Playwright/Appium 代码，归客户所有 | 代码断言 + 人工分诊 | 贵，本质是外包 |
| **Momentic** | AI 原生平台，YAML/自然语言测试放在仓库里，Web + 移动 | 运行时 Agent | 自然语言步骤 | AI 断言 + 自愈 | 依赖其 runner/云端 |
| **Octomind** | 爬取应用，自动发现用户流并生成 Playwright | 自动 crawl | 可导出 Playwright | 代码断言 + 自愈；有 MCP | 主要做 Web |
| **Meticulous** | 录制真实会话 → 隔离回放（mock 网络、冻结时间/随机数）→ base/head **视觉与行为 diff** | 前端录制脚本 | 不写测试，会话即用例 | **差分 oracle**（新旧版本对比） | 只能发现“变化”，不知道“对不对”；只做前端 |
| **mabl** | 企业级低代码 + agentic（测试创建 Agent、Auto-TFA 失败归因） | 录制/NL | 低代码步骤 | 断言 + AI 失败分析 | 封闭平台 |
| **Testim（Tricentis）** | Smart Locators + Copilot（NL→步骤） | 录制 | 低代码/代码 | 断言 | 偏定位稳定性 |
| **Applitools Autonomous** | Visual AI + 自然语言 E2E，自动 crawl | crawl | NL 流程 | **Visual AI 基线比对** | 视觉为主、价格高 |
| **TestSprite（MCP）** | IDE 内 MCP Agent：读代码/PRD → **规范化 PRD → 测试计划 → 云端执行 → 回传修复建议** | 读代码 + PRD 推断意图 | 前端/后端/E2E 用例 | 云端执行结果 | 闭源、执行绑云端；**最接近“自动分析项目 → 测试计划”的商业竞品** |
| **QA.tech** | 探索式 Agent 构建**应用知识图谱**（页面=节点，动作=边，Neo4j + embedding） | 自主探索 | 意图驱动用例，PR 时增量更新 | Agent 判定 | 闭源 SaaS；知识图谱这个思路值得借鉴 |
| **Checksum** | 基于真实用户会话/流程生成 Playwright，通过 PR 交付，自愈 | 用户会话 | 标准 Playwright | 断言 + 人工复核档 | Web 为主 |
| **Autify Genesis/Nexus** | 规格（Jira/PRD/Figma/代码）→ 测试观点/Gherkin 用例 → Nexus（Playwright）执行 | 文档 + 代码索引 | 结构化用例表，人工审阅 | 交给执行层 | 偏日本企业市场、闭源；**“测试观点/等价类/边界值”的方法论值得借鉴** |

URL：qawolf.com、momentic.ai、octomind.dev、meticulous.ai、mabl.com、testim.io、applitools.com、testsprite.com、qa.tech、checksum.ai、autify.com

---

## 2. 移动端

| 工具 | 机制 | License | 优点 | 局限 |
|---|---|---|---|---|
| **Maestro + `maestro mcp`** | MCP 内置在 Maestro CLI 中；Agent 读实时视图层级、驱动模拟器/真机，产出**人类可读的 Maestro YAML flow** | Apache-2.0（CLI） | YAML 是很好的“可回放产物”；支持 RN/Flutter/原生；flow 能进 CI | AI 能力主要靠外部 Agent；云端 Maestro Cloud 收费 |
| **mobile-mcp（mobile-next）** | iOS/Android、真机/模拟器；**优先可访问性树，必要时截图 + 坐标** | Apache-2.0 | 跨平台、token 省，Claude Code/Cursor 生态里很流行 | 只是执行层，没有测试语义 |
| **Appium MCP** | 把 Appium（UiAutomator2/XCUITest）暴露为 MCP 工具，并带测试代码/POM 生成 | 【待核实，推测 Apache-2.0；官方/社区实现并存】 | 能复用现有 Appium 基础设施 | 环境重 |
| **Midscene Android/iOS** | 纯视觉 + ADB/WDA | MIT | 自绘 UI/游戏可用 | 慢，存在视觉幻觉 |
| **DroidRun（已更名/并入 Mobilerun 品牌【待核实】）** | Python Android Agent，Portal 无障碍服务 + 内置 MCP | MIT | 不需要 root，Agent 化 | 只支持 Android |

URL：https://github.com/mobile-dev-inc/maestro ・ https://github.com/mobile-next/mobile-mcp ・ https://github.com/droidrun/droidrun ・ https://github.com/appium（appium-mcp 待核实）

---

## 3. 单元 / 集成 / API 测试生成

### 3.1 Meta TestGen-LLM（论文，未开源）
- 提出“**Assured LLMSE**”过滤链：候选测试必须**能编译 → 能通过（多次运行排除 flaky）→ 确实提高覆盖率**，才会被接受。Meta 在内部落地（Instagram/Facebook）。
- 这是“如何不信任 LLM 产出的测试”的范式，**应该写进我们 SKILL 的验收规则**。https://arxiv.org/abs/2402.09171

### 3.2 Qodo Cover（原 Cover-Agent）
- TestGen-LLM 的首个开源实现：测基线覆盖率 → LLM 生成（LiteLLM 多模型）→ 编译/运行过滤 → 只保留提升覆盖率的测试 → 迭代。
- **AGPL-3.0，2025-06 已归档、不再维护**（检索结果称“建议 fork”，并转向 Qodo 商业产品）【归档时间以二手来源为准，建议核实】。思路可借鉴，**代码不建议直接集成**（AGPL 且已停更）。https://github.com/qodo-ai/qodo-cover

### 3.3 Diffblue Cover
- Java 单测，**基于字节码的强化学习/搜索**，不靠 LLM；生成的测试保证能编译、能通过；能批量跑全仓；有 IntelliJ/CLI/CI 集成，最近定位为 AI Coding Agent 的“安全网”。
- 局限：只支持 Java/JVM；测试是“锁定现有行为”的回归测试（**oracle 等于当前实现，发现不了已有的 bug**）；商业闭源。https://www.diffblue.com

### 3.4 Keploy
- 用 **eBPF** 无侵入录制真实 API 流量，自动生成测试 + 依赖 mock（DB/下游），回放即回归；也有 LLM 单测生成功能。**Apache-2.0**。
- 对我们的价值：后端/API 项目的“流量即用例”组件。https://github.com/keploy/keploy

### 3.5 EvoMaster
- 基于搜索的测试（进化算法），用于 REST/GraphQL/RPC 系统级 fuzz；黑盒（只用 OpenAPI）或白盒（JVM 插桩）；输出 JUnit/Python/JS 测试。**LGPL-3.0**。
- Oracle：5xx、schema 违约、错误码等**自动 oracle**。https://github.com/WebFuzzing/EvoMaster

### 3.6 通用 Coding Agent 的测试工作流（事实标准）
- **AGENTS.md**（Codex 等多家支持，按目录层级覆盖）：写测试命令和“改完必须跑测试”之类的规则。https://agents.md
- **Claude Code**：`.claude/agents/test-runner.md` 子代理 + `/generate-tests` 命令 + PostToolUse hooks 自动跑测试；Skills（`.claude/skills/*/SKILL.md`）。
- **GitHub Copilot**：`.github/copilot-instructions.md`、`*.instructions.md`、自定义 agent（如 Test Specialist）。
- **Kiro（AWS）**：Spec-driven，用 EARS 写需求 → design → tasks；**把 EARS 需求映射为基于属性的测试（PBT）**，失败时三选一修复：spec / 实现 / 测试。https://kiro.dev
  - **对我们的意义**：“需求 → 不变量（property）→ PBT”是解决业务逻辑 oracle 的最好范式之一，可以直接借鉴进 SKILL 的“业务不变量”章节。
- **Antithesis**：确定性模拟测试（DST），控制所有非确定性、可完美重放；已经提供面向 Claude Code/Codex 的 agent skills/插件，加上 Multiverse Debugger。商业产品，面向分布式系统。https://antithesis.com

---

## 4. 游戏测试与“玩法合理性”评估

### 4.1 商业产品
| 产品 | 机制 | 玩法/平衡评估能力 | 备注 |
|---|---|---|---|
| **modl.ai**（modl:test / modl:play） | 引擎插件（Unity/Unreal）+ AI bots 探索关卡、回归测试；**玩家模拟**用于难度曲线/经济/进度平衡分析；仪表盘汇总覆盖/性能/bug 聚类 | **有**（玩家模拟、平衡） | 闭源 SaaS，客户包括 King、Riot 等 |
| **nunu.ai**（YC、a16z Speedrun） | 多模态 Agent 看画面帧，用键鼠/触控操作；自然语言测试指令；真机农场（iOS/Android/PC） | 主要做功能/回归，“玩家模拟”是叙事方向 | 黑盒、无需改引擎 |
| **GameDriver** | Unity/Unreal 运行时对象树查询（**HierarchyPath/HPath**），NUnit 测试；Test Assistant 带 **MCP**，让 AI 读运行时层级来起草测试；SmartAgents（Lua）用于游戏循环内的脚本 | 弱（偏功能） | 商业闭源 |
| **Regression Games** | Unity 集成的目标驱动 Agent/合成玩家，回归 + 平衡 + 进度阻断检测 | **有**（难度尖峰、不可达目标） | 商业【近期产品状态待核实】 |
| **Razer Wyvrn QA Companion-AI** | 零集成视觉 AI：检测渲染/物理/UI 异常，追踪 FPS/内存，自动生成 Jira 报告（含前置录像缓冲） | 无（偏缺陷捕获） | 商业 |

### 4.2 开源组件
- **Airtest + Poco（网易）**：图像识别 + UI 层级（Unity/Cocos/UE 等 SDK），Python，Apache-2.0；很适合作为 LLM 游戏 Agent 的感知和执行底座。https://github.com/AirtestProject/Airtest
- **GdUnit4（Godot）**：GDScript/C# 单测 + 场景 runner，支持无头运行，MIT【待核实】；社区 Godot MCP（如 godot-mcp）可以把编辑器/运行/测试暴露给 Agent。https://github.com/MikeSchulze/gdUnit4
- **Unity MCP**（IvanMurzak/Unity-MCP、CoplayDev/unity-mcp 等社区实现，以及 Unity 官方 AI 的 MCP 桥【官方形态待核实】）：进入 Play Mode、读 Console、截 Game View、跑 Unity Test Framework、模拟输入。
- **研究/基准**：
  - **lmgame-Bench / GamingAgent**（模块化 harness：感知/记忆/推理开关）https://github.com/lmgame-org/GamingAgent
  - **VideoGameBench**（23 款游戏，Lite 模式会暂停等待推理）https://www.vgbench.com
  - **Orak（Krafton）**：12 款游戏，**用 MCP 做即插即用接口**
  - **RuleSmith**：LLM 自博弈 + 贝叶斯优化，搜索规则参数以平衡胜率【arXiv 编号待核实】
  - **TITAN**：MMORPG 测试 Agent，带 LLM oracle
  - **PlaytestArena / Play2Code**：编码 Agent 与游玩 Agent 互相反馈，修复生成游戏中的玩法 bug【名称/出处待核实】
- **“玩法合理性/交互合理性”评估的现状**：
  1. 能自动化的：**可达性**（关卡/成就能否完成）、**软锁/死循环**、**难度曲线**（用不同技能水平的 bot 跑通关率和耗时）、**经济/数值平衡**（模拟 + 统计胜率/通胀）、**新手引导清晰度**（AI persona 走查）。
  2. 做不到/不可信的：“手感/乐趣”。LLM persona 存在**讨好倾向**，需要强制对抗式 prompt，并用人类数据校准（业界共识）。
  3. **目前没有产品把“玩法合理性检查清单”做成项目可定制、可移植的 Agent 规范**。

---

## 5. 与我们定位最接近的“生成项目专属测试指南/技能”类竞品

| 方案 | 做了什么 | 和我们的差距 |
|---|---|---|
| **Anthropic `skill-creator`**（anthropics/skills） | 造 skill 的元 skill：访谈 → 生成 SKILL.md/scripts/references → **带 skill 与不带 skill 的 eval 对比**，并优化 description 的触发精度 | 通用，**没有测试领域知识**（测试范围分析、oracle 设计、覆盖度量）；它的 eval 机制值得借鉴 |
| **Anthropic `webapp-testing` skill** | 通用 Web 测试 SKILL：先侦察再行动（networkidle → 截图/DOM → 操作），抓 console 日志，管理服务器生命周期 | **不是项目专属**，只做 Web |
| **qaskills.sh（`npx qaskills add …`）** | QA 专用 SKILL 目录：四象限拆解（正向/负向/边界/异常）、测试金字塔、POM、flaky 治理 | 是**通用模板市场**，不分析目标项目 |
| **Playwright `init-agents` + seed + Planner** | 为宿主 Agent 生成 agent 定义，项目上下文来自 seed + PRD | 只做 Web E2E；产物是测试计划/代码，不是可移植的 SKILL |
| **TestSprite MCP** | 读代码/PRD → 规范化 PRD → 测试计划 → 云端执行 | 闭源、执行绑云端、产物不可移植；不做游戏/玩法 |
| **Autify Genesis** | 规格 → 测试观点/用例（人工审阅、可追溯） | 闭源，以文档为中心，不产出 Agent 可加载的技能 |
| **QA.tech 知识图谱** | 探索出应用状态图作为长期记忆 | 闭源，只做 Web；图谱不导出成 Agent 规范 |
| **Kiro specs** | requirements/design/tasks + PBT | 面向开发而不是测试；不分析现有项目 |
| **AGENTS.md / CLAUDE.md / copilot-instructions / Cursor rules，加上 `/init` 类命令** | 自动生成项目说明，含测试命令 | 通常只有“怎么跑测试”一两行，**没有测试范围、要点和 oracle** |

**结论**：没有发现任何产品或开源项目在做“分析任意项目（Web/移动/后端/游戏）→ 产出可移植、Agent 无关的项目专属测试 SKILL（含测试范围、方式、要点、oracle、玩法/交互检查）”。最接近的是 skill-creator（形态对、领域不对）、TestSprite（领域对、形态封闭）和 Playwright Planner（思路对、只做 Web）。【以 2026-12 的检索为准，可能存在没被收录的小型开源项目】

---

## 6. 竞品对比表（总表）

| 工具 | 类别 | 开源/License | 项目理解方式 | 用例生成 | Oracle | 跨端 | 产出可移植性 |
|---|---|---|---|---|---|---|---|
| Playwright Test Agents | Web E2E | ✅ Apache-2.0 | seed + PRD + 探索 | MD 计划→代码 | 代码断言 | Web | 高（标准代码） |
| Playwright MCP/CLI | 执行层 | ✅ Apache-2.0 | a11y 快照 | — | — | Web | — |
| Chrome DevTools MCP | 执行/诊断 | ✅ Apache-2.0【待核实】 | DOM/网络/性能 | — | console/网络/Lighthouse | Web | — |
| browser-use | 执行 Agent | ✅ MIT | DOM 为主 | NL 任务 | LLM 判定 | Web | 低 |
| Stagehand | 混合 SDK | ✅ MIT | DOM + LLM | act/observe | extract + Zod | Web | 中 |
| Midscene.js | 视觉 Agent | ✅ MIT | 截图 VLM | NL/YAML | aiAssert（VLM） | Web/Android/iOS | 中（YAML） |
| Magnitude | 视觉测试框架 | ✅ Apache-2.0 | 截图 VLM | NL→缓存 plan | VLM 断言 | Web（规划扩展） | 中 |
| Shortest | NL E2E | ✅ MIT【待核实】 | Playwright + Claude | NL | LLM + callback | Web | 中 |
| Skyvern | RPA | ✅ AGPL-3.0 | 视觉 | 工作流 | LLM | Web | 低 |
| Hercules | 测试 Agent | ✅ AGPL-3.0 | Gherkin | Gherkin | LLM + 断言 | Web/API | 中 |
| Maestro MCP | 移动执行 + 产物 | ✅ Apache-2.0 | 视图层级 | YAML flow | YAML 断言 | iOS/Android/Web | 高 |
| mobile-mcp | 移动执行层 | ✅ Apache-2.0 | a11y + 截图 | — | — | iOS/Android | — |
| DroidRun | Android Agent | ✅ MIT | a11y | NL | LLM | Android | 低 |
| Qodo Cover | 单测生成 | ✅ AGPL-3.0（已归档） | 源码 + 覆盖率 | LLM | 编译/通过/覆盖率增量 | 多语言 | 高 |
| Diffblue | 单测生成 | ❌ | 字节码 + RL | 搜索 | 当前行为 | Java | 高 |
| Keploy | API 测试 | ✅ Apache-2.0 | eBPF 流量 | 录制 | 回放比对 | 后端 | 高 |
| EvoMaster | API fuzz | ✅ LGPL-3.0 | OpenAPI/插桩 | 进化搜索 | 5xx/schema | 后端 | 高 |
| TestSprite | 全栈 SaaS | ❌ | 代码 + PRD 推断 | 计划 + 用例 | 云端执行 | Web/API | 低 |
| QA.tech | 探索 SaaS | ❌ | 知识图谱 | 意图驱动 | Agent | Web | 低 |
| Octomind / Checksum / QA Wolf | E2E 生成/服务 | ❌ | crawl/会话/人工 | Playwright | 断言 | Web（QA Wolf 含移动） | 高 |
| Momentic / mabl / Testim / Applitools | 平台 | ❌ | 录制/NL/crawl | 平台格式 | 断言/Visual AI | 多端 | 低 |
| Meticulous | 前端回归 | ❌ | 会话录制 | 自动 | 新旧版本差分 | Web 前端 | 低 |
| modl.ai | 游戏 QA/平衡 | ❌ | 引擎插件 | bot 探索 | 崩溃/性能/统计 | Unity/Unreal | 低 |
| nunu.ai | 游戏 QA | ❌ | 视觉 | NL | VLM | 移动/PC | 低 |
| GameDriver | 游戏自动化 | ❌ | HPath 对象树 + MCP | NUnit | 代码断言 | Unity/Unreal | 中 |
| Airtest/Poco | 游戏自动化 | ✅ Apache-2.0 | 图像 + UI 树 | 脚本 | 图像/断言 | 移动/PC 游戏 | 高 |
| skill-creator | 元 skill | ✅（anthropics/skills，License 按目录不同【待核实】） | 访谈 + 代码 | SKILL.md | with/without 评测 | 通用 | 高 |
| webapp-testing / qaskills | 通用测试 skill | ✅ | 无（通用） | — | — | Web 为主 | 高 |

---

## 7. 市场空白与我们的差异化机会

1. **“项目专属测试 SKILL 编译器”这个空位**：现有产品的产物要么是测试代码，要么是 SaaS 内部状态。我们输出的是**Agent 无关、可版本化、可审阅的 SKILL.md + references + scripts**，Claude Code/Codex/Copilot/Antigravity/Cursor 都能加载。和 Playwright Agents/Maestro MCP 不竞争，而是**把它们编排成项目专属打法**。
2. **一个 SKILL 覆盖全栈多形态**：单测（TestGen-LLM 过滤链）+ API（Keploy/EvoMaster）+ Web E2E（Playwright）+ 移动（Maestro/mobile-mcp/Midscene）+ 游戏（Godot/Unity MCP、Airtest）。竞品几乎都只占一格。
3. **Oracle 优先**（最大的技术护城河）：在 SKILL 里显式生成“判定层级”：
   - L0 确定性信号：崩溃、console 报错、网络 5xx、schema、性能阈值、a11y
   - L1 业务不变量/属性：借鉴 Kiro 的 EARS→PBT，例如“余额永不为负”“关卡必有解”
   - L2 差分/基线：Meticulous 式新旧版本对比、视觉基线
   - L3 LLM/VLM 判定：必须附证据（截图 + 状态），并做外部状态复核，防“幻觉通过”
   - 同时规定反作弊规则：禁止 Healer 改松断言、禁止 Agent 自判通过却拿不出证据。
4. **玩法合理性/交互合理性**：业界只有闭源的 modl.ai/Regression Games 在做，且没有可移植规范。我们可以产出：
   - 项目专属的玩法检查表：可达性、软锁、难度曲线、经济平衡、新手引导、反馈及时性、误操作恢复
   - 数值模拟脚本：headless 批量自博弈 + 统计阈值
   - 对抗式 persona 走查（新手/老手/破坏者），明确标注“需人工确认”的项（手感/乐趣）
5. **项目分析可复现**：参考 skill-creator 的 with/without eval，对生成的 SKILL 做**基于变异/注入缺陷的评测**（mutation score、注入 bug 的检出率），用数据证明“加载 SKILL 后覆盖和检出提升”。这是竞品普遍缺的可信度指标。
6. **渐进式披露与增量更新**：借鉴 QA.tech 的知识图谱和 Playwright 的 seed：分析阶段产出应用状态图/功能清单 → SKILL 主文件保持精简，细节放进 references/；PR 级增量刷新（只重新分析变更模块）。
7. **执行优先走 CLI + Skill**：沿用 playwright-cli 的思路，在长流程中减少 MCP 带来的上下文膨胀。

---

## 8. 可直接复用/集成的开源组件清单（按 License 友好度排序）

**宽松许可（MIT/Apache，可放心集成）**
- Web 执行：`@playwright/test`（含 Test Agents 的计划格式/seed 约定）、`playwright-mcp`、`@playwright/cli`、`chrome-devtools-mcp`（确定性 oracle：console/网络/Lighthouse/trace）、`stagehand`（act/observe 缓存、extract + Zod）、`browser-use`（探索型执行）、`magnitude`（plan-and-replay 设计）、`midscene`（视觉断言，跨 Web/Android/iOS）
- 移动：`maestro`（YAML flow 作为可回放产物 + `maestro mcp`）、`mobile-mcp`、`droidrun`、Appium（appium-mcp 的 License 待核实）
- 后端/API：`keploy`（流量录制→测试 + mock）
- 游戏：`Airtest/Poco`、`GdUnit4` + 社区 Godot MCP、社区 Unity MCP（逐个核实 License）、`lmgame-org/GamingAgent` 的 harness 设计
- Skill 生态：`anthropics/skills` 中的 `skill-creator`（eval 机制）、`webapp-testing`（侦察再行动模式）、agentskills.io 规范、qaskills 模板（四象限、flaky 治理）作为 references 素材
- 基于属性的测试库：Hypothesis（Python）、fast-check（JS/TS）、jqwik（Java）、proptest（Rust），用来落地“业务不变量”oracle【这些是成熟库，非本次检索重点】
- 变异测试（评估 SKILL 质量）：Stryker（JS/TS/C#）、PIT（Java）、mutmut（Python）【同上】

**弱 copyleft（可作为外部工具调用）**
- `EvoMaster`（LGPL-3.0）：REST/GraphQL/RPC 系统级 fuzz，当作 CLI 外部依赖调用

**强 copyleft，只借鉴思路，不嵌入代码**
- `qodo-cover`（AGPL-3.0、已归档）：TestGen-LLM 过滤链思路
- `skyvern`、`testzeus-hercules`（AGPL-3.0）

**只能借鉴方法论（闭源）**
- Meta TestGen-LLM（论文）、Diffblue（回归锁定）、Meticulous（确定性回放 + 差分）、QA.tech（知识图谱）、Autify Genesis（测试观点/可追溯）、TestSprite（PRD 规范化）、Kiro（EARS→PBT）、Antithesis（确定性模拟 + Agent skills）、modl.ai/Regression Games（玩家模拟、平衡）

---

## 9. 不确定性汇总（建议上线前逐条核实）
- 需要核实 License：Chrome DevTools MCP、Shortest、Appium MCP、GdUnit4、各家 Unity/Godot MCP 实现、anthropics/skills 各目录。
- Qodo Cover 2025-06 归档、DroidRun 改名 Mobilerun、Regression Games 当前产品状态：都只有单一二手来源。
- playwright-cli 的 token 节省倍数、Playwright Test Agents 的确切起始版本（检索称 v1.56+）。
- 研究项目（RuleSmith、PlaytestArena/Play2Code、TITAN、GUITAR-Bench、WebTestPilot）的具体 arXiv 出处没有逐一打开验证。
- “没有直接竞品”的结论只基于本次检索，建议再到 GitHub 搜一下 `test skill generator`、`testing SKILL.md generator`、`qa agent skill`，查漏补缺。