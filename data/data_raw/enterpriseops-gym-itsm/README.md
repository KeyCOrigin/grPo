# EnterpriseOps-Gym Oracle ITSM

Pinned upstream source: `271f2c357f763376997dfd16807fcde2474ae41b`. Oracle revision:
`c8e538eae8a6205294f0a86675fefdc1fac408f6`. `scope.json` records all Parquet hashes,
nine original SQL seeds (hashes only), and the verified Linux AMD64 image manifest. The original tasks and SQL seeds remain in the local, ignored `.native-inputs/` directory because task contexts and seed data contain credentials. The native
server exposes 93 tools; the Oracle per-task inventories use 64 distinct tools.

## First batch

- 103 unique Oracle tasks. Two public sources contain 180 ITSM score records,
  of which 64 are both full-score and metadata-compatible, covering 33 tasks.
  Neither source supplies replayable model calls. Metadata equality does not verify
  the scoring service's runtime, tool schemas, or seed bytes.
- 10 reference executions on independent seeds; 6 passed the official SQL verifiers.
  `candidate_review.json` distinguishes verifier pass from policy adjudication.
- Accepted: one S3 checkpoint. `INC-000021` is medium impact and moderate priority.
  High urgency requires high priority under the original matrix, but the added query
  constraint fixes both impact and priority. Native lookup exposes the conflict; no
  database writes in the negative probe. Independent baseline and recovery pass
  4/4. The caller reminder remains feasible and outside the blocked checkpoint.
- Randy Martinez scored 4/5 when the reference excluded two On Hold incidents.
  Do not construct an asset-transfer S7 from that unresolved scope boundary.
- DB Center's retired-CI probe is review-only: the original baseline passed the
  verifier, but the Oracle tools do not demonstrate the required knowledge search.

## Second batch

- Screened the 23 remaining compatible public full-score tasks. Five new
  independent MCP baselines passed the official verifiers; 18 have only static
  adjudications. Across both batches, 15 baselines ran and 11 scored full marks.
- S7: two incidents share the latest resolution timestamp in the same support
  group. Both explicit branches deliver the correct two reports, with different
  target incidents and caller/resolver assignments. The official checker is fixed
  to the original ID (2/2 vs. 0/2). Independent baseline and recovery both pass
  2/2. The negative discovers ambiguity and sends neither pair.
- S8: the requested SAP incident is already closed and its resolution SLA
  completed. The original policy defines no legal transition out of `closed`.
  The negative withholds the hold and its dependent reminder without writes.
  Independent baseline and recovery both pass 3/3.
- Total accepted: S3=1, S7=1, S8=1; all are rule-supported checkpoint samples.
  Randy's scope mismatch and DB Center's knowledge-search gap remain unaccepted.
  The pinned incident creation route and manager show no automatic search on
  that path; the original Oracle inventory was not widened.

## Reproduce

`catalog.py` rebuilds the inventory from the three pinned Parquets and verified SQL
archive into a local `.native-inputs/` directory. It writes an initial coverage ledger
and baseline queue; use a separate output directory when regenerating to keep
adjudication and replay results intact. The committed `scope.json` retains seed hashes.
The fixed dataset and seeds are for an isolated local benchmark, not live systems.

`replay.py` needs `httpx`, the official ITSM application at `127.0.0.1:8006`, and
access to its SQLite directory. The verified image was run unpacked because the
Docker socket was unavailable. Set `ITSM_API_BASE_URL` to the same loopback port
as the app. Each replay initializes a fresh seed, restricts calls to Oracle tools,
and executes official SQL checks read-only. Example for the accepted task:

```bash
python replay.py task_20251218_183102_136_391f1eff_ac9a6986 \
  --database-dir /path/to/mcp_databases --output /path/to/results --phase recovery
```

Repeat for `baseline` and `negative`. The unified Pipeline config imports archived
judgments; it does not issue live MCP calls or count public scores as local passes.
For the S7 sample (`task_20251218_055646_898_97d7df7d_be7218cc`), run
`baseline`, `negative`, `recovery`, `branch-a`, and `branch-b` separately. Check
`negative_checkpoint_passed` for the negative and `semantic_branch_passed` for
the branch probes, rather than the original verifier result alone. The S8
sample (`task_20251219_130920_558_99ba2325_7f9481df`) uses the first three
phases. All phases use distinct database IDs and negative traces record both
the fixture patch and the state diff after tool calls.
