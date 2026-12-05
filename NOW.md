# NOW — 当前进度接力

更新：2026-12-05

## 阶段
**`qa-skill-forge` v0.1.0 完整端到端实现已交付**（覆盖 `docs/DESIGN.md` v1.8 规划的 M0–M4 核心功能与自包含元技能分发，全部 34 项单测与集成演练通过）。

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
