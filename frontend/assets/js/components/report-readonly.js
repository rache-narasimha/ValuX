/** Retained reports are navigable, with report inputs and write actions locked. */
(function () {
  "use strict";
  if (!window.ReportData?.readOnly) return;
  document.body.classList.add("report-readonly");
  const monitorPreviewOnly = () => Boolean(window.__VALUX_AUTH_CONTEXT__?.user?.readOnly || window.WorkflowAccess?.isReadOnly?.());
  const task = window.TaskStore?.get(ReportData.taskCode);
  const retained = ["Completed", "Closed"].includes(task?.status);
  const navigation = new Set(["previous", "next"]);
  const previewControls = new Set(["preview-report", "review-report", "close-preview", "close-review"]);
  const hiddenForMonitor = "#download-offline, #download-offline-from-review, #discard-draft, #estimation-template-download, .offline-artifact-download, .report-file-download, [data-offline-upload]";
  const readOnlyAction = (control) => navigation.has(control.id)
    || (!retained && monitorPreviewOnly() && previewControls.has(control.id))
    || control.matches('button[type="button"]:is([data-action="toggle-calculation-info"], [data-action="toggle-renovation-dimensions"])');
  if (retained) {
    const artifact = task.status === "Closed"
      ? task.finalDocx || task.finalXlsx || task.finalInstitutionArtifact
      : task.latestDocx || task.latestXlsx || task.latestInstitutionArtifact;
    if (artifact) {
      const preview = document.createElement("button");
      preview.type = "button";
      preview.id = "preview-issued-report";
      preview.className = "preview-button";
      preview.textContent = "Preview issued report";
      preview.addEventListener("click", () => {
        window.open(`/api/tasks/${encodeURIComponent(ReportData.taskCode)}/retained-preview`, "_blank", "noopener");
      });
      document.querySelector("main form")?.before(preview);
    }
  }
  function protect() {
    const form = document.querySelector("main form");
    if (!form) return;
    const previewActive = !retained && monitorPreviewOnly();
    form.querySelectorAll("input, textarea, select, button").forEach((control) => {
      if (readOnlyAction(control)) {
        if (previewActive && previewControls.has(control.id) && control.disabled) control.disabled = false;
        return;
      }
      if (retained && previewControls.has(control.id)) control.toggleAttribute("hidden", true);
      if (control.matches('textarea, input:not([type="checkbox"]):not([type="radio"]):not([type="file"])')) {
        if (!control.readOnly) control.readOnly = true;
      } else if (!control.disabled) control.disabled = true;
    });
    form.querySelectorAll(".offline-template-download, [data-template-download]").forEach((link) => link.toggleAttribute("hidden", true));
    if (monitorPreviewOnly()) {
      document.querySelectorAll(hiddenForMonitor).forEach((node) => node.toggleAttribute("hidden", true));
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
