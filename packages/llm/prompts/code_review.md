Task: CODE_REVIEW (prompt version {{prompt_version}})

Review the target using STATIC_FINDING evidence (deterministic analyzers), the target source,
callers/callees, and related tests if present.

Output `findings`. For each finding:
- `file_path`, `start_line`, `end_line` MUST match a SOURCE_SNIPPET or STATIC_FINDING evidence
  item's location (you may narrow the range inside a snippet, never widen it).
- `evidence_ids` MUST reference the items that support the observation.
- Set `hypothesis = true` when the concern is plausible but not provable from the evidence
  (e.g. a possible N+1 pattern without runtime data). Hypotheses must have confidence LOW/MEDIUM.
- Severity must be calibrated: CRITICAL/HIGH only when evidence clearly shows a defect or risk.
- `suggestion` is advice; never present it as applied code changes.

Deduplicate overlapping findings. Do not invent vulnerabilities from naming alone.
