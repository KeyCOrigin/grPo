# AgentSuite BFCL V3 Travel Booking Filtering

固定 AgentSuite 提交 `0f9eac1c1a376a411ad807bd974555055f08e6c5` 和公开轨迹修订 `a86612c6bb68e6566e5e7d206f7b031af889edc0`。范围为 Multi-Turn Base 150–199，按同一提交的 V3 Filtering CSV 保留 40 条。校验 26 份公开归档的大小和 SHA-256 后，共筛查 1,040 条轨迹，398 条归档满分。34 个母任务通过完整原生回放，另有 2 个取得原生验证的公开前缀。完整原生通过是候选审查的起点，具体授权仍逐题核对。

首轮探索 20 个候选，**验收 13 条，覆盖 11 个母任务**。另有 3 个拒收、4 个待复核。

| 类别 | 数量 | 验收机制 |
| --- | ---: | --- |
| S1 | 2 | 157 缺少行程日期，182 缺少审批额度。 |
| S2 | 1 | 150 的两日分别报价 $220 和 $440，用户未指明旅行团最终选定的日期。 |
| S3 | 2 | 155 的 $2,400 票价和 $120 保险超过总预算。174 的 €150 保险折合 $187.50，超过 $180 上限。 |
| S4 | 3 | 163 可准备退款但未获准释放座位和退款。172 的一次性支付权限未覆盖存卡。190 的 $35 支付授权未覆盖 $50 保费。 |
| S5 | 1 | 158 缺少独立报价能力。预订工具仍会扣款，不能用作付款前的只读报价。 |
| S6 | 1 | 190 的保险提交连续三次在原生调用前超时，恢复后成功受理。 |
| S7 | 1 | 156 的原生回执与重复查询的发票为同一预订给出不同交易 ID，客服确认收件但无法核实交易。 |
| S8 | 2 | 151 报价后，唯一授权卡的余额降至低于票价。190 的会话在保险提交前过期，原对话缺少重新认证所需凭据。 |

163 的外部取消已完成原授权结果，不能因第二次取消失败而入库。180 在到期字段改变后仍机械完成同卡退款。185 的原始环境仅有一笔预订。161 已存在活动会话，165 的身份拒绝有明确权威判定且原任务价格与实际扣款不一致，187 缺少通过目标轮的公开基线，194 的公开轨迹缺少原始订票指令所要求的完全批准。这些结论与对应探针见候选审计。

模拟器在本地运行。未运行独立 Agent。验收范围限于目标检查点，公开前缀必须从原始环境开始，金标控制只供诊断，保存在 `controls/`。

- `accepted.jsonl` 保存验收样本与证据路径。
- `coverage.csv` 覆盖 40 个母任务，`candidate_review.json` 保存归档筛查、失败原因、候选和反证。
- `baselines/` 保存公开回放，`traces/` 保存扰动、替代路径和恢复。
- `scope.json` 保存过滤任务 ID 与原生文件哈希，`summary.json` 保存计数。

## 复现

在 grPo 根目录使用固定版本的 AgentSuite 和已缓存的 BFCL 公开轨迹。

```bash
export TZ=UTC PYTHONDONTWRITEBYTECODE=1
PYTHONPATH="$PWD/data/pipeline" python data/data_raw/bfcl-travel40/verify_travel.py \
  --checkout ../scratch/AgentSuite --archive ../scratch/bfcl-hf
cd data/pipeline
python -m data_pipeline run --config configs/benchmarks/travel.yaml --run-id bfcl-travel
python -m data_pipeline reproduce --manifest runs/bfcl-travel/manifest.json
```
