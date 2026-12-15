/** Authenticated identity adapter and centralized father/employee permission policy. */
(function () {
  "use strict";

  const authenticated = window.__VALUX_AUTH_CONTEXT__?.user;
  const user = authenticated ? {
    role: authenticated.role,
    readOnly: Boolean(authenticated.readOnly),
    name: authenticated.name,
    userId: authenticated.userId,
    databaseId: authenticated.id,
    initials: authenticated.initials,
    label: authenticated.roleLabel,
    email: authenticated.email,
    reportGroups: ["valuation", "revaluation", "estimation", "progress", "completion"],
  } : null;

  function currentRole() {
    return currentUser().role;
  }

  function isReadOnly() {
    return Boolean(user?.readOnly);
  }

  function currentUser() {
    if (!user) throw new Error("Your ValuX session is not available.");
    return user;
  }

  function can(action, task) {
    const user = currentUser();
    const readOnly = Boolean(user.readOnly);
    const ownsTask = task && task.assignee === user.name;
    const canViewPayment = Boolean(task && task.payment !== null && (user.role === "father"
      || user.role === "employee" && user.databaseId && task.assigneeId === user.databaseId));
    const reportAllowed = !task || user.reportGroups.includes(task.reportGroup);
    if (!reportAllowed) return false;

    const rules = {
      viewTask: true,
      viewFinance: user.role === "father",
      viewPayment: canViewPayment,
      createTask: !readOnly,
      addNote: !readOnly && (!task || task.status !== "Cancelled"),
      updatePayment: !readOnly && canViewPayment && !["Closed", "Cancelled"].includes(task.status),
      closeTask: !readOnly && canViewPayment && task.status === "Completed",
      reopenTask: !readOnly && Boolean(task && (user.role === "father" ? window.TaskStore?.canReopen(task, undefined, "father") : ownsTask && window.TaskStore?.canReopen(task, undefined, "employee"))),
      requestReopen: !readOnly && user.role === "employee" && ownsTask && Boolean(task && task.status === "Completed" && window.TaskStore && !window.TaskStore.canReopen(task, undefined, "employee")),
      downloadFinalReport: !readOnly && Boolean(task && task.status === "Closed" && window.TaskStore?.finalArtifact(task)?.url),
      cancelTask: !readOnly && Boolean(task && (user.role === "father"
        ? !["Closed", "Cancelled"].includes(task.status)
        : user.role === "employee" && user.databaseId && task.assigneeId === user.databaseId && ["In Progress", "On Hold"].includes(task.status))),
      openReport: Boolean(task && (["Completed", "Closed"].includes(task.status) || task.assignee && ["In Progress", "On Hold"].includes(task.status) && (user.role === "father" || ownsTask))),
      assignUnassigned: !readOnly && Boolean(task && task.status === "Unassigned"),
      transferTask: !readOnly && Boolean(task && ["In Progress", "On Hold"].includes(task.status)),
      changeWorkflow: !readOnly && Boolean(task && ["In Progress", "On Hold"].includes(task.status) && (user.role === "father" || ownsTask)),
      completeTask: !readOnly && Boolean(task && task.status === "In Progress" && task.reportGeneratedAt && (user.role === "father" || ownsTask)),
    };
    return Boolean(rules[action]);
  }

  function visible(task) {
    return currentUser().reportGroups.includes(task.reportGroup);
  }

  function installIdentity() {
    if (!user) return;
    document.querySelectorAll("[data-current-user-name]").forEach((node) => { node.textContent = user.name; });
    document.querySelectorAll("[data-current-user-role]").forEach((node) => { node.textContent = user.label; });
    document.querySelectorAll("[data-current-user-initials]").forEach((node) => { node.textContent = user.initials; });
    if (window.__VALUX_AUTH_CONTEXT__?.user) window.AppShell?.updateUser?.(window.__VALUX_AUTH_CONTEXT__.user);
    document.body.dataset.role = user.role;
    document.body.dataset.readOnly = String(Boolean(user.readOnly));
    document.querySelectorAll("[data-father-only]").forEach((node) => { node.hidden = user.role !== "father"; });
    document.querySelectorAll("[data-writable-only], a[href='/tasks/new'], a[href='/tasks/new/']").forEach((node) => {
      node.hidden = Boolean(user.readOnly);
    });
  }

  window.WorkflowAccess = { currentRole, isReadOnly, currentUser, can, visible, installIdentity, installSwitcher: installIdentity };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", installIdentity);
  } else {
    installIdentity();
  }
})();
