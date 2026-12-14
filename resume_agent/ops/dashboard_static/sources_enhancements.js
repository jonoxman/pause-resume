(function () {
  "use strict";

  let initialized = false;

  const C = window.PauseResumeCommon || {};
  const { el, showToast, withButtonSpinner: withBtnSpinner, apiFetch } = C;

  function pr() {
    return window.PauseResume || {};
  }

  function removeManualJobLinksSection() {
    const card = el("sources-manual-jobs-card");
    if (card) {
      card.remove();
    }
    const grid = el("sources-enhancements-grid");
    if (grid) {
      grid.classList.add("sources-enhancements-grid--single");
    }
  }

  function bindBulkBoardsImport() {
    const ta = el("bulk-boards-textarea");
    const btn = el("bulk-boards-import-btn");
    const statusEl = el("bulk-boards-status");
    if (!btn) return;

    btn.addEventListener("click", async () => {
      const text = ta ? ta.value : "";
      if (!text.trim()) {
        showToast("Paste one or more career page URLs or board rows first.", "error");
        return;
      }

      await withBtnSpinner(btn, async () => {
        try {
          const res = await apiFetch("/api/sources/boards/bulk", {
            method: "POST",
            body: JSON.stringify({ text }),
          });
          const added = res?.added ?? 0;
          const skipped = res?.skipped ?? 0;
          const errors = Array.isArray(res?.errors) ? res.errors : [];
          let msg = `Added: ${added}, Skipped: ${skipped}`;
          if (errors.length) {
            msg += `, Errors: ${errors.length}`;
          }
          if (statusEl) {
            statusEl.textContent = errors.length
              ? `${msg}\n${errors.slice(0, 5).join("\n")}`
              : msg;
          }
          if (ta && errors.length === 0) {
            ta.value = "";
          }
          showToast(msg, errors.length && added === 0 ? "error" : "success");
          await Promise.all([pr().loadBoards?.(), pr().loadSummary?.()]);
        } catch (err) {
          if (statusEl) {
            statusEl.textContent = `Bulk import failed: ${err.message}`;
          }
          showToast(`Bulk import failed: ${err.message}`, "error");
        }
      }, "Importing...");
    });
  }

  function init() {
    if (initialized) return;
    initialized = true;

    removeManualJobLinksSection();
    bindBulkBoardsImport();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
