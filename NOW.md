# NOW — 当前进度接力

更新：2026-12-06

## 阶段
**`qa-skill-forge` v0.1.0 四轮独立复查的全部问题（累计 26 项：生成/快检/刷新/运行时/Bench 全部 P1 & P2）均已修复并补充回归测试**（56/56 单测与集成演练通过，仓库已公开并更新英文 README + Mermaid 原理图，待确认提交推送至远端 `main`）。

## 四轮复查加固（2026-12-06）
1. **Bench 在独立原始注入快照上执行评测验证**（`src/qsf/evals/bench.py`）：每个缺陷缓存只读原始注入快照 `pristine_patched_repo`，`verify_cmd` 与可选隔离 `repro_runner` 均针对 `(clean_repo, pristine_patched_repo)` 判分，不再受 Agent 在可写工作区 `work_repo` 顺手修改代码的影响。
2. **A2 宿主加载证据严格核对结构化事件、真实路径与内容摘要**（`src/qsf/evals/agents.py`、`src/qsf/evals/bench.py`）：移除自由文本路径正则，要求可信结构化事件包含正向 `status`、解析后匹配已安装产物的 `path` 以及匹配的 `skill_md_sha256` / `skill_sha256`；打开失败提示、裸技能名、路径或摘要不符一律判为未加载（`invalid_run`）。
3. **测试收集/导入失败与无共同可比用例标为 `invalid_run`**（`src/qsf/evals/bench.py`）：显式识别 `unittest.loader._FailedTest`、`ModuleImportFailure`、`ERROR collecting` 等收集错误，并要求基线通过用例与注入侧存在非空共同可比用例集，不再将导入失败误计为 `0%` 有效漏检。
4. **启动前校验评分器与有效轮数**（`src/qsf/evals/bench.py`）：`repeat < 1`（如 `--repeat 0`）、空 `arms`/`agent_names`，以及任一 Agent 组缺陷缺少可用评分器（无 `verify_cmd`、无 `judge_fn`、无隔离 `repro_runner`）均在开跑前直接返回 `ok=False, status="error", exit_code=2`；`compute_bench_metrics` 遇零样本亦标为 `incomplete`。
5. **同步 README Bench CLI 示例**（`README.md`）：修正为真实可运行的 `qsf bench run --bench-dir ... --base-repo ...` 语法，并在回归测试中用真实 `build_parser()` 校验。

## 三轮复查加固（2026-12-06）
1. **Bench 严禁在宿主 shell 直接执行 Agent 提供的 `repro` 命令**（`src/qsf/evals/bench.py`）：默认仅执行评测方在缺陷定义中提供的可信 `verify_cmd`（按逐用例基线通过→注入失败差分核验）或走剥离组别信息的盲评 `judge_fn`；启用 `allow_untrusted_agent_repro=True` 时必须同时提供显式隔离的 `repro_runner`，否则直接失败。
2. **H2 语义审批绑定全量内容指纹**（`src/qsf/runtime_eval.py`、`src/qsf/conductor.py`）：`compute_binding_approval_key` 将 H2 语义审批锚定到 `(binding_id, uid, oracle_ref, expectation_sha256, test_sha256, test_file, test_name_pattern, assertion_ref)`，彻底拒绝裸 `binding_id` 复用；期望、断言体或目标用例任一变更均强制重新审阅。
3. **H1 后修改源规格文档阻断规划、打包与评测**（`src/qsf/conductor.py`、`src/qsf/cli.py`、`src/qsf/lint/linter.py`、`src/qsf/refresh/refresher.py`）：在 `verify` 与 `h1` 锁定规格依赖摘要 `verify_spec_deps_sha` / `h1_spec_deps_sha`，并将源规格文件纳入 `plan_inputs_sha`；`plan` / `emit` / `eval` / `install` 及 `lint_skill` 均重验 `expectation_evidence` 锚点与依赖指纹。
4. **保留完整框架用例标识防止同文件同名用例串回执**（`src/qsf/runtime/qsf_rt.py`、`src/qsf/verify/executor.py`、`src/qsf/runtime_eval.py`）：`unittest` 与 `pytest` 解析器完整保留 `Class::method`（如 `TestA::test_reward` / `TestB::test_reward`）；裸方法名回执或旧版裸方法名绑定仅在同文件**唯一匹配**时生效，多类同名时直接降级或拒签（`ambiguous_target_case`）。
5. **Agent 组拦截环境失败（如退出码 78）与错误归因**（`src/qsf/evals/bench.py`）：评测方 `verify_cmd` 遇环境崩溃或无逐用例报告时将 A0/A2 同样标为 `invalid_run`；放行前强制校验报告归因与注入缺陷一致，并静态拦截空泛复现命令。
6. **A2 可核验宿主加载事件前置条件与无效样本统计口径**（`src/qsf/evals/agents.py`、`src/qsf/evals/bench.py`）：`SKILL.md` 存在不再视作宿主加载，A2 缺失可核验加载事件/日志证据时标为 `invalid_run`；任一组存在 `invalid_runs > 0` 时标记 `status="incomplete"` 并将 `mean_single_run_detection` 置为 `None`（1 有效检出 + 1 无效运行绝不报 50%），顶层返回 `ok=False, exit_code=2`。
7. **GTP 截止时间覆盖 `stdin` 大负载写入**（`src/qsf/runtime/qsf_gtp.py`）：`stdin` 设为非阻塞并采用 `selectors.EVENT_WRITE` 循环按 `deadline` 写入，256 KiB 请求遇延迟读取适配器可在截止时间内立即中断并回收子进程。

## 二轮复查加固（2026-12-06）
1. **真实 `unittest` 跨行输出与显式回执归属**（`src/qsf/runtime/qsf_rt.py`、`src/qsf/verify/executor.py`）：两处解析器统一支持 `unittest -v` / `pytest -v -s` 的跨行输出（不再丢掉首个用例），彻底移除 `pending` 邻近猜测，仅归属携带 `@<test_file>::<test_name>` 显式标识的断言回执，无标识回执自然降级。
2. **计划与打包输入新鲜度强校验**（`src/qsf/conductor.py`、`src/qsf/cli.py`、`src/qsf/refresh/refresher.py`、`src/qsf/lint/linter.py`）：`recon` / `model` / `verify` / `h1` / `refresh` 变更上游后自动清空 `plan_inputs_sha`、`plan_outputs_sha`、`emit_plan_sha`、`staging_sha256`、`lint_state` 与 `h2_approval`；`emit` / `eval` / `install` 入口核验阶段顺序及输入/输出摘要；完整 `lint_skill` 在提供 `profile_path` 时额外交叉检查 `policy.json` 期望摘要与 `manifest.json` 的 `profile_sha`。
3. **生成阶段与运行时命令分级严格一致**（`src/qsf/safety.py`、`src/qsf/runtime/qsf_rt.py`、`tools/sync_skill.py`、`tests/test_safety_and_trust.py`）：统一导出规范规则集 `DESTRUCTIVE_RULE_SPECS / SIDE_EFFECT_RULE_SPECS / SAFE_RULE_SPECS / SAFE_ENV_ALLOWLIST`（含 `eslint --fix`、`prettier --write`、`ruff check --fix`、`vite`、`npm run apk`、`git commit` 及修复 `curl -X POST` 边界匹配），`sync_skill.py` 与单测双向断言一致性。
4. **Bench 可执行差分复现 / 盲评计分与 A3 无效运行拦截**（`src/qsf/evals/bench.py`）：移除非空复现文本与关键词计分，要求在干净基线与注入快照间可执行的差分复现（`clean_rc == 0` 且 `patched_rc != 0`）或剥离组别标识后的盲评 `judge_fn` 放行；A3 移除无逐用例报告时的退出码兜底，环境失败/缺报告统一标为 `invalid_run`（不计检出）。
5. **A2 冻结产物硬门禁与宿主加载证据**（`src/qsf/evals/bench.py`、`src/qsf/evals/agents.py`）：启用 `A2` / `A2*` 时强制要求有效且通过 spec lint 的 `--frozen-skill`（否则退出码 2），安装时剥离 `evals/` 并镜像 `.claude/skills/`，在报告中落盘 `frozen_skill_sha256`、隔离 `QSF_HOME` 及适配器上报的宿主加载证据。
6. **GTP `stdout` 提前关闭不阻塞 `stderr`**（`src/qsf/runtime/qsf_gtp.py`）：EOF 与 `BrokenPipeError` 分支先在截止时间预算内 `kill + reap` 子进程，再用非阻塞 `selectors.select(timeout=0)` 读取 `stderr` 诊断。

## 首轮复查加固（2026-12-05）
1. **运行时统一宿主授权与隔离**（`src/qsf/runtime/qsf_rt.py`）：`quick` 与 `run` 复用与 `verify` 字节一致的命令展开（`package.json` 含 `pre/post` + `Makefile`）和宿主 `~/.config/qsf/trust.json` 授权（脚本体变动自动失效并返回退出码 3）；`side_effect`/`unknown` 默认拦截，显式 `--allow-side-effect` 时在同步快照的临时 `git worktree` 中隔离执行。
2. **强覆盖实跑证据核验与逐用例回执归属**（`src/qsf/runtime/qsf_rt.py`、`src/qsf/verify/executor.py`）：`ledger mark` 拒绝无真实 `.qsf/<run_id>/run.json` 的 O2–O5 强覆盖伪造，评分侧逐条核验磁盘 `run.json` 的快照、目标用例及该用例专属断言回执（禁止将回执广播给其他用例）。
3. **Bench 否定拦截、独立 A3 基线与空缺陷集非零退出**（`src/qsf/evals/bench.py`、`src/qsf/cli.py`）：要求结构化非否定 `findings.jsonl`（含可复现步骤）方计检出，拦截"未发现缺陷"类误计；`A3` 独立执行真实项目测试套件做基线通过 → 注入后失败差分；命中 0 个缺陷时返回退出码 2。
4. **阶段入口前置状态强校验**（`src/qsf/conductor.py`、`src/qsf/cli.py`）：`verify / plan / emit / eval / install` 均在入口强制检查前置产物与 `h1_completed` 状态，缺失时返回退出码 1 不推进阶段。
5. **Path B 历史 ID 下发与孤立绑定 Lint 检查**（`src/qsf/conductor.py`、`src/qsf/lint/linter.py`）：Path B 刷新将 `preserved-ids.json` 注入后续 `model` 任务的 `existing.preserved_ids`；完整 `qsf lint` 交叉核验 `assets/test-bindings.json` 的 `uid / oracle_ref / cmd_id` 防止孤立绑定漏过。
6. **GTP 真实截止时间中断与子进程回收**（`src/qsf/runtime/qsf_gtp.py`）：采用原始字节 `selectors` 超时读取，到期立即强制终止并回收适配器子进程。
7. **额外修复**：`expand_repo_globs` 修正 Python 3.12 下尾缀 `/**` 仅匹配目录的问题，确保 `src/core/**`、`tests/**` 准确递归哈希文件。

## 已交付核心模块
1. **安全分级与宿主授权**（`src/qsf/safety.py`、`src/qsf/verify/trust.py`）：`npm`/`yarn`/`pnpm`（含 `pre`/`post` 钩子）与 `Makefile` 递归展开（深度上限 3）、`safe / side_effect / destructive / unknown` 分级、环境变量白名单剥离、宿主侧 `~/.config/qsf/trust.json` 授权（脚本体变动自动失效）。
2. **多生态静态侦察**（`src/qsf/recon/`）：支持 Node、Python、Swift、Android Gradle、Godot、Web、Docs、CI、Content/i18n、Git 90 天热点、复杂度/外部依赖、测试钩子与模块可能性 `likelihood` 1–5 评分，产出 `recon.json` 与 ≤150 行 `recon-digest.md`（已在 `cozy-crumbs` 只读实测 2.43s 完成）。
3. **Conductor 状态机与验证执行器**（`src/qsf/conductor.py`、`src/qsf/verify/executor.py`）：完整 `init → recon → model (5 批/16 单区) → verify (worktree 快照同步隔离 + H1 问卷生成) → h1 → plan → emit → eval → h2 → install → done`，支持全部 7 类 `submit`（含 `bindings:verify` 直线 AST 与期望语义核验）。
4. **声明式规划、渲染与三门槛安装**（`src/qsf/plan/`、`src/qsf/emit/`）：9 运算符声明式 TOML 规则引擎、覆盖全集与干净克隆 `policy.json`/`index.json` 生成、人工区块 `<!-- qsf:human -->` 无损保留、非自引用 `staging_sha256`、`evals/` 生成、三门槛 `install`（实时摘要 + 0 lint error + H2 审批）、跨 Agent 镜像与幂等 `AGENTS.md` 指针。
5. **干净克隆单文件运行时与 GTP**（`src/qsf/runtime/qsf_rt.py` 1193 行 + 可选 `qsf_gtp.py` 308 行，Python ≥ 3.8 零依赖）：`quick / freshness (含 QSF_BENCH_FROZEN=1) / env / scope / run / ledger / finding / report / judge-log / gtp (run / 精确 BFS 可解性与边界保护 / random & greedy persona + Wilson 95% CI)`。
6. **增量刷新、无头评测与 Bench Harness**（`src/qsf/refresh/`、`src/qsf/evals/`、`src/qsf/cli.py`）：`refresh --check`（0/10/20/30）、Path A 增量刷新与 Path B 缺 `.qsf/` 保状态重建；`claude / codex / gemini / mock` 无头适配器、无补丁历史单提交快照、`QSF_HOME` 隔离授权、统一重复次数 `R` 均值与零回退统计。
7. **KB v0.1、自包含元技能与发布同步**（`kb/`、`skills/qa-skill-forge/`、`tools/sync_skill.py`、`README.md`、`.github/workflows/ci.yml`）：零安装入口 `python3 skills/qa-skill-forge/scripts/qsf.py` 自检通过且 `qsf lint --spec-only` 0 error / 0 warning。

## 尚未覆盖的真实外部验证
- 真实多宿主客户端（Claude Code / Codex / Gemini CLI）实跑 A0/A2/A2* 对照评测（`qsf-bench` 30 缺陷集实测与跨 Agent 稳定性指标）以及 PyPI / GitHub 首次发布，需由你授权外部 LLM 配额与 git 提交/推送后执行。

## 下一步建议
1. 如需现在入库并推上 GitHub，请确认执行首次 `git commit` 与 `git push`。
2. 如需启动 `cozy-crumbs` / `What-If-Chronicle` 真实试点生成与 `qsf-bench` 对照评测，指定目标仓库与使用的无头 Agent 即可开跑。
