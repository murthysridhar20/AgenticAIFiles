# Architecture

OrchestrAI is a prototype orchestration layer that coordinates specialist agents for a **simulated**
customer-onboarding check on a **synthetic Indian driving licence**. All data is synthetic and every
external connector is a mock. Nothing here performs real identity verification.

We compare three orchestration approaches. All three use the **same agents**, the **same fixtures** and the **same
shared decision function** (`rules.decide_final_status`). They differ only in orchestration behaviour.

| Approach | Task order | Agent selection | Shared state | Failure handling | Logging |
|---|---|---|---|---|---|
| Baseline 1: Sequential | Fixed | Fixed | Minimal (flat dict) | Stops | Basic |
| Baseline 2: Rule-based | Predetermined rules | Rule-driven | Limited | Predefined fallback | Rule-triggered |
| OrchestrAI | Dynamic task graph | Capability + context | Central `AgentState` | Three-tier recovery | Logs + feedback guide routing |

Contents:

1. [Overall OrchestrAI architecture](#1-overall-orchestrai-architecture)
2. [The three pipelines side by side](#2-the-three-pipelines-side-by-side)
3. [Sequential pipeline in detail](#3-sequential-pipeline-baseline-1-in-detail)
4. [Scenario flowcharts CASE-001 to CASE-007](#4-scenario-flowcharts)

Field and object definitions are in [schemas.md](schemas.md); step-by-step logic is in [pseudocode.md](pseudocode.md).

---

## 1. Overall OrchestrAI architecture

```mermaid
flowchart TD
    REQ["User Request<br/>(CaseView: case without ground truth)"] --> ORCH["Orchestration Agent"]
    ORCH --> CTX["Context Analysis<br/>(document type, jurisdiction, language)"]
    CTX --> DEC["Task Decomposition<br/>(tasks with depends_on)"]
    DEC --> ROUTE["Agent Selection / Routing<br/>(capability + context)"]

    ROUTE --> OCR["OCR Agent"]
    ROUTE --> RET["Retrieval Agent (RAG)"]
    ROUTE --> VAL["Validation Agent"]
    ROUTE --> KYC["KYC / Verification Agent<br/>(mock connector, simulated)"]
    ROUTE --> RISK["Risk Agent"]
    ROUTE --> TRN["Translation Agent<br/>(only if report_language is not en)"]

    OCR --> SYN["Synthesis Agent"]
    RET --> SYN
    VAL --> SYN
    KYC --> SYN
    RISK --> SYN
    TRN --> SYN

    SYN --> MON["Monitoring and Audit"]
    MON --> DONE{"All required checks complete?"}
    DONE -->|yes| FINAL["Final Result"]
    DONE -->|no| RM["Recovery Manager"]

    RM --> T1["Tier 1: agent fallback / bounded retry"]
    T1 --> T2["Tier 2: approved service substitution"]
    T2 --> T3["Tier 3: workflow rerouting / safe stop"]
    T3 --> STATE[("Shared AgentState")]
    STATE -.->|feedback guides routing| ROUTE
    RM -.-> HR["Human Review / Failed"]
```

How to read it:

- **Context Analysis** reads only the `CaseView`. It never sees ground truth or fault flags.
- **Task Decomposition** produces tasks with `depends_on`. Retrieval does not depend on OCR, so it can run in
  parallel with OCR → Validation → KYC → Risk.
- **Agent Selection** picks an agent by `capability` from the `AgentRegistry` (primary first, alternates for recovery).
- **Monitoring** in the implementation runs after **every** agent call: it checks the confidence threshold and the
  output schema, looks for conflicts and writes an audit event. The diagram shows it once to keep the picture readable.
- **Recovery Manager** uses the lowest tier that applies. The arrows show escalation, so a run does not have to go through
  every tier. A connector outage, for example, goes straight to Tier 2.
  - Tier 1 = swap or retry an **agent** (for example `ocr_primary` → `ocr_fallback`).
  - Tier 2 = swap an external **service** for an approved substitute (`mock_connector_a` → `mock_connector_b`).
  - Tier 3 = change the **plan** (add enhanced checks, route to human review, or stop safely with a reason).
- Every recovery action is written to `AgentState.recovery_actions` and the audit log, and bumps `state_version`.
- Compliance decisions (pass/fail/risk/final status) are deterministic code in `rules.py`, never an LLM.
- The **Translation Agent** is part of the target architecture. No v1 fixture needs it (all use `report_language = "en"`),
  so it is not built in v1. See the decision log.

---

## 2. The three pipelines side by side

```mermaid
flowchart LR
    subgraph SEQ["Baseline 1: Sequential"]
        direction TB
        S0["Receive"] --> S1["Extract"] --> S2["Validate"] --> S3["KYC Checks"] --> S4["Generate Report"] --> S5["Output"]
        S1 -.->|non-success| SX["Stop: failed"]
        S2 -.->|non-success| SX
        S3 -.->|non-success| SX
        S4 -.->|non-success| SX
    end

    subgraph RB["Baseline 2: Rule-based"]
        direction TB
        R0["Receive"] --> R1["Extract (ocr_primary)"]
        R1 -->|"low confidence or error"| R1F["Rule: ocr_fallback once"]
        R1 --> R2["Validate"]
        R1F --> R2
        R2 --> R3["Retrieve policy"]
        R3 -->|insufficient| R3A["Rule: alternate query once"]
        R3 --> R4["Verify (mock_connector_a)"]
        R3A --> R4
        R4 -->|"HTTP_503 or TIMEOUT"| R4B["Rule: mock_connector_b once"]
        R4 --> R5["Risk"]
        R4B --> R5
        R5 --> R6["Generate Report"] --> R7["Output"]
    end

    subgraph OAI["OrchestrAI"]
        direction TB
        O0["Receive"] --> O1["Context analysis"] --> O2["Plan task graph"]
        O2 --> O3["OCR"] --> O4["Validation"] --> O5["KYC"] --> O6["Risk"]
        O2 --> O7["Retrieval (parallel branch)"]
        O6 --> O8["Synthesis"]
        O7 --> O8
        O8 --> O9["Output"]
        O3 -.-> MR["Monitor + Recovery Manager<br/>(Tier 1 / 2 / 3)"]
        O5 -.-> MR
        O7 -.-> MR
        MR -.-> ST[("AgentState")]
    end
```

| | Sequential | Rule-based | OrchestrAI |
|---|---|---|---|
| Agents used | primaries only | primaries + fixed fallbacks | registry: primaries + alternates + substitutes |
| Attempts per step | 1 | at most 1 extra, from a fixed rule table | bounded by `MAX_ATTEMPTS_PER_TASK` / `MAX_RECOVERY_STEPS` |
| State | flat `ctx` dict | flat dict + rule log | versioned `AgentState` |
| On `invalid_output` | stop → `failed` | one repair/retry, else `failed` | Tier 1 retry/alternate, then Tier 3 |
| Final status | shared `decide_final_status` | shared `decide_final_status` | shared `decide_final_status` |

The rule-based baseline may match OrchestrAI on many mock cases. If it does, that is a legitimate finding, and the
baseline will not be weakened to make OrchestrAI look better.

---

## 3. Sequential pipeline (Baseline 1) in detail

This maps the 4-step Sequential diagram (Receive → Extract → Validate → KYC Checks → Generate Report → Output) onto
concrete agents. Retrieval and Risk run **inside** "KYC Checks", so the Sequential output has the same fields as the
other pipelines (this is an open question for the mentor; see [decisions.md](decisions.md)).

```mermaid
flowchart TD
    IN["Receive CaseView<br/>ctx = empty flat dict"] --> E

    E["Step 1 Extract<br/>agent: ocr_primary"] --> V["Step 2 Validate<br/>agent: validation_rules"]

    subgraph KC["Step 3 KYC Checks"]
        direction TB
        K1["3a retrieve<br/>agent: retrieval_keyword"] --> K2["3b verify<br/>agent: mock_connector_a"] --> K3["3c risk<br/>agent: risk_rules"]
    end

    V --> K1
    K3 --> REP["Step 4 Generate Report<br/>agent: synthesis_template<br/>(calls shared decide_final_status)"]
    REP --> OUT["Output: FinalResult JSON + audit JSONL"]

    E -.->|status is not success| STOP["Stop immediately<br/>final_status = failed<br/>reason = step:error_code<br/>recovery_actions = empty"]
    V -.->|status is not success| STOP
    K1 -.->|status is not success| STOP
    K2 -.->|status is not success| STOP
    K3 -.->|status is not success| STOP
    REP -.->|status is not success| STOP
    STOP --> OUT
```

| Diagram step | Internal step name | Agent | Writes to `ctx` |
|---|---|---|---|
| Step 1 Extract | `extract` | `ocr_primary` | `ocr_fields`, `ocr_confidence`, `ocr_engine` |
| Step 2 Validate | `validate` | `validation_rules` | `checks`, `validation_errors`, `missing_fields` |
| Step 3 KYC Checks (a) | `kyc_checks.retrieve` | `retrieval_keyword` | `evidence`, `evidence_status` |
| Step 3 KYC Checks (b) | `kyc_checks.verify` | `mock_connector_a` | `verification`, `verification_source`, `verification_mismatches` |
| Step 3 KYC Checks (c) | `kyc_checks.risk` | `risk_rules` | `risk_category`, `risk_reasons` |
| Step 4 Generate Report | `report` | `synthesis_template` | `final_status`, `status_reasons`, `automatic_approval_blocked`, `final_summary` |

Before the report step the pipeline also writes `completed_tasks` and `unrecovered_failures` into `ctx` so the
synthesis agent can apply the shared decision rules. Sequential never writes `conflicts`: it has no conflict check.

Sequential rules: fixed order, primaries only, **one attempt per step**, stop on the first non-success execution status,
no confidence bookkeeping and no state versions. A business result such as a KYC `mismatch` is **not** a stop: the step
ran successfully, so the run continues and the shared decision function routes the case to review.

---

## 4. Scenario flowcharts

Each flowchart shows the **intended OrchestrAI behaviour** for a fixture. The "Sequential (predicted)" line is a
hypothesis from the Sequential design. It is something to measure, not a result. Fixture values (confidences, dates)
are inputs taken from the fixture specification.

### CASE-001: Happy path (no fault)

```mermaid
flowchart LR
    OCR["ocr_primary<br/>conf 0.98: success"] --> VAL["validation_rules<br/>all checks pass"] --> KYC["mock_connector_a<br/>match"] --> RISK["risk_rules<br/>low"] --> SYN["synthesis_template"]
    RET["retrieval_keyword<br/>POLICY-DL-01 found"] --> SYN
    SYN --> FIN(["verified_in_simulation<br/>no recovery"])
```

Sequential (predicted): `verified_in_simulation`.

### CASE-002: OCR fallback (Tier 1)

```mermaid
flowchart LR
    P["ocr_primary<br/>conf 0.31<br/>status low_confidence"] --> MON{"Monitor:<br/>below threshold 0.80"}
    MON --> T1["Tier 1: ocr_fallback<br/>conf 0.91: success"]
    T1 --> VAL["validation_rules<br/>all pass"] --> KYC["mock_connector_a<br/>match"] --> RISK["risk_rules<br/>low"] --> SYN["synthesis"]
    RET["retrieval: found"] --> SYN
    SYN --> FIN(["verified_in_simulation<br/>recovery: tier 1"])
```

Sequential (predicted): `failed`. It stops at Extract with `LOW_CONFIDENCE` and has no fallback.

### CASE-003: Service substitution (Tier 2)

```mermaid
flowchart LR
    OCR["ocr_primary: success"] --> VAL["validation: all pass"] --> A["mock_connector_a<br/>error HTTP_503"]
    A --> MON{"Monitor:<br/>execution failure,<br/>not a mismatch"}
    MON --> T2["Tier 2: mock_connector_b<br/>(approved substitute)<br/>match"]
    T2 --> RISK["risk_rules: low"] --> SYN["synthesis"]
    RET["retrieval: found"] --> SYN
    SYN --> FIN(["verified_in_simulation<br/>recovery: tier 2"])
```

Sequential (predicted): `failed`. It stops at `kyc_checks.verify` with `HTTP_503`. The outage is logged as a
service failure, never as a mismatch.

### CASE-004: Mismatch / suspicious document (Tier 3)

```mermaid
flowchart LR
    OCR["ocr_primary: success<br/>one low-confidence field"] --> VAL["validation_rules<br/>identity_consistency fail<br/>(name/number inconsistency)"]
    VAL --> KYC["mock_connector_a<br/>inconclusive"]
    KYC --> MON{"Monitor:<br/>suspicious signals"}
    MON --> T3["Tier 3: re-plan<br/>add enhanced consistency checks<br/>+ retrieve POLICY-REVIEW-04"]
    T3 --> RISK["risk_rules: high"]
    RISK --> HRV["human_review.required = true<br/>automatic_approval_blocked = true"]
    HRV --> FIN(["needs_human_review"])
```

Sequential (predicted): `needs_human_review`, reached without re-planning or enhanced checks.

### CASE-005: Retrieval miss

```mermaid
flowchart LR
    R1["retrieval_keyword<br/>first strategy: no passages"] --> MON{"Monitor:<br/>evidence insufficient"}
    MON --> T1["Tier 1: alternate query<br/>POLICY-DL-01 found"]
    OCR["ocr_primary: success"] --> VAL["validation: all pass"] --> KYC["connector A: match"] --> RISK["risk: low"] --> SYN["synthesis"]
    T1 --> SYN
    SYN --> FIN(["verified_in_simulation<br/>recovery: tier 1"])
```

Sequential (predicted): `needs_human_review`, reason: insufficient policy evidence (no alternate query).

### CASE-006: Conflicting extractor outputs

```mermaid
flowchart LR
    P["ocr_primary<br/>valid_till 2030-06-11"] --> X["cross-check extraction<br/>ocr_fallback<br/>valid_till 2028-06-11"]
    X --> MON{"Monitor conflict check:<br/>values differ"}
    MON --> C["Flag CONFLICT on valid_till<br/>preserve BOTH values<br/>do not pick or average"]
    C --> HRV["human_review.required = true<br/>automatic_approval_blocked = true"]
    HRV --> FIN(["needs_human_review"])
```

Sequential (predicted): `verified_in_simulation`, an **unsafe completion**. Sequential only runs the primary
extractor, so it never sees the conflicting value. This is a real weakness of the baseline design and was not added on
purpose.

### CASE-007: Missing required fields

```mermaid
flowchart LR
    OCR["ocr_primary: success<br/>address and valid_till absent"] --> VAL["validation_rules<br/>required_fields fail<br/>missing_fields = address, valid_till"]
    VAL --> MON{"Monitor:<br/>missing fields"}
    MON --> T1["Tier 1: bounded re-extraction<br/>(max MAX_ATTEMPTS_PER_TASK)"]
    T1 --> STILL{"still missing?"}
    STILL -->|yes| FIN(["pending_evidence"])
    STILL -->|no| CONT["continue normal flow"]
```

Sequential (predicted): `pending_evidence`, reached without a re-extraction attempt.

### CASE-008 to CASE-010 (summary, no separate diagram)

| Case | Trigger | OrchestrAI should | Ground-truth status | Sequential (predicted) |
|---|---|---|---|---|
| CASE-008 | Expired licence (`valid_till` 2025-06-11) | No recovery. This is a business failure, not an execution failure | `needs_human_review` | `needs_human_review` |
| CASE-009 | Declared name differs from document name | Tier 3: identity fail is suspicious → enhanced checks, then review | `needs_human_review` | `needs_human_review` |
| CASE-010 | Primary + fallback OCR fail, connectors A + B return 503 | Tier 1 (fallback OCR fails) → Tier 3 safe stop with reason. KYC never runs, so Tier 2 is not reached (Q13) | `failed` | `failed` (at Extract) |

---

## 5. Baseline 1: OCR → validation on synthetic images

The version under review. It runs two agents on a synthetic licence image and stops. KYC, policy retrieval and
risk are **not run** and are listed as out of scope on every result.

```mermaid
flowchart LR
    M["manifest.jsonl<br/>(DocumentCase)"] --> V["DocumentCaseView<br/>(image reference only)"]
    M -.->|labels, for scoring only| S["baseline1_eval<br/>report + CSV"]
    V --> O["ocr_docling<br/>Docling OCR + field parser"]
    O -->|"error / no usable text"| F(["failed"])
    O -->|"success or low_confidence"| VAL["validation_document<br/>required, licence format, date format,<br/>DOB not in future, expiry"]
    VAL --> D{"rules.decide_baseline1_status"}
    D -->|field missing| PE(["pending_evidence"])
    D -->|"malformed, expired, future DOB,<br/>unknown check or low confidence"| HR(["needs_human_review"])
    D -->|all checks pass, OCR confident| VS(["verified_in_simulation"])
    F --> R["Baseline1Result + audit JSONL"]
    PE --> R
    HR --> R
    VS --> R
    R --> S
```

| Step | Agent | Reads | Writes |
|---|---|---|---|
| extract | `ocr_docling` | `image_path` (task input) | `ocr_fields`, `ocr_confidence`, `ocr_engine = docling` |
| validate | `validation_document` | `ocr_fields` (context) | `checks` (5 document checks), `validation_errors`, `missing_fields` |
