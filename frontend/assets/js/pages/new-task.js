/** New-assignment controller: validation, dates, routing, and durable creation. */
(function () {
  "use strict";

  const form = document.getElementById("new-task-form");
  const institutionType = document.getElementById("institution-type");
  const institution = document.getElementById("institution");
  const branch = document.getElementById("branch");
  const customerName = document.getElementById("customer-name");
  const propertyBrief = document.getElementById("property-brief");
  const reportType = document.getElementById("report-type");
  const valuationType = document.getElementById("valuation-type");
  const valuationWrap = document.getElementById("valuation-type-wrap");
  const existingLoan = document.getElementById("existing-loan");
  const approvalDialog = document.getElementById("report-approval-dialog");
  const approvalReason = document.getElementById("report-approval-reason");
  const approvalSubmit = document.getElementById("report-approval-submit");
  const approvalClose = document.getElementById("report-approval-close");
  let approvalTarget = null;
  let lockOverride = null;
  let continuationId = null;
  const linkedEstimation = document.getElementById("linked-estimation");
  const linkedEstimationWrap = document.getElementById("linked-estimation-wrap");
  const assignedDate = document.getElementById("assigned-date");
  const dueDate = document.getElementById("due-date");
  const errorMessage = document.getElementById("task-error");
  const submitButton = form.querySelector('button[type="submit"]');
  const similarWarning = document.getElementById("similar-task-warning");
  const similarTitle = document.getElementById("similar-task-title");
  const similarDescription = document.getElementById("similar-task-description");
  const similarDetails = document.getElementById("similar-task-details");
  const similarOpen = document.getElementById("similar-task-open");
  const similarProceed = document.getElementById("similar-task-proceed");
  const similarLinkValuation = document.getElementById("similar-task-link-valuation");
  const similarCancel = document.getElementById("similar-task-cancel");
  const initialNote = document.getElementById("initial-note");
  const linkedModal = document.getElementById("linked-estimation-modal");
  const linkedResults = document.getElementById("estimation-picker-results");
  const linkedSearch = document.getElementById("estimation-picker-search");
  const linkedInstitution = document.getElementById("estimation-picker-institution");
  const linkedStatus = document.getElementById("estimation-picker-status");
  const linkedPeriod = document.getElementById("estimation-picker-period");
  const linkedPeriodRefWrap = document.getElementById("estimation-picker-period-ref-wrap");
  const linkedPeriodRefLabel = document.getElementById("estimation-picker-period-ref-label");
  const linkedPeriodRefHost = document.getElementById("estimation-picker-period-ref-host");
  const clearLinkedButton = document.getElementById("clear-linked-estimation");
  const linkedMore = document.getElementById("estimation-picker-more");
  const currentUser = WorkflowAccess.currentUser();
  let examplesVisible = true;
  let hasUnsavedChanges = false;
  let linkedOffset = 0;
  let linkedRows = [];
  let linkedLoadId = 0;
  let linkedPeriodReference = ValuxTime.todayDate();
  let selectedLinkedCandidate = null;
  let linkedSearchTimer = null;
  let pendingSimilarTask = null;
  const picker = EmployeePicker.mount(document.getElementById("assignee-picker"), {
    required: currentUser.role === "employee",
    includeUnassigned: currentUser.role === "father",
    label: "Assign to employee",
  });

  function assignmentExamples() {
    const applicant = currentUser.name || "[Applicant Name]";
    const property = valuationType.value === "agricultural"
      ? "Agricultural land in [Village], Sy. No. [Survey Number]"
      : "Residential property in GF, FF & SF";
    return [
      [branch, "Adoni"],
      [customerName, `${applicant} S/o [Relative’s Name]`],
      [propertyBrief, property],
    ];
  }

  function refreshAssignmentExamples() {
    for (const [field, example] of assignmentExamples()) {
      field.placeholder = examplesVisible && !field.readOnly ? `Example · ${example}` : "";
    }
  }

  function installAssignmentExamples() {
    const sidebarToggle = document.querySelector(".app-sidebar #sidebar-toggle");
    if (!sidebarToggle) return;

    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "app-nav-link assignment-examples-toggle";
    toggle.title = "Show examples";
    toggle.setAttribute("aria-label", "Show examples");
    toggle.innerHTML = `<span class="app-nav-icon">${AppShell.icons.practice}</span><span class="app-nav-label">Show examples</span>`;
    const instruction = document.createElement("small");
    instruction.className = "app-nav-label assignment-examples-help";
    instruction.textContent = "Double-click an empty field to use its example.";
    sidebarToggle.before(toggle, instruction);

    function refreshToggle() {
      toggle.setAttribute("aria-pressed", String(examplesVisible));
      instruction.hidden = !examplesVisible;
      refreshAssignmentExamples();
    }

    toggle.addEventListener("click", () => {
      examplesVisible = !examplesVisible;
      refreshToggle();
    });
    form.addEventListener("dblclick", (event) => {
      if (!examplesVisible) return;
      const match = assignmentExamples().find(([field]) => field === event.target);
      if (!match) return;
      const [field, example] = match;
      if (field.readOnly || field.disabled || field.value.trim()) return;
      field.value = example;
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
    refreshToggle();
  }

  // Institution/report options and priority-derived dates.
  function refreshInstitutions() {
    institution.innerHTML = '<option value="">Select institution</option>';
    const choices = window.INSTITUTIONS[institutionType.value] || [];
    choices.forEach((item) => institution.add(new Option(item.name, item.code)));
    institution.disabled = !choices.length;
  }

  function isRevaluation() { return reportType.value === "revaluation"; }
  function isGeneralValuation() { return reportType.value === "valuation" && valuationType.value === "general"; }
  function isExistingLoan() { return isGeneralValuation() && existingLoan.value === "yes"; }
  function isOptionalValuationReference() { return isGeneralValuation() && !isExistingLoan(); }
  function needsLinkedReport() { return isExistingLoan() || ["progress", "completion"].includes(reportType.value); }
  function supportsLinkedPicker() { return needsLinkedReport() || isRevaluation() || isOptionalValuationReference(); }
  function activeEligibleKey() {
    return isExistingLoan() ? "existing-loan" : isOptionalValuationReference() ? "valuation-general" : reportType.value;
  }
  function linkedReportName() { return isRevaluation() || isExistingLoan() ? "valuation" : "estimation"; }
  function linkedRequiredMessage() {
    return isExistingLoan() ? "Select a Completed or Closed valuation before creating this assignment."
      : "Select one eligible finalized estimation report before creating this assignment.";
  }

  function refreshReportType() {
    const needsValuationType = reportType.value === "valuation" || (isRevaluation() && !linkedEstimation.value);
    valuationWrap.hidden = !needsValuationType;
    valuationType.required = needsValuationType;
    if (reportType.value !== "valuation" && !isRevaluation()) valuationType.value = "";
    document.getElementById("existing-loan-wrap").hidden = !isGeneralValuation();
    if (!isGeneralValuation()) existingLoan.value = "no";
    const linkedReport = supportsLinkedPicker();
    const optionalReference = isOptionalValuationReference();
    linkedEstimationWrap.hidden = !linkedReport;
    linkedEstimation.required = false;
    if (linkedReport) {
      const label = linkedEstimationWrap.querySelector("label");
      label.classList.toggle("required", needsLinkedReport());
      label.textContent = optionalReference
        ? "Reference estimate report (Optional)"
        : isRevaluation() ? "Link previous valuation (Optional)" : `Linked ${linkedReportName()} report`;
      if (!linkedEstimation.value) {
        document.getElementById("linked-estimation-selection").textContent = selectedEstimationLabel(null);
      }
      document.getElementById("linked-estimation-help").textContent = isRevaluation()
        ? "Link a Completed or Closed report to carry over saved fields or reference the original file. Leave blank to enter details manually."
        : isExistingLoan()
          ? "Choose a prior General Property report for this property."
          : optionalReference
          ? "Optional for Under Construction valuations. Selecting an estimate pre-fills editable assignment details and Under Construction estimated component costs."
          : "Choose one finalized eligible estimation. Search and filtering are available in the selection window.";
      clearLinkedButton.hidden = !((optionalReference || isExistingLoan() || isRevaluation()) && linkedEstimation.value);
    }
    else {
      linkedEstimation.value = "";
      clearLinkedButton.hidden = true;
      setLinkedIdentity(false);
    }
  }

  function setLinkedIdentity(locked) {
    institutionType.disabled = locked;
    institution.disabled = locked || !(window.INSTITUTIONS[institutionType.value] || []).length;
    branch.readOnly = locked;
    customerName.readOnly = locked;
    propertyBrief.readOnly = locked;
    refreshAssignmentExamples();
  }

  function selectedEstimationLabel(candidate) {
    if (candidate) return `${candidate.id} · ${candidate.customerName} · ${candidate.propertyBrief}`;
    if (isRevaluation()) return "Choose a previous valuation";
    return isOptionalValuationReference()
      ? "Optional — choose a reference estimate report"
      : `Choose an eligible ${linkedReportName()} report`;
  }

  function selectLinkedEstimation(candidate) {
    if (isRevaluation() && candidate?.id !== selectedLinkedCandidate?.id) continuationId = null;
    lockOverride = null;
    selectedLinkedCandidate = candidate || null;
    linkedEstimation.innerHTML = '<option value="">Select a finalized estimation report</option>';
    if (candidate) linkedEstimation.add(new Option(selectedEstimationLabel(candidate), candidate.id));
    linkedEstimation.value = candidate?.id || "";
    document.getElementById("linked-estimation-selection").textContent = selectedEstimationLabel(candidate);
    clearLinkedButton.hidden = !((isOptionalValuationReference() || isExistingLoan() || isRevaluation()) && candidate);
    if (isRevaluation()) {
      hideSimilarWarning();
      refreshReportType();
    }
    applyLinkedEstimation();
    hasUnsavedChanges = true;
  }

  function renderLinkedPeriodReference() {
    const activePeriod = linkedPeriod.value;
    linkedPeriodRefWrap.hidden = !activePeriod;
    linkedPeriodRefHost.innerHTML = "";
    if (!activePeriod) return;
    const iso = ValuxTime.isoDate(linkedPeriodReference);
    let control;
    if (activePeriod === "monthly") {
      linkedPeriodRefLabel.textContent = "Month";
      control = document.createElement("input");
      control.type = "month";
      control.value = iso.slice(0, 7);
      control.addEventListener("change", () => {
        const parsed = ValuxTime.parseDate(`${control.value}-01`);
        if (parsed) linkedPeriodReference = parsed;
        loadLinkedEstimations(true);
      });
    } else if (activePeriod === "yearly") {
      linkedPeriodRefLabel.textContent = "Year";
      control = document.createElement("select");
      const currentYear = ValuxTime.todayDate().getUTCFullYear();
      const selectedYear = linkedPeriodReference.getUTCFullYear();
      const minYear = Math.min(currentYear - 5, selectedYear);
      const maxYear = Math.max(currentYear + 1, selectedYear);
      for (let year = maxYear; year >= minYear; year -= 1) {
        control.add(new Option(String(year), String(year), year === selectedYear, year === selectedYear));
      }
      control.addEventListener("change", () => {
        const parsed = ValuxTime.parseDate(`${control.value}-01-01`);
        if (parsed) linkedPeriodReference = parsed;
        loadLinkedEstimations(true);
      });
    } else {
      linkedPeriodRefLabel.textContent = activePeriod === "weekly" ? "Week of" : "Date";
      control = document.createElement("input");
      control.type = "date";
      control.value = iso;
      control.addEventListener("change", () => {
        const parsed = ValuxTime.parseDate(control.value);
        if (parsed) linkedPeriodReference = parsed;
        loadLinkedEstimations(true);
      });
    }
    control.id = "estimation-picker-period-reference";
    linkedPeriodRefHost.append(control);
  }

  function renderLinkedResults(total) {
    const completedDate = (value) => value ? new Intl.DateTimeFormat("en-IN", {
      day: "2-digit", month: "short", year: "2-digit", hour: "2-digit", minute: "2-digit",
      timeZone: ValuxTime.timeZone, timeZoneName: "short",
    }).format(new Date(value)) : "Not recorded";
    ValuxUI.paintLinkedChoices(linkedResults, linkedRows, completedDate,
      `No ${linkedReportName()} report matches the current search and filters.`);
    const noun = linkedReportName() === "valuation" ? "valuation" : "estimate";
    document.getElementById("estimation-picker-count").textContent = `${total} ${noun}${total === 1 ? "" : "s"}`;
  }

  async function loadLinkedEstimations(reset = false) {
    const loadId = ++linkedLoadId;
    const error = document.getElementById("estimation-picker-error");
    error.hidden = true;
    if (reset) {
      linkedOffset = 0;
      linkedRows = [];
      ValuxUI.paintEmpty(linkedResults, `Loading ${linkedReportName()} reports…`);
    }
    linkedMore.disabled = true;
    linkedResults.setAttribute("aria-busy", "true");
    try {
      const result = await TaskStore.eligibleEstimations(activeEligibleKey(), assignedDate.value, {
        search: linkedSearch.value, institution: linkedInstitution.value, status: linkedStatus.value,
        period: linkedPeriod.value, periodReference: linkedPeriod.value ? ValuxTime.isoDate(linkedPeriodReference) : "",
        offset: linkedOffset, limit: 20,
      });
      if (loadId !== linkedLoadId) return;
      linkedRows.push(...result.items.filter((item) => !linkedRows.some((existing) => existing.id === item.id)));
      linkedOffset += result.items.length;
      renderLinkedResults(result.total);
      linkedMore.hidden = !result.hasMore;
    } catch (exception) {
      if (loadId !== linkedLoadId) return;
      error.textContent = exception.message || `Eligible ${linkedReportName()} reports could not be loaded.`;
      error.hidden = false;
      if (!linkedRows.length) ValuxUI.paintEmpty(linkedResults, `Eligible ${linkedReportName()} reports could not be loaded. Try again.`);
    } finally {
      if (loadId === linkedLoadId) {
        linkedMore.disabled = false;
        linkedResults.removeAttribute("aria-busy");
      }
    }
  }

  function openLinkedPicker() {
    if (!supportsLinkedPicker() || !assignedDate.value) return;
    document.getElementById("linked-estimation-title").textContent = `Select ${linkedReportName()} report`;
    document.getElementById("linked-estimation-description").textContent = isRevaluation() || isExistingLoan()
      ? "Search Completed and Closed valuations and select a prior report for the same property."
      : isOptionalValuationReference()
        ? "Search Completed and Closed issued estimates to pre-fill this Under Construction valuation."
        : "Search the eligible finalized estimates and select one report for this task.";
    renderLinkedPeriodReference();
    linkedModal.hidden = false;
    document.body.classList.add("modal-open");
    loadLinkedEstimations(true);
    linkedSearch.focus();
  }

  function closeLinkedPicker() {
    linkedModal.hidden = true;
    document.body.classList.remove("modal-open");
  }

  function applyLinkedEstimation() {
    const linked = selectedLinkedCandidate?.id === linkedEstimation.value
      ? selectedLinkedCandidate : TaskStore.get(linkedEstimation.value);
    if (!linked) { setLinkedIdentity(false); return; }
    institutionType.value = linked.institutionType;
    refreshInstitutions();
    if ((isRevaluation() || isExistingLoan() || isOptionalValuationReference())
        && !Array.from(institution.options).some((option) => option.value === linked.institutionCode)) {
      institution.add(new Option(linked.institutionName, linked.institutionCode));
    }
    institution.value = linked.institutionCode;
    branch.value = linked.branch;
    customerName.value = linked.customerName;
    propertyBrief.value = linked.propertyBrief;
    setLinkedIdentity(needsLinkedReport() || isRevaluation());
  }

  function refreshDates() {
    const priority = document.getElementById("priority").value;
    const range = TaskStore.dueDateRange(priority, assignedDate.value);
    dueDate.min = assignedDate.value;
    dueDate.value = range.suggested;
    FormTabOrder.mark(dueDate);
    document.getElementById("due-date-help").textContent = `${priority} priority: suggested ${range.suggested} (you may choose another calendar date).`;
  }

  function hideSimilarWarning() {
    pendingSimilarTask = null;
    similarWarning.hidden = true;
  }

  function showSimilarWarning(task, { exact = false, priorValuation = false, locked = false, message = "" } = {}) {
    pendingSimilarTask = exact ? null : task;
    similarTitle.textContent = priorValuation ? "Previous valuation found"
      : exact ? "This assignment already exists" : "A very similar assignment was just created";
    similarDescription.textContent = priorValuation ? message : exact
      ? "Open the existing task instead of creating an exact duplicate."
      : "Review the existing task first. If this is genuinely separate work, you can still create the new assignment.";
    similarDetails.textContent = `${task.id} · ${task.customerName} · ${task.propertyBrief} · ${task.institutionName}, ${task.branch} · ${WorkflowUI.date(task.assignedDate)} · ${task.status}`;
    similarOpen.href = task.url;
    similarLinkValuation.hidden = !priorValuation;
    similarProceed.hidden = exact || locked;
    similarProceed.textContent = priorValuation ? "Continue without linking" : "Create anyway";
    similarWarning.hidden = false;
    similarWarning.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  function needsInitialNote(assigneeId) {
    const assignee = TaskStore.EMPLOYEES.find(employee => employee.id === assigneeId);
    return Boolean(assigneeId && (currentUser.role !== "father" || assignee?.role !== "employee"));
  }

  function taskPayload(allowSimilarTaskId = "") {
    const reportKey = reportType.value === "valuation" ? `valuation-${valuationType.value}` : reportType.value;
    if (needsLinkedReport() && !linkedEstimation.value) throw new Error(linkedRequiredMessage());
    const original = isRevaluation() || isExistingLoan() ? selectedLinkedCandidate : null;
    const referenceEstimate = isOptionalValuationReference() && linkedEstimation.value ? selectedLinkedCandidate : null;
    const selectedInstitution = original ? { name: original.institutionName }
      : (window.INSTITUTIONS[institutionType.value] || []).find((item) => item.code === institution.value)
        || (referenceEstimate && referenceEstimate.institutionCode === institution.value
          ? { name: referenceEstimate.institutionName } : null);
    if (!selectedInstitution) throw new Error("Select a valid bank or NBFC.");
    const selectedAssignee = picker.value();
    const assigneeReference = picker.id();
    if (currentUser.role === "employee" && !selectedAssignee) throw new Error("Employees must assign a new task before creating it.");
    if (needsInitialNote(assigneeReference) && !initialNote.value.trim()) {
      throw new Error("Add an initial work note when assigning the task. Use an acknowledgement for self-assignment or a routing justification for another employee.");
    }
    return {
      institutionType: institutionType.value,
      institutionCode: institution.value,
      institutionName: selectedInstitution.name,
      branch: branch.value,
      customerName: customerName.value,
      propertyBrief: propertyBrief.value,
      reportKey,
      valuationType: isRevaluation() && !linkedEstimation.value ? valuationType.value : "",
      linkedEstimationId: ["progress", "completion"].includes(reportType.value) ? linkedEstimation.value : "",
      linkedValuationId: isRevaluation() ? linkedEstimation.value : "",
      existingLoan: isExistingLoan(),
      loanReferenceId: isExistingLoan() ? linkedEstimation.value : "",
      referenceEstimationId: referenceEstimate ? referenceEstimate.id : "",
      referenceEstimationSnapshotId: referenceEstimate ? (referenceEstimate.snapshotId || "") : "",
      assignee: assigneeReference,
      priority: document.getElementById("priority").value,
      assignedDate: assignedDate.value,
      dueDate: dueDate.value,
      initialNote: initialNote.value,
      allowSimilarTaskId,
      lockOverride,
      approvalId: continuationId,
    };
  }

  async function createAssignment(allowSimilarTaskId = "") {
    errorMessage.hidden = true;
    submitButton.disabled = true;
    similarProceed.disabled = true;
    submitButton.textContent = "Creating…";
    let values;
    try {
      values = taskPayload(allowSimilarTaskId);
      const task = await TaskStore.create(values);
      hasUnsavedChanges = false;
      window.location.replace(`/tasks/detail?id=${encodeURIComponent(task.id)}`);
    } catch (error) {
      if (error.code === "similar_task" && error.similarTask) {
        showSimilarWarning(error.similarTask);
      } else if (error.code === "duplicate" && error.existingTask) {
        showSimilarWarning(error.existingTask, { exact: true });
      } else if (error.code === "revaluation_source_match" && error.details?.sourceTask) {
        showSimilarWarning(error.details.sourceTask, { priorValuation: true, locked: error.details.locked, message: error.message });
      } else if (error.details?.sourceTask
          && ["estimation_recent", "revaluation_recent", "progress_recent", "estimation_locked"].includes(error.code)) {
        openApproval(error.details, { values, allowSimilarTaskId });
      } else {
        errorMessage.textContent = error.message || "The assignment could not be created. Please try again.";
        errorMessage.hidden = false;
        errorMessage.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    } finally {
      submitButton.disabled = false;
      similarProceed.disabled = false;
      submitButton.textContent = "Create assignment";
    }
  }

  function openApproval(lock, target = {}) {
    approvalTarget = { ...target, lock };
    const permanent = lock.code === "estimation_locked";
    const canRespond = !permanent && !lock.pending && (currentUser.role === "employee" || Boolean(lock.challenge));
    document.getElementById("report-approval-title").textContent = permanent ? "Estimate locked"
      : lock.pending ? "Awaiting CEO decision" : lock.challenge ? "Confirm early assignment" : "CEO approval required";
    document.getElementById("report-approval-context").textContent = lock.message || lock.error;
    const source = document.getElementById("report-approval-source");
    const sourceId = lock.relatedTaskId || lock.sourceTask?.id;
    source.hidden = !sourceId;
    source.href = sourceId ? `/tasks/detail?id=${encodeURIComponent(sourceId)}` : "";
    source.textContent = sourceId ? `View ${sourceId}` : "";
    document.getElementById("report-approval-error").hidden = true;
    document.getElementById("report-approval-note").hidden = !canRespond;
    approvalReason.required = canRespond;
    approvalReason.value = "";
    approvalSubmit.hidden = !canRespond;
    approvalSubmit.textContent = lock.challenge ? "Continue" : "Send request";
    approvalClose.textContent = canRespond ? "Cancel" : "Close";
    approvalDialog.showModal();
  }

  async function restoreApprovedAssignment() {
    const params = new URLSearchParams(location.search);
    const selected = params.get("approval");
    const source = params.get("source");
    if (!selected || !source || currentUser.role !== "employee") return;
    try {
      const payload = await BusinessApi.get("/api/approvals", { task: source, selected });
      const approval = payload.items.find((item) => item.id === selected);
      if (approval && (approval.used || approval.status !== "approved" || approval.blocked)) {
        location.replace(approval.used && approval.resultTask ? ApprovalRouting.destination(approval, false) : ApprovalRouting.detail(approval));
        return;
      }
      if (!approval) throw new Error("This approval is unavailable or has already been used.");
      const previous = await TaskStore.loadTask(source);
      if (hasUnsavedChanges) return;
      reportType.value = approval.kind;
      refreshReportType();
      if (approval.kind === "revaluation" || approval.kind === "progress") {
        selectLinkedEstimation(previous);
      } else if (approval.kind === "estimation" && approval.assignment) {
        const values = approval.assignment;
        institutionType.value = previous.institutionType;
        refreshInstitutions();
        institution.value = values.institutionCode;
        branch.value = values.branch;
        customerName.value = values.customerName;
        propertyBrief.value = values.propertyBrief;
        hasUnsavedChanges = true;
      }
      continuationId = approval.id;
      const saved = approval.assignment || {};
      if (saved.priority) document.getElementById("priority").value = saved.priority;
      if (saved.assignedDate) assignedDate.value = saved.assignedDate;
      refreshDates();
      if (saved.dueDate) dueDate.value = saved.dueDate;
      if (saved.assignee) picker.input.value = saved.assignee;
      if (saved.initialNote) initialNote.value = saved.initialNote;
      const feedback = document.getElementById("report-approval-feedback");
      const title = document.createElement("strong");
      title.textContent = "Request approved";
      const nextStep = document.createElement("p");
      nextStep.textContent = "Review your saved details and create the assignment.";
      feedback.replaceChildren(title, nextStep);
      if (approval.comment) {
        const comment = document.createElement("p");
        comment.textContent = "CEO comment · " + approval.comment;
        feedback.append(comment);
      }
      feedback.hidden = false;
    } catch (error) {
      errorMessage.textContent = error.message;
      errorMessage.hidden = false;
    }
  }

  approvalClose.addEventListener("click", () => approvalDialog.close());
  document.getElementById("report-approval-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (approvalSubmit.hidden || approvalSubmit.disabled) return;
    const { lock, candidate, values, allowSimilarTaskId } = approvalTarget;
    const note = approvalReason.value.trim();
    const error = document.getElementById("report-approval-error");
    if (!note) {
      error.textContent = "Enter a work note to continue.";
      error.hidden = false;
      return;
    }
    if (lock.challenge) {
      approvalDialog.close();
      if (candidate) {
        selectLinkedEstimation(candidate);
        closeLinkedPicker();
      }
      lockOverride = { challenge: lock.challenge, note };
      if (!candidate) await createAssignment(allowSimilarTaskId);
      return;
    }
    approvalSubmit.disabled = true;
    error.hidden = true;
    try {
      const result = await BusinessApi.post("/api/approvals", {
        assignedDate: assignedDate.value, dueDate: dueDate.value, priority: document.getElementById("priority").value,
        assignee: picker.input.value, initialNote: initialNote.value, ...values,
        taskId: lock.sourceTask?.id || candidate?.id, kind: lock.kind, reason: note,
      });
      hasUnsavedChanges = false;
      location.replace("/requests?" + new URLSearchParams({ request: result.id, sent: "1" }));
    } catch (exception) {
      error.textContent = exception.message;
      error.hidden = false;
    } finally {
      approvalSubmit.disabled = false;
    }
  });

  // Form initialization, event handling, and submission.
  institutionType.addEventListener("change", refreshInstitutions);
  reportType.addEventListener("change", () => {
    continuationId = null;
    valuationType.value = "";
    selectLinkedEstimation(null);
    refreshReportType();
    refreshAssignmentExamples();
  });
  valuationType.addEventListener("change", () => {
    selectLinkedEstimation(null);
    refreshReportType();
    refreshAssignmentExamples();
  });
  existingLoan.addEventListener("change", () => {
    selectLinkedEstimation(null);
    refreshReportType();
  });
  linkedEstimation.addEventListener("change", () => { applyLinkedEstimation(); hasUnsavedChanges = true; });
  clearLinkedButton.addEventListener("click", () => selectLinkedEstimation(null));
  assignedDate.addEventListener("change", () => {
    refreshDates();
    if (["progress", "completion"].includes(reportType.value)) selectLinkedEstimation(null);
  });
  document.getElementById("open-linked-estimation").addEventListener("click", openLinkedPicker);
  document.querySelectorAll("[data-close-estimation-picker]").forEach((button) => button.addEventListener("click", closeLinkedPicker));
  linkedResults.addEventListener("click", (event) => {
    const button = event.target.closest("[data-estimation-id]");
    if (!button) return;
    const candidate = linkedRows.find((item) => item.id === button.dataset.estimationId);
    if (!candidate) return;
    if (candidate.eligibilityLock) {
      openApproval(candidate.eligibilityLock, { candidate });
      return;
    }
    selectLinkedEstimation(candidate);
    closeLinkedPicker();
  });
  linkedMore.addEventListener("click", () => loadLinkedEstimations(false));
  [linkedInstitution, linkedStatus].forEach((field) => field.addEventListener("change", () => loadLinkedEstimations(true)));
  linkedPeriod.addEventListener("change", () => {
    renderLinkedPeriodReference();
    loadLinkedEstimations(true);
  });
  linkedSearch.addEventListener("input", () => {
    window.clearTimeout(linkedSearchTimer);
    linkedSearchTimer = window.setTimeout(() => loadLinkedEstimations(true), 300);
  });
  document.getElementById("priority").addEventListener("change", refreshDates);
  picker.input.addEventListener("change", () => {
    try { initialNote.required = needsInitialNote(picker.id()); } catch (_error) { initialNote.required = false; }
  });
  assignedDate.value = ValuxTime.today();
  FormTabOrder.mark(assignedDate);
  refreshDates();
  refreshReportType();
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", installAssignmentExamples);
  else installAssignmentExamples();
  Object.entries(window.INSTITUTIONS).forEach(([type, institutions]) => {
    const group = document.createElement("optgroup");
    group.label = type === "Bank" ? "Banks" : "NBFCs";
    institutions.forEach((item) => group.append(new Option(`${item.code} — ${item.name}`, item.code)));
    linkedInstitution.append(group);
  });
  if (currentUser.role === "father") document.getElementById("initial-note-help").textContent = "Optional when routing to an employee. Add an acknowledgement if you assign the work to yourself.";
  if (currentUser.role === "employee") {
    document.getElementById("assignee-label").classList.add("required");
    document.querySelector("#assignee-label .optional-label")?.remove();
    document.getElementById("assignee-help").textContent = "Employees must route a new task to themselves or another employee.";
  }

  form.addEventListener("input", () => { hasUnsavedChanges = true; hideSimilarWarning(); });
  form.addEventListener("change", () => { hasUnsavedChanges = true; hideSimilarWarning(); });
  similarProceed.addEventListener("click", () => {
    if (pendingSimilarTask?.id) createAssignment(pendingSimilarTask.id);
  });
  similarLinkValuation.addEventListener("click", () => {
    const previous = pendingSimilarTask;
    if (!previous) return;
    linkedSearch.value = ["Completed", "Closed"].includes(previous.status) ? previous.id : previous.customerName;
    linkedInstitution.value = previous.institutionCode;
    linkedStatus.value = "";
    linkedPeriod.value = "";
    openLinkedPicker();
  });
  similarCancel.addEventListener("click", hideSimilarWarning);
  window.addEventListener("beforeunload", (event) => {
    if (!hasUnsavedChanges) return;
    event.preventDefault();
    event.returnValue = "";
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (needsLinkedReport() && !linkedEstimation.value) {
      errorMessage.textContent = linkedRequiredMessage();
      errorMessage.hidden = false;
      document.getElementById("open-linked-estimation").focus();
      return;
    }
    if (!form.reportValidity()) return;
    hideSimilarWarning();
    await createAssignment();
  });
  restoreApprovedAssignment();
})();
