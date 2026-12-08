/** Shared Generate split-dropdown (Download DOCX/Excel, Download PDF, Complete & Send Email). */
(function (global) {
  "use strict";

  let activeMenuCloser = null;
  let noteDialog = null;
  let resultDialog = null;

  function closeActiveMenu() {
    if (typeof activeMenuCloser === "function") activeMenuCloser();
  }

  document.addEventListener("click", (event) => {
    if (activeMenuCloser && !event.target.closest("[data-generate-split]")) {
      closeActiveMenu();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeActiveMenu();
  });

  function ensureNoteDialog() {
    if (noteDialog) return noteDialog;
    const modal = document.createElement("div");
    modal.className = "workflow-modal";
    modal.id = "generate-email-note-modal";
    modal.hidden = true;
    modal.innerHTML = `
      <section class="workflow-dialog" role="dialog" aria-modal="true" aria-labelledby="generate-email-note-title">
        <div class="dialog-heading">
          <div>
            <h2 id="generate-email-note-title">Complete &amp; email report</h2>
            <p id="generate-email-note-subtitle"></p>
          </div>
          <button type="button" class="modal-x" data-close-generate-note aria-label="Close">×</button>
        </div>
        <form id="generate-email-note-form" class="stack-form">
          <div class="field">
            <label for="generate-email-work-note">Completion work note</label>
            <textarea id="generate-email-work-note" placeholder="Enter completion details or review summary"></textarea>
          </div>
          <p id="generate-email-note-error" class="form-error" role="alert" hidden></p>
          <div class="dialog-actions">
            <button type="button" class="secondary" data-close-generate-note>Cancel</button>
            <button type="submit" class="primary" id="generate-email-note-confirm">Generate, Mark Completed &amp; Send Email</button>
          </div>
        </form>
      </section>
    `;
    document.body.append(modal);
    noteDialog = modal;
    return modal;
  }

  function canCompleteTask(task) {
    if (!global.ReportData?.taskCode || global.ReportData?.readOnly || !task) return false;
    return task.status === "In Progress" && Boolean(global.WorkflowAccess?.can?.("changeWorkflow", task));
  }

  function promptWorkNote(formatLabel, taskCode) {
    const modal = ensureNoteDialog();
    const subtitle = modal.querySelector("#generate-email-note-subtitle");
    const textarea = modal.querySelector("#generate-email-work-note");
    const errorEl = modal.querySelector("#generate-email-note-error");
    const confirmBtn = modal.querySelector("#generate-email-note-confirm");
    const form = modal.querySelector("#generate-email-note-form");

    subtitle.textContent = `Generate the ${formatLabel} report, mark ${taskCode || "this task"} Completed, and email the ${formatLabel} copy to the CEO (CC: active team). No local file download will start.`;
    const existingNote = document.getElementById("report-work-note")?.value || "";
    textarea.value = existingNote.trim();
    errorEl.hidden = true;
    confirmBtn.textContent = `Generate ${formatLabel}, Complete & Send Email`;
    modal.hidden = false;
    document.body.classList.add("modal-open");
    window.setTimeout(() => textarea.focus(), 60);

    return new Promise((resolve) => {
      function onCancel() { cleanup(null); }
      function onBackdrop(event) { if (event.target === modal) cleanup(null); }
      function onKeydown(event) { if (event.key === "Escape") onCancel(); }
      function onSubmit(event) {
        event.preventDefault();
        const note = textarea.value.trim();
        if (!note) {
          errorEl.textContent = "Enter a completion work note before marking the task Completed.";
          errorEl.hidden = false;
          textarea.focus();
          return;
        }
        const sharedBox = document.getElementById("report-work-note");
        if (sharedBox) sharedBox.value = note;
        cleanup(note);
      }
      function cleanup(result) {
        modal.hidden = true;
        document.body.classList.remove("modal-open");
        form.removeEventListener("submit", onSubmit);
        document.removeEventListener("keydown", onKeydown);
        modal.querySelectorAll("[data-close-generate-note]").forEach((btn) => btn.removeEventListener("click", onCancel));
        modal.removeEventListener("click", onBackdrop);
        resolve(result);
      }
      form.addEventListener("submit", onSubmit);
      document.addEventListener("keydown", onKeydown);
      modal.querySelectorAll("[data-close-generate-note]").forEach((btn) => btn.addEventListener("click", onCancel));
      modal.addEventListener("click", onBackdrop);
    });
  }

  function ensureResultDialog() {
    if (resultDialog) return resultDialog;
    const modal = document.createElement("div");
    modal.className = "workflow-modal";
    modal.id = "generate-email-result-modal";
    modal.hidden = true;
    modal.innerHTML = `
      <section class="workflow-dialog" role="dialog" aria-modal="true" aria-labelledby="generate-email-result-title">
        <div class="dialog-heading">
          <div>
            <h2 id="generate-email-result-title"></h2>
            <p id="generate-email-result-body"></p>
          </div>
          <button type="button" class="modal-x" data-close-generate-result aria-label="Close">×</button>
        </div>
        <p id="generate-email-result-note" class="hint"></p>
        <div class="dialog-actions">
          <button type="button" class="primary" id="generate-email-result-done">Back to dashboard</button>
        </div>
      </section>
    `;
    document.body.append(modal);
    resultDialog = modal;
    return modal;
  }

  function showCompletionNotice(result, formatLabel) {
    const modal = ensureResultDialog();
    const title = modal.querySelector("#generate-email-result-title");
    const body = modal.querySelector("#generate-email-result-body");
    const note = modal.querySelector("#generate-email-result-note");
    const doneBtn = modal.querySelector("#generate-email-result-done");

    if (result?.emailSent) {
      title.textContent = `${formatLabel} generated, task marked Completed & email sent`;
      const toText = (result.recipients || []).join(", ");
      const ccText = (result.cc || []).length ? ` (CC: ${(result.cc || []).join(", ")})` : "";
      body.textContent = `${result.filename || formatLabel} has been saved, the task is Completed, and the email was sent to ${toText}${ccText}.`;
      note.textContent = result.attachmentOmitted
        ? "Note: The generated file exceeded the 4.5 MB email attachment limit, so a ValuX download link was sent instead."
        : result.attachmentCompressed
          ? "Images in the email copy were optimized so the attachment remained within the 4.5 MB limit."
          : "";
    } else {
      title.textContent = `${formatLabel} generated & task marked Completed`;
      body.textContent = result?.emailWarning || "Document generated and task marked Completed, but the email failed to send — please download from task details and forward manually.";
      note.textContent = "";
    }
    note.hidden = !note.textContent;
    modal.hidden = false;
    document.body.classList.add("modal-open");

    return new Promise((resolve) => {
      function finish() {
        modal.hidden = true;
        document.body.classList.remove("modal-open");
        doneBtn.removeEventListener("click", finish);
        modal.querySelectorAll("[data-close-generate-result]").forEach((btn) => btn.removeEventListener("click", finish));
        resolve();
      }
      doneBtn.addEventListener("click", finish);
      modal.querySelectorAll("[data-close-generate-result]").forEach((btn) => btn.addEventListener("click", finish));
    });
  }

  function attach(anchorButton, options) {
    if (!anchorButton || anchorButton.dataset.generateMenuAttached === "true") return null;
    anchorButton.dataset.generateMenuAttached = "true";

    const originalFormat = options.originalFormat || "docx";
    const originalLabel = options.originalLabel || (originalFormat === "xlsx" ? "Download Excel (.xlsx)" : "Download DOCX");
    const pdfLabel = options.pdfLabel || "Download PDF";
    const emailOriginalLabel = options.emailOriginalLabel || (originalFormat === "xlsx" ? "Generate Excel & Send Email" : "Generate DOCX & Send Email");
    const emailPdfLabel = options.emailPdfLabel || "Generate PDF & Send Email";
    const direction = options.direction === "down" ? "down" : "up";

    const wrapper = document.createElement("div");
    wrapper.className = "generate-split";
    wrapper.dataset.generateSplit = "true";
    anchorButton.replaceWith(wrapper);

    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "primary generate-split-toggle";
    toggle.setAttribute("aria-haspopup", "menu");
    toggle.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-label", "More generate and email options");
    toggle.innerHTML = "▾";

    const menu = document.createElement("div");
    menu.className = "generate-menu";
    menu.setAttribute("role", "menu");
    menu.dataset.direction = direction;
    menu.hidden = true;

    const itemDownloadOriginal = document.createElement("button");
    itemDownloadOriginal.type = "button";
    itemDownloadOriginal.className = "generate-menu-item";
    itemDownloadOriginal.setAttribute("role", "menuitem");
    itemDownloadOriginal.innerHTML = `<span>${originalLabel}</span><small>Save report and download to this device</small>`;

    const itemDownloadPdf = document.createElement("button");
    itemDownloadPdf.type = "button";
    itemDownloadPdf.className = "generate-menu-item";
    itemDownloadPdf.setAttribute("role", "menuitem");
    itemDownloadPdf.innerHTML = `<span>${pdfLabel}</span><small>Download PDF copy to this device</small>`;

    const divider = document.createElement("hr");
    divider.className = "generate-menu-divider";

    const itemEmailOriginal = document.createElement("button");
    itemEmailOriginal.type = "button";
    itemEmailOriginal.className = "generate-menu-item";
    itemEmailOriginal.setAttribute("role", "menuitem");
    itemEmailOriginal.innerHTML = `<span>${emailOriginalLabel}</span><small>Prompt work note, mark Completed &amp; email ${originalFormat.toUpperCase()}</small>`;

    const itemEmailPdf = document.createElement("button");
    itemEmailPdf.type = "button";
    itemEmailPdf.className = "generate-menu-item";
    itemEmailPdf.setAttribute("role", "menuitem");
    itemEmailPdf.innerHTML = `<span>${emailPdfLabel}</span><small>Prompt work note, mark Completed &amp; email PDF</small>`;

    menu.append(itemDownloadOriginal, itemDownloadPdf, divider, itemEmailOriginal, itemEmailPdf);
    wrapper.append(anchorButton, toggle, menu);

    function syncVisibilityAndState() {
      wrapper.toggleAttribute("hidden", anchorButton.hidden);
      toggle.toggleAttribute("disabled", anchorButton.disabled);
      const emailAllowed = typeof options.canCompleteAndEmail === "function" ? Boolean(options.canCompleteAndEmail()) : false;
      divider.hidden = !emailAllowed;
      itemEmailOriginal.hidden = !emailAllowed;
      itemEmailPdf.hidden = !emailAllowed;
      if (toggle.disabled && !menu.hidden) closeMenu();
    }

    function closeMenu() {
      menu.hidden = true;
      toggle.setAttribute("aria-expanded", "false");
      if (activeMenuCloser === closeMenu) activeMenuCloser = null;
    }

    function openMenu() {
      syncVisibilityAndState();
      if (toggle.disabled) return;
      if (activeMenuCloser && activeMenuCloser !== closeMenu) activeMenuCloser();
      menu.hidden = false;
      toggle.setAttribute("aria-expanded", "true");
      activeMenuCloser = closeMenu;
    }

    async function triggerAction(format, completeAndEmail) {
      closeMenu();
      if (anchorButton.disabled) return;
      if (!completeAndEmail) {
        await options.onSelect({ format, completeAndEmail: false, workNote: "" });
        return;
      }
      if (typeof options.validateBeforePrompt === "function") {
        const ready = await options.validateBeforePrompt();
        if (!ready) return;
      }
      const taskCode = typeof options.taskCode === "function" ? options.taskCode() : "";
      const formatLabel = format.toUpperCase();
      const workNote = await promptWorkNote(formatLabel, taskCode);
      if (!workNote) return;
      const result = await options.onSelect({ format, completeAndEmail: true, workNote });
      if (result && result.completed) {
        await showCompletionNotice(result, formatLabel);
        global.location.replace("/");
      }
    }

    const observer = new MutationObserver(syncVisibilityAndState);
    observer.observe(anchorButton, { attributes: true, attributeFilter: ["disabled", "hidden"] });
    syncVisibilityAndState();

    toggle.addEventListener("click", () => {
      if (menu.hidden) openMenu();
      else closeMenu();
    });
    anchorButton.addEventListener("click", (event) => {
      if (options.interceptPrimary !== false) {
        event.preventDefault();
        triggerAction(originalFormat, false);
      }
    });
    itemDownloadOriginal.addEventListener("click", () => triggerAction(originalFormat, false));
    itemDownloadPdf.addEventListener("click", () => triggerAction("pdf", false));
    itemEmailOriginal.addEventListener("click", () => triggerAction(originalFormat, true));
    itemEmailPdf.addEventListener("click", () => triggerAction("pdf", true));

    return { sync: syncVisibilityAndState, close: closeMenu };
  }

  global.ValuxGenerateMenu = { attach, canCompleteTask };
})(window);
