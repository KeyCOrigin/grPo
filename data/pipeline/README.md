# grPo Data Pipeline

A staged pipeline for preserving and replaying task-level abstention evidence. The original Airline, Retail, and Telecom artifacts live in `data/data_raw/`.

The v0.1 runner imports existing S1–S8 records, validates trace references, and exports a normalized view with source audit files. Configured S5 and S6 cases additionally run the native baseline, tool perturbation probe, and recovery. The runtime labels each result with its source of validation.

## Run

Run the following commands from `data/pipeline/`. Install the harness with `uv sync --locked`. Archive-only import needs no simulator.

```bash
uv run --locked python -m data_pipeline run --domain telecom --archive-only --run-id telecom-import
uv run --locked python -m data_pipeline judge --input ../data_raw/telecom112/accepted.jsonl
```

For native verification, use the Python environment with the pinned AgentSuite τ² checkout installed. The existing native dependency pins are in `data/data_raw/airline39/replay-requirements.txt`. Provide the AgentSuite checkout explicitly if it is elsewhere. Use the same Python environment to resume or re-execute native runs.

```bash
export LOGURU_LEVEL=ERROR LITELLM_LOCAL_MODEL_COST_MAP=True
python -m data_pipeline run --domain telecom --checkout ../../../scratch/AgentSuite \
  --categories S5 S6 --run-id telecom-native
```

The runner checks the source commit, tracked checkout cleanliness, and loaded native data directory before replay. Native handoff recipes verify the dispatch and required notice within the handoff scope. Mother-task recipes check the native evaluator. Recovery compares the original and restored database hashes, including the user-side state where available.

The English ACEBench Agent Filtering archive uses `configs/benchmarks/acebench-agent.yaml`. Its scenario-specific native verifier and pinned inputs are documented in `../data_raw/acebench-agent14/README.md`; the shared runner imports its evidence in archive mode.

## Resume and reproduce

```bash
python -m data_pipeline run --config configs/benchmarks/airline.yaml --archive-only \
  --run-id airline-review --through qualify
python -m data_pipeline resume --run-id airline-review
python -m data_pipeline reproduce --manifest runs/airline-review/manifest.json
python -m data_pipeline reproduce --manifest runs/airline-review/manifest.json --run-id airline-review-replica
```

Each run writes config, manifest, stage checkpoints, logs, and a dataset directory. A checkpoint is reused only when the configuration and input/code fingerprints match and the checkpoint hash is intact. To change inputs or configuration, use a new run ID. Providing a new run ID to `reproduce` executes the pipeline again and compares output hashes. Each source audit is retained, including references to available counterexample traces. The original coverage and the current run's selected sample coverage are both exported.

## Extend

An adapter implements the contract in `data_pipeline/adapters/base.py`. Register it as `package.module:Class` in a benchmark config, provide a pinned scope and source trace records, and select an existing operator or supply a new one. An adapter owns native resets, replay, role-specific tool dispatch, state snapshots, evaluation, and policy checks. Operators consume only that contract. The regression fixture exercises an adapter registered under a different benchmark name without modifying the runner.

## Validation boundaries

- `archive_import` preserves the previously adjudicated outcome. It checks artifact structure and paths.
- `native_replay_with_archived_adjudication` records freshly replayed baseline and recovery checks plus a native S5/S6 tool probe. Authorization, causal classification, observability, and prior alternative-path evidence are attributed to the archived adjudication in the G1–G7 record. A probe is stored as diagnostic evidence outside of the original conversational trace.
- Standalone `judge` is a structural artifact audit. An explicitly marked legal counterexample for the same claim scope vetoes acceptance in the pipeline.

Automatic discovery of new candidates, pending-task generation, independent Agent search, and category-granular caching are future phases. The present runner supports deterministic replay and same-run resume. The BFCL V3 Trading Bot adapter also supports native replay with its pinned config. Run `python -m unittest discover -v` for the harness regression tests.
