"use strict";

const enquiryForm = document.querySelector("[data-website-enquiry]");
const enquiryStatus = document.getElementById(enquiryForm.dataset.status);
const enquiryControls = Array.from(enquiryForm.querySelectorAll("input, select, textarea, button"));
const enquiryButton = enquiryForm.querySelector('button[type="submit"]');
const enquiryButtonLabel = enquiryButton.textContent;

enquiryForm.addEventListener("input", () => { enquiryStatus.textContent = ""; });
enquiryForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (enquiryButton.disabled) return;

  const fields = Object.fromEntries(new FormData(enquiryForm));
  enquiryControls.forEach((control) => { control.disabled = true; });
  enquiryButton.textContent = "Sending…";
  enquiryStatus.textContent = "Sending your enquiry…";
  try {
    const response = await fetch(enquiryForm.action, {
      method: "POST",
      credentials: "omit",
      redirect: "error",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    });
    const result = await response.json();
    if (response.ok && result.ok === true) {
      enquiryForm.reset();
      enquiryStatus.textContent = "Thanks. Your enquiry was sent. We’ll reply by email.";
    } else {
      enquiryStatus.textContent = result.error || "We couldn’t send your enquiry. Try again or email us directly.";
    }
  } catch {
    enquiryStatus.textContent = "We couldn’t confirm delivery. Try again or email us directly.";
  } finally {
    enquiryControls.forEach((control) => { control.disabled = false; });
    enquiryButton.textContent = enquiryButtonLabel;
  }
});

enquiryForm.closest("[data-enquiry-panel]")?.removeAttribute("hidden");
enquiryForm.hidden = false;
