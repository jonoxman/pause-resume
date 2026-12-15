(function () {
  "use strict";

  const C = window.PauseResumeCommon;
  const { el, apiFetch, showToast, dismissToast, renderNoticeBar, withButtonSpinner, emit } = C;

  function getSystemTheme() {
    if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
      return "dark";
    }
    return "light";
  }

  function applyTheme(theme, explicitOverride = false) {
    const clean = theme === "dark" ? "dark" : "light";
    if (explicitOverride) {
      document.documentElement.dataset.theme = clean;
    } else {
      delete document.documentElement.dataset.theme;
    }
    const btn = el("theme-toggle-btn");
    if (btn) {
      const effective = document.documentElement.dataset.theme || getSystemTheme();
      const sunIcon = btn.querySelector(".theme-icon-sun");
      const moonIcon = btn.querySelector(".theme-icon-moon");
      if (sunIcon && moonIcon) {
        sunIcon.classList.toggle("hidden", effective !== "dark");
        moonIcon.classList.toggle("hidden", effective === "dark");
      }
      btn.setAttribute("aria-pressed", effective === "dark" ? "true" : "false");
    }
  }

  function initTheme() {
    applyTheme(getSystemTheme(), false);
    if (window.matchMedia) {
      const mq = window.matchMedia("(prefers-color-scheme: dark)");
      if (typeof mq.addEventListener === "function") {
        mq.addEventListener("change", () => {
          if (!document.documentElement.dataset.theme) {
            applyTheme(getSystemTheme(), false);
          }
        });
      }
    }
  }

  function toggleTheme() {
    const current = document.documentElement.dataset.theme || getSystemTheme();
    const next = current === "dark" ? "light" : "dark";
    applyTheme(next, true);
  }

  function statusBadgeClass(status) {
    switch (status) {
      case "SUBMITTED":
      case "OFFER":
        return "badge badge-success";
      case "SCREENING":
      case "INTERVIEWING":
      case "AI_FILTER_PASSED":
        return "badge badge-info";
      case "TAILORED":
      case "READY_FOR_REVIEW":
        return "badge badge-accent";
      case "PREFILTER_PASSED":
        return "badge badge-neutral";
      case "CLOSED_OR_SKIPPED":
      case "GHOSTED":
        return "badge badge-warn";
      case "FAILED":
      case "REJECTED":
      case "REJECTED_LLM":
      case "REJECTED_RULES":
        return "badge badge-danger";
      default:
        return "badge badge-neutral";
    }
  }

  function formatTimestamp(iso) {
    if (!iso) return "-";
    return String(iso).replace("T", " ").replace("+00:00", "Z").slice(0, 19);
  }

  function attachScrollJumpTop(scrollEl) {
    if (!scrollEl || scrollEl.dataset.jumpTopAttached) return;
    scrollEl.dataset.jumpTopAttached = "1";
    let host = scrollEl.parentElement;
    if (host && !host.classList.contains("scroll-jump-host")) {
      const wrapper = document.createElement("div");
      wrapper.className = "scroll-jump-host";
      host.insertBefore(wrapper, scrollEl);
      wrapper.appendChild(scrollEl);
      host = wrapper;
    } else if (!host) {
      host = scrollEl;
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "jump-top-btn hidden";
    btn.setAttribute("aria-label", "Jump to top");
    btn.title = "Jump to top";
    btn.textContent = "↑ Top";
    host.appendChild(btn);

    const updateVisibility = () => {
      btn.classList.toggle("hidden", scrollEl.scrollTop <= 80);
    };
    scrollEl.addEventListener("scroll", updateVisibility, { passive: true });
    updateVisibility();

    btn.addEventListener("click", () => {
      const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (reduced || scrollEl.scrollTop <= 0) {
        scrollEl.scrollTop = 0;
        return;
      }
      const start = scrollEl.scrollTop;
      const duration = 500;
      const startTime = performance.now();
      function step(now) {
        const elapsed = now - startTime;
        const t = Math.min(1, elapsed / duration);
        const eased = 1 - Math.pow(1 - t, 3);
        scrollEl.scrollTop = Math.round(start * (1 - eased));
        if (t < 1) {
          window.requestAnimationFrame(step);
        }
      }
      window.requestAnimationFrame(step);
    });
  }

  function makeCardCollapsible(cardEl) {
    if (!cardEl || cardEl.dataset.collapsibleAttached) return;
    cardEl.dataset.collapsibleAttached = "1";
    const header = cardEl.querySelector(":scope > .card-header") || cardEl.querySelector(":scope > .section-row");
    if (!header) return;

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "collapse-toggle-btn";
    btn.setAttribute("aria-expanded", "true");
    btn.setAttribute("aria-label", "Toggle section");
    btn.title = "Collapse / expand";
    btn.textContent = "▾";

    const rightWrap = header.querySelector(":scope > .card-header-right");
    if (rightWrap) {
      rightWrap.appendChild(btn);
    } else if (header.classList.contains("card-header") && header.children.length > 1) {
      const wrap = document.createElement("div");
      wrap.className = "card-header-right";
      while (header.children.length > 1) {
        wrap.appendChild(header.children[1]);
      }
      wrap.appendChild(btn);
      header.appendChild(wrap);
    } else {
      header.appendChild(btn);
    }

    btn.addEventListener("click", () => {
      const collapsed = cardEl.classList.toggle("is-collapsed");
      btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
      btn.textContent = collapsed ? "▸" : "▾";
    });
  }

  async function loadSummary() {
    const data = await apiFetch("/api/summary");
    const sc = data.status_counts || {};
    const setTextIfPresent = (id, value) => {
      const node = el(id);
      if (node) node.textContent = value;
    };
    setTextIfPresent("kpi-tailored", String(sc.TAILORED ?? 0));
    setTextIfPresent("kpi-ready", String(sc.READY_FOR_REVIEW ?? 0));
    setTextIfPresent("kpi-submitted", String(sc.SUBMITTED ?? 0));
    setTextIfPresent("kpi-prefilter", String(sc.PREFILTER_PASSED ?? 0));

    const bc = data.board_counts || {};
    setTextIfPresent("kpi-boards", `${bc.active ?? 0} / ${bc.total ?? 0}`);

    const apc = data.answer_pool_counts || {};
    const poolTotal = Number(apc.total ?? 0);
    const poolAuto = Number(apc.auto ?? 0);
    setTextIfPresent("kpi-answer-pool", String(poolTotal));
    setTextIfPresent("kpi-answer-pool-meta", `${poolAuto} Auto to review`);

    const runs = data.recent_discovery_runs || [];
    if (window.PauseResumeAnalytics && typeof window.PauseResumeAnalytics.setRuns === "function") {
      window.PauseResumeAnalytics.setRuns(runs);
      window.PauseResumeAnalytics.renderRunsTable();
    }
  }

  function activateTab(tab) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    const brandBtn = el("brand-home-btn");
    if (brandBtn) {
      brandBtn.classList.toggle("active", tab === "home");
    }
    const settingsBtn = el("topbar-settings-btn");
    if (settingsBtn) {
      settingsBtn.classList.toggle("active", tab === "ops");
    }
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `tab-${tab}`);
    });
    emit("pause-resume:tab", { tab });
    window.requestAnimationFrame(() => refreshResponsiveRows());
  }

  function appendInlineMarkdown(parent, text) {
    const str = String(text || "");
    if (/^_[^_]+_$/.test(str)) {
      const em = document.createElement("em");
      em.textContent = str.slice(1, -1);
      parent.appendChild(em);
      return;
    }
    const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`)/g;
    let lastIdx = 0;
    let match = tokenRe.exec(str);
    while (match !== null) {
      if (match.index > lastIdx) {
        parent.appendChild(document.createTextNode(str.slice(lastIdx, match.index)));
      }
      const token = match[0];
      if (token.startsWith("**") && token.endsWith("**")) {
        const strong = document.createElement("strong");
        strong.textContent = token.slice(2, -2);
        parent.appendChild(strong);
      } else if (token.startsWith("`") && token.endsWith("`")) {
        const code = document.createElement("code");
        code.textContent = token.slice(1, -1);
        parent.appendChild(code);
      }
      lastIdx = tokenRe.lastIndex;
      match = tokenRe.exec(str);
    }
    if (lastIdx < str.length) {
      parent.appendChild(document.createTextNode(str.slice(lastIdx)));
    }
  }

  function hasUnescapedPipe(line) {
    for (let i = 0; i < line.length; i++) {
      if (line[i] === "|") {
        let backslashes = 0;
        for (let j = i - 1; j >= 0 && line[j] === "\\"; j--) {
          backslashes++;
        }
        if (backslashes % 2 === 0) return true;
      }
    }
    return false;
  }

  function splitPipeTableRow(line) {
    let s = String(line || "").trim();
    if (s.startsWith("|")) {
      s = s.slice(1);
    }
    if (s.endsWith("|")) {
      let backslashes = 0;
      for (let j = s.length - 2; j >= 0 && s[j] === "\\"; j--) {
        backslashes++;
      }
      if (backslashes % 2 === 0) {
        s = s.slice(0, -1);
      }
    }

    const cells = [];
    let cur = "";
    for (let i = 0; i < s.length; i++) {
      const ch = s[i];
      if (ch === "\\" && i + 1 < s.length && (s[i + 1] === "|" || s[i + 1] === "\\")) {
        cur += s[i + 1];
        i++;
      } else if (ch === "|") {
        cells.push(cur.trim());
        cur = "";
      } else {
        cur += ch;
      }
    }
    cells.push(cur.trim());
    return cells;
  }

  function parseTableAlignments(line, expectedCols) {
    if (!line || !hasUnescapedPipe(line)) return null;
    const cells = splitPipeTableRow(line);
    if (!cells.length || cells.length !== expectedCols) return null;
    const alignments = [];
    for (const raw of cells) {
      const spec = raw.trim();
      if (!/^:?-+:?$/.test(spec)) return null;
      const left = spec.startsWith(":");
      const right = spec.endsWith(":");
      if (left && right) {
        alignments.push("center");
      } else if (right) {
        alignments.push("right");
      } else if (left) {
        alignments.push("left");
      } else {
        alignments.push(null);
      }
    }
    return alignments;
  }

  function applyCellAlignment(cellEl, align) {
    if (align === "left" || align === "center" || align === "right") {
      cellEl.classList.add(`align-${align}`);
      cellEl.style.textAlign = align;
    }
  }

  function buildMarkdownTable(headerCells, alignments, bodyRows) {
    const wrap = document.createElement("div");
    wrap.className = "table-wrap digest-table-wrap";

    const table = document.createElement("table");
    table.className = "digest-table";

    const thead = document.createElement("thead");
    const headTr = document.createElement("tr");
    headerCells.forEach((cellText, colIdx) => {
      const th = document.createElement("th");
      applyCellAlignment(th, alignments[colIdx]);
      appendInlineMarkdown(th, cellText);
      headTr.appendChild(th);
    });
    thead.appendChild(headTr);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    for (const rowCells of bodyRows) {
      const tr = document.createElement("tr");
      for (let colIdx = 0; colIdx < headerCells.length; colIdx++) {
        const td = document.createElement("td");
        applyCellAlignment(td, alignments[colIdx]);
        const val = colIdx < rowCells.length ? rowCells[colIdx] : "";
        appendInlineMarkdown(td, val);
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  function renderMarkdownSafe(container, mdText) {
    container.innerHTML = "";
    const lines = String(mdText || "").split(/\r?\n/);
    let currentList = null;

    const flushList = () => {
      if (currentList) {
        container.appendChild(currentList);
        currentList = null;
      }
    };

    let i = 0;
    while (i < lines.length) {
      const line = lines[i].trimEnd();
      const trimmed = line.trim();
      if (!trimmed) {
        flushList();
        i++;
        continue;
      }
      if (/^---+$/.test(trimmed)) {
        flushList();
        container.appendChild(document.createElement("hr"));
        i++;
        continue;
      }
      if (trimmed.startsWith("### ")) {
        flushList();
        const h3 = document.createElement("h3");
        appendInlineMarkdown(h3, trimmed.slice(4));
        container.appendChild(h3);
        i++;
        continue;
      }
      if (trimmed.startsWith("## ")) {
        flushList();
        const h2 = document.createElement("h2");
        appendInlineMarkdown(h2, trimmed.slice(3));
        container.appendChild(h2);
        i++;
        continue;
      }
      if (trimmed.startsWith("# ")) {
        flushList();
        const h1 = document.createElement("h1");
        appendInlineMarkdown(h1, trimmed.slice(2));
        container.appendChild(h1);
        i++;
        continue;
      }
      if (/^[-*]\s+/.test(trimmed)) {
        if (!currentList) {
          currentList = document.createElement("ul");
        }
        const li = document.createElement("li");
        appendInlineMarkdown(li, trimmed.replace(/^[-*]\s+/, ""));
        currentList.appendChild(li);
        i++;
        continue;
      }

      if (hasUnescapedPipe(trimmed) && i + 1 < lines.length) {
        const headerCells = splitPipeTableRow(trimmed);
        const alignments = parseTableAlignments(lines[i + 1].trim(), headerCells.length);
        if (alignments !== null) {
          flushList();
          i += 2;
          const bodyRows = [];
          while (i < lines.length) {
            const rowTrimmed = lines[i].trim();
            if (
              !rowTrimmed ||
              /^---+$/.test(rowTrimmed) ||
              /^#{1,6}\s+/.test(rowTrimmed) ||
              /^[-*]\s+/.test(rowTrimmed) ||
              !hasUnescapedPipe(rowTrimmed)
            ) {
              break;
            }
            bodyRows.push(splitPipeTableRow(rowTrimmed));
            i++;
          }
          container.appendChild(buildMarkdownTable(headerCells, alignments, bodyRows));
          continue;
        }
      }

      flushList();
      const p = document.createElement("p");
      appendInlineMarkdown(p, trimmed);
      container.appendChild(p);
      i++;
    }
    flushList();
  }

  async function loadHome() {
    const container = el("home-markdown");
    if (!container) return;
    const data = await apiFetch("/api/home");
    renderMarkdownSafe(container, (data && data.content) || "");
  }

  const responsiveEvaluators = [];

  function refreshResponsiveRows() {
    for (const fn of responsiveEvaluators) {
      try {
        fn();
      } catch (_err) {
        // Ignore transient detached DOM errors
      }
    }
  }

  function bindResponsiveRow(containerEl, opts = {}) {
    if (!containerEl || containerEl.dataset.responsiveBound === "1") {
      return () => {};
    }
    containerEl.dataset.responsiveBound = "1";
    const mode = opts.mode || "priority-nav";
    let evaluating = false;

    if (mode === "filter-bar") {
      const primary = containerEl.querySelector(".filter-bar-primary") || containerEl;
      const secondary = containerEl.querySelector(".filter-bar-secondary");
      const toggleBtn = containerEl.querySelector(".filter-drawer-toggle");
      const primaryActionsWrap = primary.querySelector(".filter-actions");

      const secondaryItems = secondary ? Array.from(secondary.children) : [];
      const primaryActionItems = primaryActionsWrap
        ? Array.from(primaryActionsWrap.children).filter((ch) => ch !== toggleBtn)
        : [];

      const restoreAllToPrimary = () => {
        const anchor = primaryActionsWrap || toggleBtn || null;
        for (const item of secondaryItems) {
          if (anchor && anchor.parentElement === primary) {
            primary.insertBefore(item, anchor);
          } else {
            primary.appendChild(item);
          }
        }
        for (const item of primaryActionItems) {
          if (primaryActionsWrap) {
            if (toggleBtn && toggleBtn.parentElement === primaryActionsWrap) {
              primaryActionsWrap.insertBefore(item, toggleBtn);
            } else {
              primaryActionsWrap.appendChild(item);
            }
          } else if (toggleBtn && toggleBtn.parentElement === primary) {
            primary.insertBefore(item, toggleBtn);
          } else {
            primary.appendChild(item);
          }
        }
      };

      const isOverflowing = () =>
        primary.scrollWidth > primary.clientWidth + 1 ||
        containerEl.scrollWidth > containerEl.clientWidth + 1;

      let lastWidth = 0;

      const evaluateFilterBar = () => {
        const width = containerEl.clientWidth;
        if (evaluating || width <= 0) return;
        evaluating = true;
        lastWidth = width;
        try {
          const wasExpanded = secondary ? secondary.classList.contains("expanded") : false;
          restoreAllToPrimary();
          containerEl.classList.remove("filter-bar-collapsed");
          if (secondary) secondary.classList.remove("expanded");
          if (toggleBtn) toggleBtn.setAttribute("aria-expanded", "false");

          if (!isOverflowing()) {
            return;
          }

          containerEl.classList.add("filter-bar-collapsed");

          if (secondary) {
            for (let i = secondaryItems.length - 1; i >= 0; i--) {
              if (!isOverflowing()) break;
              secondary.insertBefore(secondaryItems[i], secondary.firstChild);
            }
            if (isOverflowing()) {
              for (let i = primaryActionItems.length - 1; i >= 0; i--) {
                if (!isOverflowing()) break;
                secondary.appendChild(primaryActionItems[i]);
              }
            }
            if (!secondary.children.length) {
              containerEl.classList.remove("filter-bar-collapsed");
            } else if (wasExpanded) {
              secondary.classList.add("expanded");
              if (toggleBtn) toggleBtn.setAttribute("aria-expanded", "true");
            }
          }
        } finally {
          evaluating = false;
        }
      };

      responsiveEvaluators.push(evaluateFilterBar);
      if (typeof window.ResizeObserver === "function") {
        const ro = new window.ResizeObserver(() => {
          if (containerEl.clientWidth === lastWidth) return;
          window.requestAnimationFrame(evaluateFilterBar);
        });
        ro.observe(containerEl);
      } else {
        window.addEventListener("resize", evaluateFilterBar);
      }
      window.requestAnimationFrame(evaluateFilterBar);
      return evaluateFilterBar;
    }

    const moreWrap = document.createElement("div");
    moreWrap.className = "overflow-more-wrap hidden";

    const moreBtn = document.createElement("button");
    moreBtn.type = "button";
    moreBtn.className = "overflow-more-btn";
    moreBtn.textContent = "More \u25BE";
    moreBtn.setAttribute("aria-expanded", "false");
    moreWrap.appendChild(moreBtn);

    const drawer = document.createElement("div");
    drawer.className = "overflow-drawer hidden";
    moreWrap.appendChild(drawer);
    containerEl.appendChild(moreWrap);

    const getManagedItems = () => {
      const direct = Array.from(containerEl.children).filter((ch) => ch !== moreWrap);
      const inDrawer = Array.from(drawer.children);
      if (!inDrawer.length) {
        return direct;
      }
      const known = containerEl._responsiveItems || [];
      const currentSet = new Set([...direct, ...inDrawer]);
      const ordered = known.filter((item) => currentSet.has(item));
      for (const item of currentSet) {
        if (!ordered.includes(item)) ordered.push(item);
      }
      return ordered;
    };

    const closeDrawer = () => {
      drawer.classList.add("hidden");
      moreBtn.setAttribute("aria-expanded", "false");
    };

    const clampDrawerBounds = () => {
      drawer.style.left = "";
      drawer.style.right = "";
      const rect = drawer.getBoundingClientRect();
      const boundEl = containerEl.closest(".card") || document.documentElement;
      const boundRect = boundEl.getBoundingClientRect();
      const minLeft = Math.max(8, boundRect.left + 8);
      const maxRight = Math.min(window.innerWidth - 8, boundRect.right - 8);
      if (rect.left < minLeft) {
        drawer.style.right = "auto";
        drawer.style.left = `${minLeft - moreWrap.getBoundingClientRect().left}px`;
      } else if (rect.right > maxRight) {
        drawer.style.left = "auto";
        drawer.style.right = `${moreWrap.getBoundingClientRect().right - maxRight}px`;
      }
    };

    moreBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = drawer.classList.contains("hidden");
      drawer.classList.toggle("hidden", !willOpen);
      moreBtn.setAttribute("aria-expanded", String(willOpen));
      if (willOpen) {
        clampDrawerBounds();
      }
    });

    document.addEventListener("click", (e) => {
      if (!moreWrap.contains(e.target)) {
        closeDrawer();
      }
    });

    drawer.addEventListener("click", () => {
      closeDrawer();
      window.requestAnimationFrame(evaluatePriorityNav);
    });

    const evaluatePriorityNav = () => {
      if (evaluating || containerEl.clientWidth <= 0) return;
      evaluating = true;
      try {
        const items = getManagedItems();
        containerEl._responsiveItems = items;

        for (const item of items) {
          containerEl.insertBefore(item, moreWrap);
        }
        moreWrap.classList.add("hidden");
        closeDrawer();

        if (containerEl.scrollWidth <= containerEl.clientWidth + 1) {
          return;
        }

        moreWrap.classList.remove("hidden");
        const overflowed = [];
        for (let i = items.length - 1; i >= 0; i--) {
          if (containerEl.scrollWidth <= containerEl.clientWidth) break;
          const item = items[i];
          if (item.classList.contains("active")) continue;
          overflowed.unshift(item);
          drawer.insertBefore(item, drawer.firstChild);
        }
        if (containerEl.scrollWidth > containerEl.clientWidth) {
          for (let i = items.length - 1; i >= 0; i--) {
            if (containerEl.scrollWidth <= containerEl.clientWidth) break;
            const item = items[i];
            if (item.parentElement === drawer) continue;
            overflowed.unshift(item);
            drawer.insertBefore(item, drawer.firstChild);
          }
        }
        for (const item of items) {
          if (item.parentElement === drawer) {
            drawer.appendChild(item);
          }
        }
        if (!drawer.children.length) {
          moreWrap.classList.add("hidden");
        }
      } finally {
        evaluating = false;
      }
    };

    responsiveEvaluators.push(evaluatePriorityNav);
    if (typeof window.ResizeObserver === "function") {
      const ro = new window.ResizeObserver(() => {
        window.requestAnimationFrame(evaluatePriorityNav);
      });
      ro.observe(containerEl);
    }
    window.addEventListener("resize", () => {
      window.requestAnimationFrame(evaluatePriorityNav);
    });
    window.addEventListener("pause-resume:rb-subtab", () => {
      window.requestAnimationFrame(evaluatePriorityNav);
    });
    window.requestAnimationFrame(evaluatePriorityNav);
    return evaluatePriorityNav;
  }

  function initResponsiveEngine() {
    ["jobs-filter-bar", "boards-filter-bar", "vault-filter-bar"].forEach((id) => {
      const node = el(id);
      if (node) bindResponsiveRow(node, { mode: "filter-bar" });
    });

    const topTabs = document.querySelector(".topbar .tabs");
    if (topTabs) bindResponsiveRow(topTabs, { mode: "priority-nav" });

    document.querySelectorAll(".rb-subtabs").forEach((node) => {
      bindResponsiveRow(node, { mode: "priority-nav" });
    });

    document.querySelectorAll("#job-detail-pane .action-buttons").forEach((node) => {
      if (node.closest(".detail-section")) {
        bindResponsiveRow(node, { mode: "priority-nav" });
      }
    });

    ["sources-subtabs-bar", "settings-subtabs-bar"].forEach((barId) => {
      const bar = el(barId);
      if (!bar || typeof window.MutationObserver !== "function") return;
      const mo = new window.MutationObserver(() => {
        bar.querySelectorAll(".rb-subtabs").forEach((sub) => {
          bindResponsiveRow(sub, { mode: "priority-nav" });
        });
      });
      mo.observe(bar, { childList: true, subtree: true });
    });
  }

  function bindShellEvents(handlers) {
    const brandBtn = el("brand-home-btn");
    if (brandBtn) {
      brandBtn.addEventListener("click", () => {
        activateTab("home");
        loadHome().catch((e) => showToast(e.message, "error"));
      });
    }

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tab = btn.dataset.tab;
        activateTab(tab);
        if (handlers && typeof handlers.onTabClick === "function") {
          handlers.onTabClick(tab);
        }
      });
    });

    el("topbar-settings-btn")?.addEventListener("click", () => {
      activateTab("ops");
      if (handlers && typeof handlers.onTabClick === "function") {
        handlers.onTabClick("ops");
      }
    });

    document.querySelectorAll(".kpi-card[data-jump-tab]").forEach((card) => {
      card.addEventListener("click", () => {
        const tab = card.dataset.jumpTab;
        if (!tab) return;
        activateTab(tab);
        if (handlers && typeof handlers.onJumpTab === "function") {
          handlers.onJumpTab(tab);
        }
      });
    });

    el("theme-toggle-btn")?.addEventListener("click", toggleTheme);
    el("action-notice-dismiss")?.addEventListener("click", dismissToast);
    renderNoticeBar();

    el("refresh-btn")?.addEventListener("click", async () => {
      const btn = el("refresh-btn");
      await withButtonSpinner(btn, async () => {
        try {
          if (handlers && typeof handlers.onRefresh === "function") {
            await handlers.onRefresh();
          }
          emit("pause-resume:refresh");
          showToast("Dashboard refreshed.", "success");
        } catch (err) {
          showToast(`Refresh failed: ${err.message}`, "error");
        }
      });
    });
  }

  window.PauseResumeShell = {
    initTheme,
    toggleTheme,
    applyTheme,
    statusBadgeClass,
    formatTimestamp,
    attachScrollJumpTop,
    makeCardCollapsible,
    loadSummary,
    activateTab,
    renderMarkdownSafe,
    loadHome,
    refreshResponsiveRows,
    bindResponsiveRow,
    initResponsiveEngine,
    bindShellEvents,
  };
})();
