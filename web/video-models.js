const legacyModel = "wan3.0-video";
const legacyCatalog = {[legacyModel]: {label: "Wan 3.0", maxDuration: 30, maxImages: 10}};

export function videoCatalog(config) {
  return config?.videoModels || legacyCatalog;
}

export function videoProfile(config, model) {
  const catalog = videoCatalog(config);
  return catalog[model || config?.videoModel || legacyModel] || catalog[legacyModel];
}

export function videoOptions(config, selected, esc) {
  const catalog = videoCatalog(config);
  const current = selected || config?.videoModel || legacyModel;
  return Object.entries(catalog).map(([id, profile]) =>
    `<option value="${esc(id)}"${id === current ? " selected" : ""}>${esc(profile.label)}</option>`).join("");
}
