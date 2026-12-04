/** Link deed and actual values within one valuation section. */
(function () {
  "use strict";

  function install(block, pairs, { saved, matchedGroups, beforeEdit, markDirty, saveDraft, examples }) {
    if (ReportData.readOnly || pairs.some(pair => pair.some(input => !input))) return;
    const group = block.dataset.siteMatchGroup;
    const label = document.createElement("label");
    label.className = "site-match-control";
    label.innerHTML = '<input type="checkbox" data-site-match> Deed and actual match';
    const toggle = label.querySelector("input");
    const message = document.createElement("p");
    message.className = "hint site-match-message";
    message.setAttribute("role", "status");
    block.querySelector(".subgroup-heading").append(label);
    block.querySelector(".grid").before(message);

    function updateMessage(text) {
      message.textContent = text;
      message.hidden = !text;
    }

    toggle.checked = saved === true && pairs.every(([deed, actual]) => deed.value === actual.value);
    if (toggle.checked) {
      matchedGroups[group] = true;
      pairs.forEach(([, actual]) => FormTabOrder.mark(actual));
    }
    updateMessage(toggle.checked ? "Edit either column to update both." : "");

    toggle.addEventListener("change", () => {
      if (!toggle.checked) {
        delete matchedGroups[group];
        pairs.flat().forEach((input) => FormTabOrder.mark(input, false));
        updateMessage("");
        examples()?.refresh();
        saveDraft();
        return;
      }
      if (pairs.some(([deed, actual]) => deed.value.trim() && actual.value.trim() && deed.value !== actual.value)) {
        toggle.checked = false;
        updateMessage("Some deed and actual values differ. Make those pairs match before linking the columns.");
        return;
      }
      const needsCopy = pairs.some(([deed, actual]) => deed.value !== actual.value);
      if (needsCopy && !beforeEdit()) {
        toggle.checked = false;
        return;
      }
      for (const [deed, actual] of pairs) {
        const [source, target] = deed.value.trim() ? [deed, actual] : [actual, deed];
        target.value = source.value;
        FormTabOrder.mark(source, false);
        FormTabOrder.mark(target);
      }
      matchedGroups[group] = true;
      pairs.flat().forEach((field) => examples()?.forget(field));
      updateMessage("Edit either column to update both.");
      examples()?.refresh();
      if (needsCopy) markDirty();
      saveDraft();
    });

    function mirror(source, target) {
      if (!toggle.checked) return;
      target.value = source.value;
      examples()?.forget(target);
      FormTabOrder.mark(source, false);
      FormTabOrder.mark(target);
    }

    for (const [deed, actual] of pairs) {
      deed.addEventListener("input", () => mirror(deed, actual));
      actual.addEventListener("input", () => mirror(actual, deed));
    }
  }

  window.ValuationSiteMatch = { install };
})();
