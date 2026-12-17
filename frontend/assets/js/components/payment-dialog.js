/** Reusable completed-task payment editor and close-request dialog. */
(function () {
  "use strict";

  let activeTaskId = "";
  let saving = false;

  function modal() {
    let element = document.getElementById("shared-payment-modal");
    if (!element) {
      const host = document.createElement("div");
      document.body.append(host);
      ValuxUI.paintPaymentDialog(host);
      element = document.getElementById("shared-payment-modal");
      bindModal(element);
    }
    return element;
  }

  function values() {
    return {
      estimated: NumericEntry.read(document.getElementById("shared-payment-estimated")),
      agreed: NumericEntry.read(document.getElementById("shared-payment-agreed")),
      received: NumericEntry.read(document.getElementById("shared-payment-received")),
      dueDate: document.getElementById("shared-payment-due").value,
      note: document.getElementById("shared-payment-note").value,
    };
  }

  function refreshSummary() {
    const task = TaskStore.get(activeTaskId);
    if (!task) return;
    const draft = values();
    const feeError = TaskStore.agreedFeeError(draft.agreed);
    const summary = feeError ? null : TaskStore.paymentSummary({ ...task, payment: { ...task.payment, ...draft } });
    document.getElementById("shared-payment-outstanding").textContent = summary?.outstanding == null ? "N/A" : WorkflowUI.currency(summary.outstanding);
    document.getElementById("shared-payment-state").textContent = summary ? TaskStore.paymentStatusLabel(summary) : "Check agreed fee";
    const close = document.getElementById("shared-close-request");
    close.disabled = saving || task.status !== "Completed" || summary?.status !== "Fully Received" || summary?.outstanding !== 0;
    const reason = feeError || (task.status !== "Completed"
      ? "Complete the report task to enable closing."
      : summary.outstanding === null
        ? "Enter the agreed or estimated fee before closing."
        : summary.outstanding !== 0
          ? "Settle the outstanding payment before closing."
          : "Payment is settled; the request can be closed.");
    document.getElementById("shared-close-reason").textContent = reason;
    close.parentElement.title = reason;
    const warning = document.getElementById("shared-payment-warning");
    warning.hidden = !summary?.outsideStandard;
    warning.textContent = summary?.outsideStandard ? "This due date is beyond the standard seven-day period after completion." : "";
  }

  function close() {
    modal().hidden = true;
    document.body.classList.remove("modal-open");
    activeTaskId = "";
  }

  function notify() {
    window.dispatchEvent(new CustomEvent("sln:payment-updated"));
  }

  function showError(error) {
    const output = document.getElementById("shared-payment-error");
    output.textContent = error.message || String(error);
    output.hidden = false;
  }

  function bindModal(element) {
    const form = element.querySelector("#shared-payment-form");
    const saveButton = form.querySelector("button[type=submit]");
    const closeButton = form.querySelector("#shared-close-request");
    const dismissButtons = element.querySelectorAll("[data-close-shared-payment]");
    dismissButtons.forEach((button) => button.addEventListener("click", () => { if (!saving) close(); }));
    element.addEventListener("click", (event) => { if (!saving && event.target === element) close(); });
    ["shared-payment-estimated", "shared-payment-agreed", "shared-payment-received", "shared-payment-due"].forEach((id) => document.getElementById(id).addEventListener("input", refreshSummary));
    async function submit(closeRequest) {
      if (saving || !activeTaskId || !form.reportValidity()) return;
      const taskId = activeTaskId;
      saving = true;
      form.setAttribute("aria-busy", "true");
      saveButton.disabled = closeButton.disabled = true;
      dismissButtons.forEach((button) => { button.disabled = true; });
      try {
        await TaskStore.updatePayment(taskId, values());
        if (closeRequest) {
          await TaskStore.close(taskId, "Payment settled and request closed.");
          window.location.replace("/");
        } else {
          close();
          notify();
        }
      } catch (error) {
        showError(error);
      } finally {
        saving = false;
        form.removeAttribute("aria-busy");
        saveButton.disabled = false;
        dismissButtons.forEach((button) => { button.disabled = false; });
        refreshSummary();
      }
    }
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      submit(false);
    });
    closeButton.addEventListener("click", () => submit(true));
  }

  function open(taskId) {
    if (saving) return;
    const task = TaskStore.get(taskId);
    if (!task || !WorkflowAccess.can("updatePayment", task)) return;
    activeTaskId = task.id;
    const element = modal();
    document.getElementById("shared-payment-task").textContent = `${task.id} · ${task.reportName}`;
    for (const key of ["estimated", "agreed", "received"]) {
      const input = document.getElementById(`shared-payment-${key}`);
      NumericEntry.reset(input);
      input.value = task.payment[key] ?? "";
    }
    document.getElementById("shared-payment-due").value = task.payment.dueDate || "";
    document.getElementById("shared-payment-note").value = "";
    document.getElementById("shared-payment-error").hidden = true;
    refreshSummary();
    element.hidden = false;
    document.body.classList.add("modal-open");
  }

  document.addEventListener("click", (event) => {
    const trigger = event.target.closest("[data-payment-task]");
    if (!trigger) return;
    event.preventDefault();
    event.stopPropagation();
    open(trigger.dataset.paymentTask);
  });

  window.PaymentDialog = { open, close };
})();
