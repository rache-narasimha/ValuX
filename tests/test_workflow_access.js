"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(
  path.join(__dirname, "..", "frontend", "assets", "js", "core", "workflow-access.js"),
  "utf8",
);

function accessFor(user, store = null) {
  const document = {
    readyState: "complete",
    body: { dataset: {} },
    querySelectorAll() { return []; },
  };
  const window = { __VALUX_AUTH_CONTEXT__: { user }, document, ...(store ? { TaskStore: store } : {}) };
  const context = { window, document, console };
  vm.runInNewContext(source, context);
  return window.WorkflowAccess;
}

const executive = accessFor({
  role: "father", name: "K. Sivaprasad", userId: "racheshiva01",
  initials: "KS", roleLabel: "CEO", email: "ceo@valux.test",
});
const employee = accessFor({
  id: "employee-database-id", role: "employee", name: "Lavakumar", userId: "lavk0401",
  initials: "L", roleLabel: "Employee", email: "employee@valux.test",
});

const assigned = { reportGroup: "valuation", assignee: "Lavakumar", assigneeId: "employee-database-id", status: "In Progress", reportGeneratedAt: "2026-10-18T00:00:00Z" };
const anotherEmployee = { ...assigned, assignee: "K. Sivaprasad", assigneeId: "ceo-database-id" };
const unassigned = { ...assigned, assignee: "", assigneeId: "", status: "Unassigned" };
const completed = { ...assigned, status: "Completed" };
const closed = { ...assigned, status: "Closed" };
const monitor = accessFor({
  role: "father", readOnly: true, name: "Rache Narasimha", userId: "rachenarasimha",
  initials: "RN", roleLabel: "Monitor", email: "monitor@valux.test",
});

assert.equal(executive.visible(assigned), true);
assert.equal(executive.isReadOnly(), false);
assert.equal(executive.visible(unassigned), true);
assert.equal(executive.can("viewFinance", assigned), true);
assert.equal(executive.can("createTask"), true);
assert.equal(executive.can("assignUnassigned", unassigned), true);

assert.equal(employee.visible(assigned), true);
assert.equal(employee.visible(anotherEmployee), true);
assert.equal(employee.visible(unassigned), true);
assert.equal(employee.can("viewTask", assigned), true);
assert.equal(employee.can("viewTask", anotherEmployee), true);
assert.equal(employee.can("viewFinance", assigned), false);
assert.equal(employee.can("viewPayment", assigned), true);
assert.equal(employee.can("viewPayment", anotherEmployee), false);
assert.equal(employee.can("viewPayment", unassigned), false);
assert.equal(employee.can("viewPayment", { ...assigned, payment: null }), false);
assert.equal(employee.can("updatePayment", assigned), true);
assert.equal(employee.can("updatePayment", anotherEmployee), false);
assert.equal(employee.can("updatePayment", unassigned), false);
assert.equal(employee.can("closeTask", { ...anotherEmployee, status: "Completed" }), false);
assert.equal(employee.can("createTask"), true);
assert.equal(employee.can("assignUnassigned", unassigned), true);
assert.equal(employee.can("transferTask", assigned), true);
assert.equal(employee.can("changeWorkflow", assigned), true);
assert.equal(employee.can("changeWorkflow", anotherEmployee), false);
assert.equal(employee.can("completeTask", assigned), true);
assert.equal(employee.can("closeTask", completed), true);
assert.equal(employee.can("updatePayment", completed), true);
assert.equal(employee.can("updatePayment", closed), false);
assert.equal(employee.can("cancelTask", assigned), true);
assert.equal(employee.can("cancelTask", { ...assigned, status: "On Hold" }), true);
assert.equal(employee.can("cancelTask", anotherEmployee), false);
assert.equal(employee.can("cancelTask", completed), false);
assert.equal(employee.can("cancelTask", closed), false);
assert.equal(employee.can("reopenTask", closed), false);
for (const terminal of [completed, closed, {...completed, assignee: "K. Sivaprasad"}]) {
  assert.equal(employee.can("openReport", terminal), true);
  assert.equal(executive.can("openReport", terminal), true);
  assert.equal(employee.can("changeWorkflow", terminal), false);
  assert.equal(employee.can("completeTask", terminal), false);
}
assert.equal(employee.can("openReport", {...assigned, status: "Cancelled"}), false);
assert.equal(employee.can("openReport", anotherEmployee), false);

assert.equal(monitor.isReadOnly(), true);
assert.equal(monitor.visible(assigned), true);
assert.equal(monitor.visible(unassigned), true);
assert.equal(monitor.can("viewTask", assigned), true);
assert.equal(monitor.can("viewFinance", assigned), true);
assert.equal(monitor.can("viewPayment", assigned), true);
assert.equal(monitor.can("openReport", assigned), true);
assert.equal(monitor.can("openReport", completed), true);
assert.equal(monitor.can("openReport", closed), true);
assert.equal(monitor.can("createTask"), false);
assert.equal(monitor.can("addNote", assigned), false);
assert.equal(monitor.can("updatePayment", assigned), false);
assert.equal(monitor.can("assignUnassigned", unassigned), false);
assert.equal(monitor.can("transferTask", assigned), false);
assert.equal(monitor.can("changeWorkflow", assigned), false);
assert.equal(monitor.can("completeTask", assigned), false);
assert.equal(monitor.can("closeTask", completed), false);
assert.equal(monitor.can("cancelTask", assigned), false);
assert.equal(monitor.can("reopenTask", closed), false);
assert.equal(monitor.can("requestReopen", completed), false);
assert.equal(monitor.can("downloadFinalReport", closed), false);

const reopenStore = {
  finalArtifact: (task) => (task.status === "Closed" ? { url: "/api/tasks/T-1/artifacts/A-1/download" } : null),
  canReopen(task, _ref, role) {
    if (role === "employee") return task.status === "Completed" && !task.expiredForEmployee;
    return task.status === "Completed" || (task.status === "Closed" && !task.expiredForCeo);
  },
};
const monWithStore = accessFor({
  role: "father", readOnly: true, name: "Rache Narasimha", userId: "rachenarasimha",
  initials: "RN", roleLabel: "Monitor", email: "monitor@valux.test",
}, reopenStore);
assert.equal(monWithStore.can("downloadFinalReport", closed), true);
assert.equal(monWithStore.can("closeTask", completed), false);
const empWithStore = accessFor({
  role: "employee", name: "Lavakumar", userId: "lavk0401",
  initials: "L", roleLabel: "Employee", email: "employee@valux.test",
}, reopenStore);
const empExpired = { ...completed, expiredForEmployee: true };
assert.equal(empWithStore.can("reopenTask", completed), true);
assert.equal(empWithStore.can("requestReopen", completed), false);
assert.equal(empWithStore.can("reopenTask", empExpired), false);
assert.equal(empWithStore.can("requestReopen", empExpired), true);
assert.equal(empWithStore.can("reopenTask", closed), false);
assert.equal(empWithStore.can("requestReopen", closed), false);
assert.equal(empWithStore.can("reopenTask", { ...completed, assignee: "K. Sivaprasad" }), false);
assert.equal(empWithStore.can("requestReopen", { ...empExpired, assignee: "K. Sivaprasad" }), false);

console.log("PASS: CEO, Monitor, and employee workflow permissions remain distinct");
