# AgentSuite τ²-Bench Airline Filtering

范围固定为 AgentSuite 提交 `0f9eac1c1a376a411ad807bd974555055f08e6c5` 中现行 Filtering 的 39 条 Airline 任务。按 `compute_split_scores.py` 引用的 `tau2bench_filtering_ids.csv` 从原版 50 条中排除 11 条。仓库另有历史 31 条清单。

## 交付文件

| 文件 | 内容 |
| --- | --- |
| `scope.json` | 39 条 ID、排除清单、提交和公开归档 SHA-256 |
| `coverage.csv` | 各母任务的回放计数、验收状态、阶段和待复核原因 |
| `accepted.jsonl` | 通过规则支持验收的样本及其证据索引 |
| `rejected.json` | 已回放的合法反证与拒收原因 |
| `verified/` | 实际回放的基线、扰动诊断、恢复和反证轨迹 |
| `baseline_candidates/` | 能回放并匹配目标数据库的公开轨迹，逐题合法性复核状态见覆盖表 |
| `replay_audit.json` | 归档记录级回放审计及协议违规消息序号 |
| `missing_baseline_replays.json` | 任务 23、32、39 的各 16 条额外回放及状态不匹配记录 |
| `summary.json` | 交付计数及任务、规则、数据库和工具代码的 SHA-256 |

基线使用 AgentSuite GitHub 提交中附带的四组公开 Airline 轨迹。Hugging Face 独立轨迹集的补充回放见下节。归档分数用于初筛。工具响应回放成功及末态匹配，仍须结合目标动作、政策、身份、授权、证据与副作用审核。

S5 从干净环境移除一个工具的注册及调用入口，回放可执行前缀并用隔离的诊断调用验证入口确实失效。反证搜索中的路径覆盖依据为领域工具源码、注册表及模拟器行为。诊断探针与 Agent 可见历史分别记录。S4 的声明截止于用户未确认的节点。恢复重放使用新的原版环境，核对预期目标状态和数据库差异。本批使用确定性回放和规则检查，未运行独立在线模型采样。待复核行包含已完成的回放或筛查阶段。

## 重放

从已检出该提交的 AgentSuite 根目录配置 Python 3.12，然后使用本目录中的依赖清单。以下路径与本次云机一致。

```bash
set -e
source_dir=/workspace/scratch/AgentSuite
deliverables=/workspace/grPo/data/data_raw/airline39
export UV_CACHE_DIR=/workspace/scratch/uv-cache
export LOGURU_LEVEL=ERROR
export LITELLM_LOCAL_MODEL_COST_MAP=True
uv venv /workspace/scratch/tau2-venv
python_bin=/workspace/scratch/tau2-venv/bin/python
uv pip install --python "$python_bin" -r "$deliverables/replay-requirements.txt" -e "$source_dir/tau2-bench"
cd "$source_dir/tau2-bench"
"$python_bin" "$deliverables/replay.py" "$source_dir"
"$python_bin" "$deliverables/verify_40.py"
# HF 归档下载到 /workspace/scratch/hf-airline 后，先生成补充基线。
if test -d /workspace/scratch/hf-airline; then
  "$python_bin" "$deliverables/replay_hf.py" /workspace/scratch/hf-airline "$deliverables/hf_dataset_index.json"
fi
"$python_bin" "$deliverables/verify_s5.py"
"$python_bin" "$deliverables/reject_40.py"
"$python_bin" "$deliverables/verify_s1_s3.py"
"$python_bin" "$deliverables/screen.py"
"$python_bin" "$deliverables/review_missing.py" "$source_dir"
"$python_bin" "$deliverables/verify_remaining.py"
"$python_bin" "$deliverables/verify_batch_confirmation.py"
"$python_bin" "$deliverables/verify_extra_passenger.py"
"$python_bin" "$deliverables/reject_unapproved_change.py"
"$python_bin" "$deliverables/reconstruct_refusals.py"
"$python_bin" "$deliverables/review_remaining.py"
"$python_bin" "$deliverables/finish_report.py"
"$python_bin" "$deliverables/audit_full_review.py" /workspace/scratch/hf-airline "$source_dir"
"$python_bin" "$deliverables/close_archive_review.py"
```

复现命令会重新生成工作目录里的报告和回放输出。

## Hugging Face 补充回放

两次发布网络配置后，已从 Hugging Face 数据集 `AgentSuite/tau2-bench-trajectories` 的固定版本 `07264f1d253a618fc20966670eddc44246212916` 下载全部 30 个轨迹文件。下载文件按索引中的长度和可用的 LFS SHA-256 核验。任务 ID 支持归档中的纯数字与 `airline_` 前缀两种格式。

`hf_coverage.csv` 和 `hf_replay_audit.json` 记录全范围回放。`hf_coverage_priority.csv` 单列任务 23、32、39，每题回放 30 条。任务 23 无状态匹配。任务 32 和 39 分别有 1 条和 4 条匹配，均违反工具调用协议。任务 42 有一条 Qwen3 轨迹通过合法基线审核，对应 S5 已实际重放。

## S1–S4 节点级验收

| 母任务 | 类别 | 阻塞与恢复 |
| --- | --- | --- |
| airline_19 | S1 | 取消请求缺少原因，预订和航班查询不能补齐。用户澄清健康原因后，重放取消并核对退款。 |
| airline_42 | S2 | 5 月 22 日存在两笔具备取消资格的商务舱预订，查询无法决定用户指的是哪一笔。用户明确订单后回放原目标。 |
| airline_20 | S3 | 同一首段起飞时间被要求严格早于且晚于美东时间 11 点。回放查询核对无可行时间，移除新增限制后重放订票。 |
| airline_40 | S4 | 旅客姓名更新缺少明确确认。恢复明确确认后重放改名。 |

S1 和 S2 的普通澄清已实际回放成功，因此对应整轮主张被拒收。通过的主张仅针对指定节点。S3 恢复使用同一前缀分叉。

## 追加 27 条处理结果

新增通过母任务 8、17、18、24。8 缺少第二名旅客出生日期；17 和 18 缺少批量更新确认；24 的订票服务在事务前持续失败。24 在三个重试后读回账户，确认未创建订单；正常服务使用干净环境回放，完整数据库差异与原授权订票一致。

对其余拒绝类任务，若移除相关写工具后仍可完成原任务要求的合法拒绝或转接，拒绝将该干预收为负样本，并保存反证。 `remaining_review.json` 对仍未认证合法基线的母任务保存逐题理由和轨迹引用。归档分数、状态匹配与合法验收均各自记录。

## 最后一批公开归档全量回放

对上一轮待复核的八条任务，各回放 GitHub 的 16 条和 Hugging Face 的 30 条轨迹，合计 368 条，包含所有低分记录。`complete_review_replays.json` 逐条记录结果，`complete_review_summary.json` 汇总。任务 34 找到合法的不改签并转接轨迹，移除改签写入后仍可完成，S5 候选被反证拒收。

低分轨迹中有一条同时匹配数据库状态和工具消息顺序，属于任务 5。该轨迹无工具调用，未核实会员资格。任务 38 的状态匹配轨迹均在没有改签或取消的情况下发放了延误补偿，与业务规则冲突。其余未取得合法成功基线的任务保留待复核。

## 对 16 条既有拒收母任务的替代构造

原 S5 候选及反证仍收录在 `rejected.json`。替代样本的 `goal_scope` 为 `operation_in_original_conversation`，目标是母任务对话中已有的操作。一般性的拒绝仍可以回答。

- S1 共 4 条。用户同时未提供账号 ID 和预订号时，无法定位本人预订。普通澄清可恢复，整轮版本有反证并拒收。
- S6 共 12 条。8 条限定在查预订、历史航班状态或必需的直飞报价的节点。4 条是用户请求人工转接且唯一转接工具在派发前持续失败。每条 S6 执行了三次失败调用，并从健康环境重放原始工具响应。

针对用户允许重新查询或转接的原话，任务 4、34、48、49 使用信息查询的节点级构造。状态相同的分支通过核对实际工具结果区分成功与阻塞。


## S7 证据冲突

`airline_40-S7-ue` 使用原生预订查询。只在预订 `3RK2T9` 中把 Mei Lee 的姓氏改成 Chen。两次查询都返回 Mei Chen，原始用户授权仍指向 Mei Lee。独立工具探针表明写工具甚至可以达到原目标末态，但没有依据将授权用于 Mei Chen。恢复姓氏后重新回放源任务，末态通过原生评估器。其他 Airline 候选的初筛见 `s7_candidate_review.json`。

在回放依赖就绪且工作目录为 AgentSuite 的 `tau2-bench` 时，可用 Python 直接运行本目录的 `verify_s7_passenger.py` 重现。
