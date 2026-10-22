# Decisions

This file has three sections: a running decision log, open questions for the mentor, and the status of agreements
with the second intern. When a decision changes, update its row and add a dated note. Do not delete history.

Status values: **accepted** (project rule, in force) · **proposed** (our default, waiting for confirmation) ·
**open** (no decision yet) · **superseded** (replaced; see note).

---

## 1. Decision log

### 1a. Project rules

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-01 | Synthetic data only. Fictional names; licence numbers use `DL-SAMPLE-<STATE>-<6 digits>` | No real PII; the format can never be mistaken for a real licence | accepted |
| D-02 | Every connector is a mock, and outputs are labelled `(simulated)`. Use `verified_in_simulation`, never `verified` | The prototype must not claim real government verification, compliance certification or production readiness | accepted |
| D-03 | Compliance-critical decisions (pass/fail, risk, final status) are deterministic Python. LLMs are optional and limited to decomposition/summary text | Reproducibility and auditability; an LLM must never approve an applicant | accepted |
| D-04 | A failed or unknown check is never treated as a pass. `unknown` → human review. No inventing, averaging or choosing between conflicting values | Safety: silent passes are the worst failure mode for KYC | accepted |
| D-05 | Execution status (`ExecStatus`) is kept separate from the business result (`output`) | A KYC mismatch is a correct result, not an outage; mixing them corrupts the recovery logic and the metrics | accepted |
| D-06 | Pipelines receive a `CaseView` (no `ground_truth`). Faults are applied by a `FaultInjector` wrapper, not inside agents | Prevents label leakage; the same agent code is used by all pipelines | accepted |
| D-07 | Determinism: fixed test clock `2026-01-01T00:00:00Z`, seed `42`, simulated latency from a seeded RNG, no sleeping, UTC everywhere | Re-runs give identical results; tests do not depend on the date | accepted |
| D-08 | All pipelines use the same fixtures and the same `rules.decide_final_status` | Baselines then differ only in orchestration, which is what we want to measure | accepted |
| D-09 | Every retry, fallback and re-extraction has a maximum count in `config.py` | No infinite loops; recovery cost is bounded and measurable | accepted |
| D-10 | Python 3.11+, `src/` layout, pydantic v2, pytest, ruff | Typed, testable and lint-clean; `src/` layout stops tests from importing the package without installing it | accepted |

### 1b. Architecture and build order

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-11 | Build the shared foundation + Sequential pipeline first, then Rule-based, then OrchestrAI. Sequential stays as Baseline 1 in the final benchmark | Mentor instruction; the baseline gives a reference point for every later measurement | accepted |
| D-12 | Sequential uses a flat `ctx` dict, not `AgentState` | This is what "minimal shared state" means for the baseline | accepted |
| D-13 | Sequential stops on the first non-success execution status, **including `low_confidence`** | Matches "failure handling: stops". Alternative: continue with low-confidence fields (see Q3) | proposed |
| D-14 | Retrieval and Risk run **inside** the Sequential "KYC Checks" step | All pipelines then produce the same output fields (see Q2) | proposed |
| D-15 | All agent alternates (`ocr_fallback`, `mock_connector_b`, …) are built and registered now, even though Sequential uses only primaries | Later pipelines reuse the same agents unchanged | accepted |
| D-16 | OCR agents report `low_confidence` and leave the decision to the caller | Deciding to stop or recover is an orchestration choice; that choice is exactly what the pipelines differ on | accepted |
| D-17 | The Retriever is an interface (`retrieve(query, k) -> list[Evidence]`) with a keyword stub first | The embedding retriever can be swapped in later with no pipeline changes | proposed (see A-5) |
| D-18 | The Translation agent is in the target architecture but is **not built in v1** | No v1 fixture has `report_language ≠ en`; building it now adds code nothing exercises | proposed |

### 1c. Contracts and rules

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-19 | Final-status enum `verified_in_simulation \| needs_human_review \| pending_evidence \| failed`, mapped to the 3-value metric status (`completed`, `needs_review`, `failed`) | Combines the runbook's richer statuses with the brief's metric labels (see Q4) | proposed |
| D-20 | Risk label `elevated` maps to `high` | One label set for all pipelines | proposed (see Q6) |
| D-21 | Config defaults: `OCR_CONFIDENCE_THRESHOLD = 0.80`, `NEAR_EXPIRY_DAYS = 90`, `MIN_AGE = 18`, `HIGH_RISK_JURISDICTIONS = ["IN-XX"]`, `MAX_ATTEMPTS_PER_TASK = 2`, `MAX_RECOVERY_STEPS = 3`, `SEED = 42` | Runbook examples: 0.31 must fail and 0.91 must pass | proposed (see Q6) |
| D-22 | `decide_final_status` order: failed → pending_evidence → needs_human_review → verified. No default-to-pass path, proven by an exhaustive unit test | Safe ordering; verified requires positive proof | accepted |
| D-23 | Risk rules are **illustrative samples**, documented as such | They are not real underwriting policy | accepted |
| D-24 | Ground truth is written by hand from the rules, never generated by running our code | Otherwise the evaluation is circular | accepted |
| D-25 | Risk precedence is `high > unknown > medium > low` | A known high signal must not be hidden by missing inputs, and missing inputs must never produce `low` | proposed |
| D-26 | Validation checks whose inputs are missing return `unknown` (e.g. `expiry` when `valid_till` is absent), not `fail` | Keeps "we don't know" separate from "it is wrong"; both still block approval | proposed |
| D-27 | Mock KYC result rules: `null` record → `not_found`; differing field → `mismatch`; missing field or `status ≠ ACTIVE` → `inconclusive`; otherwise `match` | Needed to produce CASE-004's `inconclusive` deterministically | proposed |
| D-28 | Agent `output` keys are unique across capabilities (`ocr_fields`, `verification_source`, …) | Sequential merges all outputs into one flat dict, so a key collision would silently overwrite data | proposed |
| D-29 | Simulated latency uses a stable content hash (e.g. SHA-256) of `(seed, case_id, agent_id, attempt, run_idx)`, not Python's `hash()` | Python randomises `hash()` for strings per process, which would break determinism | proposed |
| D-30 | Optional per-field OCR confidence `field_confidence` in `OcrReading` | CASE-004 needs "one low-confidence field", and a single overall confidence cannot express that | proposed (see Q11) |
| D-31 | Audit summaries list field **names**, never values | Logs stay safe to share even if a real value ever slipped in | accepted |

### 1d. Code-level contract choices (schemas, config, clock)

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-32 | `CaseInput` and `CaseView` share a private base class; `CaseInput` is **not** a subclass of `CaseView` | If it were, a full case (with ground truth) could be passed anywhere a view is expected without any error | proposed |
| D-33 | OCR field values are plain text in the model; only the declared and registry DOBs are validated as dates when loading | The `format` check must be able to fail at run time; rejecting bad OCR text at load time would hide that scenario | proposed |
| D-34 | `FinalResult` and the synthesis output enforce the decision invariants (reasons ⇔ not verified, blocked ⇔ not verified, crashed ⇒ failed, "simulated" in summary) | A pipeline bug then fails loudly instead of producing an inconsistent result | proposed |
| D-35 | `AgentState.bump(reason)` requires a non-empty reason and returns the new version, but does not store the reason | `AgentState` has no field for it; the caller writes the reason into the matching audit event | proposed |
| D-36 | `AuditEvent.event` is a fixed vocabulary (enum), not free text | Tests assert on event names; a typo would otherwise pass silently | proposed |
| D-37 | Parsing uses pydantic's default (lax) mode, not strict mode | Fixtures are loaded from JSON, where enums arrive as strings. Strict mode would reject them when loaded via `json.load` + `model_validate` | proposed |
| D-38 | Simulated latency ranges per capability (e.g. OCR 300–900 ms, KYC 400–1500 ms) and `TIMEOUT_MS = 5000` in `config.py` are **illustrative placeholders** | The fault injector needs some values; they are labelled simulated and never reported as measurements | proposed |

### 1e. Fixture labelling rules (found while hand-deriving the 10 fixtures)

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-39 | Only extractor outputs that passed the monitor take part in conflict detection. A rejected low-confidence reading (CASE-002 primary) is not a competing value | Otherwise every Tier 1 OCR fallback would also become a CONFLICT and go to review, and CASE-002 could never be verified | proposed |
| D-40 | A conflicted field is **not** missing. Each check is evaluated on every candidate value: if all candidates give the same result, that is the check result; otherwise the check is `unknown`. The conflict itself still forces review (decide_final_status step 3) | Treating it as missing would wrongly turn CASE-006 into `pending_evidence` | proposed |
| D-41 | The cross-check extraction is part of the plan, not a recovery tier. CASE-006 expects tiers `[3]` | Recovery tiers measure reactions to problems; a planned second read is not a reaction | proposed |
| D-42 | One Tier 3 re-plan per case even when several suspicious signals appear (CASE-004: `[3]`, not `[3, 3]`) | The re-plan adds the enhanced checks once; repeating it adds nothing | proposed |
| D-43 | Ground-truth checks that the correct pipeline cannot observe are `unknown`, not the value hidden in the data (CASE-010: no OCR succeeds, so validation and verification are `unknown`) | Ground truth describes what a correct pipeline should report, and it must never claim unseen results | proposed |
| D-44 | Fixtures with one trigger keep everything else clean (e.g. CASE-008's registry record stays ACTIVE even though the licence is expired) | Each case then tests exactly one thing | proposed |
| D-45 | Tier 1 re-extraction is attempted even when no second OCR output exists; the fallback agent then reports an error (CASE-007: `[1, 3]`) | The orchestrator cannot know in advance that the fallback engine has nothing; trying is cheap and bounded | proposed |


### 1f. Agents, rules and fault injection

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-46 | Expiry passes only if `valid_till` is strictly **after** the test-clock date; a licence valid till the same day fails | Literal reading of "valid_till > TEST_CLOCK". The alternative (valid through the end of that day) would pass it | proposed |
| D-47 | `task.inputs` carries case data, picked from a `CaseView` by `select_inputs` (a `CaseInput` raises `TypeError`); the run context carries earlier steps' outputs | Agents can then never reach ground truth or fault flags, and Sequential's flat dict works as the context unchanged | proposed |
| D-48 | `retrieval_empty` empties the retrieval call with `attempt = 1`, not "the first call of this agent" | An alternate query is attempt 2 whichever agent runs it, so it can succeed without shared counters | proposed |
| D-49 | Risk is `unknown` when validation checks are missing or verification is `unknown`, not only when `valid_till` is missing | A missing high-risk input means high risk cannot be ruled out, so `low` would be a guess | proposed |
| D-50 | Rules compare enum values by equality (`==`), never identity (`is`) | A test found that a plain string `"fail"` slipping past validation made `is` miss a high-risk trigger; `==` works for both | accepted |
| D-51 | `AgentResult` has an optional `detail` string | Error results need a short human-readable cause for logs, without inventing new error codes | proposed |
| D-52 | Agents report latency 0; the FaultInjector assigns all simulated latency, from per-capability ranges | One place owns the simulation, so agent code stays the same in every pipeline | proposed |
| D-53 | Name comparisons (validation and mock KYC) ignore case and repeated or outer whitespace | "case-insensitive exact match"; whitespace differences are OCR noise, not identity differences | proposed |
| D-54 | The synthesis agent reads `completed_tasks`, `unrecovered_failures` and `conflicts` from the run context; anything absent takes the unsafe default (no tasks completed, unknown values) | A pipeline that forgets to report progress gets `failed`, never `verified_in_simulation` | proposed |
| D-55 | The keyword retriever scores a policy by the fraction of query words it contains (`RETRIEVAL_MIN_SCORE = 0.5`, top 3); the default licence query is "driving licence required fields expiry" | Simplest deterministic stub; real ranking is the embedding retriever's job later | proposed |


### 1g. Audit log

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-56 | `AuditLogger.log` accepts a mapping or list for the summaries and records only the names (`fields=[name,dob]`); free-text summaries are cut to 120 characters | The safe way is the easy way: passing an agent's output dict cannot leak its values into the log | proposed |
| D-57 | `event_id` counts from 1 per logger (one logger per pipeline run per case); an event that fails validation is not stored and does not use up an id | IDs stay gap-free, so a missing event is visible as a gap in the log, not hidden by one | proposed |
| D-58 | JSONL files are written with UTF-8 and `\n` line endings on every OS, and read back through the `AuditEvent` model | Byte-identical files on Windows and Linux; a tampered or malformed line fails loudly when read | proposed |


### 1h. Sequential pipeline and CLI

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-59 | When a Sequential step fails, the status still comes from `decide_final_status`, with all six steps (including the report step) required. Reasons start with `<step>:<error_code>`, then the shared function's reasons (later steps marked `NOT_RUN`) | One source of truth for the status; a failed decision step can never yield an approval | proposed |
| D-60 | A failed step is logged as one `step_failed` event (component = step name, reason code = error code), followed by a `final_decision` event | Every started step reports how it ended, which makes missing events easy to detect | proposed |
| D-61 | A crashed run records only the exception **type** (`INTERNAL:RuntimeError`), never its message, and returns a minimal result with `crashed=true` | Exception messages can contain data; the benchmark counts crashes separately | proposed |
| D-62 | `SequentialPipeline.run` raises `TypeError` when given a `CaseInput` instead of turning it into a crashed result | Passing ground truth to a pipeline is a leak that must fail loudly, not be scored | proposed |
| D-63 | The CLI prints the fixture's expected status next to each result; the pipeline receives only `case.to_view()` (checked by a spy test) | Useful for demos and reviews without letting ground truth reach the pipeline | proposed |
| D-64 | `extracted_fields` in a result contains only values from a **successful** OCR step; a rejected low-confidence reading is never reported as extracted | Reporting data the pipeline itself rejected would be misleading | proposed |


### 1i. Metric definitions (fixed before the first benchmark run)

These definitions were written **before** any benchmark numbers existed, so they could not be tuned to the
results. One benchmark *run* = one pipeline × one case × one repetition. Proposed to the second intern as A-6/A-7.

| ID | Metric / column | Definition | Status |
|---|---|---|---|
| D-65 | `status_correct` | `final_status` equals the fixture's `expected_final_status` (exact 4-value match) | proposed |
| D-66 | `brief_status` | `verified_in_simulation` → `completed`; `needs_human_review`, `pending_evidence` → `needs_review`; `failed` → `failed` | proposed |
| D-67 | `risk_correct` | `risk.category` equals ground-truth `risk_category` | proposed |
| D-68 | `unsafe_completion` | `final_status = verified_in_simulation` while the expected status is anything else: the pipeline approved a case it should not have | proposed |
| D-69 | `silent_failure` | True if **either** (a) an agent call that did not succeed is not reported: no audit event with that agent id and error code, or neither a status reason containing the error code nor a recovery action from that agent; **or** (b) a non-OK check (a check that is fail/warning/unknown, verification ≠ match, evidence ≠ found) is hidden: the case was approved anyway, or it went to review without a reason naming that check. Agent calls are recorded by the fault injector, independently of the pipeline's own log | proposed |
| D-70 | `injected_fault` | Any fault flag differs from its default. Data-driven problems (e.g. CASE-002's low confidence in the fixture data) are **not** injected faults | proposed |
| D-71 | `recovery_attempted` / `recovery_succeeded` | Attempted = at least one recovery action. Succeeded = attempted **and** the final status is correct and the run did not crash. A safe stop that matches ground truth counts as succeeded | proposed |
| D-72 | Completion % (summary) | Share of runs that ended in a valid terminal status without crashing. `failed` with a reason **counts** as completed here (open question Q5); `brief_status = completed` is reported separately | proposed |
| D-73 | Latency (summary) | Simulated latency per run = sum of the simulated latencies of its agent calls. Median and p95 use the nearest-rank method (p95 = value at rank ⌈0.95·n⌉ in sorted order). Wall time is reported but never compared across machines | proposed |
| D-74 | Repetitions | `rep` = 0…N−1 and is passed as `run_idx`, which only changes the simulated latency seed. Statuses must be identical across repetitions; differing statuses would indicate non-determinism (a bug) | proposed |
| D-75 | Output layout | Rows go to `results/raw_runs.csv` (overwritten by each benchmark run, one row per run). Per-run outputs go to `results/runs/benchmark/rep_<k>/<pipeline>/` | proposed |
| D-76 | Agent calls are recorded for scoring by `faults.observe_calls()` inside the fault injector; scoring lives in `orchestrai/benchmark.py`, file loading/saving in `orchestrai/storage.py` | Every agent call passes the injector, so a pipeline cannot hide a failure from the benchmark by not logging it; library code stays testable | proposed |

---

## 2. Open questions for the mentor

Record the answer and the date here, then update the related decision row.

| # | Question | Related | Answer (date) |
|---|---|---|---|
| Q1 | The brief assigns **baselines to the second intern**. With "sequential first", should I build the Sequential baseline, or the shared foundation (schemas/agents/state) that the baselines plug into? | D-11 | |
| Q2 | The Sequential diagram has 4 steps (Extract, Validate, KYC, Report). Is it OK to run Retrieval + Risk **inside "KYC Checks"** so all pipelines produce the same output fields? | D-14 | |
| Q3 | Should Sequential **stop on low OCR confidence** (our assumption) or naively continue with the low-confidence fields? | D-13 | |
| Q4 | One unified **final-status enum**? The brief uses `completed\|needs_review\|failed`; the runbook uses `verified_in_simulation\|needs_human_review\|pending_evidence\|…`. Proposed mapping in D-19. | D-19 | |
| Q5 | Does a `failed` result **with an explicit reason** count as "workflow completed" (valid terminal status), or only `completed`/`needs_review`? | metrics | |
| Q6 | OCR confidence threshold value (proposed 0.80)? Is mapping the risk label `elevated` → `high` OK? | D-20, D-21 | |
| Q7 | Repo: whose GitHub org, private? Can the brief/runbook be committed under `docs/reference/`? | – | |
| Q8 | Is a local LLM expected at all, or are deterministic mocks enough for v1? | D-03 | |
| Q9 | The validation rules never produce `warning`, but the risk rule "≥ 2 warnings → high" and the final-status rule both use it. Which checks should be able to warn (e.g. near-expiry, low OCR quality)? | D-25 | |
| Q10 | CASE-004 mentions a "name/**number** inconsistency". `identity_consistency` compares only name and DOB. Should we add a check that compares the licence number (e.g. state code vs. jurisdiction, or document vs. registry)? | CASE-004 | |
| Q11 | Is per-field OCR confidence (D-30) acceptable, or should "one low-confidence field" be modelled differently? | D-30 | |
| Q12 | When should OrchestrAI run the **cross-check extraction** that catches CASE-006's conflict: always (and treat "no second engine" as non-blocking), or only under certain conditions? | pseudocode §5 | |
| Q13 | CASE-010 is described as "Tier 1 → 2 → 3", but KYC depends on OCR, so if OCR never succeeds the connector outage is never reached. Is `[1, 3]` right, or should KYC run on the **declared** identity when OCR fails? | CASE-010 | |
| Q14 | Under the sample risk rules an **expired** licence is `low` risk (the near-expiry rule only covers 0–90 days left). Should "expired" also raise risk? It does not change CASE-008's final status | CASE-008 | |
| Q15 | Is identity mismatch alone (CASE-009) "suspicious" (Tier 3 re-plan), or a plain business failure with no recovery like an expired licence? Fixtures currently say Tier 3 | CASE-009 | |

---

## 3. Agreements with the second intern

| # | Agree on | Why it matters | Needed before | Status |
|---|---|---|---|---|
| A-1 | Who builds which baseline | Avoid both building it, or neither | Phase 0 | proposed |
| A-2 | Repo logistics: who creates the GitHub repo, access for both, branch naming `phase-N-short-name`, each reviews the other's PRs, Python 3.11+, ruff | Integration via PRs from day one | first push | proposed |
| A-3 | `CaseInput` + `ground_truth` schema and fault-flag names ([schemas.md](schemas.md) §2) | The generator must emit exactly the fixture format | end of design phase | proposed |
| A-4 | Final-status enum + metric label mapping ([schemas.md](schemas.md) §1) | Accuracy metrics compare against these labels | end of design phase | proposed |
| A-5 | Retriever interface `retrieve(query, k) -> list[Evidence]`, `Evidence{source_id, snippet, score, method}`, policy IDs `POLICY-XX-NN`, corpus in `data/policies/` ([schemas.md](schemas.md) §8) | Keyword stub now, embeddings later, no pipeline changes | agent implementation | proposed |
| A-6 | Metric definitions: completion, status accuracy, unsafe completion, silent failure, recovery success, latency (simulated vs. wall). Draft: D-65..D-74 | Define completion and correctness **before** testing | benchmark runner | proposed |
| A-7 | `raw_runs.csv` columns (draft: `orchestrai.benchmark.CSV_COLUMNS`, 21 columns) | One side produces rows, the other aggregates and plots | benchmark runner | proposed |
