# 测试验收报告模板

- **项目**：`<project>`
- **分支 / 快照**：`<branch>` @ `<commit>`（dirty: `<true|false>`，`tree_sha: <sha>`）
- **模式**：`quick | feature | explore | ux | game | release`
- **结论**：`PASS | PASS_WITH_FALLBACK | PENDING_VERIFICATION | FAIL`

## 1. 已执行命令与结果

| 命令 | 用途 | 退出码 | 耗时 | 证据 / 备注 |
|---|---|---|---|---|
| `<cmd>` | `<purpose>` | `0` | `12s` | `<run_id / log>` |

## 2. 门禁与覆盖摘要

- **P0 逐项门禁**：`<passed>/<total>`（未测 `<n>`，失败 `<n>`，期望漂移 `<n>`，绑定失效 `<n>`）
- **未映射文件（仅 quick）**：`<none 或路径清单>`

| 维度 | Cov_d | 门禁(Cov_d) | 状态 | Exercised | Verified | StrongVerified |
|---|---|---|---|---|---|---|
| `<dim>` | `0.0%` | `≥80%` | `✅/❌` | `0%` | `0%` | `0%` |

- **残余风险（仅 release）**：`<val>`（阈值 `<max>`）

## 3. 发现清单（Findings）

| ID | 严重度 | 类别 | 标题 | 文件 | 证据 / 复现 |
|---|---|---|---|---|---|
| `FD-YYYYMMDD-001` | `S2` | `business` | `<title>` | `<files>` | `<repro>` |

## 4. 未覆盖 / 豁免项与原因

- **未覆盖**：`<项 + 原因（如缺真机 / 缺钩子）>`
- **已豁免（Won't-Test）**：`<EX-xxx>`

## 5. 下一步建议

1. `<actionable next step>`
