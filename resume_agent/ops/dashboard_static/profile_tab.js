(function () {
  "use strict";

  const PAUSE_TOKEN = "PAUSE_FOR_HUMAN";
  const DEFAULT_WORK_MODES = ["Remote", "Hybrid", "On-site"];
  const EEO_FIELDS = [
    { key: "gender", label: "Gender" },
    { key: "race_ethnicity", label: "Race / Ethnicity" },
    { key: "veteran_status", label: "Veteran Status" },
    { key: "disability_status", label: "Disability Status" },
  ];
  const EEO_PRESETS = ["Decline to answer", PAUSE_TOKEN];

  let state = {
    profile: defaultProfile(),
    inherited: { personal: {}, links: {}, education: [], skills: [] },
    effective: {},
    loading: false,
    saving: false,
    banner: null,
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
        : (msg, type) => {
            setBanner(type === "error" ? "error" : "success", msg);
          };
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

  function setBanner(type, message) {
    state.banner = message ? { type: type || "info", message } : null;
    renderBanner();
  }

  function renderBanner() {
    const { el } = getShell();
    const bannerEl = el("ap-status-banner");
    if (!bannerEl) return;
    if (!state.banner) {
      bannerEl.style.display = "none";
      bannerEl.innerHTML = "";
      return;
    }
    const cls =
      state.banner.type === "error"
        ? "ap-banner ap-banner-error"
        : state.banner.type === "success"
        ? "ap-banner ap-banner-success"
        : "ap-banner";
    bannerEl.className = cls;
    bannerEl.style.display = "flex";
    bannerEl.innerHTML = `
      <span>${escHtml(state.banner.message)}</span>
      <button type="button" id="ap-dismiss-banner-btn" class="btn btn-secondary btn-sm">Dismiss</button>
    `;
    const dismissBtn = el("ap-dismiss-banner-btn");
    if (dismissBtn) {
      dismissBtn.addEventListener("click", () => setBanner(null, ""));
    }
  }

  function normalizeProfile(raw) {
    const base = defaultProfile();
    const src = raw && typeof raw === "object" ? raw : {};
    return {
      personal: { ...base.personal, ...(src.personal || {}) },
      links: { ...base.links, ...(src.links || {}) },
      education: Array.isArray(src.education) ? src.education.slice() : [],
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

  async function loadProfile() {
    const { el, apiFetch } = getShell();
    const panel = el("rb-panel-app-profile");
    if (!panel) return;
    state.loading = true;
    try {
      const data = await apiFetch("/api/profile");
      state.profile = normalizeProfile(data.profile);
      state.inherited = data.inherited || {
        personal: {},
        links: {},
        education: [],
        skills: [],
      };
      state.effective = data.effective || {};
      render();
    } catch (err) {
      setBanner("error", `Failed to load application profile: ${err.message}`);
    } finally {
      state.loading = false;
    }
  }

  async function saveProfile() {
    const { apiFetch, showToast } = getShell();
    if (state.saving) return;
    syncFromDom();
    state.saving = true;
    renderSaveButton();
    try {
      const data = await apiFetch("/api/profile", {
        method: "PUT",
        body: JSON.stringify(state.profile),
      });
      state.profile = normalizeProfile(data.profile);
      state.inherited = data.inherited || state.inherited;
      state.effective = data.effective || state.effective;
      setBanner("success", "Application profile saved.");
      showToast("Application profile saved.", "success");
      render();
    } catch (err) {
      const msg =
        err?.data?.detail || err?.message || "Failed to save application profile.";
      setBanner("error", `Save failed: ${msg}`);
      showToast(`Save failed: ${msg}`, "error");
    } finally {
      state.saving = false;
      renderSaveButton();
    }
  }

  function renderSaveButton() {
    const { el, setButtonLoading } = getShell();
    const btn = el("ap-save-btn");
    if (!btn) return;
    if (typeof setButtonLoading === "function") {
      setButtonLoading(btn, Boolean(state.saving), state.saving ? "Saving..." : undefined);
    } else {
      btn.disabled = state.saving;
      btn.textContent = state.saving ? "Saving..." : "Save";
    }
  }

  function syncFromDom() {
    const { el } = getShell();
    const val = (id) => {
      const node = el(id);
      return node ? node.value.trim() : "";
    };

    const p = state.profile.personal;
    p.full_name = val("ap-override-full_name");
    p.email = val("ap-override-email");
    p.phone = val("ap-override-phone");
    p.city = val("ap-override-city");
    p.province_state = val("ap-override-province_state");
    p.country = val("ap-personal-country");
    p.postal_code = val("ap-personal-postal_code");

    const l = state.profile.links;
    l.github = val("ap-override-github");
    l.linkedin = val("ap-override-linkedin");
    l.portfolio_url = val("ap-override-portfolio_url");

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

  function renderInheritedField(key, label, inheritedVal, overrideVal, placeholder) {
    const preview = inheritedVal ? escHtml(inheritedVal) : "<em>Not set in Resume</em>";
    return `
      <div class="filter-group ap-inherited-row">
        <div class="ap-field-header">
          <label for="ap-override-${escHtml(key)}">${escHtml(label)}</label>
          <span class="badge ap-inherited-badge">Pulled from Resume</span>
        </div>
        <div class="ap-inherited-preview">${preview}</div>
        <input
          type="text"
          id="ap-override-${escHtml(key)}"
          value="${escHtml(overrideVal || "")}"
          placeholder="${escHtml(placeholder || "Optional override (leave blank to use Resume)")}"
        >
      </div>
    `;
  }

  function render() {
    const { el } = getShell();
    const panel = el("rb-panel-app-profile");
    if (!panel) return;

    const p = state.profile.personal;
    const inhP = state.inherited.personal || {};
    const l = state.profile.links;
    const inhL = state.inherited.links || {};
    const inhEdu = Array.isArray(state.inherited.education)
      ? state.inherited.education
      : [];
    const wa = state.profile.work_authorization;
    const isAuthPause = wa.authorized_countries === PAUSE_TOKEN;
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
    const neverTopics = Array.isArray(state.profile.never_auto_fill)
      ? state.profile.never_auto_fill
      : [];

    panel.innerHTML = `
      <div class="card-header rb-sticky-header">
        <h2>Application Profile</h2>
        <div class="action-buttons">
          <button type="button" id="ap-save-btn" class="btn btn-primary btn-sm">Save</button>
        </div>
      </div>
      <div id="ap-status-banner" style="display:none;"></div>
      <div class="rb-panel-body">
        <div class="rb-subsection">
          <div class="section-row">
            <h3>Inherited from Resume (Optional Overrides)</h3>
            <span class="badge ap-inherited-badge">Pulled from Resume</span>
          </div>
          <p class="muted">Fields below are automatically pulled from your Resume Bank. Leave override inputs blank to keep using your Resume values.</p>
          <div class="rb-entry-card">
            ${renderInheritedField("full_name", "Full Name", inhP.full_name, p.full_name)}
            ${renderInheritedField("email", "Email", inhP.email, p.email)}
            ${renderInheritedField("phone", "Phone", inhP.phone, p.phone)}
            ${renderInheritedField("city", "City", inhP.city, p.city)}
            ${renderInheritedField("province_state", "Province / State", inhP.province_state, p.province_state)}
            ${renderInheritedField("github", "GitHub", inhL.github, l.github)}
            ${renderInheritedField("linkedin", "LinkedIn", inhL.linkedin, l.linkedin)}
            ${renderInheritedField("portfolio_url", "Portfolio URL", inhL.portfolio_url, l.portfolio_url)}
          </div>
          <div class="rb-entry-card">
            <div class="ap-field-header">
              <strong>Education</strong>
              <span class="badge ap-inherited-badge">Pulled from Resume</span>
            </div>
            ${
              inhEdu.length
                ? `<ul class="ap-edu-list">${inhEdu
                    .map(
                      (e) =>
                        `<li>${escHtml(e.school || e.institution || "")} ${
                          e.degree ? `— ${escHtml(e.degree)}` : ""
                        } ${e.graduation_date || e.dates ? `(${escHtml(e.graduation_date || e.dates)})` : ""}</li>`
                    )
                    .join("")}</ul>`
                : `<div class="muted">No education entries in Resume Bank yet.</div>`
            }
          </div>
        </div>

        <div class="rb-subsection">
          <h3>Location &amp; Address</h3>
          <div class="rb-entry-card">
            <div class="filter-group">
              <label for="ap-personal-country">Country</label>
              <div class="ap-inline-row">
                <input type="text" id="ap-personal-country" value="${escHtml(p.country)}" placeholder="e.g. Canada, United States, or PAUSE_FOR_HUMAN">
                <button type="button" class="btn btn-secondary btn-sm ap-pause-field-btn" data-target="ap-personal-country">${PAUSE_TOKEN}</button>
              </div>
            </div>
            <div class="filter-group">
              <label for="ap-personal-postal_code">Postal / ZIP Code</label>
              <div class="ap-inline-row">
                <input type="text" id="ap-personal-postal_code" value="${escHtml(p.postal_code)}" placeholder="e.g. M5V 2T6 or PAUSE_FOR_HUMAN">
                <button type="button" class="btn btn-secondary btn-sm ap-pause-field-btn" data-target="ap-personal-postal_code">${PAUSE_TOKEN}</button>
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
                ${isAuthPause ? "Use Country List" : `Set ${PAUSE_TOKEN}`}
              </button>
            </div>
            ${
              isAuthPause
                ? `<div class="ap-pause-pill">${PAUSE_TOKEN}</div>`
                : `
                  <div class="ap-chip-list">
                    ${authCountries
                      .map(
                        (c, idx) => `
                        <span class="ap-chip">
                          ${escHtml(c)}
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
                        <option value="false" ${strVal === "false" ? "selected" : ""}>false</option>
                        <option value="true" ${strVal === "true" ? "selected" : ""}>true</option>
                        <option value="${PAUSE_TOKEN}" ${strVal === PAUSE_TOKEN ? "selected" : ""}>${PAUSE_TOKEN}</option>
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
                <option value="true" ${relocateVal === "true" ? "selected" : ""}>true</option>
                <option value="false" ${relocateVal === "false" ? "selected" : ""}>false</option>
                <option value="${PAUSE_TOKEN}" ${relocateVal === PAUSE_TOKEN ? "selected" : ""}>${PAUSE_TOKEN}</option>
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
                      <option value="${PAUSE_TOKEN}" ${cur === PAUSE_TOKEN ? "selected" : ""}>${PAUSE_TOKEN}</option>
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
                    <button type="button" class="btn btn-secondary btn-sm ap-answer-pause-btn">${PAUSE_TOKEN}</button>
                    <button type="button" class="btn btn-secondary btn-sm ap-remove-answer-btn">Remove</button>
                  </div>
                `
                )
                .join("")}
            </div>
          </div>
        </div>

        <div class="rb-subsection">
          <div class="section-row">
            <h3>Never Auto-Fill Topics</h3>
          </div>
          <div class="rb-entry-card">
            <div class="ap-chip-list">
              ${neverTopics
                .map(
                  (t, idx) => `
                  <span class="ap-chip">
                    ${escHtml(t)}
                    <button type="button" class="ap-remove-topic-btn" data-idx="${idx}" aria-label="Remove">&times;</button>
                  </span>`
                )
                .join("")}
            </div>
            <div class="ap-inline-row">
              <input type="text" id="ap-new-topic" placeholder="e.g. salary_expectation">
              <button type="button" id="ap-add-topic-btn" class="btn btn-secondary btn-sm">+ Add Topic</button>
            </div>
          </div>
        </div>
      </div>
    `;

    bindEvents(panel);
    renderBanner();
    renderSaveButton();
  }

  function bindEvents(panel) {
    const { el } = getShell();
    const saveBtn = el("ap-save-btn");
    if (saveBtn) saveBtn.addEventListener("click", saveProfile);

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
        wa.authorized_countries =
          wa.authorized_countries === PAUSE_TOKEN ? [] : PAUSE_TOKEN;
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

    const addTopicBtn = el("ap-add-topic-btn");
    if (addTopicBtn) {
      addTopicBtn.addEventListener("click", () => {
        syncFromDom();
        const inp = el("ap-new-topic");
        const t = inp ? inp.value.trim() : "";
        if (!t) return;
        if (!state.profile.never_auto_fill.includes(t)) {
          state.profile.never_auto_fill.push(t);
        }
        render();
      });
    }

    panel.querySelectorAll(".ap-remove-topic-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        syncFromDom();
        const idx = Number(btn.dataset.idx);
        state.profile.never_auto_fill.splice(idx, 1);
        render();
      });
    });
  }

  function init() {
    const { el } = getShell();
    if (el("rb-panel-app-profile")) {
      loadProfile();
    }
  }

  document.addEventListener("DOMContentLoaded", init);
  window.addEventListener("pause-resume:rb-subtab", (e) => {
    if (e?.detail?.subtab === "app-profile") loadProfile();
  });
  window.addEventListener("pause-resume:tab", (e) => {
    const { el } = getShell();
    const panel = el("rb-panel-app-profile");
    if (e?.detail?.tab === "resume-bank" && panel?.classList.contains("active")) {
      loadProfile();
    }
  });
  window.addEventListener("pause-resume:refresh", () => {
    const { el } = getShell();
    if (el("rb-panel-app-profile")) loadProfile();
  });
})();
