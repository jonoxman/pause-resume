(function () {
  "use strict";

  const SECTION_KEYS = [
    { key: "experience", label: "Experience" },
    { key: "education", label: "Education" },
    { key: "publications", label: "Publications" },
    { key: "skills", label: "Skills" },
    { key: "projects", label: "Projects" },
  ];

  const DEFAULT_PINNED_SECTIONS = {
    experience: true,
    education: true,
    publications: false,
    skills: true,
    projects: false,
  };

  const DEFAULT_SELECTION_LIMITS = {
    max_experience_entries: 3,
    max_bullets_per_experience: 4,
    max_projects: 2,
    max_bullets_per_project: 3,
    max_skills_per_category: 10,
    max_publications: 3,
    min_page_fill_ratio: 0.9,
  };

  function normalizePinnedSections(raw) {
    if (Array.isArray(raw)) {
      const set = new Set(raw.map((s) => String(s || "").trim().toLowerCase()));
      const out = {};
      for (const { key } of SECTION_KEYS) {
        out[key] = set.has(key);
      }
      return out;
    }
    if (raw && typeof raw === "object") {
      const out = {};
      for (const { key } of SECTION_KEYS) {
        out[key] = raw[key] === undefined ? DEFAULT_PINNED_SECTIONS[key] : Boolean(raw[key]);
      }
      return out;
    }
    return { ...DEFAULT_PINNED_SECTIONS };
  }

  function renderPinnedSections(bank, containerEl) {
    if (!bank || !containerEl) return;
    const pinned = normalizePinnedSections(bank.pinned_sections);
    bank.pinned_sections = pinned;
    containerEl.innerHTML = "";

    for (const { key, label } of SECTION_KEYS) {
      const lbl = document.createElement("label");
      lbl.className = "rb-pinned-section-item";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.dataset.pinnedSection = key;
      cb.dataset.rbSubtab = "header";
      cb.dataset.rbField = "pinned_sections";
      cb.checked = Boolean(pinned[key]);
      cb.addEventListener("change", () => {
        bank.pinned_sections[key] = cb.checked;
      });
      lbl.appendChild(cb);
      const txt = document.createElement("span");
      txt.textContent = label;
      lbl.appendChild(txt);
      containerEl.appendChild(lbl);
    }
  }

  function syncPinnedSectionsFromDom(bank, containerEl) {
    if (!bank || !containerEl) return;
    const pinned = normalizePinnedSections(bank.pinned_sections);
    containerEl.querySelectorAll("input[data-pinned-section]").forEach((cb) => {
      const key = cb.dataset.pinnedSection;
      if (key) pinned[key] = Boolean(cb.checked);
    });
    bank.pinned_sections = pinned;
  }

  function createLabeledField(labelText, inputEl, grow) {
    const wrap = document.createElement("div");
    wrap.className = grow ? "rb-pub-field rb-row-grow" : "rb-pub-field";
    const lbl = document.createElement("label");
    lbl.textContent = labelText;
    wrap.appendChild(lbl);
    wrap.appendChild(inputEl);
    return wrap;
  }

  function renderPublicationsSection(ctx) {
    const { resumeBank, attachLatexField, splitCsvList, joinCsvList } = ctx;
    const wrap = document.getElementById("rb-publications-list");
    if (!resumeBank || !wrap) return;
    wrap.innerHTML = "";
    const pubs = resumeBank.publications || [];
    if (!pubs.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No publication entries yet.";
      wrap.appendChild(p);
      return;
    }

    pubs.forEach((pub, idx) => {
      const card = document.createElement("div");
      card.className = "rb-entry-card rb-pub-card";
      card.dataset.rbSubtab = "publications";
      card.dataset.rbEntryId = pub.id || "";

      const head = document.createElement("div");
      head.className = "rb-row";

      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.placeholder = "Publication ID";
      idIn.className = "mono";
      idIn.value = pub.id || "";
      head.appendChild(idIn);

      const titleIn = document.createElement("input");
      titleIn.type = "text";
      titleIn.placeholder = "Title (name of publication)";
      titleIn.className = "rb-row-grow";
      titleIn.dataset.rbSubtab = "publications";
      titleIn.dataset.rbEntryId = pub.id || "";
      titleIn.dataset.rbField = "title";
      titleIn.value = pub.title || "";
      titleIn.addEventListener("input", () => {
        pub.title = titleIn.value;
      });
      head.appendChild(titleIn);
      attachLatexField(titleIn, { defaultMode: "rich", inline: true });

      const pinLbl = document.createElement("label");
      pinLbl.className = "rb-checkbox-label";
      const pinCb = document.createElement("input");
      pinCb.type = "checkbox";
      pinCb.checked = Boolean(pub.pinned);
      pinCb.addEventListener("change", () => {
        pub.pinned = pinCb.checked;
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
        pubs.splice(idx, 1);
        renderPublicationsSection(ctx);
      });
      head.appendChild(delBtn);
      card.appendChild(head);

      const row2 = document.createElement("div");
      row2.className = "rb-pub-row";

      const authorsIn = document.createElement("input");
      authorsIn.type = "text";
      authorsIn.placeholder = "e.g., Jane Doe, John Smith, Alex Lee (comma-separated, in order)";
      authorsIn.dataset.rbSubtab = "publications";
      authorsIn.dataset.rbEntryId = pub.id || "";
      authorsIn.dataset.rbField = "authors";
      authorsIn.value = pub.authors || "";
      authorsIn.addEventListener("input", () => {
        pub.authors = authorsIn.value;
      });
      row2.appendChild(createLabeledField("Author(s)", authorsIn, true));
      attachLatexField(authorsIn, { defaultMode: "rich", inline: true });

      const venueIn = document.createElement("input");
      venueIn.type = "text";
      venueIn.placeholder = "Venue / Journal";
      venueIn.dataset.rbSubtab = "publications";
      venueIn.dataset.rbEntryId = pub.id || "";
      venueIn.dataset.rbField = "venue";
      venueIn.value = pub.venue || "";
      venueIn.addEventListener("input", () => {
        pub.venue = venueIn.value;
      });
      row2.appendChild(createLabeledField("Venue / Journal", venueIn, true));
      attachLatexField(venueIn, { defaultMode: "rich", inline: true });

      idIn.addEventListener("input", () => {
        pub.id = idIn.value;
        card.dataset.rbEntryId = pub.id;
        titleIn.dataset.rbEntryId = pub.id;
        authorsIn.dataset.rbEntryId = pub.id;
        venueIn.dataset.rbEntryId = pub.id;
        formatIn.dataset.rbEntryId = pub.id;
        notesIn.dataset.rbEntryId = pub.id;
      });

      card.appendChild(row2);

      const row3 = document.createElement("div");
      row3.className = "rb-pub-row";

      const linkIn = document.createElement("input");
      linkIn.type = "text";
      linkIn.placeholder = "https://... (optional)";
      linkIn.value = pub.url ?? pub.link ?? "";
      linkIn.addEventListener("input", () => {
        pub.url = linkIn.value;
      });
      row3.appendChild(createLabeledField("Link", linkIn, true));

      const formatIn = document.createElement("input");
      formatIn.type = "text";
      formatIn.placeholder = "Journal, Conference, Workshop, Preprint";
      formatIn.dataset.rbSubtab = "publications";
      formatIn.dataset.rbEntryId = pub.id || "";
      formatIn.dataset.rbField = "format";
      formatIn.value = pub.format || "";
      formatIn.addEventListener("input", () => {
        pub.format = formatIn.value;
      });
      row3.appendChild(createLabeledField("Format", formatIn, false));
      attachLatexField(formatIn, { defaultMode: "rich", inline: true });

      const tagsIn = document.createElement("input");
      tagsIn.type = "text";
      tagsIn.placeholder = "tags (comma-separated)";
      tagsIn.value = joinCsvList(pub.tags);
      tagsIn.addEventListener("input", () => {
        pub.tags = splitCsvList(tagsIn.value);
      });
      row3.appendChild(createLabeledField("Tags", tagsIn, false));

      card.appendChild(row3);

      const row4 = document.createElement("div");
      row4.className = "rb-pub-row";

      const notesIn = document.createElement("input");
      notesIn.type = "text";
      notesIn.placeholder = "Optional notes (e.g. Best Paper Award, Oral Presentation)";
      notesIn.dataset.rbSubtab = "publications";
      notesIn.dataset.rbEntryId = pub.id || "";
      notesIn.dataset.rbField = "notes";
      notesIn.value = Array.isArray(pub.notes) ? pub.notes.join("; ") : pub.notes || "";
      notesIn.addEventListener("input", () => {
        pub.notes = notesIn.value;
      });
      row4.appendChild(createLabeledField("Notes", notesIn, true));
      attachLatexField(notesIn, { defaultMode: "rich", inline: true });

      card.appendChild(row4);
      wrap.appendChild(card);
    });
  }

  function initPublicationsControls(ctx) {
    const {
      getResumeBank,
      apiFetch,
      applyLoadedResumeBank,
      renderRbHeaderSection,
      showRbResetFeedback,
      afterResumeBankMutation,
      fetchResumeBankPreview,
      showToast,
    } = ctx;

    const addBtn = document.getElementById("rb-add-pub-btn");
    if (addBtn) {
      addBtn.addEventListener("click", () => {
        const rb = getResumeBank();
        if (!rb) return;
        rb.publications = rb.publications || [];
        const idx = rb.publications.length + 1;
        rb.publications.push({
          id: `pub_${idx}_${Date.now().toString().slice(-4)}`,
          title: "",
          authors: "",
          venue: "",
          url: "",
          format: "",
          notes: "",
          tags: [],
          pinned: false,
        });
        renderPublicationsSection({ ...ctx, resumeBank: rb });
        showToast("Added new publication draft.", "info");
      });
    }

    async function runWithSpinner(btn, fn, label) {
      const pr = window.PauseResume;
      if (pr && typeof pr.withButtonSpinner === "function") {
        return await pr.withButtonSpinner(btn, fn, label);
      }
      if (btn) btn.disabled = true;
      try {
        return await fn();
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    const saveBtn = document.getElementById("rb-save-pub-btn");
    if (saveBtn) {
      saveBtn.addEventListener("click", async () => {
        const rb = getResumeBank();
        if (!rb) return;
        if (typeof ctx.saveAllResumeBankSections === "function") {
          await ctx.saveAllResumeBankSections("Saved Resume Bank.", saveBtn);
          return;
        }
        await runWithSpinner(saveBtn, async () => {
          try {
            const res = await apiFetch("/api/resume-bank/publications", {
              method: "PUT",
              body: JSON.stringify({ publications: rb.publications || [] }),
            });
            applyLoadedResumeBank(res);
            showRbResetFeedback("Saved publications.yaml.", res);
            await afterResumeBankMutation();
          } catch (err) {
            showToast(`Save publications.yaml failed: ${err.message}`, "error");
          }
        }, "Saving...");
      });
    }

    const previewBtn = document.getElementById("rb-preview-unsaved-pub-btn");
    if (previewBtn) {
      previewBtn.addEventListener("click", async () => {
        const rb = getResumeBank();
        if (!rb) return;
        await runWithSpinner(previewBtn, async () => {
          try {
            await fetchResumeBankPreview({ publications: rb.publications || [] });
            showToast("Compiled unsaved Publications preview.", "success");
          } catch (err) {
            showToast(`Preview failed: ${err.message}`, "error");
          }
        }, "Compiling...");
      });
    }

    const restoreBtn = document.getElementById("rb-restore-defaults-btn");
    if (restoreBtn) {
      restoreBtn.addEventListener("click", async () => {
        const rb = getResumeBank();
        if (!rb || !rb.bank) return;
        const confirmed = window.confirm(
          "Restore non-personal defaults (Pinned Sections and Selection Limits)? Personal info and resume entries will not be touched."
        );
        if (!confirmed) return;

        await runWithSpinner(restoreBtn, async () => {
          try {
            const res = await apiFetch("/api/resume-bank/restore-defaults", {
              method: "POST",
            });
            if (res && res.bank) {
              applyLoadedResumeBank(res);
            } else {
              rb.bank.pinned_sections = normalizePinnedSections(
                res?.pinned_sections ?? DEFAULT_PINNED_SECTIONS
              );
              rb.bank.selection_limits = {
                ...DEFAULT_SELECTION_LIMITS,
                ...(res?.selection_limits || {}),
              };
              renderRbHeaderSection();
            }
            showToast("Restored default pinned sections and selection limits.", "success");
            window.dispatchEvent(new CustomEvent("pr:profile-saved"));
          } catch (err) {
            const msg = String(err?.message || "");
            if (msg.includes("404") || msg.includes("405") || msg.includes("501") || msg.includes("Not Found")) {
              rb.bank.pinned_sections = { ...DEFAULT_PINNED_SECTIONS };
              rb.bank.selection_limits = { ...DEFAULT_SELECTION_LIMITS };
              renderRbHeaderSection();
              showToast("Restored default pinned sections and selection limits.", "success");
            } else {
              showToast(`Restore defaults failed: ${msg}`, "error");
            }
          }
        }, "Restoring...");
      });
    }
  }

  window.ProfilePublications = {
    DEFAULT_PINNED_SECTIONS,
    DEFAULT_SELECTION_LIMITS,
    normalizePinnedSections,
    renderPinnedSections,
    syncPinnedSectionsFromDom,
    renderPublicationsSection,
    initPublicationsControls,
  };
})();
