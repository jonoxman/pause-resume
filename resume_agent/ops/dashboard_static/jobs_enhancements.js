(function () {
  "use strict";

  const selectedIds = new Set();

  const C = window.PauseResumeCommon || {};
  const {
    el,
    showToast,
    setButtonLoading: setBtnLoading,
    withButtonSpinner: withBtnSpinner,
    apiFetch,
    formatStatusLabel,
  } = C;

  function pr() {
    return window.PauseResume || {};
  }

  function formatDeterministicScore(score) {
    if (score === null || score === undefined || score === "") return "-";
    const num = Number(score);
    if (!Number.isFinite(num)) return "-";
    if (num === 0) return "0/10";
    if (num > 0 && num < 1) {
      return `${Math.round(num * 10)}/10`;
    }
    if (num > 10) {
      return `${Math.min(10, Math.round(num / 10))}/10`;
    }
    return `${Math.round(num)}/10`;
  }

  function formatAiFitScore(score) {
    if (score === null || score === undefined || score === "") return "-";
    const num = Number(score);
    if (!Number.isFinite(num)) return "-";
    return `${Math.round(num)}/10`;
  }

  function renderSplitFitAndNotes(job) {
    if (!job) return;

    const detScoreEl = el("detail-det-fit-score");
    if (detScoreEl) {
      detScoreEl.textContent = formatDeterministicScore(job.resume_match_score);
    }

    const detReasonEl = el("detail-det-fit-reason");
    if (detReasonEl) {
      const detReason = (job.deterministic_fit_reason || "").trim();
      detReasonEl.textContent = detReason || "(No keyword filter / resume match reason recorded)";
      detReasonEl.classList.toggle("muted", !detReason);
    }

    const llmScoreEl = el("detail-llm-fit-score");
    if (llmScoreEl) {
      llmScoreEl.textContent = formatAiFitScore(job.fit_score);
    }

    const llmReasonEl = el("detail-fit-reason");
    if (llmReasonEl) {
      const llmReason = (job.fit_reason || "").trim();
      llmReasonEl.textContent = llmReason || "(No AI filter assessment recorded)";
      llmReasonEl.classList.toggle("muted", !llmReason);
    }

    const notesEl = el("job-user-notes");
    if (notesEl) {
      notesEl.value = job.user_notes || job.outcome_notes || "";
    }

    const followUpEl = el("job-follow-up-date");
    if (followUpEl) {
      const rawFollowUp = job.follow_up_date || job.follow_up_at || "";
      followUpEl.value = rawFollowUp ? String(rawFollowUp).trim().slice(0, 10) : "";
    }
  }

  function updateBulkBarAndSelectAll() {
    const checkboxes = Array.from(document.querySelectorAll("#jobs-tbody .job-row-checkbox"));
    let checkedCount = 0;
    for (const cb of checkboxes) {
      const id = Number(cb.dataset.jobId);
      const isChecked = Number.isFinite(id) && selectedIds.has(id);
      cb.checked = isChecked;
      if (isChecked) checkedCount += 1;
    }

    const selectAllEl = el("jobs-select-all");
    if (selectAllEl) {
      selectAllEl.checked = checkboxes.length > 0 && checkedCount === checkboxes.length;
      selectAllEl.indeterminate = checkedCount > 0 && checkedCount < checkboxes.length;
    }

    const bulkBar = el("jobs-bulk-bar");
    const countEl = el("bulk-selected-count");
    if (bulkBar) {
      bulkBar.classList.toggle("hidden", selectedIds.size === 0);
    }
    if (countEl) {
      countEl.textContent = `${selectedIds.size} selected`;
    }
  }

  function syncSelectionWithRenderedJobs(jobs) {
    const visibleIds = new Set(
      (Array.isArray(jobs) ? jobs : []).map((j) => Number(j.id)).filter(Number.isFinite)
    );
    for (const id of Array.from(selectedIds)) {
      if (!visibleIds.has(id)) {
        selectedIds.delete(id);
      }
    }
    updateBulkBarAndSelectAll();
  }

  function bindRecalcDeterministic() {
    const btn = el("recalc-det-fit-btn");
    if (!btn) return;
    btn.addEventListener("click", async () => {
      const job = pr().getSelectedJobDetail?.();
      if (!job) return;
      await withBtnSpinner(btn, async () => {
        try {
          const res = await apiFetch(`/api/jobs/${job.id}/fit/deterministic`, {
            method: "POST",
          });
          if (res && res.job) {
            pr().renderJobDetail?.(res.job);
          } else {
            pr().renderJobDetail?.({
              ...job,
              resume_match_score: res?.resume_match_score ?? job.resume_match_score,
              deterministic_fit_reason: res?.deterministic_fit_reason ?? job.deterministic_fit_reason,
            });
          }
          await pr().loadJobs?.();
          showToast(`Resume match recalculated for job #${job.id}.`, "success");
        } catch (err) {
          showToast(`Resume match failed: ${err.message}`, "error");
        }
      }, "Recalculating...");
    });
  }

  function bindRecalcLlm() {
    const btn = el("recalc-llm-fit-btn");
    if (!btn) return;
    btn.addEventListener("click", async () => {
      const job = pr().getSelectedJobDetail?.();
      if (!job) return;
      await withBtnSpinner(btn, async () => {
        try {
          const res = await apiFetch(`/api/jobs/${job.id}/fit/llm`, {
            method: "POST",
          });
          const scoreVal = res?.fit_score ?? res?.job?.fit_score;
          const scoreSuffix = scoreVal != null ? ` (${Math.round(Number(scoreVal))}/10)` : "";
          const nextStatus = res?.job?.status || "PREFILTER_PASSED";
          const friendlyStatus = typeof formatStatusLabel === "function" ? formatStatusLabel(nextStatus) : nextStatus;
          const msg = res?.status_upgraded
            ? `AI filter recalculated${scoreSuffix}. Status upgraded to ${friendlyStatus}.`
            : `AI filter recalculated${scoreSuffix}.`;

          if (res && res.job) {
            pr().renderJobDetail?.(res.job);
            await Promise.all([pr().loadJobs?.(), pr().loadSummary?.()]);
          } else {
            await Promise.all([
              pr().selectJob?.(job.id),
              pr().loadJobs?.(),
              pr().loadSummary?.(),
            ]);
          }
          showToast(msg, "success");
          window.dispatchEvent(new CustomEvent("pr:ai-task-done"));
        } catch (err) {
          showToast(`AI fit failed: ${err.message}`, "error");
        }
      }, "Recalculating...");
    });
  }

  function bindJobNotes() {
    const btn = el("save-job-notes-btn");
    if (!btn) return;
    btn.addEventListener("click", async () => {
      const job = pr().getSelectedJobDetail?.();
      if (!job) return;
      const userNotes = el("job-user-notes") ? el("job-user-notes").value : "";
      const followUpDate = el("job-follow-up-date") ? el("job-follow-up-date").value.trim() : "";
      const stageEl = el("lifecycle-stage");
      const interviewStage = stageEl ? stageEl.value : (job.interview_stage || "");

      await withBtnSpinner(btn, async () => {
        try {
          const [notesRes, lifecycleRes] = await Promise.all([
            apiFetch(`/api/jobs/${job.id}/notes`, {
              method: "PATCH",
              body: JSON.stringify({
                user_notes: userNotes,
                follow_up_date: followUpDate,
              }),
            }),
            apiFetch(`/api/jobs/${job.id}/lifecycle`, {
              method: "POST",
              body: JSON.stringify({
                follow_up_at: followUpDate,
                outcome_notes: userNotes,
                interview_stage: interviewStage,
              }),
            }),
          ]);
          const mergedJob = (notesRes && notesRes.job)
            ? {
                ...notesRes.job,
                follow_up_at: lifecycleRes?.follow_up_at ?? followUpDate,
                outcome_notes: lifecycleRes?.outcome_notes ?? userNotes,
                interview_stage: lifecycleRes?.interview_stage ?? interviewStage,
              }
            : (lifecycleRes || {
                ...job,
                user_notes: userNotes,
                follow_up_date: followUpDate,
                follow_up_at: followUpDate,
                outcome_notes: userNotes,
                interview_stage: interviewStage,
              });
          pr().renderJobDetail?.(mergedJob);
          await pr().loadJobs?.();
          showToast(`Saved notes for job #${job.id}.`, "success");
        } catch (err) {
          showToast(`Failed to save notes: ${err.message}`, "error");
        }
      }, "Saving...");
    });
  }

  function bindBulkSelectionAndActions() {
    const tbody = el("jobs-tbody");
    if (tbody) {
      tbody.addEventListener("change", (ev) => {
        const target = ev.target;
        if (!target || !target.classList || !target.classList.contains("job-row-checkbox")) return;
        const jobId = Number(target.dataset.jobId);
        if (!Number.isFinite(jobId)) return;
        if (target.checked) {
          selectedIds.add(jobId);
        } else {
          selectedIds.delete(jobId);
        }
        updateBulkBarAndSelectAll();
      });
    }

    const selectAllEl = el("jobs-select-all");
    if (selectAllEl) {
      selectAllEl.addEventListener("change", () => {
        const checkboxes = Array.from(document.querySelectorAll("#jobs-tbody .job-row-checkbox"));
        if (selectAllEl.checked) {
          for (const cb of checkboxes) {
            const jobId = Number(cb.dataset.jobId);
            if (Number.isFinite(jobId)) selectedIds.add(jobId);
          }
        } else {
          selectedIds.clear();
        }
        updateBulkBarAndSelectAll();
      });
    }

    const clearBtn = el("bulk-clear-btn");
    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        selectedIds.clear();
        updateBulkBarAndSelectAll();
      });
    }

    const actionButtons = Array.from(document.querySelectorAll("[data-bulk-action]"));
    actionButtons.forEach((btn) => {
      btn.addEventListener("click", async () => {
        const action = btn.getAttribute("data-bulk-action");
        const jobIds = Array.from(selectedIds);
        if (!action || !jobIds.length) return;

        if (action === "delete") {
          const confirmMsg = `Delete ${jobIds.length} selected job(s)? This permanently removes them from the database.`;
          const ok = await (window.uiConfirm
            ? window.uiConfirm(confirmMsg, { title: "Delete Selected Jobs", confirmText: "Delete", danger: true })
            : Promise.resolve(window.confirm(confirmMsg)));
          if (!ok) return;
        }

        const currentDetailId = pr().getSelectedJobId?.();
        const detailAffected = currentDetailId != null && selectedIds.has(Number(currentDetailId));

        actionButtons.forEach((b) => {
          b.disabled = true;
        });
        setBtnLoading(btn, true);
        try {
          const res = await apiFetch("/api/jobs/bulk-action", {
            method: "POST",
            body: JSON.stringify({
              job_ids: jobIds,
              action,
            }),
          });
          selectedIds.clear();
          updateBulkBarAndSelectAll();

          const affected = res?.affected ?? jobIds.length;
          showToast(res?.message || `Bulk ${action}: ${affected} job(s) updated.`, "success");

          if (action === "delete" && detailAffected) {
            pr().clearSelectedJob?.();
          }
          const refreshes = [
            pr().loadSummary?.(),
            pr().loadJobs?.(),
            pr().loadAnalytics?.(),
            window.PauseResumeNotifications?.loadNotifications?.(),
          ];
          if (action !== "delete" && detailAffected) {
            refreshes.push(pr().selectJob?.(currentDetailId));
          }
          await Promise.all(refreshes);
        } catch (err) {
          showToast(`Bulk ${action} failed: ${err.message}`, "error");
        } finally {
          setBtnLoading(btn, false);
          actionButtons.forEach((b) => {
            b.disabled = false;
          });
        }
      });
    });
  }

  function bindExportCsv() {
    const exportBtn = el("export-jobs-csv-btn");
    if (!exportBtn) return;
    exportBtn.addEventListener("click", () => {
      setBtnLoading(exportBtn, true);
      window.setTimeout(() => setBtnLoading(exportBtn, false), 600);
      const params = new URLSearchParams();
      const status = el("filter-status")?.value.trim();
      const search = el("filter-search")?.value.trim();
      const minFit = el("filter-min-fit")?.value.trim();
      const ats = el("filter-ats")?.value.trim();
      const login = el("filter-login")?.value.trim();

      if (status) params.set("status", status);
      if (search) params.set("search", search);
      if (minFit) params.set("min_fit", minFit);
      if (ats) params.set("ats_type", ats);
      if (login) params.set("requires_login", login);

      const qs = params.toString();
      const url = qs ? `/api/jobs/export.csv?${qs}` : "/api/jobs/export.csv";
      const link = document.createElement("a");
      link.href = url;
      link.download = "jobs_export.csv";
      link.style.display = "none";
      document.body.appendChild(link);
      link.click();
      link.remove();
    });
  }

  function init() {
    window.addEventListener("pause-resume:job-detail", (ev) => {
      if (ev && ev.detail && ev.detail.job) {
        renderSplitFitAndNotes(ev.detail.job);
      }
    });

    window.addEventListener("pause-resume:jobs-rendered", (ev) => {
      const jobs = ev && ev.detail ? ev.detail.jobs : pr().getJobs?.();
      syncSelectionWithRenderedJobs(jobs);
    });

    bindRecalcDeterministic();
    bindRecalcLlm();
    bindJobNotes();
    bindBulkSelectionAndActions();
    bindExportCsv();

    const currentDetail = pr().getSelectedJobDetail?.();
    if (currentDetail) {
      renderSplitFitAndNotes(currentDetail);
    }
    const currentJobs = pr().getJobs?.();
    if (Array.isArray(currentJobs) && currentJobs.length) {
      syncSelectionWithRenderedJobs(currentJobs);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
