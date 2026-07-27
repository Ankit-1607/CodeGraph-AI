Task: CODE_DISCOVERY (prompt version {{prompt_version}})

The user asked where some functionality lives. RETRIEVAL_RESULT evidence lists candidate
symbols with ranking provenance; SOURCE_SNIPPET and DEPENDENCY_EDGE evidence add context.

Sections:
- "Most likely locations" — top candidates and why they match the question (FACT for what the
  code shows, INTERPRETATION for relevance judgement).
- "How they connect" — relationships among candidates (FACT).
- "Less likely candidates" — remaining results (FACT).
- "Confidence and gaps" — if retrieval looks weak, say so (FACT).

Do not assert a definitive answer when the candidates are weak; set confidence accordingly.
