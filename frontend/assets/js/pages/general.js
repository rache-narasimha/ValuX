/** General-property valuation form controller: fields, floors, calculations, drafts, media, preview, and generation. */
if (window.InstitutionValuationOffline?.activate()) {
  // KVB and Karnataka Bank deliberately use their approved external workflows.
} else {
const state = {
  schema: null,
  sections: [],
  current: 0,
  format: "docx",
  photos: [],
  map: null,
  floorCount: 1,
  documentCount: 1,
  matchedSiteFields: {},
  previewReady: false,
  previewId: null,
  preparationMethod: "",
  generatedChangeAcknowledged: false,
  processing: false,
};
const PAGE_PARAMS = new URLSearchParams(window.location.search);
const DRAFT_SCOPE = PAGE_PARAMS.get("practice") === "1"
  ? "practice"
  : PAGE_PARAMS.get("task")
    ? `task-${PAGE_PARAMS.get("task")}`
    : "standalone";
const STORAGE_KEY = `valuation-report-draft-v3-${DRAFT_SCOPE}`;
const HAS_PREPARATION_CHOICE = window.RetrospectiveValuation?.supportsChoice("valuation-general") === true;
const groupId = (s) => s.toLowerCase().replaceAll(" ", "_");
const {
  applyInstitutionOptions,
  areaFactors,
  byId,
  fieldControl,
  fileData,
  institutionTypeFor,
  isoDate,
  lockAssignmentBankFields,
  money,
  numeric,
  title,
} = window.ValuationUI;

function reportErrorMessage(error, fallback) {
  const message = error instanceof Error ? error.message.trim() : "";
  return message && !/^(failed to fetch|networkerror|load failed)$/i.test(message)
    ? message
    : fallback;
}

// Assignment context and report-section configuration.
function linkedTaskValues() {
  const taskId = ReportData.taskCode;
  const task = taskId && window.TaskStore ? TaskStore.get(taskId) : null;
  return task ? {
    "institution.type": task.institutionType,
    "bank.name": task.institutionName,
    "bank.branch": task.branch,
    "property.description": task.propertyBrief,
    "owner.details": task.customerName,
  } : {};
}

function referenceEstimateSeed(estimate) {
  if (!estimate || !Array.isArray(estimate.components)) return null;
  const components = estimate.components;
  const propertyCategory = {
    residential: "residential_land_building",
    commercial: "commercial_land_building",
    industrial: "industrial_land_building",
  }[estimate.propertyType] || "";
  const floors = components
    .filter((item) => item.hasBuildingConfiguration || item.source !== "common")
    .map((item) => ({
      name: item.label,
      count: item.floorCount || 1,
      basis: (item.floorCount || 1) > 1 ? "per_floor" : "combined",
      source_id: item.id,
    }));
  const values = {
    "property.status": "under_construction",
    "construction.summary_version": "1",
    "construction.estimate_reference": JSON.stringify({
      taskCode: estimate.taskCode,
      snapshotId: estimate.snapshotId,
      snapshotNumber: estimate.snapshotNumber,
      revisionId: estimate.revisionId,
    }),
    "construction.estimates": JSON.stringify(
      components.map((item) => ({ id: item.id, label: item.label, amount: String(item.estimatedCost) })),
    ),
  };
  if (propertyCategory) values["property.category"] = propertyCategory;
  floors.forEach((floor, index) => {
    const prefix = `building.floors.${index + 1}.`;
    values[prefix + "name"] = floor.name;
    values[prefix + "count"] = String(floor.count || 1);
    values[prefix + "basis"] = floor.basis;
    values[prefix + "source_id"] = floor.source_id || "";
  });
  return { values, floorCount: Math.max(1, floors.length) };
}
const sectionPlan = [
  { id: "setup", label: "Report Setup", groups: ["report"] },
  ...(HAS_PREPARATION_CHOICE ? [{ id: "preparation", label: "Preparation Method", groups: [] }] : []),
  {
    id: "property",
    label: "Documents & Property",
    groups: ["documents", "parties", "property"],
  },
  {
    id: "site_land",
    label: "Site & Land",
    groups: ["boundaries", "dimensions", "site", "land"],
  },
  {
    id: "building_floors",
    label: "Building Details",
    groups: ["building", "construction", "floors"],
  },
  {
    id: "extras",
    label: "Extra Items & Services",
    groups: ["extra_items", "amenities", "miscellaneous", "services"],
  },
  {
    id: "valuation",
    label: "Valuation",
    groups: ["valuation_abstract", "valuation"],
  },
  { id: "media", label: "Photos & Map", groups: [] },
  ...(HAS_PREPARATION_CHOICE ? [{ id: "offline", label: "Complete & Upload Report", groups: [] }] : []),
];
const excluded = new Set([
  "report.valuation_date_detail",
  "property.valuation_extent",
  "land.adopted_rate",
  "land.estimated_value",
  "building.floor_summary",
  "building.plinth_summary",
  "valuation.present_market_value",
  "valuation.realizable_value",
  "valuation.distress_value",
  "abstract.land",
  "abstract.building",
  "abstract.total",
  "abstract.present_market_value",
  "documents.deed_type",
  "documents.deed_details",
  "documents.approved_plan",
  "documents.legal_scrutiny",
  "documents.tax_receipt",
]);

// Dynamic document, land, floor, and media controls.
function customField(id, label, type = "text", value = "") {
  const control = fieldControl({ id, label, type });
  control.querySelector("input, select, textarea").value = value;
  return control;
}
function calculatedField(id, label) {
  const f = customField(id, label);
  f.classList.add("calculated");
  return f;
}
function renderDocuments(saved = {}) {
  const host = byId("general-document-list");
  if (!host) return;
  const existing = { ...collectValues(), ...saved };
  host.innerHTML = "";
  for (let index = 1; index <= state.documentCount; index++) {
    const card = ValuxUI.valuationDocumentCard(index, index === state.documentCount);
    const grid = card.querySelector(".grid");
    const typeId = `documents.${index}.type`,
      customId = `documents.${index}.custom_type`,
      detailsId = `documents.${index}.details`;
    grid.append(
      fieldControl({
        id: typeId,
        label: "Document type",
        type: "select",
        required: true,
        options: [
          "Sale Deed",
          "Rectification Deed",
          "Partition Deed",
          "Relinquishment Deed",
          "Approved Plan",
          "Legal Scrutiny Report",
          "Tax Paid Receipt",
          "Custom",
        ],
      }),
    );
    const custom = fieldControl({
      id: customId,
      label: "Custom document name",
      type: "text",
    });
    grid.append(custom);
    grid.append(
      fieldControl({
        id: detailsId,
        label: "Document details",
        type: "textarea",
        required: true,
      }),
    );
    host.append(card);
    byId(typeId).value = existing[typeId] || "";
    byId(customId).value = existing[customId] || "";
    byId(detailsId).value = existing[detailsId] || "";
    ValuationWriting.restoreField(byId(detailsId), existing);
    custom.hidden = byId(typeId).value !== "Custom";
    byId(typeId).addEventListener("change", () => {
      custom.hidden = byId(typeId).value !== "Custom";
      if (!custom.hidden) byId(customId).focus();
    });
  }
  host
    .querySelectorAll("[data-add-document]")
    .forEach((button) => (button.onclick = addDocument));
  host
    .querySelectorAll("[data-remove-document]")
    .forEach(
      (button) =>
        (button.onclick = () =>
          removeDocument(Number(button.dataset.removeDocument))),
    );
}
function addDocument() {
  if (!confirmReportInvalidation()) return;
  state.documentCount++;
  renderDocuments();
  wireInputs();
  markDirty();
  saveDraft();
}
function removeDocument(index) {
  if (index === 1) return;
  if (!confirmReportInvalidation()) return;
  const existing = collectValues(),
    shifted = {};
  Object.entries(existing).forEach(([key, value]) => {
    const match = key.match(/^documents\.(\d+)\.(.+)$/);
    if (!match || Number(match[1]) < index) shifted[key] = value;
    else if (Number(match[1]) > index)
      shifted[`documents.${Number(match[1]) - 1}.${match[2]}`] = value;
  });
  state.documentCount--;
  exampleAssistance?.shift("documents.", index);
  renderDocuments(shifted);
  setValues(shifted);
  wireInputs();
  markDirty();
  saveDraft();
}
function addDocumentSection(panel) {
  const block = document.createElement("section");
  block.className = "subgroup";
  block.innerHTML =
    '<h3>Documents</h3><p class="hint">Use Add in the latest document header to include another document.</p><div id="general-document-list"></div><section class="subgroup"><h4>Sale agreement</h4><div class="grid" id="general-sale-agreement"></div></section>';
  panel.append(block);
  const sale = block.querySelector("#general-sale-agreement");
  sale.append(
    fieldControl({
      id: "sale_agreement.used",
      label: "Sale agreement available",
      type: "boolean",
    }),
  );
  sale.append(
    fieldControl({
      id: "sale_agreement.details",
      label: "Sale agreement number and date",
      type: "textarea",
    }),
  );
  sale.append(
    fieldControl({
      id: "sale_agreement.value",
      label: "Sale agreement value",
      type: "currency",
    }),
  );
}
function addSubgroup(panel, label, fields, group) {
  if (!fields.length) return;
  const fillablePrefix = ["extra.", "amenity.", "misc.", "service."].find((prefix) =>
    fields.some((field) => field.id.startsWith(prefix)),
  );
  const block = ValuxUI.valuationGroup(label, Boolean(fillablePrefix), true);
  fields.forEach((f) => {
    const control = f.calculated && f.id !== "abstract.machinery"
      ? calculatedField(f.id, f.label)
      : fieldControl(f, state.schema.defaults);
    if (fillablePrefix && f.id.startsWith(fillablePrefix)) control.querySelector("input")?.setAttribute("data-arithmetic-optional", "");
    block.querySelector(".grid").append(control);
  });
  const fillButton = block.querySelector(".fill-included");
  fillButton?.addEventListener("click", () => {
    const fillValue = isOpenSite() ? "N/A" : "Included";
    if (!confirmReportInvalidation()) return;
    fields.filter((field) => field.id.startsWith(fillablePrefix)).forEach((field) => {
      const input = byId(field.id);
      if (input && !input.value.trim()) {
        input.value = fillValue;
        calculateAll(input.id);
      }
    });
    calculateAll();
    markDirty();
    saveDraft();
  });
  if (group === "boundaries" || group === "dimensions") {
    block.dataset.siteMatchGroup = group;
  }
  panel.append(block);
}
function addLandCalculator(panel) {
  const block = document.createElement("section");
  block.className = "subgroup";
  block.innerHTML =
    '<h3>Land calculation</h3><p class="hint">The extent is converted into the selected rate unit before multiplication.</p><div class="grid"></div>';
  const grid = block.querySelector(".grid");
  grid.append(
    customField("land.extent_value", "Extent considered for valuation", "number"),
  );
  grid.append(
    fieldControl({
      id: "land.extent_unit",
      label: "Extent unit",
      type: "select",
      options: ["cent", "sq_yd", "sq_ft", "sq_m", "acre"],
    }),
  );
  grid.append(
    customField("land.adopted_rate_value", "Adopted land rate", "currency"),
  );
  grid.append(
    fieldControl({
      id: "land.rate_unit",
      label: "Rate per unit",
      type: "select",
      options: ["cent", "sq_yd", "sq_ft", "sq_m", "acre"],
    }),
  );
  grid.append(
    calculatedField("land.converted_extent", "Converted extent in rate unit"),
  );
  grid.append(
    calculatedField("land.estimated_value_display", "Estimated Land Value"),
  );
  panel.append(block);
}
function floorName(index) {
  return ["GF", "FF", "SF", "TF"][index - 1] || `Floor ${index}`;
}
function collectValues() {
  const values = {};
  document
    .querySelectorAll(
      "#valuation-form input,#valuation-form select,#valuation-form textarea",
    )
    .forEach((i) => {
      if (!i.name || i.type === "file" || i.dataset.preparationMethod) return;
      values[i.name] =
        i.type === "checkbox" ? (i.checked ? "Yes" : "No") : NumericEntry.read(i);
    });
  values[window.ValuationCalculations.overridesKey] = calculations?.serialize() || "{}";
  ValuationWriting.collectFormatting(byId("valuation-form"), values);
  return values;
}
function addFloor() {
  if (!confirmReportInvalidation()) return;
  state.floorCount++;
  calculations?.floorsChanged();
  renderFloors();
  wireInputs();
  calculateAll();
  saveDraft();
}
function removeFloor(index) {
  if (index === 1) return;
  if (!confirmReportInvalidation()) return;
  const existing = collectValues();
  state.floorCount--;
  exampleAssistance?.shift("building.floors.", index);
  calculations?.shiftFloor(index);
  const shifted = {};
  Object.entries(existing).forEach(([key, value]) => {
    const m = key.match(/^building\.floors\.(\d+)\.(.+)$/);
    if (!m || Number(m[1]) < index) shifted[key] = value;
    else if (Number(m[1]) > index)
      shifted[`building.floors.${Number(m[1]) - 1}.${m[2]}`] = value;
  });
  renderFloors(shifted);
  setValues(shifted);
  wireInputs();
  calculateAll();
  saveDraft();
}
function configureFloors(floors) {
  const existing = collectValues();
  const old = Array.from({ length: state.floorCount }, (_, i) => {
    const prefix = `building.floors.${i + 1}.`;
    return { index: i + 1, values: Object.fromEntries(Object.entries(existing).filter(([key]) => key.startsWith(prefix)).map(([key, value]) => [key.slice(prefix.length), value])) };
  });
  const used = new Set();
  const matches = floors.map((floor) => {
    const match = old.find((item) => !used.has(item.index) && ((floor.source_id && floor.source_id === item.values.source_id) || String(floor.name).toLowerCase() === String(item.values.name).toLowerCase()));
    if (match) used.add(match.index);
    return match;
  });
  const removed = old.filter((item) => !used.has(item.index) && ["plinth_area", "replacement_rate", "age", "roof_height"].some((key) => String(item.values[key] || "").trim()));
  if (removed.length && !confirm(`This configuration removes populated entries: ${removed.map((item) => item.values.name || `Floor ${item.index}`).join(", ")}. Continue?`)) return false;
  const values = Object.fromEntries(Object.entries(existing).filter(([key]) => !key.startsWith("building.floors.")));
  const overrides = JSON.parse(calculations?.serialize() || "{}");
  const shifted = Object.fromEntries(Object.entries(overrides).filter(([key]) => !key.startsWith("building.floors.") && !key.startsWith("abstract.") && !key.startsWith("valuation.")));
  floors.forEach((floor, i) => {
    const match = matches[i], prefix = `building.floors.${i + 1}.`;
    Object.entries({ ...floor, ...(match?.values || {}), name: floor.name, count: floor.count || 1, basis: match?.values.basis || floor.basis || "combined", source_id: floor.source_id || match?.values.source_id || "" }).forEach(([key, value]) => { values[prefix + key] = value; });
    if (match) Object.entries(overrides).forEach(([key, value]) => { const oldPrefix = `building.floors.${match.index}.`; if (key.startsWith(oldPrefix)) shifted[prefix + key.slice(oldPrefix.length)] = value; });
  });
  values[ValuationCalculations.overridesKey] = JSON.stringify(shifted);
  state.floorCount = floors.length;
  renderFloors(values); setValues(values); calculations.restore(values); wireInputs(); calculateAll();
  return true;
}
function renderFloors(saved = {}) {
  const host = byId("floor-list");
  if (!host) return;
  const existing = { ...collectValues(), ...saved };
  host.innerHTML = "";
  for (let i = 1; i <= state.floorCount; i++) {
    const card = ValuxUI.valuationFloorCard(i, existing[`building.floors.${i}.name`] || floorName(i));
    const grid = card.querySelector(".grid");
    [
      { key: "name", label: "Floor name" },
      { key: "plinth_area", label: "Plinth area (sq.ft)" },
      { key: "roof_height", label: "Roof height (ft)" },
      { key: "age", label: "Building age (years)" },
      { key: "replacement_rate", label: "Replacement rate per sq.ft" },
    ].forEach((f) => {
      const id = `building.floors.${i}.${f.key}`;
      const control = customField(id, f.label, "text", existing[id] ?? (f.key === "name" ? floorName(i) : ""));
      if (f.key !== "name") control.querySelector("input").setAttribute("data-arithmetic-optional", "");
      grid.append(control);
    });
    const structureId = `building.floors.${i}.structure_type`;
    grid.append(
      fieldControl(
        {
          id: structureId,
          label: "Structure / roof type",
          type: "select",
          options: ["rcc", "industrial", "temporary"],
        },
        { [structureId]: existing[structureId] || "" },
      ),
    );
    const countId = `building.floors.${i}.count`, basisId = `building.floors.${i}.basis`;
    const count = customField(countId, "Number of represented floors", "number", existing[countId] || "1");
    count.querySelector("input").min = "1"; count.querySelector("input").step = "1";
    grid.append(count);
    const basis = fieldControl({ id: basisId, label: "Assessment input basis", type: "select", options: ["combined", "per_floor"] }, { [basisId]: existing[basisId] || "combined" });
    basis.querySelectorAll("option").forEach((option) => { option.textContent = option.value === "per_floor" ? "Per floor · multiply by floor count" : "Combined · already includes all floors"; });
    grid.append(basis);
    const source = document.createElement("input"); source.type = "hidden"; source.name = `building.floors.${i}.source_id`; source.value = existing[source.name] || ""; grid.append(source);
    ["total_life", "replacement_cost", "depreciation", "net_value"].forEach(
      (key) =>
        grid.append(calculatedField(`building.floors.${i}.${key}`, title(key))),
    );
    const group = calculatedField(`building.floors.${i}.group_value`, "Combined assessed building value");
    group.querySelector("input").readOnly = true;
    grid.append(group);
    const hint = document.createElement("p"); hint.className = "hint"; hint.textContent = "For matching typical floors, use per-floor area and assessed amounts with Per floor selected. Combined values are never multiplied again."; card.append(hint);
    host.append(card);
  }
  host
    .querySelectorAll("[data-remove-floor]")
    .forEach(
      (b) => (b.onclick = () => removeFloor(Number(b.dataset.removeFloor))),
    );
}
function addFloorSection(panel) {
  const block = document.createElement("section");
  block.id = "floor-valuation-section";
  block.className = "subgroup";
  block.innerHTML =
    '<h3>Floor-wise valuation</h3><p class="hint">Use GF only for ground-floor properties. Add as many additional floors as required.</p><div id="floor-list"></div><button type="button" class="secondary" id="add-floor">Add additional floor</button>';
  panel.append(block);
  block.querySelector("#add-floor").onclick = addFloor;
}
function addMedia(panel) {
  panel.innerHTML +=
    '<section class="subgroup"><h3>Property photographs</h3><p class="hint">Attach at least one site photograph. Up to 12 fit per report page. Each photograph keeps its proportions.</p><input id="photo-upload" type="file" accept="image/*" multiple><div id="photo-preview" class="preview-grid three-columns"></div></section><section class="subgroup"><h3>Location map</h3><p class="hint">Attach one map screenshot. It shares the photo page with up to nine site photographs and starts a new page after ten or more.</p><input id="map-upload" type="file" accept="image/*"><div id="map-preview" class="map-preview"></div></section>';
  panel.querySelector("#photo-upload").onchange = async (e) => {
    if (!confirmReportInvalidation()) {
      e.target.value = "";
      return;
    }
    const added = await Promise.all([...e.target.files].map(fileData)),
      known = new Set(state.photos.map((photo) => photo.key));
    state.photos.push(...added.filter((photo) => !known.has(photo.key)));
    e.target.value = "";
    renderPreviews();
    markDirty();
    saveDraft();
  };
  panel.querySelector("#map-upload").onchange = async (e) => {
    if (!confirmReportInvalidation()) {
      e.target.value = "";
      return;
    }
    state.map = e.target.files[0] ? await fileData(e.target.files[0]) : null;
    e.target.value = "";
    renderPreviews();
    markDirty();
  };
}
function renderPreviews() {
  ValuxUI.paintReportPhotos(byId("photo-preview"), state.photos, (index) => {
    if (!confirmReportInvalidation()) return;
    state.photos.splice(index, 1);
    renderPreviews();
    markDirty();
    saveDraft();
  });
  ValuxUI.paintReportMap(byId("map-preview"), state.map, "Map preview", () => {
    if (!confirmReportInvalidation()) return;
    state.map = null;
    const upload = byId("map-upload");
    if (upload) upload.value = "";
    renderPreviews();
    markDirty();
    saveDraft();
  });
}

// Preview state, navigation, persistence, and calculated values.
function currentTask() {
  return ReportData.taskCode && window.TaskStore ? TaskStore.get(ReportData.taskCode) : null;
}
async function setPreparationMethod(method) {
  if (!HAS_PREPARATION_CHOICE || !["online", "offline"].includes(method)) return false;
  if (state.preparationMethod === method) return true;
  const previous = state.preparationMethod;
  const task = currentTask();
  if (!RetrospectiveValuation.confirmPreparationChange("preparation method", previous, method, task)) return false;
  if (previous && task?.reportGeneratedAt) {
    try {
      await BusinessApi.delete(`/api/tasks/${encodeURIComponent(task.id)}/artifacts/latest`);
      await TaskStore.refresh(task.id);
    } catch (error) {
      window.alert(error.message || "The retained report could not be removed. Try again before changing the preparation method.");
      return false;
    }
  }
  state.preparationMethod = method;
  markDirty();
  applyRules();
  await persistDraftNow();
  show(sectionPlan.findIndex((section) => section.id === (method === "online" ? "property" : "offline")));
  return true;
}
function confirmReportInvalidation() {
  const task = currentTask();
  if (!task?.reportGeneratedAt || task.reportFresh === false || state.generatedChangeAcknowledged) return true;
  const accepted = RetrospectiveValuation.confirmReportEdit(state.preparationMethod);
  if (accepted) state.generatedChangeAcknowledged = true;
  return accepted;
}
function markDirty() {
  state.previewReady = false;
  state.previewId = null;
  ReportData.setPreview(null);
  byId("generate-docx").disabled = true;
  window.dispatchEvent(new CustomEvent("sln:report-dirty"));
}
function reportPayload(format = "pdf") {
  calculateAll();
  return {
    values: collectValues(),
    format,
    photos: state.photos,
    map: state.map,
    preview_id: state.previewId,
  };
}
function setProcessing(active, title = "", stage = "") {
  state.processing = active;
  byId("processing").hidden = !active;
  byId("processing-title").textContent = title || "Processing report";
  byId("processing-stage").textContent = stage || "Please wait…";
  byId("preview-report").disabled = active;
  byId("generate-docx").disabled = active || !state.previewReady || Boolean(window.WorkflowAccess?.isReadOnly?.());
  byId("valuation-form").setAttribute("aria-busy", String(active));
}
function visibleSectionIndexes() {
  return state.sections
    .map((panel, index) => (panel.hidden ? null : index))
    .filter((index) => index !== null);
}
function updateSectionNavigation() {
  const visible = visibleSectionIndexes(),
    position = visible.indexOf(state.current);
  document
    .querySelectorAll("nav button")
    .forEach((button) =>
      button.classList.toggle(
        "active",
        Number(button.dataset.sectionIndex) === state.current,
      ),
    );
  byId("progress").textContent = `Section ${position + 1} of ${visible.length}`;
  byId("previous").disabled = position <= 0;
  byId("next").disabled = position < 0 || position === visible.length - 1;
}
function show(index) {
  const visible = visibleSectionIndexes();
  if (!visible.length) return;
  if (!visible.includes(index))
    index = visible.find((item) => item > index) ?? visible[visible.length - 1];
  state.current = index;
  document
    .querySelectorAll(".panel")
    .forEach((panel, panelIndex) =>
      panel.classList.toggle("active", panelIndex === state.current),
    );
  updateSectionNavigation();
  window.scrollTo({ top: 0, behavior: "smooth" });
}
function moveSection(offset) {
  const visible = visibleSectionIndexes(),
    position = visible.indexOf(state.current),
    next = visible[position + offset];
  if (next !== undefined) show(next);
}
function validateRequiredFields(form) {
  const invalidField = [...form.elements].find((control) => typeof control.checkValidity === "function" && !control.checkValidity());
  const missingMedia = !state.photos.length ? "photo-upload" : !state.map ? "map-upload" : "";
  const invalid = invalidField || byId(missingMedia);
  if (!invalid) return true;
  const message = invalidField
    ? NumericEntry.error(form) || "Complete the highlighted required field before previewing the report."
    : missingMedia === "photo-upload" ? "Attach at least one site photograph." : "Attach one location map screenshot.";
  byId("status").textContent = message;
  if (invalid) {
    const panel = invalid.closest(".panel");
    const index = state.sections.indexOf(panel);
    if (index >= 0) show(index);
    const visibleInput = ValuationWriting.narrativeFor(invalid) || invalid;
    visibleInput.classList.add("validation-target");
    invalid.addEventListener("input", () => visibleInput.classList.remove("validation-target"), { once: true });
    window.setTimeout(() => {
      visibleInput.focus({ preventScroll: true });
      visibleInput.scrollIntoView({ behavior: "smooth", block: "center" });
      if (visibleInput === invalid) invalid.reportValidity();
    }, 250);
  }
  window.alert(message);
  return false;
}
function setValues(values) {
  Object.entries(values || {}).forEach(([id, value]) => {
    const input = byId(id);
    if (!input || input.readOnly || input.disabled) return;
    if (input.type === "checkbox")
      input.checked = value === "Yes" || value === true;
    else {
      const previous = input.value;
      input.value = input.type === "date" ? isoDate(value) : value;
      if (input.value !== previous) FormTabOrder.mark(input, false);
    }
  });
  ValuationWriting.restoreFormatting(byId("valuation-form"), values);
}
let calculations;
let addressAutofill;
let exampleAssistance;
let constructionSummary;
function calculateAll(changedId) {
  if (ReportData.readOnly) return;
  calculations?.refresh(changedId);
  constructionSummary?.refresh();
}

let saveTimer;
async function persistDraftNow() {
  if (ReportData.readOnly) return;
  clearTimeout(saveTimer);
  saveTimer = null;
  const saved = await ReportData.save(STORAGE_KEY, "valuation-general", {
    values: collectValues(),
    postalAddressMode: addressAutofill?.mode || undefined,
    exampleFill: exampleAssistance?.serialize(),
    preparationMethod: state.preparationMethod,
    uploadType: byId("valuation-upload-type")?.value || "",
    practiceOffline: state.practiceOffline || null,
    floorCount: state.floorCount,
    documentCount: state.documentCount,
    matchedSiteFields: state.matchedSiteFields,
    photos: state.photos,
    map: state.map,
  }, String(state.schema.version || "3"));
  state.photos = Array.isArray(saved.photos) ? saved.photos : [];
  state.map = saved.map || null;
  renderPreviews();
  byId("status").textContent = ReportData.localOnly ? "Saved locally" : "Saved";
  byId("status").classList.remove("is-saving");
  byId("status").removeAttribute("aria-label");
  if (state.generatedChangeAcknowledged && ReportData.taskCode) await ReportData.refreshTask();
}
function saveDraft() {
  if (ReportData.readOnly) return;
  clearTimeout(saveTimer);
  byId("status").classList.add("is-saving");
  byId("status").setAttribute("aria-label", ReportData.localOnly ? "Saving draft locally" : "Saving draft");
  saveTimer = setTimeout(() => persistDraftNow().catch((error) => {
    byId("status").textContent = error.message || "Draft save failed";
    byId("status").classList.remove("is-saving");
  }), 700);
}
async function restoreDraft() {
  try { return await ReportData.load(STORAGE_KEY); }
  catch (error) {
    byId("status").textContent = error.message || "Draft could not be restored";
    return null;
  }
}
function isOpenSite(category = byId("property.category")?.value) {
  return category?.endsWith("_plot") === true;
}

function applyRules() {
  const category = byId("property.category")?.value || "",
    hasBuilding = category.includes("land_building"),
    index = sectionPlan.findIndex((x) => x.id === "building_floors");
  const online = !HAS_PREPARATION_CHOICE || state.preparationMethod === "online";
  if (HAS_PREPARATION_CHOICE) {
    document.body.dataset.valuationPreparation = state.preparationMethod;
    window.dispatchEvent(new CustomEvent("sln:valuation-preparation-changed"));
  }
  sectionPlan.forEach((section, sectionIndex) => {
    const alwaysVisible = section.id === "setup" || section.id === "preparation";
    const visible = alwaysVisible || (section.id === "offline" ? state.preparationMethod === "offline" : online);
    const finalVisible = section.id === "building_floors" ? visible && hasBuilding : visible;
    state.sections[sectionIndex].toggleAttribute("hidden", !finalVisible);
    document.querySelectorAll(`[data-section-index="${sectionIndex}"]`).forEach((button) => button.toggleAttribute("hidden", !finalVisible));
    state.sections[sectionIndex].querySelectorAll("input,select,textarea,button").forEach((control) => {
      if (!control.dataset.preparationMethod) control.disabled = !finalVisible || control.dataset.practiceSubmitted === "true" || control.dataset.assignmentLocked === "true";
    });
  });
  if (!ReportData.readOnly) {
    const status = byId("property.status");
    if (status && isOpenSite(category)) {
      status.value = "existing";
      status.disabled = true;
    }
    const use = category.split("_")[0];
    for (const kind of ["residential", "commercial", "industrial"]) {
      const field = byId("property.area." + kind);
      if (field && use) {
        field.checked = kind === use;
        field.disabled = true;
      }
    }
    for (const button of document.querySelectorAll(".fill-included")) {
      button.textContent = isOpenSite(category) ? "Fill blank items as N/A" : "Fill blank items as Included";
    }
  }
  byId("preview-report").toggleAttribute("hidden", !online);
  byId("generate-docx").toggleAttribute("hidden", !online);
  const showSale = byId("sale_agreement.used")?.checked === true;
  document
    .querySelector('[data-field="sale_agreement.details"]')
    ?.toggleAttribute("hidden", !showSale);
  document
    .querySelector('[data-field="sale_agreement.value"]')
    ?.toggleAttribute("hidden", !showSale);
  if (state.current === index && !hasBuilding) show(index + 1);
  else if (state.sections[state.current]?.hidden) show(sectionPlan.findIndex((section) => section.id === "preparation"));
  else updateSectionNavigation();
  exampleAssistance?.refresh();
  constructionSummary?.refresh();
}
function wireInputs() {
  document
    .querySelectorAll(
      "#valuation-form input,#valuation-form select,#valuation-form textarea",
    )
    .forEach((i) => {
      if (i.type === "file" || i.dataset.preparationMethod || i.hasAttribute("data-site-match") || i.dataset.wired) return;
      i.dataset.wired = "1";
      i.addEventListener("focus", () => {
        i.dataset.previousValue = i.value;
        i.dataset.previousChecked = String(i.checked);
      });
      if (i.type === "checkbox" || i.type === "radio") {
        i.addEventListener("click", (event) => {
          if (!confirmReportInvalidation()) event.preventDefault();
        });
      } else if (i.tagName !== "SELECT" && i.type !== "file") {
        i.addEventListener("beforeinput", (event) => {
          if (!confirmReportInvalidation()) event.preventDefault();
        });
      }
      i.addEventListener("input", () => {
        if (i.id === "property.category") return;
        if (i.id === "institution.type") applyInstitutionOptions();
        addressAutofill?.changed(i.id);
        calculateAll(i.id);
        markDirty();
        saveDraft();
      });
      i.addEventListener("change", () => {
        if (!confirmReportInvalidation()) {
          i.value = i.dataset.previousValue ?? i.value;
          if (i.type === "checkbox" || i.type === "radio") i.checked = i.dataset.previousChecked === "true";
          return;
        }
        i.dataset.previousValue = i.value;
        i.dataset.previousChecked = String(i.checked);
        if (i.id === "institution.type") applyInstitutionOptions();
        addressAutofill?.changed(i.id);
        calculateAll(i.id);
        applyRules();
        markDirty();
        saveDraft();
      });
    });
  ValuationWriting.wireNarratives(byId("valuation-form"), confirmReportInvalidation);
  exampleAssistance?.refresh();
}



// Page assembly and report-generation event wiring.
async function init() {
  const [schema, draft] = await Promise.all([
    window.__VALUX_VALUATION_SCHEMA__ || fetch("/api/schema").then((r) => r.json()),
    restoreDraft(),
  ]);
  state.schema = schema;
  state.practiceOffline = draft?.practiceOffline || null;
  const labels = Object.fromEntries(
      state.schema.groups.map((g) => [g.id, g.label]),
    ),
    host = byId("groups"),
    hasSavedDraft = Boolean(draft?.values && Object.keys(draft.values).length),
    taskValues = linkedTaskValues(),
    revaluation = currentTask()?.reportGroup === "revaluation",
    fromPriorValuation = revaluation || Boolean(currentTask()?.loanReferenceId),
    contextReference = window.__VALUX_BUSINESS_CONTEXT__?.referenceEstimate,
    referenceSeed = !fromPriorValuation && !ReportData.readOnly && !hasSavedDraft
      && contextReference?.taskCode && contextReference.taskCode === currentTask()?.referenceEstimationId
      ? referenceEstimateSeed(contextReference)
      : null,
    initialValues = {
      ...(referenceSeed?.values || {}),
      ...(draft?.values || {}),
      ...(ReportData.readOnly ? {} : taskValues),
    };
  if (fromPriorValuation) {
    Object.assign(initialValues, draft?.values || {});
    Object.assign(initialValues, {
      "institution.type": taskValues["institution.type"],
      "bank.name": taskValues["bank.name"],
      "bank.branch": taskValues["bank.branch"],
    });
  }
  if (revaluation) {
    document.title = currentTask().reportLabel;
    const title = document.querySelector(".report-shell-title strong, header h1");
    if (title) title.textContent = currentTask().reportLabel;
    for (const field of [...(state.schema.setup_fields || []), ...state.schema.fields]) {
      field.label = RetrospectiveValuation.revaluationLabel(field.label);
    }
  }
  state.preparationMethod = HAS_PREPARATION_CHOICE
    ? (draft?.preparationMethod || (currentTask()?.retrospectiveReady ? "offline" : (currentTask()?.reportGeneratedAt || ReportData.preview()?.id ? "online" : "")))
    : "online";
  state.floorCount = Math.max(1, draft?.floorCount || referenceSeed?.floorCount || 1);
  state.documentCount = Math.max(1, draft?.documentCount || 1);
  state.photos = Array.isArray(draft?.photos) ? draft.photos : [];
  state.map = draft?.map || null;
  sectionPlan.forEach((section, index) => {
    let panel;
    if (section.id === "preparation") {
      panel = window.RetrospectiveValuation.preparationPanel("valuation-general", state.preparationMethod, setPreparationMethod);
    } else if (section.id === "offline") {
      panel = window.RetrospectiveValuation.offlinePanel("valuation-general", draft?.uploadType, {
        uploadTypeChanged: async () => { await persistDraftNow(); markDirty(); },
        practiceSaved: state.practiceOffline,
        practiceChanged: async (value) => { state.practiceOffline = value; await persistDraftNow(); },
      });
    } else {
      panel = ValuxUI.valuationPanel(section.label, { "data-group": section.id });
    }
    if (section.id === "setup") {
      RetrospectiveValuation.displayRevaluationSource(panel, currentTask());
      addSubgroup(panel, "Property Classification", state.schema.setup_fields.filter((field) => field.id.startsWith("property.")));
      addSubgroup(panel, "Institution Details", state.schema.setup_fields.filter((field) => !field.id.startsWith("property.")));
      addSubgroup(
        panel,
        "Report Details",
        state.schema.fields.filter(
          (f) => groupId(f.group) === "report" && !excluded.has(f.id),
        ),
      );
    } else if (section.id === "media") {
      addMedia(panel);
    } else if (!["preparation", "offline"].includes(section.id))
      section.groups.forEach((g) => {
        if (g === "documents") {
          addDocumentSection(panel);
          return;
        }
        const fields = state.schema.fields.filter(
          (f) =>
            groupId(f.group) === g &&
            !excluded.has(f.id) &&
            !f.id.startsWith("building.floors."),
        );
        addSubgroup(panel, g === "valuation" ? "Value Conclusions" : (labels[g] || title(g)), fields, g);
        if (g === "land") addLandCalculator(panel);
        if (g === "floors") addFloorSection(panel);
      });
    host.append(panel);
    if (section.id === "property") renderDocuments(initialValues);
    if (section.id === "building_floors") renderFloors(initialValues);
    state.sections.push(panel);
  });
  ValuxUI.paintReportNav(byId("nav"), sectionPlan, { onSelect: show });
  const valuationPanel = state.sections[sectionPlan.findIndex((section) => section.id === "valuation")],
    abstractBlock = valuationPanel.querySelector(".subgroup");
  if (abstractBlock) {
    [
      "abstract.land",
      "abstract.building",
      "abstract.total",
      "abstract.present_market_value",
    ].forEach((id) =>
      abstractBlock
        .querySelector(".grid")
        .append(calculatedField(id, title(id.split(".").pop()))),
    );
  }
  const blocks = valuationPanel.querySelectorAll(".subgroup"),
    valBlock = blocks[blocks.length - 1];
  if (valBlock) {
    [
      "valuation.present_market_value",
      "valuation.realizable_value",
      "valuation.distress_value",
    ].forEach((id) =>
      valBlock
        .querySelector(".grid")
        .append(calculatedField(id, title(id.split(".").pop()))),
    );
  }
  calculations = window.ValuationCalculations.create("general", byId("valuation-form"), {
    floorCount: () => state.floorCount || 1,
    beforeReset: confirmReportInvalidation,
    onReset: () => { markDirty(); saveDraft(); },
  });
  if (Object.keys(initialValues).length) {
    const type =
      initialValues["institution.type"] ||
      institutionTypeFor(initialValues["bank.name"]);
    setValues({ ...initialValues, "institution.type": type });
    applyInstitutionOptions();
    setValues(initialValues);
    if (ReportData.taskCode && currentTask()) {
      lockAssignmentBankFields(taskValues);
    }
    if (!ReportData.readOnly) {
      Object.entries(taskValues).forEach(([id, value]) => {
        if (initialValues[id] === value) FormTabOrder.mark(byId(id));
      });
    }
    renderDocuments(initialValues);
    renderFloors(initialValues);
    if (draft?.values && Object.values(draft.values).some((value) => String(value ?? "").trim()))
      byId("status").textContent = "Draft restored";
  } else applyInstitutionOptions();
  document.querySelectorAll("[data-site-match-group]").forEach((block) => {
    const group = block.dataset.siteMatchGroup;
    const fieldType = group === "boundaries" ? "boundary" : "dimension";
    const pairs = ["north", "south", "east", "west"].map(direction =>
      ["deed", "actual"].map(side => byId(["property", fieldType, direction, side].join("."))),
    );
    ValuationSiteMatch.install(block, pairs, {
      saved: draft?.matchedSiteFields?.[group], matchedGroups: state.matchedSiteFields,
      beforeEdit: confirmReportInvalidation, markDirty, saveDraft, examples: () => exampleAssistance,
    });
  });
  constructionSummary = ValuationConstruction.install(byId("floor-valuation-section"), {
    values: initialValues, getValues: collectValues, floorCount: () => state.floorCount,
    configure: configureFloors, beforeEdit: confirmReportInvalidation,
    changed: () => { calculateAll(); markDirty(); saveDraft(); },
  });
  const buildingValue = byId("abstract.building");
  if (buildingValue) buildingValue.readOnly = true;
  calculations.restore(initialValues);
  addressAutofill = ValuationWriting.installAddress(byId("valuation-form"), "general", draft?.postalAddressMode, {
    beforeEdit: confirmReportInvalidation,
    onEdit: (changesReport) => { if (changesReport) markDirty(); saveDraft(); },
    hasRetainedReport: Boolean(currentTask()?.reportGeneratedAt || ReportData.preview()?.id),
  });
  wireInputs();
  calculateAll();
  applyRules();
  show(0);
  exampleAssistance = ValuationExamples.install(byId("valuation-form"), "general", {
    saved: draft?.exampleFill,
    savedValues: initialValues,
    assignmentFields: new Set(Object.keys(linkedTaskValues())),
    available: () => state.preparationMethod !== "offline",
    beforeEdit: confirmReportInvalidation,
    updateSections: applyRules,
    afterBulk: (changed) => {
      if (changed.length) {
        if (changed.includes("institution.type")) applyInstitutionOptions();
        changed.forEach((id) => addressAutofill?.changed(id));
        calculateAll();
        applyRules();
        markDirty();
      }
      saveDraft();
    },
  });
  const restoredPreview = ReportData.preview();
  if (restoredPreview?.id && state.photos.length && state.map) {
    state.previewId = restoredPreview.id;
    state.previewReady = true;
    byId("generate-docx").disabled = Boolean(window.WorkflowAccess?.isReadOnly?.());
    byId("status").textContent = "Latest preview restored";
  }
}
byId("previous").onclick = () => moveSection(-1);
byId("next").onclick = () => moveSection(1);
byId("valuation-form").addEventListener("click", (e) => {
  if (e.target.dataset.format) state.format = e.target.dataset.format;
});
byId("preview-report").onclick = async () => {
  const form = byId("valuation-form");
  if (!validateRequiredFields(form) || state.processing) return;
  const status = byId("status");
  status.textContent = "Building preview…";
  setProcessing(
    true,
    "Creating report preview",
    "Checking the saved report; generating and rendering only when its inputs have changed…",
  );
  const cancel = ReportProcessing.cancellation(byId("processing"));
  try {
    await persistDraftNow();
    const response = await fetch("/api/preview", {
      signal: cancel.signal,
      method: "POST",
      headers: await ReportData.requestHeaders({ "Content-Type": "application/json" }, { preview: true }),
      body: JSON.stringify(ReportData.requestPayload(reportPayload())),
    }).then(async (r) => {
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || "Preview failed");
      return data;
    });
    if (cancel.signal.aborted) return;
    byId("preview-frame").src = response.preview;
    byId("preview-modal").hidden = false;
    state.previewId = response.preview_id;
    state.previewReady = true;
    ReportData.setPreview({ id: response.preview_id, url: response.preview });
    status.textContent = "Preview ready";
  } catch (error) {
    if (cancel.signal.aborted) { status.textContent = "Preview cancelled"; return; }
    status.textContent = "Preview failed";
    alert(reportErrorMessage(error, "The preview could not be created. Check your connection and try again."));
  } finally {
    if (cancel.signal.aborted) status.textContent = "Preview cancelled";
    cancel.dispose();
    setProcessing(false);
  }
};
byId("close-preview").onclick = () => {
  byId("preview-modal").hidden = true;
};
byId("preview-modal").onclick = (e) => {
  if (e.target === byId("preview-modal")) byId("preview-modal").hidden = true;
};
function validateGeneralBeforeGenerate() {
  if (!state.previewReady) {
    alert("Please preview the latest report before downloading.");
    return false;
  }
  return !state.processing && validateRequiredFields(byId("valuation-form"));
}

async function generateGeneralReport({ format = "docx", completeAndEmail = false, workNote = "" } = {}) {
  state.format = format;
  if (!validateGeneralBeforeGenerate()) return null;
  const status = byId("status");
  status.textContent = completeAndEmail
    ? `Generating ${format.toUpperCase()} & sending email…`
    : `Generating ${format.toUpperCase()}…`;
  setProcessing(
    true,
    completeAndEmail ? `Generating ${format.toUpperCase()} & emailing team` : `Generating ${format.toUpperCase()} report`,
    format === "pdf"
      ? "Creating the Word report and converting it to PDF…"
      : "Creating the editable Word report…",
  );
  try {
    await persistDraftNow();
    const bodyPayload = reportPayload(format);
    if (completeAndEmail) {
      bodyPayload.completeAndEmail = true;
      bodyPayload.workNote = workNote;
    }
    const response = await fetch("/api/generate", {
      method: "POST",
      headers: await ReportData.requestHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(ReportData.requestPayload(bodyPayload)),
    }).then(async (r) => {
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || "Generation failed");
      return data;
    });
    status.textContent = completeAndEmail ? "Generated & Completed" : "Generated";
    state.generatedChangeAcknowledged = false;
    window.dispatchEvent(new CustomEvent("sln:report-generated", {
      detail: {
        format,
        download: response.download,
        filename: response.filename || (response.download || "").split("/").pop(),
        registered: response.registered === true,
        task: response.task || null,
      },
    }));
    if (!completeAndEmail) location.href = response.download;
    return response;
  } catch (error) {
    status.textContent = "Generation failed";
    alert(reportErrorMessage(error, "The report could not be generated. Check your connection and try again."));
    return null;
  } finally {
    setProcessing(false);
  }
}

ValuxGenerateMenu.attach(byId("generate-docx"), {
  originalFormat: "docx",
  originalLabel: "Download DOCX",
  pdfLabel: "Download PDF",
  emailOriginalLabel: "Generate DOCX & Send Email",
  emailPdfLabel: "Generate PDF & Send Email",
  direction: "up",
  taskCode: () => ReportData.taskCode || "",
  canCompleteAndEmail: () => ValuxGenerateMenu.canCompleteTask(currentTask()),
  validateBeforePrompt: () => validateGeneralBeforeGenerate(),
  onSelect: (opts) => generateGeneralReport(opts),
});

byId("valuation-form").addEventListener("submit", (e) => {
  e.preventDefault();
});
init();
}
