"""Configuration: thresholds, retry limits, test clock and random seed.

Values are the proposed defaults recorded in docs/decisions.md (D-21, D-38) and still need
mentor confirmation. Change them here only, never as literals in other modules.
"""

from datetime import UTC, datetime
from pathlib import Path

# Determinism
TEST_CLOCK: datetime = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
SEED: int = 42

# OCR
OCR_CONFIDENCE_THRESHOLD: float = 0.80  # simulated OCR readings (framework fixtures)
# Docling mean confidence below this -> low_confidence (Baseline 1). Starting value from the
# second intern's validator (0.60). Checked on the 20 development images only (D-80): their
# confidence ranged 0.825-0.950 with no misread field, so they gave no reason to move it.
DOCLING_CONFIDENCE_THRESHOLD: float = 0.60

# Validation
REQUIRED_FIELDS: tuple[str, ...] = ("licence_number", "name", "dob", "valid_till", "address")
LICENCE_REGEX: str = r"^DL-SAMPLE-[A-Z]{2}-\d{6}$"

# Risk (illustrative sample rules)
NEAR_EXPIRY_DAYS: int = 90
MIN_AGE: int = 18
HIGH_RISK_JURISDICTIONS: tuple[str, ...] = ("IN-XX",)

# Bounds on retries and recovery
MAX_ATTEMPTS_PER_TASK: int = 2
MAX_RECOVERY_STEPS: int = 3
# Baseline 2 only: extra attempts a fixed rule may add to one step ("fallback once").
# Must stay below MAX_ATTEMPTS_PER_TASK, which caps Task.max_attempts.
RULE_BASED_FALLBACKS_PER_STEP: int = 1
# OrchestrAI only. Cross-check: run a second OCR engine (when one is registered) to detect
# conflicting readings; it costs one extra OCR call per case and can be switched off for ablation.
ORCHESTRAI_CROSS_CHECK: bool = True
# Hard cap on LangGraph node executions per case. A normal run needs about 20; reaching the cap
# raises, and the run is reported as crashed rather than looping.
ORCHESTRAI_MAX_GRAPH_STEPS: int = 60

# Simulated latency (D-38). Illustrative placeholders, not measurements: a call never sleeps,
# it is only assigned a number drawn from a seeded RNG within this range (inclusive, ms).
SIM_LATENCY_MS_RANGE: dict[str, tuple[int, int]] = {
    "ocr": (300, 900),
    "validation": (5, 20),
    "retrieval": (50, 200),
    "kyc": (400, 1500),
    "risk": (5, 20),
    "synthesis": (10, 40),
    "translation": (100, 300),
}
TIMEOUT_MS: int = 5000  # latency reported for a simulated timeout

# Audit log
AUDIT_SUMMARY_MAX_CHARS: int = 120  # longer input/output summaries are truncated

# Policy retrieval (keyword stub)
POLICY_DIR: Path = Path(__file__).resolve().parents[2] / "data" / "policies"
RETRIEVAL_TOP_K: int = 3
RETRIEVAL_MIN_SCORE: float = 0.5  # fraction of query terms that must appear in a policy
