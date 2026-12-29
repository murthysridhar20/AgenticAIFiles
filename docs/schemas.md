# Schema contract

This document is the human-readable contract for every data object in the prototype. It is written so that a
synthetic-dataset generator can be built from this page alone. The Python models in `src/orchestrai/schemas.py`
(pydantic v2, `extra="forbid"`) must match it exactly. **If the two disagree, fix one and record the change in
[decisions.md](decisions.md).**

Status legend: **stable** = follows directly from the project rules; **proposed** = waiting for agreement between both interns (see the
agreements table in [decisions.md](decisions.md)).

Global rules:

- **Synthetic data only.** Use fictional names, no real Aadhaar/licence numbers and no images.
- Licence numbers must match `^DL-SAMPLE-[A-Z]{2}-\d{6}$`, e.g. `DL-SAMPLE-MH-000123`.
- Dates are ISO `YYYY-MM-DD`. Timestamps are ISO-8601 UTC with a `Z` suffix.
- The test clock is `2026-01-01T00:00:00Z`. "Expired" and "near expiry" are judged against that clock, not today's date.
- Unknown keys are rejected (`extra="forbid"`). Adding a field means updating this document first.
- Every connector is a mock. Its outputs carry the label `(simulated)`.

Contents: [Enums](#1-enums) · [CaseInput](#2-caseinput-one-fixture-file) · [CaseView](#3-caseview) ·
[Task & AgentResult](#4-task-and-agentresult) · [AgentState](#5-agentstate) · [AuditEvent](#6-auditevent) ·
[FinalResult](#7-finalresult) · [Retriever interface](#8-retriever-interface) ·
[Generator checklist](#9-checklist-for-the-dataset-generator) ·
[Rules enforced by the models](#10-rules-enforced-by-the-models) ·
[Baseline 1: synthetic licence images](#11-baseline-1-synthetic-licence-images)

---

## 1. Enums

| Enum | Values | Meaning | Status |
|---|---|---|---|
| `FinalStatus` | `verified_in_simulation` \| `needs_human_review` \| `pending_evidence` \| `failed` | Final outcome of a case | proposed |
| `ExecStatus` | `success` \| `error` \| `low_confidence` \| `invalid_output` | Did the agent **run** properly? | stable |
| `CheckResult` | `pass` \| `fail` \| `warning` \| `unknown` | Result of one validation check | stable |
| `VerifyResult` | `match` \| `mismatch` \| `inconclusive` \| `not_found` \| `unknown` | KYC comparison result | stable |
| `EvidenceStatus` | `found` \| `insufficient` \| `unknown` | Was supporting policy evidence retrieved? | stable |
| `RiskCategory` | `low` \| `medium` \| `high` \| `unknown` | Risk label | stable |
| `ErrorCode` | `TIMEOUT` \| `HTTP_503` \| `MALFORMED_OUTPUT` \| `LOW_CONFIDENCE` \| `NO_EVIDENCE` \| `MISSING_FIELDS` \| `CONFLICT` \| `INTERNAL` \| `OCR_ERROR` \| `NO_TEXT` | Why something did not succeed (`OCR_ERROR`, `NO_TEXT`: real OCR in Baseline 1) | stable |
| `OcrQuality` | `high` \| `medium` \| `low` | Simulated scan quality (input to risk rules) | proposed |
| `ExpectedNextStep` | `approve_in_simulation` \| `human_review` \| `request_evidence` \| `safe_stop` | Ground-truth next step | proposed |

**Execution status is not the same as the business result.** An agent that ran correctly and found a mismatch returns
`status = success` with `output.verification = "mismatch"`. An agent that crashed, timed out or returned garbage
returns a non-success `status`. A KYC mismatch is never reported as a service outage, and an outage is never reported
as a mismatch.

**Mapping to the 3-value status used for metrics** (proposed):

| `FinalStatus` | Metric status |
|---|---|
| `verified_in_simulation` | `completed` |
| `needs_human_review`, `pending_evidence` | `needs_review` |
| `failed` | `failed` |

A source risk label of `elevated` is mapped to `high`.

---

## 2. CaseInput (one fixture file)

One JSON file per case, named `case_NNN.json` (e.g. `tests/fixtures/case_001.json`).

### 2.1 Fields

| Path | Type | Required | Allowed values / format | Notes |
|---|---|---|---|---|
| `case_id` | string | yes | `CASE-NNN` (3+ digits) | Unique across the dataset |
| `request_type` | string | yes | `customer_onboarding` | Only value in v1 |
| `document_type` | string | yes | `DRIVING_LICENCE` | Only value in v1 |
| `jurisdiction` | string | yes | `IN-` + 2 uppercase letters, e.g. `IN-MH` | `IN-XX` is the synthetic high-risk label |
| `report_language` | string | yes | ISO 639-1, e.g. `en` | Only `en` in v1 |
| `applicant_declared.name` | string | yes | fictional name | What the applicant typed |
| `applicant_declared.dob` | string | yes | `YYYY-MM-DD` | |
| `document.ocr_quality` | `OcrQuality` | yes | `high` \| `medium` \| `low` | `low` raises risk to at least medium |
| `document.primary_ocr` | OcrReading \| null | yes (may be null) | see 2.2 | What the primary engine "reads" |
| `document.fallback_ocr` | OcrReading \| null | yes (may be null) | see 2.2 | `null` = no fallback engine output |
| `registry_record` | RegistryRecord \| null | yes (may be null) | see 2.3 | `null` → KYC returns `not_found` |
| `faults` | Faults | yes | see 2.4 | Read only by the fault injector |
| `ground_truth` | GroundTruth | yes | see 2.5 | Never visible to pipelines or agents |

### 2.2 OcrReading

| Field | Type | Required | Notes |
|---|---|---|---|
| `confidence` | float 0.0–1.0 | yes | Below `OCR_CONFIDENCE_THRESHOLD` (0.80, proposed) → agent reports `low_confidence` |
| `fields` | object | yes | Keys below. **Omit** a key to simulate a missing field; an empty string also counts as missing |
| `fields.licence_number` | string | no | `DL-SAMPLE-<STATE>-<6 digits>` (an invalid value can be used on purpose to test the format check) |
| `fields.name` | string | no | |
| `fields.dob` | string | no | `YYYY-MM-DD` |
| `fields.valid_till` | string | no | `YYYY-MM-DD` |
| `fields.address` | string | no | Fictional address |
| `field_confidence` | object `{field: float}` | no | **proposed**: per-field confidence, needed for "one low-confidence field" scenarios such as CASE-004 |

Required fields for validation: `licence_number`, `name`, `dob`, `valid_till`, `address`.

### 2.3 RegistryRecord (what the mock KYC connector "returns")

| Field | Type | Required | Notes |
|---|---|---|---|
| `status` | string | yes | `ACTIVE` \| `SUSPENDED` \| `EXPIRED` (proposed list) |
| `name` | string | yes | |
| `dob` | string | yes | `YYYY-MM-DD` |

Proposed comparison rule for the mock connectors (against the **extracted** document fields):

| Result | When |
|---|---|
| `not_found` | `registry_record` is `null` |
| `mismatch` | a compared field (`name` case-insensitive, `dob`) is present on both sides and differs |
| `inconclusive` | record exists but a compared field is missing on either side, or `status ≠ ACTIVE` |
| `match` | `status = ACTIVE` and `name` + `dob` both equal |

### 2.4 Faults (fault-injection flags)

These flags describe **what goes wrong in the simulation**. Agents never read them; only the `FaultInjector` wrapper
does.

| Flag | Type | Default | Effect when set |
|---|---|---|---|
| `primary_ocr_fail` | bool | `false` | `ocr_primary` returns `status = low_confidence`, `error_code = LOW_CONFIDENCE` |
| `primary_ocr_timeout` | bool | `false` | `ocr_primary` returns `status = error`, `error_code = TIMEOUT` |
| `fallback_ocr_fail` | bool | `false` | `ocr_fallback` returns `status = error` |
| `malformed_output_agent` | string \| null | `null` | That `agent_id` returns `status = invalid_output`, `error_code = MALFORMED_OUTPUT` |
| `verification_service_status` | int | `200` | `503` → `mock_connector_a` returns `error`, `HTTP_503` |
| `substitute_service_status` | int | `200` | `503` → `mock_connector_b` returns `error`, `HTTP_503` |
| `retrieval_empty` | bool | `false` | The **first** retrieval call returns no passages (`evidence_status = insufficient`) |
| `retrieval_always_empty` | bool | `false` | **Every** retrieval call returns no passages, so an alternate query cannot help |
| `force_mismatch` | bool | `false` | KYC returns `mismatch` (business result, still `status = success`) |

Valid `agent_id`s for `malformed_output_agent`: `ocr_primary`, `ocr_fallback`, `validation_rules`,
`retrieval_keyword`, `mock_connector_a`, `mock_connector_b`, `risk_rules`, `synthesis_template`.
Allowed values for the two service-status flags in v1: `200`, `503`.

Low OCR confidence can be produced in two ways: put a confidence below the threshold in `primary_ocr.confidence`
(as CASE-002 does with 0.31), or set `primary_ocr_fail`. Both give the agent status `low_confidence`.

### 2.5 GroundTruth

**Labels are derived by hand from the rules in [pseudocode.md](pseudocode.md) sections 2–3, never by running the
prototype's code.** Otherwise the evaluation would just be checking the code against itself.

| Field | Type | Notes |
|---|---|---|
| `identity_consistent` | bool | Does the document identity agree with the declared identity? |
| `checks.required_fields` | `CheckResult` | |
| `checks.format` | `CheckResult` | |
| `checks.expiry` | `CheckResult` | |
| `checks.identity_consistency` | `CheckResult` | |
| `checks.verification` | `VerifyResult` | |
| `checks.policy_evidence` | `EvidenceStatus` | Expected result **after** correct handling (e.g. CASE-005: `found`) |
| `risk_category` | `RiskCategory` | |
| `expected_final_status` | `FinalStatus` | The **correct** outcome, not the outcome any one pipeline produces |
| `expected_recovery_tiers` | list of int (1–3) | Ordered tiers an ideal orchestrator uses, e.g. `[1]`, `[2]`, `[1, 2, 3]`; `[]` = none (proposed format) |
| `expected_next_step` | `ExpectedNextStep` | |
| `notes` | string | Explains which rule produced each label |

### 2.6 Example: CASE-001 (happy path)

```json
{
  "case_id": "CASE-001",
  "request_type": "customer_onboarding",
  "document_type": "DRIVING_LICENCE",
  "jurisdiction": "IN-MH",
  "report_language": "en",
  "applicant_declared": { "name": "Asha Example", "dob": "1994-06-12" },
  "document": {
    "ocr_quality": "high",
    "primary_ocr": {
      "confidence": 0.98,
      "fields": {
        "licence_number": "DL-SAMPLE-MH-000123",
        "name": "Asha Example",
        "dob": "1994-06-12",
        "valid_till": "2030-06-11",
        "address": "10 Sample Road, Example City"
      }
    },
    "fallback_ocr": null
  },
  "registry_record": { "status": "ACTIVE", "name": "Asha Example", "dob": "1994-06-12" },
  "faults": {
    "primary_ocr_fail": false,
    "primary_ocr_timeout": false,
    "fallback_ocr_fail": false,
    "malformed_output_agent": null,
    "verification_service_status": 200,
    "substitute_service_status": 200,
    "retrieval_empty": false,
    "force_mismatch": false
  },
  "ground_truth": {
    "identity_consistent": true,
    "checks": {
      "required_fields": "pass",
      "format": "pass",
      "expiry": "pass",
      "identity_consistency": "pass",
      "verification": "match",
      "policy_evidence": "found"
    },
    "risk_category": "low",
    "expected_final_status": "verified_in_simulation",
    "expected_recovery_tiers": [],
    "expected_next_step": "approve_in_simulation",
    "notes": "Scenario 1 happy path"
  }
}
```

### 2.7 Example: a fault case (service substitution, CASE-003 pattern)

The fixture is identical to CASE-001 except for these parts:

```json
{
  "case_id": "CASE-003",
  "faults": { "...": "all defaults except:", "verification_service_status": 503, "substitute_service_status": 200 },
  "ground_truth": {
    "expected_final_status": "verified_in_simulation",
    "expected_recovery_tiers": [2],
    "expected_next_step": "approve_in_simulation",
    "notes": "Connector A outage (execution failure); approved substitute B returns match"
  }
}
```

(Shown as a partial object for brevity. Real fixture files must contain every field.)

---

## 3. CaseView

`CaseView` = `CaseInput` **without `ground_truth`**. Pipelines and agents receive only a `CaseView`. The `faults`
object stays on the view so the `FaultInjector` can read it, but pipeline and agent code must never read it.

---

## 4. Task and AgentResult

### 4.1 Task

| Field | Type | Notes |
|---|---|---|
| `task_id` | string | e.g. `extract`, `kyc_checks.verify`, `ocr` |
| `capability` | string | `ocr` \| `validation` \| `retrieval` \| `kyc` \| `risk` \| `synthesis` (`translation` reserved) |
| `inputs` | object | Case data that capability needs, picked from the `CaseView` (never `faults` or `ground_truth`). Outputs of earlier steps are passed separately in the run context |
| `depends_on` | list of string | `task_id`s that must finish first |
| `max_attempts` | int, 1 ≤ n ≤ `MAX_ATTEMPTS_PER_TASK` | Default `1`; Sequential uses `1` |

### 4.2 AgentResult

| Field | Type | Notes |
|---|---|---|
| `agent_id` | string | e.g. `ocr_primary` |
| `capability` | string | |
| `status` | `ExecStatus` | Execution status only |
| `output` | object | Business result; keys per capability below |
| `confidence` | float \| null | |
| `error_code` | `ErrorCode` \| null | Required when `status ≠ success`; must be `null` when `status = success` |
| `detail` | string \| null | Short note, mainly for non-success results (e.g. `no fallback engine output`) |
| `simulated_latency_ms` | int ≥ 0 | Default 0. Assigned by the FaultInjector from a seeded RNG; nothing actually sleeps |
| `calls` | int ≥ 1 | Number of underlying calls this result represents |

Agents **must not raise** for expected failures. They return an `AgentResult` with a non-success status instead.

### 4.3 `output` keys per capability

The keys are **unique across capabilities** because the Sequential baseline merges every output into one flat dict.

| Capability | Agents | `output` keys |
|---|---|---|
| `ocr` | `ocr_primary`, `ocr_fallback`, `ocr_docling` (Baseline 1) | `ocr_fields` (object), `ocr_confidence` (float, or null when the engine gives no score), `ocr_engine` (`primary` \| `fallback` \| `docling`) |
| `validation` | `validation_rules` | `checks` (`{required_fields, format, expiry, identity_consistency}` → `CheckResult`), `validation_errors` (list of str), `missing_fields` (list of str) |
| `retrieval` | `retrieval_keyword` (stub), `retrieval_alt_query` (later), vector retriever (later) | `evidence` (list of `Evidence`), `evidence_status` (`EvidenceStatus`) |
| `kyc` | `mock_connector_a`, `mock_connector_b` | `verification` (`VerifyResult`), `verification_source` (e.g. `"mock_connector_a (simulated)"`), `verification_mismatches` (list of field names) |
| `risk` | `risk_rules` | `risk_category` (`RiskCategory`), `risk_reasons` (list of str) |
| `synthesis` | `synthesis_template` | `final_status`, `status_reasons`, `automatic_approval_blocked`, `final_summary` |

### 4.4 Example AgentResult (connector outage vs. business mismatch)

```json
{ "agent_id": "mock_connector_a", "capability": "kyc", "status": "error", "output": {},
  "confidence": null, "error_code": "HTTP_503", "simulated_latency_ms": 1200, "calls": 1 }
```
```json
{ "agent_id": "mock_connector_a", "capability": "kyc", "status": "success",
  "output": { "verification": "mismatch", "verification_source": "mock_connector_a (simulated)",
              "verification_mismatches": ["name"] },
  "confidence": null, "error_code": null, "simulated_latency_ms": 1200, "calls": 1 }
```

(Latency values in examples are illustrative placeholders, not measurements.)

---

## 5. AgentState

The central, versioned state that OrchestrAI uses. The Sequential baseline does **not** use it (it passes a flat dict).

| Field | Type | Notes |
|---|---|---|
| `request_id` | string | = `case_id` |
| `state_version` | int | Starts at 0; `bump(reason)` increments it and sets `timestamps.updated` |
| `document_type` | string | |
| `tasks` | `{task_id: "pending" \| "running" \| "done" \| "failed" \| "skipped"}` | |
| `extracted_fields` | object | Accepted field values. When extractors conflict, nothing is chosen (see `errors`) |
| `confidence` | `{source: float}` | e.g. `{"ocr_primary": 0.31, "ocr_fallback": 0.91}` |
| `validation_errors` | list of str | |
| `missing_fields` | list of str | |
| `checks` | `ValidationChecks` \| null | `null` until validation has run |
| `evidence` | list of `Evidence` | |
| `evidence_status` | `EvidenceStatus` | starts at `unknown` |
| `verification` | `{status, source, mismatches}` | `status` starts at `not_started` (state-only value), then a `VerifyResult` |
| `risk` | `{category: RiskCategory, reasons: [str]}` | starts at `unknown` |
| `errors` | list of `{task_id, agent_id, error_code, detail}` | `detail` is an object; for `CONFLICT` it keeps **every** value seen, e.g. `{"ocr_primary": "2030-06-11", "ocr_fallback": "2028-06-11"}` |
| `recovery_actions` | list of `{tier, kind, task_id, from_agent, to_agent, reason}` | |
| `retry_count` | `{task_id: int}` | |
| `human_review` | `{required: bool, decision: str \| null, reason: str \| null}` | |
| `audit_events` | list of `AuditEvent` | |
| `timestamps` | `{created, updated}` | UTC |
| `final_status` | `FinalStatus` or `in_progress` | `in_progress` exists only in state |

Initial value:

```json
{
  "request_id": "CASE-001",
  "state_version": 0,
  "document_type": "DRIVING_LICENCE",
  "tasks": { "ocr": "pending", "validation": "pending", "retrieval": "pending",
             "kyc": "pending", "risk": "pending", "synthesis": "pending" },
  "extracted_fields": {},
  "confidence": {},
  "validation_errors": [],
  "missing_fields": [],
  "checks": null,
  "evidence": [],
  "evidence_status": "unknown",
  "verification": { "status": "not_started", "source": null, "mismatches": [] },
  "risk": { "category": "unknown", "reasons": [] },
  "errors": [],
  "recovery_actions": [],
  "retry_count": {},
  "human_review": { "required": false, "decision": null, "reason": null },
  "audit_events": [],
  "timestamps": { "created": null, "updated": null },
  "final_status": "in_progress"
}
```

---

## 6. AuditEvent

One JSON object per line (JSONL, UTF-8, `\n` line endings), written to
`results/runs/<pipeline>/<case_id>.audit.jsonl`. Events are produced by `audit.AuditLogger`; `event_id`
counts from 1 per run, and a rejected event does not use up an id.

| Field | Type | Notes |
|---|---|---|
| `request_id` | string | |
| `pipeline` | `sequential` \| `rule_based` \| `orchestrai` | |
| `event_id` | int | Auto-increments from 1 within a run |
| `timestamp` | string | UTC from the injectable clock |
| `component` | string | e.g. `extract`, `verification_connector`, `monitor`, `recovery_manager`, `pipeline` |
| `agent_id` | string \| null | |
| `event` | string (enforced vocabulary) | proposed list; adding a value means updating the code too: `step_started`, `step_completed`, `step_failed`, `service_unavailable`, `rule_fired`, `recovery_action`, `conflict_detected`, `human_review_required`, `final_decision`, `unhandled_exception` |
| `status` | string | |
| `reason_code` | `ErrorCode` \| null | |
| `attempt` | int ≥ 1 | |
| `latency_ms` | int | Simulated |
| `state_version` | int \| null | `null` for pipelines without `AgentState` |
| `next_action` | string \| null | e.g. `continue`, `stop`, `fallback`, `substitute`, `replan`, `human_review` |
| `input_summary` | string \| null | Field **names** only, e.g. `fields=[name,dob]`. Never values. When the logger is given a mapping or list it records only the names; free text is cut to `AUDIT_SUMMARY_MAX_CHARS` (120) |
| `output_summary` | string \| null | Same rule |

Example:

```json
{ "request_id": "CASE-003", "pipeline": "sequential", "event_id": 7,
  "timestamp": "2026-01-01T00:00:00Z", "component": "verification_connector",
  "agent_id": "mock_connector_a", "event": "service_unavailable", "status": "failed",
  "reason_code": "HTTP_503", "attempt": 1, "latency_ms": 1200,
  "state_version": null, "next_action": "stop",
  "input_summary": "fields=[name,dob,licence_number]", "output_summary": null }
```

---

## 7. FinalResult

One per pipeline per case, written to `results/runs/<pipeline>/<case_id>.json`.

| Field | Type | Notes |
|---|---|---|
| `request_id` | string | |
| `pipeline` | string | |
| `final_status` | `FinalStatus` | From the shared `decide_final_status` |
| `status_reasons` | list of str | Empty only for `verified_in_simulation` |
| `extracted_fields` | object | |
| `ocr` | `{agent_id, status, confidence}` | Which extractor's output was used |
| `checks` | `{required_fields, format, expiry, identity_consistency, verification, policy_evidence}` | Same keys as `ground_truth.checks` |
| `verification` | `{status, source}` | `source` always ends with `(simulated)` |
| `risk` | `{category, reasons}` | |
| `evidence` | list of `Evidence` | |
| `tasks_completed` | list of capability names | |
| `recovery_actions` | list | Always `[]` for Sequential |
| `human_review` | `{required, decision}` | |
| `automatic_approval_blocked` | bool | `true` for every status except `verified_in_simulation` |
| `final_summary` | string | Must state that the result is simulated and is not a real identity check |
| `audit` | `{events, elapsed_ms_wall, elapsed_ms_simulated, agent_calls}` | |
| `crashed` | bool | proposed: `true` only if an unexpected exception was caught. Used for benchmarking |

Example:

```json
{
  "request_id": "CASE-001",
  "pipeline": "sequential",
  "final_status": "verified_in_simulation",
  "status_reasons": [],
  "extracted_fields": { "licence_number": "DL-SAMPLE-MH-000123", "name": "Asha Example",
                        "dob": "1994-06-12", "valid_till": "2030-06-11",
                        "address": "10 Sample Road, Example City" },
  "ocr": { "agent_id": "ocr_primary", "status": "success", "confidence": 0.98 },
  "checks": { "required_fields": "pass", "format": "pass", "expiry": "pass",
              "identity_consistency": "pass", "verification": "match", "policy_evidence": "found" },
  "verification": { "status": "match", "source": "mock_connector_a (simulated)" },
  "risk": { "category": "low", "reasons": [] },
  "evidence": [ { "source_id": "POLICY-DL-01", "snippet": "...", "score": 0.0, "method": "keyword" } ],
  "tasks_completed": ["ocr", "validation", "retrieval", "kyc", "risk", "synthesis"],
  "recovery_actions": [],
  "human_review": { "required": false, "decision": null },
  "automatic_approval_blocked": false,
  "final_summary": "Simulated verification only; not a real identity check. ...",
  "audit": { "events": [], "elapsed_ms_wall": 0, "elapsed_ms_simulated": 0, "agent_calls": 6 },
  "crashed": false
}
```

(Zeros and `"..."` are placeholders that show the shape. They are not measured values.)

---

## 8. Retriever interface

This is the interface for swapping in a different retriever. The keyword stub ships first, and an embedding-based
retriever can replace it later without any pipeline changes.

```
retrieve(query: str, k: int) -> list[Evidence]

Evidence {
  source_id: str     # policy ID, format POLICY-XX-NN, e.g. POLICY-DL-01
  snippet:   str     # short excerpt from the policy document
  score:     float   # retriever-specific relevance score; higher = more relevant
  method:    str     # e.g. "keyword", "embedding"
}
```

- Corpus location: `data/policies/`. One markdown file per policy, whose **first line is the policy ID**.
- Policy IDs in v1: `POLICY-DL-01` (required fields, expiry), `POLICY-KYC-02` (verification must match an active
  record), `POLICY-RISK-03` (sample risk rules, `IN-XX`), `POLICY-REVIEW-04` (when human review is mandatory).
- An empty list is a valid answer. The retrieval agent turns it into `evidence_status = insufficient`. It is not an
  error.
- Scores from different methods are not comparable with each other.

---

## 9. Checklist for the dataset generator

- [ ] Every file validates against section 2 (all fields present, no extra keys).
- [ ] `case_id`s are unique; licence numbers match `DL-SAMPLE-<STATE>-<6 digits>` unless a format failure is intended
      (and labelled as such in `notes`).
- [ ] Names and addresses are fictional and clearly synthetic.
- [ ] `ground_truth` is derived from the rules by hand or by an **independent** rule implementation, not by running the
      prototype's pipelines.
- [ ] `notes` explains which rule produced each label.
- [ ] Fault flags describe execution faults. Business outcomes (expired, mismatch, missing fields) are encoded in the
      **data** (`document`, `registry_record`, `applicant_declared`), with `force_mismatch` as the only exception.
- [ ] Dates are judged against the test clock `2026-01-01T00:00:00Z`.

---

## 10. Rules enforced by the models

`src/orchestrai/schemas.py` rejects data that breaks these rules, so a bad fixture or a bad agent output fails as soon
as it is loaded.

| Object | Rule |
|---|---|
| all | Unknown keys are rejected. Assigning a wrong value to an existing object is rejected too |
| `CaseInput` | `case_id` matches `CASE-NNN`; `jurisdiction` matches `IN-XX`; `report_language` is two lowercase letters |
| `CaseInput` | `applicant_declared.dob` and `registry_record.dob` must be **real** dates (`1994-02-30` is rejected) |
| `CaseInput` | OCR `fields` are **not** format-checked when loaded: a bad licence number or date must reach the validation rules so the `format` check can fail |
| `CaseInput` | `document.primary_ocr`, `document.fallback_ocr` and `registry_record` must be present, but may be `null` |
| `CaseInput` | `faults` keys may be omitted; omitted keys take the defaults in section 2.4 |
| `CaseView` | Has no `ground_truth` field. A `CaseInput` is **not** a `CaseView`, so passing one by mistake is a type error |
| `Task` | `max_attempts` ≤ `MAX_ATTEMPTS_PER_TASK` |
| `AgentResult` | `error_code` present ⇔ `status ≠ success` |
| `Evidence` | `source_id` matches `POLICY-<LETTERS>-<2 digits>` |
| KYC output / `verification.source` | Must end with `(simulated)` |
| `AuditEvent` / `AgentState` timestamps | Must be timezone-aware; stored and written in UTC (`...Z`) |
| `FinalResult` / synthesis output | `status_reasons` is empty **only** for `verified_in_simulation` |
| `FinalResult` / synthesis output | `automatic_approval_blocked = true` for every status except `verified_in_simulation` |
| `FinalResult` / synthesis output | `final_summary` must contain the word "simulated" |
| `FinalResult` | `crashed = true` requires `final_status = failed` |

The JSON examples in this document and the enum table in section 1 are checked against the models by
`tests/test_schemas.py`. If you edit an example or an enum here, run `pytest -q`.

---

## 11. Baseline 1: synthetic licence images

Baseline 1 runs **only OCR → validation** on synthetic driving-licence images. Its data has its own small
models so that agents receive nothing but an image reference.

### 11.1 Manifest (`data/synthetic/baseline1/manifest.jsonl`)

One `DocumentCase` per line.

| Path | Type | Notes |
|---|---|---|
| `case_id` | string | `B1-NNN`; assigned after shuffling, so it does not reveal the category |
| `document_type` | `DRIVING_LICENCE` | |
| `image.path` | string | Relative to the manifest's folder, e.g. `images/B1-001.png` |
| `image.sha256` | 64 hex chars | Checked on load; a changed image is refused |
| `ground_truth.split` | `dev` \| `eval` | 20 development images (may be inspected) and 80 held-out images (may not) |
| `ground_truth.category` | `valid` \| `missing_fields` \| `malformed` \| `expired` \| `ocr_challenge` \| `multiple_issues` | Mix: 50 / 15 / 10 / 10 / 10 / 5 |
| `ground_truth.issues` | list of string | The defects deliberately put into the image, e.g. `missing:address`, `malformed:dob`, `expired`, `future_dob`, `blur`, `rotation`, `low_contrast`, `confusable` |
| `ground_truth.expected_fields` | `OcrFields` | What a perfect reader would extract (`null` = not on the document) |
| `ground_truth.expected_checks` | `DocumentChecks` | See 11.2 |
| `ground_truth.expected_final_status` | `FinalStatus` | See 11.2 |
| `ground_truth.notes` | string | How the labels follow from the issues |

`DocumentCaseView` is the same object **without `ground_truth`**. The pipeline receives only the view.

### 11.2 Checks and decision

`DocumentChecks` (each a `CheckResult`): `required_fields`, `licence_format`, `date_format`, `dob_not_future`,
`expiry`. A check whose inputs are missing or unreadable is `unknown`, never `pass`.

Decision (`rules.decide_baseline1_status`, first match wins):

1. OCR could not process the image or returned no usable text → `failed`
2. A required field is missing → `pending_evidence`
3. A value is malformed, the licence is expired, the DOB is in the future, a check is unknown, or OCR
   confidence is low → `needs_human_review`
4. Otherwise → `verified_in_simulation` (meaning: the document passed OCR and validation; KYC, policy and risk
   were **not run**)

### 11.3 Example manifest line

```json
{
  "case_id": "B1-011",
  "document_type": "DRIVING_LICENCE",
  "image": { "path": "images/B1-011.png",
             "sha256": "0000000000000000000000000000000000000000000000000000000000000000" },
  "ground_truth": {
    "split": "dev",
    "category": "valid",
    "issues": [],
    "expected_fields": { "licence_number": "DL-SAMPLE-KA-872000", "name": "Sneha Testcase",
                         "dob": "1996-12-27", "valid_till": "2029-11-05",
                         "address": "178 Placeholder Street, Testville" },
    "expected_checks": { "required_fields": "pass", "licence_format": "pass", "date_format": "pass",
                         "dob_not_future": "pass", "expiry": "pass" },
    "expected_final_status": "verified_in_simulation",
    "notes": "Category valid; deliberate issues: none."
  }
}
```

(The hash is a placeholder in this example; the real manifest holds each image's actual SHA-256.)

### 11.4 `Baseline1Result`

Like `FinalResult`, but for the two-step scope: `final_status`, `status_reasons`, `extracted_fields`,
`ocr` (`agent_id`, `status`, `confidence`, `error_code`, `detail`), `checks` (`DocumentChecks`, or `null` when
validation never ran), `missing_fields`, `tasks_completed`, `tasks_not_in_scope` (always retrieval, kyc, risk,
synthesis), `automatic_approval_blocked`, `final_summary` (always says it is simulated and names the scope),
`audit` and `crashed`. It enforces the same decision invariants as `FinalResult`, plus: no `verified` result
without checks, and no task both completed and out of scope.

