(function () {
  "use strict";

  const common = window.PauseResumeCommon || {};
  const setButtonLoading = common.setButtonLoading || function () {};
  const withButtonSpinner = common.withButtonSpinner || async function (_btn, asyncFn) {
    if (typeof asyncFn === "function") return await asyncFn();
    return undefined;
  };

  window.PauseResume = window.PauseResume || {};
  window.PauseResume.setButtonLoading = setButtonLoading;
  window.PauseResume.withButtonSpinner = withButtonSpinner;
})();
