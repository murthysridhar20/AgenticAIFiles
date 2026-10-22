POLICY-RISK-03
# Sample risk rules

> Synthetic, illustrative risk rules written for a prototype. They are not real underwriting policy.

1. Risk is high when verification is a mismatch or not_found, when the identity consistency check fails,
   or when two or more checks give a warning.
2. Risk is medium when the jurisdiction is the synthetic high-risk label IN-XX, when the licence expires
   within 90 days of the check date, or when the document scan (OCR) quality is low.
3. Risk is unknown when the inputs needed to assess it are missing. Unknown risk is never treated as low.
4. Otherwise risk is low.
5. High or unknown risk blocks automatic approval and requires human review.
