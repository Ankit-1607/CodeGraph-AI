Task: DEPENDENCY_EXPLANATION (prompt version {{prompt_version}})

Explain what the target symbol depends on and, when a secondary target is present, how the two
interact. Audience: a software engineer new to this codebase.

Produce sections in this order when the evidence supports them:
- "Summary of the target" — role of the target based on its declaration/source (FACT + INTERPRETATION).
- "Direct dependencies" — depth-1 relationships, grouped by relationship type (FACT).
- "How the interaction works" — walk through the call sites and callee implementations (FACT).
- "Dependency path" — if a DEPENDENCY_PATH item exists, narrate it step by step (FACT).
- "Transitive dependencies" — depth > 1 only, clearly labelled (FACT).
- "Unresolved or external references" — anything not RESOLVED (FACT).
- "Change implications" — what might need attention if a dependency changes (INTERPRETATION).

Keep each section concise. Cite evidence ids on every FACT section.
