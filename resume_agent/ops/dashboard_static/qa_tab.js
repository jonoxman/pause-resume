(function () {
  "use strict";

  const C = window.PauseResumeCommon;
  const { el, apiFetch, showToast, withButtonSpinner } = C;

  const answerPoolState = {
    items: [],
  };

  function getShell() {
    return window.PauseResumeShell || {};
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
    const target = subtab === "app-profile" ? "app-profile" : "answer-pool";
    document.querySelectorAll("#tab-vault [data-vault-subtab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.vaultSubtab === target);
    });
    const poolPanel = el("vault-panel-answer-pool");
    const appPanel = el("vault-panel-app-profile");
    if (poolPanel) poolPanel.classList.toggle("active", target === "answer-pool");
    if (appPanel) appPanel.classList.toggle("active", target === "app-profile");
    window.dispatchEvent(
      new CustomEvent("pause-resume:vault-subtab", { detail: { subtab: target } })
    );
  }

  function bindAnswerPoolEvents() {
    document.querySelectorAll("#tab-vault [data-vault-subtab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activateVaultSubtab(btn.dataset.vaultSubtab);
      });
    });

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
    loadVault: loadAnswerPool,
  };
})();
