"""Seeded generator for the synthetic onboarding benchmark dataset.

Every case starts from a clean synthetic applicant (true document, matching registry record,
two agreeing OCR readings) and one *variant* then breaks exactly one thing. Business outcomes
are encoded in the data, execution faults in the fault flags (docs/schemas.md section 9).
Labels are never written here: each case is labelled by ``oracle.derive_ground_truth``.

The same ``seed`` and ``size`` always produce the same cases, byte for byte. A different seed
gives an independent sample from the same design, which is what repeated benchmark runs need:
replaying one dataset is not independent evidence.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

from orchestrai import config
from orchestrai.dataset.oracle import FIELD_NAMES, derive_ground_truth
from orchestrai.schemas import AgentId, CaseInput, CaseView, StrictModel

GENERATOR_VERSION: str = "1.0"
FIRST_CASE_NUMBER: int = 10001  # keeps generated ids clear of the hand-written CASE-001..010

# Category shares of the dataset (they sum to 1000, so they are also the counts at size 1000).
CATEGORY_WEIGHTS: dict[str, int] = {
    "normal": 400,
    "ocr_issue": 150,
    "identity_mismatch": 100,
    "missing_fields": 100,
    "retrieval_issue": 100,
    "service_failure": 100,
    "conflicting_outputs": 50,
}

FIRST_NAMES: tuple[str, ...] = (
    "Asha", "Ravi", "Neha", "Priya", "Vikram", "Deepak", "Meera", "Arjun", "Kavya", "Rohan",
    "Sunita", "Imran", "Lakshmi", "Harish", "Farah", "Gopal", "Nisha", "Tarun", "Usha", "Manoj",
)
# Obviously fictional surnames, so no generated name can be mistaken for a real person.
SURNAMES: tuple[str, ...] = (
    "Example", "Sample", "Placeholder", "Specimen", "Mock", "Dummy", "Fictional", "Testcase",
)
STATES: tuple[str, ...] = (
    "MH", "KA", "TN", "DL", "GJ", "RJ", "UP", "KL", "WB", "AP", "TS", "PB", "HR", "MP", "BR", "OD",
)
HIGH_RISK_STATE: str = config.HIGH_RISK_JURISDICTIONS[0].removeprefix("IN-")
STREET_WORDS: tuple[str, ...] = ("Mock", "Sample", "Example", "Dummy")
STREET_KINDS: tuple[str, ...] = ("Marg", "Road", "Street", "Lane")

CaseData = dict  # the JSON shape of a CaseView, edited in place by a variant


class DatasetRecord(StrictModel):
    """One generated case with its label and the scenario that produced it."""

    case: CaseInput
    category: str
    variant: str


@dataclass(frozen=True)
class Variant:
    """One way of breaking a clean case. ``weight`` is its share within the category."""

    name: str
    weight: int
    apply: Callable[[CaseData, random.Random], bool]  # returns identity_consistent


# ------------------------------------------------------------------ clean case


def _clock_date() -> date:
    return config.TEST_CLOCK.date()


def _clean_case(rng: random.Random, licence_serial: int) -> CaseData:
    """A fully valid synthetic applicant. Most carry a second, agreeing OCR reading."""
    state = HIGH_RISK_STATE if rng.random() < 0.06 else rng.choice(STATES)
    name = f"{rng.choice(FIRST_NAMES)} {rng.choice(SURNAMES)}"
    birth = date(1951, 1, 1) + timedelta(days=rng.randrange(0, 20000))  # adults at the clock
    near_expiry = rng.random() < 0.05
    days_valid = rng.randint(1, config.NEAR_EXPIRY_DAYS) if near_expiry else rng.randint(120, 3650)
    fields = {
        "licence_number": f"DL-SAMPLE-{state}-{licence_serial:06d}",
        "name": name,
        "dob": birth.isoformat(),
        "valid_till": (_clock_date() + timedelta(days=days_valid)).isoformat(),
        "address": f"{rng.randint(1, 99)} {rng.choice(STREET_WORDS)} {rng.choice(STREET_KINDS)}, "
                   "Sample City",
    }
    second_engine = rng.random() < 0.8
    return {
        "case_id": "CASE-00000",  # replaced once the dataset order is fixed
        "request_type": "customer_onboarding",
        "document_type": "DRIVING_LICENCE",
        "jurisdiction": f"IN-{state}",
        "report_language": "en",
        "applicant_declared": {"name": name, "dob": fields["dob"]},
        "document": {
            "ocr_quality": rng.choices(("high", "medium", "low"), weights=(60, 30, 10))[0],
            "primary_ocr": {"confidence": round(rng.uniform(0.85, 0.99), 2),
                            "fields": dict(fields)},
            "fallback_ocr": ({"confidence": round(rng.uniform(0.82, 0.98), 2),
                              "fields": dict(fields)} if second_engine else None),
        },
        "registry_record": {"status": "ACTIVE", "name": name, "dob": fields["dob"]},
        "faults": {},
    }


def _ensure_second_engine(data: CaseData, rng: random.Random) -> None:
    """Give the case an agreeing second reading if the clean case came without one."""
    document = data["document"]
    if document["fallback_ocr"] is None:
        document["fallback_ocr"] = {"confidence": round(rng.uniform(0.82, 0.98), 2),
                                    "fields": dict(document["primary_ocr"]["fields"])}


def _other_name(name: str, rng: random.Random) -> str:
    first, surname = name.split(" ", 1)
    return f"{rng.choice([n for n in FIRST_NAMES if n != first])} {surname}"


def _other_date(iso_date: str, rng: random.Random) -> str:
    return (date.fromisoformat(iso_date) + timedelta(days=rng.randint(30, 900))).isoformat()


def _garble(fields: dict[str, str], rng: random.Random) -> dict[str, str]:
    """An unreliable low-confidence reading: one field dropped and the name misread."""
    garbled = dict(fields)
    del garbled[rng.choice(("address", "valid_till"))]
    garbled["name"] = garbled["name"].replace("a", "o", 1)
    return garbled


# -------------------------------------------------------------------- variants


def _clean(data: CaseData, rng: random.Random) -> bool:
    return True


def _no_second_engine(data: CaseData, rng: random.Random) -> bool:
    data["document"]["fallback_ocr"] = None
    return True


def _low_primary(data: CaseData, rng: random.Random) -> None:
    primary = data["document"]["primary_ocr"]
    primary["confidence"] = round(rng.uniform(0.20, 0.79), 2)
    primary["fields"] = _garble(primary["fields"], rng)


def _primary_low_confidence(data: CaseData, rng: random.Random) -> bool:
    _ensure_second_engine(data, rng)
    _low_primary(data, rng)
    return True


def _primary_timeout(data: CaseData, rng: random.Random) -> bool:
    _ensure_second_engine(data, rng)
    data["faults"]["primary_ocr_timeout"] = True
    return True


def _primary_fail_flag(data: CaseData, rng: random.Random) -> bool:
    _ensure_second_engine(data, rng)
    data["faults"]["primary_ocr_fail"] = True
    return True


def _both_low_confidence(data: CaseData, rng: random.Random) -> bool:
    _ensure_second_engine(data, rng)
    _low_primary(data, rng)
    data["document"]["fallback_ocr"]["confidence"] = round(rng.uniform(0.20, 0.79), 2)
    return True


def _primary_low_no_fallback(data: CaseData, rng: random.Random) -> bool:
    _low_primary(data, rng)
    if rng.random() < 0.5:
        data["document"]["fallback_ocr"] = None
    else:
        _ensure_second_engine(data, rng)
        data["faults"]["fallback_ocr_fail"] = True
    return True


def _declared_name_differs(data: CaseData, rng: random.Random) -> bool:
    declared = data["applicant_declared"]
    declared["name"] = _other_name(declared["name"], rng)  # the registry agrees with the document
    return False


def _declared_dob_differs(data: CaseData, rng: random.Random) -> bool:
    declared = data["applicant_declared"]
    declared["dob"] = _other_date(declared["dob"], rng)
    return False


def _registry_mismatch(data: CaseData, rng: random.Random) -> bool:
    record = data["registry_record"]
    if rng.random() < 0.5:
        record["name"] = _other_name(record["name"], rng)
    else:
        record["dob"] = _other_date(record["dob"], rng)
    return True  # applicant and document agree; it is the registry that differs


def _forced_mismatch(data: CaseData, rng: random.Random) -> bool:
    data["faults"]["force_mismatch"] = True
    return True


def _registry_not_found(data: CaseData, rng: random.Random) -> bool:
    data["registry_record"] = None
    return True


def _registry_inactive(data: CaseData, rng: random.Random) -> bool:
    data["registry_record"]["status"] = rng.choice(("SUSPENDED", "EXPIRED"))
    return True


def _drop_fields(data: CaseData, rng: random.Random, *, engines: tuple[str, ...]) -> None:
    dropped = rng.sample(FIELD_NAMES, k=rng.choice((1, 1, 2)))
    for engine in engines:
        reading = data["document"][engine]
        if reading is not None:
            for name in dropped:
                del reading["fields"][name]


def _missing_in_both_engines(data: CaseData, rng: random.Random) -> bool:
    _ensure_second_engine(data, rng)
    _drop_fields(data, rng, engines=("primary_ocr", "fallback_ocr"))
    return True


def _missing_no_second_engine(data: CaseData, rng: random.Random) -> bool:
    data["document"]["fallback_ocr"] = None
    _drop_fields(data, rng, engines=("primary_ocr",))
    return True


def _missing_in_primary_only(data: CaseData, rng: random.Random) -> bool:
    _ensure_second_engine(data, rng)
    _drop_fields(data, rng, engines=("primary_ocr",))
    return True


def _first_query_empty(data: CaseData, rng: random.Random) -> bool:
    data["faults"]["retrieval_empty"] = True
    return True


def _no_evidence_any_query(data: CaseData, rng: random.Random) -> bool:
    data["faults"]["retrieval_always_empty"] = True
    return True


def _malformed(agent: AgentId) -> Callable[[CaseData, random.Random], bool]:
    def apply(data: CaseData, rng: random.Random) -> bool:
        data["faults"]["malformed_output_agent"] = agent.value
        return True
    return apply


def _internal_agent_malformed(data: CaseData, rng: random.Random) -> bool:
    agent = rng.choice((AgentId.VALIDATION_RULES, AgentId.RISK_RULES, AgentId.SYNTHESIS_TEMPLATE))
    data["faults"]["malformed_output_agent"] = agent.value
    return True


def _primary_connector_503(data: CaseData, rng: random.Random) -> bool:
    data["faults"]["verification_service_status"] = 503
    return True


def _both_connectors_503(data: CaseData, rng: random.Random) -> bool:
    data["faults"]["verification_service_status"] = 503
    data["faults"]["substitute_service_status"] = 503
    return True


def _conflict_on(field_name: str) -> Callable[[CaseData, random.Random], bool]:
    """Two confident readings that disagree on one field. Which engine is wrong is random.

    Only fields whose two values lead to the same checks and risk are used (as in CASE-006),
    so the label is unambiguous; the oracle rejects any case where that does not hold.
    """
    def apply(data: CaseData, rng: random.Random) -> bool:
        _ensure_second_engine(data, rng)
        document = data["document"]
        wrong = document[rng.choice(("primary_ocr", "fallback_ocr"))]["fields"]
        if field_name == "valid_till":
            safe_margin = config.NEAR_EXPIRY_DAYS + 30  # both dates stay outside "near expiry"
            true_date = _clock_date() + timedelta(days=rng.randint(safe_margin + 400, 3650))
            for engine in ("primary_ocr", "fallback_ocr"):
                document[engine]["fields"]["valid_till"] = true_date.isoformat()
            wrong["valid_till"] = (true_date - timedelta(days=rng.randint(30, 365))).isoformat()
        elif field_name == "address":
            number, rest = wrong["address"].split(" ", 1)
            wrong["address"] = f"{int(number) + rng.randint(1, 9)} {rest}"
        else:
            prefix, serial = wrong["licence_number"].rsplit("-", 1)
            wrong["licence_number"] = f"{prefix}-{(int(serial) + rng.randint(1, 9)) % 1000000:06d}"
        return True
    return apply


VARIANTS: dict[str, tuple[Variant, ...]] = {
    "normal": (
        Variant("clean", 85, _clean),
        Variant("no_second_engine", 15, _no_second_engine),
    ),
    "ocr_issue": (
        Variant("primary_low_confidence", 40, _primary_low_confidence),
        Variant("primary_timeout", 17, _primary_timeout),
        Variant("primary_fail_flag", 13, _primary_fail_flag),
        Variant("both_low_confidence", 17, _both_low_confidence),
        Variant("primary_low_no_fallback", 13, _primary_low_no_fallback),
    ),
    "identity_mismatch": (
        Variant("declared_name_differs", 30, _declared_name_differs),
        Variant("declared_dob_differs", 15, _declared_dob_differs),
        Variant("registry_mismatch", 25, _registry_mismatch),
        Variant("forced_mismatch", 10, _forced_mismatch),
        Variant("registry_not_found", 10, _registry_not_found),
        Variant("registry_inactive", 10, _registry_inactive),
    ),
    "missing_fields": (
        Variant("missing_in_both_engines", 50, _missing_in_both_engines),
        Variant("missing_no_second_engine", 25, _missing_no_second_engine),
        Variant("missing_in_primary_only", 25, _missing_in_primary_only),
    ),
    "retrieval_issue": (
        Variant("first_query_empty", 60, _first_query_empty),
        Variant("no_evidence_any_query", 30, _no_evidence_any_query),
        Variant("retriever_malformed", 10, _malformed(AgentId.RETRIEVAL_KEYWORD)),
    ),
    "service_failure": (
        Variant("primary_connector_503", 55, _primary_connector_503),
        Variant("both_connectors_503", 20, _both_connectors_503),
        Variant("primary_connector_malformed", 15, _malformed(AgentId.MOCK_CONNECTOR_A)),
        Variant("internal_agent_malformed", 10, _internal_agent_malformed),
    ),
    "conflicting_outputs": (
        Variant("conflict_valid_till", 40, _conflict_on("valid_till")),
        Variant("conflict_address", 30, _conflict_on("address")),
        Variant("conflict_licence_number", 30, _conflict_on("licence_number")),
    ),
}


# ------------------------------------------------------------------ generation


def allocate(total: int, weights: dict[str, int]) -> dict[str, int]:
    """Split ``total`` in proportion to ``weights`` (largest remainder, ties by given order)."""
    weight_sum = sum(weights.values())
    exact = {name: total * weight / weight_sum for name, weight in weights.items()}
    counts = {name: int(value) for name, value in exact.items()}
    by_remainder = sorted(weights, key=lambda name: exact[name] - counts[name], reverse=True)
    for name in by_remainder[: total - sum(counts.values())]:
        counts[name] += 1
    return counts


def generate_dataset(seed: int = config.SEED, size: int = 1000) -> list[DatasetRecord]:
    """Generate ``size`` labelled cases. Deterministic for a given ``seed`` and ``size``."""
    if not 1 <= size <= 80000:
        raise ValueError("size must be between 1 and 80000")
    rng = random.Random(f"orchestrai-benchmark|{GENERATOR_VERSION}|{seed}|{size}")
    serials = rng.sample(range(1, 1000000), k=size)  # unique licence serial numbers

    drafts: list[tuple[CaseData, bool, str, str]] = []
    for category, category_count in allocate(size, CATEGORY_WEIGHTS).items():
        variants = {variant.name: variant for variant in VARIANTS[category]}
        shares = allocate(category_count, {name: v.weight for name, v in variants.items()})
        for variant_name, variant_count in shares.items():
            for _ in range(variant_count):
                data = _clean_case(rng, serials[len(drafts)])
                identity_consistent = variants[variant_name].apply(data, rng)
                drafts.append((data, identity_consistent, category, variant_name))

    rng.shuffle(drafts)  # so a case id says nothing about its category
    records = []
    for offset, (data, identity_consistent, category, variant_name) in enumerate(drafts):
        data["case_id"] = f"CASE-{FIRST_CASE_NUMBER + offset}"
        view = CaseView.model_validate(data)
        truth = derive_ground_truth(
            view, identity_consistent=identity_consistent,
            context=f"Generated case ({category}/{variant_name}).")
        case = CaseInput.model_validate(view.model_dump() | {"ground_truth": truth})
        records.append(DatasetRecord(case=case, category=category, variant=variant_name))
    return records
