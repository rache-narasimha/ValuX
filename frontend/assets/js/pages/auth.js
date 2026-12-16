/** ValuX login, account activation, MFA, and recovery experience. */
(function () {
  "use strict";

  const card = document.getElementById("auth-card");
  const RECOVERY_STORAGE = "valux.activation.recovery-codes";
  let csrf = "";
  let context = null;
  let busy = false;

  function escape(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
  }

  function safeDestination() {
    const value = new URLSearchParams(location.search).get("next") || "/";
    if (!value.startsWith("/") || value.startsWith("//")) return "/";
    try {
      const destination = new URL(value, location.origin);
      if (destination.origin === location.origin && !destination.pathname.startsWith("/auth")) {
        return destination.href;
      }
    } catch (_error) {
      // Invalid destinations fall back to the dashboard.
    }
    return "/";
  }

  function timeGreeting(now = new Date()) {
    const hour = now.getHours();
    if (hour >= 5 && hour < 12) return "Hello, Good morning.";
    if (hour >= 12 && hour < 17) return "Hello, Good afternoon.";
    return "Hello, Good evening.";
  }

  function head(title, description, mark = "VX") {
    if (mark === "VX") {
      return `<div class="auth-card-head auth-card-head-brand">
        <div class="auth-card-brand" aria-hidden="true">
          <span class="valux-lettermark"><img src="/assets/images/valux-monogram.png" alt="" /></span>
          <strong>Valu<span>X</span></strong>
        </div>
        <h2>${escape(title)}</h2>
        <p>${escape(description)}</p>
      </div>`;
    }
    return `<div class="auth-card-head"><span class="step-mark">${escape(mark)}</span><h2>${escape(title)}</h2><p>${escape(description)}</p></div>`;
  }

  function message(text, kind = "") {
    return text ? `<p class="auth-message ${kind}" role="status">${escape(text)}</p>` : "";
  }

  function render(html) {
    card.innerHTML = html;
    card.querySelector("input")?.focus();
  }

  async function request(path, payload = {}) {
    const response = await fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify(payload),
    });
    const result = await response.json().catch(() => ({ ok: false, error: "The server returned an invalid response." }));
    if (!response.ok || result.ok === false) throw new Error(result.error || "The request could not be completed.");
    return result;
  }

  async function submit(form, action) {
    if (busy) return;
    busy = true;
    form.querySelectorAll("button").forEach((button) => { button.disabled = true; });
    try {
      await action();
    } catch (error) {
      const target = form.querySelector("[data-form-message]");
      if (target) target.outerHTML = message(error.message, "error").replace("<p ", '<p data-form-message ');
      else form.insertAdjacentHTML("afterbegin", message(error.message, "error").replace("<p ", '<p data-form-message '));
    } finally {
      busy = false;
      form.querySelectorAll("button").forEach((button) => { button.disabled = false; });
    }
  }

  function loginView(note = "") {
    const label = context?.mobileSignInEnabled ? "Email, User ID or verified mobile number" : "Email or User ID";
    const placeholder = context?.mobileSignInEnabled ? "Include the country code for mobile numbers" : "Enter your email or User ID";
    render(`${head(timeGreeting(), "Sign in to access your role-based dashboard tools.", "VX")}
      ${message(note, note ? "success" : "")}
      <form class="auth-form" id="login-form">
        <span data-form-message></span>
        <div class="auth-field"><label for="identifier">${label}</label><input id="identifier" name="identifier" autocomplete="username" required placeholder="${placeholder}" /></div>
        <div class="auth-field"><label for="password">Password</label><input id="password" name="password" type="password" autocomplete="current-password" required placeholder="Enter your password" /></div>
        <div class="auth-form-row"><button class="auth-link" id="forgot-link" type="button">Forgot password?</button></div>
        <button class="auth-primary" type="submit">Sign in securely</button>
      </form>`);
    document.getElementById("forgot-link").addEventListener("click", forgotView);
    document.getElementById("login-form").addEventListener("submit", (event) => {
      event.preventDefault();
      submit(event.currentTarget, async () => {
        const form = new FormData(event.currentTarget);
        const result = await request("/api/auth/login", { identifier: form.get("identifier"), password: form.get("password") });
        context = {
          ...context,
          user: result.user,
          next: result.next,
          invitedEmail: result.invitedEmail || null,
          canConfirmInvitedEmail: Boolean(result.canConfirmInvitedEmail),
        };
        routeStep(result.next);
      });
    });
  }

  function changePasswordView() {
    render(`${head("Secure your account", "Replace the one-time activation password before continuing.", "1")}
      <form class="auth-form" id="password-form">
        <span data-form-message></span>
        <div class="auth-field"><label for="new-password">New password</label><input id="new-password" name="password" type="password" autocomplete="new-password" required minlength="12" maxlength="128" /><small>12–128 characters with uppercase, lowercase, a number and a symbol. Your last 5 passwords cannot be reused.</small></div>
        <div class="auth-field"><label for="confirm-password">Confirm new password</label><input id="confirm-password" name="confirm" type="password" autocomplete="new-password" required /></div>
        <button class="auth-primary" type="submit">Set password and continue</button>
      </form>`);
    document.getElementById("password-form").addEventListener("submit", (event) => {
      event.preventDefault();
      submit(event.currentTarget, async () => {
        const form = new FormData(event.currentTarget);
        if (form.get("password") !== form.get("confirm")) throw new Error("The two passwords do not match.");
        const result = await request("/api/auth/change-password", { password: form.get("password") });
        routeStep(result.next);
      });
    });
  }

  async function mfaSetupView() {
    render(`<div class="auth-loading"><span></span><strong>Preparing authenticator setup…</strong></div>`);
    try {
      const setup = await request("/api/auth/mfa/setup");
      render(`${head("Add an authenticator", "Scan this QR code with Google Authenticator, Microsoft Authenticator or another TOTP app.", "2")}
        <div class="mfa-setup"><img src="${setup.qr}" alt="Authenticator QR code" /><div><p class="auth-note">If scanning is unavailable, enter this setup key manually:</p><p class="mfa-secret">${escape(setup.secret)}</p></div></div>
        <form class="auth-form" id="mfa-enroll-form">
          <span data-form-message></span>
          <div class="auth-field"><label for="mfa-code">6-digit authenticator code</label><input id="mfa-code" name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required placeholder="000000" /></div>
          <button class="auth-primary" type="submit">Verify authenticator</button>
        </form>`);
      document.getElementById("mfa-enroll-form").addEventListener("submit", (event) => {
        event.preventDefault();
        submit(event.currentTarget, async () => {
          const result = await request("/api/auth/mfa/enroll", { code: new FormData(event.currentTarget).get("code") });
          sessionStorage.setItem(RECOVERY_STORAGE, JSON.stringify(result.recoveryCodes));
          recoveryCodesView(result.recoveryCodes);
        });
      });
    } catch (error) {
      loginView(error.message);
    }
  }

  function recoveryCodesView(codes) {
    const available = Array.isArray(codes) && codes.length;
    render(`${head("Save your recovery codes", "Each code can restore authenticator access once. They will not be shown again.", "3")}
      ${available ? `<div class="recovery-grid">${codes.map((code) => `<span>${escape(code)}</span>`).join("")}</div>` : message("Recovery codes were already generated. Return to the same browser session or contact the account operator if you did not save them.", "error")}
      <form class="auth-form" id="codes-form">
        <label class="auth-note"><input type="checkbox" name="saved" required /> I saved these codes somewhere private and safe.</label>
        <button class="auth-primary" type="submit" ${available ? "" : "disabled"}>Continue to email verification</button>
      </form>`);
    document.getElementById("codes-form").addEventListener("submit", (event) => {
      event.preventDefault();
      submit(event.currentTarget, async () => {
        const result = await request("/api/auth/mfa/recovery-codes/confirm");
        sessionStorage.removeItem(RECOVERY_STORAGE);
        if (result.next === "complete") location.assign(safeDestination());
        else routeStep(result.next);
      });
    });
  }

  function emailSetupView(customMode = false) {
    const invitedEmail = context?.invitedEmail || "";
    const canConfirm = Boolean(!customMode && context?.canConfirmInvitedEmail && invitedEmail);
    const purposeBox = `<div class="auth-email-purpose"><strong>This email will be used for:</strong><ul><li>Sign-in &amp; password recovery</li><li>Completed report emails &amp; work alerts</li></ul></div>`;
    if (canConfirm) {
      render(`${head("Confirm your email", "We sent your setup password to:", "4")}
        <form class="auth-form" id="invited-email-form">
          <span data-form-message></span>
          <div class="auth-email-callout">${escape(invitedEmail)}</div>
          ${purposeBox}
          <button class="auth-primary" type="submit">Continue with ${escape(invitedEmail)}</button>
          <button class="auth-secondary" id="use-different-email" type="button">Use a different email</button>
        </form>`);
      document.getElementById("use-different-email").addEventListener("click", () => emailSetupView(true));
      document.getElementById("invited-email-form").addEventListener("submit", (event) => {
        event.preventDefault();
        submit(event.currentTarget, async () => {
          const result = await request("/api/auth/email", { useInvited: true });
          context = { ...context, user: result.user, invitedEmail: null, canConfirmInvitedEmail: false };
          if (result.signedIn) location.assign(safeDestination());
          else routeStep(result.next);
        });
      });
      return;
    }
    const prefill = !customMode ? escape(invitedEmail) : "";
    render(`${head("Set your primary email", "Keep your invite email or enter a preferred address.", "4")}
      <form class="auth-form" id="email-form">
        <span data-form-message></span>
        <div class="auth-field"><label for="recovery-email">Email address</label><input id="recovery-email" name="email" type="email" autocomplete="email" required placeholder="you@example.com" value="${prefill}" /></div>
        ${purposeBox}
        <button class="auth-primary" type="submit">Send verification link</button>
        ${context?.canConfirmInvitedEmail && invitedEmail ? `<button class="auth-link" id="back-to-invited-email" type="button">Use ${escape(invitedEmail)} instead</button>` : ""}
      </form>`);
    document.getElementById("back-to-invited-email")?.addEventListener("click", () => emailSetupView(false));
    document.getElementById("email-form").addEventListener("submit", (event) => {
      event.preventDefault();
      submit(event.currentTarget, async () => {
        const result = await request("/api/auth/email", { email: new FormData(event.currentTarget).get("email") });
        context.pendingEmail = result.email;
        emailVerifyView(result.email, "Verification email sent.");
      });
    });
  }

  function emailVerifyView(email, note = "") {
    render(`${head("Check your email", "Open the ValuX verification link to complete activation.", "5")}
      ${message(note, "success")}
      <p class="auth-note">We sent a single-use verification link to <strong>${escape(email || "your email address")}</strong>. The link expires in 24 hours.</p>
      <div class="auth-form" style="margin-top:18px"><button class="auth-secondary" id="resend-email" type="button">Resend verification email</button><button class="auth-link" id="change-email" type="button">Use a different email</button></div>`);
    document.getElementById("resend-email").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const result = await request("/api/auth/email/resend");
        emailVerifyView(email, result.message);
      } catch (error) {
        emailVerifyView(email, error.message);
      }
    });
    document.getElementById("change-email").addEventListener("click", () => emailSetupView(true));
  }

  function mfaLoginView(recovery = false) {
    render(`${head(recovery ? "Use a recovery code" : "Verify it’s you", recovery ? "Enter one unused recovery code. You will then set up a new authenticator." : "Enter the current code from your authenticator app.", recovery ? "RC" : "MFA")}
      <form class="auth-form" id="mfa-login-form">
        <span data-form-message></span>
        <div class="auth-field"><label for="login-code">${recovery ? "Recovery code" : "6-digit authenticator code"}</label><input id="login-code" name="code" ${recovery ? "" : 'inputmode="numeric" pattern="[0-9]{6}" maxlength="6"'} autocomplete="one-time-code" required /></div>
        <button class="auth-primary" type="submit">${recovery ? "Reset authenticator" : "Continue to workspace"}</button>
        <button class="auth-link" id="switch-mfa-mode" type="button">${recovery ? "Use authenticator instead" : "I cannot access my authenticator"}</button>
      </form>`);
    document.getElementById("switch-mfa-mode").addEventListener("click", () => mfaLoginView(!recovery));
    document.getElementById("mfa-login-form").addEventListener("submit", (event) => {
      event.preventDefault();
      submit(event.currentTarget, async () => {
        const endpoint = recovery ? "/api/auth/mfa/recover" : "/api/auth/mfa/verify";
        const result = await request(endpoint, { code: new FormData(event.currentTarget).get("code") });
        if (result.next === "complete") location.assign(safeDestination());
        else routeStep(result.next);
      });
    });
  }

  function forgotView() {
    render(`${head("Reset your password", "Enter your User ID or verified recovery email.", "?")}
      <form class="auth-form" id="forgot-form">
        <span data-form-message></span>
        <div class="auth-field"><label for="recovery-identifier">Email or User ID</label><input id="recovery-identifier" name="identifier" autocomplete="username" required /></div>
        <button class="auth-primary" type="submit">Send reset link</button>
        <button class="auth-link" id="back-login" type="button">Return to sign in</button>
      </form>`);
    document.getElementById("back-login").addEventListener("click", () => loginView());
    document.getElementById("forgot-form").addEventListener("submit", (event) => {
      event.preventDefault();
      submit(event.currentTarget, async () => {
        const result = await request("/api/auth/forgot-password", { identifier: new FormData(event.currentTarget).get("identifier") });
        render(`${head("Check your email", "For privacy, the result is the same whether or not an account matches.", "✓")}${message(result.message, "success")}<button class="auth-secondary" id="return-login" type="button">Return to sign in</button>`);
        document.getElementById("return-login").addEventListener("click", () => loginView());
      });
    });
  }

  function resetPasswordView(token) {
    render(`${head("Choose a new password", "Your authenticator will still be required when you sign in.", "↻")}
      <form class="auth-form" id="reset-form">
        <span data-form-message></span>
        <div class="auth-field"><label for="reset-password">New password</label><input id="reset-password" name="password" type="password" autocomplete="new-password" required minlength="12" maxlength="128" /><small>Your last 5 passwords cannot be reused.</small></div>
        <div class="auth-field"><label for="reset-confirm">Confirm password</label><input id="reset-confirm" name="confirm" type="password" autocomplete="new-password" required /></div>
        <button class="auth-primary" type="submit">Reset password</button>
      </form>`);
    document.getElementById("reset-form").addEventListener("submit", (event) => {
      event.preventDefault();
      submit(event.currentTarget, async () => {
        const form = new FormData(event.currentTarget);
        if (form.get("password") !== form.get("confirm")) throw new Error("The two passwords do not match.");
        const result = await request("/api/auth/reset-password", { token, password: form.get("password") });
        history.replaceState(null, "", "/auth");
        loginView(result.message);
      });
    });
  }

  async function verifyEmailView(token) {
    render(`<div class="auth-loading"><span></span><strong>Verifying your recovery email…</strong></div>`);
    try {
      const result = await request("/api/auth/email/verify", { token });
      history.replaceState(null, "", location.pathname + location.search);
      if (result.signedIn) location.assign(safeDestination());
      else if (result.next === "whatsapp_setup") routeStep(result.next);
      else loginView("Email verified. Sign in to continue.");
    } catch (error) {
      render(`${head("Verification unsuccessful", "The link may have expired or already been used.", "!")}${message(error.message, "error")}<button class="auth-secondary" id="return-login" type="button">Return to sign in</button>`);
      document.getElementById("return-login").addEventListener("click", () => loginView());
    }
  }

  function whatsappSetupView(ending = null, info = "") {
    const title = head("Verify your WhatsApp number", "Verify your mobile number to finish setup. You can manage assignment alerts in My Account.", "WA");
    const controls = ending
      ? `<form class="auth-form" id="whatsapp-form">
          <span data-form-message></span>
          <div class="auth-field"><label for="whatsapp-code">WhatsApp code for number ending ${escape(ending)}</label><input id="whatsapp-code" name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required /></div>
          <button type="submit" class="auth-primary">Verify number</button>
          <button type="button" id="whatsapp-use-other-number" class="auth-link">Request another code</button>
        </form>`
      : `<form class="auth-form" id="whatsapp-form">
          <span data-form-message></span>
          <div class="auth-field"><label for="whatsapp-number">WhatsApp number with country code</label><input id="whatsapp-number" name="number" type="tel" autocomplete="tel" maxlength="28" required placeholder="+91" value="+91" /></div>
          <p class="auth-note">Sending the code requests one WhatsApp message to verify your number. Assignment alerts start on once verified and can be turned off anytime in My Account.</p>
          <button type="submit" class="auth-primary">Send verification code</button>
        </form>`;
    render(title + message(info, "success") + controls + '<button type="button" id="whatsapp-exit" class="auth-link">Return to sign in</button>');
    document.getElementById("whatsapp-form").addEventListener("submit", (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const values = new FormData(form);
      submit(form, async () => {
        if (ending) {
          await request("/api/auth/whatsapp/confirm", { code: values.get("code") });
          location.assign(safeDestination());
          return;
        }
        const sent = await request("/api/auth/whatsapp/start", {
          number: values.get("number"), requestCode: true,
        });
        whatsappSetupView(sent.ending, sent.uncertain
          ? "If your code arrives, enter it below. Otherwise request another code in one minute."
          : "Verification code sent.");
      });
    });
    document.getElementById("whatsapp-use-other-number")?.addEventListener("click", () => whatsappSetupView());
    document.getElementById("whatsapp-exit").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        await request("/api/auth/logout");
        loginView();
      } catch (error) {
        const notice = card.querySelector("[data-form-message]");
        notice.textContent = error.message;
        button.disabled = false;
      }
    });
  }

  async function loadWhatsAppSetup() {
    try {
      const response = await fetch("/api/auth/whatsapp", { credentials: "same-origin", cache: "no-store" });
      const result = await response.json();
      if (response.ok && result.enabled) {
        whatsappSetupView(result.pendingEnding);
        return;
      }
    } catch (_error) { /* The form shows a retryable error when submitted. */ }
    whatsappSetupView();
  }

  function routeStep(step) {
    if (step === "change_password") changePasswordView();
    else if (step === "mfa_setup") mfaSetupView();
    else if (step === "recovery_codes") recoveryCodesView(JSON.parse(sessionStorage.getItem(RECOVERY_STORAGE) || "null"));
    else if (step === "email_setup") emailSetupView();
    else if (step === "email_verify") emailVerifyView(context?.pendingEmail);
    else if (step === "whatsapp_setup") loadWhatsAppSetup();
    else if (step === "mfa_login") mfaLoginView();
    else if (step === "complete") location.assign(safeDestination());
    else loginView();
  }

  async function initialize() {
    try {
      const response = await fetch("/api/auth/context", { credentials: "same-origin" });
      context = await response.json();
      csrf = context.csrf;
      const hash = location.hash.slice(1);
      if (hash.startsWith("verify-email=")) {
        verifyEmailView(hash.slice("verify-email=".length));
        return;
      }
      if (hash.startsWith("reset-password=")) {
        resetPasswordView(hash.slice("reset-password=".length));
        return;
      }
      if (context.authenticated) {
        location.replace(safeDestination());
        return;
      }
      routeStep(context.next);
    } catch (_error) {
      render(`${head("ValuX is unavailable", "The authentication service could not be reached.", "!")}${message("Refresh the page and try again. If the problem continues, contact your ValuX administrator.", "error")}`);
    }
  }

  function initStoryCarousel() {
    const root = document.querySelector?.("[data-story-carousel]");
    const track = root?.querySelector("[data-story-track]");
    const eyebrow = root?.querySelector("[data-story-eyebrow]");
    const title = root?.querySelector("[data-story-title]");
    const desc = root?.querySelector("[data-story-desc]");
    const copyPanel = root?.querySelector("[data-story-copy]");
    const dots = Array.from(root?.querySelectorAll("[data-story-dot]") || []);
    const slides = Array.from(root?.querySelectorAll("[data-story-slide]") || []);
    if (!root || !track || !dots.length || slides.length !== dots.length) return;
    const content = [
      {
        eyebrow: "Connected workflow",
        lead: "One workspace.",
        accent: "Every assignment.",
        desc: "Receive bank instructions, assign field engineers, track hold reasons, and follow every case through delivery.",
      },
      {
        eyebrow: "Property valuations",
        lead: "Guided reports.",
        accent: "Built-in math.",
        desc: "Prepare General and Agricultural valuations with property calculations, site photos, GPS route maps, and instant PDF previews.",
      },
      {
        eyebrow: "Estimates to completion",
        lead: "Cost baselines",
        accent: "carried forward.",
        desc: "Link detailed building or renovation estimates directly into Construction Progress and Completion bank reports.",
      },
      {
        eyebrow: "Collections & protection",
        lead: "Clear follow-ups.",
        accent: "Verified access.",
        desc: "Track agreed vs pending bank fees, automate morning digest and WhatsApp reminders, and safeguard sessions with two-factor sign in.",
      },
    ];
    let index = 0, timer = null, paused = false;
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    const apply = (nextIndex) => {
      index = ((nextIndex % slides.length) + slides.length) % slides.length;
      track.style.transform = `translateX(-${index * 100}%)`;
      slides.forEach((slide, i) => slide.setAttribute("aria-hidden", String(i !== index)));
      dots.forEach((dot, i) => {
        dot.classList.toggle("is-active", i === index);
        dot.setAttribute("aria-selected", String(i === index));
      });
      const item = content[index];
      if (eyebrow && title && desc && item) {
        eyebrow.textContent = item.eyebrow;
        title.replaceChildren(
          document.createTextNode(item.lead),
          document.createElement("br"),
          Object.assign(document.createElement("span"), { textContent: item.accent }),
        );
        desc.textContent = item.desc;
      }
      copyPanel?.classList.remove("is-fading");
    };
    const show = (nextIndex) => {
      if (reduced || !copyPanel) { apply(nextIndex); return; }
      copyPanel.classList.add("is-fading");
      window.setTimeout(() => apply(nextIndex), 150);
    };
    const start = () => {
      window.clearInterval(timer);
      if (reduced || paused || document.hidden) return;
      timer = window.setInterval(() => show(index + 1), 6500);
    };
    dots.forEach((dot) => {
      dot.addEventListener("click", () => { show(Number(dot.dataset.storyDot)); start(); });
      dot.addEventListener("keydown", (event) => {
        if (event.key === "ArrowRight") { show(index + 1); dots[(index + 1) % dots.length].focus(); start(); }
        if (event.key === "ArrowLeft") { show(index - 1); dots[(index - 1 + dots.length) % dots.length].focus(); start(); }
      });
    });
    root.addEventListener("mouseenter", () => { paused = true; window.clearInterval(timer); });
    root.addEventListener("mouseleave", () => { paused = false; start(); });
    document.addEventListener("visibilitychange", () => (document.hidden ? window.clearInterval(timer) : start()));
    apply(0);
    start();
  }

  initStoryCarousel();
  initialize();
})();
