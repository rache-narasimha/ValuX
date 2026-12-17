/** Authenticated workflow API adapter with a page-session task cache. */
(function () {
  "use strict";

  const STATUSES = ["Unassigned", "In Progress", "On Hold", "Completed", "Closed", "Cancelled"];
  const STATUS_DATE_FIELDS = { Completed: "completedAt", Closed: "closedAt" };
  const VALUATION_TYPES = ["general", "agricultural"];
  const PAYMENT_STATUS_PAIRS = {
    received: "Partially Received,Fully Received",
    pending: "Partially Received,Pending",
  };
  const FEE_RECORDED = "fee-recorded";
  const HOLD_REASONS = ["Awaiting Documents", "Scheduled Site Visit", "Awaiting Review", "Returned for Correction", "Custom"];
  const CANCELLATION_REASONS = ["Created by Mistake", "Wrong Details", "Custom"];
  const EMPLOYEES = window.__VALUX_BUSINESS_CONTEXT__?.employees || [];
  const PRIORITY_DUE_DAYS = {
    Urgent: { suggested: 0, maximum: 1 },
    High: { suggested: 1, maximum: 2 },
    Normal: { suggested: 2, maximum: 4 },
  };
  const REPORTS = {
    "valuation-general": { group: "valuation", code: "VAL", label: "General Property Valuation", route: "/valuation/general" },
    "valuation-agricultural": { group: "valuation", code: "VAL", label: "Agricultural Land Valuation", route: "/valuation/agricultural" },
    estimation: { group: "estimation", code: "EST", label: "Detailed Building Estimate", route: "/estimation" },
    progress: { group: "progress", code: "PRG", label: "Construction Progress Report", route: "/progress-completion" },
    completion: { group: "completion", code: "CMP", label: "Completion Report", route: "/progress-completion" },
  };
  const REOPEN_WINDOW_DAYS = 15;
  const EMPLOYEE_REOPEN_WORKING_DAYS = 3;
  const remoteMode = true;
  const remoteTasks = new Map();

  function copyTask(task) {
    return typeof window.structuredClone === "function" ? window.structuredClone(task) : JSON.parse(JSON.stringify(task));
  }

  function localDate(value) {
    if (!value) return null;
    const date = /^\d{4}-\d{2}-\d{2}$/.test(value) ? ValuxTime.parseDate(value) : new Date(value);
    return Number.isNaN(date.getTime()) ? null : date;
  }

  function addDays(value, amount) {
    return ValuxTime.addDays(ValuxTime.dateString(value), amount);
  }

  function periodBounds(period, reference = ValuxTime.todayDate()) {
    reference = localDate(reference) || ValuxTime.todayDate();
    const start = new Date(Date.UTC(reference.getUTCFullYear(), reference.getUTCMonth(), reference.getUTCDate()));
    const end = new Date(start);
    if (period === "daily") {
      end.setUTCDate(end.getUTCDate() + 1);
    } else if (period === "weekly") {
      const mondayOffset = (start.getUTCDay() + 6) % 7;
      start.setUTCDate(start.getUTCDate() - mondayOffset);
      end.setTime(start.getTime());
      end.setUTCDate(end.getUTCDate() + 7);
    } else if (period === "yearly") {
      start.setUTCMonth(0, 1);
      end.setUTCFullYear(start.getUTCFullYear() + 1, 0, 1);
    } else {
      start.setUTCDate(1);
      end.setUTCMonth(start.getUTCMonth() + 1, 1);
    }
    return { start, end };
  }

  function matchesPeriod(task, period = "monthly", field = "assignedDate", reference = ValuxTime.todayDate()) {
    if (!period) return true;
    const value = task[field] ? ValuxTime.parseDate(task[field]) : null;
    if (!value) return false;
    const { start, end } = periodBounds(period, reference);
    return value >= start && value < end;
  }

  function numericOrNull(value) {
    if (value === null || value === undefined || String(value).trim() === "") return null;
    const number = Number(String(value).replaceAll(",", ""));
    if (!Number.isFinite(number) || number < 0) throw new Error("Payment amounts must be valid positive numbers or left blank.");
    return number;
  }

  function agreedFeeError(value) {
    const text = String(value ?? "").trim();
    const amount = Number(text.replaceAll(",", ""));
    return text && (!Number.isFinite(amount) || amount < 0.01)
      ? "Enter a positive agreed fee or leave it blank." : "";
  }

  function billingBasis(payment) {
    const agreed = numericOrNull(payment?.agreed);
    if (agreed !== null) return { amount: agreed, source: "Agreed fee" };
    const estimated = numericOrNull(payment?.estimated);
    return estimated !== null ? { amount: estimated, source: "Estimated fee" } : null;
  }

  function paymentSummary(task, reference = ValuxTime.todayDate()) {
    if (task?.payment === null) return null;
    const payment = task?.payment || {};
    const basis = billingBasis(payment);
    const received = numericOrNull(payment.received) || 0;
    if (!basis) return { basis: null, basisSource: "", outstanding: null, status: "Not Set", overdue: false, outsideStandard: false };
    const outstanding = Math.max(0, basis.amount - received);
    const due = localDate(payment.dueDate);
    const today = ValuxTime.parseDate(ValuxTime.dateString(reference));
    const overdue = Boolean(task?.status !== "Cancelled" && due && today > due && outstanding > 0);
    const status = outstanding === 0 ? "Fully Received" : received === 0 ? "Pending" : "Partially Received";
    const standardMaximum = task?.completedAt ? localDate(addDays(task.completedAt, 7)) : null;
    const outsideStandard = Boolean(due && standardMaximum && due > standardMaximum);
    return { basis: basis.amount, basisSource: basis.source, outstanding, status, overdue, outsideStandard };
  }

  function paymentStatusLabel(payment) {
    if (!payment) return "NA";
    return payment.overdue ? `${payment.status} · Overdue` : payment.status;
  }

  function needsPaymentFollowUp(task) {
    const payment = paymentSummary(task);
    return task.status === "Completed" && Boolean(payment && (payment.basis === null || payment.outstanding > 0));
  }

  function normalizePaymentFilter(filter) {
    if (filter === "Received") return "Fully Received";
    if (filter === "Partially Received,Received") return PAYMENT_STATUS_PAIRS.received;
    return filter || "";
  }

  function dueDateRange(priority, assignedDate) {
    const rule = PRIORITY_DUE_DAYS[priority] || PRIORITY_DUE_DAYS.Normal;
    return { suggested: addDays(assignedDate, rule.suggested), maximum: addDays(assignedDate, rule.maximum) };
  }

  function normalize(task) {
    const copy = { ...task };
    copy.assignee = copy.assignee || "";
    copy.holdReason = copy.holdReason || "";
    copy.reportGeneratedAt = copy.reportGeneratedAt || null;
    copy.reportFresh = copy.reportFresh !== false;
    copy.latestDocx = copy.latestDocx || null;
    copy.finalDocx = copy.finalDocx || null;
    copy.latestXlsx = copy.latestXlsx || null;
    copy.finalXlsx = copy.finalXlsx || null;
    copy.latestInstitutionArtifact = copy.latestInstitutionArtifact || null;
    copy.finalInstitutionArtifact = copy.finalInstitutionArtifact || null;
    copy.linkedEstimationId = copy.linkedEstimationId || "";
    copy.referenceEstimationId = copy.referenceEstimationId || "";
    copy.referenceEstimationSnapshotId = copy.referenceEstimationSnapshotId || "";
    copy.estimationSummary = copy.estimationSummary || null;
    copy.progressSummary = copy.progressSummary || null;
    copy.completedAt = copy.completedAt || null;
    copy.closedAt = copy.closedAt || null;
    copy.reopenedAt = copy.reopenedAt || null;
    if (copy.payment !== null) {
      copy.payment = { estimated: null, agreed: null, received: 0, dueDate: null, status: "Not Set", updatedAt: null, ...(copy.payment || {}) };
      Object.assign(copy.payment, paymentSummary(copy));
    }
    copy.activity = Array.isArray(copy.activity) ? copy.activity : [];
    return copy;
  }

  function cacheRemote(task, _previous = remoteTasks.get(task?.id), silent = false) {
    if (!task) return null;
    const normalized = normalize(task);
    remoteTasks.set(normalized.id, normalized);
    if (!silent) window.dispatchEvent(new CustomEvent("sln:tasks-changed"));
    return normalized;
  }

  function all() { return Array.from(remoteTasks.values()).map((task) => normalize(copyTask(task))); }
  function get(taskId) { const task = remoteTasks.get(taskId); return task ? normalize(copyTask(task)) : null; }

  async function loadTask(taskId) {
    const payload = await BusinessApi.get(`/api/tasks/${encodeURIComponent(taskId)}`);
    return cacheRemote(payload.task);
  }

  async function loadAll(initialPage = null) {
    const collected = initialPage ? [...initialPage.items] : [];
    let offset = collected.length;
    let hasMore = initialPage ? initialPage.hasMore && offset > 0 : true;
    while (hasMore) {
      const payload = await BusinessApi.get("/api/tasks", { offset, limit: 100 });
      collected.push(...payload.items);
      offset += payload.items.length;
      hasMore = payload.hasMore && payload.items.length > 0;
    }
    remoteTasks.clear();
    collected.forEach((task) => cacheRemote(task, null, true));
    window.dispatchEvent(new CustomEvent("sln:tasks-changed", {
      detail: { initialDashboardSummary: Boolean(initialPage && !initialPage.hasMore) },
    }));
    return all();
  }

  async function fetchTasks(options = {}) {
    const queryValues = { ...options };
    if (queryValues.periodReference instanceof Date) {
      queryValues.periodReference = ValuxTime.isoDate(queryValues.periodReference);
    }
    const payload = await BusinessApi.get("/api/tasks", queryValues);
    payload.items.forEach((task) => cacheRemote(task, remoteTasks.get(task.id), true));
    return { total: payload.total, items: payload.items.map((task) => get(task.id)), hasMore: payload.hasMore };
  }

  async function remoteAction(taskId, action, values = {}) {
    const current = remoteTasks.get(taskId) || await loadTask(taskId);
    const payload = await BusinessApi.post(`/api/tasks/${encodeURIComponent(taskId)}/${action}`, { version: current.version, ...values });
    return cacheRemote(payload.task, current);
  }

  function create(input) { return BusinessApi.post("/api/tasks", input).then((payload) => cacheRemote(payload.task)); }
  function addNote(taskId, note) { return remoteAction(taskId, "notes", { note: String(note || "").trim() }); }
  function assign(taskId, assignee, note) { return remoteAction(taskId, "assign", { assignee, note }); }
  function putOnHold(taskId, reason, note) { return remoteAction(taskId, "hold", { reason, note }); }
  function resume(taskId, note) { return remoteAction(taskId, "resume", { note }); }
  function markReportGenerated(taskId, format) { return remoteAction(taskId, "report-generated", { format }); }
  function complete(taskId, note) { return remoteAction(taskId, "complete", { note }); }
  async function updatePayment(taskId, values) {
    const error = agreedFeeError(values?.agreed);
    if (error) throw new Error(error);
    return remoteAction(taskId, "payment", values);
  }
  function close(taskId, note) { return remoteAction(taskId, "close", { note }); }
  function reopen(taskId, note) { return remoteAction(taskId, "reopen", { note }); }
  function requestReopen(taskId, note) { return remoteAction(taskId, "reopen-request", { note }); }
  function decideApproval(taskId, approvalId, decision, comment) {
    return remoteAction(taskId, "approval-decision", { approvalId, decision, comment });
  }
  function cancel(taskId, reason, note) { return remoteAction(taskId, "cancel", { reason, note }); }

  async function removeInstitutionArtifact(taskId) {
    const payload = await BusinessApi.delete(`/api/tasks/${encodeURIComponent(taskId)}/artifacts/latest`);
    return cacheRemote(payload.task);
  }

  function requiredArtifactLabel(task) {
    if (task?.reportGroup === "estimation") return "completed estimation report (XLSX, DOCX or PDF)";
    if (task?.retrospectiveReady) return "completed report (DOCX or PDF)";
    if (requiresInstitutionOfflineArtifact(task) && task.institutionCode === "KVB") return "completed KVB Excel report";
    if (requiresInstitutionOfflineArtifact(task) && task.institutionCode === "KB") return "completed Valocity DOCX or PDF report";
    return "DOCX";
  }

  function latestArtifact(task) {
    if (task?.retrospectiveReady) return task?.latestDocx || task?.latestInstitutionArtifact || task?.latestXlsx;
    if (task?.reportGroup === "estimation" || (requiresInstitutionOfflineArtifact(task) && task.institutionCode === "KVB")) return task?.latestXlsx;
    if (requiresInstitutionOfflineArtifact(task) && task.institutionCode === "KB") return task?.latestInstitutionArtifact;
    return task?.latestDocx;
  }

  function finalArtifact(task) {
    if (task?.retrospectiveReady) return task?.finalDocx || task?.finalInstitutionArtifact || task?.finalXlsx;
    if (task?.reportGroup === "estimation" || (requiresInstitutionOfflineArtifact(task) && task.institutionCode === "KVB")) return task?.finalXlsx;
    if (requiresInstitutionOfflineArtifact(task) && task.institutionCode === "KB") return task?.finalInstitutionArtifact;
    return task?.finalDocx;
  }

  function requiresInstitutionOfflineArtifact(task) { return task?.reportKey === "valuation-general" && ["KVB", "KB"].includes(task.institutionCode); }

  function hasFreshRequiredArtifact(task) {
    const artifact = latestArtifact(task);
    if (!artifact?.url || !artifact.generatedAt) return false;
    if (task.reportFresh === false) return false;
    return !task.reopenedAt || new Date(artifact.generatedAt) >= new Date(task.reopenedAt);
  }

  function reopenDeadline(task, role = window.WorkflowAccess?.currentRole?.()) {
    if (role === "employee") {
      return task?.status === "Completed" && task.completedAt
        ? ValuxTime.addWorkingDays(task.completedAt, EMPLOYEE_REOPEN_WORKING_DAYS)
        : "";
    }
    return task?.status === "Closed" && task.closedAt ? addDays(task.closedAt, REOPEN_WINDOW_DAYS) : "";
  }
  function canReopen(task, reference = ValuxTime.todayDate(), role = window.WorkflowAccess?.currentRole?.()) {
    if (role === "employee") {
      if (task?.status !== "Completed") return false;
      const deadline = localDate(reopenDeadline(task, "employee"));
      const current = ValuxTime.parseDate(ValuxTime.dateString(reference));
      if (!deadline || !current) return false;
      return current <= deadline;
    }
    if (task?.status === "Completed") return true;
    if (task?.status !== "Closed") return false;
    const deadline = localDate(reopenDeadline(task, role));
    const current = ValuxTime.parseDate(ValuxTime.dateString(reference));
    if (!deadline || !current) return false;
    return current <= deadline;
  }

  function storageStatus() {
    return window.BusinessApi && window.__VALUX_AUTH_CONTEXT__?.user
      ? { ok: true, error: null }
      : { ok: false, error: "The authenticated workflow service is unavailable. Refresh the page and sign in again." };
  }

  function query(options = {}) {
    const search = String(options.search || "").trim().toLowerCase();
    const offset = Math.max(0, Number(options.offset) || 0);
    const limit = Math.max(1, Number(options.limit) || 20);
    const payment = normalizePaymentFilter(options.payment);
    const collectionPair = Object.values(PAYMENT_STATUS_PAIRS).includes(payment);
    const collectionFilter = collectionPair || payment === FEE_RECORDED;
    const paymentStatuses = payment.split(",");
    const dateField = options.dateBasis === "status" ? STATUS_DATE_FIELDS[options.status] : "assignedDate";
    const role = window.WorkflowAccess?.currentRole();
    const self = options.assignedToMe === "1";
    const assigneeId = self ? window.__VALUX_AUTH_CONTEXT__?.user?.id : options.assigneeId;
    if (collectionFilter && role !== "father" && !(role === "employee" && self && assigneeId && payment === PAYMENT_STATUS_PAIRS.pending)) {
      throw Object.assign(new Error("Only the CEO can view firm-wide payment collections. Employees can view their own outstanding payments."), { status: 403 });
    }
    const collectionScope = collectionFilter || payment === "Overdue" || ["active", "all"].includes(options.paymentScope);
    const activeTypes = options.institutionScope === "active" || options.paymentScope === "active"
      || payment === FEE_RECORDED || (payment === PAYMENT_STATUS_PAIRS.received && options.paymentScope !== "all")
      ? new Map(window.InstitutionStore.active().map(({ code, type }) => [code, type]))
      : null;
    let tasks = all().filter((task) => {
      if (window.WorkflowAccess && !WorkflowAccess.visible(task)) return false;
      if (options.group && options.group !== "all" && task.reportGroup !== options.group) return false;
      if (["valuation", "revaluation"].includes(options.group) && options.valuationType && task.reportKey !== `valuation-${options.valuationType}`) return false;
      if (options.status && task.status !== options.status) return false;
      if (options.excludeCancelled === "1" && task.status === "Cancelled") return false;
      if ((self || assigneeId) && task.assigneeId !== assigneeId) return false;
      if (options.assignee && task.assignee !== options.assignee) return false;
      if (options.holdReason && task.holdReason !== options.holdReason) return false;
      if (collectionScope && task.status === "Cancelled") return false;
      if (activeTypes && !activeTypes.has(task.institutionCode)) return false;
      if (payment && !task.payment) return false;
      if (payment === FEE_RECORDED && task.payment.basis === null) return false;
      if (payment === "Overdue" && !task.payment.overdue) return false;
      if (payment && payment !== FEE_RECORDED && payment !== "Overdue" && !paymentStatuses.includes(task.payment.status)) return false;
      if (options.institution && task.institutionCode !== options.institution) return false;
      if (options.preparationSource && (task.preparationSource || "unknown") !== options.preparationSource) return false;
      const institutionType = activeTypes ? activeTypes.get(task.institutionCode) : task.institutionType;
      if (options.institutionType && institutionType !== options.institutionType) return false;
      if (options.period && !matchesPeriod(task, options.period, dateField, options.periodReference)) return false;
      if (search) {
        const haystack = [task.id, task.customerName, task.reportName, task.assignee, task.institutionName, task.institutionCode, task.branch, task.propertyBrief, task.status, task.holdReason, task.payment ? paymentStatusLabel(task.payment) : ""].join(" ").toLowerCase();
        if (!haystack.includes(search)) return false;
      }
      return true;
    });
    tasks.sort((left, right) => {
      const ackDiff = Number(Boolean(right.requiresAssigneeAck)) - Number(Boolean(left.requiresAssigneeAck));
      if (ackDiff) return ackDiff;
      return new Date(right.updatedAt) - new Date(left.updatedAt);
    });
    return { total: tasks.length, items: tasks.slice(offset, offset + limit), hasMore: offset + limit < tasks.length };
  }

  function summary(group = "all") {
    const tasks = all().filter((task) => (!window.WorkflowAccess || WorkflowAccess.visible(task)) && (group === "all" || task.reportGroup === group));
    const count = (status) => tasks.filter((task) => task.status === status).length;
    return {
      total: tasks.length, unassigned: count("Unassigned"), inProgress: count("In Progress"), onHold: count("On Hold"),
      awaitingReview: tasks.filter((task) => task.status === "On Hold" && task.holdReason === "Awaiting Review").length,
      completed: count("Completed"), closed: count("Closed"), cancelled: count("Cancelled"),
    };
  }

  function estimationCandidates() {
    return all().filter((task) => task.reportGroup === "estimation" && ["Completed", "Closed"].includes(task.status)
      && latestArtifact(task)?.url && task.estimationSummary?.components?.length);
  }

  async function progressReportsFor(estimationId) {
    const payload = await BusinessApi.get(`/api/estimations/${encodeURIComponent(estimationId)}/progress-reports`);
    payload.items.forEach((task) => cacheRemote(task, remoteTasks.get(task.id), true));
    return payload.items.map((task) => get(task.id));
  }

  async function eligibleEstimations(reportKey, assignedDate, options = {}) {
    const endpoint = ["revaluation", "existing-loan"].includes(reportKey) ? "/api/valuations/eligible"
      : reportKey === "valuation-general" ? "/api/valuation/estimations" : "/api/estimations/eligible";
    const payload = await BusinessApi.get(endpoint, {
      reportKey, assignedDate, search: options.search || "", institution: options.institution || "",
      status: options.status || "", period: options.period || "", periodReference: options.periodReference || "",
      offset: options.offset || 0, limit: options.limit || 20,
      purpose: reportKey === "existing-loan" ? "existing-loan" : "",
      includeLocked: ["progress", "completion"].includes(reportKey) ? "1" : "",
    });
    if (reportKey !== "valuation-general") {
      payload.items.forEach((task) => cacheRemote(task, remoteTasks.get(task.id), true));
    }
    return payload;
  }

  if (window.__VALUX_BUSINESS_CONTEXT__?.task) cacheRemote(window.__VALUX_BUSINESS_CONTEXT__.task, null, true);
  if (window.__VALUX_BUSINESS_CONTEXT__?.linkedTask) cacheRemote(window.__VALUX_BUSINESS_CONTEXT__.linkedTask, null, true);

  window.TaskStore = {
    STATUSES, STATUS_DATE_FIELDS, VALUATION_TYPES, PAYMENT_STATUS_PAIRS, FEE_RECORDED, HOLD_REASONS, CANCELLATION_REASONS, EMPLOYEES, REPORTS,
    create, get, query, summary, addNote, assign, putOnHold, resume,
    markReportGenerated, complete, updatePayment, close, reopen, requestReopen, decideApproval, cancel, removeInstitutionArtifact,
    matchesPeriod, periodBounds, dueDateRange, agreedFeeError, billingBasis, paymentSummary, paymentStatusLabel, needsPaymentFollowUp, normalizePaymentFilter, all,
    canReopen, reopenDeadline, storageStatus, requiredArtifactLabel, latestArtifact,
    finalArtifact, hasFreshRequiredArtifact, requiresInstitutionOfflineArtifact, estimationCandidates, progressReportsFor,
    loadAll, loadTask, refresh: loadTask, acceptServerTask: cacheRemote, fetchTasks, eligibleEstimations,
    ready: loadAll, remoteMode, REOPEN_WINDOW_DAYS, EMPLOYEE_REOPEN_WORKING_DAYS,
  };
})();
