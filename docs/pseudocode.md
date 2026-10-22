# Pseudocode

Language-agnostic pseudocode for the core algorithms. Names match the planned Python modules (`rules.py`,
`faults.py`, `pipelines/*.py`) so each block can be traced to code later. Object shapes are defined in
[schemas.md](schemas.md). Configuration names in `UPPER_CASE` live in `config.py`.

Conventions:

- `←` assignment, `∈` membership, `[]` empty list, `{}` empty map.
- `LOG(...)` writes one `AuditEvent` via `AuditLogger`.
- Every agent call returns an `AgentResult` and **never raises** for expected failures.
- `NOW()` is the injectable clock. In tests it returns `TEST_CLOCK = 2026-01-01T00:00:00Z`.

Contents:

1. [SEQUENTIAL(case)](#1-sequentialcase--baseline-1)
2. [VALIDATE and RISK_CATEGORY (shared rules)](#2-shared-rules-validate-and-risk_category)
3. [DECIDE_FINAL_STATUS(facts)](#3-decide_final_statusfacts)
4. [FaultInjector wrapper](#4-faultinjector-wrapper)
5. [ORCHESTRAI(case): DRAFT](#5-orchestraicase--draft)

---

## 1. SEQUENTIAL(case): Baseline 1

Fixed order, primaries only, one attempt per step, stop on the first non-success **execution** status.
State is a flat dictionary (`ctx`). There is no `AgentState`, no confidence bookkeeping and no versioning.

```
SEQUENTIAL(case_view, run_idx = 0) -> FinalResult:
    log   ← AuditLogger(request_id = case_view.case_id, pipeline = "sequential", clock = NOW)
    ctx   ← {}                                       # flat dict = minimal shared state
    done  ← []                                       # tasks completed so far
    calls ← 0
    sim_ms ← 0
    wall_start ← WALL_CLOCK()

    steps ← [
        ("extract",             "ocr",        ocr_primary),          # Step 1
        ("validate",            "validation", validation_rules),     # Step 2
        ("kyc_checks.retrieve", "retrieval",  retrieval_keyword),    # Step 3a
        ("kyc_checks.verify",   "kyc",        mock_connector_a),     # Step 3b
        ("kyc_checks.risk",     "risk",       risk_rules),           # Step 3c
        ("report",              "synthesis",  synthesis_template),   # Step 4
    ]

    TRY:
        FOR (name, capability, agent) IN steps:                     # fixed order
            LOG(component = name, agent_id = agent.agent_id, event = "step_started", status = "started")
            task   ← Task(task_id = name, capability = capability,
                          inputs = SELECT_INPUTS(capability, case_view, ctx),
                          depends_on = [previous step], max_attempts = 1)
            result ← FaultInjector(agent, case_view.faults).run(task, ctx, attempt = 1, run_idx)
            calls  ← calls + 1
            sim_ms ← sim_ms + result.simulated_latency_ms

            IF result.status ≠ "success":                          # no retry / fallback / substitution / reroute
                LOG(component = name, agent_id = agent.agent_id, event = "step_failed",
                    status = result.status, reason_code = result.error_code,
                    latency_ms = result.simulated_latency_ms, next_action = "stop")
                RETURN BUILD_FAILED_RESULT(
                    final_status   = "failed",
                    status_reasons = [name + ":" + result.error_code],
                    tasks_completed = done, ctx, log, calls, sim_ms, wall_start)

            ctx.UPDATE(result.output)                               # output keys are unique per capability
            done.APPEND(capability)
            LOG(component = name, agent_id = agent.agent_id, event = "step_completed",
                status = "success", latency_ms = result.simulated_latency_ms,
                output_summary = SHORT_SUMMARY(result.output))      # field names, never values

        # The report step already called the shared DECIDE_FINAL_STATUS (see section 3).
        RETURN BUILD_RESULT_FROM_CTX(ctx, pipeline = "sequential", tasks_completed = done,
                                     recovery_actions = [], log, calls, sim_ms, wall_start)

    CATCH unexpected_exception E:                                   # a bug, not an expected failure
        LOG(component = "pipeline", event = "unhandled_exception", status = "error",
            reason_code = "INTERNAL", next_action = "stop")
        result ← BUILD_FAILED_RESULT(final_status = "failed",
                                     status_reasons = ["INTERNAL:" + TYPE_NAME(E)], ...)
        result.crashed ← true                                       # counted separately by the benchmark
        RETURN result
```

Notes:

- A **business** result is never a stop. A KYC `mismatch` is `status = success` with `output.verification = "mismatch"`,
  so Sequential continues and the shared rules send the case to review.
- Returning `failed` on a non-success step gives the same result as calling `DECIDE_FINAL_STATUS` with an unrecovered
  failure (rule 1 in section 3). The implementation should go through `DECIDE_FINAL_STATUS` so that the shared code
  remains the single source of the final status. (Implemented this way; reasons start with `<step>:<error_code>`,
  see D-59.)
- `SELECT_INPUTS` passes only what a capability needs: OCR reads the document, validation reads `ocr_fields` plus
  `applicant_declared`, KYC reads `ocr_fields`, risk reads `checks`, `verification`, `ocr_fields`, jurisdiction and
  OCR quality, and synthesis reads all of `ctx`.

---

## 2. Shared rules: VALIDATE and RISK_CATEGORY

These are used by every pipeline through the validation and risk agents.

```
VALIDATE(fields, applicant_declared, now) -> (checks, validation_errors, missing_fields):
    missing ← [f FOR f IN REQUIRED_FIELDS IF fields[f] is absent or empty]
    checks.required_fields ← "fail" IF missing ≠ [] ELSE "pass"

    # format: licence regex + ISO dates; unknown when the inputs are missing
    IF licence_number missing OR dob missing OR valid_till missing:   checks.format ← "unknown"
    ELSE IF NOT MATCH(LICENCE_REGEX, licence_number)
         OR NOT ISO_DATE(dob) OR NOT ISO_DATE(valid_till):           checks.format ← "fail"
    ELSE:                                                             checks.format ← "pass"

    # expiry
    IF valid_till missing or not an ISO date:   checks.expiry ← "unknown"
    ELSE IF valid_till > now:                   checks.expiry ← "pass"
    ELSE:                                       checks.expiry ← "fail"

    # identity consistency: document vs declared, case-insensitive exact match
    IF name or dob missing on either side:      checks.identity_consistency ← "unknown"
    ELSE IF LOWER(fields.name) = LOWER(declared.name) AND fields.dob = declared.dob:
                                                checks.identity_consistency ← "pass"
    ELSE:                                       checks.identity_consistency ← "fail"

    validation_errors ← one short code per non-pass check (e.g. "expiry:fail", "format:unknown")
    RETURN (checks, validation_errors, missing)


RISK_CATEGORY(checks, verification, jurisdiction, valid_till, ocr_quality, now) -> (category, reasons):
    # illustrative sample rules, documented as such
    IF verification ∈ {mismatch, not_found}:             ADD reason; category ← "high"
    IF checks.identity_consistency = "fail":             ADD reason; category ← "high"
    IF COUNT(checks with value "warning") ≥ 2:           ADD reason; category ← "high"
    IF category = "high":  RETURN

    IF any input needed below is missing/unknown:        RETURN ("unknown", reasons)

    IF jurisdiction ∈ HIGH_RISK_JURISDICTIONS:           ADD reason; category ← "medium"
    IF 0 < DAYS(valid_till - now) ≤ NEAR_EXPIRY_DAYS:    ADD reason; category ← "medium"
    IF ocr_quality = "low":                              ADD reason; category ← "medium"
    IF category = "medium":  RETURN

    RETURN ("low", [])
```

Precedence is `high > unknown > medium > low` (proposed in the decision log). A known high-risk signal is never
hidden by missing inputs, and missing inputs never produce a `low` result.

---

## 3. DECIDE_FINAL_STATUS(facts)

All three pipelines share this function. The rules are checked **in order** and the first match wins.
**There is no default-to-pass path**: `verified_in_simulation` is returned only when every condition in step 4 is
positively satisfied.

```
facts = {
    required_tasks, completed_tasks, unrecovered_failures,   # execution facts
    missing_fields, checks, verification, evidence_status,   # business facts
    conflicts, risk_category
}
# required_tasks for the decision = [ocr, validation, retrieval, kyc, risk]
# (synthesis is the step that calls this function)

DECIDE_FINAL_STATUS(facts) -> (final_status, reasons, automatic_approval_blocked):
    reasons ← []

    # 1. Unrecovered execution failure
    FOR t IN facts.required_tasks:
        IF t ∉ facts.completed_tasks:
            reasons.APPEND("task_not_completed:" + t + ":" + facts.unrecovered_failures[t] OR "UNKNOWN")
    IF reasons ≠ []:
        RETURN ("failed", reasons, true)

    # 2. Missing evidence (required fields absent)
    IF facts.missing_fields ≠ []:
        RETURN ("pending_evidence", ["missing_fields:" + JOIN(facts.missing_fields)], true)

    # 3. Anything not positively OK goes to a human
    FOR (name, value) IN facts.checks:
        IF value ∈ {fail, unknown, warning}:      reasons.APPEND("check:" + name + ":" + value)
    IF facts.verification ≠ "match":              reasons.APPEND("verification:" + facts.verification)
    IF facts.evidence_status ≠ "found":           reasons.APPEND("policy_evidence:" + facts.evidence_status)
    IF facts.conflicts ≠ []:                      reasons.APPEND("conflict:" + JOIN(facts.conflicts))
    IF facts.risk_category ∈ {high, unknown}:     reasons.APPEND("risk:" + facts.risk_category)
    IF reasons ≠ []:
        RETURN ("needs_human_review", reasons, true)

    # 4. Positive proof only
    ASSERT every check = pass AND verification = match AND evidence_status = found
           AND conflicts = [] AND risk_category ∈ {low, medium} AND missing_fields = []
    RETURN ("verified_in_simulation", [], false)
```

Any value the function does not recognise (for example a misspelled check result) is not in the "OK" set, so it falls
into step 3 and the case goes to review. A unit test will cover every combination of check values to prove that only
the all-OK combination reaches `verified_in_simulation`.

---

## 4. FaultInjector wrapper

Faults are applied **outside** the agents, so all three pipelines run the same agent code. Agents never read
`faults` or `ground_truth`. Only the injector reads `faults`.

```
CLASS FaultInjector(agent, faults):
    agent_id   ← agent.agent_id
    capability ← agent.capability

    run(task, context, attempt, run_idx) -> AgentResult:
        latency ← SIM_LATENCY(SEED, case_id, agent_id, attempt, run_idx)   # deterministic, no sleeping

        # malformed output applies to any agent named in the flag
        IF faults.malformed_output_agent = agent_id:
            RETURN AgentResult(status = invalid_output, error_code = MALFORMED_OUTPUT, output = {}, latency)

        IF agent_id = "ocr_primary" AND faults.primary_ocr_timeout:
            RETURN AgentResult(status = error, error_code = TIMEOUT, output = {}, latency = TIMEOUT_MS)
        IF agent_id = "ocr_primary" AND faults.primary_ocr_fail:
            r ← agent.run(task, context)
            RETURN r WITH status = low_confidence, error_code = LOW_CONFIDENCE   # keeps raw fields + confidence
        IF agent_id = "ocr_fallback" AND faults.fallback_ocr_fail:
            RETURN AgentResult(status = error, error_code = INTERNAL, output = {}, latency)

        IF agent_id = "mock_connector_a" AND faults.verification_service_status = 503:
            RETURN AgentResult(status = error, error_code = HTTP_503, output = {}, latency)
        IF agent_id = "mock_connector_b" AND faults.substitute_service_status = 503:
            RETURN AgentResult(status = error, error_code = HTTP_503, output = {}, latency)

        IF capability = "retrieval" AND faults.retrieval_empty AND attempt = 1:   # D-48
            RETURN AgentResult(status = success, output = {evidence: [], evidence_status: insufficient}, latency)

        r ← agent.run(task, context)                 # normal, fault-free behaviour
        IF capability = "kyc" AND faults.force_mismatch:
            r.output.verification ← mismatch         # business result, still status = success
        r.simulated_latency_ms ← latency
        RETURN r


SIM_LATENCY(seed, case_id, agent_id, attempt, run_idx):
    key ← STABLE_HASH(seed, case_id, agent_id, attempt, run_idx)   # e.g. SHA-256 of the joined string
    rng ← RANDOM(seed = key)
    RETURN rng.INTEGER_BETWEEN(SIM_LATENCY_MS_RANGE[capability])     # inclusive range
```

Notes:

- `STABLE_HASH` must be a content hash. Python's built-in `hash()` of a string is randomised per process, which would
  make latencies differ between runs.
- Latency ranges (per capability) and `TIMEOUT_MS` are illustrative placeholders in `config.py` (D-38). They are
  simulated and should never be reported as real timings. Agents report latency 0; only the injector assigns it.
- A `503` is an **execution** failure (`status = error`). `force_mismatch` is a **business** result (`status = success`).
  The two must never be confused in logs or metrics.

---

## 5. ORCHESTRAI(case): DRAFT

> **DRAFT.** This is a first design for review. It will change after the baselines are measured.

```
ORCHESTRAI(case_view, run_idx = 0) -> FinalResult:
    state ← NEW AgentState(request_id = case_view.case_id, document_type = case_view.document_type,
                           timestamps.created = NOW())
    log   ← AuditLogger(case_view.case_id, "orchestrai", NOW)
    recovery_steps ← 0

    # 1. Context analysis (deterministic, reads CaseView only)
    context ← ANALYSE_CONTEXT(case_view)
        # document_type, jurisdiction, high-risk jurisdiction?, report_language, ocr_quality

    # 2. Decomposition into a task graph
    tasks ← [
        Task("ocr",        capability = ocr,        depends_on = []),
        Task("validation", capability = validation, depends_on = ["ocr"]),
        Task("retrieval",  capability = retrieval,  depends_on = []),            # parallel branch
        Task("kyc",        capability = kyc,        depends_on = ["validation"]),
        Task("risk",       capability = risk,       depends_on = ["kyc"]),
        Task("synthesis",  capability = synthesis,  depends_on = ["risk", "retrieval"]),
    ]
    IF context.report_language ≠ "en":
        tasks.ADD(Task("translation", capability = translation, depends_on = ["synthesis"]))
    # cross-check extraction for conflict detection: trigger rule is an OPEN QUESTION
    IF CROSS_CHECK_ENABLED(context):
        tasks.ADD(Task("ocr_crosscheck", capability = ocr, depends_on = [], required = false))
    state.tasks ← {t.task_id: "pending" FOR t IN tasks};  state.bump("planned")

    # 3. Dependency-aware execution
    WHILE some task is "pending" AND recovery_steps ≤ MAX_RECOVERY_STEPS:
        ready ← tasks whose depends_on are all "done" and that are still "pending"
        IF ready = []: BREAK                                   # blocked: dependency failed
        FOR task IN ready (independent tasks may run in parallel):
            agent  ← SELECT_AGENT(registry, task.capability, context, state)   # primary unless state says otherwise
            result ← FaultInjector(agent, case_view.faults).run(task, state.view(), attempt, run_idx)

            # 4. Monitor: execution check + business signals
            verdict ← MONITOR(result, state, context)
                # status ≠ success                     → EXEC_FAILURE(error_code)
                # output fails schema                   → EXEC_FAILURE(MALFORMED_OUTPUT)
                # confidence < OCR_CONFIDENCE_THRESHOLD → EXEC_FAILURE(LOW_CONFIDENCE)
                # evidence_status = insufficient        → WEAK_RESULT(NO_EVIDENCE)
                # missing_fields ≠ []                   → WEAK_RESULT(MISSING_FIELDS)
                # values differ between extractors      → CONFLICT(field)   (preserve both; never choose)
                #   only outputs that passed this monitor take part; a rejected low-confidence
                #   reading is not a competing value (D-39)
                # identity fail / kyc inconclusive      → SUSPICIOUS
                # otherwise                             → OK
            LOG(..., state_version = state.state_version)

            IF verdict = OK:
                MERGE result.output INTO state;  state.tasks[task] ← "done";  state.bump(task)
            ELSE:
                action ← RECOVERY_MANAGER(task, verdict, state, context)
                recovery_steps ← recovery_steps + 1
                state.recovery_actions.APPEND(action);  state.bump("recovery:" + action.tier)
                LOG(component = "recovery_manager", event = "recovery_action", next_action = action.kind)

    # 5. Synthesis with the shared decision function
    (status, reasons, blocked) ← DECIDE_FINAL_STATUS(FACTS_FROM(state))
    state.final_status ← status;  state.human_review.required ← (status ≠ verified_in_simulation)
    RETURN BUILD_RESULT_FROM_STATE(state, pipeline = "orchestrai", log)


RECOVERY_MANAGER(task, verdict, state, context) -> RecoveryAction:
    attempts ← state.retry_count[task] (default 0)

    # Tier 1: same capability, different agent or a bounded retry
    IF verdict ∈ {EXEC_FAILURE(LOW_CONFIDENCE), EXEC_FAILURE(TIMEOUT), EXEC_FAILURE(MALFORMED_OUTPUT),
                  WEAK_RESULT(NO_EVIDENCE), WEAK_RESULT(MISSING_FIELDS)}
       AND attempts < MAX_ATTEMPTS_PER_TASK AND an untried alternate agent / query exists:
        state.retry_count[task] ← attempts + 1
        mark task "pending" with the next alternate (ocr_fallback, retrieval_alt_query, re-extraction)
        RETURN {tier: 1, kind: "alternate_agent", task, from, to}

    # Tier 2: approved substitute service (only where configured for that capability)
    IF verdict ∈ {EXEC_FAILURE(HTTP_503), EXEC_FAILURE(TIMEOUT)}
       AND task.capability ∈ APPROVED_SUBSTITUTES AND substitute not yet tried:
        mark task "pending" with the substitute (mock_connector_a → mock_connector_b)
        RETURN {tier: 2, kind: "service_substitution", task, from, to}

    # Tier 3: change the plan
    IF verdict ∈ {SUSPICIOUS, CONFLICT}:
        ADD tasks: enhanced consistency checks, retrieval of POLICY-REVIEW-04
        state.human_review.required ← true                     # auto-approval blocked
        IF CONFLICT: record both values in state.errors with code CONFLICT
        RETURN {tier: 3, kind: "replan_enhanced_checks"}
    IF verdict = WEAK_RESULT(MISSING_FIELDS) AND Tier 1 exhausted:
        RETURN {tier: 3, kind: "stop_pending_evidence"}        # decide_final_status → pending_evidence
    # nothing left to try
    mark task "failed" with its error_code;  record in state.errors
    RETURN {tier: 3, kind: "safe_stop", reason: verdict}       # decide_final_status → failed (with reason)
```

Stop conditions (all bounded):

- every task is `done`, or
- a required task is `failed` with no recovery option left (safe stop with a reason), or
- `recovery_steps > MAX_RECOVERY_STEPS`, or
- `retry_count[task] ≥ MAX_ATTEMPTS_PER_TASK` for the task that keeps failing.

Open points in this draft (tracked in [decisions.md](decisions.md)): what triggers the cross-check extraction, how the
"number inconsistency" in CASE-004 is detected, and whether parallel branches actually run concurrently or are only
modelled as independent.
