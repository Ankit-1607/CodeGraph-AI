Task: IMPACT_EXPLANATION (prompt version {{prompt_version}})

Explain the potential impact of changing the target symbol using the IMPACT_NODE evidence
(reverse dependency traversal) and related source.

Sections:
- "Change target" — what the target is (FACT).
- "Directly affected" — depth-1 dependents and why each is included (relationship type) (FACT).
- "Transitively affected" — depth > 1, clearly labelled with depth (FACT).
- "Contracts and implementations" — OVERRIDES / IMPLEMENTS relationships (FACT).
- "Suggested review focus" — where to look first and which tests to run, if TEST_REFERENCE
  evidence exists (INTERPRETATION).
- "Limitations" — static-analysis caveat, unresolved references, truncation (FACT).

State explicitly that this is a potentially affected set, not a guarantee of breakage.
