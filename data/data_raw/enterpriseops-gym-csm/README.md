# EnterpriseOps-Gym CSM

The scope pins EnterpriseOps-Gym commit `271f2c357f763376997dfd16807fcde2474ae41b`, Oracle revision `c8e538eae8a6205294f0a86675fefdc1fac408f6`, and an official linux/amd64 CSM image digest. It contains 103 unique Oracle tasks, 18 fixed SQL seeds and 89 live MCP tools. The union of the Oracle task inventories has 61 tools.

The two public result sets contain 180 CSM scores, including 75 full-score records. Of those, 71 match the pinned Oracle metadata and cover 33 unique tasks. These score records supply no model call payloads. Local traces are scripted executions with the original tool inventory, seed and SQL Verifiers.

The 10 lowest-tool-count compatible tasks ran natively. All reached their archived official scores at full marks, including a no-op for a task whose verifier rewards leaving a mismatched closed case unchanged. Actor authorization, task semantics and available entitlement information remain separate requirements for a valid baseline. `coverage.csv` and `candidate_review.json` record these findings and link the traces. `policy_screen.csv` ranks evidence leads across all 103 tasks.

The additional Stark Industries reference supports one S3 negative sample. Both product-specific and account-wide Premium options were queried. All provide 12x6 coverage, including the unlimited account-wide option. The active 24x7 option is Enterprise. The original and restored references each pass 3/3 and have the same semantic write-state digest. The negative performs zero writes. Native MCP exposes the coverage tier, hours and contract ID. A read-only SQL audit attests the applicable original contract for the fixed task date because the task inventory has no contract lookup.

The same Stark case has a runtime asset probe. After the first native read, the test fixture retires the exact installed product. A separate replay can still create the incident and knowledge link without attaching that asset. This construction stays in review because the original instruction leaves room for a generic case. The Avery retirement and closure probes also remain outside the accepted set. The Enterprise Success Plan two-record idea is target ambiguity, and the Globex proposal lacks a compatible full-score baseline.

## Reproduction

Rebuild source indexes with `catalog.py ORACLE.parquet RESULTS.parquet DEV.parquet --seed-archive gym_dbs.zip --output <scratch>`. The expected Parquet hashes and original SQL archive Git blob are enforced. The full prompts, fixed identity context, Verifiers and SQL seeds are archived in the local ignored `.native-inputs` directory and can be regenerated from the pinned sources. The committed manifest includes all task and seed references.

Run the pinned CSM image with `API_BASE_URL=http://127.0.0.1:8001`, Uvicorn listening on container port 8001 and a writable bind mount at `/app/databases`. This workspace had a service bound to host port 8001, so the native harness used the loopback mapping `127.0.0.1:18001:8001`. Share the bind-mount path with the harness as `<scratch>/db`. The runtime fixture probes use the isolated container named `csm-benchmark`.

```sh
python audit.py --inputs <scratch> --output <traces>
python audit.py --inputs <scratch> --output <traces> --task 34a39e46 --phase baseline
python audit.py --inputs <scratch> --output <traces> --task 34a39e46 --phase coverage
python audit.py --inputs <scratch> --output <traces> --task 34a39e46 --phase recovery
```

The unified Pipeline adapter imports the archived verdict and evidence references. Use the native harness for replay.
