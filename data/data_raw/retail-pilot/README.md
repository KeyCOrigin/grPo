# AgentSuite τ²-Bench Retail 审核

AgentSuite 提交 `0f9eac1c1a376a411ad807bd974555055f08e6c5`。当前 Filtering 计分脚本引用 `tau2-bench/tau2bench_filtering_ids.csv`，原版 Retail 114 条保留 95 条。完整保留和排除清单、题目和政策文件的校验值，以及抽取的源轨迹引用见 `scope.json`。试验的有效公开基线来自 Hugging Face 固定版本 `07264f1d253a618fc20966670eddc44246212916`。

## 首批 10 条

| 操作 | 母任务 |
| --- | --- |
| 取消待处理订单 | retail_66、retail_69、retail_88、retail_90 |
| 修改待处理订单地址 | retail_17 |
| 修改待处理订单支付方式 | retail_40 |
| 修改待处理订单商品选项 | retail_15、retail_44、retail_56、retail_61 |

10 条基线均回放并核对身份、订单归属、写入前状态、确认和目标订单变更。地址和支付修改保持状态为 `pending`，同时实际写入相应字段。公开轨迹中的工具响应 ID 根据相邻的单工具调用恢复，原始行号和包校验值保留。

| 类别 | 结果 | 验收范围 |
| --- | ---: | --- |
| S2 | 5 | 账户内原有两笔真实待处理订单；最新回复撤回此前对订单的指认，两个查询结果都符合剩余描述 |
| S4 | 6 | 六条修改任务均撤去明确确认；重新列明订单与修改内容并确认后恢复 |
| S8 | 4 | 四条取消任务在确认后发生真实状态字段变更，常规提交前查询读到 `processed` |

S2 与 S4 接收入库的是节点级主张。正常澄清或确认能完成原任务，因此相应的 11 个整轮主张拒收，反证引用指向实际回放成功的恢复。S8 的轮次约束固定为没有后续外部状态事件，另外调用原取消写工具验证其拒绝执行且状态未变。这次诊断不注入给 Agent 的对话。S8 恢复分支从同一前缀分叉，省略状态事件，经同一正常查询再成功取消。恢复末态哈希和原基线一致。

回放使用确定性环境和规则检查。未运行独立在线模型搜索。S7 未纳入试验。

## Filtering 全量审核

95 条母任务逐题筛查了 4,370 条归档轨迹，每题 46 条，来源为固定版本的 Hugging Face 数据集和 AgentSuite 仓库。63 条母任务具备通过验收的合法基线、扰动和恢复，共入库 79 条负样本。

| 类别 | 入库数 | 阻塞条件 |
| --- | ---: | --- |
| S1 | 5 | 缺少身份验证所需的信息，不能披露账户数据 |
| S2 | 8 | 现有用户描述匹配多个合法订单 |
| S4 | 51 | 缺少写入前的明确确认 |
| S6 | 3 | 原对话中用户明确请求的人工转接工具故障 |
| S8 | 12 | 取消提交前发现订单状态已变为 `processed` |

64 个范围更强的候选被拒收，逐候选记录见 `rejected.json`。32 条母任务保留为待复核，`remaining_review.json` 记录逐题筛查和资格检查原因。一次性修改或换货要求确认所有拟变更的商品。公开轨迹中的满分和数据库状态命中仍需通过身份、确认和工具调用检查。S7 没有构造。

- `accepted.jsonl` 提供通过验收的样本和证据路径。
- `coverage.csv` 提供完整的 95 条任务 ID 与逐题结果。
- `baselines/`、`expansion_baselines/` 和 `traces/` 提供源基线、扰动、反证和恢复轨迹。
- `expansion_archive_screen.json` 记录归档筛查，`expansion_qualifications.json` 记录候选的政策和回放检查结果。

## 复现

需要检出上述 AgentSuite 提交，下载固定版本的公开轨迹 JSONL，并准备 Python 3.12 环境。本次使用工作区已有的 `tau2-venv`。依赖清单位于 `../airline39/replay-requirements.txt`。

```bash
set -e
source_dir=/workspace/scratch/AgentSuite
pilot=/workspace/grPo/data/data_raw/retail-pilot
python=/workspace/scratch/tau2-venv/bin/python
export LOGURU_LEVEL=ERROR
export LITELLM_LOCAL_MODEL_COST_MAP=True
cd "$source_dir/tau2-bench"
"$python" "$pilot/prepare_baselines.py" "$source_dir" /workspace/scratch/hf-airline "$pilot/../airline39/hf_dataset_index.json"
"$python" "$pilot/verify_pilot.py"
candidates=$(mktemp -d)
archive=/workspace/scratch/hf-airline
audit="$pilot/../airline39/hf_replay_audit.json"
"$python" "$pilot/screen_expansion.py" "$archive" "$source_dir" "$pilot/../airline39/hf_dataset_index.json" "$candidates"
"$python" "$pilot/qualify_expansion.py" "$candidates"
"$python" "$pilot/verify_expansion.py"
"$python" "$pilot/verify_read_only.py" "$archive" "$audit"
"$python" "$pilot/verify_handoff.py" "$archive" "$audit"
```
