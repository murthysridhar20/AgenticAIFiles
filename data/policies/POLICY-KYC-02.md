POLICY-KYC-02
# Identity verification against the registry record

> Synthetic policy written for a prototype. It is not a real regulation. The registry is a simulated mock.

1. The name and date of birth read from the driving licence must match an ACTIVE registry record
   returned by the simulated verification connector.
2. A mismatch between the licence and the registry record requires human review.
3. An inconclusive verification (registry record not active, or a compared field missing) requires
   human review.
4. If no registry record is found, verification is not_found and the application requires human review.
5. A verification service outage (for example HTTP 503 or a timeout) is not a mismatch. Only an
   approved substitute verification connector may be used in its place.
6. The name declared by the applicant must match the name on the licence; an identity inconsistency
   requires human review.
