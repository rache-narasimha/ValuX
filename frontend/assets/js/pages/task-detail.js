/** Assignment workspace controller: workflow actions, payment, activity, and final-report access. */
(function () {
  "use strict";

  const taskId = new URLSearchParams(window.location.search).get("id");
  let task = TaskStore.get(taskId);
  let assigneePicker = null;
  let approvalRows = [];

  const element = (id) => document.getElementById(id);
  const content = element("task-content");
  const notFound = element("task-not-found");
  const workNote = element("work-note");
  const actionError = element("action-error");
  const assignmentModal = element("assignment-modal");
  const holdModal = element("hold-modal");
  const cancelModal = element("cancel-modal");
  const reopenModal = element("reopen-modal");
  const reopenRequestModal = element("reopen-request-modal");
  const paymentSetupModal = element("payment-setup-modal");
  const transferAckModal = element("transfer-ack-modal");

  // Initial task lookup and common dialog/error helpers.
  function showMissingTask(title, message) {
    const storage = TaskStore.storageStatus();
    notFound.querySelector("strong").textContent = title || (storage.ok ? "Task not found" : "Saved task data needs attention");
    notFound.querySelector("p").textContent = message || (storage.ok ? "The requested assignment is unavailable or you no longer have access to it." : storage.error);
    notFound.hidden = false;
  }

  if (!task) {
    showMissingTask();
    return;
  }
  content.hidden = false;

  TaskStore.HOLD_REASONS.forEach((reason) => element("hold-reason").add(new Option(reason === "Awaiting Review" ? "Awaiting CEO review" : reason, reason)));
  element("cancel-reason").add(new Option("Select reason", ""));
  TaskStore.CANCELLATION_REASONS.forEach((reason) => element("cancel-reason").add(new Option(reason, reason)));

  function openModal(modal) {
    modal.hidden = false;
    document.body.classList.add("modal-open");
  }

  function closeModal(modal) {
    modal.hidden = true;
    document.body.classList.remove("modal-open");
  }

  function showError(error) {
    actionError.textContent = error.message || String(error);
    actionError.hidden = false;
    element("activity-card").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function showModalError(id, error) {
    const output = element(id);
    output.textContent = error.message || String(error);
    output.hidden = false;
  }

  function clearActionNote() {
    workNote.value = "";
    actionError.hidden = true;
    element("action-feedback").hidden = true;
  }

  function paymentSummary() {
    return TaskStore.paymentSummary(task);
  }

  function requiresPaymentBeforeReport() {
    const report = TaskStore.REPORTS[task?.reportKey];
    return Boolean(
      task
      && !WorkflowAccess.isReadOnly()
      && ["In Progress", "On Hold"].includes(task.status)
      && report?.route
      && WorkflowAccess.can("openReport", task)
      && paymentSummary()?.basis === null
    );
  }

  function requiresTransferAckBeforeReport() {
    const report = TaskStore.REPORTS[task?.reportKey];
    const currentUser = WorkflowAccess.currentUser();
    return Boolean(
      task
      && !WorkflowAccess.isReadOnly()
      && ["In Progress", "On Hold"].includes(task.status)
      && report?.route
      && WorkflowAccess.can("openReport", task)
      && task.requiresTransferAck
      && currentUser?.databaseId
      && task.assigneeId === currentUser.databaseId
    );
  }

  function openTransferAckModal() {
    element("transfer-ack-note").value = "";
    element("transfer-ack-error").hidden = true;
    openModal(transferAckModal);
    element("transfer-ack-note").focus();
  }

  function refreshPaymentSetupPreview() {
    const summary = TaskStore.paymentSummary({
      ...task,
      payment: {
        ...task.payment,
        estimated: element("setup-estimated-fee").value,
        agreed: element("setup-agreed-fee").value,
        received: element("setup-received-fee").value,
        dueDate: element("setup-payment-due-date").value,
      },
    });
    element("setup-outstanding-fee").textContent = summary.outstanding === null ? "N/A" : WorkflowUI.currency(summary.outstanding);
    element("setup-payment-status").textContent = TaskStore.paymentStatusLabel(summary);
    element("setup-payment-status").className = `payment-badge ${WorkflowUI.paymentClass(summary.overdue ? "Overdue" : summary.status)}`;
  }

  function openPaymentSetupModal() {
    element("setup-estimated-fee").value = task.payment.estimated ?? "";
    element("setup-agreed-fee").value = task.payment.agreed ?? "";
    element("setup-received-fee").value = task.payment.received ?? "";
    element("setup-payment-due-date").value = task.payment.dueDate || "";
    element("payment-setup-error").hidden = true;
    refreshPaymentSetupPreview();
    openModal(paymentSetupModal);
    element("setup-estimated-fee").focus();
  }

  function assignmentAccess() {
    const action = task.status === "Unassigned" ? "assignUnassigned" : "transferTask";
    return WorkflowAccess.can(action, task);
  }

  function openAssignmentModal() {
    if (!assignmentAccess()) return;
    const user = WorkflowAccess.currentUser();
    const assigning = task.status === "Unassigned";
    const employees = EmployeePicker.employees();
    const allowed = user.role === "father" || (user.databaseId && task.assigneeId === user.databaseId)
      ? employees : employees.filter(employee => employee.id === user.userId);
    assigneePicker = EmployeePicker.mount(element("task-assignee-picker"), {
      value: assigning ? "" : task.assigneeId,
      required: true,
      allowed,
      label: assigning ? "Assign to" : "Transfer to",
    });
    element("assignment-modal-title").textContent = assigning ? "Assign task" : "Transfer task";
    element("assignment-modal-help").textContent = assigning
      ? (user.role === "father" ? "A work note is optional when routing to an employee." : "Assignment starts the task In Progress. Add an acknowledgement.")
      : "Select the new employee and explain the transfer in the required work note.";
    element("assignment-submit").textContent = assigning ? "Assign task" : "Transfer task";
    const note = element("assignment-work-note");
    note.value = "";
    note.required = !assigning || user.role !== "father";
    assigneePicker.input.addEventListener("change", () => {
      try {
        const selected = employees.find(employee => employee.id === assigneePicker.id());
        note.required = !(assigning && user.role === "father" && selected?.role === "employee");
      } catch (_error) {
        note.required = false;
      }
    });
    element("assignment-error").hidden = true;
    openModal(assignmentModal);
  }

  // State-dependent controls for workflow, report access, payments, and closure.
  function configureWorkflow() {
    const canChange = WorkflowAccess.can("changeWorkflow", task);
    element("hold-task-button").hidden = !canChange || task.status !== "In Progress";
    element("resume-task-button").hidden = !canChange || task.status !== "On Hold";
    const reopen = element("reopen-task-button");
    const canDirectReopen = WorkflowAccess.can("reopenTask", task);
    const canRequestReopen = WorkflowAccess.can("requestReopen", task);
    const awaitingDecision = approvalRows.some((request) => request.kind === "reopen" && request.status === "pending");
    const fatherTerminalView = WorkflowAccess.currentRole() === "father" && !WorkflowAccess.isReadOnly() && ["Completed", "Closed"].includes(task.status);
    const employeeCompletedView = WorkflowAccess.currentRole() === "employee" && !WorkflowAccess.isReadOnly() && (canDirectReopen || canRequestReopen);
    reopen.hidden = !(fatherTerminalView || employeeCompletedView) || (fatherTerminalView && awaitingDecision);
    reopen.disabled = awaitingDecision || (fatherTerminalView ? !canDirectReopen : !(canDirectReopen || canRequestReopen));
    reopen.textContent = awaitingDecision && employeeCompletedView ? "Awaiting CEO decision" : "Reopen task";
    reopen.title = reopen.disabled
      ? `The ${TaskStore.REOPEN_WINDOW_DAYS}-day reopening window has expired.`
      : canRequestReopen
        ? `The ${TaskStore.EMPLOYEE_REOPEN_WORKING_DAYS}-working-day reopen window has ended. Click to request CEO (K. Sivaprasad) to reopen.`
        : "";
  }

  function configureReportLink() {
    const report = TaskStore.REPORTS[task.reportKey];
    const openReport = element("open-report");
    const canOpen = report.route && WorkflowAccess.can("openReport", task);
    openReport.href = canOpen ? `${report.route}?task=${encodeURIComponent(task.id)}` : "#";
    if (!report.route) openReport.textContent = "Report form pending";
    else if (task.status === "Unassigned") openReport.textContent = "Assign before opening report";
    else if (["Completed", "Closed"].includes(task.status)) openReport.textContent = "View report";
    else if (task.status === "Cancelled") openReport.textContent = "Report editing unavailable";
    else openReport.textContent = canOpen ? "Open report" : "Assigned employee only";
    openReport.classList.toggle("disabled-link", !canOpen);
    openReport.setAttribute("aria-disabled", String(!canOpen));
  }

  function configurePayment() {
    const paymentVisible = WorkflowAccess.can("viewPayment", task);
    const canUpdate = WorkflowAccess.can("updatePayment", task);
    const closed = task.status === "Closed";
    element("payment-unavailable").hidden = paymentVisible;
    element("payment-help").hidden = !paymentVisible;
    element("payment-form").hidden = !paymentVisible;
    element("payment-card").classList.toggle("is-disabled", paymentVisible && !canUpdate);
    ["estimated-fee", "agreed-fee", "received-fee", "payment-due-date", "save-payment"].forEach((id) => {
      element(id).disabled = !canUpdate;
    });
    const notice = element("payment-readonly-reason");
    notice.hidden = !paymentVisible || !closed;
    notice.textContent = paymentVisible && closed ? "Payment is locked because this request is closed. Reopen the task within the allowed window to edit it." : "";

    const summary = paymentVisible ? paymentSummary() : null;
    element("estimated-fee").value = paymentVisible ? task.payment?.estimated ?? "" : "";
    element("agreed-fee").value = paymentVisible ? task.payment?.agreed ?? "" : "";
    element("received-fee").value = paymentVisible ? task.payment?.received ?? "" : "";
    element("payment-due-date").value = paymentVisible ? task.payment?.dueDate || "" : "";
    element("outstanding-fee").textContent = summary ? summary.outstanding === null ? "N/A" : WorkflowUI.currency(summary.outstanding) : "";
    element("payment-status").textContent = summary ? TaskStore.paymentStatusLabel(summary) : "";
    element("payment-status").className = summary ? `payment-badge ${WorkflowUI.paymentClass(summary.overdue ? "Overdue" : summary.status)}` : "";
    element("payment-warning").hidden = !summary?.outsideStandard;
    element("payment-warning").textContent = summary?.outsideStandard ? "This payment due date is beyond the standard seven-day period after completion." : "";
    if (!summary) {
      if (!paymentSetupModal.hidden) closeModal(paymentSetupModal);
      return;
    }

    const closeButton = element("detail-close-request");
    const hideClose = closed || WorkflowAccess.isReadOnly();
    closeButton.hidden = hideClose;
    closeButton.disabled = !WorkflowAccess.can("closeTask", task) || summary.status !== "Fully Received" || summary.outstanding !== 0;
    const reason = task.status !== "Completed"
      ? "Complete the report task to enable closing."
      : summary.outstanding === null
        ? "Enter the agreed or estimated fee before closing."
        : summary.outstanding !== 0
          ? "Settle the outstanding payment before closing."
          : "Payment is settled; the request can be closed.";
    element("detail-close-reason").textContent = reason;
    element("detail-close-wrapper").hidden = hideClose;
    element("detail-close-wrapper").title = reason;
  }

  function configureFinalReport() {
    const card = element("final-report-card");
    const terminal = ["Completed", "Closed"].includes(task.status);
    const closed = task.status === "Closed";
    card.hidden = !terminal;
    if (!terminal) return;
    const download = element("download-final-docx");
    const artifact = closed ? TaskStore.finalArtifact(task) : TaskStore.latestArtifact(task);
    const bankUpload = TaskStore.requiresInstitutionOfflineArtifact(task);
    const artifactLabel = task.reportGroup === "estimation" ? "estimation report"
      : bankUpload && task.institutionCode === "KVB" ? "Excel report"
      : bankUpload && task.institutionCode === "KB" ? "Valocity report"
      : artifact?.artifactType?.endsWith("_pdf") ? "PDF report" : "DOCX";
    if (artifact?.url) {
      if (WorkflowAccess.isReadOnly()) {
        download.hidden = true;
        download.removeAttribute("href");
        element("final-report-message").textContent = closed
          ? `Final ${artifactLabel} recorded ${WorkflowUI.date(artifact.generatedAt)} and retained at closure (downloads disabled in Monitor mode).`
          : `Completed ${artifactLabel} recorded ${WorkflowUI.date(artifact.generatedAt)} (downloads disabled in Monitor mode).`;
      } else {
        download.hidden = false;
        download.title = `Download final ${artifactLabel}`;
        download.setAttribute("aria-label", `Download final ${artifactLabel}`);
        download.href = artifact.url;
        download.setAttribute("download", artifact.filename || (task.reportGroup === "estimation" ? "final-estimation-report" : task.institutionCode === "KVB" ? "final-estimation.xlsx" : task.institutionCode === "KB" ? "final-valocity-report" : "final-report.docx"));
        element("final-report-message").textContent = closed
          ? `Final ${artifactLabel} recorded ${WorkflowUI.date(artifact.generatedAt)} and retained at closure.`
          : `Completed ${artifactLabel} recorded ${WorkflowUI.date(artifact.generatedAt)}.`;
        if (artifact.url.startsWith("/downloads/")) verifyFinalReport(artifact);
      }
    } else {
      download.hidden = true;
      element("final-report-message").textContent = closed
        ? `The final ${artifactLabel} is unavailable because no downloadable file reference was captured before this request was closed.`
        : `No completed ${artifactLabel} is currently available for download.`;
    }
    const deadline = TaskStore.reopenDeadline(task);
    const user = WorkflowAccess.currentUser();
    const ownsTask = Boolean(task.assignee && task.assignee === user.name);
    element("reopen-deadline").textContent = WorkflowAccess.isReadOnly()
      ? ""
      : WorkflowAccess.currentRole() === "father"
      ? task.status === "Completed"
        ? "Reopening is available while the task is Completed."
        : !deadline
          ? "The closure date is unavailable."
          : TaskStore.canReopen(task)
            ? `Reopening is available through ${WorkflowUI.date(deadline)}.`
            : `The reopening window ended on ${WorkflowUI.date(deadline)}.`
      : task.status === "Closed"
        ? "Only the CEO can reopen a closed task."
        : !ownsTask
          ? "Only the assigned employee within 3 working days or the CEO can reopen this completed task."
          : !deadline
            ? "The completion date is unavailable."
            : TaskStore.canReopen(task)
              ? `Self-reopen is available through ${WorkflowUI.date(deadline)} (${TaskStore.EMPLOYEE_REOPEN_WORKING_DAYS} working days, Mon–Sat).`
              : `Your ${TaskStore.EMPLOYEE_REOPEN_WORKING_DAYS}-working-day reopen window ended on ${WorkflowUI.date(deadline)}. Request CEO (K. Sivaprasad) to reopen.`;
  }

  function renderRevaluationLinks() {
    const card = element("revaluation-links");
    const list = element("revaluation-links-list");
    const title = element("revaluation-links-title");
    card.hidden = !["valuation", "revaluation"].includes(task.reportGroup);
    if (task.reportGroup === "revaluation" && task.linkedValuationId) {
      title.textContent = "Original valuation";
      ValuxUI.paintRevaluations(list, task);
    } else if (task.reportGroup === "valuation") {
      title.textContent = `Re-Valuations (${(task.revaluations || []).length})`;
      ValuxUI.paintRevaluations(list, task);
    }
  }

  async function loadApprovals(append = false) {
    const user = WorkflowAccess.currentUser();
    if (user.readOnly) return;
    const card = element("assignment-approvals");
    const error = element("assignment-approval-error");
    const more = element("assignment-approval-more");
    const selection = /^#approval-([0-9a-f-]{36})$/.exec(location.hash)?.[1];
    try {
      error.hidden = true;
      const payload = await BusinessApi.get("/api/approvals", {
        task: taskId, offset: append ? approvalRows.length : 0, selected: selection,
      });
      approvalRows = append ? [...approvalRows, ...payload.items.filter((item) => !approvalRows.some((old) => old.id === item.id))] : payload.items;
      card.hidden = !approvalRows.length;
      more.hidden = !payload.hasMore;
      const list = element("assignment-approval-list");
      list.replaceChildren();
      for (const request of approvalRows) {
        const item = document.createElement("section");
        item.id = `approval-${request.id}`;
        item.className = "assignment-approval";
        item.tabIndex = -1;
        const title = document.createElement("h3");
        const state = request.status[0].toUpperCase() + request.status.slice(1);
        title.textContent = `${request.label} · ${state}`;
        const reason = document.createElement("p");
        reason.textContent = `${request.requester} · ${request.reason}`;
        item.append(title, reason);
        if (request.assignment) {
          const scope = document.createElement("p");
          const { institutionCode, branch, customerName, propertyBrief } = request.assignment;
          scope.textContent = [institutionCode, branch, customerName, propertyBrief, request.assignment.assignedDate].filter(Boolean).join(" · ");
          item.append(scope);
        }
        if (request.comment) {
          const comment = document.createElement("p");
          comment.textContent = `CEO comment: ${request.comment}`;
          item.append(comment);
        }
        if (user.role === "father" && request.status === "pending") {
          const form = document.createElement("form");
          form.className = "stack-form";
          const label = document.createElement("label");
          label.textContent = "Decision comment";
          const comment = document.createElement("textarea");
          comment.required = true;
          label.append(comment);
          const actions = document.createElement("div");
          actions.className = "dialog-actions";
          for (const [decision, text] of [["rejected", "Reject"], ["approved", "Approve"]]) {
            const button = document.createElement("button");
            button.type = "submit";
            button.value = decision;
            button.className = decision === "approved" ? "primary" : "secondary";
            button.textContent = text;
            actions.append(button);
          }
          form.append(label, actions);
          item.append(form);
          form.addEventListener("submit", async (event) => {
            event.preventDefault();
            for (const button of actions.children) button.disabled = true;
            try {
              await TaskStore.decideApproval(taskId, request.id, event.submitter.value, comment.value);
              render();
              await loadApprovals();
              window.dispatchEvent(new Event("sln:approvals-changed"));
            } catch (exception) {
              error.textContent = exception.message;
              error.hidden = false;
            } finally {
              for (const button of actions.children) button.disabled = false;
            }
          });
        }
        if (user.role === "employee" && request.status === "approved" && !request.used && request.kind !== "reopen") {
          const link = document.createElement("a");
          link.className = "quiet-link";
          const query = new URLSearchParams({ approval: request.id, source: request.taskId });
          link.href = `/tasks/new?${query}`;
          link.textContent = "Continue approved assignment";
          item.append(link);
        }
        list.append(item);
      }
      if (selection) element(`approval-${selection}`)?.focus();
      configureWorkflow();
    } catch (exception) {
      card.hidden = false;
      error.textContent = exception.message;
      error.hidden = false;
    }
  }

  async function verifyFinalReport(artifact) {
    try {
      const response = await fetch(artifact.url, { method: "HEAD", cache: "no-store" });
      if (!response.ok) throw new Error("File not found");
    } catch (_error) {
      const current = TaskStore.get(taskId);
      const currentArtifact = current?.status === "Closed" ? TaskStore.finalArtifact(current) : TaskStore.latestArtifact(current);
      if (!current || !["Completed", "Closed"].includes(current.status) || currentArtifact?.url !== artifact.url) return;
      element("download-final-docx").hidden = true;
      element("final-report-message").textContent = "The final report reference is recorded, but the file is no longer available on this installation.";
    }
  }

  // Assignment detail rendering and page-level event handlers.
  function renderBadges() {
    ValuxUI.paintTaskBadges(element("task-badges"), task, assignmentAccess(), openAssignmentModal);
  }

  function render() {
    task = TaskStore.get(taskId);
    if (!task) {
      content.hidden = true;
      showMissingTask();
      return;
    }
    document.title = `${task.id} · SLN Property Reports`;
    element("task-id").textContent = task.id;
    element("task-name").textContent = task.reportName;
    element("task-subtitle").textContent = `${task.institutionName}, ${task.branch}`;
    renderBadges();
    const assignmentDetails = [
      ["Applicant / customer", task.customerName], ["Property", task.propertyBrief],
      ["Institution", `${task.institutionName} (${task.institutionType})`], ["Branch", task.branch],
      ["Report type", task.reportLabel], ["Assigned date", WorkflowUI.date(task.assignedDate)],
      ["Due date", WorkflowUI.date(task.dueDate)], ["On-hold reason", task.holdReason || "—"],
    ];
    if (task.linkedEstimationId) assignmentDetails.splice(5, 0, ["Linked estimation", task.linkedEstimationId]);
    if (task.referenceEstimationId) assignmentDetails.splice(5, 0, ["Reference estimate", task.referenceEstimationId]);
    if (task.loanReferenceId) assignmentDetails.splice(5, 0, ["Existing loan valuation", task.loanReferenceId]);
    if (task.linkedEstimationId && task.ownPreparationSource) {
      const preparationLabel = { online: "Online", template: "Offline template", retrospective: "Retrospective" }[task.ownPreparationSource];
      if (preparationLabel) assignmentDetails.splice(6, 0, ["Report preparation", preparationLabel]);
    }
    ValuxUI.paintPairs(element("assignment-details"), assignmentDetails);

    renderRevaluationLinks();
    configureReportLink();
    configureWorkflow();
    element("cancel-task-button").hidden = !WorkflowAccess.can("cancelTask", task);
    ValuxUI.paintActivity(element("activity-list"), task.activity);
    element("reopen-title").textContent = `Reopen ${task.status.toLowerCase()} task`;
    element("reopen-artifact-message").textContent = `The task returns to In Progress and requires a newly generated or attached ${TaskStore.requiredArtifactLabel(task)} before completion.`;
    if (task.reportGroup === "estimation" && task.linkedReports?.length) {
      element("reopen-artifact-message").textContent += " Linked reports will also require correction: " + task.linkedReports.map((item) => `${item.id} (${item.status})`).join(", ") + ". Closed and older linked reports are included; recorded payments are retained.";
    }
    configurePayment();
    configureFinalReport();
    element("note-form").hidden = !WorkflowAccess.can("addNote", task);
  }

  element("open-report").addEventListener("click", (event) => {
    if (event.currentTarget.getAttribute("aria-disabled") === "true") {
      event.preventDefault();
      return;
    }
    if (requiresPaymentBeforeReport()) {
      event.preventDefault();
      openPaymentSetupModal();
      return;
    }
    if (requiresTransferAckBeforeReport()) {
      event.preventDefault();
      openTransferAckModal();
    }
  });

  document.querySelectorAll("[data-close-payment-setup]").forEach((button) => button.addEventListener("click", () => closeModal(paymentSetupModal)));
  document.querySelectorAll("[data-close-transfer-ack]").forEach((button) => button.addEventListener("click", () => closeModal(transferAckModal)));
  paymentSetupModal.addEventListener("click", (event) => {
    if (event.target === paymentSetupModal) closeModal(paymentSetupModal);
  });
  transferAckModal.addEventListener("click", (event) => {
    if (event.target === transferAckModal) closeModal(transferAckModal);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!paymentSetupModal.hidden) closeModal(paymentSetupModal);
    if (!transferAckModal.hidden) closeModal(transferAckModal);
    if (!reopenRequestModal.hidden) closeModal(reopenRequestModal);
  });
  ["setup-estimated-fee", "setup-agreed-fee", "setup-received-fee", "setup-payment-due-date"].forEach((id) => {
    element(id).addEventListener("input", refreshPaymentSetupPreview);
  });
  element("payment-setup-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const submitButton = element("payment-setup-submit");
    const estimated = element("setup-estimated-fee").value;
    const agreed = element("setup-agreed-fee").value;
    const received = element("setup-received-fee").value;
    const dueDate = element("setup-payment-due-date").value;
    if (!String(estimated).trim() && !String(agreed).trim()) {
      showModalError("payment-setup-error", "Enter at least an estimated fee or an agreed fee before opening the report.");
      element("setup-estimated-fee").focus();
      return;
    }
    const preview = TaskStore.paymentSummary({ ...task, payment: { ...task.payment, estimated, agreed, received, dueDate } });
    if (preview.basis === null) {
      showModalError("payment-setup-error", "Enter a valid non-negative estimated or agreed fee before opening the report.");
      element("setup-estimated-fee").focus();
      return;
    }
    submitButton.disabled = true;
    element("payment-setup-error").hidden = true;
    try {
      await TaskStore.updatePayment(taskId, { estimated, agreed, received, dueDate });
      closeModal(paymentSetupModal);
      render();
      if (requiresTransferAckBeforeReport()) {
        openTransferAckModal();
        return;
      }
      window.location.assign(element("open-report").href);
    } catch (error) {
      showModalError("payment-setup-error", error);
    } finally {
      submitButton.disabled = false;
    }
  });

  element("transfer-ack-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const submitButton = element("transfer-ack-submit");
    const note = element("transfer-ack-note").value.trim();
    if (!note) {
      showModalError("transfer-ack-error", "Enter a brief work note acknowledging the transfer before opening the report.");
      element("transfer-ack-note").focus();
      return;
    }
    submitButton.disabled = true;
    element("transfer-ack-error").hidden = true;
    try {
      await TaskStore.addNote(taskId, note);
      closeModal(transferAckModal);
      render();
      window.location.assign(element("open-report").href);
    } catch (error) {
      showModalError("transfer-ack-error", error);
    } finally {
      submitButton.disabled = false;
    }
  });

  element("note-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await TaskStore.addNote(taskId, workNote.value);
      clearActionNote();
      render();
    } catch (error) { showError(error); }
  });

  element("assignment-modal-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const selectedAssignee = assigneePicker.value();
      if (selectedAssignee === task.assignee) throw new Error("Select a different employee for the transfer.");
      await TaskStore.assign(taskId, assigneePicker.id(), element("assignment-work-note").value);
      closeModal(assignmentModal);
      render();
    } catch (error) { showModalError("assignment-error", error); }
  });
  document.querySelectorAll("[data-close-assignment]").forEach((button) => button.addEventListener("click", () => closeModal(assignmentModal)));

  element("hold-task-button").addEventListener("click", () => {
    element("hold-work-note").value = "";
    element("hold-error").hidden = true;
    openModal(holdModal);
  });
  document.querySelectorAll("[data-close-hold]").forEach((button) => button.addEventListener("click", () => closeModal(holdModal)));
  element("hold-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await TaskStore.putOnHold(taskId, element("hold-reason").value, element("hold-work-note").value);
      closeModal(holdModal);
      render();
    } catch (error) { showModalError("hold-error", error); }
  });

  element("resume-task-button").addEventListener("click", async () => {
    try {
      await TaskStore.resume(taskId);
      render();
    } catch (error) { showError(error); }
  });

  element("payment-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      if (!element("payment-form").reportValidity()) return;
      await TaskStore.updatePayment(taskId, {
        estimated: element("estimated-fee").value,
        agreed: element("agreed-fee").value,
        received: element("received-fee").value,
        dueDate: element("payment-due-date").value,
      });
      render();
    } catch (error) { showError(error); }
  });

  element("detail-close-request").addEventListener("click", async () => {
    try {
      await TaskStore.close(taskId, workNote.value);
      clearActionNote();
      window.location.replace("/");
    } catch (error) { showError(error); }
  });

  element("cancel-task-button").addEventListener("click", () => {
    const employee = WorkflowAccess.currentRole() === "employee";
    element("cancel-help").textContent = employee ? "Add a work note. The CEO will be notified." : "The full assignment history is retained.";
    element("cancel-work-note").required = employee;
    element("cancel-work-note").value = "";
    element("cancel-error").hidden = true;
    openModal(cancelModal);
  });
  document.querySelectorAll("[data-close-cancel]").forEach((button) => button.addEventListener("click", () => closeModal(cancelModal)));
  element("cancel-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      if (!confirm("Cancel this task? Its history will be retained.")) return;
      await TaskStore.cancel(taskId, element("cancel-reason").value, element("cancel-work-note").value);
      closeModal(cancelModal);
      render();
    } catch (error) { showModalError("cancel-error", error); }
  });

  element("reopen-task-button").addEventListener("click", () => {
    if (WorkflowAccess.can("reopenTask", task)) {
      element("reopen-work-note").value = "";
      element("reopen-error").hidden = true;
      openModal(reopenModal);
      return;
    }
    if (WorkflowAccess.can("requestReopen", task)) {
      const deadline = TaskStore.reopenDeadline(task);
      element("reopen-request-help").textContent = deadline
        ? `Your ${TaskStore.EMPLOYEE_REOPEN_WORKING_DAYS}-working-day employee reopen window ended on ${WorkflowUI.date(deadline)}. Send a request to K. Sivaprasad (CEO) explaining why this completed task must be reopened.`
        : `Your ${TaskStore.EMPLOYEE_REOPEN_WORKING_DAYS}-working-day employee reopen window has ended. Send a request to K. Sivaprasad (CEO) explaining why this completed task must be reopened.`;
      element("reopen-request-note").value = "";
      element("reopen-request-error").hidden = true;
      openModal(reopenRequestModal);
      element("reopen-request-note").focus();
    }
  });
  document.querySelectorAll("[data-close-reopen]").forEach((button) => button.addEventListener("click", () => closeModal(reopenModal)));
  element("reopen-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await TaskStore.reopen(taskId, element("reopen-work-note").value);
      closeModal(reopenModal);
      render();
    } catch (error) { showModalError("reopen-error", error); }
  });
  document.querySelectorAll("[data-close-reopen-request]").forEach((button) => button.addEventListener("click", () => closeModal(reopenRequestModal)));
  reopenRequestModal.addEventListener("click", (event) => {
    if (event.target === reopenRequestModal) closeModal(reopenRequestModal);
  });
  element("reopen-request-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = element("reopen-request-submit");
    submit.disabled = true;
    try {
      const result = await BusinessApi.post("/api/approvals", { taskId, kind: "reopen", reason: element("reopen-request-note").value });
      location.assign("/requests?" + new URLSearchParams({ request: result.id, sent: "1" }));
    } catch (error) {
      showModalError("reopen-request-error", error);
    } finally {
      submit.disabled = false;
    }
  });

  render();
  if (WorkflowAccess.currentRole() === "employee") {
    let refreshingAccess = false;
    const refreshPaymentAccess = async () => {
      if (refreshingAccess || document.hidden) return;
      refreshingAccess = true;
      try {
        const { task: latest } = await BusinessApi.get(`/api/tasks/${encodeURIComponent(taskId)}`);
        if (latest.version < TaskStore.get(taskId).version) return;
        if (WorkflowAccess.can("viewPayment", latest) !== WorkflowAccess.can("viewPayment", task)) {
          TaskStore.acceptServerTask(latest);
          render();
        }
      } catch (_error) {
        // Assignment actions still validate access against the server.
      } finally {
        refreshingAccess = false;
      }
    };
    document.addEventListener("visibilitychange", refreshPaymentAccess);
    window.addEventListener("focus", refreshPaymentAccess);
    window.addEventListener("pageshow", (event) => { if (event.persisted) refreshPaymentAccess(); });
    window.setInterval(refreshPaymentAccess, 300000);
  }
  element("assignment-approval-more").addEventListener("click", () => loadApprovals(true));
  loadApprovals();
})();
