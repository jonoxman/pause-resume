(function () {
  "use strict";

  let initialized = false;

  function pr() {
    return window.PauseResume || {};
  }

  function el(id) {
    return document.getElementById(id);
  }

  function showToast(msg, kind) {
    if (typeof pr().showToast === "function") {
      pr().showToast(msg, kind || "info");
    }
  }

  async function withBtnSpinner(btn, asyncFn, label) {
    if (typeof pr().withButtonSpinner === "function") {
      return await pr().withButtonSpinner(btn, asyncFn, label);
    }
    if (btn) btn.disabled = true;
    try {
      return await asyncFn();
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function apiFetch(url, opts) {
    if (typeof pr().apiFetch === "function") {
      return pr().apiFetch(url, opts);
    }
    const res = await fetch(url, opts);
    if (!res.ok) {
      let detail = res.statusText;
      try {
        const body = await res.json();
        detail = body.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    return res.json();
  }

  function countNonEmptyLinks(text) {
    return String(text || "")
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter((line) => line && !line.startsWith("#")).length;
  }

  function updateManualLinksCount(explicitCount) {
    const countEl = el("manual-jobs-count");
    const ta = el("manual-jobs-textarea");
    if (!countEl) return;
    const count =
      typeof explicitCount === "number" && Number.isFinite(explicitCount)
        ? explicitCount
        : countNonEmptyLinks(ta ? ta.value : "");
    countEl.textContent = `${count} ${count === 1 ? "link" : "links"}`;
  }

  async function loadManualJobs() {
    const ta = el("manual-jobs-textarea");
    if (!ta) return;
    const res = await apiFetch("/api/sources/manual-jobs");
    ta.value = res?.content || "";
    updateManualLinksCount(
      typeof res?.line_count === "number" ? res.line_count : undefined
    );
  }

  function bindManualJobsEditor() {
    const ta = el("manual-jobs-textarea");
    const saveBtn = el("manual-jobs-save-btn");
    const clearBtn = el("manual-jobs-clear-btn");
    const importBtn = el("manual-jobs-import-btn");
    const statusEl = el("manual-jobs-status");

    if (ta) {
      ta.addEventListener("input", () => {
        updateManualLinksCount();
      });
    }

    if (saveBtn) {
      saveBtn.addEventListener("click", async () => {
        const content = ta ? ta.value : "";
        await withBtnSpinner(saveBtn, async () => {
          try {
            const res = await apiFetch("/api/sources/manual-jobs", {
              method: "PUT",
              body: JSON.stringify({ content }),
            });
            const count =
              typeof res?.line_count === "number"
                ? res.line_count
                : countNonEmptyLinks(content);
            updateManualLinksCount(count);
            if (statusEl) {
              statusEl.textContent = `Saved ${count} ${count === 1 ? "link" : "links"} to jobs.txt.`;
            }
            showToast("Manual job links saved.", "success");
          } catch (err) {
            if (statusEl) {
              statusEl.textContent = `Save failed: ${err.message}`;
            }
            showToast(`Failed to save links: ${err.message}`, "error");
          }
        }, "Saving...");
      });
    }

    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        if (ta) {
          ta.value = "";
          ta.focus();
        }
        updateManualLinksCount(0);
        if (statusEl) {
          statusEl.textContent = "Editor cleared. Click Save Links to persist.";
        }
      });
    }

    if (importBtn) {
      importBtn.addEventListener("click", async () => {
        await withBtnSpinner(importBtn, async () => {
          try {
            const res = await apiFetch("/api/sources/manual-jobs/import", {
              method: "POST",
            });
            const imported = res?.imported ?? 0;
            const skipped = res?.skipped ?? 0;
            const errors = Array.isArray(res?.errors) ? res.errors : [];
            let msg = `Imported: ${imported}, Skipped: ${skipped}`;
            if (errors.length) {
              msg += `, Errors: ${errors.length}`;
            }
            if (statusEl) {
              statusEl.textContent = errors.length
                ? `${msg}\n${errors.slice(0, 5).join("\n")}`
                : msg;
            }
            showToast(msg, errors.length && imported === 0 ? "error" : "success");
            await Promise.all([pr().loadJobs?.(), pr().loadSummary?.()]);
          } catch (err) {
            if (statusEl) {
              statusEl.textContent = `Import failed: ${err.message}`;
            }
            showToast(`Import links failed: ${err.message}`, "error");
          }
        }, "Importing...");
      });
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

    bindManualJobsEditor();
    bindBulkBoardsImport();

    window.addEventListener("pause-resume:tab", (ev) => {
      if (ev && ev.detail && ev.detail.tab === "boards") {
        loadManualJobs().catch(() => {});
      }
    });

    window.addEventListener("pause-resume:refresh", () => {
      loadManualJobs().catch(() => {});
    });

    loadManualJobs().catch(() => {});
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
