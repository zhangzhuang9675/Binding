export function parseHashRoute(hash = window.location.hash) {
  const value = String(hash || "").replace(/^#/, "");
  const separator = value.indexOf("?");
  const path = separator < 0 ? value : value.slice(0, separator);
  const query = separator < 0 ? "" : value.slice(separator + 1);
  const [module = "", section = ""] = path.split("/");
  return { module, section, params: new URLSearchParams(query) };
}

export function buildHashRoute(module, section = "", values = {}) {
  const params = values instanceof URLSearchParams ? new URLSearchParams(values)
    : new URLSearchParams(Object.entries(values).filter(([, value]) => value != null && value !== ""));
  const query = params.toString();
  return `#${module}${section ? `/${section}` : ""}${query ? `?${query}` : ""}`;
}
