(function () {
  "use strict";

  function el(id) {
    return document.getElementById(id);
  }

  function escapeHtml(val) {
    if (val === null || val === undefined) return "";
    return String(val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeHttpUrl(raw) {
    if (!raw || typeof raw !== "string") return null;
    try {
      const parsed = new URL(raw, window.location.origin);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        return parsed.href;
      }
    } catch (_) {
      return null;
    }
    return null;
  }

  function formatApiDetail(detail) {
    if (Array.isArray(detail)) {
      return detail
        .map((item) => {
          if (item && typeof item === "object") {
            const loc = Array.isArray(item.loc) ? item.loc.slice(1).join(".") : "";
            return loc ? `${loc}: ${item.msg || JSON.stringify(item)}` : (item.msg || JSON.stringify(item));
          }
          return String(item);
        })
        .join("; ");
    }
    if (detail && typeof detail === "object") {
      return detail.message || JSON.stringify(detail);
    }
    return detail ? String(detail) : "";
  }

  const NOTICE_QUEUE_MAX = 10;
  const NOTICE_IDLE_PLACEHOLDER = "Status messages and confirmations will appear here.";
  const noticeQueue = [];

  function ensureNoticeCountEl(bar, dismissBtn) {
    let countEl = el("action-notice-count");
    if (!countEl) {
      countEl = document.createElement("span");
      countEl.id = "action-notice-count";
      countEl.className = "action-notice-count hidden";
      countEl.setAttribute("aria-live", "off");
      if (dismissBtn && dismissBtn.parentNode === bar) {
        bar.insertBefore(countEl, dismissBtn);
      } else {
        bar.appendChild(countEl);
      }
    }
    return countEl;
  }

  function renderNoticeBar() {
    const bar = el("action-notice-bar");
    if (!bar) return;
    const msgEl = el("action-notice-message");
    const dismissBtn = el("action-notice-dismiss");
    const countEl = ensureNoticeCountEl(bar, dismissBtn);

    if (noticeQueue.length === 0) {
      bar.className = "action-notice-bar is-empty";
      if (msgEl) {
        msgEl.textContent = "";
        msgEl.dataset.placeholder = NOTICE_IDLE_PLACEHOLDER;
      }
      if (countEl) {
        countEl.textContent = "";
        countEl.classList.add("hidden");
      }
      if (dismissBtn) dismissBtn.classList.add("hidden");
      return;
    }

    const current = noticeQueue[0];
    const waiting = noticeQueue.length - 1;
    bar.className = `action-notice-bar ${current.kind}`;
    if (msgEl) {
      delete msgEl.dataset.placeholder;
      msgEl.textContent = current.message;
    } else {
      bar.textContent = current.message;
    }
    if (countEl) {
      if (waiting > 0) {
        countEl.textContent = `(+${waiting})`;
        countEl.classList.remove("hidden");
      } else {
        countEl.textContent = "";
        countEl.classList.add("hidden");
      }
    }
    if (dismissBtn) dismissBtn.classList.remove("hidden");
  }

  function dismissToast() {
    if (noticeQueue.length > 0) {
      noticeQueue.shift();
    }
    renderNoticeBar();
  }

  function showToast(message, kind = "info") {
    const bar = el("action-notice-bar");
    if (!bar) return;
    const text = message ? String(message) : "";
    if (!text) {
      renderNoticeBar();
      return;
    }
    const normalizedKind =
      kind === "error" || kind === "success" || kind === "warn" ? kind : "info";

    for (let i = noticeQueue.length - 1; i >= 1; i -= 1) {
      if (noticeQueue[i].message === text) {
        noticeQueue.splice(i, 1);
      }
    }
    if (noticeQueue.length > 0 && noticeQueue[0].message === text) {
      noticeQueue[0].kind = normalizedKind;
      renderNoticeBar();
      return;
    }

    while (noticeQueue.length >= NOTICE_QUEUE_MAX) {
      noticeQueue.shift();
    }
    noticeQueue.push({ message: text, kind: normalizedKind });
    renderNoticeBar();
  }

  function getNoticeQueue() {
    return noticeQueue.map((item) => ({ ...item }));
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, {
      headers: {
        "Content-Type": "application/json",
        "X-Resume-Agent-CSRF": "1",
        ...(options.headers || {}),
      },
      ...options,
    });
    const text = await resp.text();
    let payload = null;
    try {
      payload = text ? JSON.parse(text) : null;
    } catch (_) {
      payload = { detail: text };
    }
    if (!resp.ok) {
      const msg = formatApiDetail(payload && payload.detail) || `HTTP ${resp.status}`;
      const err = new Error(msg);
      err.status = resp.status;
      err.payload = payload;
      throw err;
    }
    return payload;
  }

  function setButtonLoading(btn, isLoading, loadingLabel) {
    if (!btn) return;
    if (isLoading) {
      if (btn.dataset.prLoading !== "1") {
        btn.dataset.prOrigDisabled = btn.disabled ? "1" : "0";
      }
      btn.dataset.prLoading = "1";
      btn.disabled = true;
      btn.classList.add("is-loading");
      btn.setAttribute("aria-busy", "true");

      if (typeof loadingLabel === "string" && loadingLabel.length > 0) {
        if (btn.dataset.prOrigHtml === undefined) {
          btn.dataset.prOrigHtml = btn.innerHTML;
        }
        btn.innerHTML = "";
        const spinner = document.createElement("span");
        spinner.className = "btn-spinner";
        spinner.setAttribute("aria-hidden", "true");
        btn.appendChild(spinner);
        btn.appendChild(document.createTextNode(loadingLabel));
      } else if (!btn.querySelector(".btn-spinner")) {
        const spinner = document.createElement("span");
        spinner.className = "btn-spinner";
        spinner.setAttribute("aria-hidden", "true");
        btn.insertBefore(spinner, btn.firstChild);
      }
      return;
    }

    btn.classList.remove("is-loading");
    btn.removeAttribute("aria-busy");
    const existingSpinner = btn.querySelector(".btn-spinner");
    if (existingSpinner) {
      existingSpinner.remove();
    }
    if (btn.dataset.prOrigHtml !== undefined) {
      btn.innerHTML = btn.dataset.prOrigHtml;
      delete btn.dataset.prOrigHtml;
    }
    btn.disabled = btn.dataset.prOrigDisabled === "1";
    delete btn.dataset.prOrigDisabled;
    delete btn.dataset.prLoading;
  }

  async function withButtonSpinner(btn, asyncFn, loadingLabel) {
    if (typeof asyncFn !== "function") return undefined;
    if (!btn) {
      return await asyncFn();
    }
    setButtonLoading(btn, true, loadingLabel);
    try {
      return await asyncFn();
    } finally {
      setButtonLoading(btn, false);
    }
  }

  function emit(eventName, detail) {
    if (!eventName) return;
    window.dispatchEvent(new CustomEvent(eventName, { detail }));
  }

  function on(eventName, handler) {
    if (!eventName || typeof handler !== "function") return function () {};
    window.addEventListener(eventName, handler);
    return function () {
      window.removeEventListener(eventName, handler);
    };
  }

  const STATUS_LABELS = {
    DISCOVERED: "New",
    PREFILTER_PASSED: "Passed Rules",
    AI_FILTER_PASSED: "AI Approved",
    TAILORED: "Resume Ready",
    READY_FOR_REVIEW: "Ready to Review",
    SUBMITTED: "Applied",
    SCREENING: "Screening",
    INTERVIEWING: "Interviewing",
    OFFER: "Offer",
    REJECTED_RULES: "Filtered Out",
    REJECTED_LLM: "Low AI Fit",
    REJECTED: "Rejected",
    GHOSTED: "No Response",
    CLOSED_OR_SKIPPED: "Skipped",
    FAILED: "Failed",
  };

  function formatStatusLabel(status) {
    if (status === null || status === undefined) return "";
    const raw = String(status).trim();
    if (!raw) return "";
    const key = raw.toUpperCase();
    return Object.prototype.hasOwnProperty.call(STATUS_LABELS, key)
      ? STATUS_LABELS[key]
      : raw;
  }

  let activeConfirmCleanup = null;

  function ensureConfirmModalElements() {
    let backdrop = el("ui-confirm-modal");
    if (!backdrop) {
      backdrop = document.createElement("div");
      backdrop.id = "ui-confirm-modal";
      backdrop.className = "ui-confirm-backdrop hidden";
      backdrop.setAttribute("role", "dialog");
      backdrop.setAttribute("aria-modal", "true");
      backdrop.setAttribute("aria-labelledby", "ui-confirm-title");
      backdrop.setAttribute("aria-describedby", "ui-confirm-message");
      backdrop.innerHTML =
        '<div class="ui-confirm-dialog">' +
        '<div class="ui-confirm-header"><h2 id="ui-confirm-title" class="ui-confirm-title">Confirm Action</h2></div>' +
        '<div class="ui-confirm-body"><p id="ui-confirm-message" class="ui-confirm-message"></p></div>' +
        '<div class="ui-confirm-footer">' +
        '<button type="button" id="ui-confirm-cancel-btn" class="btn btn-secondary">Cancel</button>' +
        '<button type="button" id="ui-confirm-ok-btn" class="btn btn-primary">Confirm</button>' +
        "</div>" +
        "</div>";
      document.body.appendChild(backdrop);
    }
    return {
      backdrop,
      titleEl: el("ui-confirm-title"),
      msgEl: el("ui-confirm-message"),
      cancelBtn: el("ui-confirm-cancel-btn"),
      okBtn: el("ui-confirm-ok-btn"),
    };
  }

  function uiConfirm(message, options = {}) {
    if (typeof activeConfirmCleanup === "function") {
      activeConfirmCleanup(false);
    }

    const opts = options && typeof options === "object" ? options : {};
    const { backdrop, titleEl, msgEl, cancelBtn, okBtn } = ensureConfirmModalElements();
    const prevFocus = document.activeElement;

    if (titleEl) {
      titleEl.textContent =
        typeof opts.title === "string" && opts.title.trim() ? opts.title.trim() : "Confirm Action";
    }
    if (msgEl) {
      msgEl.textContent = message == null ? "" : String(message);
    }
    if (cancelBtn) {
      cancelBtn.textContent =
        typeof opts.cancelText === "string" && opts.cancelText.trim()
          ? opts.cancelText.trim()
          : "Cancel";
    }
    if (okBtn) {
      okBtn.textContent =
        typeof opts.confirmText === "string" && opts.confirmText.trim()
          ? opts.confirmText.trim()
          : "Confirm";
      okBtn.className = opts.danger ? "btn btn-danger" : "btn btn-primary";
    }

    backdrop.classList.remove("hidden");

    return new Promise((resolve) => {
      let settled = false;

      const finish = (result) => {
        if (settled) return;
        settled = true;
        backdrop.classList.add("hidden");
        document.removeEventListener("keydown", onKeyDown, true);
        backdrop.removeEventListener("click", onBackdropClick);
        cancelBtn?.removeEventListener("click", onCancel);
        okBtn?.removeEventListener("click", onConfirm);
        if (activeConfirmCleanup === finish) {
          activeConfirmCleanup = null;
        }
        if (prevFocus && typeof prevFocus.focus === "function") {
          try {
            prevFocus.focus();
          } catch (_) {
            // Ignore detached element focus failures
          }
        }
        resolve(Boolean(result));
      };

      const onCancel = () => finish(false);
      const onConfirm = () => finish(true);
      const onBackdropClick = (e) => {
        if (e.target === backdrop) {
          finish(false);
        }
      };
      const onKeyDown = (e) => {
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          finish(false);
        } else if (e.key === "Enter") {
          e.preventDefault();
          e.stopPropagation();
          finish(document.activeElement !== cancelBtn);
        } else if (e.key === "Tab" && cancelBtn && okBtn) {
          if (e.shiftKey && document.activeElement === cancelBtn) {
            e.preventDefault();
            okBtn.focus();
          } else if (!e.shiftKey && document.activeElement === okBtn) {
            e.preventDefault();
            cancelBtn.focus();
          }
        }
      };

      activeConfirmCleanup = finish;
      cancelBtn?.addEventListener("click", onCancel);
      okBtn?.addEventListener("click", onConfirm);
      backdrop.addEventListener("click", onBackdropClick);
      document.addEventListener("keydown", onKeyDown, true);

      window.requestAnimationFrame(() => {
        if (settled) return;
        if (opts.danger && cancelBtn) {
          cancelBtn.focus();
        } else if (okBtn) {
          okBtn.focus();
        }
      });
    });
  }

  const shared = {
    el,
    escapeHtml,
    safeHttpUrl,
    formatApiDetail,
    STATUS_LABELS,
    formatStatusLabel,
    renderNoticeBar,
    dismissToast,
    showToast,
    getNoticeQueue,
    uiConfirm,
    apiFetch,
    setButtonLoading,
    withButtonSpinner,
    emit,
    on,
  };

  window.uiConfirm = uiConfirm;
  window.PauseResumeCommon = shared;
  window.PauseResume = window.PauseResume || {};
  Object.assign(window.PauseResume, shared);
})();
