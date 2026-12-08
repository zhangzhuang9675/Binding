function resolveRoute(module, section, params) {
  if (module === "followup" || (module === "resources" && section === "followup")) {
    const view = module === "followup" ? section : params.get("view");
    if (view === "events" || view === "completed") {
      params.set("view", view);
      return {module: "history", section: "followup", params};
    }
    params.delete("view");
    if (view === "register") return {module: "updates", section: "settings", params};
    return {module: "resources", section: params.has("work_key") ? "detail" : "register", params};
  }
  return { module, section, params };
}

export function parseHashRoute(hash = window.location.hash) {
  const value = String(hash || "").replace(/^#/, "");
  const separator = value.indexOf("?");
  const path = separator < 0 ? value : value.slice(0, separator);
  const query = separator < 0 ? "" : value.slice(separator + 1);
  const [module = "", section = ""] = path.split("/");
  return resolveRoute(module, section, new URLSearchParams(query));
}

export function buildHashRoute(module, section = "", values = {}) {
  const params = values instanceof URLSearchParams ? new URLSearchParams(values)
    : new URLSearchParams(Object.entries(values).filter(([, value]) => value != null && value !== ""));
  const route = resolveRoute(module, section, params);
  const query = route.params.toString();
  return `#${route.module}${route.section ? `/${route.section}` : ""}${query ? `?${query}` : ""}`;
}
