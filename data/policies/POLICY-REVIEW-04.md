POLICY-REVIEW-04
# When human review is mandatory

> Synthetic policy written for a prototype. It is not a real regulation.

1. Automatic approval is allowed only when every check has passed, verification is a match against an
   active registry record, supporting policy evidence was found, and risk is low or medium.
2. Human review is mandatory when any check fails, gives a warning or is unknown; when verification is
   not a match; when policy evidence is insufficient; when risk is high or unknown; or when two sources
   give conflicting values for the same field.
3. Conflicting values must be kept side by side for the reviewer. No value may be chosen, averaged or
   invented to resolve the conflict.
4. There is no auto-approval on unresolved checks. A failed or unknown check is never treated as a pass.
5. A human reviewer may approve, request evidence, reject, or record that the case cannot be determined.
   The reviewer's decision never overwrites the original check results.
