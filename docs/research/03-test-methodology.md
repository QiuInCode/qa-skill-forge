# AI 可机器化套用的测试方法论知识库：调研报告

> 调研日期 2026-12。我用 search_web 查证了以下几项：HTSM/SFDIPOT、ISO/IEC 25010:2023 的条目、蜕变测试综述、Desurvire HEP/PLAY 与 Federoff 的渊源、LLM-as-judge 偏差研究、WCAG 2.2 新增准则、HIG/Material 触控尺寸、Meta ACH（变异测试驱动的 LLM 测试生成）、TOGA/LLM oracle 研究、Testing Trophy、程序化 persona 自动试玩、LLM 截图启发式评估的准确率。
> 其余内容属于业界通识，在文末列出出处。凡是带具体数值的地方都注明了来源或标为"经验值"。

---

## 0. 核心结论（先给结论）

1. **知识库要编码成"触发条件 → 技术 → 产出物 → oracle"的规则，而不是教科书。**
   - 做法是：AI 先填出项目的 Test Profile，再按 Profile 里的特征去匹配技术。例如：有数值输入域就用边界值；一条业务规则有 3 个以上条件就用决策表；有状态机就做状态迁移；可配置参数有 4 个以上就做 pairwise；没有 oracle 就用蜕变测试；有关卡就跑求解器。
   - 这样框架的产出才稳定、可复现。
2. **范围分析用三层框架：**HTSM 的 SFDIPOT 拆"测什么"，ISO/IEC 25010:2023 的 9 个特性拆"好坏的标准"，RBT 排"先测什么、测多深"。这三层足以覆盖功能、业务、UX、玩法的范围推导。
3. **覆盖度必须区分"执行到（exercised）"和"验证过（verified，有强 oracle）"。**
   - 每个维度先定义一个"覆盖项全集 U"，按风险加权计算。
   - 再用变异分数衡量"测试是否真的能抓 bug"。
   - 另外要单独报告"全集本身的置信度"：AI 抽取的全集可能漏项。
4. **Oracle 是 AI 测试的真正瓶颈，要按可信度分层使用：**显式规格 / 断言 > 不变量 / 属性 > 蜕变关系 > 差分 > 快照回归 > 隐式 oracle（崩溃 / 报错 / 无障碍违规）> LLM-as-judge > 人工。
   - LLM-as-judge 只用于主观维度（UX、玩法体验）。必须配合 rubric、多次采样、交换顺序，并用一小批人工标注集校准。
5. **UX 和玩法里最适合自动化的部分：**
   - 能自动做的：可度量的启发式（对比度、触控尺寸、反馈延迟、空态 / 错误态、可解性、难度曲线指标、经济流量）、模拟（蒙特卡洛 + 多 persona 代理）、跨页面一致性检查。
   - 只能"AI 初筛 + 人复核"的：主观"乐趣"、审美、叙事。

---

## ① 方法论映射表

**自动化等级定义：**
- **L3**：全自动 + 确定性 oracle。
- **L2**：AI 执行，由 LLM 或统计方法判定，人工抽检。
- **L1**：AI 起草，人判定。
- **L0**：基本只能人工。

### A. 范围分析 / 策略层

| 方法论 | 适用场景 | AI 可自动化程度 | 需要的项目信息 | 产出物 |
|---|---|---|---|---|
| **风险驱动测试 RBT**（ISTQB / ISO 29119：风险 = 可能性 × 影响） | 所有项目，用于决定测试深度和优先级 | **L2**。可能性能从代码信号推断：变更频率（git churn）、圈复杂度、缺陷历史、外部依赖、新代码比例。影响需要业务语义（支付、存档、隐私 = 高），AI 能初判，但需人确认 | git 历史、模块图、业务关键路径、已知事故 / issue、合规要求 | 风险登记表（含 L、I、ISO 25010 特性、缓解技术），以及测试深度分级 |
| **HTSM / SFDIPOT**（Structure, Function, Data, Interfaces, Platform, Operations, Time） | 快速拆解陌生系统，生成测试想法 | **L2–L3**。最适合 LLM 逐维度遍历代码和文档来填表 | 代码结构、README / PRD、依赖、部署方式、使用场景 | 产品元素清单，每项会挂上测试想法 |
| **HTSM 质量标准**（Capability, Reliability, Usability, Charisma, Security, Scalability, Compatibility, Performance, Installability, Development 等） | 识别"好坏"维度、避免只测功能 | L2 | 产品定位、用户群 | 质量关注点，与 ISO 25010 合并使用 |
| **HTSM 项目环境**（客户、信息、开发关系、团队、设备工具、时间表、交付物） | 决定测试约束和预算 | L1–L2 | CI 配置、可用设备、发版节奏、测试账号 | Profile 的 environment / constraints 部分 |
| **ISO/IEC 25010:2023**（9 特性 / 约 40 子特性：功能适合性、性能效率、兼容性、交互能力（原易用性）、可靠性、信息安全、可维护性、灵活性（原可移植性）、安全性（Safety，新增）） | 质量维度的完备性检查（"有没有漏掉某类质量"） | L2。AI 按项目类型给各特性赋权重 | 项目类型、平台、用户群、合规 | 质量特性权重向量，作为风险 / 覆盖的一个维度 |
| **测试金字塔**（Cohn / Fowler）与 **Testing Trophy**（Kent C. Dodds：静态、单元、集成、E2E，以集成为主） | 决定测试分层与投入比例 | L3（规则化）。纯逻辑多的（引擎、数值、游戏规则）偏金字塔；前端 / UI 多的偏 Trophy；游戏额外加"模拟层" | 技术栈、现有测试框架、架构分层 | 分层策略与每层运行命令 |
| **功能清单 / 需求追踪矩阵 RTM** | 需求覆盖、回归范围 | **L2–L3**。可从 PRD、路由表、菜单、命令注册表、i18n key、事件表、配置表自动抽取 | PRD / 文档、路由、UI 树、API schema | 功能 ID ↔ 规则 ↔ 用例 ↔ 结果的矩阵 |
| **探索式测试**：charter（Hendrickson："Explore <目标> with <资源> to discover <信息>"）+ SBTM 会话 + Whittaker 的 tour（Guidebook / Money / Landmark / Back Alley / Saboteur / Supermodel / Couch Potato 等） | 发现脚本外的问题，尤其 UX 和玩法 | **L2**。Agent 能按 charter 自主探索并记录会话笔记；发现的有效性依赖 oracle | 功能清单、风险表、persona | charter 列表、会话日志、问题单 |

### B. 用例设计技术

| 方法论 | 适用场景（触发条件） | AI 可自动化程度 | 需要的项目信息 | Oracle 来源 |
|---|---|---|---|---|
| **等价类划分 EP** | 任何带输入域的接口（表单、API 参数、配置项、关卡参数） | **L3** | 输入字段的类型、约束、校验规则（从 schema / 校验代码 / 类型定义抽取） | 规格中的有效 / 无效判定 |
| **边界值分析 BVA**（2 值或 3 值） | 数值、长度、时间、数量上下限，以及分页、库存、等级上限 | **L3** | 约束的具体数值（min/max、off-by-one 敏感点） | 规格；"无效值被拒绝"是隐式 oracle |
| **决策表 / 因果图** | 多条件组合的业务规则（≥3 个条件，如折扣、权限、结算、奖励发放） | **L2–L3**。LLM 从代码分支和文档抽规则，生成完整规则表；冲突和缺失项作为发现输出 | 业务规则文本、相关代码分支 | 决策表的动作列 |
| **状态迁移测试**（0-switch 覆盖所有迁移；1-switch 覆盖迁移对；非法迁移） | 有生命周期的对象（订单、会话、游戏回合、关卡流程、UI 导航） | **L3**（模型已知时）；模型需从代码 reducer / FSM / 枚举或 UI 爬取中提取，属 L2 | 状态、事件、守卫条件、动作 | 模型的预期目标状态；非法事件应被拒绝 |
| **成对 / 组合测试**（t-way；NIST ACTS、PICT） | 配置矩阵（设备 × OS × 语言 × 主题 × 网络）、多参数函数 | **L3** | 参数及取值，加约束（不可组合项） | 通常配合隐式 oracle 或其他 oracle。NIST 的 Kuhn 等实证：故障大多由少数（≤6 个）参数交互触发，2-way 已能抓到相当比例 |
| **基于模型的测试 MBT**（GraphWalker 等） | 导航流、协议、复杂工作流 | **L2**。AI 抽模型，工具遍历生成路径 | 状态机 / 页面图 | 模型断言 |
| **属性测试 PBT**（QuickCheck / Hypothesis / fast-check / SwiftCheck） | 纯函数、序列化（round-trip）、数据结构、数值系统、游戏规则引擎 | **L2–L3**。LLM 擅长提出属性（往返、幂等、交换律、单调、守恒、与参考模型一致），工具负责生成和收缩反例 | 函数签名、领域不变量 | 属性本身 |
| **蜕变测试 MT**（Chen 1998；综述见 Segura 2016、Chen 等 2018） | **无 oracle 问题**：搜索 / 排序 / 推荐、仿真、ML / LLM 功能、渲染、关卡生成器、数值平衡 | **L2**。LLM 提出蜕变关系，框架执行"源输入 → 衍生输入"并比较 | 领域知识（对称性、缩放、置换不变、加入无关项不变、子集单调） | 蜕变关系 |
| **变异测试** | **衡量测试集有效性**（替代"行覆盖率高 = 测得好"的错觉） | **L3**（Stryker / PIT / mutmut / muter 等）。Meta ACH（arXiv 2501.12862）用 LLM 针对特定关注点生成"现实"变异体，再生成杀死它们的测试，工程师接受率 73% | 可运行的测试命令 | 测试是否从通过变为失败 |
| **模糊测试**（覆盖引导：AFL++ / libFuzzer / Jazzer；语法 fuzz；API fuzz：Schemathesis；UI monkey） | 解析器、文件 / 存档导入、网络协议、API、深链、UI 随机操作 | **L3** | 入口函数 / harness、输入语法 / schema | 隐式 oracle（崩溃、断言、sanitizer、5xx、ANR、未捕获异常） |
| **差分测试**（McKeeman 1998） | 有参考实现、旧版本、多平台、多后端 | **L3** | 可对比的两个实现（旧版、Web 与原生、服务端与客户端模拟） | 两者输出是否一致 |
| **快照 / 批准测试**（Approval / Golden） | UI 截图、渲染、导出文件、文案 | L3 执行；首次批准需要 L1 | 稳定渲染环境与确定性 | 已批准的基线 |
| **不变量挖掘**（Daikon 风格；LLM 从代码推断） | 状态复杂、规格缺失 | L2 | 执行轨迹 | 挖掘到的不变量（注意：它只反映"已实现"行为，可能把 bug 固化为预期） |

### C. UX / 交互

| 方法论 | 适用场景 | AI 可自动化程度 | 需要的项目信息 |
|---|---|---|---|
| **Nielsen 十大启发式** | 所有带 UI 的项目 | **L1–L2**。截图 + 操作序列 + 无障碍树做初筛。研究显示朴素提示词效果差、跨页面流程容易盲区；结构化 rubric 和多步管线明显更好（见来源）。适合"候选问题清单 + 人复核" | 页面清单、关键任务、persona、设计规范 |
| **认知走查 Cognitive Walkthrough**（每一步问 4 个问题：用户会想做这件事吗？能注意到正确的控件吗？能把控件和目标联系起来吗？操作后能看到进展吗？） | 新手首次任务、引导流程 | **L2**。Agent 以"新手 persona"一步步执行，每步截图并回答 4 问，天然适合 Agent | 关键任务的目标与成功条件、persona 的先验知识 |
| **WCAG 2.2**（AA 级） | Web / 移动端无障碍 | **L3 部分**：对比度、名称 / 角色 / 值、alt、目标尺寸 24×24 CSS px（2.5.8）、焦点可见、重排、文本缩放，可用 axe-core / Lighthouse / Accessibility Scanner / Xcode Accessibility Inspector。**L2 部分**：焦点不被遮挡（2.4.11）、拖拽替代（2.5.7）、一致帮助（3.2.6）、冗余输入（3.3.7）、无认知测试的认证（3.3.8） | 平台、目标级别（A/AA） |
| **Apple HIG / Material 3** | 移动端原生体验 | **L2–L3**。触控目标（iOS 44×44pt，Android 48×48dp）、安全区、动态字体、深色模式、返回手势 / 系统返回、横竖屏都可以自动检测 | 平台、设计系统 token |

### D. 玩法

| 方法论 | 适用场景 | AI 可自动化程度 | 需要的项目信息 |
|---|---|---|---|
| **MDA 框架**（Hunicke、LeBlanc、Zubek 2004：Mechanics → Dynamics → Aesthetics；8 种美学：Sensation、Fantasy、Narrative、Challenge、Fellowship、Discovery、Expression、Submission） | 把"好不好玩"拆成可验证假设 | **L1–L2**。AI 从规则推导"预期动态"，再用模拟验证动态是否出现 | 核心循环、规则、目标美学（设计意图） |
| **可玩性启发式**（Federoff 2002 → Desurvire HEP 2004 → PLAY 2009：Gameplay、Skill Development、Tutorial、Strategy & Challenge、Immersion、Coolness、Usability / Mechanics、Controls） | 专家式审查、玩法 UX | **L1–L2**。Agent 试玩并对照清单打分；主观项需人工 | 游戏类型、目标玩家 |
| **关卡可解性验证**（BFS / A* / IDA* / SAT / SMT / 约束求解；平台跳跃类用可达性分析） | 解谜、关卡制游戏、程序化生成内容 | **L3**（离散、确定性规则时）。产出最短解长度、解的数量、死局状态数 | 规则引擎可无头调用（headless API）、关卡数据格式 |
| **蒙特卡洛模拟 / 数值仿真** | 随机性（掉落、抽卡、暴击）、经济系统、长局（如 500 天） | **L3** | 可无头运行的模拟器、可设种子的 RNG、参数表 | 
| **AI 代理试玩**（随机 / 贪心 / MCTS / RL 代理；程序化 persona，Holmgård 等 2018；LLM agent） | 难度曲线、卡关点、软锁、主导策略、新手体验 | **L2–L3**。技能分层的代理群（新手 / 普通 / 专家）跑出胜率、尝试次数、耗时分布 | 可程序化的输入接口与观测接口（状态 API 或截图） |
| **经济 / 平衡建模**（Machinations 式的资源流：sources / sinks / converters / traders） | 货币、资源、成长线、卡牌强度 | **L2–L3** | 资源表、产出 / 消耗规则、定价 |
| **心流 / 难度曲线**（Csikszentmihalyi；Jenova Chen 2007 "Flow in Games"） | 进度与挑战的匹配 | **L2**。用代理失败率、尝试次数、时长作为代理指标；目标阈值需设计方给出 | 目标玩家技能分层、设计意图曲线 |

### E. Oracle（详见 ⑥）

| 方法论 | 适用场景 | AI 可自动化程度 | 需要的项目信息 |
|---|---|---|---|
| 规格推导 oracle（LLM 从 PRD / 文档 / docstring 生成断言；TOGA → LLM） | 有文档的功能 | L2。必须标注来源：来自"意图"（文档）还是"实现"（代码） | 文档、注释、类型 |
| LLM-as-judge | 主观质量（文案、UX、视觉、玩法体验） | L2。须配合 rubric、多次采样、交换顺序、人工金标集校准 | rubric、金标样本 |
| 隐式 oracle | 所有项目 | L3 | 日志 / 崩溃 / 控制台 / 网络监控接入 |

---

## ② 项目测试画像（Test Profile）数据模型

**设计原则：**
- 每条事实都带 `source` 和 `confidence`：区分来自文档 / 代码 / 运行观测 / 推断 / 人工确认。
- 未知项进入 `open_questions`，由人回答。
- Profile 是"技术选择规则"和"覆盖全集"的唯一输入。

```yaml
test_profile:
  schema_version: "1.0"
  meta:
    project_id, name, repo_url, commit, analyzed_at, analyzer_model
    provenance_policy: {min_confidence_for_oracle: 0.8}
  classification:
    project_type: [web_app | mobile_app | game | cli | library | api_service | desktop | ml_system]
    game_genre: [puzzle | card | sim | rpg | platformer | idle | ...]   # 仅游戏
    domain: [ecommerce | finance | education | ...]
    criticality: {safety: low, money: high, privacy: med}
    platforms: [{os: ios, min: "16"}, {os: android, min_api: 26}, {web: [chrome, safari]}]
  tech_stack:
    languages, frameworks (React/Godot/SwiftUI/Phaser/Capacitor...), build_cmds,
    existing_tests: {frameworks, cmds: {unit, integration, e2e}, current_coverage, flaky_list}
    test_hooks: {headless_mode, debug_menu, seedable_rng, state_inject_api, time_control, test_ids_present}
  architecture:
    modules: [{id, path, responsibility, depends_on, churn_90d, complexity, owner}]
    entry_points: [routes | scenes | commands | api_endpoints | deeplinks]
    external_deps: [{name, type: api|sdk|db|payment|ads|analytics, mockable}]
    persistence: [{kind: localstorage|sqlite|cloud_save|file, schema_versioned: bool, migration: bool}]
  features:                      # 功能清单 = 需求覆盖全集
    - id: F-012
      name, description, module_refs, entry_points
      user_value: high|med|low
      source: [prd#3.2 | code:src/x.ts:40 | observed]
      confidence
      acceptance_criteria: [Given/When/Then ...]
  business_rules:                # 业务规则覆盖全集
    - id: BR-031
      feature_ref, statement
      conditions: [{name, domain}]
      actions: [...]
      decision_table_ref
      source, confidence
      conflicts_or_gaps: [...]   # 冲突 / 缺失本身就是发现
  data_domains:                  # EP / BVA 输入
    - field: "order.quantity"
      type: int
      valid: "[1, 99]"
      invalid_classes: ["<=0", ">99", "non-int", "null"]
      boundaries: [0, 1, 99, 100]
      source
  state_machines:
    - id: SM-level-flow
      states: [...]
      initial
      terminal
      transitions: [{from, event, guard, to, action}]
      illegal_events_expected: reject|ignore
      source: code|ui_crawl|doc
  ui_model:
    screens: [{id, name, route_or_scene, interactive_elements: [...], states: [loading, empty, error, populated, offline]}]
    navigation_graph: [{from, action, to}]
    key_journeys: [{id, persona, goal, steps, success_criteria, frequency, business_value}]
    design_system: {tokens, min_touch_target, contrast_target: AA}
    i18n: {locales, rtl: bool, longest_locale}
  game_model:                    # 仅游戏
    design_intent: {target_aesthetics: [challenge, discovery], target_session_min, target_audience_skill}
    core_loop: [...]
    mechanics: [{id, introduced_at_level, tutorialized: bool}]
    content: {levels: {count, format, generator: hand|procedural}, cards_items: [...]}
    rules_engine: {headless_callable: bool, deterministic: bool, rng_seedable: bool}
    economy: {resources: [{id, sources, sinks, cap}], prices, conversion_rates}
    progression: {unlock_schedule, difficulty_params}
    balance_targets: {win_rate_band: [0.45, 0.55], level_fail_rate_band: [0.1, 0.4], max_difficulty_jump: 1.5x}
    personas: [{id: novice, policy: random|greedy|mcts|llm, skill_noise: 0.3}]
    invariants: ["金币 >= 0", "存档读写往返一致", "关卡至少一解"]
  quality_model:                 # ISO 25010 权重
    weights: {functional_suitability: 0.3, interaction_capability: 0.2, reliability: 0.2, security: 0.1, performance: 0.1, ...}
  risks:
    - id: R-007
      title
      quality_char
      element_refs: [F-012, SM-x]
      likelihood: 1-5
      impact: 1-5
      signals: [high_churn, no_tests, money_path]
      techniques: [decision_table, pbt, mutation]
      required_depth: smoke|standard|deep
  oracles:
    - id: O-03
      type: spec|invariant|property|metamorphic|differential|snapshot|implicit|llm_judge|human
      applies_to: [...]
      definition
      source: doc|code|inferred
      strength: strong|weak
      confidence
      calibration: {golden_set, agreement}   # 仅 llm_judge
  environment:
    devices: [{kind: simulator|real, id_via_env: true}]
    test_accounts_via_env
    network_profiles
    reset_strategy
    forbidden_actions: ["卸载 App", "清空存档", "强杀非本项目进程", "真实支付"]
    budgets: {time_min, llm_tokens, device_minutes}
  coverage_model:                # 见 ③
    dimensions: [...]
    targets: {...}
    gates: {...}
  traceability: {matrix_ref}     # F ↔ BR ↔ Risk ↔ TestCase ↔ Result ↔ Evidence
  open_questions: [{id, question, blocks: [BR-031], default_assumption}]
```

**技术选择规则（建议做成知识库里的可执行规则）：**

| 当 Profile 满足 | 生成 |
|---|---|
| `data_domains` 非空 | EP + BVA 用例 |
| `business_rules.conditions ≥ 3` | 决策表（全规则列）+ 冲突 / 缺失检查 |
| `state_machines` 非空 | 0-switch 全迁移 + 非法事件；高风险时加 1-switch |
| 配置 / 平台参数 ≥ 3 个 | 2-way pairwise；高风险时 3-way |
| 存在纯函数 / 序列化 / 存档 | PBT（往返、幂等、守恒） |
| oracle 缺失且输出可比较 | 蜕变测试 |
| 存在解析 / 导入 / 外部输入 | fuzz |
| 有旧版本或多实现 | 差分 |
| `game_model.rules_engine.headless_callable` | 求解器可解性 + 多 persona 模拟 + 经济蒙特卡洛 |
| UI 存在 | 页面爬取 + a11y 自动扫描 + 认知走查（key_journeys）+ Nielsen 初筛 |
| 任一 risk 为 deep | 对该模块跑变异测试，作为有效性门禁 |

---

## ③ 覆盖度指标设计

### 3.1 统一公式

对每个维度 d：先定义覆盖项全集 U_d，每项 i 有风险权重 w_i（例如 L×I，归一化），再定义覆盖强度 c_i：

| c_i | 含义 |
|---|---|
| 0 | 未触达 |
| 0.3 | 执行到，但只有隐式 oracle（没崩） |
| 0.7 | 有弱 oracle（快照 / LLM 判定 / 推断规格） |
| 1.0 | 有强 oracle（规格断言 / 属性 / 蜕变 / 差分），且结果可复现 |

- **维度覆盖度**：`Cov_d = Σ w_i·c_i / Σ w_i`
- **风险残余**：`ResidualRisk = Σ_r L_r·I_r·(1 − c_r)`。这比"百分比"更适合作为发版门禁。
- **综合覆盖**：不建议简单加权平均（各维度会互相补偿）。建议两种做法之一：
  - 门禁式：每个维度都达到下限才算通过；
  - 加权几何平均：任一维度为 0 时综合为 0。

### 3.2 维度清单（全集如何由 AI 计算）

| 维度 | 全集 U 的来源 | 覆盖项定义 | 建议目标 |
|---|---|---|---|
| 需求 / 功能覆盖 | features + acceptance_criteria | 每条验收标准至少 1 个通过用例 | 高风险 100%，总体 ≥ 90% |
| 业务规则覆盖 | 决策表的规则列 | 每条规则列都有用例 | 100% 规则列；冲突项要全部澄清 |
| 数据域覆盖 | EP 类 + 边界点 | 每个有效类、无效类、边界点都有用例 | 100% |
| 状态覆盖 | 状态集合 | 状态被到达且断言正确 | 100% |
| 迁移覆盖 | 迁移集合（含非法事件） | 0-switch 100%；高风险时 1-switch | 0-switch 100% |
| 页面 / 界面状态覆盖 | screens × {loading, empty, error, populated, offline} | 每个组合被渲染并检查过 | ≥ 90% |
| 交互元素覆盖 | 每个页面的可交互元素 | 被触发且有可观测反馈 | ≥ 95% |
| 交互路径覆盖 | key_journeys + 导航图的边 | 关键旅程端到端 100%；导航边覆盖；k 长路径抽样 | 旅程 100%，边 ≥ 90% |
| 组合覆盖 | t-way 组合集 | t-way 组合被至少 1 个用例包含 | 2-way 100% |
| 质量特性覆盖 | ISO 25010 中权重 > 0 的子特性 | 每个子特性至少有 1 类测试或检查 | 100%（在有权重的范围内） |
| 风险覆盖 | risks | 按 required_depth 达到对应强度 | deep 风险的 c ≥ 0.7 |
| 平台矩阵覆盖 | platforms × devices × locales | 冒烟用例在每个单元格都跑过 | 主平台 100% |
| 代码覆盖（辅助） | 行 / 分支 | 工具度量 | 只作参考，不作主门禁 |
| **有效性：变异分数** | 变异体（排除等价变异体） | 被杀死的比例 | 高风险模块 ≥ 70–80%（经验值） |
| UX 启发式覆盖 | screens × 启发式 / 检查项 | 每项被评估并给出结论 | 关键页 100% |
| 玩法覆盖（游戏） | 关卡 / 卡牌 / 道具 / 机制 / persona | 关卡求解率；每个内容项在模拟中被使用；每种机制被代理触发；每个 persona 都跑过 | 关卡可解 100%；内容使用 ≥ 95% |

### 3.3 三个关键补充

1. **全集置信度（Universe Confidence）**
   - AI 抽取的 U 可能漏项。每个维度要报告 U 的来源交叉度：例如功能同时被文档、路由、UI 爬取命中的比例。
   - 对动态探索得到的状态 / 页面，用**物种丰富度估计**（Chao1：`S_est = S_obs + f1²/(2·f2)`，其中 f1/f2 是只被观察到 1 次 / 2 次的状态数）估计未发现状态数，并报告"发现饱和度 = S_obs / S_est"。
2. **区分 exercised 与 verified**
   - 报告里必须同时给出两个数，防止"跑过 = 测过"。
3. **Oracle 强度审计**
   - 自动检查用例里是否存在空断言、恒真断言、只断言"不崩"的情况。
   - 这类用例在覆盖率里应降级为 c = 0.3。

---

## ④ 检查清单骨架

### 4.1 UX / 交互检查清单

每项标注：**[A] 自动确定性 / [J] Agent + LLM 判定 / [H] 需人工**。

**页面级（每个 screen × 每个界面状态）**
- [A] 无障碍树：控件都有名称 / 角色 / 值（WCAG 4.1.2）；图片有替代文本（1.1.1）
- [A] 文本对比度 ≥ 4.5:1，大字 ≥ 3:1（1.4.3）；非文本对比度 ≥ 3:1（1.4.11）
- [A] 触控目标：Web ≥ 24×24 CSS px（2.5.8），iOS ≥ 44pt，Android ≥ 48dp；相邻目标间距足够
- [A] 文本放大 200% 或动态字体最大档时无截断 / 重叠（1.4.4）；320 CSS px 宽重排（1.4.10）
- [A] 安全区 / 刘海 / 手势条不遮挡可交互元素；横竖屏；深色模式
- [A] 最长语言（如德语）和 RTL 下布局不溢出；无硬编码文案、无缺失 i18n key
- [A] 加载态、空态、错误态、离线态都存在且有出路（重试 / 返回）
- [J] 视觉层级：主要动作一眼可辨；同一页不超过 1 个主按钮；对齐与间距一致
- [J] 文案：使用用户语言而非技术术语；错误信息说明原因并给出解决方法

**流程级（每条 key_journey）**
- [A] 端到端可完成；步数和耗时达标；无死路（每个页面都可返回）
- [A] 每次操作在约 100ms 内有可见反馈（经验阈值）；超过 1s 的操作有进度指示
- [A] 中断恢复：切后台再回来、来电、旋转、网络切换后状态不丢；表单输入不丢（3.3.7 冗余输入）
- [A] 系统返回 / 返回手势行为符合平台预期；弹窗可关闭
- [A] 键盘 / 焦点：焦点可见（2.4.7）且不被遮挡（2.4.11），顺序合理；软键盘不遮挡输入框
- [J] 认知走查：以新手 persona 每步回答 4 问，任一为"否"即为问题
- [J] 一致性（跨页面）：同一概念同名、同一动作同位置同样式、帮助入口位置一致（3.2.6）
- [J] 防错：破坏性操作需二次确认或支持撤销；拖拽有单指替代（2.5.7）；认证不依赖认知测试（3.3.8）

**Nielsen 十条（建议 Agent 逐条输出：证据截图 + 严重度 0–4）**
1. 系统状态可见 — [A] 加载 / 进度 / 选中态检测 + [J]
2. 系统与现实匹配 — [J]
3. 用户控制与自由（撤销 / 退出）— [A] 返回 / 关闭可达性 + [J]
4. 一致性与标准 — [A] 设计 token 偏差检测 + [J]
5. 防错 — [J]
6. 识别优于回忆 — [J]
7. 灵活高效（快捷方式、记住选择）— [J] / [H]
8. 美观简约 — [J]，研究中 LLM 在此项相对擅长
9. 帮助识别、诊断、恢复错误 — [A] 错误注入 + [J]
10. 帮助与文档 — [J]

**问题输出格式：**`{screen, step, heuristic/criterion, evidence(screenshot+a11y node), severity, repro_steps, suggestion, confidence}`

### 4.2 玩法检查清单（游戏）

**G1 规则正确性**
- [A] 规则引擎不变量：资源非负、上限不越界、回合 / 时序合法、存档往返一致（PBT）
- [A] 状态机：所有迁移覆盖；非法输入被拒绝；暂停 / 恢复 / 切后台不破坏状态
- [A] RNG：可设种子、可复现；分布符合配置（卡方检验）；保底机制生效

**G2 可解性与内容完整性**
- [A] 每个关卡都可解（求解器）；记录最短解长度、解的数量、分支因子
- [A] 死局 / 软锁：检测不可恢复状态，以及游戏是否提示或提供重开
- [A] 非预期捷径：求解器找到比设计解短很多的解 → 标记
- [A] 每个内容项（卡牌 / 道具 / 机制）在模拟中都被用到；不存在"死内容"

**G3 难度曲线与心流**
- [A] 难度代理指标（最短解长度、所需机制数、persona 失败率、平均尝试次数）随关卡序号整体上升，允许锯齿
- [A] 相邻关卡难度跳变不超过 `max_difficulty_jump`；新机制引入后安排 1–2 关缓冲
- [A] 分技能层看：新手 persona 前 N 关通过率达标、专家 persona 后期仍有挑战（落在 `fail_rate_band` 内）
- [J] 机制引入前有教学（mechanic.tutorialized）；教学是"做中学"而非大段文字（PLAY：Tutorial / Skill Development）

**G4 经济与平衡**
- [A] 蒙特卡洛长局（N 天 × M 种子 × 各 persona）：各资源净流量（产出 − 消耗）、通胀曲线、关键物品获取时间分布
- [A] 无无限刷取循环（买入价 < 卖出价之类的套利检测）；无资源永久短缺导致卡死
- [A] 平衡：各阵营 / 卡牌胜率落在 `win_rate_band`；检测主导策略（某策略对所有对手都占优）；对比选取率与胜率
- [J] 奖励节奏：每次会话至少有一次"有意义的进展"（结合 `target_session_min`）

**G5 体验与反馈（PLAY / HEP 映射）**
- [A] 每个玩家动作都有即时视听反馈（事件 → 动画 / 音效触发日志）
- [A] 输入响应延迟、帧率稳定性（性能采样）
- [J] 目标清晰：玩家随时知道当前目标（截图 + LLM 判定）
- [J] 失败公平：失败原因可理解，可快速重试
- [J] MDA 对照：从规则推导预期动态，看模拟中是否出现；与 `target_aesthetics` 对照
- [H] "好不好玩"、审美、叙事沉浸、"Coolness" — AI 只给观察记录与候选问题

**G6 鲁棒性**
- [A] UI monkey / 输入 fuzz（连点、同时多点、极快操作）
- [A] 存档损坏 / 版本迁移 / 磁盘满
- [A] 中断（来电、切后台）后恢复

---

## ⑤ Oracle 问题：LLM 时代的判定策略（对应任务第 6 点）

**1. 分层使用 oracle（按可信度从高到低）：**
1. 显式规格断言（PRD / 验收标准 → Given/When/Then）
2. 不变量与属性（PBT）
3. 蜕变关系
4. 差分（旧版 / 参考实现 / 跨平台）
5. 快照回归
6. 隐式 oracle（崩溃 / 异常 / ANR / 控制台报错 / HTTP 5xx / 无障碍违规 / 性能阈值）
7. LLM-as-judge
8. 人工

**2. 规格推导的风险：**
- LLM 或挖掘工具从**代码**推出的预期只反映"已实现行为"，可能把 bug 固化成预期。
- 从**文档 / PRD** 推出的才是"意图"。
- 因此每个 oracle 都必须标 `source: doc|code|inferred`。代码与文档不一致时，作为"发现"上报，不能自动选边。
- TOGA 及后续的 LLM oracle 研究也指出：领域深层的后置条件仍是瓶颈，需要用变异分数来评估 oracle 的强度。

**3. LLM-as-judge 的可靠性措施**（参考 Zheng 2023 MT-Bench、LLM-as-a-Judge 综述 2024、Judging the Judges 2024 对位置偏差的系统研究）：
- 已知偏差：位置偏差、冗长偏差、自我偏好、评分漂移。两个候选质量差距越小，位置偏差越明显。
- 对策：
  - 用逐项二元 rubric（"是 / 否 + 证据"），不用 1–10 的笼统打分；
  - 成对比较时交换顺序各评一次，结论不一致就判为"不确定"；
  - 多次采样或多个模型投票；
  - 要求先引用证据（截图区域 / 日志）再下结论；
  - 用 100–300 条人工金标集测一致率（如 Cohen's κ），每个维度单独校准，不达标的维度降级为 L1；
  - judge 模型尽量不与生成用例的模型同源。

**4. 差分与不变量是 AI 时代性价比最高的强 oracle：**
- 差分对象可以是旧版本、Web 与原生、服务端与客户端模拟、同一逻辑的参考实现（LLM 可以写一个"慢但简单"的参考模型来对拍）。
- 不变量可写成守恒、单调、往返、幂等。

**5. "测试本身对不对"：**
- 用变异测试做元 oracle，参考 Meta ACH：先生成和项目关注点相关的现实变异体，再要求测试能杀死它们。
- 另外，生成的测试应先在当前代码上通过，再在注入缺陷后失败。

---

## 关键来源

| 主题 | 来源 |
|---|---|
| HTSM / SFDIPOT | https://www.satisfice.com/download/heuristic-test-strategy-model |
| SBTM | https://www.satisfice.com/download/session-based-test-management |
| ISO/IEC 25010:2023 | https://www.iso.org/standard/78176.html ；概要 https://iso25000.com/index.php/en/iso-25000-standards/iso-25010 |
| 测试金字塔 | https://martinfowler.com/articles/practical-test-pyramid.html |
| Testing Trophy | https://kentcdodds.com/blog/the-testing-trophy-and-testing-classifications |
| 组合测试（NIST ACTS） | https://csrc.nist.gov/projects/automated-combinatorial-testing-for-software |
| 蜕变测试 | Segura 等 TSE 2016 https://doi.org/10.1109/TSE.2016.2532875 ；Chen 等 ACM CSUR 2018 https://doi.org/10.1145/3143561 |
| Oracle 问题综述 | Barr 等 TSE 2015 https://doi.org/10.1109/TSE.2014.2372785 |
| Meta ACH | https://arxiv.org/abs/2501.12862 |
| TOGA | https://arxiv.org/abs/2109.09262 |
| PBT | https://hypothesis.readthedocs.io |
| 变异测试工具 | https://stryker-mutator.io ；https://pitest.org |
| 模糊测试 | https://www.fuzzingbook.org |
| 不变量挖掘（Daikon） | https://plse.cs.washington.edu/daikon/ |
| MBT | https://graphwalker.github.io |
| LLM-as-judge | MT-Bench https://arxiv.org/abs/2306.05685 ；综述 https://arxiv.org/abs/2411.15594 ；位置偏差 https://arxiv.org/abs/2406.07791 |
| Nielsen 十大启发式 | https://www.nngroup.com/articles/ten-usability-heuristics/ |
| 认知走查 | https://www.nngroup.com/articles/cognitive-walkthroughs/ |
| WCAG 2.2 | https://www.w3.org/TR/WCAG22/ ；目标尺寸 https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html ；新增准则 https://www.w3.org/WAI/standards-guidelines/wcag/new-in-22/ |
| 无障碍扫描工具 | axe-core https://github.com/dequelabs/axe-core |
| Apple HIG | https://developer.apple.com/design/human-interface-guidelines/accessibility |
| Material 3 | https://m3.material.io/foundations/designing/structure ；https://m3.material.io/foundations/accessible-design/accessibility-basics |
| MDA | https://users.cs.northwestern.edu/~hunicke/MDA.pdf |
| HEP | Desurvire 等 CHI 2004 https://doi.org/10.1145/985921.986102 |
| PLAY | Desurvire & Wiberg 2009 https://doi.org/10.1007/978-3-642-02774-1_60 |
| Federoff 2002 | Indiana University 硕士论文《Heuristics and Usability Guidelines for the Creation and Evaluation of Fun in Video Games》 |
| 程序化 persona 自动试玩 | Holmgård 等 https://arxiv.org/abs/1802.06881 |
| 经济建模 | Machinations https://machinations.io |
| 心流 | Jenova Chen 2007 "Flow in Games"（CACM） |
| LLM 截图启发式评估准确率 | 结论分歧：有研究称命中 73–77% 预置问题，也有对照研究仅约 21% 与专家重合；Baymard 等行业评测批评朴素提示词。数值仅作量级参考，原始论文未逐一核对 |

**数值使用提示：**
- 触控尺寸（44pt / 48dp / 24px）、WCAG 对比度阈值来自官方文档。
- 100ms 反馈、变异分数 70–80%、胜率 45–55%、失败率区间都是**经验值**，应作为 Profile 中可配置的默认值，而不是硬编码。