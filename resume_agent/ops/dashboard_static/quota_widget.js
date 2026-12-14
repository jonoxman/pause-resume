(() => {
  "use strict";

  const C = window.PauseResumeCommon;
  const { el: byId, escapeHtml } = C;

  async function safeGet(url) {
    try {
      const resp = await fetch(url);
      if (!resp.ok) return null;
      return await resp.json().catch(() => null);
    } catch {
      return null;
    }
  }

  function quotaColorClass(pct) {
    if (pct > 50) return "quota-green";
    if (pct >= 25) return "quota-yellow";
    return "quota-red";
  }

  function createQuotaBarRow(label, rawPct) {
    const pct = Math.max(0, Math.min(100, Math.round(rawPct)));
    const colorCls = quotaColorClass(pct);

    const row = document.createElement("div");
    row.className = "quota-bar-row";

    const labelEl = document.createElement("span");
    labelEl.className = "quota-bar-row-label";
    labelEl.textContent = label;
    row.appendChild(labelEl);

    const wrap = document.createElement("div");
    wrap.className = "quota-bar-wrap";

    const track = document.createElement("div");
    track.className = "quota-bar-track";

    const fill = document.createElement("div");
    fill.className = `quota-bar-fill ${colorCls}`;
    fill.style.width = `${pct}%`;
    track.appendChild(fill);
    wrap.appendChild(track);

    const pctEl = document.createElement("span");
    pctEl.className = `quota-bar-pct ${colorCls}`;
    pctEl.style.left = `${pct}%`;
    pctEl.style.transform = `translateX(-${pct}%)`;
    pctEl.textContent = `${pct}%`;
    wrap.appendChild(pctEl);

    row.appendChild(wrap);
    return row;
  }

  function renderQuotaBar(data) {
    const container = byId("topbar-quota-groups");
    if (!container) return;

    if (!data || data.available === false) {
      container.innerHTML = `<span class="quota-muted">${escapeHtml(
        data?.message || data?.error || "AI Quota unavailable",
      )}</span>`;
      return;
    }

    const groups = Array.isArray(data.groups) ? data.groups : [];
    if (!groups.length) {
      container.innerHTML = `<span class="quota-muted">${escapeHtml(
        data.message || "No configured model families",
      )}</span>`;
      return;
    }

    container.innerHTML = "";
    for (const g of groups) {
      const pill = document.createElement("div");
      pill.className = "quota-group-pill";

      const nameEl = document.createElement("span");
      nameEl.className = "quota-group-name";
      nameEl.textContent = g.family || g.name || g.label || "Model";
      pill.appendChild(nameEl);

      const stack = document.createElement("div");
      stack.className = "quota-bars-stack";

      const weekly = g.weekly_pct ?? g.weekly_remaining_pct ?? g.weekly ?? null;
      const fiveHour =
        g.five_hour_pct ?? g.five_hour_remaining_pct ?? g.five_hour ?? g.session_pct ?? null;

      if (typeof weekly === "number" && Number.isFinite(weekly)) {
        stack.appendChild(createQuotaBarRow("Weekly", weekly));
      }

      if (typeof fiveHour === "number" && Number.isFinite(fiveHour)) {
        stack.appendChild(createQuotaBarRow("5-Hour", fiveHour));
      }

      if (
        (typeof weekly !== "number" || !Number.isFinite(weekly)) &&
        (typeof fiveHour !== "number" || !Number.isFinite(fiveHour))
      ) {
        const naEl = document.createElement("span");
        naEl.className = "quota-muted";
        naEl.textContent = "N/A";
        stack.appendChild(naEl);
      }

      pill.appendChild(stack);
      container.appendChild(pill);
    }
  }


  async function loadQuota(useRefresh = false) {
    try {
      let data = null;
      if (useRefresh) {
        const resp = await fetch("/api/ops/quota/refresh", { method: "POST" });
        if (resp.ok) {
          data = await resp.json().catch(() => null);
        }
      }
      if (!data) {
        data = await safeGet("/api/ops/quota");
      }
      renderQuotaBar(data);
    } catch {
      renderQuotaBar(null);
    }
  }

  // ---------------------------------------------------------------------------
  // Event Binding & Initialization
  // ---------------------------------------------------------------------------


  window.PauseResumeQuota = {
    renderQuotaBar,
    loadQuota,
  };
})();
