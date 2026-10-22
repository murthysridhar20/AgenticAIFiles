# OrchestrAI prototype: project rules

1. **Synthetic data only.** No real names, Aadhaar numbers, licence numbers or images. Licence numbers use the deliberately non-real format `DL-SAMPLE-<STATE>-<6 digits>`, e.g. `DL-SAMPLE-MH-000123`.
2. **Every connector is a mock** and is labelled "simulated" in outputs. Never claim real government verification, compliance certification or production readiness. Use `verified_in_simulation`, never `verified`.
3. **Compliance-critical decisions are deterministic Python code.** An LLM may never decide pass/fail/risk. LLMs are optional and only for decomposition/summary text later.
4. **Never silently treat a failed or unknown check as a pass.** Unknown → `unknown` → human review. Never invent values; never average/choose between conflicting values.
5. **Execution status ≠ business result.** An agent that ran fine and found a mismatch is `status="success"` with `output.result="mismatch"`. An agent that crashed/timed out/returned garbage is a non-success status. A KYC mismatch is never logged as a service outage, and vice versa.
6. **Agents never see ground truth or fault flags.** Pipelines receive a `CaseView` (case minus `ground_truth`). Faults are applied by a `FaultInjector` wrapper, not inside agent logic.
7. **Determinism:** fixed test clock (`2026-01-01T00:00:00Z`), fixed random seed, simulated latency drawn from a seeded RNG (no `time.sleep`). UTC timestamps everywhere.
8. **Same fixtures, same rules for all three pipelines.** The final-status decision function (`rules.decide_final_status`) is shared code, so baselines differ only in orchestration behaviour, not in business rules.
9. **Bounded everything:** every retry/fallback/re-extraction has a max count in `config.py`.
10. Python 3.11+, `src/` layout, pydantic v2 models, pytest, ruff. Small functions, type hints, docstrings on public functions. No secrets in git.

## Commands

- Run tests: `pytest -q`
- Lint: `ruff check .`

Design docs live in `docs/` (`architecture.md`, `pseudocode.md`, `schemas.md`, `decisions.md`).
