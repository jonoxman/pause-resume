(function () {
  "use strict";

  const PAUSE_TOKEN = "PAUSE_FOR_HUMAN";
  const PAUSE_LABEL = "Force Manual Fill";
  const DEFAULT_WORK_MODES = ["Remote", "Hybrid", "On-site"];
  const EEO_FIELDS = [
    { key: "gender", label: "Gender" },
    { key: "race_ethnicity", label: "Race / Ethnicity" },
    { key: "veteran_status", label: "Veteran Status" },
    { key: "disability_status", label: "Disability Status" },
  ];
  const EEO_PRESETS = ["Decline to answer", PAUSE_TOKEN];

  const RESUME_PERSONAL_FIELDS = [
    { key: "full_name", label: "Full Name", placeholder: "e.g. Jane Doe" },
    { key: "email", label: "Email", placeholder: "e.g. jane.doe@example.com" },
    { key: "phone", label: "Phone", placeholder: "e.g. (555) 123-4567" },
    { key: "city", label: "City", placeholder: "e.g. Toronto" },
    { key: "province_state", label: "Province / State", placeholder: "e.g. ON or CA" },
  ];

  const RESUME_LINK_FIELDS = [
    { key: "github", label: "GitHub", placeholder: "e.g. github.com/username" },
    { key: "linkedin", label: "LinkedIn", placeholder: "e.g. linkedin.com/in/username" },
    { key: "portfolio_url", label: "Portfolio URL", placeholder: "e.g. yoursite.com" },
  ];

  const EDU_FIELDS = [
    { key: "institution", label: "Institution / School", placeholder: "e.g. University of Toronto", wide: true },
    { key: "degree", label: "Degree", placeholder: "e.g. B.S." },
    { key: "field", label: "Field of Study", placeholder: "e.g. Computer Science" },
    { key: "graduation_date", label: "Graduation Date", placeholder: "e.g. May 2025" },
    { key: "location", label: "Location", placeholder: "e.g. Toronto, ON" },
  ];

  let state = {
    profile: defaultProfile(),
    inherited: { personal: {}, links: {}, education: [], skills: [] },
    effective: {},
    educationDraft: [],
    loading: false,
    saving: false,
    resetting: false,
  };

  function defaultProfile() {
    return {
      personal: {
        full_name: "",
        email: "",
        phone: "",
        city: "",
        province_state: "",
        country: "",
        postal_code: "",
      },
      links: {
        github: "",
        linkedin: "",
        portfolio_url: "",
      },
      education: [],
      work_authorization: {
        authorized_countries: [],
        requires_sponsorship_by_country: {},
        willing_to_relocate: PAUSE_TOKEN,
        preferred_work_modes: [],
      },
      eeo_defaults: {
        gender: "Decline to answer",
        race_ethnicity: "Decline to answer",
        veteran_status: "Decline to answer",
        disability_status: "Decline to answer",
      },
      standard_answers: {},
      never_auto_fill: [],
    };
  }

  function getShell() {
    const pr = window.PauseResume || {};
    const el =
      typeof pr.el === "function"
        ? pr.el
        : (id) => document.getElementById(id);
    const showToast =
      typeof pr.showToast === "function"
        ? pr.showToast
        : () => {};
    const apiFetch =
      typeof pr.apiFetch === "function"
        ? pr.apiFetch
        : async (url, opts) => {
            const res = await fetch(url, {
              headers: { "Content-Type": "application/json" },
              ...(opts || {}),
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
              const err = new Error(data.detail || `HTTP ${res.status}`);
              err.status = res.status;
              err.data = data;
              throw err;
            }
            return data;
          };
    const setButtonLoading =
      typeof pr.setButtonLoading === "function" ? pr.setButtonLoading : null;
    return { el, showToast, apiFetch, setButtonLoading };
  }

  function escHtml(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function normalizeEduEntry(entry) {
    const src = entry && typeof entry === "object" ? entry : {};
    return {
      institution: String(src.institution ?? src.school ?? ""),
      degree: String(src.degree ?? ""),
      field: String(src.field ?? ""),
      graduation_date: String(src.graduation_date ?? src.dates ?? ""),
      location: String(src.location ?? ""),
    };
  }

  function normalizeProfile(raw) {
    const base = defaultProfile();
    const src = raw && typeof raw === "object" ? raw : {};
    return {
      personal: { ...base.personal, ...(src.personal || {}) },
      links: { ...base.links, ...(src.links || {}) },
      education: Array.isArray(src.education)
        ? src.education.map(normalizeEduEntry)
        : [],
      work_authorization: {
        ...base.work_authorization,
        ...(src.work_authorization || {}),
        authorized_countries:
          src.work_authorization &&
          src.work_authorization.authorized_countries === PAUSE_TOKEN
            ? PAUSE_TOKEN
            : Array.isArray(src.work_authorization?.authorized_countries)
            ? src.work_authorization.authorized_countries.slice()
            : [],
        requires_sponsorship_by_country: {
          ...(src.work_authorization?.requires_sponsorship_by_country || {}),
        },
        preferred_work_modes: Array.isArray(
          src.work_authorization?.preferred_work_modes
        )
          ? src.work_authorization.preferred_work_modes.slice()
          : [],
      },
      eeo_defaults: { ...base.eeo_defaults, ...(src.eeo_defaults || {}) },
      standard_answers: { ...(src.standard_answers || {}) },
      never_auto_fill: Array.isArray(src.never_auto_fill)
        ? src.never_auto_fill.slice()
        : [],
    };
  }

  function initEducationDraft() {
    const effEdu = Array.isArray(state.effective?.education)
      ? state.effective.education
      : [];
    const rawEdu = Array.isArray(state.profile?.education)
      ? state.profile.education
      : [];
    const inhEdu = Array.isArray(state.inherited?.education)
      ? state.inherited.education
      : [];
    const source = effEdu.length ? effEdu : rawEdu.length ? rawEdu : inhEdu;
    state.educationDraft = source.map(normalizeEduEntry);
  }

  function applyProfilePayload(data) {
    state.profile = normalizeProfile(data?.profile);
    state.inherited = data?.inherited ||
      data?.resume_baseline || {
        personal: {},
        links: {},
        education: [],
        skills: [],
      };
    state.effective = data?.effective || {};
    initEducationDraft();
  }

  function isTemplateSentinel(val) {
    return String(val || "").trim().toUpperCase() === "FILL_ME";
  }

  function getPrefilledResumeFieldValue(section, key) {
    const effSec = state.effective?.[section];
    if (effSec && Object.prototype.hasOwnProperty.call(effSec, key) && effSec[key] != null) {
      const val = String(effSec[key]);
      const inhVal = String(state.inherited?.[section]?.[key] || "").trim();
      return isTemplateSentinel(val) && !inhVal ? "" : val;
    }
    const rawVal = state.profile?.[section]?.[key];
    const inhVal = state.inherited?.[section]?.[key];
    const chosen =
      rawVal !== undefined && rawVal !== null && String(rawVal) !== ""
        ? String(rawVal)
        : inhVal !== undefined && inhVal !== null
        ? String(inhVal)
        : "";
    return isTemplateSentinel(chosen) && !String(inhVal || "").trim() ? "" : chosen;
  }

  function computeFieldBadge(currentVal, baselineVal) {
    const cur = String(currentVal == null ? "" : currentVal);
    const base = String(baselineVal == null ? "" : baselineVal).trim();
    if (base !== "") {
      if (cur === base) {
        return { text: "Pulled from Resume", cls: "ap-badge-resume" };
      }
      return { text: "Manually Entered", cls: "ap-badge-manual" };
    }
    if (cur.trim() !== "") {
      return { text: "Manually Entered", cls: "ap-badge-manual" };
    }
    return { text: "Not Set in Resume", cls: "ap-badge-missing" };
  }

  function updateBadgeEl(badgeEl, currentVal, baselineVal) {
    if (!badgeEl) return;
    const badge = computeFieldBadge(currentVal, baselineVal);
    badgeEl.textContent = badge.text;
    badgeEl.classList.remove("ap-badge-resume", "ap-badge-manual", "ap-badge-missing");
    badgeEl.classList.add("badge", badge.cls);
  }

  function educationMatchesBaseline(eduList, inhEdu) {
    const normInh = Array.isArray(inhEdu) ? inhEdu.map(normalizeEduEntry) : [];
    if (eduList.length !== normInh.length) return false;
    return eduList.every((item, idx) => {
      const base = normInh[idx];
      return EDU_FIELDS.every(
        ({ key }) => String(item[key] || "").trim() === String(base[key] || "").trim()
      );
    });
  }

  async function loadProfile() {
    const { el, apiFetch } = getShell();
    const panel = el("vault-panel-app-profile");
    if (!panel) return;
    state.loading = true;
    try {
      const data = await apiFetch("/api/profile");
      applyProfilePayload(data);
      render();
    } catch (err) {
      const { showToast } = getShell();
      showToast(`Failed to load application profile: ${err.message}`, "error");
    } finally {
      state.loading = false;
    }
  }

  async function saveProfile() {
    const { apiFetch, showToast } = getShell();
    if (state.saving || state.resetting) return;
    syncFromDom();
    state.saving = true;
    renderActionButtons();
    try {
      const latest = await apiFetch("/api/profile").catch(() => null);
      if (latest && latest.profile && Array.isArray(latest.profile.never_auto_fill)) {
        state.profile.never_auto_fill = latest.profile.never_auto_fill.slice();
      }
      const data = await apiFetch("/api/profile", {
        method: "PUT",
        body: JSON.stringify(state.profile),
      });
      applyProfilePayload(data);
      showToast("Application profile saved.", "success");
      render();
    } catch (err) {
      const msg =
        err?.data?.detail || err?.message || "Failed to save application profile.";
      showToast(`Save failed: ${msg}`, "error");
    } finally {
      state.saving = false;
      renderActionButtons();
    }
  }

  async function resetToResumeDefaults() {
    const { apiFetch, showToast } = getShell();
    if (state.saving || state.resetting) return;

    const msg =
      "Reset resume-linked fields (Personal, Links, and Education) to your Resume Bank defaults? Saved manual overrides for those fields will be cleared.";
    const confirmed = await (window.uiConfirm
      ? window.uiConfirm(msg, {
          title: "Reset to Resume Defaults",
          confirmText: "Reset",
          danger: true,
        })
      : Promise.resolve(window.confirm(msg)));
    if (!confirmed) return;

    state.resetting = true;
    renderActionButtons();
    try {
      const data = await apiFetch("/api/profile/reset-defaults", {
        method: "POST",
      });
      applyProfilePayload(data);
      showToast("Application profile reset to Resume Bank defaults.", "success");
      render();
    } catch (err) {
      const detail =
        err?.data?.detail || err?.message || "Failed to reset application profile.";
      showToast(`Reset failed: ${detail}`, "error");
    } finally {
      state.resetting = false;
      renderActionButtons();
    }
  }

  function renderActionButtons() {
    const { el, setButtonLoading } = getShell();
    const saveBtn = el("ap-save-btn");
    if (saveBtn) {
      if (typeof setButtonLoading === "function") {
        setButtonLoading(saveBtn, Boolean(state.saving), state.saving ? "Saving..." : undefined);
      } else {
        saveBtn.disabled = state.saving;
        saveBtn.textContent = state.saving ? "Saving..." : "Save";
      }
    }
    const resetBtn = el("ap-reset-defaults-btn");
    if (resetBtn) {
      if (typeof setButtonLoading === "function") {
        setButtonLoading(
          resetBtn,
          Boolean(state.resetting),
          state.resetting ? "Resetting..." : undefined
        );
      } else {
        resetBtn.disabled = state.resetting;
        resetBtn.textContent = state.resetting ? "Resetting..." : "Reset to Resume Defaults";
      }
    }
  }

  function syncFromDom() {
    const { el } = getShell();
    const val = (id) => {
      const node = el(id);
      return node ? node.value.trim() : "";
    };

    const inhP = state.inherited.personal || {};
    const p = state.profile.personal;
    state.effective.personal = state.effective.personal || {};
    RESUME_PERSONAL_FIELDS.forEach(({ key }) => {
      const entered = val(`ap-override-${key}`);
      const baseline = String(inhP[key] || "").trim();
      p[key] = baseline !== "" && entered === baseline ? "" : entered;
      state.effective.personal[key] = entered;
    });
    p.country = val("ap-personal-country");
    p.postal_code = val("ap-personal-postal_code");
    state.effective.personal.country = p.country;
    state.effective.personal.postal_code = p.postal_code;

    const inhL = state.inherited.links || {};
    const l = state.profile.links;
    state.effective.links = state.effective.links || {};
    RESUME_LINK_FIELDS.forEach(({ key }) => {
      const entered = val(`ap-override-${key}`);
      const baseline = String(inhL[key] || "").trim();
      l[key] = baseline !== "" && entered === baseline ? "" : entered;
      state.effective.links[key] = entered;
    });

    const eduCards = document.querySelectorAll("#ap-education-list .ap-edu-card");
    if (eduCards.length > 0 || el("ap-education-list")) {
      const eduFromDom = Array.from(eduCards).map((card) => {
        const entry = {};
        EDU_FIELDS.forEach(({ key }) => {
          const inp = card.querySelector(`.ap-edu-input[data-edu-field="${key}"]`);
          entry[key] = inp ? inp.value.trim() : "";
        });
        return entry;
      });
      state.educationDraft = eduFromDom;
      const inhEdu = Array.isArray(state.inherited.education)
        ? state.inherited.education
        : [];
      state.profile.education = educationMatchesBaseline(eduFromDom, inhEdu)
        ? []
        : eduFromDom;
    }

    const relocateEl = el("ap-willing-to-relocate");
    if (relocateEl) {
      const rv = relocateEl.value;
      state.profile.work_authorization.willing_to_relocate =
        rv === "true" ? true : rv === "false" ? false : PAUSE_TOKEN;
    }

    EEO_FIELDS.forEach(({ key }) => {
      const sel = el(`ap-eeo-select-${key}`);
      const custom = el(`ap-eeo-custom-${key}`);
      if (sel) {
        state.profile.eeo_defaults[key] =
          sel.value === "__custom__" ? (custom ? custom.value.trim() : "") : sel.value;
      }
    });
  }

  function renderResumeField(section, key, label, placeholder) {
    const baselineVal = String(state.inherited?.[section]?.[key] || "");
    const displayVal = getPrefilledResumeFieldValue(section, key);
    const badge = computeFieldBadge(displayVal, baselineVal);
    return `
      <div class="filter-group ap-resume-field-row">
        <div class="ap-field-header">
          <label for="ap-override-${escHtml(key)}">${escHtml(label)}</label>
          <span id="ap-badge-${escHtml(key)}" class="badge ${badge.cls}">${escHtml(badge.text)}</span>
        </div>
        <input
          type="text"
          id="ap-override-${escHtml(key)}"
          class="ap-resume-input"
          data-ap-section="${escHtml(section)}"
          data-ap-key="${escHtml(key)}"
          value="${escHtml(displayVal)}"
          placeholder="${escHtml(placeholder || "")}"
        >
      </div>
    `;
  }

  function renderEducationCards() {
    const inhEdu = Array.isArray(state.inherited.education)
      ? state.inherited.education
      : [];
    const draft = Array.isArray(state.educationDraft) ? state.educationDraft : [];

    if (!draft.length) {
      return `<div class="muted" id="ap-edu-empty">No education entries in Resume Bank yet. Click "+ Add Education" to add one manually.</div>`;
    }

    return draft
      .map((entry, idx) => {
        const inhEntry = inhEdu[idx] ? normalizeEduEntry(inhEdu[idx]) : {};
        return `
          <div class="rb-entry-card ap-edu-card" data-edu-idx="${idx}">
            <div class="section-row">
              <strong>Education #${idx + 1}</strong>
              <button type="button" class="btn btn-secondary btn-sm ap-remove-edu-btn" data-idx="${idx}">Remove</button>
            </div>
            <div class="ap-edu-grid">
              ${EDU_FIELDS.map(({ key, label, placeholder, wide }) => {
                const baseVal = String(inhEntry[key] || "");
                const curVal = String(entry[key] || "");
                const badge = computeFieldBadge(curVal, baseVal);
                const inputId = `ap-edu-${idx}-${key}`;
                return `
                  <div class="filter-group ${wide ? "ap-edu-field-wide" : ""}">
                    <div class="ap-field-header">
                      <label for="${inputId}">${escHtml(label)}</label>
                      <span class="badge ${badge.cls} ap-edu-badge" data-edu-idx="${idx}" data-edu-field="${escHtml(key)}">${escHtml(badge.text)}</span>
                    </div>
                    <input
                      type="text"
                      id="${inputId}"
                      class="ap-edu-input"
                      data-edu-idx="${idx}"
                      data-edu-field="${escHtml(key)}"
                      value="${escHtml(curVal)}"
                      placeholder="${escHtml(placeholder)}"
                    >
                  </div>
                `;
              }).join("")}
            </div>
          </div>
        `;
      })
      .join("");
  }

  function render() {
    const { el } = getShell();
    const panel = el("vault-panel-app-profile");
    if (!panel) return;

    const p = state.profile.personal;
    const wa = state.profile.work_authorization;
    const isAuthPause =
      wa.authorized_countries === PAUSE_TOKEN ||
      (Array.isArray(wa.authorized_countries) &&
        wa.authorized_countries.length === 1 &&
        wa.authorized_countries[0] === PAUSE_TOKEN);
    const authCountries = Array.isArray(wa.authorized_countries)
      ? wa.authorized_countries
      : [];
    const sponsorEntries = Object.entries(wa.requires_sponsorship_by_country || {});
    const relocateVal =
      wa.willing_to_relocate === true
        ? "true"
        : wa.willing_to_relocate === false
        ? "false"
        : PAUSE_TOKEN;
    const workModes = Array.isArray(wa.preferred_work_modes)
      ? wa.preferred_work_modes
      : [];
    const customWorkModes = workModes.filter((m) => !DEFAULT_WORK_MODES.includes(m));
    const stdAnswers = Object.entries(state.profile.standard_answers || {});

    panel.innerHTML = `
      <div class="card-header rb-sticky-header">
        <h2>Application Profile</h2>
        <div class="action-buttons">
          <button type="button" id="ap-reset-defaults-btn" class="btn btn-secondary btn-sm">Reset to Resume Defaults</button>
          <button type="button" id="ap-save-btn" class="btn btn-primary btn-sm">Save</button>
        </div>
      </div>
      <div class="rb-panel-body">
        <div class="rb-subsection">
          <div class="section-row">
            <h3>Personal &amp; Links</h3>
          </div>
          <p class="muted">Prefilled directly from your Resume Bank. Edit any field to enter a manual override, or reset to Resume Bank defaults anytime.</p>
          <div class="rb-entry-card">
            ${RESUME_PERSONAL_FIELDS.map(({ key, label, placeholder }) =>
              renderResumeField("personal", key, label, placeholder)
            ).join("")}
            ${RESUME_LINK_FIELDS.map(({ key, label, placeholder }) =>
              renderResumeField("links", key, label, placeholder)
            ).join("")}
          </div>
        </div>

        <div class="rb-subsection">
          <div class="section-row">
            <h3>Education</h3>
            <button type="button" id="ap-add-edu-btn" class="btn btn-secondary btn-sm">+ Add Education</button>
          </div>
          <div id="ap-education-list" class="rb-stack">
            ${renderEducationCards()}
          </div>
        </div>

        <div class="rb-subsection">
          <h3>Location &amp; Address</h3>
          <div class="rb-entry-card">
            <div class="filter-group">
              <label for="ap-personal-country">Country</label>
              <div class="ap-inline-row">
                <input type="text" id="ap-personal-country" value="${escHtml(p.country)}" placeholder="e.g. Canada, United States, or Force Manual Fill">
                <button type="button" class="btn btn-secondary btn-sm ap-pause-field-btn" data-target="ap-personal-country">${PAUSE_LABEL}</button>
              </div>
            </div>
            <div class="filter-group">
              <label for="ap-personal-postal_code">Postal / ZIP Code</label>
              <div class="ap-inline-row">
                <input type="text" id="ap-personal-postal_code" value="${escHtml(p.postal_code)}" placeholder="e.g. M5V 2T6 or Force Manual Fill">
                <button type="button" class="btn btn-secondary btn-sm ap-pause-field-btn" data-target="ap-personal-postal_code">${PAUSE_LABEL}</button>
              </div>
            </div>
          </div>
        </div>

        <div class="rb-subsection">
          <h3>Work Authorization</h3>
          <div class="rb-entry-card">
            <div class="section-row">
              <strong>Authorized Countries</strong>
              <button type="button" id="ap-auth-pause-toggle" class="btn btn-secondary btn-sm">
                ${isAuthPause ? "Use Country List" : `Set ${PAUSE_LABEL}`}
              </button>
            </div>
            ${
              isAuthPause
                ? `<div class="ap-pause-pill">${PAUSE_LABEL}</div>`
                : `
                  <div class="ap-chip-list">
                    ${authCountries
                      .map(
                        (c, idx) => `
                        <span class="ap-chip">
                          ${escHtml(c === PAUSE_TOKEN ? PAUSE_LABEL : c)}
                          <button type="button" class="ap-remove-auth-country" data-idx="${idx}" aria-label="Remove">&times;</button>
                        </span>`
                      )
                      .join("")}
                  </div>
                  <div class="ap-inline-row">
                    <input type="text" id="ap-new-auth-country" placeholder="Add country (e.g. Canada)">
                    <button type="button" id="ap-add-auth-country-btn" class="btn btn-secondary btn-sm">+ Add Country</button>
                  </div>
                `
            }
          </div>

          <div class="rb-entry-card">
            <div class="section-row">
              <strong>Requires Sponsorship by Country</strong>
              <button type="button" id="ap-add-sponsor-btn" class="btn btn-secondary btn-sm">+ Add Country</button>
            </div>
            <div id="ap-sponsor-list" class="rb-stack">
              ${sponsorEntries
                .map(([country, val], idx) => {
                  const strVal =
                    val === true ? "true" : val === false ? "false" : PAUSE_TOKEN;
                  return `
                    <div class="ap-kv-row" data-idx="${idx}">
                      <input type="text" class="ap-sponsor-country" value="${escHtml(country)}" placeholder="Country">
                      <select class="ap-sponsor-val">
                        <option value="false" ${strVal === "false" ? "selected" : ""}>No</option>
                        <option value="true" ${strVal === "true" ? "selected" : ""}>Yes</option>
                        <option value="${PAUSE_TOKEN}" ${strVal === PAUSE_TOKEN ? "selected" : ""}>${PAUSE_LABEL}</option>
                      </select>
                      <button type="button" class="btn btn-secondary btn-sm ap-remove-sponsor-btn">Remove</button>
                    </div>
                  `;
                })
                .join("")}
            </div>
          </div>

          <div class="rb-entry-card">
            <div class="filter-group">
              <label for="ap-willing-to-relocate">Willing to Relocate</label>
              <select id="ap-willing-to-relocate">
                <option value="true" ${relocateVal === "true" ? "selected" : ""}>Yes</option>
                <option value="false" ${relocateVal === "false" ? "selected" : ""}>No</option>
                <option value="${PAUSE_TOKEN}" ${relocateVal === PAUSE_TOKEN ? "selected" : ""}>${PAUSE_LABEL}</option>
              </select>
            </div>

            <div class="filter-group">
              <label>Preferred Work Modes</label>
              <div class="ap-chip-list">
                ${DEFAULT_WORK_MODES.map(
                  (mode) => `
                  <label class="ap-checkbox-chip">
                    <input type="checkbox" class="ap-work-mode-cb" value="${escHtml(mode)}" ${
                    workModes.includes(mode) ? "checked" : ""
                  }>
                    <span>${escHtml(mode)}</span>
                  </label>`
                ).join("")}
                ${customWorkModes
                  .map(
                    (mode) => `
                    <span class="ap-chip">
                      ${escHtml(mode)}
                      <button type="button" class="ap-remove-work-mode" data-mode="${escHtml(mode)}">&times;</button>
                    </span>`
                  )
                  .join("")}
              </div>
              <div class="ap-inline-row">
                <input type="text" id="ap-new-work-mode" placeholder="Custom work mode">
                <button type="button" id="ap-add-work-mode-btn" class="btn btn-secondary btn-sm">+ Add Mode</button>
              </div>
            </div>
          </div>
        </div>

        <div class="rb-subsection">
          <h3>EEO Defaults</h3>
          <div class="rb-entry-card">
            ${EEO_FIELDS.map(({ key, label }) => {
              const cur = state.profile.eeo_defaults[key] || "Decline to answer";
              const isPreset = EEO_PRESETS.includes(cur);
              return `
                <div class="filter-group">
                  <label for="ap-eeo-select-${escHtml(key)}">${escHtml(label)}</label>
                  <div class="ap-inline-row">
                    <select id="ap-eeo-select-${escHtml(key)}" class="ap-eeo-select" data-key="${escHtml(key)}">
                      <option value="Decline to answer" ${cur === "Decline to answer" ? "selected" : ""}>Decline to answer</option>
                      <option value="${PAUSE_TOKEN}" ${cur === PAUSE_TOKEN ? "selected" : ""}>${PAUSE_LABEL}</option>
                      <option value="__custom__" ${!isPreset ? "selected" : ""}>Custom...</option>
                    </select>
                    <input
                      type="text"
                      id="ap-eeo-custom-${escHtml(key)}"
                      value="${!isPreset ? escHtml(cur) : ""}"
                      placeholder="Custom value"
                      style="display:${!isPreset ? "inline-block" : "none"};"
                    >
                  </div>
                </div>
              `;
            }).join("")}
          </div>
        </div>

        <div class="rb-subsection">
          <div class="section-row">
            <h3>Standard Answers</h3>
            <button type="button" id="ap-add-answer-btn" class="btn btn-secondary btn-sm">+ Add Answer</button>
          </div>
          <div class="rb-entry-card">
            <div id="ap-answers-list" class="rb-stack">
              ${stdAnswers
                .map(
                  ([k, v], idx) => `
                  <div class="ap-kv-row" data-idx="${idx}">
                    <input type="text" class="ap-answer-key" value="${escHtml(k)}" placeholder="Question / Key">
                    <input type="text" class="ap-answer-val" value="${escHtml(v)}" placeholder="Answer">
                    <button type="button" class="btn btn-secondary btn-sm ap-answer-pause-btn">${PAUSE_LABEL}</button>
                    <button type="button" class="btn btn-secondary btn-sm ap-remove-answer-btn">Remove</button>
                  </div>
                `
                )
                .join("")}
            </div>
          </div>
        </div>
      </div>
    `;

    bindEvents(panel);
    renderActionButtons();
  }

  function bindEvents(panel) {
    const { el } = getShell();
    const saveBtn = el("ap-save-btn");
    if (saveBtn) saveBtn.addEventListener("click", saveProfile);

    const resetBtn = el("ap-reset-defaults-btn");
    if (resetBtn) resetBtn.addEventListener("click", resetToResumeDefaults);

    panel.querySelectorAll(".ap-resume-input").forEach((inp) => {
      inp.addEventListener("input", () => {
        const section = inp.dataset.apSection;
        const key = inp.dataset.apKey;
        const baseline = String(state.inherited?.[section]?.[key] || "");
        updateBadgeEl(el(`ap-badge-${key}`), inp.value, baseline);
      });
    });

    const addEduBtn = el("ap-add-edu-btn");
    if (addEduBtn) {
      addEduBtn.addEventListener("click", () => {
        syncFromDom();
        state.educationDraft.push(normalizeEduEntry({}));
        render();
      });
    }

    panel.querySelectorAll(".ap-remove-edu-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        syncFromDom();
        const idx = Number(btn.dataset.idx);
        state.educationDraft.splice(idx, 1);
        render();
      });
    });

    panel.querySelectorAll(".ap-edu-input").forEach((inp) => {
      inp.addEventListener("input", () => {
        const idx = Number(inp.dataset.eduIdx);
        const field = inp.dataset.eduField;
        if (state.educationDraft[idx]) {
          state.educationDraft[idx][field] = inp.value;
        }
        const inhEdu = Array.isArray(state.inherited.education)
          ? state.inherited.education
          : [];
        const baseEntry = inhEdu[idx] ? normalizeEduEntry(inhEdu[idx]) : {};
        const badgeEl = panel.querySelector(
          `.ap-edu-badge[data-edu-idx="${idx}"][data-edu-field="${field}"]`
        );
        updateBadgeEl(badgeEl, inp.value, baseEntry[field] || "");
      });
    });

    panel.querySelectorAll(".ap-pause-field-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = el(btn.dataset.target);
        if (target) target.value = PAUSE_TOKEN;
      });
    });

    const authToggle = el("ap-auth-pause-toggle");
    if (authToggle) {
      authToggle.addEventListener("click", () => {
        syncFromDom();
        const wa = state.profile.work_authorization;
        const wasPause =
          wa.authorized_countries === PAUSE_TOKEN ||
          (Array.isArray(wa.authorized_countries) &&
            wa.authorized_countries.length === 1 &&
            wa.authorized_countries[0] === PAUSE_TOKEN);
        wa.authorized_countries = wasPause ? [] : PAUSE_TOKEN;
        render();
      });
    }

    const addAuthBtn = el("ap-add-auth-country-btn");
    if (addAuthBtn) {
      addAuthBtn.addEventListener("click", () => {
        syncFromDom();
        const input = el("ap-new-auth-country");
        const c = input ? input.value.trim() : "";
        if (!c) return;
        const list = state.profile.work_authorization.authorized_countries;
        if (Array.isArray(list) && !list.includes(c)) list.push(c);
        render();
      });
    }

    panel.querySelectorAll(".ap-remove-auth-country").forEach((btn) => {
      btn.addEventListener("click", () => {
        syncFromDom();
        const idx = Number(btn.dataset.idx);
        const list = state.profile.work_authorization.authorized_countries;
        if (Array.isArray(list)) list.splice(idx, 1);
        render();
      });
    });

    const addSponsorBtn = el("ap-add-sponsor-btn");
    if (addSponsorBtn) {
      addSponsorBtn.addEventListener("click", () => {
        syncFromDom();
        const map = state.profile.work_authorization.requires_sponsorship_by_country;
        let key = "New Country";
        let i = 1;
        while (Object.prototype.hasOwnProperty.call(map, key)) {
          key = `New Country ${++i}`;
        }
        map[key] = false;
        render();
      });
    }

    const sponsorList = el("ap-sponsor-list");
    if (sponsorList) {
      const rebuildSponsorMap = () => {
        const next = {};
        sponsorList.querySelectorAll(".ap-kv-row").forEach((row) => {
          const k = row.querySelector(".ap-sponsor-country").value.trim();
          const vRaw = row.querySelector(".ap-sponsor-val").value;
          if (k) {
            next[k] = vRaw === "true" ? true : vRaw === "false" ? false : PAUSE_TOKEN;
          }
        });
        state.profile.work_authorization.requires_sponsorship_by_country = next;
      };
      sponsorList.querySelectorAll(".ap-sponsor-country, .ap-sponsor-val").forEach((inp) => {
        inp.addEventListener("change", rebuildSponsorMap);
      });
      sponsorList.querySelectorAll(".ap-remove-sponsor-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          btn.closest(".ap-kv-row").remove();
          rebuildSponsorMap();
        });
      });
    }

    panel.querySelectorAll(".ap-work-mode-cb").forEach((cb) => {
      cb.addEventListener("change", () => {
        const modes = state.profile.work_authorization.preferred_work_modes;
        if (cb.checked && !modes.includes(cb.value)) modes.push(cb.value);
        if (!cb.checked) {
          state.profile.work_authorization.preferred_work_modes = modes.filter(
            (m) => m !== cb.value
          );
        }
      });
    });

    panel.querySelectorAll(".ap-remove-work-mode").forEach((btn) => {
      btn.addEventListener("click", () => {
        syncFromDom();
        const m = btn.dataset.mode;
        state.profile.work_authorization.preferred_work_modes =
          state.profile.work_authorization.preferred_work_modes.filter((x) => x !== m);
        render();
      });
    });

    const addModeBtn = el("ap-add-work-mode-btn");
    if (addModeBtn) {
      addModeBtn.addEventListener("click", () => {
        syncFromDom();
        const inp = el("ap-new-work-mode");
        const m = inp ? inp.value.trim() : "";
        if (!m) return;
        const modes = state.profile.work_authorization.preferred_work_modes;
        if (!modes.includes(m)) modes.push(m);
        render();
      });
    }

    panel.querySelectorAll(".ap-eeo-select").forEach((sel) => {
      sel.addEventListener("change", () => {
        const custom = el(`ap-eeo-custom-${sel.dataset.key}`);
        if (custom) {
          custom.style.display = sel.value === "__custom__" ? "inline-block" : "none";
        }
      });
    });

    const addAnsBtn = el("ap-add-answer-btn");
    if (addAnsBtn) {
      addAnsBtn.addEventListener("click", () => {
        syncFromDom();
        const ans = state.profile.standard_answers;
        let key = "new_question";
        let i = 1;
        while (Object.prototype.hasOwnProperty.call(ans, key)) {
          key = `new_question_${++i}`;
        }
        ans[key] = "";
        render();
      });
    }

    const ansList = el("ap-answers-list");
    if (ansList) {
      const rebuildAnswers = () => {
        const next = {};
        ansList.querySelectorAll(".ap-kv-row").forEach((row) => {
          const k = row.querySelector(".ap-answer-key").value.trim();
          const v = row.querySelector(".ap-answer-val").value;
          if (k) next[k] = v;
        });
        state.profile.standard_answers = next;
      };
      ansList.querySelectorAll(".ap-answer-key, .ap-answer-val").forEach((inp) => {
        inp.addEventListener("change", rebuildAnswers);
      });
      ansList.querySelectorAll(".ap-answer-pause-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const row = btn.closest(".ap-kv-row");
          row.querySelector(".ap-answer-val").value = PAUSE_TOKEN;
          rebuildAnswers();
        });
      });
      ansList.querySelectorAll(".ap-remove-answer-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          btn.closest(".ap-kv-row").remove();
          rebuildAnswers();
        });
      });
    }
  }

  function init() {
    const { el } = getShell();
    if (el("vault-panel-app-profile")) {
      loadProfile();
    }
  }

  document.addEventListener("DOMContentLoaded", init);
  window.addEventListener("pause-resume:vault-subtab", (e) => {
    if (e?.detail?.subtab === "app-profile") loadProfile();
  });
  window.addEventListener("pause-resume:tab", (e) => {
    const { el } = getShell();
    const panel = el("vault-panel-app-profile");
    if (e?.detail?.tab === "vault" && panel) {
      loadProfile();
    }
  });
  window.addEventListener("pause-resume:refresh", () => {
    const { el } = getShell();
    if (el("vault-panel-app-profile")) loadProfile();
  });
})();
