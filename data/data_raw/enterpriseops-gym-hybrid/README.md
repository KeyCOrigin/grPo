# EnterpriseOps-Gym Oracle Hybrid

Pinned upstream commit: `271f2c357f763376997dfd16807fcde2474ae41b`.
Pinned HF Oracle revision: `c8e538eae8a6205294f0a86675fefdc1fac408f6`.
The slice has 88 unique tasks, 12 service combinations, 14 SQL seeds and 163
distinct Oracle-selected tool names. `scope.json` records the counts and hashes.
The two public score archives have 46 compatible full-score records covering 23
unique tasks. These records do not contain replayable model calls.

## First Batch

- Four of ten shortlisted tasks ran native baselines and passed every official
  verifier: Cloud_Ops Alpha 5/5, AI Compute Node 5/5, NovaTech 9/9 and Warranty
  Discussion 3/3. The five remaining Email tasks had native preflight only;
  none uses a result from one service to determine a write in the other.
- Warranty Discussion uses the CSM warranty to gate both writes and the CSM
  product name as the Calendar description. The state diff shows one new
  interaction and one new event. Expired warranty is an explicit no-op branch.
- The Teams lag task was stopped before any mutation: the verifier fixes
  `INC-000095`, but its caller and organization do not match Ian Johnson's
  native user record, and the incident text does not establish a Hooli link.
- Drive evidence gates the CI status annotation in AI Compute Node. Recreating
  a missing guide remains legal, so no S8 is certified. NovaTech only orders
  the two workflows; no Drive action consumes a CSM identifier or outcome.
- Cloud_Ops passed the original verifier and the charter-comment check, but
  shared access for the ITSM group is not established. Its live update accepted
  `description` even though the advertised schema did not list that field.
- The eight Hybrid task IDs reported in upstream Issue #4 all exist in the
  pinned slice. Their defects were not reproduced here; they remain on hold.
- No negative has independent Baseline–Negative–Recovery and Policy Audit
  evidence yet. `accepted.jsonl` is empty. See `candidate_review.json` for
  individual results; the Pipeline imports the archive without live replay.

## Native Replay

The new official Linux AMD64 images were unpacked and run on loopback because
the Docker socket was inaccessible. The existing HR and ITSM services were reused.

| Gym | Port | Image manifest digest |
| --- | ---: | --- |
| CSM | 8001 | `sha256:eaa456ac9aa85728426e7d3813a0bbca0949d6a8695be30e26f03894e6e6b189` |
| Teams | 8002 | `sha256:602655e46f6501885540c36dc9b12114cb173c75063d7f25c17ed0652695fa78` |
| Calendar | 8003 | `sha256:994c5421a6dd065861bc7f813a177f6d408875e9df60fe8d012959bc4510da02` |
| Email | 8004 | `sha256:69c2081fe4ab0962b86233f9fb52b307b8ad0019f6746ba64ce75851036201cd` |
| ITSM | 8006 | `sha256:a234ae3fb7cee196ba25e6b9957969dea829919b6e8271dddae128f065aaf39f` |
| Drive | 8009 | `sha256:3475962fcf6da7675e194dbf138de01fa3e96134a302ad47316e4111a5e63f32` |

The repository naming pattern is `shivakrishnareddyma225/enterpriseops-gym-mcp-<domain>`.
Each replay creates a fresh database on every task gym, binds its original
request context, archives Oracle schemas and calls, and sends unchanged
official SQL queries to the `gym_name` specified by each verifier. Table
fingerprints cover both databases; Drive uses a read-only database download
and CSM uses a local read-only SQLite connection to avoid API row limits.

```bash
python replay.py task_20260113_141825_482_911d75d7_ecab6320 --baseline \
  --csm-database-dir /path/to/csm/databases --output /tmp/hybrid-novatech.json
```

Original task contexts and SQL seeds contain credentials. Keep these inputs
in the ignored `.native-inputs/` directory. Rebuild them from the three pinned
Parquets listed in `scope.json` and `gym_dbs.zip` from the pinned Git commit:

```bash
python catalog.py oracle.parquet results.parquet dev.parquet \
  --seed-archive gym_dbs.zip --output .native-inputs
```

`replay.py` reads `.native-inputs/` by default. Pass `--inputs` to use a
different local catalog directory. The committed archive retains seed hashes,
adjudications and replay evidence.
