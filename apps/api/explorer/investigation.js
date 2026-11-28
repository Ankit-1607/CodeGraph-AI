import { renderAnswer } from "./ask.js?v=3";

export function setupInvestigation({ scope, openEvidence }) {
  const field = (name) => document.getElementById(`investigation-${name}`);
  const panel = document.getElementById("investigation");
  const form = field("form"), submit = field("submit"), status = field("status"), result = field("result");
  let request, pdfRequest;
  field("pdf").addEventListener("change", async () => {
    pdfRequest?.abort();
    const file = field("pdf").files[0];
    field("text").value = "";
    field("share").checked = false;
    field("pdf-status").textContent = "";
    submit.disabled = Boolean(request);
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      field("pdf-status").textContent = "Choose a PDF no larger than 2 MiB.";
      return;
    }
    const controller = pdfRequest = new AbortController();
    submit.disabled = true;
    field("pdf-status").textContent = "Extracting text on the local server…";
    try {
      const response = await fetch("/api/v1/investigation-pdf", {
        method: "POST", body: file, headers: { "Content-Type": "application/pdf" }, signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      const body = await response.json();
      if (controller.signal.aborted) return;
      if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "PDF import failed.");
      field("text").value = body.text;
      field("share").checked = false;
      field("pdf-status").textContent = body.truncated
        ? "Preview was truncated. Paste any missing details before investigating."
        : "Review the extracted text before sending it.";
    } catch (error) {
      if (!controller.signal.aborted) field("pdf-status").textContent = error.message;
    } finally {
      if (pdfRequest === controller) {
        pdfRequest = null;
        submit.disabled = Boolean(request);
      }
    }
  });
  form.addEventListener("input", (event) => {
    if (event.target !== field("share")) field("share").checked = false;
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const context = scope();
    if (!context || request || pdfRequest || !field("share").checked) return;
    const controller = request = new AbortController();
    submit.disabled = true;
    result.replaceChildren();
    status.textContent = "Investigating the active snapshot…";
    try {
      const response = await fetch(`${context.path}/investigations`, {
        method: "POST", signal: controller.signal, headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          revision_id: context.revision, target_symbol_id: context.symbol, kind: field("kind").value,
          expected: field("expected").value, actual: field("actual").value, reproduction: field("repro").value,
          search_terms: field("search").value, pdf_text: field("text").value, share_report: true,
        }),
      });
      if (controller.signal.aborted) return;
      if (!response.ok) {
        status.textContent = response.status === 503
          ? "Investigation needs a reasoning provider. Search and graph navigation are still available."
          : `Investigation could not complete (HTTP ${response.status}). Check the report or provider and retry.`;
        return;
      }
      const body = await response.json();
      if (controller.signal.aborted) return;
      status.textContent = body.status === "NEEDS_CLARIFICATION" ? "More information is needed."
        : body.model_metadata.provider === "fake" ? "Offline demo (fake provider)."
        : "Review the evidence and proposed next steps.";
      renderAnswer(result, body, openEvidence);
      if (body.proposed_diff) {
        const heading = document.createElement("h4"), diff = document.createElement("pre");
        heading.textContent = "Proposed diff — not applied, tested, or benchmarked";
        diff.textContent = body.proposed_diff;
        result.append(heading, diff);
      } else if (body.status === "COMPLETED") {
        const noDiff = document.createElement("p");
        noDiff.textContent = "No grounded diff. A diff requires visible indexed source and a supported exact edit.";
        result.append(noDiff);
      }
    } catch {
      if (!controller.signal.aborted) status.textContent = "Could not reach the investigation server. Try again.";
    } finally {
      if (request === controller) {
        request = null;
        submit.disabled = Boolean(pdfRequest);
      }
    }
  });
  return () => {
    request?.abort();
    pdfRequest?.abort();
    request = pdfRequest = null;
    form.reset();
    field("pdf-status").textContent = status.textContent = "";
    result.replaceChildren();
    submit.disabled = false;
    panel.hidden = !scope();
  };
}
