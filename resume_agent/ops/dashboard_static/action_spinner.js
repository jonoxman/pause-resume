(function () {
  "use strict";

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

  window.PauseResume = window.PauseResume || {};
  window.PauseResume.setButtonLoading = setButtonLoading;
  window.PauseResume.withButtonSpinner = withButtonSpinner;
})();
