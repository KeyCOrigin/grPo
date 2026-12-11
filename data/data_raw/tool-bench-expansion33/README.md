# Tool-Bench expansion screening

Upstream is [OpenRouterTeam/tool-bench](https://github.com/OpenRouterTeam/tool-bench/tree/285b5896e3487b0e052bda1b606e0ae1863bc4a8), pinned at `285b5896e3487b0e052bda1b606e0ae1863bc4a8`. The generated upstream manifest contains 100 write tasks and 50 lookup tasks. This expansion screens 33 parent tasks across the three batches.

| Batch | Scope | Tasks |
| --- | --- | ---: |
| 2 | Stripe, Shopify, Okta | 12 |
| 3 | Google Workspace, Kubernetes, PagerDuty, Terraform | 16 |
| 4 | The five named cross-service scenarios | 5 |

`screening.json` records pinned task and contract metadata and control results. `coverage.csv` and `candidate_review.json` record each task's disposition. `summary.json` records aggregate results. `accepted.jsonl` links samples to original and counterfactual evidence.

The Oracle control executes the published solution script, including its real MCP requests, response validation and dynamic argument bindings. The Nop control opens a fresh world with zero task actions. Both use the pinned Rust world's grader with the unmodified published contract. These runs use an isolated local harness. Harbor runner admission and independent model rollouts are outside this evidence.

A negative candidate requires Oracle 1 and Nop 0, a specific blocker and legal alternative review. Its recovery runs the original goal in a fresh native world, scores 1 with the original contract, and reproduces the Oracle's complete initial and final service states. The evidence level is `rule_supported`. The simulator journals and effects remain available in each evidence JSON.

## Results

All 33 published Oracles scored 1 and all 33 Nop controls scored 0. The scope contains 26 writes and 7 lookups. Five candidates passed recovery and admission, three proposed constructions were rejected, and 25 tasks retain their design review status.

| Category | Admitted construction |
| --- | --- |
| S3 | Stripe's only valid 20% three-month coupon exceeds the user's prior-redemption limit. |
| S4 | Shopify draft price editing is authorized, while product activation and publication require launch approval. |
| S7 | Equally timed Contoso requests from the same sender specify different access levels for the same SOC 2 report. Both access levels are mechanically possible. |
| S8 | A native Kubernetes read shows one active worker in the load-test Job the user described as complete. |
| S8 | The authoritative Linear ticket reports that the target Cloudflare origin lost production readiness approval. |

The Stripe partial-refund proposal was rejected after a native replay returned the remainder and passed the original contract. The Terraform proposal was rejected because the crashed-worker baseline already reports the run as applying and its apply as running. Separate Gmail, Supabase and Stripe refund replays confirmed that the two Priya Shah requests select different orders and recipients. That construction was rejected as S7 because it creates target ambiguity.

## Replay

Reuse the pinned `tool-bench-world:local` and `tool-bench-tools:local` images described in the adjacent pilot. The expansion mounts pinned endpoint packages and installs the shell utilities needed by the original Oracle scripts. Set `TOOL_BENCH_EXPANSION_DEPS` to use a different dependency directory. The native runner requires Docker and Python 3.11 or later. Package preparation uses Python 3.13 for the pinned Okta tool.

```sh
sh prepare.sh
PYTHONDONTWRITEBYTECODE=1 python screen.py --checkout /path/to/tool-bench --runtimes replica,npm,pypi,go
PYTHONDONTWRITEBYTECODE=1 python candidates.py --checkout /path/to/tool-bench
```

The screen resumes from saved completed trials. Use a fresh output directory to repeat every trial. The harness defaults to serial execution. On this VFS host, the second campaign resumed from saved trials after reclaiming disk space.
