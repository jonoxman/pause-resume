(function () {
  "use strict";

  const C = window.PauseResumeCommon;
  const { el, apiFetch, showToast, withButtonSpinner: runWithBtnSpinner, emit } = C;

  const state = {
    resumeBank: null,
    resumeBankLayoutIssues: [],
    rbSelectedProjectIdx: 0,
    rbPreviewUrl: null,
    rbPreviewActive: false,
  };

  function refreshResponsiveRows() {
    if (window.PauseResumeShell && typeof window.PauseResumeShell.refreshResponsiveRows === "function") {
      window.PauseResumeShell.refreshResponsiveRows();
    }
  }

  function loadSummary() {
    return window.PauseResumeShell?.loadSummary ? window.PauseResumeShell.loadSummary() : Promise.resolve();
  }

  function loadJobs(opts) {
    return window.PauseResumeJobs?.loadJobs ? window.PauseResumeJobs.loadJobs(opts) : Promise.resolve();
  }

  function splitCsvList(raw) {
    if (!raw || typeof raw !== "string") return [];
    return raw.split(",").map((s) => s.trim()).filter(Boolean);
  }

  function joinCsvList(arr) {
    return Array.isArray(arr) ? arr.join(", ") : "";
  }

  function activateResumeBankSubtab(subtab) {
    document.querySelectorAll(".rb-subtab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.rbSubtab === subtab);
    });
    document.querySelectorAll(".rb-subpanel").forEach((p) => {
      p.classList.toggle("active", p.id === `rb-panel-${subtab}`);
    });
    const previewCard = document.querySelector(".rb-preview-card");
    if (previewCard) {
      previewCard.classList.toggle("hidden", subtab === "app-profile");
    }
    window.dispatchEvent(new CustomEvent("pause-resume:rb-subtab", { detail: { subtab } }));
  }

  function showRbResetFeedback(actionLabel, _data) {
    const msg = `${actionLabel} Profile saved. Run Filter in Jobs to refresh job scores and resumes.`;
    showToast(msg, "success");
  }

  function syncRbHeaderFromDom() {
    if (!state.resumeBank) return null;
    const bank = state.resumeBank.bank;
    bank.header.full_name = el("rb-full-name").value;
    bank.selection_limits = {
      max_experience_entries: Number(el("rb-limit-exp").value),
      max_bullets_per_experience: Number(el("rb-limit-exp-bullets").value),
      max_projects: Number(el("rb-limit-proj").value),
      max_bullets_per_project: Number(el("rb-limit-proj-bullets").value),
      max_skills_per_category: Number(el("rb-limit-skills").value),
      max_publications: Number(el("rb-limit-pubs").value),
      min_page_fill_ratio: Number(el("rb-limit-fill").value),
    };
    if (window.ProfilePublications) {
      window.ProfilePublications.syncPinnedSectionsFromDom(bank, el("rb-pinned-sections-list"));
    }
    return bank;
  }

  function syncRbSkillsRulesFromDom() {
    if (!state.resumeBank) return null;
    state.resumeBank.skills.rules = {
      max_tier3_total: Number(el("rb-skills-max-tier3").value),
      prefer_substantiated: el("rb-skills-prefer-substantiated").checked,
    };
    return state.resumeBank.skills;
  }

  function syncRbTemplateFromDom() {
    if (!state.resumeBank) return null;
    const tplEl = el("rb-template-editor");
    if (!tplEl) return state.resumeBank.template || null;
    state.resumeBank.template = {
      ...(state.resumeBank.template || { is_custom: false }),
      content: tplEl.value,
    };
    return state.resumeBank.template;
  }

  function clearRbErrorEl(node) {
    if (!node) return;
    node.classList.remove("rb-field-error");
    if (node.dataset.rbOrigTitle !== undefined) {
      node.title = node.dataset.rbOrigTitle;
      delete node.dataset.rbOrigTitle;
    } else if (node.dataset.rbErrTitle) {
      node.removeAttribute("title");
    }
    delete node.dataset.rbErrTitle;
    if (node.classList.contains("le-wrap") || node.classList.contains("le-root")) {
      const rich = node.querySelector(".le-rich-surface");
      if (rich) rich.removeAttribute("title");
      node.querySelectorAll(":scope > .rb-field-error-msg").forEach((m) => m.remove());
    }
  }

  function markRbErrorEl(node, detail) {
    if (!node) return;
    node.classList.add("rb-field-error");
    if (detail) {
      if (node.dataset.rbOrigTitle === undefined && node.title) {
        node.dataset.rbOrigTitle = node.title;
      }
      node.dataset.rbErrTitle = "1";
      node.title = node.dataset.rbErrTitle && node.title && node.title !== detail && !node.dataset.rbOrigTitle
        ? `${node.title}\n${detail}`
        : detail;
      if (node.classList.contains("le-wrap") || node.classList.contains("le-root")) {
        const rich = node.querySelector(".le-rich-surface");
        if (rich) rich.title = node.title;
        let msgEl = node.querySelector(":scope > .rb-field-error-msg");
        if (!msgEl) {
          msgEl = document.createElement("div");
          msgEl.className = "rb-field-error-msg";
          node.appendChild(msgEl);
        }
        msgEl.textContent = node.title;
      }
    }
  }

  function applyResumeBankLayoutHighlights() {
    const root = el("tab-resume-bank");
    if (!root) return;

    root.querySelectorAll(".rb-subtab-btn.rb-subtab-has-error").forEach((btn) => {
      btn.classList.remove("rb-subtab-has-error");
      if (btn.dataset.rbOrigTitle !== undefined) {
        btn.title = btn.dataset.rbOrigTitle;
        delete btn.dataset.rbOrigTitle;
      } else if (btn.dataset.rbErrTitle) {
        btn.removeAttribute("title");
      }
      delete btn.dataset.rbErrTitle;
    });
    root.querySelectorAll(".rb-field-error").forEach((node) => clearRbErrorEl(node));

    const issues = Array.isArray(state.resumeBankLayoutIssues) ? state.resumeBankLayoutIssues : [];
    for (const issue of issues) {
      if (!issue || typeof issue !== "object") continue;
      const subtab = issue.subtab || "";
      const detail = issue.detail || "Resume layout overflow detected.";

      if (subtab) {
        root.querySelectorAll(".rb-subtab-btn").forEach((btn) => {
          if (btn.dataset.rbSubtab === subtab) {
            btn.classList.add("rb-subtab-has-error");
            btn.dataset.rbErrTitle = "1";
            btn.title = btn.title && btn.title !== detail ? `${btn.title}\n${detail}` : detail;
          }
        });
      }

      const targets = [];
      if (issue.bullet_id) {
        root.querySelectorAll("[data-rb-bullet-id]").forEach((node) => {
          if (
            node.dataset.rbBulletId === issue.bullet_id &&
            (!subtab || node.dataset.rbSubtab === subtab)
          ) {
            targets.push(node);
          }
        });
      } else if (issue.entry_id && issue.field) {
        root.querySelectorAll("[data-rb-entry-id][data-rb-field]").forEach((node) => {
          if (
            node.dataset.rbSubtab === subtab &&
            node.dataset.rbEntryId === issue.entry_id &&
            node.dataset.rbField === issue.field
          ) {
            targets.push(node);
          }
        });
      } else if (issue.field) {
        root.querySelectorAll("[data-rb-field]").forEach((node) => {
          if (
            (!subtab || node.dataset.rbSubtab === subtab || issue.kind === "page_overflow") &&
            node.dataset.rbField === issue.field
          ) {
            if (issue.kind === "page_overflow" && node.dataset.pinnedSection && node.dataset.pinnedSection !== subtab) {
              return;
            }
            targets.push(node);
          }
        });
      }

      if (issue.kind === "page_overflow" && subtab) {
        const pinnedCb = root.querySelector(`input[data-pinned-section="${CSS.escape(subtab)}"]`);
        if (pinnedCb) targets.push(pinnedCb.closest("label") || pinnedCb);
        root.querySelectorAll("[data-rb-pinned='true']").forEach((card) => {
          if (card.dataset.rbSubtab === subtab) targets.push(card);
        });
      }

      for (const target of targets) {
        markRbErrorEl(target, detail);
        const leWrap = target.closest ? target.closest(".le-wrap, .le-root") : null;
        if (leWrap) markRbErrorEl(leWrap, detail);
      }
    }
  }

  async function saveAllResumeBankSections(actionLabel, triggerBtn) {
    if (!state.resumeBank) return null;
    syncRbHeaderFromDom();
    syncRbSkillsRulesFromDom();
    syncRbTemplateFromDom();

    const tplContent = state.resumeBank.template?.content;
    if (typeof tplContent === "string" && !tplContent.trim()) {
      showToast("template.tex cannot be empty.", "error");
      return null;
    }

    const activeProjId =
      (state.resumeBank.projects || [])[state.rbSelectedProjectIdx]?.id || null;

    return await runWithBtnSpinner(triggerBtn, async () => {
      try {
        const res = await apiFetch("/api/resume-bank/all", {
          method: "PUT",
          body: JSON.stringify({
            bank: state.resumeBank.bank,
            experiences: state.resumeBank.experiences,
            educations: state.resumeBank.educations,
            publications: state.resumeBank.publications || [],
            skills: state.resumeBank.skills,
            projects: state.resumeBank.projects || [],
            template: state.resumeBank.template,
          }),
        });
        if (activeProjId && Array.isArray(res.projects)) {
          const nextIdx = res.projects.findIndex((p) => p.id === activeProjId);
          if (nextIdx >= 0) state.rbSelectedProjectIdx = nextIdx;
        }
        applyLoadedResumeBank(res);
        showRbResetFeedback(actionLabel || "Saved Resume Bank.", res);
        await afterResumeBankMutation();
        return res;
      } catch (err) {
        showToast(`Save Resume Bank failed: ${err.message}`, "error");
        return null;
      }
    }, "Saving...");
  }

  function attachLatexField(inputEl, opts) {
    if (window.LatexEditor && typeof window.LatexEditor.attach === "function") {
      window.LatexEditor.attach(inputEl, opts);
    }
    return inputEl;
  }

  function renderRbBulletCards(container, bullets, onMutate, subtab, entryId) {
    container.innerHTML = "";
    bullets.forEach((b, idx) => {
      const card = document.createElement("div");
      card.className = "rb-bullet-card";

      const rowTop = document.createElement("div");
      rowTop.className = "rb-row";

      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.placeholder = "Bullet ID (e.g. exp_role_b1)";
      idIn.value = b.id || "";
      idIn.className = "mono rb-row-grow";
      idIn.addEventListener("input", () => {
        b.id = idIn.value;
      });
      rowTop.appendChild(idIn);

      const reqLbl = document.createElement("label");
      reqLbl.className = "rb-checkbox-label";
      const reqCb = document.createElement("input");
      reqCb.type = "checkbox";
      reqCb.checked = Boolean(b.required);
      reqCb.addEventListener("change", () => {
        b.required = reqCb.checked;
      });
      reqLbl.appendChild(reqCb);
      const reqTxt = document.createElement("span");
      reqTxt.textContent = "Required";
      reqLbl.appendChild(reqTxt);
      rowTop.appendChild(reqLbl);

      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "btn btn-secondary btn-sm";
      upBtn.textContent = "Up";
      upBtn.disabled = idx === 0;
      upBtn.addEventListener("click", () => {
        const tmp = bullets[idx - 1];
        bullets[idx - 1] = bullets[idx];
        bullets[idx] = tmp;
        onMutate();
      });
      rowTop.appendChild(upBtn);

      const downBtn = document.createElement("button");
      downBtn.type = "button";
      downBtn.className = "btn btn-secondary btn-sm";
      downBtn.textContent = "Down";
      downBtn.disabled = idx === bullets.length - 1;
      downBtn.addEventListener("click", () => {
        const tmp = bullets[idx + 1];
        bullets[idx + 1] = bullets[idx];
        bullets[idx] = tmp;
        onMutate();
      });
      rowTop.appendChild(downBtn);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", () => {
        bullets.splice(idx, 1);
        onMutate();
      });
      rowTop.appendChild(delBtn);
      card.appendChild(rowTop);

      const textIn = document.createElement("textarea");
      textIn.rows = 2;
      textIn.placeholder = "Bullet text (LaTeX special chars auto-escaped, or toggle Raw)...";
      if (subtab) textIn.dataset.rbSubtab = subtab;
      if (entryId) textIn.dataset.rbEntryId = entryId;
      textIn.dataset.rbField = "bullets";
      textIn.dataset.rbBulletId = b.id || "";
      textIn.value = b.text || "";
      textIn.addEventListener("input", () => {
        b.text = textIn.value;
      });
      card.appendChild(textIn);
      attachLatexField(textIn, {
        defaultMode: "rich",
        bulletMode: "single",
        multiline: false,
        inline: false,
      });

      const rowMeta = document.createElement("div");
      rowMeta.className = "rb-row";

      const exclIn = document.createElement("input");
      exclIn.type = "text";
      exclIn.placeholder = "exclusive_group (optional)";
      exclIn.value = b.exclusive_group || "";
      exclIn.className = "rb-row-grow";
      exclIn.addEventListener("input", () => {
        b.exclusive_group = exclIn.value.trim() || null;
      });
      rowMeta.appendChild(exclIn);

      const skillsIn = document.createElement("input");
      skillsIn.type = "text";
      skillsIn.placeholder = "skills (comma-separated IDs)";
      skillsIn.value = joinCsvList(b.skills);
      skillsIn.className = "rb-row-grow";
      skillsIn.addEventListener("input", () => {
        b.skills = splitCsvList(skillsIn.value);
      });
      rowMeta.appendChild(skillsIn);

      const tagsIn = document.createElement("input");
      tagsIn.type = "text";
      tagsIn.placeholder = "tags (comma-separated)";
      tagsIn.value = joinCsvList(b.tags);
      tagsIn.className = "rb-row-grow";
      tagsIn.addEventListener("input", () => {
        b.tags = splitCsvList(tagsIn.value);
      });
      rowMeta.appendChild(tagsIn);

      card.appendChild(rowMeta);
      container.appendChild(card);
    });
  }

  function renderRbHeaderSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const bank = rb.bank;
    const hdr = bank.header;

    const fullNameEl = el("rb-full-name");
    fullNameEl.dataset.rbSubtab = "header";
    fullNameEl.dataset.rbField = "full_name";
    fullNameEl.value = hdr.full_name || "";
    if (!fullNameEl.dataset.rbBound) {
      fullNameEl.dataset.rbBound = "1";
      fullNameEl.addEventListener("input", () => {
        if (state.resumeBank?.bank?.header) {
          state.resumeBank.bank.header.full_name = fullNameEl.value;
        }
      });
    }
    attachLatexField(fullNameEl, { defaultMode: "rich", inline: true });

    const contactsWrap = el("rb-contact-items-list");
    contactsWrap.dataset.rbSubtab = "header";
    contactsWrap.dataset.rbField = "contact_items";
    contactsWrap.innerHTML = "";
    (hdr.contact_items || []).forEach((item, idx) => {
      const row = document.createElement("div");
      row.className = "rb-row";
      const inp = document.createElement("input");
      inp.type = "text";
      inp.className = "rb-row-grow";
      inp.value = item;
      inp.addEventListener("input", () => {
        hdr.contact_items[idx] = inp.value;
      });
      row.appendChild(inp);
      attachLatexField(inp, { defaultMode: "rich", inline: true });

      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-danger btn-sm";
      del.textContent = "Remove";
      del.addEventListener("click", () => {
        hdr.contact_items.splice(idx, 1);
        renderRbHeaderSection();
      });
      row.appendChild(del);
      contactsWrap.appendChild(row);
    });

    const linksWrap = el("rb-links-list");
    linksWrap.innerHTML = "";
    (hdr.links || []).forEach((ln, idx) => {
      const row = document.createElement("div");
      row.className = "rb-row";

      const lblIn = document.createElement("input");
      lblIn.type = "text";
      lblIn.placeholder = "Label (e.g. GitHub)";
      lblIn.value = ln.label || "";
      lblIn.addEventListener("input", () => {
        ln.label = lblIn.value;
      });
      row.appendChild(lblIn);
      attachLatexField(lblIn, { defaultMode: "rich", inline: true });

      const urlIn = document.createElement("input");
      urlIn.type = "text";
      urlIn.placeholder = "https://...";
      urlIn.className = "rb-row-grow";
      urlIn.value = ln.url || "";
      urlIn.addEventListener("input", () => {
        ln.url = urlIn.value;
      });
      row.appendChild(urlIn);

      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-danger btn-sm";
      del.textContent = "Remove";
      del.addEventListener("click", () => {
        hdr.links.splice(idx, 1);
        renderRbHeaderSection();
      });
      row.appendChild(del);
      linksWrap.appendChild(row);
    });

    const secWrap = el("rb-section-order-list");
    secWrap.innerHTML = "";
    const order = bank.section_order || [];
    const titles = bank.section_titles || {};
    order.forEach((secKey, idx) => {
      const row = document.createElement("div");
      row.className = "rb-row";

      const badge = document.createElement("span");
      badge.className = "badge badge-neutral mono";
      badge.textContent = secKey;
      row.appendChild(badge);

      const titleIn = document.createElement("input");
      titleIn.type = "text";
      titleIn.className = "rb-row-grow";
      titleIn.value = titles[secKey] || secKey;
      titleIn.addEventListener("input", () => {
        titles[secKey] = titleIn.value;
      });
      row.appendChild(titleIn);
      attachLatexField(titleIn, { defaultMode: "rich", inline: true });

      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "btn btn-secondary btn-sm";
      upBtn.textContent = "Up";
      upBtn.disabled = idx === 0;
      upBtn.addEventListener("click", () => {
        const tmp = order[idx - 1];
        order[idx - 1] = order[idx];
        order[idx] = tmp;
        renderRbHeaderSection();
      });
      row.appendChild(upBtn);

      const downBtn = document.createElement("button");
      downBtn.type = "button";
      downBtn.className = "btn btn-secondary btn-sm";
      downBtn.textContent = "Down";
      downBtn.disabled = idx === order.length - 1;
      downBtn.addEventListener("click", () => {
        const tmp = order[idx + 1];
        order[idx + 1] = order[idx];
        order[idx] = tmp;
        renderRbHeaderSection();
      });
      row.appendChild(downBtn);
      secWrap.appendChild(row);
    });

    const lim = bank.selection_limits || {};
    el("rb-limit-exp").value = String(lim.max_experience_entries ?? 3);
    el("rb-limit-exp-bullets").value = String(lim.max_bullets_per_experience ?? 4);
    el("rb-limit-proj").value = String(lim.max_projects ?? 2);
    el("rb-limit-proj-bullets").value = String(lim.max_bullets_per_project ?? 3);
    el("rb-limit-skills").value = String(lim.max_skills_per_category ?? 10);
    el("rb-limit-pubs").value = String(lim.max_publications ?? 2);
    el("rb-limit-fill").value = String(lim.min_page_fill_ratio ?? 0.9);
    for (const limId of [
      "rb-limit-exp",
      "rb-limit-exp-bullets",
      "rb-limit-proj",
      "rb-limit-proj-bullets",
      "rb-limit-skills",
      "rb-limit-pubs",
      "rb-limit-fill",
    ]) {
      const limEl = el(limId);
      if (limEl && !limEl.dataset.rbBound) {
        limEl.dataset.rbBound = "1";
        limEl.addEventListener("input", () => {
          syncRbHeaderFromDom();
        });
      }
    }

    if (window.ProfilePublications) {
      window.ProfilePublications.renderPinnedSections(bank, el("rb-pinned-sections-list"));
    }
  }

  function renderRbExperienceSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const wrap = el("rb-experience-list");
    wrap.innerHTML = "";
    const exps = rb.experiences || [];
    if (!exps.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No experience roles yet. Click '+ Add Role' to add one.";
      wrap.appendChild(p);
      return;
    }

    exps.forEach((exp, idx) => {
      const card = document.createElement("div");
      card.className = "rb-entry-card";
      card.dataset.rbSubtab = "experience";
      card.dataset.rbEntryId = exp.id || "";
      card.dataset.rbPinned = exp.pinned ? "true" : "false";

      const head = document.createElement("div");
      head.className = "rb-row";

      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.placeholder = "Role ID";
      idIn.className = "mono";
      idIn.value = exp.id || "";
      idIn.addEventListener("input", () => {
        exp.id = idIn.value;
        card.dataset.rbEntryId = exp.id;
        card.querySelectorAll("[data-rb-entry-id]").forEach((elNode) => {
          elNode.dataset.rbEntryId = exp.id;
        });
      });
      head.appendChild(idIn);

      const compIn = document.createElement("input");
      compIn.type = "text";
      compIn.placeholder = "Company";
      compIn.className = "rb-row-grow";
      compIn.dataset.rbSubtab = "experience";
      compIn.dataset.rbEntryId = exp.id || "";
      compIn.dataset.rbField = "company";
      compIn.value = exp.company || "";
      compIn.addEventListener("input", () => {
        exp.company = compIn.value;
      });
      head.appendChild(compIn);
      attachLatexField(compIn, { defaultMode: "rich", inline: true });

      const pinLbl = document.createElement("label");
      pinLbl.className = "rb-checkbox-label";
      const pinCb = document.createElement("input");
      pinCb.type = "checkbox";
      pinCb.checked = Boolean(exp.pinned);
      pinCb.addEventListener("change", () => {
        exp.pinned = pinCb.checked;
        card.dataset.rbPinned = exp.pinned ? "true" : "false";
      });
      pinLbl.appendChild(pinCb);
      const pinTxt = document.createElement("span");
      pinTxt.textContent = "Pinned";
      pinLbl.appendChild(pinTxt);
      head.appendChild(pinLbl);

      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "btn btn-secondary btn-sm";
      upBtn.textContent = "Up";
      upBtn.disabled = idx === 0;
      upBtn.addEventListener("click", () => {
        const tmp = exps[idx - 1];
        exps[idx - 1] = exps[idx];
        exps[idx] = tmp;
        renderRbExperienceSection();
      });
      head.appendChild(upBtn);

      const downBtn = document.createElement("button");
      downBtn.type = "button";
      downBtn.className = "btn btn-secondary btn-sm";
      downBtn.textContent = "Down";
      downBtn.disabled = idx === exps.length - 1;
      downBtn.addEventListener("click", () => {
        const tmp = exps[idx + 1];
        exps[idx + 1] = exps[idx];
        exps[idx] = tmp;
        renderRbExperienceSection();
      });
      head.appendChild(downBtn);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.textContent = "Remove Role";
      delBtn.addEventListener("click", () => {
        exps.splice(idx, 1);
        renderRbExperienceSection();
      });
      head.appendChild(delBtn);
      card.appendChild(head);

      const row2 = document.createElement("div");
      row2.className = "rb-row";
      const fields = [
        ["title", "Job Title", "rb-row-grow"],
        ["location", "Location", ""],
        ["dates", "Display Dates (e.g. May 2025 -- Aug 2025)", "rb-row-grow"],
        ["start_date", "Start (YYYY-MM)", ""],
        ["end_date", "End (YYYY-MM)", ""],
      ];
      for (const [key, ph, cls] of fields) {
        const inp = document.createElement("input");
        inp.type = "text";
        inp.placeholder = ph;
        if (cls) inp.className = cls;
        inp.dataset.rbSubtab = "experience";
        inp.dataset.rbEntryId = exp.id || "";
        inp.dataset.rbField = key;
        inp.value = exp[key] || "";
        inp.addEventListener("input", () => {
          exp[key] = inp.value;
        });
        row2.appendChild(inp);
        if (key === "title" || key === "location" || key === "dates") {
          attachLatexField(inp, { defaultMode: "rich", inline: true });
        }
      }
      card.appendChild(row2);

      const bHead = document.createElement("div");
      bHead.className = "section-row";
      const bTitle = document.createElement("strong");
      bTitle.textContent = `Bullets (${(exp.bullets || []).length})`;
      bHead.appendChild(bTitle);
      const addB = document.createElement("button");
      addB.type = "button";
      addB.className = "btn btn-secondary btn-sm";
      addB.textContent = "+ Add Bullet";
      addB.addEventListener("click", () => {
        exp.bullets = exp.bullets || [];
        const n = exp.bullets.length + 1;
        exp.bullets.push({
          id: `${exp.id || "exp"}_b${n}_${Date.now().toString().slice(-4)}`,
          text: "",
          required: false,
          exclusive_group: null,
          skills: [],
          tags: [],
        });
        renderRbExperienceSection();
      });
      bHead.appendChild(addB);
      card.appendChild(bHead);

      const bulletsWrap = document.createElement("div");
      bulletsWrap.className = "rb-stack";
      exp.bullets = exp.bullets || [];
      renderRbBulletCards(bulletsWrap, exp.bullets, () => {
        renderRbExperienceSection();
        applyResumeBankLayoutHighlights();
      }, "experience", exp.id);
      card.appendChild(bulletsWrap);

      wrap.appendChild(card);
    });
  }

  function renderRbEducationSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const wrap = el("rb-education-list");
    wrap.innerHTML = "";
    const edus = rb.educations || [];
    if (!edus.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No education entries yet.";
      wrap.appendChild(p);
      return;
    }

    edus.forEach((ed, idx) => {
      const card = document.createElement("div");
      card.className = "rb-entry-card";
      card.dataset.rbSubtab = "education";
      card.dataset.rbEntryId = ed.id || "";
      card.dataset.rbPinned = ed.pinned ? "true" : "false";

      const head = document.createElement("div");
      head.className = "rb-row";
      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.placeholder = "Education ID";
      idIn.className = "mono";
      idIn.value = ed.id || "";
      idIn.addEventListener("input", () => {
        ed.id = idIn.value;
        card.dataset.rbEntryId = ed.id;
        card.querySelectorAll("[data-rb-entry-id]").forEach((elNode) => {
          elNode.dataset.rbEntryId = ed.id;
        });
      });
      head.appendChild(idIn);

      const instIn = document.createElement("input");
      instIn.type = "text";
      instIn.placeholder = "Institution";
      instIn.className = "rb-row-grow";
      instIn.dataset.rbSubtab = "education";
      instIn.dataset.rbEntryId = ed.id || "";
      instIn.dataset.rbField = "institution";
      instIn.value = ed.institution || "";
      instIn.addEventListener("input", () => {
        ed.institution = instIn.value;
      });
      head.appendChild(instIn);
      attachLatexField(instIn, { defaultMode: "rich", inline: true });

      const pinLbl = document.createElement("label");
      pinLbl.className = "rb-checkbox-label";
      const pinCb = document.createElement("input");
      pinCb.type = "checkbox";
      pinCb.checked = Boolean(ed.pinned);
      pinCb.addEventListener("change", () => {
        ed.pinned = pinCb.checked;
        card.dataset.rbPinned = ed.pinned ? "true" : "false";
      });
      pinLbl.appendChild(pinCb);
      const pinTxt = document.createElement("span");
      pinTxt.textContent = "Pinned";
      pinLbl.appendChild(pinTxt);
      head.appendChild(pinLbl);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.textContent = "Remove";
      delBtn.addEventListener("click", () => {
        edus.splice(idx, 1);
        renderRbEducationSection();
      });
      head.appendChild(delBtn);
      card.appendChild(head);

      const row2 = document.createElement("div");
      row2.className = "rb-row";
      for (const [key, ph, cls] of [
        ["degree", "Degree", "rb-row-grow"],
        ["field", "Field of Study", "rb-row-grow"],
        ["dates", "Display Dates", ""],
        ["graduation_date", "Graduation (YYYY-MM)", ""],
        ["location", "Location", ""],
      ]) {
        const inp = document.createElement("input");
        inp.type = "text";
        inp.placeholder = ph;
        if (cls) inp.className = cls;
        inp.dataset.rbSubtab = "education";
        inp.dataset.rbEntryId = ed.id || "";
        inp.dataset.rbField = key;
        inp.value = ed[key] || "";
        inp.addEventListener("input", () => {
          ed[key] = inp.value;
        });
        row2.appendChild(inp);
        if (key !== "graduation_date") {
          attachLatexField(inp, { defaultMode: "rich", inline: true });
        }
      }
      card.appendChild(row2);

      const notesGroup = document.createElement("div");
      notesGroup.className = "filter-group";
      const notesLbl = document.createElement("label");
      notesLbl.textContent = "Notes (one per line, e.g. GPA: 3.85/4.00)";
      const notesArea = document.createElement("textarea");
      notesArea.rows = 2;
      notesArea.placeholder = "Add note lines (Enter creates a new note bullet)...";
      notesArea.dataset.rbSubtab = "education";
      notesArea.dataset.rbEntryId = ed.id || "";
      notesArea.dataset.rbField = "notes";
      notesArea.value = (ed.notes || []).join("\n");
      notesArea.addEventListener("input", () => {
        ed.notes = notesArea.value.split("\n").map((s) => s.trim()).filter(Boolean);
      });
      notesGroup.appendChild(notesLbl);
      notesGroup.appendChild(notesArea);
      attachLatexField(notesArea, {
        defaultMode: "rich",
        bulletMode: "notes",
        multiline: true,
        inline: false,
      });
      card.appendChild(notesGroup);

      const cwHead = document.createElement("div");
      cwHead.className = "section-row";
      const cwTitle = document.createElement("strong");
      cwTitle.textContent = `Coursework (${(ed.coursework || []).length})`;
      cwHead.appendChild(cwTitle);
      const addCw = document.createElement("button");
      addCw.type = "button";
      addCw.className = "btn btn-secondary btn-sm";
      addCw.textContent = "+ Add Coursework";
      addCw.addEventListener("click", () => {
        ed.coursework = ed.coursework || [];
        ed.coursework.push({
          id: `cw_${ed.coursework.length + 1}_${Date.now().toString().slice(-4)}`,
          name: "",
          tags: [],
        });
        renderRbEducationSection();
      });
      cwHead.appendChild(addCw);
      card.appendChild(cwHead);

      const cwWrap = document.createElement("div");
      cwWrap.className = "rb-stack";
      (ed.coursework || []).forEach((cw, cwIdx) => {
        const crow = document.createElement("div");
        crow.className = "rb-row";

        const cidIn = document.createElement("input");
        cidIn.type = "text";
        cidIn.placeholder = "ID";
        cidIn.className = "mono";
        cidIn.value = cw.id || "";
        cidIn.addEventListener("input", () => {
          cw.id = cidIn.value;
        });
        crow.appendChild(cidIn);

        const cnameIn = document.createElement("input");
        cnameIn.type = "text";
        cnameIn.placeholder = "Course Name";
        cnameIn.className = "rb-row-grow";
        cnameIn.value = cw.name || "";
        cnameIn.addEventListener("input", () => {
          cw.name = cnameIn.value;
        });
        crow.appendChild(cnameIn);
        attachLatexField(cnameIn, { defaultMode: "rich", inline: true });

        const ctagsIn = document.createElement("input");
        ctagsIn.type = "text";
        ctagsIn.placeholder = "tags (comma-separated)";
        ctagsIn.value = joinCsvList(cw.tags);
        ctagsIn.addEventListener("input", () => {
          cw.tags = splitCsvList(ctagsIn.value);
        });
        crow.appendChild(ctagsIn);

        const cdel = document.createElement("button");
        cdel.type = "button";
        cdel.className = "btn btn-danger btn-sm";
        cdel.textContent = "Remove";
        cdel.addEventListener("click", () => {
          ed.coursework.splice(cwIdx, 1);
          renderRbEducationSection();
        });
        crow.appendChild(cdel);
        cwWrap.appendChild(crow);
      });
      card.appendChild(cwWrap);

      wrap.appendChild(card);
    });
  }

  function renderRbSkillsSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const skData = rb.skills;
    const maxTierEl = el("rb-skills-max-tier3");
    const prefSubEl = el("rb-skills-prefer-substantiated");
    maxTierEl.value = String(skData.rules?.max_tier3_total ?? 2);
    prefSubEl.checked = Boolean(skData.rules?.prefer_substantiated ?? true);
    if (!maxTierEl.dataset.rbBound) {
      maxTierEl.dataset.rbBound = "1";
      maxTierEl.addEventListener("input", () => syncRbSkillsRulesFromDom());
    }
    if (!prefSubEl.dataset.rbBound) {
      prefSubEl.dataset.rbBound = "1";
      prefSubEl.addEventListener("change", () => syncRbSkillsRulesFromDom());
    }

    const catWrap = el("rb-skill-categories-list");
    catWrap.innerHTML = "";
    (skData.categories || []).forEach((cat, idx) => {
      const row = document.createElement("div");
      row.className = "rb-row";
      row.dataset.rbSubtab = "skills";
      row.dataset.rbEntryId = cat.id || "";
      row.dataset.rbField = "skills";

      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.placeholder = "Category ID";
      idIn.className = "mono";
      idIn.value = cat.id || "";
      idIn.addEventListener("input", () => {
        cat.id = idIn.value;
      });
      row.appendChild(idIn);

      const lblIn = document.createElement("input");
      lblIn.type = "text";
      lblIn.placeholder = "Display Label (e.g. AI \\& ML)";
      lblIn.className = "rb-row-grow";
      lblIn.value = cat.label || "";
      lblIn.addEventListener("input", () => {
        cat.label = lblIn.value;
      });
      row.appendChild(lblIn);
      attachLatexField(lblIn, { defaultMode: "rich", inline: true });

      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-danger btn-sm";
      del.textContent = "Remove";
      del.addEventListener("click", () => {
        skData.categories.splice(idx, 1);
        renderRbSkillsSection();
      });
      row.appendChild(del);
      catWrap.appendChild(row);
    });

    const skillsWrap = el("rb-skills-list");
    skillsWrap.innerHTML = "";
    const catIndexMap = new Map();
    (skData.categories || []).forEach((cat, idx) => {
      catIndexMap.set(cat.id, idx % 6);
    });
    const catLabelMap = new Map();
    (skData.categories || []).forEach((cat) => {
      const rawLbl = cat.label || cat.id;
      const dispLbl = window.LatexEditor ? window.LatexEditor.toPlainText(rawLbl) : rawLbl;
      catLabelMap.set(cat.id, dispLbl || rawLbl);
    });

    (skData.skills || []).forEach((sk, idx) => {
      const row = document.createElement("div");
      const tierVal = Number(sk.tier ?? 2);
      const catIdx = catIndexMap.get(sk.category) ?? 0;
      row.className = "rb-bullet-card rb-skill-card";
      row.dataset.tier = String(tierVal);
      row.dataset.catIdx = String(catIdx);
      row.dataset.rbSubtab = "skills";
      row.dataset.rbEntryId = sk.category || "";
      row.dataset.rbField = "skills";

      const r1 = document.createElement("div");
      r1.className = "rb-row";

      const catPill = document.createElement("span");
      catPill.className = "rb-cat-pill";
      catPill.dataset.catIdx = String(catIdx);
      catPill.textContent = catLabelMap.get(sk.category) || sk.category || "Category";
      r1.appendChild(catPill);

      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.placeholder = "Skill ID";
      idIn.className = "mono";
      idIn.value = sk.id || "";
      idIn.addEventListener("input", () => {
        sk.id = idIn.value;
      });
      r1.appendChild(idIn);

      const nameIn = document.createElement("input");
      nameIn.type = "text";
      nameIn.placeholder = "Skill Name";
      nameIn.className = "rb-row-grow";
      nameIn.value = sk.name || "";
      nameIn.addEventListener("input", () => {
        sk.name = nameIn.value;
      });
      r1.appendChild(nameIn);
      attachLatexField(nameIn, { defaultMode: "rich", inline: true });

      const catSel = document.createElement("select");
      for (const cat of skData.categories || []) {
        const opt = document.createElement("option");
        opt.value = cat.id;
        opt.textContent = cat.id;
        catSel.appendChild(opt);
      }
      catSel.value = sk.category || (skData.categories?.[0]?.id ?? "");
      catSel.addEventListener("change", () => {
        sk.category = catSel.value;
        const nextCatIdx = catIndexMap.get(sk.category) ?? 0;
        row.dataset.catIdx = String(nextCatIdx);
        catPill.dataset.catIdx = String(nextCatIdx);
        catPill.textContent = catLabelMap.get(sk.category) || sk.category;
      });
      r1.appendChild(catSel);

      const tierSel = document.createElement("select");
      for (const t of [1, 2, 3]) {
        const opt = document.createElement("option");
        opt.value = String(t);
        opt.textContent = `Tier ${t}`;
        tierSel.appendChild(opt);
      }
      tierSel.value = String(tierVal);
      tierSel.addEventListener("change", () => {
        sk.tier = Number(tierSel.value);
        row.dataset.tier = String(sk.tier);
      });
      r1.appendChild(tierSel);

      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-danger btn-sm";
      del.textContent = "Delete";
      del.addEventListener("click", () => {
        skData.skills.splice(idx, 1);
        renderRbSkillsSection();
      });
      r1.appendChild(del);
      row.appendChild(r1);

      const r2 = document.createElement("div");
      r2.className = "rb-row";

      const alwLbl = document.createElement("label");
      alwLbl.className = "rb-checkbox-label";
      const alwCb = document.createElement("input");
      alwCb.type = "checkbox";
      alwCb.checked = Boolean(sk.always_include);
      alwCb.addEventListener("change", () => {
        sk.always_include = alwCb.checked;
      });
      alwLbl.appendChild(alwCb);
      const alwTxt = document.createElement("span");
      alwTxt.textContent = "always_include";
      alwLbl.appendChild(alwTxt);
      r2.appendChild(alwLbl);

      const genLbl = document.createElement("label");
      genLbl.className = "rb-checkbox-label";
      const genCb = document.createElement("input");
      genCb.type = "checkbox";
      genCb.checked = Boolean(sk.generic_fill);
      genCb.addEventListener("change", () => {
        sk.generic_fill = genCb.checked;
      });
      genLbl.appendChild(genCb);
      const genTxt = document.createElement("span");
      genTxt.textContent = "generic_fill";
      genLbl.appendChild(genTxt);
      r2.appendChild(genLbl);

      const aliasIn = document.createElement("input");
      aliasIn.type = "text";
      aliasIn.placeholder = "aliases (comma-separated)";
      aliasIn.className = "rb-row-grow";
      aliasIn.value = joinCsvList(sk.aliases);
      aliasIn.addEventListener("input", () => {
        sk.aliases = splitCsvList(aliasIn.value);
      });
      r2.appendChild(aliasIn);

      row.appendChild(r2);
      skillsWrap.appendChild(row);
    });
  }

  function renderRbProjectsSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const sidebar = el("rb-projects-sidebar");
    const editor = el("rb-project-editor");
    sidebar.innerHTML = "";
    editor.innerHTML = "";

    const projects = rb.projects || [];
    if (!projects.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No projects yet. Click '+ New Project' to create one.";
      editor.appendChild(p);
      return;
    }

    if (state.rbSelectedProjectIdx >= projects.length || state.rbSelectedProjectIdx < 0) {
      state.rbSelectedProjectIdx = 0;
    }

    projects.forEach((proj, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `rb-project-tab${idx === state.rbSelectedProjectIdx ? " active" : ""}`;

      const nameEl = document.createElement("strong");
      nameEl.className = "rb-project-tab-title";
      nameEl.textContent = proj.name || proj.id || "Untitled";
      btn.appendChild(nameEl);

      const statusBadge = document.createElement("span");
      statusBadge.className = proj.pinned ? "badge badge-accent" : "badge badge-neutral";
      statusBadge.textContent = proj.pinned ? "Pinned" : "Pool";
      btn.appendChild(statusBadge);

      btn.addEventListener("click", () => {
        state.rbSelectedProjectIdx = idx;
        renderRbProjectsSection();
        applyResumeBankLayoutHighlights();
      });
      sidebar.appendChild(btn);
    });

    const proj = projects[state.rbSelectedProjectIdx];
    const isNew = Boolean(proj._isNew);

    const actions = document.createElement("div");
    actions.className = "rb-project-top-actions";

    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.id = "rb-save-project-btn";
    saveBtn.className = "btn btn-primary btn-sm";
    saveBtn.textContent = isNew ? "Create Project File" : "Save Project";
    saveBtn.addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", saveBtn);
    });
    actions.appendChild(saveBtn);

    const previewProjBtn = document.createElement("button");
    previewProjBtn.type = "button";
    previewProjBtn.id = "rb-preview-unsaved-project-btn";
    previewProjBtn.className = "btn btn-secondary btn-sm";
    previewProjBtn.textContent = "Preview";
    previewProjBtn.addEventListener("click", async () => {
      await runWithBtnSpinner(previewProjBtn, async () => {
        try {
          await fetchResumeBankPreview({
            project: {
              id: proj.id,
              name: proj.name,
              url: proj.url || null,
              dates: proj.dates || null,
              pinned: Boolean(proj.pinned),
              tags: proj.tags || [],
              skills: proj.skills || [],
              bullets: proj.bullets || [],
            },
            project_target_id: isNew ? null : (proj._savedId || proj.id),
          });
          showToast("Compiled unsaved project preview.", "success");
        } catch (err) {
          showToast(`Project preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });
    actions.appendChild(previewProjBtn);

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.id = "rb-delete-project-btn";
    delBtn.className = "btn btn-danger btn-sm";
    delBtn.textContent = isNew ? "Discard Draft" : "Delete Project";
    delBtn.addEventListener("click", async () => {
      if (isNew) {
        projects.splice(state.rbSelectedProjectIdx, 1);
        state.rbSelectedProjectIdx = Math.max(0, state.rbSelectedProjectIdx - 1);
        renderRbProjectsSection();
        showToast("Discarded unsaved project draft.", "info");
        return;
      }
      await runWithBtnSpinner(delBtn, async () => {
        try {
          const targetId = encodeURIComponent(proj._savedId || proj.id);
          const res = await apiFetch(`/api/resume-bank/projects/${targetId}`, {
            method: "DELETE",
          });
          applyLoadedResumeBank(res);
          state.rbSelectedProjectIdx = Math.max(0, state.rbSelectedProjectIdx - 1);
          renderRbProjectsSection();
          showRbResetFeedback(`Deleted project '${proj.id}'.`, res);
          await afterResumeBankMutation();
        } catch (err) {
          showToast(`Delete project failed: ${err.message}`, "error");
        }
      }, "Deleting...");
    });
    actions.appendChild(delBtn);

    editor.appendChild(actions);

    const headRow = document.createElement("div");
    headRow.className = "rb-row";
    const idIn = document.createElement("input");
    idIn.type = "text";
    idIn.placeholder = "Project ID (e.g. proj_my_tool)";
    idIn.className = "mono";
    idIn.value = proj.id || "";
    idIn.addEventListener("input", () => {
      proj.id = idIn.value;
      editor.querySelectorAll("[data-rb-entry-id]").forEach((elNode) => {
        elNode.dataset.rbEntryId = proj.id;
      });
    });
    headRow.appendChild(idIn);

    const nameIn = document.createElement("input");
    nameIn.type = "text";
    nameIn.placeholder = "Project Name";
    nameIn.className = "rb-row-grow";
    nameIn.dataset.rbSubtab = "projects";
    nameIn.dataset.rbEntryId = proj.id || "";
    nameIn.dataset.rbField = "name";
    nameIn.value = proj.name || "";
    nameIn.addEventListener("input", () => {
      proj.name = nameIn.value;
    });
    headRow.appendChild(nameIn);
    attachLatexField(nameIn, { defaultMode: "rich", inline: true });

    const pinLbl = document.createElement("label");
    pinLbl.className = "rb-checkbox-label";
    const pinCb = document.createElement("input");
    pinCb.type = "checkbox";
    pinCb.checked = Boolean(proj.pinned);
    pinCb.addEventListener("change", () => {
      proj.pinned = pinCb.checked;
    });
    pinLbl.appendChild(pinCb);
    const pinTxt = document.createElement("span");
    pinTxt.textContent = "Pinned";
    pinLbl.appendChild(pinTxt);
    headRow.appendChild(pinLbl);
    editor.appendChild(headRow);

    const metaRow = document.createElement("div");
    metaRow.className = "rb-row";

    const urlIn = document.createElement("input");
    urlIn.type = "text";
    urlIn.placeholder = "Project URL (optional)";
    urlIn.className = "rb-row-grow";
    urlIn.value = proj.url || "";
    urlIn.addEventListener("input", () => {
      proj.url = urlIn.value.trim() || null;
    });
    metaRow.appendChild(urlIn);

    const datesIn = document.createElement("input");
    datesIn.type = "text";
    datesIn.placeholder = "Dates (optional)";
    datesIn.dataset.rbSubtab = "projects";
    datesIn.dataset.rbEntryId = proj.id || "";
    datesIn.dataset.rbField = "dates";
    datesIn.value = proj.dates || "";
    datesIn.addEventListener("input", () => {
      proj.dates = datesIn.value.trim() || null;
    });
    metaRow.appendChild(datesIn);
    attachLatexField(datesIn, { defaultMode: "rich", inline: true });
    editor.appendChild(metaRow);

    const tagsRow = document.createElement("div");
    tagsRow.className = "rb-row";

    const pSkillsIn = document.createElement("input");
    pSkillsIn.type = "text";
    pSkillsIn.placeholder = "Project skills (comma-separated IDs)";
    pSkillsIn.className = "rb-row-grow";
    pSkillsIn.value = joinCsvList(proj.skills);
    pSkillsIn.addEventListener("input", () => {
      proj.skills = splitCsvList(pSkillsIn.value);
    });
    tagsRow.appendChild(pSkillsIn);

    const pTagsIn = document.createElement("input");
    pTagsIn.type = "text";
    pTagsIn.placeholder = "Project tags (comma-separated)";
    pTagsIn.className = "rb-row-grow";
    pTagsIn.value = joinCsvList(proj.tags);
    pTagsIn.addEventListener("input", () => {
      proj.tags = splitCsvList(pTagsIn.value);
    });
    tagsRow.appendChild(pTagsIn);
    editor.appendChild(tagsRow);

    const bHead = document.createElement("div");
    bHead.className = "section-row";
    const bLbl = document.createElement("strong");
    bLbl.textContent = `Bullets (${(proj.bullets || []).length})`;
    bHead.appendChild(bLbl);
    const addB = document.createElement("button");
    addB.type = "button";
    addB.className = "btn btn-secondary btn-sm";
    addB.textContent = "+ Add Bullet";
    addB.addEventListener("click", () => {
      proj.bullets = proj.bullets || [];
      proj.bullets.push({
        id: `${proj.id || "proj"}_b${proj.bullets.length + 1}_${Date.now().toString().slice(-4)}`,
        text: "",
        required: false,
        exclusive_group: null,
        skills: [],
        tags: [],
      });
      renderRbProjectsSection();
    });
    bHead.appendChild(addB);
    editor.appendChild(bHead);

    const bulletsWrap = document.createElement("div");
    bulletsWrap.className = "rb-stack";
    proj.bullets = proj.bullets || [];
    renderRbBulletCards(bulletsWrap, proj.bullets, () => {
      renderRbProjectsSection();
      applyResumeBankLayoutHighlights();
    }, "projects", proj.id);
    editor.appendChild(bulletsWrap);
  }

  function renderRbTemplateSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const tpl = rb.template || {};
    const badge = el("rb-template-badge");
    badge.textContent = tpl.is_custom ? "Custom template.tex" : "Default template";
    badge.className = tpl.is_custom ? "badge badge-accent" : "badge badge-neutral";
    const tplEl = el("rb-template-editor");
    tplEl.dataset.rbSubtab = "template";
    tplEl.dataset.rbField = "content";
    tplEl.value = tpl.content || "";
    if (!tplEl.dataset.rbBound) {
      tplEl.dataset.rbBound = "1";
      tplEl.addEventListener("input", () => {
        if (state.resumeBank) {
          state.resumeBank.template = {
            ...(state.resumeBank.template || { is_custom: false }),
            content: tplEl.value,
          };
        }
      });
    }
    attachLatexField(tplEl, {
      defaultMode: "raw",
      multiline: true,
      allowLists: true,
      isDocument: true,
      inline: false,
    });
  }

  function applyLoadedResumeBank(data) {
    state.resumeBank = data;
    if (data && data.layout_check && Array.isArray(data.layout_check.issues)) {
      state.resumeBankLayoutIssues = data.layout_check.issues;
    } else if (Array.isArray(data?.issues)) {
      state.resumeBankLayoutIssues = data.issues;
    } else {
      state.resumeBankLayoutIssues = [];
    }
    if (!Array.isArray(state.resumeBank.publications)) {
      state.resumeBank.publications = [];
    }
    for (const p of state.resumeBank.projects || []) {
      p._savedId = p.id;
      p._isNew = false;
    }
    const warnings = data.latex_warnings || [];
    const warnBox = el("rb-latex-warnings");
    const warnText = el("rb-latex-warnings-text");
    if (warnings.length) {
      const msg = `LaTeX validation notice: ${warnings.join(" | ")}`;
      if (warnText) {
        warnText.textContent = msg;
      } else {
        warnBox.textContent = msg;
      }
      warnBox.classList.remove("hidden");
    } else {
      if (warnText) {
        warnText.textContent = "";
      } else {
        warnBox.textContent = "";
      }
      warnBox.classList.add("hidden");
    }
    renderRbHeaderSection();
    renderRbExperienceSection();
    renderRbEducationSection();
    if (window.ProfilePublications) {
      window.ProfilePublications.renderPublicationsSection({
        resumeBank: state.resumeBank,
        attachLatexField,
        splitCsvList,
        joinCsvList,
        showToast,
      });
    }
    renderRbSkillsSection();
    renderRbProjectsSection();
    renderRbTemplateSection();
    applyResumeBankLayoutHighlights();
  }

  async function loadResumeBank() {
    const data = await apiFetch("/api/resume-bank");
    applyLoadedResumeBank(data);
  }

  async function afterResumeBankMutation() {
    window.dispatchEvent(new CustomEvent("pr:profile-saved"));
    await Promise.all([loadSummary(), loadJobs()]);
    if (state.rbPreviewActive) {
      await fetchResumeBankPreview(null).catch(() => {});
    }
  }

  async function fetchResumeBankPreview(overrides) {
    const mode = el("rb-preview-all-toggle").checked ? "all" : "default";
    const errBox = el("rb-preview-error");
    const errText = el("rb-preview-error-text");
    const wrap = el("rb-preview-wrap");
    const iframe = el("rb-preview-iframe");
    const emptyMsg = el("rb-preview-empty");
    const meta = el("rb-preview-meta");

    errBox.classList.add("hidden");
    if (errText) {
      errText.textContent = "";
    } else {
      errBox.textContent = "";
    }
    meta.textContent = `Compiling (${mode})...`;

    const payload =
      typeof overrides === "string"
        ? { mode, template_tex: overrides }
        : { mode, ...(overrides || {}) };

    const resp = await fetch("/api/resume-bank/preview", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Resume-Agent-CSRF": "1",
      },
      body: JSON.stringify(payload),
    });

    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const errPayload = await resp.json();
        detail = formatApiDetail(errPayload && errPayload.detail) || detail;
      } catch (_) {
        detail = (await resp.text()) || detail;
      }
      meta.textContent = "Preview failed";
      if (errText) {
        errText.textContent = detail;
      } else {
        errBox.textContent = detail;
      }
      errBox.classList.remove("hidden");
      throw new Error(detail);
    }

    const blob = await resp.blob();
    if (state.rbPreviewUrl) {
      URL.revokeObjectURL(state.rbPreviewUrl);
      state.rbPreviewUrl = null;
    }
    const blobUrl = URL.createObjectURL(blob);
    state.rbPreviewUrl = blobUrl;
    state.rbPreviewActive = true;

    const pages = resp.headers.get("X-Resume-Preview-Pages") || "?";
    const fill = resp.headers.get("X-Resume-Preview-Fill-Ratio");
    const fillTxt = fill ? ` | Fill: ${Math.round(Number(fill) * 100)}%` : "";
    meta.textContent = `${pages} page(s)${fillTxt} | Mode: ${mode}`;

    emptyMsg.classList.add("hidden");
    wrap.classList.remove("hidden");
    window.setTimeout(() => {
      if (state.rbPreviewUrl === blobUrl) {
        iframe.src = blobUrl;
      }
    }, 0);
  }


  function bindResumeBankEvents() {
    el("rb-latex-warnings-dismiss").addEventListener("click", () => {
      el("rb-latex-warnings").classList.add("hidden");
    });
    el("rb-preview-error-dismiss").addEventListener("click", () => {
      el("rb-preview-error").classList.add("hidden");
    });
    el("rb-import-error-dismiss").addEventListener("click", () => {
      el("rb-import-error").classList.add("hidden");
    });
    document.querySelectorAll(".rb-subtab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        activateResumeBankSubtab(btn.dataset.rbSubtab);
      });
    });

    el("rb-add-contact-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      state.resumeBank.bank.header.contact_items.push("");
      renderRbHeaderSection();
    });

    el("rb-add-link-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      state.resumeBank.bank.header.links.push({ label: "", url: "" });
      renderRbHeaderSection();
    });

    el("rb-save-bank-btn").addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", el("rb-save-bank-btn"));
    });

    el("rb-preview-unsaved-bank-btn").addEventListener("click", async () => {
      const bank = syncRbHeaderFromDom();
      if (!bank) return;
      const btn = el("rb-preview-unsaved-bank-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview({ bank });
          showToast("Compiled unsaved Header & Limits preview.", "success");
        } catch (err) {
          showToast(`Preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });

    el("rb-add-exp-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      const idx = state.resumeBank.experiences.length + 1;
      state.resumeBank.experiences.push({
        id: `exp_role_${idx}_${Date.now().toString().slice(-4)}`,
        company: "",
        title: "",
        location: "",
        start_date: "",
        end_date: "",
        dates: "",
        pinned: false,
        bullets: [
          {
            id: `exp_role_${idx}_b1_${Date.now().toString().slice(-4)}`,
            text: "",
            required: true,
            exclusive_group: null,
            skills: [],
            tags: [],
          },
        ],
      });
      renderRbExperienceSection();
      showToast("Added new experience role draft.", "info");
    });

    el("rb-save-exp-btn").addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", el("rb-save-exp-btn"));
    });

    el("rb-preview-unsaved-exp-btn").addEventListener("click", async () => {
      if (!state.resumeBank) return;
      const btn = el("rb-preview-unsaved-exp-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview({ experiences: state.resumeBank.experiences });
          showToast("Compiled unsaved Experience preview.", "success");
        } catch (err) {
          showToast(`Preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });

    el("rb-add-edu-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      const idx = state.resumeBank.educations.length + 1;
      state.resumeBank.educations.push({
        id: `edu_${idx}_${Date.now().toString().slice(-4)}`,
        institution: "",
        degree: "",
        field: "",
        graduation_date: "",
        dates: "",
        location: "",
        pinned: false,
        notes: [],
        coursework: [],
      });
      renderRbEducationSection();
      showToast("Added new education entry draft.", "info");
    });

    el("rb-save-edu-btn").addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", el("rb-save-edu-btn"));
    });

    el("rb-preview-unsaved-edu-btn").addEventListener("click", async () => {
      if (!state.resumeBank) return;
      const btn = el("rb-preview-unsaved-edu-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview({ educations: state.resumeBank.educations });
          showToast("Compiled unsaved Education preview.", "success");
        } catch (err) {
          showToast(`Preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });

    if (window.ProfilePublications) {
      window.ProfilePublications.initPublicationsControls({
        getResumeBank: () => state.resumeBank,
        apiFetch,
        applyLoadedResumeBank,
        applyResumeBankLayoutHighlights,
        saveAllResumeBankSections,
        renderRbHeaderSection,
        showRbResetFeedback,
        afterResumeBankMutation,
        fetchResumeBankPreview,
        attachLatexField,
        splitCsvList,
        joinCsvList,
        showToast,
      });
    }

    el("rb-add-cat-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      const idx = state.resumeBank.skills.categories.length + 1;
      state.resumeBank.skills.categories.push({ id: `cat_${idx}`, label: `Category ${idx}` });
      renderRbSkillsSection();
      showToast("Added new skill category.", "info");
    });

    el("rb-add-skill-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      const cats = state.resumeBank.skills.categories || [];
      const idx = state.resumeBank.skills.skills.length + 1;
      state.resumeBank.skills.skills.push({
        id: `skill_${idx}_${Date.now().toString().slice(-4)}`,
        name: "",
        category: cats[0]?.id || "general",
        tier: 2,
        always_include: false,
        generic_fill: false,
        aliases: [],
      });
      renderRbSkillsSection();
      showToast("Added new skill draft.", "info");
    });

    el("rb-save-skills-btn").addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", el("rb-save-skills-btn"));
    });

    el("rb-preview-unsaved-skills-btn").addEventListener("click", async () => {
      const skillsPayload = syncRbSkillsRulesFromDom();
      if (!skillsPayload) return;
      const btn = el("rb-preview-unsaved-skills-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview({ skills: skillsPayload });
          showToast("Compiled unsaved Skills preview.", "success");
        } catch (err) {
          showToast(`Preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });

    el("rb-new-project-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      const idx = state.resumeBank.projects.length + 1;
      state.resumeBank.projects.push({
        id: `proj_new_${idx}_${Date.now().toString().slice(-4)}`,
        name: "New Project",
        url: null,
        dates: null,
        pinned: false,
        tags: [],
        skills: [],
        bullets: [
          {
            id: `proj_new_${idx}_b1_${Date.now().toString().slice(-4)}`,
            text: "",
            required: true,
            exclusive_group: null,
            skills: [],
            tags: [],
          },
        ],
        _isNew: true,
      });
      state.rbSelectedProjectIdx = state.resumeBank.projects.length - 1;
      renderRbProjectsSection();
      showToast("Created new project draft.", "info");
    });

    el("rb-save-template-btn").addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", el("rb-save-template-btn"));
    });

    el("rb-reset-template-btn").addEventListener("click", async () => {
      const btn = el("rb-reset-template-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          const res = await apiFetch("/api/resume-bank/template", { method: "DELETE" });
          if (state.resumeBank) {
            state.resumeBank.template = { is_custom: res.is_custom, content: res.content };
            renderRbTemplateSection();
          }
          showRbResetFeedback("Reset to default template.", res);
          await afterResumeBankMutation();
        } catch (err) {
          showToast(`Reset template failed: ${err.message}`, "error");
        }
      }, "Resetting...");
    });

    el("rb-import-tex-btn").addEventListener("click", async () => {
      const texRaw = el("rb-import-tex-input").value;
      const errBox = el("rb-import-error");
      const errText = el("rb-import-error-text");
      if (!texRaw.trim()) {
        const msg = "Please paste a LaTeX (.tex) resume before clicking Import .tex.";
        if (errText) {
          errText.textContent = msg;
        } else {
          errBox.textContent = msg;
        }
        errBox.classList.remove("hidden");
        showToast(msg, "error");
        return;
      }
      errBox.classList.add("hidden");
      if (errText) errText.textContent = "";

      const btn = el("rb-import-tex-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          const res = await apiFetch("/api/resume-bank/import-tex", {
            method: "POST",
            body: JSON.stringify({
              tex_content: texRaw,
              smart_import: el("rb-import-smart-toggle").checked,
            }),
          });
          applyLoadedResumeBank(res);
          showRbResetFeedback("Imported .tex into Resume Bank.", res);
          await afterResumeBankMutation();
        } catch (err) {
          const msg = `Import .tex failed: ${err.message}`;
          if (errText) {
            errText.textContent = msg;
          } else {
            errBox.textContent = msg;
          }
          errBox.classList.remove("hidden");
          showToast(msg, "error");
        }
      }, "Importing...");
    });

    el("rb-preview-btn").addEventListener("click", async () => {
      const btn = el("rb-preview-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview(null);
          showToast("Compiled Base Resume Preview.", "success");
        } catch (err) {
          showToast(`Preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });

    el("rb-preview-unsaved-tpl-btn").addEventListener("click", async () => {
      const tplText = el("rb-template-editor").value;
      if (!tplText.trim()) {
        showToast("template.tex cannot be empty.", "error");
        return;
      }
      const btn = el("rb-preview-unsaved-tpl-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview({ template_tex: tplText });
          showToast("Compiled unsaved template preview.", "success");
        } catch (err) {
          showToast(`Template preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });
  }

  window.PauseResumeBank = {
    loadResumeBank,
    applyResumeBankLayoutHighlights,
    bindResumeBankEvents,
    getResumeBank: () => state.resumeBank,
  };
})();
