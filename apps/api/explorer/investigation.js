import { renderAnswer } from "./ask.js?v=3";
import { renderDiff } from "./diff-view.js";

export function setupInvestigation({ scope, openEvidence }) {
  const field = (name) => document.getElementById(`investigation-${name}`);
  const panel = document.getElementById("investigation");
  const form = field("form"), submit = field("submit"), status = field("status"), result = field("result");
  const review = field("review"), draft = field("draft"), followup = field("followup");
  const followupForm = field("followup-form"), shareFollowup = field("followup-share");
  const revise = field("revise"), download = field("download"), restore = field("restore");
  const apply = field("apply");
  const preview = field("diff-preview");
  const reviewStatus = field("review-status");
  let request, pdfRequest, original, previousDraft, applied;
  let previewTimer;

  function updatePreview() {
    clearTimeout(previewTimer);
    renderDiff(preview, draft.value);
  }

  function syncControls() {
    const busy = Boolean(request);
    submit.disabled = busy || Boolean(pdfRequest);
    draft.readOnly = busy;
    revise.disabled = busy || !draft.value.trim();
    download.disabled = !draft.value.trim();
    restore.disabled = busy;
    apply.disabled = busy || applied || !draft.value.trim();
  }

  function resetReview() {
    original = previousDraft = null;
    applied = false;
    followupForm.reset();
    draft.value = reviewStatus.textContent = "";
    updatePreview();
    field("edit-diff").open = false;
    review.hidden = restore.hidden = true;
  }

  draft.addEventListener("input", () => {
    shareFollowup.checked = false;
    clearTimeout(previewTimer);
    previewTimer = setTimeout(updatePreview, 150);
    syncControls();
  });
  followup.addEventListener("input", () => { shareFollowup.checked = false; });
  restore.addEventListener("click", () => {
    draft.value = previousDraft;
    updatePreview();
    previousDraft = null;
    restore.hidden = true;
    shareFollowup.checked = false;
    reviewStatus.textContent = "Previous draft restored.";
    syncControls();
  });
  download.addEventListener("click", () => {
    const url = URL.createObjectURL(new Blob([draft.value], { type: "text/x-diff" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "codegraph-proposal.diff";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  apply.addEventListener("click", async () => {
    if (!original || request || applied || !draft.value.trim()) return;
    if (!confirm("Apply this exact diff to the indexed local Git checkout? CodeGraph will modify its files without committing or running tests.")) return;
    const controller = request = new AbortController();
    syncControls();
    reviewStatus.textContent = "Applying reviewed diff…";
    try {
      const response = await fetch(`${original.path}/patches/apply`, {
        method: "POST", signal: controller.signal, headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision_id: original.payload.revision_id, diff: draft.value, approved: true }),
      });
      const body = await response.json();
      if (controller.signal.aborted) return;
      if (!response.ok) {
        reviewStatus.textContent = body.error?.message || (typeof body.detail === "string" ? body.detail
          : `Patch application was refused (HTTP ${response.status}).`);
        return;
      }
      applied = true;
      reviewStatus.textContent = `Applied to ${body.changed_files.join(", ")}. No tests or benchmarks were run. Refresh the index to see the changes.`;
    } catch {
      if (!controller.signal.aborted) reviewStatus.textContent = "Could not verify application. Inspect the checkout before retrying.";
    } finally {
      if (request === controller) {
        request = null;
        syncControls();
      }
    }
  });

  field("pdf").addEventListener("change", async () => {
    pdfRequest?.abort();
    pdfRequest = null;
    const file = field("pdf").files[0];
    field("text").value = "";
    field("share").checked = false;
    field("pdf-status").textContent = "";
    syncControls();
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      field("pdf-status").textContent = "Choose a PDF no larger than 2 MiB.";
      return;
    }
    const controller = pdfRequest = new AbortController();
    syncControls();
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
        syncControls();
      }
    }
  });
  form.addEventListener("input", (event) => {
    if (event.target !== field("share")) field("share").checked = false;
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const context = scope();
    if (!context || request || pdfRequest || !field("share").checked) return;
    void investigate(context.path, {
      revision_id: context.revision, target_symbol_id: context.symbol, kind: field("kind").value,
      expected: field("expected").value, actual: field("actual").value, reproduction: field("repro").value,
      search_terms: field("search").value, pdf_text: field("text").value, share_report: true,
    });
  });
  followupForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const instruction = followup.value.trim();
    if (!original || request || !draft.value.trim() || !instruction || !shareFollowup.checked) return;
    shareFollowup.checked = false;
    void investigate(original.path, { ...original.payload, diff_revision: { instruction, draft: draft.value } });
  });

  async function investigate(path, payload) {
    const revising = Boolean(payload.diff_revision);
    const message = revising ? reviewStatus : status;
    const controller = request = new AbortController();
    syncControls();
    message.textContent = revising ? "Revising the draft…" : "Investigating the active snapshot…";
    try {
      const response = await fetch(`${path}/investigations`, {
        method: "POST", signal: controller.signal, headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (controller.signal.aborted) return;
      const body = await response.json();
      if (controller.signal.aborted) return;
      if (!response.ok) {
        message.textContent = response.status === 503
          ? "Investigation needs a reasoning provider. Search and graph navigation are still available."
          : typeof body.detail === "string" ? body.detail
            : `Investigation could not complete (HTTP ${response.status}). Check the report or provider and retry.`;
        return;
      }
      if (!revising) resetReview();
      status.textContent = body.status === "NEEDS_CLARIFICATION" ? "More information is needed."
        : body.model_metadata.provider === "fake" ? "Offline demo (fake provider)."
        : "Review the evidence and proposed next steps.";
      result.replaceChildren();
      renderAnswer(result, body, openEvidence);
      if (body.proposed_diff) {
        if (revising) {
          previousDraft = payload.diff_revision.draft;
          restore.hidden = false;
          followup.value = "";
          reviewStatus.textContent = "Revised diff ready. Review it before downloading.";
        } else {
          original = { path, payload };
        }
        draft.value = body.proposed_diff;
        updatePreview();
        review.hidden = false;
      } else if (revising) {
        reviewStatus.textContent = "No revised diff was returned. Your draft was kept.";
      } else if (body.status === "COMPLETED") {
        const noDiff = document.createElement("p");
        noDiff.textContent = "No grounded diff. A diff requires visible indexed source and a supported exact edit.";
        result.append(noDiff);
      }
    } catch {
      if (!controller.signal.aborted) message.textContent = "Could not read the investigation response. Try again.";
    } finally {
      if (request === controller) {
        request = null;
        syncControls();
      }
    }
  }
  return () => {
    request?.abort();
    pdfRequest?.abort();
    request = pdfRequest = null;
    form.reset();
    resetReview();
    field("pdf-status").textContent = status.textContent = "";
    result.replaceChildren();
    syncControls();
    panel.hidden = !scope();
  };
}
