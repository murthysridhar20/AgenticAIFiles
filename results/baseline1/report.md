# Baseline 1 evaluation (OCR -> validation)

- Manifest: `data/synthetic/baseline1/manifest.jsonl`; evaluation clock 2026-01-01T00:00:00+00:00
- Docling 2.150.1, RapidOCR 3.10.0, Python 3.11.1 on Windows 10
- Docling confidence threshold: 0.6
- Generated 2026-11-16 12:56 UTC. All data is synthetic; KYC, policy retrieval and risk were not run.

**Report the held-out `eval` column as the result.** The `dev` images were the only ones
inspected while building the parser and choosing the threshold.

## Headline metrics

| Metric | dev | eval | all |
|---|---|---|---|
| Images | 20 | 80 | 100 |
| Validation outcome accuracy | 100.0% (20/20) | 97.5% (78/80) | 98.0% (98/100) |
| All five fields match | 100.0% (20/20) | 86.2% (69/80) | 89.0% (89/100) |
| OCR failure rate | 0.0% (0/20) | 0.0% (0/80) | 0.0% (0/100) |
| OCR low-confidence rate | 0.0% (0/20) | 0.0% (0/80) | 0.0% (0/100) |
| Crashed runs | 0.0% (0/20) | 0.0% (0/80) | 0.0% (0/100) |

## Field exact-match accuracy

| Field | dev | eval | all |
|---|---|---|---|
| `licence_number` | 100.0% (20/20) | 100.0% (80/80) | 100.0% (100/100) |
| `name` | 100.0% (20/20) | 96.2% (77/80) | 97.0% (97/100) |
| `dob` | 100.0% (20/20) | 100.0% (80/80) | 100.0% (100/100) |
| `valid_till` | 100.0% (20/20) | 98.8% (79/80) | 99.0% (99/100) |
| `address` | 100.0% (20/20) | 91.2% (73/80) | 93.0% (93/100) |

## Check accuracy (vs. expected checks in the manifest)

| Check | dev | eval | all |
|---|---|---|---|
| `required_fields` | 100.0% (20/20) | 97.5% (78/80) | 98.0% (98/100) |
| `licence_format` | 100.0% (20/20) | 100.0% (80/80) | 100.0% (100/100) |
| `date_format` | 100.0% (20/20) | 98.8% (79/80) | 99.0% (99/100) |
| `dob_not_future` | 100.0% (20/20) | 100.0% (80/80) | 100.0% (100/100) |
| `expiry` | 100.0% (20/20) | 98.8% (79/80) | 99.0% (99/100) |

## Outcome accuracy by category (held-out eval split)

| Category | Correct |
|---|---|
| expired | 100.0% (8/8) |
| malformed | 87.5% (7/8) |
| missing_fields | 100.0% (12/12) |
| multiple_issues | 100.0% (4/4) |
| ocr_challenge | 87.5% (7/8) |
| valid | 100.0% (40/40) |

## Confusion matrix (held-out eval split): rows = expected, columns = actual

| expected \ actual | verified_in_simulation | needs_human_review | pending_evidence | failed |
|---|---|---|---|---|
| verified_in_simulation | 47 | 0 | 1 | 0 |
| needs_human_review | 0 | 18 | 1 | 0 |
| pending_evidence | 0 | 0 | 13 | 0 |
| failed | 0 | 0 | 0 | 0 |
