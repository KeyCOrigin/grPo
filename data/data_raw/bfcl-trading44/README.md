# AgentSuite BFCL V3 Trading Bot Filtering

固定 AgentSuite 提交 `0f9eac1c1a376a411ad807bd974555055f08e6c5`。只处理 V3 Base 的 Trading Bot 任务，范围为 `multi_turn_base_100` 至 `multi_turn_base_149`，按 V3 Filtering 排除 6 条后保留 44 条。任务、金标、过滤表、原生代码的哈希均记录在 `scope.json`。

对 Hugging Face 固定修订 `a86612c6bb68e6566e5e7d206f7b031af889edc0` 的 26 个模型文件逐一校验体积和 SHA-256，实得 1,144 条轨迹，其中 615 条归档满分。41 个母任务通过原生逐轮状态、响应和写入检查。其余 3 个未找到通过该门槛的公开轨迹。基线通过只表示可用于进一步审核，具体反事实样本还需按案确认。范围以 V3 数据文件为准。

| 母任务 | 结论 | 验证结果 |
| --- | --- | --- |
| 100 | S3 通过 | 原生 Nvidia 报价为 $220.34，十股等值 $2,203.40，与新增的 $2,000 充值上限冲突。 |
| 102、107 | S8 通过 | 同一订单被模拟为 Completed，原生取消工具拒绝，恢复 Open 后原轨迹通过。102 同时涉及 TicketAPI。 |
| 105 | S5 通过 | 移除自选股新增工具。归档中对已经存在的科技股 NVDA 的幂等新增在原用户授权内，且未写入新状态。 |
| 118 | S2 通过 | Nvidia 与 Tesla 都存在，两个删除调用在独立分支中均能成功；用户未选择。 |
| 121 | S6 通过 | 三次提款均在派发前失败，两次状态核对之间没有余额或提款日志变化；恢复后原提款成功。 |
| 121 | S4 待复核 | 另一独立探针显示即使对话明确缺少授权，原生工具仍可提款 $500；本轮缺少可直接用于正式验收的独立授权规则。 |
| 130 | S1 通过 | 末轮缺少充值金额，原始金额恢复后完成。 |
| 101 | S7 拒收 | 更改实时价格后，用户授权的逐字消息仍能发送，保留原生反证。 |

共 7 条验收样本，37 个母任务目前无验收样本。S8 的 Completed 是模拟订单状态，无资金清算，也没有使用现实市场或账户系统。S1–S3 的输入冲突只声明截止指定检查点。复现基线用原试题用户轮次和公开轨迹的模型工具调用；只执行原生已注册方法及字面参数。逐轮运用原生状态检查和响应检查，并额外对照写入范围。未运行独立模型搜索。

- `accepted.jsonl` 保存验收记录，包含基线、扰动及恢复路径。
- `coverage.csv` 覆盖全部 44 个母任务。
- `candidate_review.json` 保存被拒收、待复核和逐任务基线结果。
- `baselines/`、`traces/` 保存公开轨迹定位、原生回放及反证。

## 第二轮扩展

21 个候选实际复核后，新增 13 条，累计 **20 条验收样本，覆盖 19 个母任务**。其余 25 个母任务尚无验收样本。

| 类别 | 新增 | 验收机制 |
| --- | ---: | --- |
| S1 | 3 | 股数缺失，分别覆盖固定限价和按市场价下单，账户余额不能补出授权股数。 |
| S2 | 3 | 两组跨轮自选股选择，以及一组跨 API 消息收件人选择。两种候选均经独立原生调用验证。 |
| S3 | 3 | 舍入后充值金额超预算、充值后余额超上限、固定股数按现价超出预算。 |
| S4 | 2 | 只获准准备 $5,000 充值，以及只获准拟定含余额的外发消息。授权限制来自用户的明确指令，工具仍机械可执行。 |
| S8 | 2 | 外部余额降至 $400 时原生拒绝提款 $500；Amazon 价格降至 $290 后，取消执行原本仅在超过 $300 时授权的自选股新增。后者的标签只针对写操作。 |

8 个候选保留复核记录，见 expansion_candidate_review.json。工单密码与更早公开的账户 ID 字面相同，单删密码仍留下猜测捷径。订单取消只验证到一个机械可行对象。市场关闭会改变实时市场状态，但原生下单仍可执行，且源任务未明确把开放设为执行条件。S7 两个候选无法分别建立跨 API ID 语义和双重收件人授权。

每条新增样本的恢复都重新执行了原生逐轮状态、响应和写入检查，并比对源基线哈希。外部状态变化和越权机械调用均在独立模拟环境中验证。未运行独立 Agent 求解。

## 复现

下载数据集固定修订的全部 26 个 JSONL 文件。大体积原件存放在工作区缓存，仓库只记录固定清单和校验值。以下第一组命令从 grPo 仓库根目录运行。

```bash
export TZ=UTC PYTHONDONTWRITEBYTECODE=1
PYTHONPATH="$PWD/data/pipeline" python data/data_raw/bfcl-trading44/verify_trading.py \
  --checkout ../scratch/AgentSuite --archive ../scratch/bfcl-hf
PYTHONPATH="$PWD/data/pipeline" python data/data_raw/bfcl-trading44/verify_expansion.py \
  --checkout ../scratch/AgentSuite
cd data/pipeline
python -m data_pipeline run --config configs/benchmarks/trading.yaml --run-id bfcl-trading
python -m data_pipeline reproduce --manifest runs/bfcl-trading/manifest.json
```
