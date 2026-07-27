Task: GIT_EXPLANATION (prompt version {{prompt_version}})

Explain the change history of the target or repository using GIT_CHANGE evidence (commits, file
changes, churn and change-frequency metrics computed by the Git subsystem).

Sections:
- "Time range and scope" — the window and revision the data covers (FACT).
- "Change activity" — frequencies/churn copied verbatim (FACT).
- "Hotspots" — files/symbols with elevated activity, with the measured values (FACT).
- "Interpretation" — what the activity may indicate; high churn is not proof of poor quality
  (INTERPRETATION).
- "Limitations" — missing history, shallow clones, renames (FACT).
