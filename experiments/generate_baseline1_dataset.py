"""Generate the Baseline 1 dataset: 100 synthetic driving-licence images plus a manifest.

    python experiments/generate_baseline1_dataset.py --out data/synthetic/baseline1

Every image is clearly marked "SYNTHETIC / TEST ONLY" and uses fictional names, addresses and
``DL-SAMPLE-<STATE>-<6 digits>`` numbers. Nothing is taken from a real document.

Ground truth is set **by construction**: each case records which defects were deliberately put
into the document (``issues``), and its expected checks and status are derived from those
defects with the declarative table in ``expected_labels`` below. This script does not import
``orchestrai.rules``, so the labels never come from the code being evaluated.

Mix (as agreed): 50 valid, 15 missing fields, 10 malformed licence numbers or dates,
10 expired, 10 OCR challenges (blur, rotation, low contrast, confusable characters),
5 with multiple issues. 20 images go to the development split and 80 to the held-out
evaluation split, stratified by category. Generation is deterministic (seeded).
"""

import argparse
import hashlib
import random
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from orchestrai.schemas import DocumentCase

SEED = 20260101
EVALUATION_DATE = date(2026, 1, 1)  # the project's fixed test clock (date part)
FIELDS = ("licence_number", "name", "dob", "valid_till", "address")
DATE_FIELDS = ("dob", "valid_till")

CATEGORY_COUNTS = {
    "valid": 50, "missing_fields": 15, "malformed": 10, "expired": 10,
    "ocr_challenge": 10, "multiple_issues": 5,
}
DEV_COUNTS = {
    "valid": 10, "missing_fields": 3, "malformed": 2, "expired": 2,
    "ocr_challenge": 2, "multiple_issues": 1,
}

FIRST_NAMES = [
    "Asha", "Ravi", "Kiran", "Neha", "Arjun", "Priya", "Vikram", "Sunita", "Deepak", "Farah",
    "Meera", "Rohan", "Anita", "Sanjay", "Lata", "Imran", "Kavya", "Nikhil", "Pooja", "Tarun",
    "Divya", "Manoj", "Sneha", "Aditya", "Rekha", "Varun", "Nisha", "Gopal", "Isha", "Harish",
]
SURNAMES = ["Example", "Sample", "Placeholder", "Specimen", "Mock", "Dummy", "Fictional",
            "Testcase"]
STREETS = ["Sample Road", "Example Lane", "Placeholder Street", "Test Avenue", "Mock Marg",
           "Specimen Nagar Main Road", "Dummy Cross Street"]
CITIES = ["Example City", "Sample Nagar", "Mockpur", "Testville", "Placeholder Town"]
STATES = ["MH", "KA", "TN", "DL", "GJ", "RJ", "UP", "KL", "WB", "AP"]

WINDOWS_FONTS = Path("C:/Windows/Fonts")


# ------------------------------------------------------------------ the cases


@dataclass
class Spec:
    """One document to draw, with the defects deliberately put into it."""

    category: str
    values: dict[str, str]
    missing: dict[str, str] = field(default_factory=dict)  # field -> "omit_line" | "blank_value"
    malformed: list[str] = field(default_factory=list)
    expired: bool = False
    future_dob: bool = False
    effects: list[str] = field(default_factory=list)  # blur | rotation | low_contrast | confusable
    template: str = "colon"
    split: str = "eval"
    issues: list[str] = field(default_factory=list)


def random_date(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, (end - start).days))


def base_values(rng: random.Random, used_numbers: set[str], confusable: bool = False) -> dict:
    state = rng.choice(STATES)
    while True:
        digits = ("".join(rng.choice("01") for _ in range(6)) if confusable
                  else f"{rng.randint(0, 999999):06d}")
        number = f"DL-SAMPLE-{state}-{digits}"
        if number not in used_numbers:
            used_numbers.add(number)
            break
    names = ["Lilli", "Ollie", "Illa", "Olli"] if confusable else FIRST_NAMES
    first = rng.choice(names)
    return {
        "licence_number": number,
        "name": f"{first} {rng.choice(SURNAMES)}",
        "dob": random_date(rng, date(1955, 1, 1), date(2005, 12, 31)).isoformat(),
        "valid_till": random_date(rng, date(2027, 1, 1), date(2040, 12, 31)).isoformat(),
        "address": f"{rng.randint(1, 199)} {rng.choice(STREETS)}, {rng.choice(CITIES)}",
    }


def malform_licence(value: str, variant: int) -> str:
    prefix, sample, state, digits = value.split("-")
    return [
        f"{prefix}-{sample}-{state}-{digits[:5]}",          # 5 digits
        f"{prefix}-{sample}-{state}-{digits}7",             # 7 digits
        f"{prefix}{sample}-{state}-{digits}",               # missing dash
        f"{prefix}-{sample}-{state[0]}4-{digits}",          # digit in the state code
        f"{prefix}-{sample}-{state.lower()}-{digits}",      # lower-case state code
    ][variant % 5]


def malform_date(value: str, variant: int) -> str:
    y, m, d = value.split("-")
    return [
        f"{d}/{m}/{y}",       # dd/mm/yyyy
        f"{y}-13-{d}",        # month 13
        f"{y}-06-31",         # 31 June does not exist
        f"{y}/{m}/{d}",       # slashes
        f"{d}-{m}-{y}",       # dd-mm-yyyy
    ][variant % 5]


def build_specs(rng: random.Random) -> list[Spec]:
    used: set[str] = set()
    specs: list[Spec] = []

    for _ in range(CATEGORY_COUNTS["valid"]):
        specs.append(Spec("valid", base_values(rng, used), issues=[]))

    missing_plans = [["address"], ["valid_till"], ["name"], ["dob"], ["licence_number"]] * 2 + [
        ["address", "dob"], ["name", "valid_till"], ["licence_number", "address"],
        ["dob", "valid_till"], ["name", "address"],
    ]
    for i, fields in enumerate(missing_plans):
        mode = "omit_line" if i % 2 == 0 else "blank_value"
        spec = Spec("missing_fields", base_values(rng, used), missing={f: mode for f in fields})
        spec.issues = [f"missing:{f}" for f in fields]
        specs.append(spec)

    for i in range(CATEGORY_COUNTS["malformed"]):
        spec = Spec("malformed", base_values(rng, used))
        if i < 5:
            spec.values["licence_number"] = malform_licence(spec.values["licence_number"], i)
            spec.malformed = ["licence_number"]
        else:
            target = "dob" if i < 8 else "valid_till"
            spec.values[target] = malform_date(spec.values[target], (i - 5) if i < 8 else i - 5)
            spec.malformed = [target]
        spec.issues = [f"malformed:{f}" for f in spec.malformed]
        specs.append(spec)

    for _ in range(CATEGORY_COUNTS["expired"]):
        spec = Spec("expired", base_values(rng, used), expired=True, issues=["expired"])
        expired_on = random_date(rng, date(2019, 1, 1), date(2025, 12, 31))
        spec.values["valid_till"] = expired_on.isoformat()
        specs.append(spec)

    effects = ["blur"] * 3 + ["rotation"] * 3 + ["low_contrast"] * 2 + ["confusable"] * 2
    for effect in effects:
        spec = Spec("ocr_challenge", base_values(rng, used, confusable=effect == "confusable"),
                    effects=[effect], issues=[effect])
        specs.append(spec)

    def multi(issues: list[str]) -> Spec:
        spec = Spec("multiple_issues", base_values(rng, used), issues=issues)
        for issue in issues:
            kind, _, target = issue.partition(":")
            if kind == "missing":
                spec.missing[target] = "omit_line"
            elif kind == "malformed" and target == "licence_number":
                spec.values[target] = malform_licence(spec.values[target], 3)
                spec.malformed.append(target)
            elif kind == "malformed":
                spec.values[target] = malform_date(spec.values[target], 0)
                spec.malformed.append(target)
            elif kind == "expired":
                spec.expired = True
                spec.values["valid_till"] = random_date(
                    rng, date(2020, 1, 1), date(2025, 6, 30)).isoformat()
            elif kind == "future_dob":
                spec.future_dob = True
                future = random_date(rng, date(2026, 3, 1), date(2030, 12, 31))
                spec.values["dob"] = future.isoformat()
            else:
                spec.effects.append(kind)
        return spec

    specs += [
        multi(["missing:address", "expired"]),
        multi(["malformed:licence_number", "expired"]),
        multi(["future_dob", "blur"]),
        multi(["missing:valid_till", "malformed:dob"]),
        multi(["future_dob", "malformed:licence_number", "low_contrast"]),
    ]

    for spec in specs:
        spec.template = rng.choice(["colon", "dash", "stacked"])
    assert [sum(s.category == c for s in specs) for c in CATEGORY_COUNTS] == list(
        CATEGORY_COUNTS.values())
    return specs


def assign_splits(rng: random.Random, specs: list[Spec]) -> None:
    for category, n_dev in DEV_COUNTS.items():
        members = [s for s in specs if s.category == category]
        for spec in rng.sample(members, n_dev):
            spec.split = "dev"


# -------------------------------------------------- labels, by construction


def expected_labels(spec: Spec) -> tuple[dict, dict, str]:
    """Expected fields, checks and final status, derived only from the deliberate defects.

    This is the agreed rule table, written independently of orchestrai.rules:
    - required_fields: fail if any field was left out, else pass
    - licence_format:  unknown if the number is missing, fail if malformed, else pass
    - date_format:     fail if a present date is malformed; unknown if a date is missing; else pass
    - dob_not_future:  unknown if DOB missing or malformed; fail if a future DOB was used; else pass
    - expiry:          unknown if valid_till missing or malformed; fail if expired; else pass
    - final status:    pending_evidence if a field is missing; else needs_human_review if any
                       check is not pass; else verified_in_simulation
    OCR-challenge effects change only the image, not the document's content, so they do not
    change the labels: a perfect reader would still verify those documents.
    """
    missing = set(spec.missing)
    bad = set(spec.malformed)
    fields = {f: (None if f in missing else spec.values[f]) for f in FIELDS}

    def unknown_or(f: str, failing: bool) -> str:
        if f in missing or f in bad:
            return "unknown"
        return "fail" if failing else "pass"

    checks = {
        "required_fields": "fail" if missing else "pass",
        "licence_format": ("unknown" if "licence_number" in missing
                           else "fail" if "licence_number" in bad else "pass"),
        "date_format": ("fail" if (bad & set(DATE_FIELDS)) - missing
                        else "unknown" if missing & set(DATE_FIELDS) else "pass"),
        "dob_not_future": unknown_or("dob", spec.future_dob),
        "expiry": unknown_or("valid_till", spec.expired),
    }
    if missing:
        status = "pending_evidence"
    elif any(v != "pass" for v in checks.values()):
        status = "needs_human_review"
    else:
        status = "verified_in_simulation"
    return fields, checks, status


# ---------------------------------------------------------------- drawing


def load_font(name: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = WINDOWS_FONTS / name
    if path.is_file():
        return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size=size)


LABELS = {
    "colon": {"licence_number": "Licence No:", "name": "Name:", "dob": "Date of Birth:",
              "valid_till": "Valid Till:", "address": "Address:"},
    "dash": {"licence_number": "DL NUMBER -", "name": "FULL NAME -", "dob": "DOB -",
             "valid_till": "VALID UNTIL -", "address": "ADDRESS -"},
    "stacked": {"licence_number": "Licence Number", "name": "Name", "dob": "Date of Birth",
                "valid_till": "Valid Till", "address": "Address"},
}
TEMPLATE_FONTS = {"colon": ("arial.ttf", "arialbd.ttf"), "dash": ("consola.ttf", "consolab.ttf"),
                  "stacked": ("verdana.ttf", "verdanab.ttf")}


def draw(spec: Spec, rng: random.Random) -> Image.Image:
    width, height = 1000, 720
    low_contrast = "low_contrast" in spec.effects
    background = (236, 236, 236) if low_contrast else (255, 255, 255)
    ink = (168, 168, 168) if low_contrast else (20, 20, 20)
    label_ink = (178, 178, 178) if low_contrast else (90, 90, 90)
    image = Image.new("RGB", (width, height), background)
    pen = ImageDraw.Draw(image)
    regular, bold = TEMPLATE_FONTS[spec.template]
    jitter = rng.randint(-2, 2)

    pen.rectangle([0, 0, width, 96], fill=(196, 30, 58) if not low_contrast else (215, 160, 170))
    pen.text((40, 18), "SYNTHETIC / TEST ONLY", font=load_font("arialbd.ttf", 40), fill="white")
    pen.text((40, 66), "Specimen driving licence. Not a real document.",
             font=load_font("arial.ttf", 20), fill="white")

    x = 60 + rng.randint(-15, 15)
    y = 130 + rng.randint(-8, 8)
    labels = LABELS[spec.template]
    for f in FIELDS:
        mode = spec.missing.get(f)
        if mode == "omit_line":
            continue
        value = "" if mode == "blank_value" else spec.values[f]
        if spec.template == "stacked":
            pen.text((x, y), labels[f], font=load_font(regular, 20 + jitter), fill=label_ink)
            pen.text((x, y + 28), value, font=load_font(bold, 30 + jitter), fill=ink)
            y += 98
        else:
            pen.text((x, y), f"{labels[f]} {value}".rstrip(),
                     font=load_font(regular, 30 + jitter), fill=ink)
            y += 82
    pen.text((40, height - 40), "SYNTHETIC / TEST ONLY - generated for software testing",
             font=load_font("arial.ttf", 18), fill=label_ink)

    if "rotation" in spec.effects:
        angle = rng.choice([-1, 1]) * rng.uniform(4, 9)
        image = image.rotate(angle, expand=True, fillcolor=background, resample=Image.BICUBIC)
    if "blur" in spec.effects:
        image = image.filter(ImageFilter.GaussianBlur(radius=rng.uniform(1.6, 2.2)))
    return image


# ------------------------------------------------------------------- main


def notes_for(spec: Spec, status: str) -> str:
    issues = ", ".join(spec.issues) if spec.issues else "none"
    return (f"Category {spec.category}; deliberate issues: {issues}; layout {spec.template}. "
            f"Expected status {status} follows from the issues by the rule table in "
            "experiments/generate_baseline1_dataset.py:expected_labels.")


def generate(out_dir: Path) -> list[DocumentCase]:
    rng = random.Random(SEED)
    specs = build_specs(rng)
    assign_splits(rng, specs)
    rng.shuffle(specs)  # case ids do not reveal the category
    (out_dir / "images").mkdir(parents=True, exist_ok=True)
    cases = []
    for number, spec in enumerate(specs, start=1):
        case_id = f"B1-{number:03d}"
        rel_path = f"images/{case_id}.png"
        draw(spec, rng).save(out_dir / rel_path, format="PNG", optimize=True)
        digest = hashlib.sha256((out_dir / rel_path).read_bytes()).hexdigest()
        fields, checks, status = expected_labels(spec)
        cases.append(DocumentCase.model_validate({
            "case_id": case_id,
            "document_type": "DRIVING_LICENCE",
            "image": {"path": rel_path, "sha256": digest},
            "ground_truth": {
                "split": spec.split,
                "category": spec.category,
                "issues": spec.issues,
                "expected_fields": fields,
                "expected_checks": checks,
                "expected_final_status": status,
                "notes": notes_for(spec, status),
            },
        }))
    with (out_dir / "manifest.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for case in cases:
            handle.write(case.model_dump_json() + "\n")
    return cases


def main(argv: list[str] | None = None) -> int:
    """Write the images and manifest; print a short summary."""
    parser = argparse.ArgumentParser(description="Generate the Baseline 1 synthetic dataset.")
    parser.add_argument("--out", type=Path, default=Path("data/synthetic/baseline1"))
    args = parser.parse_args(argv)
    cases = generate(args.out)
    dev = sum(c.ground_truth.split == "dev" for c in cases)
    print(f"wrote {len(cases)} images + manifest to {args.out} "
          f"({dev} dev / {len(cases) - dev} eval)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
