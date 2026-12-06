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
  function isOptionalValuationReference() { return reportType.value === "valuation" && valuationType.value === "general"; }
  function needsLinkedReport() { return ["progress", "completion", "revaluation"].includes(reportType.value); }
  function supportsLinkedPicker() { return needsLinkedReport() || isOptionalValuationReference(); }
  function activeEligibleKey() { return isOptionalValuationReference() ? "valuation-general" : reportType.value; }
  function linkedReportName() { return isRevaluation() ? "valuation" : "estimation"; }
  function linkedRequiredMessage() {
    return isRevaluation() ? "Select a Completed or Closed valuation before creating this assignment."
      : "Select one eligible finalized estimation report before creating this assignment.";
  }

  function refreshReportType() {
    valuationWrap.hidden = reportType.value !== "valuation";
    valuationType.required = reportType.value === "valuation";
    if (reportType.value !== "valuation") valuationType.value = "";
    const linkedReport = supportsLinkedPicker();
    const optionalReference = isOptionalValuationReference();
    linkedEstimationWrap.hidden = !linkedReport;
    linkedEstimation.required = false;
    if (linkedReport) {
      const label = linkedEstimationWrap.querySelector("label");
      label.classList.toggle("required", !optionalReference);
      label.textContent = optionalReference
        ? "Reference estimate report (Optional)"
        : `Linked ${linkedReportName()} report`;
      if (!linkedEstimation.value) {
        document.getElementById("linked-estimation-selection").textContent = selectedEstimationLabel(null);
      }
      document.getElementById("linked-estimation-help").textContent = isRevaluation()
        ? "Choose a Completed or Closed valuation to start the Re-Valuation."
        : optionalReference
          ? "Optional for Under Construction valuations. Selecting an estimate pre-fills editable assignment details and Under Construction estimated component costs."
          : "Choose one finalized eligible estimation. Search and filtering are available in the selection window.";
      clearLinkedButton.hidden = !(optionalReference && linkedEstimation.value);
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
    return isOptionalValuationReference()
      ? "Optional — choose a reference estimate report"
      : `Choose an eligible ${linkedReportName()} report`;
  }

  function selectLinkedEstimation(candidate) {
    selectedLinkedCandidate = candidate || null;
    linkedEstimation.innerHTML = '<option value="">Select a finalized estimation report</option>';
    if (candidate) linkedEstimation.add(new Option(selectedEstimationLabel(candidate), candidate.id));
    linkedEstimation.value = candidate?.id || "";
    document.getElementById("linked-estimation-selection").textContent = selectedEstimationLabel(candidate);
    clearLinkedButton.hidden = !(isOptionalValuationReference() && candidate);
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
      `No eligible ${linkedReportName()} report matches the current search and filters.`);
    const noun = isRevaluation() ? "valuation" : "estimate";
    document.getElementById("estimation-picker-count").textContent = `${total} eligible ${noun}${total === 1 ? "" : "s"}`;
  }

  async function loadLinkedEstimations(reset = false) {
    const error = document.getElementById("estimation-picker-error");
    error.hidden = true;
    if (reset) { linkedOffset = 0; linkedRows = []; }
    linkedMore.disabled = true;
    linkedResults.setAttribute("aria-busy", "true");
    try {
      const result = await TaskStore.eligibleEstimations(activeEligibleKey(), assignedDate.value, {
        search: linkedSearch.value, institution: linkedInstitution.value, status: linkedStatus.value,
        period: linkedPeriod.value, periodReference: linkedPeriod.value ? ValuxTime.isoDate(linkedPeriodReference) : "",
        offset: linkedOffset, limit: 20,
      });
      linkedRows.push(...result.items.filter((item) => !linkedRows.some((existing) => existing.id === item.id)));
      linkedOffset = linkedRows.length;
      renderLinkedResults(result.total);
      linkedMore.hidden = !result.hasMore;
    } catch (exception) {
      error.textContent = exception.message || `Eligible ${linkedReportName()} reports could not be loaded.`;
      error.hidden = false;
      if (!linkedRows.length) ValuxUI.paintEmpty(linkedResults, `Eligible ${linkedReportName()} reports could not be loaded. Try again.`);
    } finally {
      linkedMore.disabled = false;
      linkedResults.removeAttribute("aria-busy");
    }
  }

  function openLinkedPicker() {
    if (!supportsLinkedPicker() || !assignedDate.value) return;
    document.getElementById("linked-estimation-title").textContent = `Select ${linkedReportName()} report`;
    document.getElementById("linked-estimation-description").textContent = isRevaluation()
      ? "Search Completed and Closed valuations and select the original report."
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
    if ((isRevaluation() || isOptionalValuationReference())
        && !Array.from(institution.options).some((option) => option.value === linked.institutionCode)) {
      institution.add(new Option(linked.institutionName, linked.institutionCode));
    }
    institution.value = linked.institutionCode;
    branch.value = linked.branch;
    customerName.value = linked.customerName;
    propertyBrief.value = linked.propertyBrief;
    setLinkedIdentity(needsLinkedReport());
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

  function showSimilarWarning(task, exact = false) {
    pendingSimilarTask = exact ? null : task;
    similarTitle.textContent = exact ? "This assignment already exists" : "A very similar assignment was just created";
    similarDescription.textContent = exact
      ? "Open the existing task instead of creating an exact duplicate."
      : "Review the existing task first. If this is genuinely separate work, you can still create the new assignment.";
    similarDetails.textContent = `${task.id} · ${task.customerName} · ${task.propertyBrief} · ${task.institutionName}, ${task.branch} · ${WorkflowUI.date(task.assignedDate)} · ${task.status}`;
    similarOpen.href = task.url;
    similarProceed.hidden = exact;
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
    const original = isRevaluation() ? TaskStore.get(linkedEstimation.value) : null;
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
      linkedEstimationId: needsLinkedReport() && !isRevaluation() ? linkedEstimation.value : "",
      linkedValuationId: isRevaluation() ? linkedEstimation.value : "",
      referenceEstimationId: referenceEstimate ? referenceEstimate.id : "",
      referenceEstimationSnapshotId: referenceEstimate ? (referenceEstimate.snapshotId || "") : "",
      assignee: assigneeReference,
      priority: document.getElementById("priority").value,
      assignedDate: assignedDate.value,
      dueDate: dueDate.value,
      initialNote: initialNote.value,
      allowSimilarTaskId,
    };
  }

  async function createAssignment(allowSimilarTaskId = "") {
    errorMessage.hidden = true;
    submitButton.disabled = true;
    similarProceed.disabled = true;
    submitButton.textContent = "Creating…";
    try {
      const task = await TaskStore.create(taskPayload(allowSimilarTaskId));
      hasUnsavedChanges = false;
      window.location.replace(`/tasks/detail?id=${encodeURIComponent(task.id)}`);
    } catch (error) {
      if (error.code === "similar_task" && error.similarTask) {
        showSimilarWarning(error.similarTask, false);
      } else if (error.code === "duplicate" && error.existingTask) {
        showSimilarWarning(error.existingTask, true);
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

  // Form initialization, event handling, and submission.
  institutionType.addEventListener("change", refreshInstitutions);
  reportType.addEventListener("change", () => {
    selectLinkedEstimation(null);
    refreshReportType();
    refreshAssignmentExamples();
  });
  valuationType.addEventListener("change", () => {
    selectLinkedEstimation(null);
    refreshReportType();
    refreshAssignmentExamples();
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
})();
