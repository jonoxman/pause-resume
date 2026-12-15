(function () {
  "use strict";

  const C = window.PauseResumeCommon;
  const { el, apiFetch, showToast, withButtonSpinner } = C;

  const answerPoolState = {
    items: [],
  };

  const SPLIT_MIN_WIDTH = 960;
  const splitState = {
    initialized: false,
    collapsed: null, // null | "answer-pool" | "app-profile"
    autoCollapsed: false,
    lastNarrow: null,
  };

  function getShell() {
    return window.PauseResumeShell || {};
  }

  function ensureFormResponsesSplitStyles() {
    if (document.getElementById("form-responses-split-styles")) return;
    const style = document.createElement("style");
    style.id = "form-responses-split-styles";
    style.textContent = `
      #tab-vault .vault-split-layout {
        display: flex;
        align-items: stretch;
        gap: 14px;
        width: 100%;
        min-width: 0;
      }
      #tab-vault .vault-split-col {
        flex: 1 1 0;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      #tab-vault .vault-split-col.is-collapsed {
        flex: 0 0 42px;
        width: 42px;
        min-width: 42px;
        max-width: 42px;
      }
      #tab-vault .vault-col-bar {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        padding: 8px 14px;
      }
      #tab-vault .vault-col-title {
        margin: 0;
        font-size: 14px;
        font-weight: 700;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      #tab-vault .vault-col-strip {
        display: none;
      }
      #tab-vault .vault-split-col.is-collapsed .vault-col-bar,
      #tab-vault .vault-split-col.is-collapsed .vault-subpanel {
        display: none !important;
      }
      #tab-vault .vault-split-col.is-collapsed .vault-col-strip {
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: flex-start;
        gap: 10px;
        width: 100%;
        min-height: 240px;
        height: 100%;
        padding: 10px 4px;
        background: var(--surface);
        border: 1px solid var(--border);
        border-radius: var(--radius);
        box-shadow: var(--shadow);
        cursor: pointer;
      }
      #tab-vault .vault-col-strip:hover {
        border-color: var(--accent-border);
        background: var(--surface-alt);
      }
      #tab-vault .vault-col-restore-btn {
        width: 28px;
        height: 28px;
        padding: 0;
        flex-shrink: 0;
      }
      #tab-vault .vault-col-strip-label {
        writing-mode: vertical-rl;
        text-orientation: mixed;
        font-size: 12px;
        font-weight: 700;
        color: var(--text-muted);
        letter-spacing: 0.03em;
        user-select: none;
      }
      #tab-vault .vault-split-col .vault-subpanel {
        display: flex;
        flex-direction: column;
        gap: 14px;
        flex: 1 1 auto;
        min-width: 0;
      }
      #vault-panel-app-profile .ap-field-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        flex-wrap: wrap;
      }
      #vault-panel-app-profile .ap-badge-resume {
        background: var(--success-soft);
        color: var(--success);
        border: 1px solid var(--success-border);
      }
      #vault-panel-app-profile .ap-badge-manual {
        background: var(--accent-soft);
        color: var(--accent);
        border: 1px solid var(--accent-border);
      }
      #vault-panel-app-profile .ap-badge-missing {
        background: var(--badge-neutral-bg);
        color: var(--text-muted);
        border: 1px solid var(--border);
      }
      #vault-panel-app-profile input::placeholder,
      #vault-panel-app-profile textarea::placeholder {
        color: var(--text-muted);
        opacity: 0.55;
      }
      #vault-panel-app-profile .ap-inline-row {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
      }
      #vault-panel-app-profile .ap-inline-row > input,
      #vault-panel-app-profile .ap-inline-row > select {
        flex: 1 1 180px;
        min-width: 0;
      }
      #vault-panel-app-profile .ap-kv-row {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
      }
      #vault-panel-app-profile .ap-kv-row > input {
        flex: 1 1 140px;
        min-width: 0;
      }
      #vault-panel-app-profile .ap-chip-list {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        margin: 6px 0;
      }
      #vault-panel-app-profile .ap-chip,
      #vault-panel-app-profile .ap-checkbox-chip,
      #vault-panel-app-profile .ap-pause-pill {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        padding: 4px 10px;
        border-radius: 999px;
        border: 1px solid var(--border);
        background: var(--surface-alt);
        font-size: 12px;
        font-weight: 600;
      }
      #vault-panel-app-profile .ap-chip button {
        appearance: none;
        border: none;
        background: transparent;
        color: var(--text-muted);
        cursor: pointer;
        font-size: 14px;
        line-height: 1;
        padding: 0 2px;
      }
      #vault-panel-app-profile .ap-edu-card {
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      #vault-panel-app-profile .ap-edu-grid {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 10px;
      }
      #vault-panel-app-profile .ap-edu-field-wide {
        grid-column: 1 / -1;
      }
      @media (max-width: 640px) {
        #vault-panel-app-profile .ap-edu-grid {
          grid-template-columns: minmax(0, 1fr);
        }
      }
    `;
    document.head.appendChild(style);
  }

  function isNarrowVaultViewport() {
    const w = window.innerWidth || document.documentElement.clientWidth || 1280;
    return w < SPLIT_MIN_WIDTH;
  }

  function applyVaultSplitState() {
    const leftCol = el("vault-col-answer-pool");
    const rightCol = el("vault-col-app-profile");
    const leftPanel = el("vault-panel-answer-pool");
    const rightPanel = el("vault-panel-app-profile");
    if (!leftCol || !rightCol) return;

    const leftCollapsed = splitState.collapsed === "answer-pool";
    const rightCollapsed = splitState.collapsed === "app-profile";

    leftCol.classList.toggle("is-collapsed", leftCollapsed);
    rightCol.classList.toggle("is-collapsed", rightCollapsed);

    if (leftPanel) leftPanel.classList.toggle("active", !leftCollapsed);
    if (rightPanel) rightPanel.classList.toggle("active", !rightCollapsed);

    const collapseLeftBtn = el("vault-collapse-answer-pool-btn");
    const collapseRightBtn = el("vault-collapse-app-profile-btn");
    if (collapseLeftBtn) collapseLeftBtn.setAttribute("aria-expanded", String(!leftCollapsed));
    if (collapseRightBtn) collapseRightBtn.setAttribute("aria-expanded", String(!rightCollapsed));
  }

  function collapseVaultColumn(col) {
    splitState.collapsed = col === "answer-pool" ? "answer-pool" : "app-profile";
    splitState.autoCollapsed = false;
    applyVaultSplitState();
  }

  function restoreVaultColumn(col) {
    const target = col === "app-profile" ? "app-profile" : "answer-pool";
    if (isNarrowVaultViewport()) {
      splitState.collapsed = target === "app-profile" ? "answer-pool" : "app-profile";
    } else {
      splitState.collapsed = null;
    }
    splitState.autoCollapsed = false;
    applyVaultSplitState();
    if (target === "app-profile") {
      window.dispatchEvent(
        new CustomEvent("pause-resume:vault-subtab", { detail: { subtab: "app-profile" } })
      );
    }
  }

  function syncVaultResponsiveLayout() {
    const narrow = isNarrowVaultViewport();
    if (narrow) {
      if (splitState.collapsed === null) {
        splitState.collapsed = "app-profile";
        splitState.autoCollapsed = true;
      }
    } else if (splitState.lastNarrow === true && splitState.autoCollapsed) {
      splitState.collapsed = null;
      splitState.autoCollapsed = false;
    }
    splitState.lastNarrow = narrow;
    applyVaultSplitState();
  }

  function buildSplitColumn(opts) {
    const col = document.createElement("div");
    col.id = opts.colId;
    col.className = `vault-split-col ${opts.sideClass}`;
    col.dataset.vaultCol = opts.key;

    const bar = document.createElement("div");
    bar.className = "card vault-col-bar";

    const title = document.createElement("h3");
    title.className = "vault-col-title";
    title.textContent = opts.title;
    bar.appendChild(title);

    const collapseBtn = document.createElement("button");
    collapseBtn.type = "button";
    collapseBtn.id = opts.collapseBtnId;
    collapseBtn.className = "btn btn-secondary btn-sm vault-col-collapse-btn";
    collapseBtn.setAttribute("aria-label", `Collapse ${opts.title}`);
    collapseBtn.setAttribute("aria-expanded", "true");
    collapseBtn.title = `Collapse ${opts.title}`;
    collapseBtn.textContent = opts.collapseText;
    collapseBtn.addEventListener("click", () => collapseVaultColumn(opts.key));
    bar.appendChild(collapseBtn);

    const strip = document.createElement("div");
    strip.id = opts.stripId;
    strip.className = "vault-col-strip";
    strip.setAttribute("role", "button");
    strip.tabIndex = 0;
    strip.setAttribute("aria-label", `Restore ${opts.title}`);

    const restoreBtn = document.createElement("button");
    restoreBtn.type = "button";
    restoreBtn.id = opts.restoreBtnId;
    restoreBtn.className = "btn btn-secondary btn-sm vault-col-restore-btn";
    restoreBtn.setAttribute("aria-label", `Restore ${opts.title}`);
    restoreBtn.title = `Restore ${opts.title}`;
    restoreBtn.textContent = opts.restoreIcon;
    strip.appendChild(restoreBtn);

    const stripLabel = document.createElement("span");
    stripLabel.className = "vault-col-strip-label";
    stripLabel.textContent = opts.title;
    strip.appendChild(stripLabel);

    const handleRestore = (ev) => {
      if (ev) ev.stopPropagation();
      restoreVaultColumn(opts.key);
    };
    restoreBtn.addEventListener("click", handleRestore);
    strip.addEventListener("click", handleRestore);
    strip.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        handleRestore(ev);
      }
    });

    col.appendChild(bar);
    col.appendChild(strip);
    if (opts.panel) {
      opts.panel.classList.add("active");
      col.appendChild(opts.panel);
    }
    return col;
  }

  function initFormResponsesLayout() {
    ensureFormResponsesSplitStyles();
    const tabVault = el("tab-vault");
    if (!tabVault || splitState.initialized) return;

    const subtabs = tabVault.querySelector(".vault-subtabs");
    if (subtabs) subtabs.remove();

    const poolPanel = el("vault-panel-answer-pool");
    const appPanel = el("vault-panel-app-profile");
    if (!poolPanel || !appPanel) return;

    const splitWrap = document.createElement("div");
    splitWrap.id = "vault-split-layout";
    splitWrap.className = "vault-split-layout";

    const leftCol = buildSplitColumn({
      key: "answer-pool",
      colId: "vault-col-answer-pool",
      sideClass: "vault-split-col-left",
      title: "Answer Pool",
      collapseBtnId: "vault-collapse-answer-pool-btn",
      collapseText: "\u00AB Collapse",
      stripId: "vault-strip-answer-pool",
      restoreBtnId: "vault-restore-answer-pool-btn",
      restoreIcon: "\u00BB",
      panel: poolPanel,
    });

    const rightCol = buildSplitColumn({
      key: "app-profile",
      colId: "vault-col-app-profile",
      sideClass: "vault-split-col-right",
      title: "Application Profile",
      collapseBtnId: "vault-collapse-app-profile-btn",
      collapseText: "Collapse \u00BB",
      stripId: "vault-strip-app-profile",
      restoreBtnId: "vault-restore-app-profile-btn",
      restoreIcon: "\u00AB",
      panel: appPanel,
    });

    splitWrap.appendChild(leftCol);
    splitWrap.appendChild(rightCol);
    tabVault.appendChild(splitWrap);

    splitState.initialized = true;
    syncVaultResponsiveLayout();

    window.addEventListener("resize", syncVaultResponsiveLayout);
    window.addEventListener("pause-resume:tab", (ev) => {
      if (ev?.detail?.tab === "vault") {
        syncVaultResponsiveLayout();
      }
    });
  }

  async function loadAnswerPool() {
    const params = new URLSearchParams();
    const q = el("vault-search").value.trim();
    const tag = el("vault-source-filter").value.trim();
    if (q) params.set("q", q);
    if (tag) params.set("tag", tag);
    const qs = params.toString();
    const data = await apiFetch(qs ? `/api/answer-pool?${qs}` : "/api/answer-pool");
    answerPoolState.items = data.items || [];
    const total = data.total ?? answerPoolState.items.length;
    const counts = data.counts || {};
    if (typeof counts.human === "number" && typeof counts.auto === "number") {
      el("vault-count-label").textContent = `${total} answers (${counts.human} Human · ${counts.auto} Auto)`;
    } else {
      el("vault-count-label").textContent = `${total} answers`;
    }
    renderAnswerPoolList();
  }

  function renderAnswerPoolList() {
    const { formatTimestamp } = getShell();
    const wrap = el("vault-list");
    wrap.innerHTML = "";
    if (!answerPoolState.items.length) {
      const p = document.createElement("p");
      p.className = "empty-cell";
      p.textContent = "No Answer Pool entries match your filter.";
      wrap.appendChild(p);
      return;
    }

    for (const ans of answerPoolState.items) {
      const tag = ans.tag === "Auto" ? "Auto" : "Human";
      const isAuto = tag === "Auto";

      const card = document.createElement("div");
      card.className = isAuto ? "vault-item vault-item-auto" : "vault-item";

      const head = document.createElement("div");
      head.className = "vault-item-head";

      const qInput = document.createElement("input");
      qInput.type = "text";
      qInput.className = "vault-question-input";
      qInput.value = ans.question_text || "";
      qInput.setAttribute("aria-label", "Question text");
      head.appendChild(qInput);

      const tagBadge = document.createElement("span");
      tagBadge.className = isAuto ? "badge badge-auto" : "badge badge-human";
      tagBadge.textContent = tag;
      head.appendChild(tagBadge);

      card.appendChild(head);

      if (isAuto) {
        const hint = document.createElement("p");
        hint.className = "vault-auto-hint";
        hint.textContent = "Auto-drafted — review & save to mark as Human";
        card.appendChild(hint);
      }

      const aTextarea = document.createElement("textarea");
      aTextarea.value = ans.answer_text || "";
      aTextarea.setAttribute("aria-label", "Answer text");
      card.appendChild(aTextarea);

      const foot = document.createElement("div");
      foot.className = "answer-item-foot";

      const ts = document.createElement("span");
      ts.className = "muted mono";
      ts.style.fontSize = "11px";
      ts.textContent = ans.updated_at ? `Updated ${formatTimestamp(ans.updated_at)}` : "";
      foot.appendChild(ts);

      const btns = document.createElement("div");
      btns.className = "action-buttons";

      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "btn btn-secondary btn-sm";
      saveBtn.textContent = "Save";
      saveBtn.addEventListener("click", async () => {
        await withButtonSpinner(saveBtn, async () => {
          try {
            await apiFetch(`/api/answer-pool/${ans.id}`, {
              method: "PUT",
              body: JSON.stringify({
                question_text: qInput.value,
                answer_text: aTextarea.value,
              }),
            });
            showToast(
              isAuto ? "Saved answer and marked as Human." : "Answer Pool entry updated.",
              "success"
            );
            await Promise.all([loadAnswerPool(), getShell().loadSummary()]);
          } catch (err) {
            showToast(`Failed to update Answer Pool entry: ${err.message}`, "error");
          }
        }, "Saving...");
      });
      btns.appendChild(saveBtn);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", async () => {
        await withButtonSpinner(delBtn, async () => {
          try {
            await apiFetch(`/api/answer-pool/${ans.id}`, { method: "DELETE" });
            showToast("Answer deleted from pool.", "success");
            await Promise.all([loadAnswerPool(), getShell().loadSummary()]);
          } catch (err) {
            showToast(`Delete failed: ${err.message}`, "error");
          }
        }, "Deleting...");
      });
      btns.appendChild(delBtn);

      foot.appendChild(btns);
      card.appendChild(foot);
      wrap.appendChild(card);
    }
  }

  function activateVaultSubtab(subtab) {
    initFormResponsesLayout();
    const target = subtab === "app-profile" ? "app-profile" : "answer-pool";
    restoreVaultColumn(target);
    window.dispatchEvent(
      new CustomEvent("pause-resume:vault-subtab", { detail: { subtab: target } })
    );
  }

  function bindAnswerPoolEvents() {
    initFormResponsesLayout();

    let searchTimer = null;
    el("vault-search").addEventListener("input", () => {
      window.clearTimeout(searchTimer);
      searchTimer = window.setTimeout(() => {
        loadAnswerPool().catch((e) => showToast(e.message, "error"));
      }, 220);
    });
    el("vault-source-filter").addEventListener("change", () => {
      loadAnswerPool().catch((e) => showToast(e.message, "error"));
    });

    el("vault-add-toggle-btn").addEventListener("click", () => {
      el("vault-add-form").classList.toggle("hidden");
    });
    el("vault-cancel-new-btn").addEventListener("click", () => {
      el("vault-add-form").classList.add("hidden");
      el("vault-new-question").value = "";
      el("vault-new-answer").value = "";
    });
    el("vault-save-new-btn").addEventListener("click", async () => {
      const qVal = el("vault-new-question").value;
      const aVal = el("vault-new-answer").value;
      if (!qVal.trim() || !aVal.trim()) {
        showToast("Please enter both a question and a reusable answer before saving.", "error");
        return;
      }
      const btn = el("vault-save-new-btn");
      await withButtonSpinner(btn, async () => {
        try {
          await apiFetch("/api/answer-pool", {
            method: "POST",
            body: JSON.stringify({
              question_text: qVal,
              answer_text: aVal,
              tag: "Human",
            }),
          });
          el("vault-new-question").value = "";
          el("vault-new-answer").value = "";
          el("vault-add-form").classList.add("hidden");
          showToast("Added Form Response to Answer Pool as Human.", "success");
          await Promise.all([loadAnswerPool(), getShell().loadSummary()]);
        } catch (err) {
          showToast(`Failed to add answer: ${err.message}`, "error");
        }
      }, "Saving...");
    });
  }

  window.PauseResumeQa = {
    loadAnswerPool,
    renderAnswerPoolList,
    bindAnswerPoolEvents,
    activateVaultSubtab,
    collapseVaultColumn,
    restoreVaultColumn,
    syncVaultResponsiveLayout,
    getVaultSplitState: () => ({ ...splitState }),
    loadVault: loadAnswerPool,
  };
})();
