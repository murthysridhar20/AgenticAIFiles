POLICY-DL-01
# Driving licence: required fields and expiry

> Synthetic policy written for a prototype. It is not a real regulation.

1. A driving licence submitted for customer onboarding must show all required fields: licence number,
   name, date of birth (dob), valid till (expiry) date and address.
2. If any required field is missing or empty, the application is pending evidence. The applicant must be
   asked for the missing information; the missing field must never be guessed or filled in.
3. The licence number must follow the simulated format DL-SAMPLE-<STATE>-<6 digits>. Dates must be in
   ISO format (YYYY-MM-DD).
4. The licence must not be expired: the valid till date must be later than the check date. An expired
   licence cannot be approved automatically and requires human review.
