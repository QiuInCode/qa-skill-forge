# 游戏可解性与多 Persona 模拟（Gameplay Sim）

- **适用条件**：带规则引擎与数值/进度系统的游戏项目（`game_model`）。
- **步骤**：
  1. 优先复用项目已有无头模拟器与设计阈值配置（如 `sim-thresholds.json`），将配置映射为 `config` 意图证据。
  2. 无已有模拟器时通过 GTP 协议跑确定性 BFS 可解性（带 `outcome` 与 `state_key`）和 random/greedy persona 模拟。
  3. 比例指标使用 Wilson 95% 置信区间判定；"好不好玩/手感"一律标为 `[H]` 留给人工。
- **常见错误**：直接让 LLM 主观评价"平衡性很好"；非确定性或触及搜索上限时误报 `unsolvable`。
