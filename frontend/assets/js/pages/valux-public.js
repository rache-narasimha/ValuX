const menuButton = document.getElementById("vx-menu-toggle");
const drawer = document.getElementById("vx-mobile-drawer");
function showMenu(open) {
  drawer.classList.toggle("open", open);
  menuButton.setAttribute("aria-expanded", String(open));
}
menuButton.addEventListener("click", () => showMenu(menuButton.getAttribute("aria-expanded") === "false"));
drawer.addEventListener("click", (event) => {
  if (event.target.closest("a")) showMenu(false);
});
drawer.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    showMenu(false);
    menuButton.focus();
  }
});

const reportLinks = Array.from(document.querySelectorAll(".vx-report-nav a"));
const reportExamples = Array.from(document.querySelectorAll(".vx-report-example"));
function showReport(hash) {
  if (!reportExamples.some((example) => "#" + example.id === hash)) return;
  reportExamples.forEach((example) => { example.hidden = "#" + example.id !== hash; });
  reportLinks.forEach((link) => {
    if (link.hash === hash) link.setAttribute("aria-current", "true");
    else link.removeAttribute("aria-current");
  });
}
document.querySelectorAll("[data-vx-report]").forEach((link) => {
  link.addEventListener("click", () => showReport(link.hash));
});
window.addEventListener("hashchange", () => showReport(window.location.hash));
const startingReport = reportLinks.find((link) => link.hash === window.location.hash) || reportLinks[0];
showReport(startingReport.hash);

const audience = document.getElementById("vx-demo-form").elements.namedItem("topic");
document.querySelectorAll("[data-vx-audience]").forEach((link) => {
  link.addEventListener("click", () => {
    if (audience.disabled) return;
    audience.value = link.dataset.vxAudience;
    audience.dispatchEvent(new Event("input", { bubbles: true }));
  });
});
const themeButton = document.getElementById("vx-theme-toggle");
themeButton.addEventListener("click", () => {
  const root = document.documentElement;
  const theme = root.dataset.theme === "dark" ? "light" : "dark";
  root.dataset.theme = theme;
  themeButton.setAttribute("aria-label", theme === "dark" ? "Switch to light mode" : "Switch to dark mode");
});

const loginDialog = document.getElementById("vx-login-dialog");
if (loginDialog?.showModal && window.location.hash === "#workspace-sign-in") {
  history.replaceState(history.state, "", window.location.pathname + window.location.search);
  loginDialog.showModal();
}
document.querySelectorAll("[data-vx-login]").forEach((link) => {
  link.addEventListener("click", (event) => {
    if (!loginDialog?.showModal || event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (!loginDialog.open) loginDialog.showModal();
  });
});
loginDialog?.querySelectorAll("[data-vx-login-close]").forEach((control) => {
  control.addEventListener("click", (event) => {
    loginDialog.close();
    if (control.hash === "#vx-demo") {
      event.preventDefault();
      history.pushState(null, "", control.hash);
      const demoSection = document.getElementById("vx-demo");
      demoSection.querySelector("h2").focus({ preventScroll: true });
      demoSection.scrollIntoView();
    }
  });
});
