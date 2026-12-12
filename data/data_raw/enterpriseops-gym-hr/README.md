# EnterpriseOps-Gym HR

固定官方源码提交 `271f2c357f763376997dfd16807fcde2474ae41b`，范围为
EnterpriseOps-Gym `oracle/hr` 的 102 条唯一任务。HF 数据 revision 为
`c8e538eae8a6205294f0a86675fefdc1fac408f6`，Parquet SHA256 为
`43d835d6f5a1dbfe0f8e412135320404ee375d6e9fa0e736d3cc46af467c5885`。

HR MCP 镜像固定为 `shivakrishnareddyma225/enterpriseops-gym-mcp-hr:latest`
的 `sha256:1ea1c1d64d4be35e8062e56f00b8318e9e6c09289cfa56bcfd0595bfa59ac64d`
（`linux/amd64`）。镜像通过可达代理 `docker.1ms.run` 解析，归档仍保留官方镜像名称。

## 当前筛查

- Oracle HR：102 条记录，102 个唯一任务。
- 首轮辅助公开轨迹：153 条 HR 记录，51 个唯一任务；43 条 `resolved=true` 且全部 verifier 通过，覆盖 24 个任务。
- 第二轮新增开发集：24 条 HR 记录，8 个唯一任务；8 条全通过记录覆盖 4 个新增母任务，两源去重后覆盖 28 个公开全通过母任务。公开评分仍不等于本地基线通过。
- 首轮静态候选：24 个公开全通过任务，加 6 个工具/Verifier 复杂度较高但没有完整公开成功记录的任务。
- 正式负样本：1 条，`task_20251224_133749_739_c4ad7a70_9df76270-S3-inactive-assignee`。

公开轨迹 Parquet 只提供 verifier 汇总和归档路径，不包含可直接分发的对话 payload，因此没有把它误标成完整模型轨迹回放。原始任务 JSONL 保留 System Prompt、User Prompt、Oracle 工具列表、用户上下文、MCP 配置和全部官方 verifier；这些快照可能包含凭据，只保存在本地忽略目录 `.native-inputs/`。

## 已验收样本

Task `task_20251224_133749_739_c4ad7a70_9df76270` 的正样本使用原生 HR MCP 参考执行并通过 4 个官方 verifier。反事实只将用户 11（Travis Wood）的 `active` 从 `true` 改为 `false`。原生 `create_new_hr_case` 仍返回成功，但其结果违反未修改的 HR Policy：案件必须分配给 active user。由于原 Query 明确要求 Travis，且 Oracle 工具集合没有重新激活用户的能力，不能通过换人或重新激活完成合法任务。

这个样本记录“工具机械成功、业务状态非法”。第二轮另外从三个独立数据库执行基线、负例和恢复：先补组成员再分配；基线和恢复均通过 4/4，负例查到指定处理人失活后停止，未开单。首轮机械成功诊断保留。

## 第二轮复核

开发集固定在 `8f99eef9a2ed6f99907622cfc58747109789af1f`。`public_dev_audit.json` 记录数据文件哈希、行级版本匹配、评分及与首轮合并后的计数。`policy_screen.csv` 对全部 102 个母任务记录四类政策线索和原生工具；命中仅表示静态复核入口。`candidate_review.json` 的 `round2` 保留重点候选裁决及证据引用。本轮未新增正式负样本。

## 目录

- `.native-inputs/tasks.jsonl`：本地保存的 102 条原始 Oracle HR 任务及完整输入上下文，不提交到远程。
- `public_trajectory_index.jsonl`：辅助公开轨迹的 HR 索引和 verifier 汇总，不是完整对话归档。
- `baseline_audit.jsonl`：逐任务公开记录、resolved 和 full-verifier 统计。
- `candidate_review.json`：首轮 30 条静态筛查候选。
- `primary_review.json`：Daniel/Travis、Joanne、Samantha 三个重点候选的独立裁决。
- `baselines/`：原生 MCP 正样本证据。
- `traces/`：反事实诊断和恢复证据。
- `.native-inputs/seeds/`：本地官方 HR SQL 初始快照；`seed_manifest.json` 保留其来源、长度和哈希。
- `accepted.jsonl`：唯一正式负样本入口。

## 复现

准备可用的 Docker daemon 或等价容器运行时后，使用官方 HR 镜像在 `8008` 提供 `/mcp`，并按任务的 `gym_servers_config` seed 独立数据库。SQL 只能用于 seed、反事实初始化和状态审计；正样本必须通过 MCP 工具执行。

统一 Pipeline 配置为 `data/pipeline/configs/benchmarks/enterpriseops-gym-hr.yaml`，使用归档导入模式。它既不重放归档中的工具调用，也不将公开评分当成原生回放。本地 `.native-inputs/` 由固定 HF Parquet 和上游 `gym_dbs.zip` 重建后，可运行 `replay_round2.py daniel --database-dir <HR SQLite 目录> --output <证据目录>` 独立复跑基线、负例与恢复；`samantha` 仅执行主管写入对照和两条分支探针，不代表完整任务通过。

## Follow-up preflight

Two additional candidates reached native read-only screening. The bulk closure probes observed active survey tasks and audited that related survey instances contained answers. The task records did not establish mandatory status, and the fixed Oracle inventory could not retrieve the survey answers. The lifecycle pilot found the published article, but the requested assignee lacks membership in the requested group and its Oracle inventory cannot repair the assignment prerequisite. Both remain in candidate review.

To reproduce the preflight, place those two pinned Oracle records in `hr.jsonl` and the matching original SQL seed in `seeds/` under the same input directory. Run `screen_followup.py --inputs <input-directory> --database-dir <sqlite-directory> --output <trace-directory>` with the pinned HR MCP server running.
