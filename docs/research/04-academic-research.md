# 学术界与工业研究进展调研报告：LLM 驱动测试（2024-2026 为主）

> 写在前面：本报告靠 search_web 检索，加上我自己的文献知识整理而成。搜索工具只返回重定向链接，所以下面的 arXiv 链接是我按已知编号手工拼出来的。标 ⚠️ 的编号、数字或标题没逐一核实，引用前请打开链接确认。2025 下半年到 2026 年的工作都只在搜索摘要里见过，可信度更低。

---

## ① 关键论文清单

### A. 综述与单元/代码级测试生成
| 论文 | 年份/会议 | 核心方法 | 关键结论 | 链接 |
|---|---|---|---|---|
| Software Testing with Large Language Models: Survey, Landscape, and Vision (Wang, Chen 等) | TSE 2024 | 整理 100 多篇文献，同时从测试任务和 LLM 技术两个角度归类 | LLM 主要用在单测生成、测试输入生成、oracle、修复上；主要难点是幻觉、上下文太长、提示词敏感、缺少比覆盖率更好的评测指标 | https://arxiv.org/abs/2307.07221 · DOI 10.1109/TSE.2024.3368208 |
| TestGen-LLM: Automated Unit Test Improvement using LLMs at Meta | FSE 2024 Industry | 不从零写测试，而是**增强已有测试**。候选测试要依次过四道关：能编译、多次运行都稳定通过（防 flaky）、不破坏原有行为、覆盖率确实增加 | Instagram 上：75% 能编译，57% 稳定通过，25% 提升了覆盖；工程师接受了 73% 的推荐；被处理的类中有 11.5% 得到改进 | https://arxiv.org/abs/2402.09171 |
| ACH: Mutation-Guided LLM-based Test Generation at Meta | FSE 2025 ⚠️ | 让 LLM 针对**具体关注点**（隐私、合规）生成少量有意义的变异体，再生成能杀死这些变异体的测试；另用一个 LLM agent 过滤等价变异体 | 10,795 个 Kotlin 类，产出 9,095 个变异体、571 个测试；工程师接受 73%，其中约 36% 被认为与隐私直接相关 | https://arxiv.org/abs/2501.12862 ⚠️ |
| CodaMosa | ICSE 2023 | 搜索式测试生成（Pynguin/MOSA）覆盖率停滞时，调用 LLM 产出种子来突破 | LLM 和搜索算法互补，用来突破“覆盖率平台期” | https://github.com/microsoft/codamosa |
| ChatUniTest | FSE 2024 Demo | 自适应地挑选与被测方法相关的上下文，再循环“生成→编译/运行→根据报错修复” | 这套循环已经成了常用基线 | https://arxiv.org/abs/2305.04764 |
| HITS: High-coverage LLM-based Unit Test Generation via Method Slicing | ASE 2024 | 把复杂方法切成多个片段，逐片生成测试 | 复杂方法上的覆盖率超过 EvoSuite 和整体生成的做法 | https://arxiv.org/abs/2408.11324 ⚠️ |
| CoverUp | 2024 (FSE 2025 ⚠️) | 把未覆盖的行/分支喂回 LLM，迭代补测 | 覆盖率反馈能明显提升效果 | https://arxiv.org/abs/2403.16218 |
| MuTAP | IST 2024 | 把存活的变异体喂回提示词，迫使 LLM 写出更强的断言 | 变异反馈能提升抓 bug 的能力 | https://arxiv.org/abs/2308.16557 |
| Do LLMs generate test oracles that capture the actual or the expected program behaviour? (Konstantinou, Degiovanni, Papadakis) | 2024 | 实证研究 LLM 写的断言反映的是“代码现在怎么做”还是“代码应该怎么做” | **LLM 断言大多照抄当前实现**，代码有 bug 也会把 bug 固化下来；有意义的命名和文档能改善这一点 | https://arxiv.org/abs/2410.21136 |
| Can LLMs write good property-based tests? (Vikram 等) | 2023/24 | 从 API 文档生成基于性质的测试 | 性质/不变量式的 oracle 比写死的字面量更稳 | https://arxiv.org/abs/2307.04346 |
| nl2postcond (Endres 等) | FSE 2024 | 把自然语言意图转成形式化后置条件 | 生成的后置条件能抓到真实 bug（Defects4J），可当 oracle 用 | https://arxiv.org/abs/2310.01831 ⚠️ |
| Fuzz4All | ICSE 2024 | 用 LLM 做通用的输入生成和变异 | 跨语言模糊测试，发现大量真实 bug | https://arxiv.org/abs/2308.04748 |
| ChatAFL: LLM-guided Protocol Fuzzing | NDSS 2024 | 从 RFC 中让 LLM 抽取消息语法和**状态机知识**；覆盖率停滞时，让 LLM 预测下一条能推进状态的消息 | 状态和分支覆盖都明显超过 AFLNet | https://github.com/ChatAFLndss/ChatAFL |
| CANDOR（多 LLM 讨论后达成共识来生成 oracle） | 2025 ⚠️ | 多个 agent 讨论加双通道校验，过滤幻觉断言 | 只见过摘要，未核实 | arXiv 编号未核实 |

### B. 测试生成基准
| 基准 | 年份 | 任务 | 怎么衡量“测试质量” | 链接 |
|---|---|---|---|---|
| SWT-bench (Mündler 等, ETH/LogicStar) | NeurIPS 2024 | 根据 GitHub issue 写出能复现问题的测试 | **修复前失败、修复后通过**的比例；修复后补丁的覆盖增量；用 agent 生成的测试筛选补丁，SWE-Agent 的精度翻倍 | https://arxiv.org/abs/2406.12952 |
| TestGenEval (Meta) | ICLR 2025 ⚠️ | 11 个 Python 仓库、1,210 对代码/测试文件；从零写测试、补全测试 | pass@k、覆盖率、**变异分数**；GPT-4o 平均覆盖率只有约 35% | https://arxiv.org/abs/2410.00752 |
| TestEval | 2024 (NAACL 2025 Findings ⚠️) | 210 个 LeetCode 程序 | 整体覆盖，以及**指定某行/分支/路径的定向覆盖**；LLM 在定向覆盖上明显不行 | https://arxiv.org/abs/2406.04531 |
| Themis | FSE 2021 | 52 个可复现的 Android 崩溃 bug | 能否触发已知 bug、触发要多久 | https://github.com/the-themis-benchmarks/home |
| E2EBench（随 AutoE2E 发布） | 2024 | Web 端到端测试 | 覆盖了多少**功能点**（而不是代码行） | https://arxiv.org/abs/2408.01894 |
| AndroidWorld / LlamaTouch / WebArena / OSWorld | 2023-2024 | GUI agent 能否完成任务（不是专门的测试基准） | 任务成功率；LlamaTouch 用“关键状态匹配”判定成功，这个思路可以借来做 oracle | https://arxiv.org/abs/2405.14573 (AndroidWorld)；LlamaTouch UIST 2024 ⚠️ |
| AgentRewardBench | COLM 2025 ⚠️ | 由专家标注的 Web agent 轨迹，用来**评测 LLM 评判员本身** | 评判员的判定和专家标注是否一致；结论是没有哪个 LLM 评判员全面胜出，基于规则的判定会低估成功率 | https://arxiv.org/abs/2504.08942 ⚠️ |

### C. LLM 驱动的 GUI / 移动端 / Web 测试 Agent
| 论文 | 年份 | 怎么建模状态 | 怎么探索 | 怎么判 bug | 链接 |
|---|---|---|---|---|---|
| GPTDroid: Make LLM a Testing Expert | ICSE 2024 | 把页面压缩成文本描述，再加上“**功能感知记忆**”（覆盖了哪些功能、每个功能访问了几次） | 当成问答：LLM 给出下一步操作，再翻译成实际动作 | 主要是崩溃；在 93 个 App 上活动覆盖率 75%（比最佳基线高 32%），发现 53 个新 bug，35 个已被确认或修复 | https://arxiv.org/abs/2310.15780 |
| DroidAgent (Yoon, Feldt, Yoo) | ICST 2024 | 长期记忆：已完成的任务、各页面的知识 | **Planner 先提出“真实用户会做的任务”**，Actor 执行，Observer/Reflector 复盘 | 主要看功能/活动覆盖，并产出可执行脚本 | https://arxiv.org/abs/2311.08649 |
| AutoDroid | MobiCom 2024 | **离线探索 App，生成 UI 转移图和功能描述（App 记忆）**，在线执行时检索使用 | 结合记忆做任务自动化 | 不是测试工具，但“先离线建模 App 知识库”的做法很值得借鉴 | https://arxiv.org/abs/2308.15272 |
| Guardian (Ran 等) | ISSTA 2024 | 运行时把**动作空间限制**在合法范围内 | 新信息让原计划失效时**重新规划**，把规划工作从 LLM 卸到运行时 | 按功能测试 | 作者主页 dezhi-ran.com ⚠️ |
| AUITestAgent（美团） | 2024 ⚠️ | 把自然语言测试需求拆成交互步骤 | 多个 agent 动态组织交互 | **从执行轨迹中多维度提取数据，再对照需求校验**（例如“第一个景点的评分前后一致吗”） | https://arxiv.org/abs/2407.09018 ⚠️ |
| VisionDroid (Liu 等) | 2024 | 把截图和 GUI 文本对齐，构造视觉提示 | 多模态 LLM 驱动的功能探索 | **有逻辑意识的非崩溃 bug 检测器**：跨页面检查数值或逻辑是否矛盾（例如总收入不等于各明细之和） | https://arxiv.org/abs/2407.03037 |
| LLMDroid | FSE 2025 ⚠️ | 平时用传统工具快速探索，LLM 只做页面摘要 | **覆盖增长停滞时才调用 LLM** 引导去没去过的功能 | 据报道覆盖提升约 26%，成本大幅下降 | 编号未核实 |
| AutoE2E | 2024 | 用 LLM 推断页面用途、抽取功能点，构建页面转移图 | BFS 加功能驱动 | 以功能覆盖为目标；和 E2EBench 一起发布 | https://arxiv.org/abs/2408.01894 |
| UXAgent | CHI EA 2025 ⚠️ | 自动生成大批用户画像，配合浏览器连接器 | 快速直觉加慢速反思两套推理 | 可用性问题，还能事后“采访” agent 问它为什么这么走 | https://arxiv.org/abs/2502.12561 ⚠️ |
| 视觉/交互问题检测（OwlEye、Nighthawk、Seenomaly、UI design smells） | 2020-2022 | 截图 | — | 显示问题、动画违反设计规范、视觉设计坏味道。可直接当作“交互是否合理”的检查规则库 | 例：Seenomaly ICSE 2020 ⚠️ |

### D. 游戏测试与 AI
| 论文 | 年份 | 方法 | 结论 | 链接 |
|---|---|---|---|---|
| Wuji | ASE 2019 | 进化算法 + 深度强化学习 + 多目标：同时奖励“推进游戏”和“探索状态空间” | 在商业游戏里找到开发者确认的新 bug | ASE 2019 ⚠️ |
| Augmenting Automated Game Testing with Deep RL (EA SEED) | IEEE CoG 2020 | 用强化学习和好奇心奖励最大化地图覆盖 | 能发现卡死点、穿模、出界捷径；**智能体学会一张图所需的训练时间可以当作难度指标** | https://arxiv.org/abs/2103.15819 |
| GlitchBench | CVPR 2024 | 用游戏中的异常画面测试多模态大模型 | **GPT-4V 等对游戏 glitch 的识别率很低**，不能单独充当视觉判定员 | https://arxiv.org/abs/2312.05291 |
| PhysGame / PhysVLM | 2024-25 | 880 段违反物理常识的游戏视频，并配套训练数据 | 视频大模型对物理常识违例很不敏感 | https://arxiv.org/abs/2412.01800 ⚠️ |
| VideoGameBunny | WACV 2025 ⚠️ | 在游戏图像指令数据上微调的小模型 | 领域微调后能超过更大的通用模型 | https://arxiv.org/abs/2407.15295 ⚠️ |
| Automatic Bug Detection in LLM-Powered Text-Based Games Using LLMs (Jin 等, Microsoft) | ACL 2024 Findings ⚠️ | 把玩家日志和**设计者意图结构**（场景、目标）对齐 | 能自动发现逻辑、一致性和设计层面的 bug | https://arxiv.org/abs/2406.04482 |
| Towards LLM-Based Automatic Playtest (Lap) | 2025 | 把三消游戏截图转成数值矩阵，交给推理模型决策 | 没有文本 API 的游戏，**先做状态的结构化翻译**是关键 | https://arxiv.org/abs/2507.09490 |
| TITAN: LLM Agents for Automated Video Game Testing | 2025 | 高维状态抽象、动作轨迹记忆、反思自纠，加上 LLM oracle | 据称已在 MMORPG 的 QA 流程中部署 | https://arxiv.org/abs/2509.22170 |
| LLMs and Games: A Survey and Roadmap (Gallotta 等) | IEEE ToG 2024 | 综述 LLM 在游戏中扮演的角色：玩家、设计助手、评估者 | 当作领域地图 | https://arxiv.org/abs/2402.18659 |
| Cardiverse | 2025 ⚠️ | LLM 生成卡牌游戏的代码和启发式 AI，再**大规模自我对弈**评估平衡 | “模拟对局 + 统计”比 LLM 直接点评平衡性更可靠 | https://arxiv.org/abs/2502.07128 ⚠️ |
| PCG Benchmark (Khalifa 等) | FDG 2025 ⚠️ | 生成内容的**质量、多样性、可控性**三类指标 | 提供可解性和可玩性的标准化度量 | https://arxiv.org/abs/2503.21474 ⚠️ |
| LMGame-Bench / GAMEBoT | 2025 ⚠️ | LLM 玩游戏的能力基准 | 视觉感知和长程规划是瓶颈 | 编号未核实 |
| 用画像驱动的自动试玩预测玩家体验（procedural personas, Holmgård 2018 起；近年用 LLM 扮演画像） | — | 不同画像（速通玩家、探索型、新手）跑同一关 | **LLM 有乐观偏差**，打分和人类问卷的一致性要专门校准 | 方向性结论，具体论文未逐一核实 |

### E. 需求/规格驱动与测试规划
- **ChatAFL**（见上）：从规格文档中抽取状态机和语法的代表作。
- **nl2postcond、SpecGen（ICSE 2025 ⚠️）**：从自然语言或代码生成形式化规格/后置条件。
- **AUITestAgent**：从自然语言需求到可执行步骤再到可校验断言，是一条完整链路。
- **“先选测试设计技术，再生成用例”（2025 末的工业研究 ⚠️，编号未核实）**：先让 LLM 根据需求选择边界值、等价类、状态迁移等技术，再按技术生成用例，比直接让它生成覆盖更全。
- 系统性综述（Frontiers / MDPI 2024-2025 ⚠️）的共识：LLM 能大幅压缩起草用例的成本，但会**捏造需求里没有的功能**，所以需要可追溯（每条用例都能对应到需求 ID）并由人复核。
- 文献里我**没检索到**“LLM 自动生成探索式测试 charter”的成熟论文，判断这一块基本是空白，也是我们的机会。

### F. 多 Agent 架构与 LLM-as-judge
- **规划/执行/验证分离**：DroidAgent（Planner/Actor/Observer/Reflector）、AUITestAgent、AgentCoder（测试设计者和代码作者分开）。VeriMAP（arXiv 2510.17109 ⚠️）**让 planner 给每个子任务写好验证函数**。PEAR 基准（⚠️）发现：**planner 弱比 executor 弱更伤整体效果**。
- **评判员的偏差**：MT-Bench/Chatbot Arena（Zheng 等 2023，https://arxiv.org/abs/2306.05685）系统记录了位置偏差、啰嗦偏差、偏爱自己输出这三类问题。Judging the Judges 位置偏差系统研究（https://arxiv.org/abs/2406.07791 ⚠️）。Wataoka 等指出偏爱自己与困惑度有关（https://arxiv.org/abs/2410.21819 ⚠️）。LLM-as-a-Judge 综述（Gu 等，https://arxiv.org/abs/2411.15594 ⚠️）。
- **GUI 轨迹评判**：AgentRewardBench、WebJudge（Online-Mind2Web ⚠️）。只看最终画面会漏掉中途失败或 agent “声称成功”的情况；需要抽取关键帧，而不是把整条轨迹塞进上下文。

---

## ② 可直接借鉴的技术点（按框架阶段）

### 1. 项目分析
- **离线建模 App 知识库**（AutoDroid）：先探索一遍，生成“页面转移图 + 每个页面/控件的功能描述”，写进 SKILL，供后续检索。对应到我们：先静态读代码（路由、场景、状态机、数据模型、配置表），再动态探索补全。
- **从规格抽状态机和语法**（ChatAFL）：从 README/PRD/GAME_DESIGN/代码中抽出**业务规则、状态机、数值公式、不变量**，作为机器可读的“规格层”写进 SKILL。
- **按复杂度切片**（HITS）：复杂函数或复杂玩法先拆成片段或子机制，再逐个分析，避免一次性理解失败。
- **识别业务意图**（AutoE2E）：推断每个页面/场景“是用来干什么的”，按**功能点清单**而不是文件清单组织测试范围。
- **风险驱动的变异点**（ACH）：先列出项目最关心的风险类别（存档丢失、付费、数值溢出、关卡不可解），再围绕这些风险设计测试。

### 2. 用例生成
- **先选技术，再写用例**：边界值、等价类、状态迁移、决策表、成对组合，强制每条用例标明用了哪种技术，以对抗只测 happy path。
- **画像驱动的任务生成**（DroidAgent、UXAgent、procedural personas）：新手、速通、破坏型、无障碍用户等不同画像各自生成任务。
- **以性质/不变量为 oracle 的用例**（PBT、nl2postcond、VisionDroid 的跨页逻辑一致性）：例如“金币永远不为负”“总额等于明细之和”“撤销后状态恢复”“同一种子结果可复现”。
- **变异引导补强**（MuTAP、ACH）：用存活的变异体去推动生成更强的断言。

### 3. 执行与探索
- **覆盖停滞时再调 LLM**（CodaMosa、LLMDroid、ChatAFL）：便宜的探索器（随机、BFS、搜索式、强化学习）负责主力，覆盖停滞时才请 LLM 引导，可以显著降本。
- **功能感知记忆**（GPTDroid）：记录哪些功能测过、各测了几次，引导去没覆盖的功能，并检测是否在原地打转。
- **约束动作空间、重新规划**（Guardian）：运行时过滤不合法动作；观察结果和计划冲突时触发重新规划。
- **状态抽象**（AutoE2E/WebEvo/TITAN）：去掉时间戳、动态 ID 之类易变字段，把等价页面合并成同一个状态节点，防止状态爆炸。
- **游戏**：好奇心奖励加“推进 vs 探索”多目标（Wuji、EA）；**优先用确定性求解器或搜索判可解性**，LLM 只负责高层策略和体验点评（Lap 的状态矩阵化做法）。

### 4. Oracle 判定（最关键）
oracle 按可信度从高到低分层：
1. **硬信号**：崩溃、异常、ANR、日志报错、编译失败。
2. **规格或不变量断言**：从项目分析阶段抽出来的规则。
3. **差分或回归**：和上一版本、黄金存档、录制回放比对。
4. **蜕变关系**：输入换一种等价形式，输出应保持一致。
5. **LLM/VLM 评判**：只放在最后一层，用于语义、视觉、体验类判断，并且必须给出证据（截图区域、日志行）。

几条配套原则：
- **不要让 LLM 从实现里“读出”期望值**（Konstantinou 的结论）：期望值应来自规格、文档或设计意图，生成断言时尽量不给它看被测函数的实现，或者分离“规格派生”和“实现派生”两路后交叉检查。
- **多维数据提取后再判定**（AUITestAgent）：先从轨迹里抽出结构化事实（数值、文本、状态），再判定，而不是让 VLM 直接看截图说对错。
- **视觉 glitch 不能只靠通用 VLM**（GlitchBench）：配合像素差分、规则检测（重叠、越界、截断）和领域规则。

### 5. 覆盖度度量
多维覆盖：代码行/分支 + **功能点/需求覆盖**（可追溯矩阵）+ **状态/转移覆盖**（UI 转移图、游戏状态机）+ 画像×场景组合覆盖 + **变异分数**（真正衡量抓 bug 的能力）。游戏另加：地图/关卡访问热力图、机制交互覆盖（卡牌两两组合等）、关卡可解率。

### 6. 自我改进
- **四道关过滤再入库**（TestGen-LLM）：能构建、多次稳定通过、不回归、带来新增覆盖，四项都满足才写进 SKILL 的回归集。
- **反思和经验沉淀**（DroidAgent 的 Reflector；Reflexion/ExpeL/Voyager 技能库 ⚠️）：每轮测试后把“有效路径、失败原因、新发现的业务规则”回写 SKILL，让 SKILL 跟着项目版本演进。
- **用测试反筛补丁**（SWT-bench）：SKILL 生成的测试还能用来验证 AI 改代码的结果。

---

## ③ 已知坑与对策
| 坑 | 证据 | 对策 |
|---|---|---|
| 幻觉断言、把 bug 固化成期望 | Konstantinou 2024；TestGenEval 指出断言错误是主要失败来源 | 期望值来自规格；跑变异测试验证断言是否敏感；对关键断言做“规格派生 vs 实现派生”交叉检查 |
| Flaky | TestGen-LLM 的稳定性关；2025 实证研究（⚠️）发现无序集合是主因（超过 60%），且 LLM 会照着上下文里已有的 flaky 测试学坏 | 每条测试跑 N 次再入库；固定随机种子、时间、网络；示例里剔除 flaky 测试 |
| 只测 happy path | 多项实证研究；TestEval 的定向覆盖表现差 | 强制选测试设计技术、配额化（每个功能至少 X 条负面/边界用例）、破坏型画像 |
| 覆盖率高但抓不到 bug | TestGenEval、CoverUp 之后的对比研究 | 主指标用变异分数或注入 bug 检出率 |
| 自己写代码又自己写测试，结果“互相一致但都错” | 2025 agent 工作流研究（⚠️） | 写代码的 agent 和写测试的 agent 隔离上下文；测试从规格出发 |
| GUI agent 原地打转、成本失控 | GPTDroid 记忆机制、LLMDroid | 功能感知记忆、状态去重、只在停滞时调 LLM、设置预算上限 |
| 不知道该在什么时候停 | GPTDroid/DroidAgent 讨论过 | 每个任务写明成功条件（LlamaTouch 的关键状态）和步数上限 |
| VLM 看不出 glitch/物理错误 | GlitchBench、PhysGame | 规则或像素检测加领域知识；VLM 只负责提出可疑点，交给人复核 |
| LLM 评“趣味/平衡”时过于乐观 | 画像试玩研究 | 平衡性用模拟对局统计（胜率、主导策略）；趣味性用人类小样本校准，算 Spearman 或 κ 一致性 |
| 评判员偏差（位置、啰嗦、偏爱自己） | MT-Bench、Wataoka、AgentRewardBench | 交换顺序评两次；评判模型和生成模型来自不同家族；要求引用证据；定期用人工标注集校准评判员的精确率和召回率 |
| 捏造需求里没有的功能 | 需求转测试综述 | 每条用例必须挂需求、代码或文档锚点（文件:行），没锚点的标为“推测”待人确认 |

---

## ④ 评测框架效果：基准与指标建议

**公开基准（看通用能力）**
- 代码层：**SWT-bench Lite/Verified**（issue 复现率、修复前后失败转通过）、**TestGenEval**（覆盖率加变异分数）、**TestEval**（定向分支/路径）。
- GUI 层：**Themis**（已知崩溃的触发率和触发时间），AndroidWorld 或 E2EBench（功能覆盖）。
- 评判员质量：**AgentRewardBench**，评我们的 judge 组件和专家标注的一致性。
- 游戏视觉：**GlitchBench / PhysGame**，评视觉 oracle 子模块。

**自建评测（最贴近我们的目标，推荐作为核心）**
1. **Bug 注入检出率**：在样例项目（可以从工作区现有的游戏和 App 里挑）中人工或用 LLM 注入分层缺陷：代码变异、业务规则违例、数值失衡、关卡不可解、UI 遮挡/截断、交互反直觉。用框架生成的 SKILL 交给**不同 LLM agent** 执行，统计检出率，按缺陷类别分开报告。
2. **需求/功能点召回率**：人工标一份黄金功能点和业务规则清单，算 SKILL 覆盖了多少（召回），以及有多少是捏造的（精确率）。
3. **测试质量**：变异分数、多次运行的稳定率（flaky 率）、负面/边界用例占比、断言强度（每条用例的有效断言数，以及是否全是写死的字面量）。
4. **Oracle 可靠性**：误报率（报了 bug 实际不是）和漏报率；LLM 判定和人工判定的一致性（Cohen's κ）。
5. **跨模型可迁移性**（我们的独特卖点）：同一份 SKILL 在 Claude/GPT/Gemini/开源模型上的检出率方差，方差越小越说明 SKILL 本身可靠。
6. **成本与效率**：每发现一个 bug 的 token/时间成本；SKILL 生成耗时；覆盖随时间增长的曲线（AUC）。
7. **持续演进**：项目版本迭代后，SKILL 自动更新后的回归检出率，以及过时用例的比例。
8. **游戏专项**：关卡可解性判定的准确率（以求解器为真值）；平衡性指标（模拟胜率分布、主导策略识别）和设计者标注的一致性；体验评分和人类小样本的 Spearman 相关。

**建议做的对比实验**：①不加载 SKILL 的裸 agent；②只加载通用测试提示词；③加载我们生成的项目专属 SKILL；④人工写的测试套件。四组在同一批注入缺陷上比较检出率和成本，作为框架的核心效果证据。

---
不确定项汇总：标 ⚠️ 的条目包括 HITS/ACH/VideoGameBunny/PhysGame/AgentRewardBench/UXAgent/Cardiverse/PCG Benchmark/VeriMAP/Wataoka/LLM-as-a-Judge 综述/nl2postcond 的编号，LLMDroid/CANDOR/LMGame-Bench 的出处，以及部分会议归属。2025 年的 flaky 实证研究和“先选测试设计技术”研究只在搜索摘要中见到，标题未确认。Guardian 没有核实到 arXiv 链接，只有作者主页。