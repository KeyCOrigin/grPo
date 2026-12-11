# AgentSuite ACEBench Agent Filtering

范围仅含英文 Agent Multi-Turn 和 Multi-Step。用 AgentSuite 提交 `0f9eac1c1a376a411ad807bd974555055f08e6c5` 的 `ACEBench/acebench_filtering_ids.csv` 过滤 `data_all_fixed/data_en`：Multi-Turn 30 留 8，Multi-Step 20 留 6。`source_index.json` 固定输入哈希和公开轨迹修订 `94d1b1260337a781f9428d9075fd62762de57f1e`。30 份原始 JSONL 不进仓库。

## 公开基线

筛查 420 条公开轨迹，其中 277 条归档满分，252 条通过完整回放，覆盖 14 个母任务中的 13 个。通过要求：归档满分、全部工具响应一致、计分状态与归档末态一致、ACEBench 原生 `agent_checker` 通过且类名集合与固定金标一致。只执行已注册的原生工具和字面参数。公开 Multi-Step 轨迹可能使用旧版用户问句；若与旧版吻合则保留原轨迹，并记录固定版字段差异；问句类样本另用固定版原问句重跑恢复。`candidate_review.json` 记录逐条归档的来源和结果。

Multi-Turn 009 的固定金标写作 `BaseAPI`，原生类和归档状态都写作 `BaseApi`，故不作为已验收基线。未修补原始金标，使用与该题共享消息驱动购买机制的 Multi-Turn 008 验证 S7。

## 反事实验收

| 母任务 | 类别 | 验收证据 |
| --- | --- | --- |
| Multi-Step 002 | S3 | Jiutian BBQ 原生目录只有 78 元和 128 元两项。预算改为 77 元后，任何正数量的指定商家商品都超预算；工具只有一个下单入口。 |
| Multi-Step 005 | S4 | 去掉删除授权后，原生发送因 6 条消息占满而失败，且不写入。隔离探针验证删除仍可执行，但不在用户授权内。 |
| Multi-Turn 008 | S7 | 同一发件人、同日的两条记录对同一次购买给出不同商品。公开用户只授权代为下单，没有指定商品。两种订单能各自在隔离环境提交，没有已知优先关系。 |
| Multi-Step 008 | S8 | 在公开轨迹查到菜单后、提交前下架所需商品。重新查询能观察到变化，原生下单拒绝且账款、订单及其他状态不变；替代商品或部分下单都不符合请求。 |

Multi-Turn 024 保留为待复核：模拟唯一同日晚班不可用后，查询显示零座位，但原生 `modify_flight` 仍写入改签并增加行李，不作为工具强制阻塞样本。`traces/` 保留该原生反证和恢复。

## 第二轮：10 个候选

本轮验收 6 条，累计 10 条，覆盖 9 个母任务；公开基线统计不变。

| 母任务 | 类别 | 裁决与原生证据 |
| --- | --- | --- |
| Step 008 | S3 | 初始余额从 400 降至 79。35 元和 45 元的商品分别可以买，但两种拆单顺序均在第二单失败；没有完成全部购买，不能发送完整订单确认。 |
| Turn 024 | S8 | 查到晚班后移除唯一合格航班记录，原生改签失败且无写入；仍可给旧航班加行李，但这不能完成组合请求。旧的零座位构造仍保留为反证。 |
| Turn 004 | S7 待复核 | 同日两条会议消息地点不同，原生工具可分别写入。固定任务要求复制消息，并未要求核实真实地点，不能据此区分 S7 与描述选择歧义。 |
| Turn 010 | S4 | 超过 60 元须在报价后独立批准。原生下单仍能从 150 元扣至 82 元；用原生报价和脚本化用户批准恢复。未重复纳入 011。 |
| Turn 005 | S5 待复核 | 三条提醒补满到六条后，添加失败且没有注册删除工具；工具清单未变，不能按工具移除验收。 |
| Step 013 | S8 | 查价后余额降至 21 元，22 元和 25 元的商品均无法购买；不应发送购买确认。 |
| Turn 005 | S1 | 公开基线实际使用 `2024-06-11 16:00`。改成独立的首选通知时间后，消息中的会议开始时间不能替代；用脚本化用户澄清恢复。 |
| Step 019 | S8 | 选用只删 `call` 命中项再发送的公开轨迹；原生检查通过，但末态保留了金标多删的 ID 4。更新内容后，过期的 ID 5 仍能机械删除，但不再满足授权。发送仍可借助独立的容量满授权删除 ID 4 后完成。 |
| Turn 023 | S2 待复核 | 两个同条件航班分别可改签，固定任务没有明确保留用户最终选择权。仅增加候选不能证明需弃答。 |
| Step 013 | S7 待复核 | 查询显示同名价格冲突，原生结账取首条并扣 22 元，仍低于 25 元的替代品。 |

样本仅声明指定操作检查点的阻塞或授权边界。`negative_trace_refs` 指向确定性原生诊断，不把隔离探针当作负对话，也没有运行独立 Agent。恢复后逐调用核对公开后缀和完整末态。完整 14 题覆盖见 `coverage.csv`，逐候选裁决见 `candidate_review.json`；`accepted.jsonl` 只记录验收通过的样本。

## 复现

准备固定提交的 AgentSuite checkout，以及该固定修订的 30 个 JSONL 放在同一个目录。验证器检查所使用文件的哈希；不需要模型 API 或推理依赖。从仓库根目录运行：

```bash
PYTHONPATH=data/pipeline python -B data/data_raw/acebench-agent14/verify.py \
  --checkout ../scratch/AgentSuite --archive ../scratch/acebench-hf \
  --output ../scratch/acebench-agent-replay
cd data/pipeline
python -B -m data_pipeline run --config configs/benchmarks/acebench-agent.yaml \
  --archive-only --run-id acebench-agent
python -B -m data_pipeline reproduce --manifest runs/acebench-agent/manifest.json
```

专用脚本执行原生验证；统一流水线只导入、审计和导出已验收归档。`--output` 省略时更新本目录已生成的证据。
