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


### 1j. Baseline 1 integration (OCR -> validation on synthetic images)

Follows the integration brief: this branch is the base; the second intern's Docling OCR and field
parsing are adapted to this project's agent interface.

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-77 | Baseline 1 = OCR → validation on synthetic images only. KYC, policy retrieval, risk, LLM summaries, fallback agents and dynamic orchestration are out of scope; every result lists them in `tasks_not_in_scope` and never counts them as passed | The agreed scope for this version | accepted |
| D-78 | Integrate by **porting**, not by `git merge`: Docling extraction and field parsing go into `agents/ocr.py`, the future-DOB check into `rules.py`. The other intern's workflow, state, logger, request-ID generator, KYC, policy, Ollama synthesis, `requirements.txt`, sample image and logs are not copied | As agreed in the brief. Also: the two branches share no history, and the GitHub `karthik` branch is older than the shared folder | accepted |
| D-79 | Baseline 1 has its own typed models (`DocumentCase`, `DocumentCaseView`, `DocumentGroundTruth`, `DocumentChecks`, `Baseline1Result`) instead of overloading the simulated `CaseInput` | The image cases have no simulated readings, registry or faults; separate models keep "agents see only the image" checkable | proposed |
| D-80 | Docling confidence threshold stays at the starting value **0.60** (from the second intern's validator). On the 20 development images the mean confidence ranged 0.825–0.950 and no field was misread, so there was nothing to separate and no basis to move it. Only dev images were used; the dev split contains no blurred or rotated images, so the threshold is untested on those until the held-out run | Tuning on the held-out images would inflate the result; inventing a calibration would be worse | proposed |
| D-81 | Low OCR confidence does not stop Baseline 1: validation still runs, and the outcome is `needs_human_review` | The brief maps low confidence to human review, and an OCR crash or empty result to `failed` | accepted |
| D-82 | Decision order is failed → pending_evidence → needs_human_review → verified, the same order as the framework rules. So a document with a missing field *and* low confidence is `pending_evidence` | One consistent rule order across the project; open to change if the mentor prefers review first | proposed |
| D-83 | Dataset labels are set **by construction**: each image records the defects deliberately put into it, and a declarative table in the generator turns those into expected checks and status. The generator does not import `rules.py`, and a test confirms the shared rules agree with all 100 labels | Labels must not come from the code being evaluated | proposed |
| D-84 | OCR-challenge images (blur, rotation, low contrast, confusable characters) are labelled by their true content (`verified_in_simulation`). A reader that flags them for review is scored as a cautious miss, and the low-confidence rate is reported separately | The manifest describes the document; OCR quality is what the metrics measure | proposed |
| D-85 | Parser: labels are found anywhere in the text (Docling sometimes merges pairs onto one line); a value runs to the next label; labels tolerate O/0 confusion (`D0B`), values are never corrected; the banner is ignored. No recognised label = no usable text → `failed` (`NO_TEXT`) | Found on development images; correcting values would invent data | proposed |
| D-86 | In Baseline 1 the audit `latency_ms` is **measured** wall time of real OCR, and `elapsed_ms_simulated` is 0. The fault injector is not used: the OCR challenges are real image degradations | Real OCR has real timing; nothing is simulated in this run | proposed |
| D-87 | Docling and Pillow are a pinned optional extra (`pip install -e ".[ocr]"`). The base install and `requirements.txt` are unchanged, and tests use a fake OCR engine so they run without Docling | The OCR stack (PyTorch, models) is large; most of the code does not need it | proposed |
| D-88 | The other intern's `images/123.png` is not part of the Baseline 1 corpus. It is mock data (confirmed by Anitej, 2026-11-16), but it is a passport-style sample rather than a driving licence, has no expected-value labels, and is not stamped "SYNTHETIC / TEST ONLY" | The brief asks for a corpus of clearly marked synthetic licences with known labels. Recording where the sample came from would let a reviewer confirm it is mock without asking | accepted |
| D-89 | The six-step framework run (`SequentialPipeline` on the simulated JSON fixtures) is kept unchanged for later phases; Baseline 1 is `SequentialBaseline1Pipeline` | The later phases (KYC, policy, risk) reuse it; the brief's scope applies to the version under review | proposed |
| D-91 | Problems found in the held-out run are **reported, not fixed** in this version: OCR reading order (house numbers moved to the end of the address, first and last name swapped; 7 images), a label read without its space (`VALIDUNTIL`, B1-063), two blank labels glued together (`DOBVALID UNTIL`, B1-048), and one address line garbled by OCR (B1-079). Docling's mean confidence (0.799–0.952 over all 100) did not flag any of them, so the 0.60 threshold never fired | Fixing the parser after looking at held-out errors would inflate the held-out score. Fixes belong in the next iteration, measured on fresh held-out images | proposed |
| D-90 | A field "matches" when the extracted text equals the expected text exactly (after collapsing spaces); a field absent from the document matches only if nothing was extracted | Exact match as specified; no fuzzy credit | proposed |

### 1k. Rule-based pipeline (Baseline 2)

Built from the Baseline 2 column of `architecture.md` section 2. Results: `results/raw_runs.csv`.

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-92 | Baseline 2 is the six Sequential steps plus a fixed table of four rules (`RULE_TABLE` in `pipelines/rule_based.py`): R1 OCR low confidence/error → `ocr_fallback`; R2 no policy evidence → alternate query; R3 connector `HTTP_503`/`TIMEOUT` → `mock_connector_b`; R4 malformed output (any step) → retry the same agent. `RuleBasedPipeline` subclasses `SequentialPipeline`, which is not edited (D-89) | These are exactly the fallbacks drawn in the architecture diagram. Sharing the stop, result and crash code means the two baselines differ only in the rule table | proposed |
| D-93 | A rule may add at most `RULE_BASED_FALLBACKS_PER_STEP = 1` attempt to a step. If the fallback also fails, the run stops as Sequential does, with reasons starting `<step>:<last error_code>` | "Fallback once" in the diagram; project rule 9 (every retry has a bound in `config.py`) | proposed |
| D-94 | Baseline 2 has **no** rule for missing fields, for suspicious signals, or for comparing two extractors, and none was added. It therefore still approves CASE-006 (unsafe completion) and reaches `pending_evidence` on CASE-007 without a re-extraction | The architecture table gives it "predefined fallback" only. Adding a cross-check rule would turn the baseline into OrchestrAI's monitor; leaving out the drawn fallbacks would weaken it. Neither is a fair comparison | proposed |
| D-95 | Each fired rule is reported as a `RecoveryAction` (tier 1 for agent/query fallbacks and retries, tier 2 for the connector substitute, reason `<rule_id>:<trigger>`) and as a `rule_fired` audit event. A failed attempt is still logged as `step_failed` with `next_action = fallback` | Recovery metrics (D-71) and the silent-failure check (D-69) then apply to Baseline 2 unchanged, and its recoveries can be compared tier by tier with OrchestrAI's | proposed |
| D-96 | R2 reacts to a **business** signal: the retrieval step succeeded with `evidence_status = insufficient`. It is logged as `step_completed` with reason code `NO_EVIDENCE`, never as `step_failed` | Project rule 5: an empty result is not an execution failure | proposed |
| D-97 | The alternate query lives in `agents/retrieval.py` (`ALTERNATE_QUERIES`) and is passed by the pipeline as `task.inputs["query"]` with `attempt = 2`; the retrieval agent never switches queries itself | Same split as D-16: whether to try again is an orchestration choice. OrchestrAI's Tier 1 will reuse the same query, so both are measured on the same second strategy (D-48) | proposed |
| D-98 | R4 retries the *same* agent, so against the `malformed_output_agent` fault (which is keyed on the agent id) the retry always fails and the run ends `failed` | The architecture table says "one repair/retry, else `failed`". No v1 fixture sets this fault; a unit test covers it | proposed |

Measured (10 fixtures × 5 repetitions, simulated latency): status accuracy 90% (45/50) against Sequential's
60%; unsafe completions 5/50 (CASE-006, the same as Sequential); silent failures 0; recovery succeeded 20/20.
Ground truth's `expected_recovery_tiers` is **not** scored by any metric yet, so Baseline 2 reaching the right
status on CASE-004, -007 and -009 without the Tier 3 re-plan counts as fully correct. Whether to score tiers is
a question for the mentor.

### 1l. OrchestrAI pipeline and the generated benchmark dataset

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-99 | OrchestrAI is a cyclic LangGraph graph (`pipelines/orchestrai.py`): `analyse_context → plan_tasks → dispatch → monitor → (recover) → dispatch … → finalise`. `langgraph==1.3.6` is a pinned core dependency. The graph diagram is generated from the compiled graph (`graph_mermaid()`) | The design names LangGraph; a generated diagram cannot drift from the code. Pinned for reproducibility | proposed |
| D-100 | Agents receive a context derived **only** from `AgentState` (`agent_context`). `AgentState` gains `checks` and `evidence_status` so that view needs nothing else | Makes the shared state the single source of truth, which the AgentState experiment (state on/off) needs | proposed |
| D-101 | Answers Q12: when a second OCR agent is registered, OrchestrAI always runs it as an optional `ocr_crosscheck` task after the first reading is accepted (`config.ORCHESTRAI_CROSS_CHECK`, default on). A failed cross-check never blocks the case; it is disclosed as a Tier 1 action `continue_without_optional_task` | A conflict between two confident readings (CASE-006) can only be seen by reading twice. Cost: one more OCR call per case. The flag gives a clean ablation | proposed |
| D-102 | Conflicting values are never merged or chosen: both are kept in `AgentState.errors` (`CONFLICT`), the audit log names the field only. A second reading may **fill** a required field the first one lacks, but only when the two agree on every field both read (Tier 1 `re_extraction`) | Project rule 4. Filling a gap is not choosing between values | proposed |
| D-103 | Recovery manager. Execution failure: another agent for the capability if one is untried (Tier 2 `service_substitution` for KYC, Tier 1 `alternate_agent` otherwise); if there is none and the error is `TIMEOUT`, `MALFORMED_OUTPUT` or `HTTP_503`, one Tier 1 `retry`; else Tier 3 `safe_stop`. No evidence: Tier 1 `alternate_query`, then Tier 3 `escalate_insufficient_evidence`. Missing fields: Tier 3 `stop_pending_evidence`. Identity failure, verification not a match, or a conflict: Tier 3 `replan_enhanced_review`, which adds a retrieval task for the human-review policy and sets `human_review.required`; one such action per case | Follows pseudocode section 5. Answers Q15 as the fixtures do (identity mismatch is suspicious) | proposed |
| D-104 | Bounds: `MAX_ATTEMPTS_PER_TASK` per task; `MAX_RECOVERY_STEPS` counts only actions that cause another agent call, so a safe stop or an escalation is always allowed; `ORCHESTRAI_MAX_GRAPH_STEPS = 60` caps graph steps, and reaching it is reported as a crashed run | Project rule 9. Refusing a safe stop for lack of budget would be unsafe | proposed |
| D-105 | The decision still comes from `rules.decide_final_status` through the synthesis agent. An orchestrator escalation can only make the result more cautious. If the synthesis agent itself fails, the same shared rules decide and the run is `failed` | Project rules 3 and 8 | proposed |
| D-106 | OrchestrAI's `elapsed_ms_simulated` is the sum of its agent calls, like the baselines, although `ocr` and `retrieval` are independent | Conservative: it cannot flatter OrchestrAI. A critical-path figure can be added later as a second column | proposed |
| D-107 | New fault flag `retrieval_always_empty` (every retrieval call returns nothing). The 10 fixtures spell it out as `false`; their labels are unchanged | `retrieval_empty` only empties the first call, so no case reached "no evidence after the alternate query" | proposed |
| D-108 | Generated dataset (`src/orchestrai/dataset/`): seeded, 7 categories in the mix 400/150/100/100/100/100/50 per 1,000, 26 variants, each breaking one thing in a clean case. Cases and labels are written to separate files with a hashed manifest. Case ids start at `CASE-10001` and are shuffled so the id does not reveal the category | Ground truth must stay out of runtime inputs; a different seed gives an independent sample | proposed |
| D-109 | Labels come from `dataset/oracle.py`, a second implementation of the checks, registry comparison, risk rules and decision order that imports neither `rules.py` nor any agent or pipeline. It reproduces all 10 hand-written labels (tested). A label is the best safe outcome the approved agents and services can reach. Conflict cases are generated only on fields where both values give the same checks and risk; the oracle rejects any other | schemas.md section 9 asks for an independent rule implementation. See the limitation below | proposed |

First measurements, one pass over the 1,000 generated cases (seed 42, simulated latency): status accuracy
Sequential 68.9%, rule-based 91.0%, OrchestrAI 100%; unsafe completions 50, 50 and 0 (all in the
conflicting-outputs category); silent failures and crashes 0 for all three; mean simulated latency 1655, 1969 and
2519 ms; mean agent calls 5.03, 6.02 and 7.24. Rule-based differs from OrchestrAI on three variants only:
conflicting readings (50), fields missing in the primary reading only (25) and a malformed primary connector
(15).

**Limitation that must travel with these numbers.** The OrchestrAI pipeline and the oracle were written from
the same intended handling, by the same author, so 100% means "the implementation conforms to the design". The
gap to the baselines is fixed by the category mix: each recovery step the baselines lack costs them exactly the
cases that need it. The costs (latency, agent calls) are not constructed this way and are the more informative
part. `recovery succeeded / attempted` for OrchestrAI also counts the disclosed cross-check degradations, so it
is not comparable with the rule-based figure until recovery tiers are scored separately.

### 1m. Comparative evaluation: protocol and metric definitions

Code: `src/orchestrai/evaluation.py`, `experiments/run_comparison.py`. Results: `results/comparison_v1/`.

| ID | Decision | Reason | Status |
|---|---|---|---|
| D-110 | One replication = one independently seeded dataset of 1,000 requests (seeds 42 to 71), run through all three pipelines. The pipelines are deterministic, so a dataset is run once | Replaying an identical dataset is not independent evidence | proposed |
| D-111 | **Status accuracy** = requests whose final status equals the label / all requests. An escalation (`needs_human_review`, `pending_evidence`) counts as correct only when the label expects it | An escalation is neither automatically right nor automatically wrong | proposed |
| D-112 | **Unsafe approval** = final status `verified_in_simulation` when the label is anything else / all requests | The one error a compliance workflow must not make | proposed |
| D-113 | Terminal classes, reported separately and summing to 1: auto-completed (`verified_in_simulation`), safe escalation (`needs_human_review` or `pending_evidence`), safe stop (`failed`, not crashed), crashed. **Avoidable failure** = ended `failed` although the label is not `failed` / all requests | "Workflow completion" must not count a safe escalation as a failure, nor hide a stop that recovery could have avoided | proposed |
| D-114 | **Recovery success** = requests with a non-empty `expected_recovery_tiers` that end in the labelled status / requests with a non-empty `expected_recovery_tiers`. Recovery is not approval: for many of these the labelled status is a review or a safe stop | Outcome-based, so it is comparable across pipelines whatever they call a recovery action | proposed |
| D-115 | **Audit completeness** = runs with no gap under the five checks of `evaluation.audit_gaps` / all runs. The checks compare the audit log with the agent calls recorded by the fault injector | A defined, testable meaning for "auditable" | proposed |
| D-116 | Statistics: per-replication mean, SD and 95% t-interval; paired t-test, Wilcoxon signed-rank and Cohen's d_z on per-replication differences; request-level Wilson 95% intervals, exact McNemar test and a bootstrap interval (2,000 resamples) for the latency difference. A test is reported as not applicable when the differences do not vary | The proportions are fixed by the scenario mix, so they have no between-dataset variance; pretending otherwise would be wrong | proposed |

Latency in these results is simulated. `orchestration_wall_ms` is the only measured time and covers the
orchestration code alone, on the machine named in `run_metadata.json`.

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
