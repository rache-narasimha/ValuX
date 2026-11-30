"use strict";

const serviceField = document.getElementById("sln-service");
document.querySelectorAll("[data-sln-service]").forEach((link) => {
  link.addEventListener("click", () => {
    if (serviceField.disabled) return;
    serviceField.value = link.dataset.slnService;
    serviceField.dispatchEvent(new Event("input", { bubbles: true }));
  });
});
