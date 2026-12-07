/** Retained reports are navigable, with report inputs and write actions locked. */
(function () {
  "use strict";
  if (!window.ReportData?.readOnly) return;
  document.body.classList.add("report-readonly");
  const monitorPreviewOnly = () => Boolean(window.__VALUX_AUTH_CONTEXT__?.user?.readOnly || window.WorkflowAccess?.isReadOnly?.());
  const navigation = new Set(["previous", "next"]);
  const previewControls = new Set(["preview-report", "review-report", "close-preview", "close-review"]);
  const hiddenForMonitor = "#generate-docx, #generate-xlsx, #generate-from-review, #download-offline, #download-offline-from-review, #discard-draft, #estimation-template-download, .offline-artifact-download, .report-file-download, [data-offline-upload]";
  const readOnlyAction = (control) => navigation.has(control.id)
    || (monitorPreviewOnly() && previewControls.has(control.id))
    || control.matches('button[type="button"][data-action="toggle-calculation-info"]');
  function protect() {
    const form = document.querySelector("main form");
    if (!form) return;
    const previewActive = monitorPreviewOnly();
    form.querySelectorAll("input, textarea, select, button").forEach((control) => {
      if (readOnlyAction(control)) {
        if (previewActive && previewControls.has(control.id) && control.disabled) control.disabled = false;
        return;
      }
      if (control.matches('textarea, input:not([type="checkbox"]):not([type="radio"]):not([type="file"])')) {
        if (!control.readOnly) control.readOnly = true;
      } else if (!control.disabled) control.disabled = true;
    });
    form.querySelectorAll(".offline-template-download, [data-template-download]").forEach((link) => { link.hidden = true; });
    if (previewActive) {
      document.querySelectorAll(hiddenForMonitor).forEach((node) => { node.hidden = true; });
    }
    const status = document.getElementById("status");
    if (status && status.textContent !== "Read-only" && !(previewActive && /preview/i.test(status.textContent))) {
      status.textContent = "Read-only";
    }
    status?.classList.remove("is-saving");
  }
  document.addEventListener("click", (event) => {
    const button = event.target.closest("main form button");
    if (button && !readOnlyAction(button)) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);
  for (const type of ["input", "change", "dblclick", "submit"]) document.addEventListener(type, (event) => {
    if (event.target.closest("main form")) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);
  new MutationObserver(protect).observe(document.querySelector("main"), {childList: true, subtree: true, attributes: true, attributeFilter: ["disabled", "readonly"]});
  protect();
})();
