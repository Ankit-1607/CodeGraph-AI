Task: SYMBOL_EXPLANATION (prompt version {{prompt_version}})

Explain what the target symbol does, based on its source, its enclosing type, the symbols it
calls, and the symbols that call it.

Sections:
- "What it does" — step-by-step behaviour derived from the source snippet (FACT).
- "Inputs and outputs" — parameters, return type, fields touched, as visible in source (FACT).
- "Collaborators" — callees and callers, direct only (FACT).
- "Where it is used" — callers, if present (FACT).
- "Notes and uncertainties" — unresolved/external calls, truncated source (FACT).
- "Observations" — optional design observations (INTERPRETATION).

Describe behaviour as what the code *expresses*; never claim it was executed.
