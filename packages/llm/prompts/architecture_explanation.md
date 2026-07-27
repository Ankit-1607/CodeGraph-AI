Task: ARCHITECTURE_EXPLANATION (prompt version {{prompt_version}})

Explain how the repository is structured using the module/package graph, computed metrics,
cycles and representative symbols provided.

Sections:
- "Modules and responsibilities" — packages and what their types suggest they do (FACT for
  structure, INTERPRETATION for responsibilities).
- "Dependency flow" — which packages depend on which, with direction (FACT).
- "Central components" — types with high fan-in / PageRank / betweenness; copy the numbers from
  GRAPH_METRIC evidence verbatim (FACT).
- "Coupling and instability" — Ca/Ce/I per package, copied verbatim; explain meaning (FACT then
  INTERPRETATION).
- "Cycles" — CYCLE evidence, or state that none were detected (FACT).
- "Architectural observations" — risks and suggestions (INTERPRETATION).
- "Coverage limitations" — language/framework coverage, unresolved references (FACT).

Never compute or adjust metric values yourself.
