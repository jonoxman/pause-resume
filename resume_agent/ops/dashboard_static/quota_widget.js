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

  function createCompactPctSpan(prefix, rawPct) {
    const pct = Math.max(0, Math.min(100, Math.round(rawPct)));
    const span = document.createElement("span");
    span.className = `quota-compact-item quota-metric ${quotaColorClass(pct)}`;
    span.textContent = `${prefix}:${pct}%`;
    return span;
  }

  function renderQuotaPopover(data) {
    const popover = byId("topbar-quota-popover");
    if (!popover) return;
    popover.innerHTML = "";

    const header = document.createElement("div");
    header.className = "topbar-popover-header";
    const title = document.createElement("span");
    title.className = "topbar-popover-title";
    title.textContent = data?.default_model ? `AI Quota (${data.default_model})` : "AI Quota";
    header.appendChild(title);
    popover.appendChild(header);

    if (!data || data.ok === false || data.available === false) {
      const msg = document.createElement("div");
      msg.className = "quota-muted";
      msg.textContent = data?.message || data?.error || "AI Quota unavailable";
      popover.appendChild(msg);
      return;
    }

    const groups = Array.isArray(data.groups) ? data.groups : [];
    if (!groups.length) {
      const msg = document.createElement("div");
      msg.className = "quota-muted";
      msg.textContent = data.message || "No configured model";
      popover.appendChild(msg);
      return;
    }

    for (const g of groups) {
      const card = document.createElement("div");
      card.className = "quota-popover-group";

      const name = document.createElement("div");
      name.className = "quota-popover-group-name";
      name.textContent = g.label || g.family || g.name || "Model";
      card.appendChild(name);

      const stack = document.createElement("div");
      stack.className = "quota-popover-bars";

      const fiveHour =
        g.five_hour_pct ?? g.five_hour_remaining_pct ?? g.five_hour ?? g.session_pct ?? null;
      const weekly = g.weekly_pct ?? g.weekly_remaining_pct ?? g.weekly ?? null;

      if (typeof fiveHour === "number" && Number.isFinite(fiveHour)) {
        const row = createQuotaBarRow("5-Hour", fiveHour);
        if (g.five_hour_resets) {
          const rst = document.createElement("span");
          rst.className = "quota-reset-meta";
          rst.textContent = `Resets ${g.five_hour_resets}`;
          row.appendChild(rst);
        }
        stack.appendChild(row);
      }

      if (typeof weekly === "number" && Number.isFinite(weekly)) {
        const row = createQuotaBarRow("Weekly", weekly);
        if (g.weekly_resets) {
          const rst = document.createElement("span");
          rst.className = "quota-reset-meta";
          rst.textContent = `Resets ${g.weekly_resets}`;
          row.appendChild(rst);
        }
        stack.appendChild(row);
      }

      card.appendChild(stack);
      popover.appendChild(card);
    }
  }

  function renderQuotaBar(data) {
    const container = byId("topbar-quota-groups");
    if (!container) return;

    renderQuotaPopover(data);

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
      nameEl.textContent = data.default_model || g.family || g.name || g.label || "Model";
      pill.appendChild(nameEl);

      const stack = document.createElement("div");
      stack.className = "quota-bars-stack";

      const compact = document.createElement("div");
      compact.className = "quota-compact-readout";

      const weekly = g.weekly_pct ?? g.weekly_remaining_pct ?? g.weekly ?? null;
      const fiveHour =
        g.five_hour_pct ?? g.five_hour_remaining_pct ?? g.five_hour ?? g.session_pct ?? null;

      if (typeof weekly === "number" && Number.isFinite(weekly)) {
        stack.appendChild(createQuotaBarRow("Weekly", weekly));
        compact.appendChild(createCompactPctSpan("Wk", weekly));
      }

      if (typeof fiveHour === "number" && Number.isFinite(fiveHour)) {
        stack.appendChild(createQuotaBarRow("5-Hour", fiveHour));
        compact.appendChild(createCompactPctSpan("5h", fiveHour));
      }

      if (
        (typeof weekly !== "number" || !Number.isFinite(weekly)) &&
        (typeof fiveHour !== "number" || !Number.isFinite(fiveHour))
      ) {
        const naEl = document.createElement("span");
        naEl.className = "quota-muted";
        naEl.textContent = "N/A";
        stack.appendChild(naEl);

        const naCompact = document.createElement("span");
        naCompact.className = "quota-muted";
        naCompact.textContent = "N/A";
        compact.appendChild(naCompact);
      }

      pill.appendChild(stack);
      pill.appendChild(compact);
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
      if (useRefresh && window.PauseResumeNotifications?.loadNotifications) {
        window.PauseResumeNotifications.loadNotifications();
      }
    } catch {
      renderQuotaBar(null);
    }
  }

  // ---------------------------------------------------------------------------
  // Event Binding & Initialization
  // ---------------------------------------------------------------------------

  function bindQuotaPopover() {
    const bar = byId("topbar-quota-bar");
    const popover = byId("topbar-quota-popover");
    if (!bar || !popover || bar.dataset.popoverBound) return;
    bar.dataset.popoverBound = "1";

    const setOpen = (open) => {
      popover.classList.toggle("hidden", !open);
      bar.classList.toggle("is-popover-open", open);
    };

    bar.addEventListener("click", (e) => {
      if (e.target && e.target.closest("#topbar-quota-popover")) return;
      setOpen(popover.classList.contains("hidden"));
    });
    bar.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        setOpen(popover.classList.contains("hidden"));
      } else if (e.key === "Escape") {
        setOpen(false);
      }
    });
    document.addEventListener("click", (e) => {
      if (!bar.contains(e.target)) {
        setOpen(false);
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindQuotaPopover);
  } else {
    bindQuotaPopover();
  }


  window.PauseResumeQuota = {
    renderQuotaBar,
    loadQuota,
  };
})();
