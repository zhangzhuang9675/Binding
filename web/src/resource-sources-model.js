export const SOURCE_KINDS = [
  {value: "html", label: "普通网页", description: "读取公开 HTTPS 网页，可配置搜索和分页参数。"},
  {value: "rss", label: "RSS 订阅", description: "读取公开 HTTPS 订阅，按已读取内容搜索与分页。"},
  {value: "telegram", label: "Telegram 公开频道", description: "内置采集公开频道，无需 Telegram token；多个频道请分别添加来源。"},
  {value: "cloudsaver", label: "CloudSaver 服务", description: "连接你部署的 CloudSaver，需要用户名和密码；API token 可选，失效时重新登录。"},
  {value: "pansou", label: "PanSou 服务", description: "连接你部署的 PanSou 搜索服务，可选填 API token。"},
  {value: "pansousuo", label: "盘搜所公共 API", description: "连接盘搜所公开搜索 API，建议按服务频率使用；可作为 PanSou 的备用来源。"},
  {value: "net", label: "net 服务", description: "连接兼容 task_suggestions 的 net 服务，请自行填写服务地址。"},
];

export const isServiceSource = kind => ["cloudsaver", "pansou", "pansousuo", "net"].includes(kind);
export const sourceKindLabel = kind => SOURCE_KINDS.find(row => row.value === kind)?.label || "普通网页";
export const canInspectSource = source => ["html", "rss", "telegram"].includes(source?.kind || "html");
export const canParseSource = source => ["html", "rss"].includes(source?.kind || "html");

function identity(row) {
  return JSON.stringify([row.kind || "html", (row.url || "").trim().replace(/\/+$/, ""), (row.username || "").trim()]);
}

export function sourceDraft(raw = {}) {
  const row = {
    id: raw.id || "", name: raw.name || "", url: raw.url || "", kind: raw.kind || "html",
    enabled: raw.enabled !== false, search_param: raw.search_param ?? "s", page_param: raw.page_param ?? "page",
    username: raw.username || "", proxy_url: raw.proxy_url || "",
    password_configured: raw.password_configured === true, api_token_configured: raw.api_token_configured === true,
    password: "", api_token: "", clear_password: false, clear_api_token: false,
  };
  return {...row, _credentialIdentity: identity(row)};
}

export function newSourceDraft(kind = "html", id = `source-${Date.now()}`) {
  return sourceDraft({id, kind, enabled: !isServiceSource(kind)});
}

export function changeSourceDraft(row, key, value) {
  const next = {...row, [key]: value};
  if (key === "kind" && value !== row.kind) {
    next.password = ""; next.api_token = "";
    next.clear_password = false; next.clear_api_token = false;
    next.username = ""; next.proxy_url = "";
    if (isServiceSource(value)) next.enabled = false;
  }
  if (key === "clear_password" && value) next.password = "";
  if (key === "clear_api_token" && value) next.api_token = "";
  return next;
}

export function credentialState(row, key) {
  if (row[`clear_${key}`]) return "cleared";
  if (row[key]) return "replacement";
  if (row[`${key}_configured`] && identity(row) !== row._credentialIdentity) return "identity_changed";
  return row[`${key}_configured`] ? "configured" : "unconfigured";
}

export function sourcePayload(row) {
  return {
    id: row.id, name: row.name, url: row.url, kind: row.kind || "html", enabled: row.enabled !== false,
    search_param: row.search_param || "s", page_param: row.page_param || "page",
    username: isServiceSource(row.kind) ? row.username || "" : "",
    proxy_url: isServiceSource(row.kind) || row.kind === "telegram" ? row.proxy_url || "" : "",
    password: isServiceSource(row.kind) ? row.password || "" : "",
    api_token: isServiceSource(row.kind) ? row.api_token || "" : "",
    clear_password: row.clear_password === true, clear_api_token: row.clear_api_token === true,
  };
}

const ERROR_LABELS = {
  unconfigured: "服务配置不完整，请核对地址和凭据", auth_required: "服务需要认证，请核对凭据",
  network: "网络连接失败", fetch_failed: "无法读取来源", timeout: "读取超时",
  challenge: "来源要求人工验证", invalid_response: "来源响应格式不正确",
  channel_unavailable: "公开频道不可访问", unsafe_url: "来源地址未通过安全检查",
  invalid_source: "来源配置不正确", response_too_large: "来源内容过大", unavailable: "来源暂不可用",
  unsupported_page: "该服务不支持后续页，请重新搜索",
};
export const sourceErrorLabel = code => ERROR_LABELS[code] || "来源暂不可用";
