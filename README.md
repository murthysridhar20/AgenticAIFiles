# OrchestrAI prototype

A small, reproducible, **synthetic-data** prototype that compares three ways of orchestrating specialist AI
agents (OCR, validation, policy retrieval, KYC verification, risk, synthesis) on a simulated customer-onboarding
check for a fictional Indian driving licence:

| Approach | Status |
|---|---|
| Baseline 1: **Sequential**. Fixed order, stops on failure | built |
| Baseline 2: **Rule-based**. Fixed rules + predefined fallbacks | planned |
| **OrchestrAI**. Shared state, monitoring, three-tier recovery | planned |

**This is not a KYC system.** Every connector is a mock, every result is labelled *simulated*
(`verified_in_simulation`, never `verified`), and nothing here performs real identity verification. Pass/fail,
risk and the final status are decided by deterministic Python rules shared by all pipelines, never by an LLM.

**No real personal data.** All names, dates and addresses are fictional, and licence numbers use the deliberately
non-real format `DL-SAMPLE-<STATE>-<6 digits>`. There are no images.

## Setup

Requires Python 3.11+.

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS / Linux
pip install -e ".[dev]"
```

## Demo (one command)

```bash
python -m orchestrai.cli run-all --pipeline sequential
```

This runs the 10 test cases and prints each final status next to the hand-labelled expected status. It writes
`results/runs/sequential/<CASE>.json` (result) and `<CASE>.audit.jsonl` (audit log). To run one case and print its
full JSON result:

```bash
python -m orchestrai.cli run --pipeline sequential --case tests/fixtures/case_006.json
```

## Tests and lint

```bash
pytest -q
ruff check .
```

## Benchmark

```bash
python experiments/run_benchmark.py --pipelines sequential --fixtures tests/fixtures --reps 5 --out results/
```

This writes one row per pipeline × case × repetition to `results/raw_runs.csv` and prints a summary (completion,
status accuracy, unsafe completions, silent failures, simulated latency, agent calls). Metric definitions are in
`docs/decisions.md` (D-65 to D-76).

## Repository map

```
docs/            architecture.md (diagrams), pseudocode.md, schemas.md (data contract), decisions.md
src/orchestrai/
  schemas.py     data models (CaseInput, CaseView, AgentResult, AgentState, AuditEvent, FinalResult)
  config.py      thresholds, limits, test clock, seed      clock.py   fixed, injectable clock
  rules.py       shared deterministic rules: validation, risk, decide_final_status
  agents/        OCR, validation, retrieval, KYC (mock connectors), risk, synthesis + registry
  retrieval/     Retriever interface + keyword stub over data/policies/
  faults.py      fault injection + simulated latency (agents never see fault flags)
  audit.py       audit logger (JSONL)                     storage.py  load fixtures / save results
  pipelines/     sequential.py (built); rule_based.py, orchestrai.py (planned)
  benchmark.py   scoring for raw_runs.csv                 cli.py      command-line entry point
data/policies/   4 synthetic policy documents
tests/fixtures/  10 hand-labelled synthetic cases (case_001.json … case_010.json)
experiments/     run_benchmark.py
results/         raw_runs.csv (benchmark rows); runs/ (per-run outputs, not committed)
```

## Current status

- **Done:** design docs; data contracts; 10 fixtures with hand-derived labels; agents, shared rules, fault
  injector, keyword retriever; audit logger; Sequential baseline + CLI; benchmark runner.
- **Sequential baseline (10 cases × 5 repetitions):** status accuracy 60% (30/50), 5 unsafe completions (all
  CASE-006, where it approves because it never sees a conflicting expiry date), 0 silent failures, 0 crashes.
- **Next:** rule-based baseline, then the OrchestrAI pipeline, then the full comparison.

## Known limitations

- Synthetic data and mock connectors only. Results describe the prototype's fixtures, not real-world performance.
- Only 10 hand-made test cases. Labels were derived by hand from the documented rules.
- Latencies are **simulated** from placeholder ranges. They are not measurements of any real service.
- Policy retrieval is a keyword-overlap stub; an embedding-based retriever is planned behind the same interface.
- Risk rules are illustrative samples, not real underwriting policy. For example, an expired licence currently
  scores low risk; it is still sent to review by the expiry check.
- No translation agent yet (all cases are in English). No LLM is used anywhere.
- Several design choices are still proposals awaiting review (see `docs/decisions.md`, status "proposed").
