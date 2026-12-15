/** Request lists, confirmation, and decisions in the shared ValuX workspace. */
(function () {
  "use strict";

  const user = WorkflowAccess.currentUser();
  if (user.readOnly) { location.replace("/"); return; }

  const ceo = user.role === "father";
  const pageTitle = ceo ? "My Approvals" : "My Requests";
  const params = new URLSearchParams(location.search);
  const selected = params.get("request");
  const views = ceo ? {
    pending: ["Pending", "No approvals awaiting review", "New requests will appear here."],
    reviewed: ["Reviewed", "No decisions yet", "Approved and rejected requests will appear here."],
  } : {
    attention: ["Needs your action", "You're all caught up", "New decisions and assignments you can continue will appear here."],
    waiting: ["Awaiting approval", "No requests awaiting approval", ""],
    history: ["History", "No past requests", "Decisions and assignments created from your requests will appear here."],
  };
  const requestedGroup = params.get("group");
  const group = Object.hasOwn(views, requestedGroup) || (!ceo && requestedGroup === "ready")
    ? requestedGroup : ceo ? "pending" : "attention";
  const list = document.getElementById("request-list");
  const filters = document.getElementById("request-filters");
  const more = document.getElementById("request-more");
  const error = document.getElementById("request-error");
  const confirmation = document.getElementById("request-confirmation");
  let offset = 0;
  let awaiting = false;
  let loading = false;
  let lastPage = "";
  let announcedDecision = false;

  function element(tag, text = "", className = "") {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function link(label, url, className = "") {
    const node = element("a", label, className);
    node.href = url;
    return node;
  }

  function sourceLink(request, label) {
    return link(label, "/tasks/detail?" + new URLSearchParams({ id: request.taskId }) + "#open-report", "quiet-link");
  }

  function showConfirmation(title, message) {
    confirmation.replaceChildren(element("strong", title), element("p", message));
    confirmation.hidden = false;
  }

  function statusBadge(request) {
    const tone = request.status === "pending" ? "waiting"
      : request.status === "rejected" || request.blocked && !request.used ? "stopped" : "approved";
    return element("span", ApprovalRouting.stateLabel(request), "request-status request-status-" + tone);
  }

  function customer(request) {
    return request.assignment?.customerName || request.customer;
  }

  function employeeAction(request) {
    if (request.resultTask) return "Open assignment";
    if (request.status === "approved" && request.kind === "reopen") return "Open reopened task";
    if (request.status === "approved" && !request.used && !request.blocked) return "Continue assignment";
    return request.status === "rejected" ? "View decision" : "View request";
  }

  function row(request) {
    const item = element("article", "", "request-row");
    const identity = element("div", "", "request-identity");
    identity.append(element("h2", customer(request)), element("p", request.label), sourceLink(request, request.taskId));
    const dates = element("div", "", "request-row-meta");
    const date = request.status === "pending" ? request.createdAt : request.changedAt;
    const submitted = element("time", ValuxTime.formatDate(date));
    submitted.dateTime = date;
    dates.append(statusBadge(request), submitted);
    if (ceo && request.requester) dates.append(element("span", request.requester));
    const action = ceo ? request.kind === "review" ? "Open task" : request.status === "pending" ? "Review request" : "View decision"
      : employeeAction(request);
    const primary = (ceo && request.status === "pending")
      || (!ceo && request.status === "approved" && !request.blocked && (!request.used || request.kind === "reopen"));
    item.append(identity, dates, link(action, ApprovalRouting.destination(request, ceo), "button-link " + (primary ? "primary" : "secondary")));
    return item;
  }

  function note(title, value, className = "") {
    const section = element("section", "", "request-note " + className);
    section.append(element("h3", title), element("p", value));
    return section;
  }

  function inlineForm(host, labelText, buttons, submit) {
    const form = element("form", "", "stack-form request-form");
    const label = element("label", labelText);
    const field = element("textarea");
    field.required = true;
    field.rows = 3;
    label.append(field);
    const feedback = element("p", "", "request-error");
    feedback.setAttribute("role", "alert");
    feedback.hidden = true;
    const actions = element("div", "", "request-actions");
    for (const [value, text, style] of buttons) {
      const button = element("button", text, style);
      button.type = "submit";
      button.value = value;
      actions.append(button);
    }
    form.append(label, feedback, actions);
    host.append(form);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const reason = field.value.trim();
      feedback.hidden = true;
      if (!reason) {
        feedback.textContent = "Enter " + (ceo ? "a decision comment." : "a revised reason.");
        feedback.hidden = false;
        field.focus();
        return;
      }
      for (const button of actions.children) button.disabled = true;
      try {
        await submit(reason, event.submitter.value);
      } catch (exception) {
        feedback.textContent = exception.message;
        feedback.hidden = false;
        for (const button of actions.children) button.disabled = false;
      }
    });
  }

  function detail(request) {
    const section = element("article", "", "request-detail");
    const header = element("div", "", "request-detail-heading");
    const identity = element("div");
    const role = request.requester ? request.requester + " · " : "";
    identity.append(element("p", request.label, "request-kind"), element("h2", customer(request)),
      element("p", role + "Submitted " + ValuxTime.formatDate(request.createdAt), "request-meta"));
    header.append(identity, statusBadge(request));

    const source = element("div", "", "request-source");
    source.append(element("span", "Source report", "request-kind"), sourceLink(request, request.taskId));
    section.append(header, source, note("Request reason", request.reason));
    if (request.assignment) {
      const details = element("dl", "", "request-fields");
      const draft = request.assignment;
      for (const [label, value] of [
        ["Institution / branch", [draft.institutionCode, draft.branch].filter(Boolean).join(" · ")],
        ["Property", draft.propertyBrief], ["Assigned date", draft.assignedDate && ValuxTime.formatDate(draft.assignedDate)],
        ["Due date", draft.dueDate && ValuxTime.formatDate(draft.dueDate)], ["Work note", draft.initialNote],
      ]) {
        if (!value) continue;
        const field = element("div", "", label === "Property" ? "request-field-wide" : "");
        field.append(element("dt", label), element("dd", value));
        details.append(field);
      }
      if (details.childElementCount) section.append(details);
    }
    if (request.comment) section.append(note("CEO comment", request.comment, "request-decision-note"));
    if (request.blocked && !request.used) {
      section.append(note("Estimate locked", "A Completion report has been completed for this estimate."));
    }
    if (ceo && request.status === "pending") {
      inlineForm(section, "Decision comment", [["rejected", "Reject", "secondary request-reject"], ["approved", "Approve", "primary"]],
        async (comment, decision) => {
          await TaskStore.loadTask(request.taskId);
          await TaskStore.decideApproval(request.taskId, request.id, decision, comment);
          announcedDecision = true;
          showConfirmation(decision === "approved" ? "Request approved" : "Request rejected", "The employee can see your decision in My Requests.");
          const updated = { ...request, status: decision, comment };
          list.replaceChildren(detail(updated));
          confirmation.tabIndex = -1;
          confirmation.focus();
          window.dispatchEvent(new Event("sln:approvals-changed"));
        });
    } else if (!ceo && request.status === "rejected" && !request.blocked) {
      inlineForm(section, "Revised reason", [["resubmit", "Send revised request", "primary"]], async (reason) => {
        const result = await BusinessApi.post("/api/approvals", { ...request.assignment, kind: request.kind, taskId: request.taskId, reason });
        location.replace("/requests?" + new URLSearchParams({ request: result.id, sent: "1" }));
      });
    } else if (!ceo && ApprovalRouting.destination(request, false) !== ApprovalRouting.detail(request)) {
      const actions = element("div", "", "request-actions");
      actions.append(link(employeeAction(request), ApprovalRouting.destination(request, false), "button-link primary"));
      section.append(actions);
    }
    return section;
  }

  function emptyState(title, message) {
    const panel = element("div", "", "request-empty");
    const icon = element("span", "", "request-empty-icon");
    icon.innerHTML = AppShell.icons[ceo ? "approvals" : "requests"];
    panel.append(icon, element("h2", title));
    if (message) panel.append(element("p", message));
    return panel;
  }

  async function load({ append = false, quiet = false } = {}) {
    if (loading) return;
    loading = true;
    more.disabled = true;
    if (!quiet) list.setAttribute("aria-busy", "true");
    try {
      const data = await BusinessApi.get("/api/approvals", selected ? { request: selected } : { group, offset: append ? offset : 0 });
      const snapshot = JSON.stringify(data.items);
      error.hidden = true;
      more.hidden = !data.hasMore;
      if (!append && snapshot === lastPage) return;
      if (!append) list.replaceChildren();
      if (append) offset += data.items.length;
      else { offset = data.items.length; lastPage = snapshot; }
      if (selected && data.items.length) {
        const request = data.items[0];
        awaiting = request.status === "pending";
        if (!announcedDecision) confirmation.hidden = true;
        if (!ceo && awaiting && params.has("sent")) {
          showConfirmation("Request sent", request.kind === "reopen"
            ? "The CEO will review your request. This task remains completed until it is reopened."
            : "The CEO will review your request. If approved, you can return here to continue the saved assignment.");
        }
        list.append(detail(request));
        if (!ceo && !awaiting && !request.seen) {
          // Keep the decision visible even if acknowledging it fails.
          BusinessApi.post("/api/approvals/seen", { id: request.id })
            .then(() => window.dispatchEvent(new Event("sln:approvals-changed")))
            .catch(() => {});
        }
      } else if (data.items.length) {
        list.append(...data.items.map(row));
      } else if (!append) {
        const [title, message] = selected ? ["This request is unavailable", "Return to the list to view other requests."]
          : (views[group] || ["", "No assignments ready to continue", "Approved assignments will appear here."]).slice(1);
        list.append(emptyState(title, message));
      }
    } catch (exception) {
      if (!quiet) {
        error.textContent = exception.message;
        error.hidden = false;
      }
    } finally {
      list.setAttribute("aria-busy", "false");
      more.disabled = false;
      loading = false;
    }
  }

  document.title = pageTitle + " · SLN Property Reports";
  document.getElementById("requests-title").textContent = selected ? (ceo ? "Review request" : "Request details") : pageTitle;
  document.getElementById("requests-description").textContent = selected ? "" : ceo
    ? "Review employee requests and find previous decisions."
    : "Track your requests, read decisions and continue approved work.";
  if (selected) {
    const back = document.getElementById("request-back");
    back.textContent = "← " + pageTitle;
    back.hidden = false;
    filters.hidden = true;
  } else {
    for (const [key, [label]] of Object.entries(views)) {
      const tab = link(label, "/requests?group=" + key);
      if (key === group || key === "attention" && group === "ready") tab.setAttribute("aria-current", "page");
      filters.append(tab);
    }
  }

  function refresh() {
    const firstPage = !selected && offset <= 20 && (group === "pending" || group === "attention");
    if (!document.hidden && ((!ceo && awaiting) || firstPage)) load({ quiet: true });
  }
  document.addEventListener("visibilitychange", refresh);
  window.addEventListener("focus", refresh);
  setInterval(refresh, 300000);
  more.onclick = () => load({ append: true });
  load();
})();
