const byId = (id) => document.getElementById(id);

function add(parent, tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  parent.append(element);
  return element;
}

export function setupAsk({ scope, openEvidence }) {
  const form = byId("ask-form");
  const question = byId("ask-question");
  const status = byId("ask-status");
  const result = byId("ask-result");
  const submit = byId("ask-submit");
  let request;

  function reset() {
    request?.abort();
    question.value = "";
    status.textContent = "";
    result.replaceChildren();
    submit.disabled = false;
  }

  for (const starter of byId("ask-starters").querySelectorAll("button")) {
    starter.addEventListener("click", () => {
      question.value = starter.textContent;
      question.focus();
    });
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = question.value.trim();
    const context = scope();
    if (!context) return;
    if (!text) {
      status.textContent = "Enter a question about the selected symbol.";
      return;
    }
    request?.abort();
    const controller = request = new AbortController();
    submit.disabled = true;
    status.textContent = "Gathering evidence and preparing an answer...";
    result.replaceChildren();
    try {
      const response = await fetch(`${context.path}/questions`, {
        method: "POST",
        signal: controller.signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          revision_id: context.revision, target_symbol_id: context.symbol, question: text,
          include_evidence_packet: true,
        }),
      });
      if (controller.signal.aborted) return;
      if (!response.ok) {
        const error = response.headers.get("content-type")?.includes("application/json")
          ? (await response.json())?.error : null;
        if (controller.signal.aborted) return;
        status.textContent = response.status === 503
          ? 'Reasoning is disabled. To try it offline, set enabled="true" and provider="fake" in reasoning.local.xml on the server and restart it.'
          : response.status === 429 || error?.code === "LLM_RATE_LIMITED" ? "Too many questions. Wait a moment and try again."
          : error?.code === "LLM_INVALID_OUTPUT" ? "The model returned an invalid answer. Try again or choose another model."
          : ["LLM_CONFIGURATION_ERROR", "LLM_AUTH_ERROR", "LLM_PROVIDER_ERROR", "LLM_TIMEOUT"].includes(error?.code)
            ? error.message
          : `Reasoning is unavailable (HTTP ${response.status}). Check the server’s provider configuration and try again.`;
        return;
      }
      const body = await response.json();
      if (controller.signal.aborted) return;
      status.textContent = body.status === "INSUFFICIENT_EVIDENCE" ? "Not enough indexed evidence to answer confidently."
        : body.status === "NEEDS_CLARIFICATION" ? "The question needs clarification."
        : body.model_metadata.provider === "fake" ? "Offline demo answer (fake provider)." : "";
      renderAnswer(result, body, openEvidence);
    } catch (error) {
      if (!controller.signal.aborted) status.textContent = error instanceof SyntaxError
        ? "The reasoning server returned an unreadable answer." : "Could not reach the reasoning server. Try again.";
    } finally {
      if (request === controller) submit.disabled = false;
    }
  });
  return reset;
}

export function renderAnswer(result, body, openEvidence) {
  const anchor = (id) => `${result.id}-evidence-${id}`;
  const answer = body.answer;
  const packet = body.evidence_packet;
  const evidence = new Map((packet?.evidence || []).map((item) => [item.evidence_id, item]));
  const references = body.evidence_references.map((ref) => evidence.get(ref.evidence_id) ?? ref);
  const listedIds = new Set(references.map((ref) => ref.evidence_id));
  const cards = new Map();
  if (body.clarification) add(result, "p", body.clarification.hint ?? "Try a more specific question about this symbol.");
  if (answer) {
    add(result, "h4", "AI interpretation");
    add(result, "p", "An answer may be wrong even when it cites real evidence. Check the indexed facts below.");
    add(result, "p", answer.summary);
    for (const section of answer.sections ?? answer.findings ?? []) {
      const group = add(result, "div", "");
      add(group, "h5", section.heading ?? section.title);
      add(group, "p", section.content ?? section.reasoning);
      if (section.suggestion) add(group, "p", section.suggestion);
      const ids = [...new Set(section.evidence_ids)].filter((id) => listedIds.has(id));
      if (!ids.length) add(group, "p", "No verified evidence links for this claim.");
      for (const id of ids) {
        const link = add(group, "a", ` Evidence: ${id}`);
        link.href = `#${anchor(id)}`;
        link.addEventListener("click", (event) => {
          event.preventDefault();
          cards.get(id)?.focus();
        });
      }
    }
    if (answer.suggested_followups?.length && body.task_type === "INVESTIGATION") {
      add(result, "h4", "Suggested checks or missing information");
      const list = add(result, "ol", "");
      for (const followup of answer.suggested_followups) add(list, "li", followup);
    }
  }
  const limitations = [...new Set([
    ...(packet?.limitations ?? []), ...(answer?.limitations ?? []), ...(body.validation?.warnings ?? []),
  ])];
  if (packet?.context_budget?.truncated) limitations.push("Some evidence was omitted from the context.");
  if (!references.length) limitations.push("No indexed evidence links are available for this answer.");
  if (limitations.length) {
    add(result, "h4", "Limitations");
    const list = add(result, "ul", "");
    for (const limitation of limitations) add(list, "li", limitation);
  }
  if (!references.length) return;
  add(result, "h4", "Indexed evidence");
  const list = add(result, "ul", "");
  list.className = "items";
  for (const item of references) {
    const data = item.data ?? {};
    const row = add(list, "li", "");
    row.className = "call-list-item";
    row.id = anchor(item.evidence_id);
    row.tabIndex = -1;
    cards.set(item.evidence_id, row);
    add(row, "p", `${item.evidence_id} · ${item.type.toLowerCase().replaceAll("_", " ")}`);
    if (item.type === "DEPENDENCY_EDGE" && data.source && data.target) {
      add(row, "p", `${data.source} → ${data.target} · ${data.relationship} (${data.resolution_status})`);
    } else if (item.type === "STATIC_FINDING") {
      add(row, "p", data.summary ?? item.summary);
      if (data.description && !item.redacted) add(row, "p", data.description);
    } else if (item.symbol || item.summary) add(row, "p", item.symbol ?? item.summary);
    if (item.file_path) add(row, "p", `${item.file_path}${item.start_line ? `:${item.start_line}` : ""}`);
    if (item.redacted) add(row, "p", "Details were withheld from the reasoning provider by source policy.");
    if (item.symbol_version_id) {
      const button = add(row, "button", data.relationship === "CALLS" ? "Open call in explorer" : "Open in code explorer");
      button.type = "button";
      button.addEventListener("click", () => openEvidence(item));
    } else {
      add(row, "p", "No symbol is linked to this evidence.");
    }
  }
}
