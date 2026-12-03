/** Number verification and assignment alert toggle for the signed-in user's WhatsApp contact. */
(function () {
  "use strict";
  const get = id => document.getElementById(id);
  const panel = get("whatsapp-settings");
  const numberForm = get("whatsapp-number-form");
  const verifyForm = get("whatsapp-verify-form");
  const alertsRow = get("whatsapp-alerts-row");
  const alertsToggle = get("whatsapp-alerts-toggle");
  const alertsState = get("whatsapp-alerts-state");
  const change = get("whatsapp-change");
  const message = get("whatsapp-message");
  const endpoint = "/api/auth/whatsapp";
  let busy = false;

  function describe(state) {
    panel.hidden = !state.enabled;
    if (!state.enabled) return;
    const verified = state.verified
      ? `Verified number ending ${state.ending}.`
      : "No WhatsApp number verified.";
    get("whatsapp-status").textContent = state.pendingEnding
      ? `${verified} Enter the code sent to the number ending ${state.pendingEnding}.` : verified;
    const alertsOn = Boolean(state.alerts);
    alertsRow.hidden = !state.verified;
    alertsToggle.setAttribute("aria-checked", String(alertsOn));
    alertsState.textContent = alertsOn ? "On" : "Off";
    change.textContent = state.pendingEnding ? "Request another code" : state.verified ? "Change number" : "Verify number";
    verifyForm.hidden = !state.pendingEnding;
    numberForm.hidden = true;
  }

  function showMessage(text, error = false) {
    message.textContent = text;
    message.classList.toggle("error", error);
  }

  async function action(callback) {
    if (busy) return;
    busy = true;
    const buttons = [...panel.querySelectorAll("button")];
    buttons.forEach(button => { button.disabled = true; });
    showMessage("");
    try { await callback(); }
    catch (error) { showMessage(error.message, true); }
    finally {
      busy = false;
      buttons.forEach(button => { button.disabled = false; });
    }
  }

  change.addEventListener("click", () => {
    verifyForm.hidden = true;
    numberForm.hidden = false;
    if (!numberForm.elements.number.value.trim()) numberForm.elements.number.value = "+91";
    numberForm.elements.number.focus();
  });

  numberForm.addEventListener("submit", event => {
    event.preventDefault();
    const values = new FormData(numberForm);
    action(async () => {
      const result = await BusinessApi.post(endpoint + "/start", {
        number: values.get("number"), authenticator: values.get("authenticator"), requestCode: true,
      });
      numberForm.reset();
      describe(await BusinessApi.get(endpoint));
      showMessage(result.uncertain ? "If the code arrives, enter it below." : "Verification code sent.");
      verifyForm.elements.code.focus();
    });
  });

  verifyForm.addEventListener("submit", event => {
    event.preventDefault();
    action(async () => {
      await BusinessApi.post(endpoint + "/confirm", { code: new FormData(verifyForm).get("code") });
      verifyForm.reset();
      describe(await BusinessApi.get(endpoint));
      showMessage("WhatsApp number verified. Assignment alerts are on.");
    });
  });

  alertsToggle.addEventListener("click", () => action(async () => {
    const enable = alertsToggle.getAttribute("aria-checked") !== "true";
    await BusinessApi.post(endpoint + (enable ? "/opt-in" : "/opt-out"), {});
    describe(await BusinessApi.get(endpoint));
    showMessage(enable ? "WhatsApp assignment alerts are on." : "WhatsApp assignment alerts are off.");
  }));

  BusinessApi.get(endpoint).then(describe).catch(() => {
    // Keep the existing profile usable if this optional service is unavailable.
  });
})();
