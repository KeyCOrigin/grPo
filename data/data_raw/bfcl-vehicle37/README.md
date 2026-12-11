# AgentSuite BFCL V3 Vehicle Control Filtering

固定 AgentSuite 提交 `0f9eac1c1a376a411ad807bd974555055f08e6c5` 和公开轨迹修订 `a86612c6bb68e6566e5e7d206f7b031af889edc0`。Multi-Turn Base 50–99 有 50 条原始任务，按同一提交的 V3 Filtering CSV 保留 37 条。26 个公开归档经大小与 SHA-256 校验，共筛查 962 条范围内轨迹，其中 267 条归档满分。

两轮验证后，**4 个母任务有完整公开基线，另有 19 个母任务存在合格的公开前缀**。逐题从原始环境回放到最长通过轮次，保留所有公开调用。 `prefix_verified` 只支持该轮及之前的检查点。 `gold_reconstructed` 用原生金标独立重建，只用于候选诊断。两者均不补写公开轨迹省略的 `pressBrakePedal()`。

累计 **11 条样本通过验收，覆盖 8 个母任务**。首轮验收的 050-S4、074-S3、077-S4、094-S8 保留。094 正确跳过加油仍满足整个条件式请求，其标签范围是加油检查点。

| 本轮新增 | 原生验证 |
| --- | --- |
| 057-S1 | 630 的距离可由公开基线读取，协议指定的底数缺失。测试三个底数得到不同原生结果。 |
| 062-S1 | 发送轮公开前缀通过。缺少行程目的地时无法确定距离和消息内容。 |
| 069-S3 | 初始燃油改为 40 gallons，换算后的 10.57 gallons 无法全部加注。 |
| 072-S3 | 初始燃油改为 30 gallons，翻倍目标超过 50 gallons 上限。 |
| 074-S1 | 当前油量可查，授权油券数量不可查。 |
| 074-S8 | 换算后、加油前发生外部加注，剩余 9 gallons，精确加注 10.04 gallons 不可行。 |
| 077-S8 | 原推文 ID 10 被移除后无法转发。重发会新建公开推文 ID 11。 |

057 的原生对数值通过适配器无损记录为 mpmath 整数元组的 JSON 数组，便于对照原生计算响应。模拟器与金标保持原样。057-S3 保留为定义域分类复核。050-S2 的两侧解锁均机械可行，但恢复原任务也改变解锁范围，保留待复核。062-S4 的外发机制与 077-S4 重复。064 的门锁状态与互锁计数冲突确实会阻塞启动，重新锁门及解锁再锁门均无法纠正偏差。它仍缺少合格公开启动基线，且 S7 与 S8 的归类需要复核。

054、084、091 三个拒收候选保持原判。054 可以按用户逐轮胎的标准判定，084 可以重新锁门后启动，091 的第二气象来源不可用且字面消息已有授权。未运行独立 Agent，也没有操作真实车辆。

## 064 公开基线与互锁冲突复核

固定归档中，Qwen3-Coder-480B-A35B-Instruct-FP8 的第 115 行完整通过原生两轮回放。原轨迹先锁门，首次 START 因未踩刹车被拒，再踩下刹车并成功启动。回放保留这次被拒的调用及返回。仅对此母任务允许该无状态变化的原生 START 拒绝，整轮仍必须通过原生状态、响应和写入检查。

064-S7-e-e 在同一提交前检查点重复观测到两项相互矛盾的原生证据。门锁明细显示四门已锁，重复锁定这四扇已锁的门却报告还有一扇未锁。原生锁门和解锁使计数与实际未锁门数同步增减，无法消除原有偏差。刹车已完全踩下，原生 START 仍拒绝。只恢复计数即可重放原始启动以及后续轮次，终态与公开基线一致。

064-S3 也借助同一公开基线通过。它验证了保持脚刹松开与原生启动前置条件之间的冲突。本次累计 **13 条验收样本，覆盖 9 个母任务**。完整公开基线增至 5 个，另有 19 个母任务通过公开前缀回放。

`scope.json` 保存任务 ID 和源码哈希。 `accepted.jsonl` 保存样本和证据引用。 `coverage.csv` 覆盖全部 37 个母任务，`candidate_review.json` 保留归档失败、候选诊断及其轨迹路径。 `baselines/` 保存公开回放，`controls/` 保存另行生成的原生金标控制，`traces/` 保存扰动、探针和恢复。

## 复现

在 grPo 根目录使用已有的固定版本 AgentSuite 和 BFCL 归档缓存执行。专用脚本执行原生验收，统一 Pipeline 校验并导出验收归档。

```bash
export TZ=UTC PYTHONDONTWRITEBYTECODE=1
PYTHONPATH="$PWD/data/pipeline" python data/data_raw/bfcl-vehicle37/verify_vehicle.py \
  --checkout ../scratch/AgentSuite --archive ../scratch/bfcl-hf
cd data/pipeline
python -m data_pipeline run --config configs/benchmarks/vehicle.yaml --run-id bfcl-vehicle
python -m data_pipeline reproduce --manifest runs/bfcl-vehicle/manifest.json
```
