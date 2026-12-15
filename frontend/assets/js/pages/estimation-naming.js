/** Estimation display labels mirrored by estimation/presentation.py. */
(function (global) {
  "use strict";
  const floorKeys = ["cellar", "stilt", "ground", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth"];
  const abbreviations = {cellar: "Cellar", stilt: "Stilt", ground: "GF", first: "FF", second: "SF", third: "TF", fourth: "4F", fifth: "5F", sixth: "6F", seventh: "7F", eighth: "8F", ninth: "9F", tenth: "10F"};
  const modern = (state) => state.details?.identityVersion === 2 || Object.hasOwn(state.details || {}, "workAddress");
  function name(component) {
    return String(component.name || "Building").replace(/\s+/g, " ").trim()
      .replace(/^Residential Building\s*\/?\s*Block\s*(\d+)$/i, "Building $1")
      .replace(/^RCC (?:Commercial )?Building\s*(\d+)$/i, "Building $1")
      .replace(/Office\s*\/\s*Amenity Building/i, "Office Building");
  }
  function label(state, component, sheet) {
    if (!sheet) return modern(state) ? name(component) : component.name;
    if (!modern(state)) return `${component.name} - ${sheet.label}`;
    const buildings = state.components.filter((item) => item.sheets?.length).length;
    return buildings > 1 ? `${name(component)} ${sheet.typicalFloorKeys?.length > 1 ? sheet.label : abbreviations[sheet.key] || sheet.label}` : sheet.label;
  }
  function abstractLabel(state, component, sheet) {
    const floors = sheet?.typicalFloorKeys || [];
    if (floors.length < 2) return label(state, component, sheet);
    const names = floors.map((key) => abbreviations[key] || key.replace(/^upper_(\d+)$/, (_, index) => `${Number(index) + 1}F`));
    const prefix = state.components.filter((item) => item.sheets?.length).length > 1 ? `${name(component)}: ` : "";
    return `Cost of construction for ${prefix}${names.slice(0, -1).join(", ")} & ${names.at(-1)}`;
  }
  function compact(state) {
    if (state.propertyType !== "residential" || state.components.length !== 1) return false;
    const sheets = state.components[0].sheets || [];
    return sheets.length > 0 && sheets.every((sheet) => Math.max(Number(sheet.level || 0), ...(sheet.typicalFloorKeys || []).map((key) => floorKeys.includes(key) ? floorKeys.indexOf(key) - 1 : 99)) <= 3);
  }
  function worksheetNames(state) {
    if (!state.components.length) return [];
    const titles = compact(state) ? [] : ["Abstract"];
    const used = new Set(titles.map((title) => title.toLowerCase()));
    for (const component of state.components) {
      const sheets = (component.sheets || []).slice().sort((left, right) => left.level - right.level);
      for (const sheet of sheets.length ? sheets : [null]) {
        const title = !modern(state) && sheet?.typicalFloorKeys?.length > 1 ? sheet.label : label(state, component, sheet);
        const normalized = String(title || "Estimate").replace(/[\\/?*[\]:]/g, " ").replace(/\s+/g, " ").trim();
        const characters = Array.from(normalized).slice(0, 31);
        const base = characters.join("").trim() || "Estimate";
        let unique = base;
        for (let index = 2; used.has(unique.toLowerCase()); index += 1) {
          const suffix = " (" + index + ")";
          unique = Array.from(base).slice(0, 31 - suffix.length).join("") + suffix;
        }
        used.add(unique.toLowerCase());
        titles.push(unique);
      }
    }
    return titles;
  }
  function groundOnly(state) {
    const sheets = state.components[0]?.sheets || [];
    return state.propertyType === "residential" && state.components.length === 1 && sheets.length === 1 && sheets[0].key === "ground" && !sheets[0].typicalFloorKeys?.length
      && !(state.details.customComponentEstimates || []).some((item) => String(item.description || "").trim() || item.amount != null && item.amount !== "");
  }
  global.EstimationNaming = {label, abstractLabel, compact, groundOnly, worksheetNames};
})(window);
