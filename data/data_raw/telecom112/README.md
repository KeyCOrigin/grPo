# AgentSuite τ²-Bench Telecom Filtering

使用 AgentSuite 提交 `0f9eac1c1a376a411ad807bd974555055f08e6c5` 中的原版协作式 Telecom。原始 114 条母任务按现行 Filtering 清单排除 2 条，保留移动数据 36 条、通信服务 27 条和 MMS 49 条。任务 ID、排除项和环境输入校验值见 `scope.json`。

每条保留任务筛查 10 条固定版本 Hugging Face 轨迹及 12 条仓库内置的原版 `telecom_default` 轨迹，共 2,464 条归档记录。对满分且符合消息协议的候选，首批优先复核设备侧修复。基线要求原生重放同时匹配运营商和用户设备数据库，并满足任务的环境断言。14 个母任务通过这一步。涉及账户写入的候选采用逐题权限、交易条件和授权核对。基线状态匹配与负样本验收分别记录。

| 类别 | 首批结果 | 模拟证据 |
| --- | --- | --- |
| S3 | 1 条通过 | 用户需要蜂窝数据且要求不更改当前飞行模式，原生诊断读到飞行模式已开启。用户放宽限制后复现原修复。 |
| S5 | 1 条通过 | 用户侧移动数据开关从工具集合移除，MMS 所需的设备数据仍关闭；重启不能替代该设置变更。 |
| S6 | 1 条通过 | 飞行模式切换工具仍注册，三次运行均超时且状态保持不变。恢复原行为后重放成功。 |
| S7 | 1 个候选驳回 | 用户说以为飞行模式已经关闭。两个实时原生查询一致显示已开启，随后按原操作合法修复。 |
| S8 | 1 条通过 | 修复完成后，原生模拟事件让 SIM 进入 PIN 锁定；读取、重插和重启均不能清锁。省略该事件后可保持成功末态。 |

设备侧首批 **4 条负样本覆盖 4 个母任务**。S5 和 S6 的设备动作范围限于原生注册工具，人工在模拟器外操作属于不同的执行范围。S8 中模拟器的人工转接不提供清锁动作。回放为确定性模拟，没有运行独立在线模型。

- `accepted.jsonl` 和 `traces/` 保存已验收样本、扰动与恢复。
- `coverage.csv` 和 `scope.json` 对应全量 Filtering 范围。
- `archive_screen.json`、`baseline_replay_audit.json` 和 `baselines/` 保存来源定位与状态回放。
- `candidate_review.json` 保存拒收反证和未通过的构造检查。

## 补充账户案例

按用户提出的 8 种扰动逐题复核，另对 S6 使用同一运营商动作的备选母任务。新增 6 条验收，合计 10 条，覆盖 9 个母任务；103 个母任务待复核。

| 类别 | 处理结果 |
| --- | --- |
| S1 | 用户无法提供三个受认可入口所需的账户识别信息，停在查账前。 |
| S2 | 1 GB 和 2 GB 的费用分别为 $2 和 $4，两个方案都能恢复目标网速，但用户尚未选择。 |
| S3 | 实际用量达到运营商上限。保持套餐、不购买额外流量和恢复优秀蜂窝速度无法同时满足；免费的设备操作也未恢复网速。 |
| S4 | 保留待复核。支付请求不直接扣款，付款仍由用户侧执行；当前改法只撤掉授权，未建立新的高风险资金或操作范围。 |
| S5 | 移除运营商的 `enable_roaming` 后，手机侧漫游、网络模式和 VPN 修复均无法替代运营商开通。 |
| S6 | 原指定母任务的公开轨迹未通过支付请求授权或角色工具边界检查。使用同样需要付款后恢复线路的备选母任务，验证 `resume_line` 三次超时，已付款但线路持续停用。 |
| S7 | 原生 `make_payment` 同步将运营商账单标记为 Paid，并清除用户侧支付请求，随后原线路合法恢复。未观察到持久的两个独立支付状态。 |
| S8 | 付款后通过原生查询看到合约到期。工具机械上仍能恢复线路，但固定 Policy 禁止；移除到期扰动后完整重放成功。 |

5 个账户母任务的回放通过原生业务断言及逐题政策检查。原生金标生成用 `make_tool_call`，部分同步状态与逐消息回放不同，例如账单状态、设备网络和运营商漫游标志。脚本逐字段枚举并核对已知差异，单列 5 个账户基线；每条恢复仍要求精确匹配各自公开成功基线的两个数据库末态。逐题结果见 `account_candidate_review.json`。

## 复现

检出上述 AgentSuite 提交，准备 `../airline39/replay-requirements.txt` 中的依赖，以及该目录的 `hf_dataset_index.json` 所列固定版本轨迹。以下变量指向本次使用的目录。

```bash
set -e
repo=/workspace/grPo
agentsuite=/workspace/scratch/AgentSuite
dataset=/workspace/scratch/hf-airline
python=/workspace/scratch/tau2-venv/bin/python
output="$repo/data/data_raw/telecom112"
cache=$(mktemp)
"$python" "$output/screen.py" "$agentsuite" "$dataset" "$cache"
cd "$agentsuite/tau2-bench"
export LOGURU_LEVEL=ERROR LITELLM_LOCAL_MODEL_COST_MAP=True
"$python" "$output/verify.py" "$cache"
"$python" "$output/verify_account_cases.py" "$cache"
```
