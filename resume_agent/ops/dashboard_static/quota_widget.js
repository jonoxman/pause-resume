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

  const SVG_NS = "http://www.w3.org/2000/svg";

  function extractProviderName(defaultModel, group) {
    const raw = String(defaultModel || "").trim();
    if (raw) {
      const low = raw.toLowerCase();
      if (low.includes("gemini")) return "gemini";
      if (low.includes("claude")) return "claude";
      if (low.includes("gpt")) return "gpt";
      if (low.includes("openai")) return "openai";
      if (low.includes("anthropic")) return "anthropic";
      if (raw.includes("/")) return raw.split("/")[0].toLowerCase();
      if (raw.includes("-")) return raw.split("-")[0].toLowerCase();
      return low;
    }
    const fam = String(group?.family || "").trim();
    if (fam) {
      if (fam.toLowerCase() === "claude_gpt") return "claude";
      return fam;
    }
    return String(group?.name || group?.label || "AI");
  }

  function formatRelativeResetTime(rawReset, nowMs = Date.now()) {
    if (rawReset === null || rawReset === undefined) return "";
    const text = String(rawReset).trim();
    if (!text) return "";

    const parsedMs = Date.parse(text);
    if (!Number.isFinite(parsedMs)) {
      return /^in\s+/i.test(text) ? `Resets ${text}` : `Resets ${text}`;
    }

    const diffSec = Math.round((parsedMs - nowMs) / 1000);
    if (diffSec <= 0) {
      return "Resets soon";
    }
    if (diffSec < 60) {
      return "Resets in less than a minute";
    }

    const totalMins = Math.round(diffSec / 60);
    if (totalMins < 60) {
      return `Resets in ${totalMins} ${totalMins === 1 ? "minute" : "minutes"}`;
    }

    const totalHours = Math.floor(totalMins / 60);
    const remMins = totalMins % 60;
    if (totalHours < 24) {
      if (remMins === 0) {
        return `Resets in ${totalHours} ${totalHours === 1 ? "hour" : "hours"}`;
      }
      if (totalHours < 6) {
        return `Resets in ${totalHours} ${totalHours === 1 ? "hour" : "hours"} ${remMins} ${remMins === 1 ? "minute" : "minutes"}`;
      }
      const roundedHours = Math.round(totalMins / 60);
      return `Resets in ${roundedHours} ${roundedHours === 1 ? "hour" : "hours"}`;
    }

    const days = Math.floor(totalHours / 24);
    const remHours = totalHours % 24;
    if (remHours === 0) {
      return `Resets in ${days} ${days === 1 ? "day" : "days"}`;
    }
    return `Resets in ${days} ${days === 1 ? "day" : "days"} ${remHours} ${remHours === 1 ? "hour" : "hours"}`;
  }

  function createQuotaPeriodSvg(kind) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", `quota-icon ${kind === "weekly" ? "quota-icon-weekly" : "quota-icon-5h"}`);
    svg.setAttribute("width", "12");
    svg.setAttribute("height", "12");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");

    if (kind === "weekly") {
      svg.innerHTML =
        '<rect x="3" y="4" width="18" height="18" rx="2" ry="2"></rect>' +
        '<line x1="16" y1="2" x2="16" y2="6"></line>' +
        '<line x1="8" y1="2" x2="8" y2="6"></line>' +
        '<line x1="3" y1="10" x2="21" y2="10"></line>' +
        '<path d="M9.5 13.5h5l-3.5 6"></path>';
    } else {
      svg.innerHTML =
        '<circle cx="12" cy="12" r="9"></circle>' +
        '<polyline points="12 7 12 12 15.5 14"></polyline>';
    }
    return svg;
  }

  function createCompactPctSpan(kind, rawPct) {
    const pct = Math.max(0, Math.min(100, Math.round(rawPct)));
    const label = kind === "weekly" ? "Weekly" : "5-Hour";
    const span = document.createElement("span");
    span.className = `quota-compact-item quota-metric ${quotaColorClass(pct)}`;
    span.title = `${label}: ${pct}%`;
    span.setAttribute("aria-label", `${label}: ${pct}%`);
    span.appendChild(createQuotaPeriodSvg(kind));
    const pctText = document.createElement("span");
    pctText.className = "quota-compact-pct";
    pctText.textContent = `${pct}%`;
    span.appendChild(pctText);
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
          rst.textContent = formatRelativeResetTime(g.five_hour_resets);
          rst.title = String(g.five_hour_resets);
          row.appendChild(rst);
        }
        stack.appendChild(row);
      }

      if (typeof weekly === "number" && Number.isFinite(weekly)) {
        const row = createQuotaBarRow("Weekly", weekly);
        if (g.weekly_resets) {
          const rst = document.createElement("span");
          rst.className = "quota-reset-meta";
          rst.textContent = formatRelativeResetTime(g.weekly_resets);
          rst.title = String(g.weekly_resets);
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
      nameEl.textContent = extractProviderName(data.default_model, g);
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
        compact.appendChild(createCompactPctSpan("weekly", weekly));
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

    const syncPopoverWidth = () => {
      const barRect = bar.getBoundingClientRect();
      if (barRect.width > 0) {
        popover.style.minWidth = `${Math.ceil(barRect.width)}px`;
      }
      popover.style.right = "0";
      popover.style.left = "auto";
      const popRect = popover.getBoundingClientRect();
      if (popRect.left < 8) {
        popover.style.right = `${Math.floor(popRect.left - 8)}px`;
      }
    };

    const setOpen = (open) => {
      popover.classList.toggle("hidden", !open);
      bar.classList.toggle("is-popover-open", open);
      bar.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) {
        syncPopoverWidth();
      } else {
        popover.style.minWidth = "";
        popover.style.right = "";
        popover.style.left = "";
      }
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
    window.addEventListener("resize", () => {
      if (!popover.classList.contains("hidden")) {
        syncPopoverWidth();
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
    extractProviderName,
    formatRelativeResetTime,
  };
})();
