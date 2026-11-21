import {isServiceSource} from "./resource-sources-model.js";

const TRACKING_PARAMETER = /^(utm_[^=]+|fbclid|gclid|dclid|msclkid|mc_cid|mc_eid|ref|referrer|source)$/i;

function text(...values) {
  for (const value of values) {
    if (typeof value === "string" && value.trim()) return value.trim();
    if (typeof value === "number" && Number.isFinite(value)) return String(value);
  }
  return "";
}

function list(value) {
  return Array.isArray(value) ? value : [];
}

function unique(values) {
  return [...new Set(values.filter(value => value != null && String(value).trim()).map(value => String(value).trim()))];
}

export const TRANSFERABLE_DRIVES = ["baidu", "quark"];

const DRIVE_HOSTS = {
  "pan.baidu.com": "baidu",
  "pan.quark.cn": "quark",
  "drive.uc.cn": "uc",
  "www.alipan.com": "aliyun",
  "alipan.com": "aliyun",
  "www.aliyundrive.com": "aliyun",
  "aliyundrive.com": "aliyun",
  "115.com": "115",
  "www.115.com": "115",
  "123pan.com": "123",
  "www.123pan.com": "123",
  "cloud.189.cn": "tianyi",
  "pan.xunlei.com": "xunlei",
};

export function canonicalizeUrl(value) {
  const input = text(value);
  if (!input) return "";
  try {
    const parsed = new URL(input);
    parsed.hash = "";
    const params = [...parsed.searchParams.entries()]
      .filter(([key]) => !TRACKING_PARAMETER.test(key))
      .sort(([a], [b]) => a.localeCompare(b));
    parsed.search = "";
    for (const [key, val] of params) parsed.searchParams.append(key, val);
    parsed.hostname = parsed.hostname.toLowerCase();
    if ((parsed.protocol === "https:" && parsed.port === "443") || (parsed.protocol === "http:" && parsed.port === "80")) parsed.port = "";
    return parsed.toString().replace(/\/$/, "");
  } catch {
    return input.replace(/[?#].*$/, "").replace(/\/$/, "");
  }
}

export function candidateKey(candidate = {}) {
  if (text(candidate.candidate_key)) return `id:${text(candidate.candidate_key)}`;
  const explicit = text(candidate.id, candidate.candidate_id);
  if (explicit) return `id:${explicit}`;
  if (candidate.stable_key) return candidate.stable_key;
  const url = canonicalizeUrl(candidate.canonical_url || candidate.url || candidate.source_url || candidate.original_url);
  if (url) return `url:${url}`;
  const source = text(candidate.source_id, candidate.source_name);
  const title = text(candidate.normalized_title, candidate.title, candidate.name);
  return `fallback:${source}:${title}`;
}

function sourceEvidence(raw) {
  const rows = [];
  const values = [...list(raw.sourceEvidence), ...list(raw.source_evidence), ...list(raw.sources), ...list(raw.evidence)];
  if (raw.source_id || raw.source_name || raw.source_url || raw.url) values.unshift(raw);
  for (const item of values) {
    if (typeof item === "string") {
      rows.push({source_id: "", source_name: "", url: canonicalizeUrl(item), source_url: item});
      continue;
    }
    if (!item || typeof item !== "object") continue;
    const sourceUrl = text(item.source_url, item.url, item.original_url);
    rows.push({
      source_id: text(item.source_id, item.id),
      source_name: text(item.source_name, item.name),
      url: canonicalizeUrl(item.canonical_url || sourceUrl),
      source_url: sourceUrl,
      found_at: text(item.found_at, item.discovered_at),
    });
  }
  const seen = new Set();
  return rows.filter(row => {
    const key = `${row.source_id}:${row.url || row.source_url}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return row.source_id || row.source_name || row.url || row.source_url;
  });
}

export function normalizeAssociation(value) {
  const raw = Array.isArray(value) ? {candidates: value} : (value && typeof value === "object" ? value : {});
  const candidates = list(raw.candidates || raw.matches || raw.possibilities || raw.associations).map(item => {
    if (!item || typeof item !== "object") return {work_key: "", resource_id: null, formal_title: text(item)};
    return {
      work_key: text(item.work_key, item.key),
      resource_id: item.resource_id ?? item.id ?? null,
      formal_title: text(item.formal_title, item.display_title, item.title),
      year: item.year ?? null,
      season: item.season ?? null,
    };
  });
  const workKey = text(raw.work_key, raw.work?.work_key, raw.selected?.work_key);
  const resourceId = raw.resource_id ?? raw.resource?.id ?? raw.selected?.resource_id ?? null;
  const directTitle = text(raw.formal_title, raw.display_title, raw.title, raw.work?.formal_title, raw.resource?.title);
  let status = text(raw.status, raw.association_status, raw.state).toLowerCase();
  if (raw.ambiguous === true) status = "ambiguous";
  if (["associated", "registered", "matched", "linked"].includes(status)) status = "matched";
  else if (["ambiguous", "needs_review", "review"].includes(status)) status = "ambiguous";
  else if (["none", "unmatched", "missing", "not_found"].includes(status)) status = "none";
  else if (!status) status = workKey || resourceId != null ? "matched" : candidates.length > 1 ? "ambiguous" : "none";
  if (status === "matched" && !workKey && resourceId == null) status = candidates.length > 1 ? "ambiguous" : "none";
  const selected = candidates.length === 1 ? candidates[0] : null;
  return {
    status,
    work_key: workKey,
    resource_id: resourceId,
    formal_title: directTitle || selected?.formal_title || "",
    candidates,
    reason: text(raw.reason, raw.message, raw.hint),
    confidence: raw.confidence ?? null,
  };
}

export function normalizeCandidate(value = {}) {
  const raw = value && typeof value === "object" ? value : {};
  const sourceUrl = text(raw.source_url, raw.url, raw.original_url);
  const cloudLinks = unique([
    ...list(raw.cloud_links),
    ...list(raw.drive_links),
    ...list(raw.links),
    ...[raw.baidu_url, raw.quark_url],
  ]);
  const item = {
    ...raw,
    id: raw.id ?? raw.candidate_id ?? null,
    candidate_id: raw.candidate_id ?? raw.id ?? null,
    candidate_key: text(raw.candidate_key),
    stable_key: candidateKey(raw),
    title: text(raw.title, raw.name, raw.display_title) || "未命名候选",
    normalized_title: text(raw.normalized_title, raw.title, raw.name),
    url: sourceUrl,
    canonical_url: canonicalizeUrl(raw.canonical_url || sourceUrl),
    source_id: text(raw.source_id),
    source_name: text(raw.source_name),
    poster_url: text(raw.poster_url, raw.poster, raw.image_url),
    published_at: text(raw.published_at, raw.pub_date, raw.published, raw.date),
    tags: unique([...list(raw.tags), ...list(raw.labels)]),
    drive: text(raw.drive, raw.cloud_type, raw.drive_type),
    cloud_type: text(raw.cloud_type, raw.drive, raw.drive_type),
    cloud_links: cloudLinks,
    status: text(raw.status, raw.processing_status) || "new",
    first_seen_at: text(raw.first_seen_at, raw.discovered_at, raw.found_at),
    last_seen_at: text(raw.last_seen_at, raw.updated_at, raw.found_at),
    sourceEvidence: sourceEvidence(raw),
    association: normalizeAssociation(raw.association || raw.associations || raw.work_association || raw.association_result),
  };
  if (!item.sourceEvidence.length && item.source_id) {
    item.sourceEvidence = [{source_id: item.source_id, source_name: item.source_name, url: item.canonical_url, source_url: item.url, found_at: item.first_seen_at}];
  }
  return item;
}

export function candidateDrives(candidate = {}) {
  const item = normalizeCandidate(candidate);
  const drives = new Set();
  for (const value of [item.drive, item.cloud_type]) {
    if (typeof value === "string" && value.trim()) drives.add(value.trim().toLowerCase());
  }
  for (const link of item.cloud_links) {
    try {
      const drive = DRIVE_HOSTS[new URL(link).hostname.toLowerCase()];
      if (drive) drives.add(drive);
    } catch {
      // Keep malformed historical links visible as evidence.
    }
  }
  return [...drives];
}

export function readableCandidateSource(candidate, sources = []) {
  const item = normalizeCandidate(candidate);
  const httpsUrl = value => {
    const url = new URL(value);
    if (url.protocol !== "https:" || url.port || url.username || url.password) throw new Error("Invalid source URL");
    return url;
  };
  const identifiers = unique([item.source_id, ...item.sourceEvidence.map(row => row.source_id)]);
  for (const identifier of identifiers) {
    const source = sources.find(row => String(row.id) === identifier && row.enabled !== false);
    if (!source) continue;
    // Service results retain source evidence, while their URLs point at a share
    // host. The backend validates the persisted evidence before local prefill.
    if (isServiceSource(source.kind)) return identifier;
    try {
      const candidateUrl = httpsUrl(item.url);
      const host = httpsUrl(source.url).hostname;
      // Keep aliases aligned with resource_discovery.source_hosts; arbitrary
      // subdomains still require their own configured source.
      const hosts = [host];
      if (host.startsWith("www.")) hosts.push(host.slice(4));
      else if (host.split(".").length === 2 && !/^\d+$/.test(host.replaceAll(".", ""))) hosts.push(`www.${host}`);
      if (hosts.includes(candidateUrl.hostname)) return identifier;
    } catch { /* Skip invalid source drafts. */ }
  }
  return "";
}

export function candidateReadRequest(candidate, sources = []) {
  const sourceId = readableCandidateSource(candidate, sources);
  if (!sourceId) return null;
  const source = sources.find(row => String(row.id) === sourceId);
  if (isServiceSource(source?.kind)) {
    const id = candidate.id ?? candidate.candidate_id;
    return id == null ? null : {path: "resources/candidates/prefill", body: {id}};
  }
  return {path: "resources/inspect", body: {source_id: sourceId, url: normalizeCandidate(candidate).url}};
}

function sameCandidate(a, b) {
  if (candidateKey(a) === candidateKey(b)) return true;
  const left = canonicalizeUrl(a.canonical_url || a.url || a.source_url);
  const right = canonicalizeUrl(b.canonical_url || b.url || b.source_url);
  return Boolean(left && right && left === right);
}

function mergeLists(left, right) {
  return unique([...list(left), ...list(right)]);
}

export function mergeCandidates(previous = [], incoming = []) {
  const result = list(previous).map(normalizeCandidate);
  for (const value of list(incoming)) {
    const item = normalizeCandidate(value);
    const index = result.findIndex(row => sameCandidate(row, item));
    if (index < 0) {
      result.push(item);
      continue;
    }
    const current = result[index];
    result[index] = {
      ...current,
      ...item,
      id: current.id ?? item.id,
      candidate_id: current.candidate_id ?? item.candidate_id,
      status: item.status || current.status,
      title: item.title === "未命名候选" ? current.title : item.title,
      url: item.url || current.url,
      canonical_url: item.canonical_url || current.canonical_url,
      tags: mergeLists(current.tags, item.tags),
      cloud_links: mergeLists(current.cloud_links, item.cloud_links),
      sourceEvidence: mergeEvidence(current.sourceEvidence, item.sourceEvidence),
      association: item.association.status !== "none" ? item.association : current.association,
    };
  }
  return result;
}

function mergeEvidence(left, right) {
  const rows = [...list(left), ...list(right)];
  const seen = new Set();
  return rows.filter(row => {
    const key = `${row.source_id}:${row.url || row.source_url}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function filterCandidates(items = [], {search = "", drive = "all", status = "all"} = {}) {
  const needle = String(search || "").trim().toLocaleLowerCase();
  return list(items).filter(item => {
    const row = normalizeCandidate(item);
    if (status && status !== "all" && row.status !== status) return false;
    if (drive && drive !== "all") {
      const drives = candidateDrives(row);
      const transferable = drives.some(value => TRANSFERABLE_DRIVES.includes(value));
      if (drive === "transferable" && !transferable) return false;
      if (drive === "other" && transferable) return false;
      if (!["transferable", "other"].includes(drive) && !drives.includes(String(drive).toLowerCase())) return false;
    }
    if (!needle) return true;
    const haystack = [row.title, row.normalized_title, row.url, row.source_name, row.source_id, ...row.tags, ...row.cloud_links, ...row.sourceEvidence.map(source => `${source.source_name} ${source.source_id}`)].join(" ").toLocaleLowerCase();
    return haystack.includes(needle);
  });
}

function sourceStatus(value, id = "") {
  const raw = value && typeof value === "object" ? value : {status: value};
  const status = text(raw.status, raw.state, raw.code) || (raw.ok === true || raw.success === true ? "ok" : "unknown");
  const good = raw.ok === true || raw.success === true || ["ok", "success", "available", "healthy", "ready"].includes(status.toLowerCase());
  return {
    source_id: text(raw.source_id, raw.id, id),
    source_name: text(raw.source_name, raw.name),
    status,
    error_code: text(raw.error_code, raw.code, raw.error),
    elapsed_ms: Number.isFinite(raw.elapsed_ms) ? raw.elapsed_ms : null,
    message: text(raw.message, raw.error_message, raw.error, raw.reason, raw.last_error, raw.error_code && raw.error_code !== status ? raw.error_code : ""),
    ok: good,
  };
}

export function normalizeSourceStatuses(value) {
  const raw = value && typeof value === "object" ? value : {};
  const values = raw.sources ?? raw.source_statuses ?? raw.items ?? [];
  if (Array.isArray(values)) return values.map(item => sourceStatus(item));
  if (values && typeof values === "object") return Object.entries(values).map(([id, item]) => sourceStatus(item, id));
  return [];
}

// Modern services fan out on the server. Older services ignore source_ids, so
// use their single-source endpoint only after a response lacks source status.
export async function searchDiscovery(request, {sourceIds = [], keyword = "", page = 1}, sources = []) {
  const ids = [...new Set(sourceIds.map(String))].slice(0, 20);
  if (!ids.length) throw new Error("请选择至少一个资源来源");
  const annotate = (response, id) => (response.items || []).map(item => normalizeCandidate({
    ...item,
    source_id: item.source_id || id,
    source_name: item.source_name || sources.find(row => String(row.id) === id)?.name,
  }));
  let initial;
  let initialError;
  try {
    initial = await request("resources/search", {source_ids: ids, keyword, page});
    const statuses = normalizeSourceStatuses(initial);
    if (statuses.length) return {items: (initial.items || []).map(normalizeCandidate), statuses, next_page: initial.next_page || (initial.has_more ? page + 1 : null)};
    if (ids.length === 1) return {items: annotate(initial, ids[0]), statuses: [{source_id: ids[0], status: "available", ok: true}], next_page: initial.next_page || (initial.has_more ? page + 1 : null)};
  } catch (failure) {
    initialError = failure;
    // This is the exact validation error returned before multi-source support.
    // Remote failures on a modern service are authoritative and are not replayed.
    if (failure?.message !== "资源读取参数不正确") throw failure;
  }
  const results = await Promise.allSettled(ids.map((id, index) => index === 0 && initial ? Promise.resolve(initial) : request("resources/search", {source_id: id, keyword, page})));
  const successes = results.flatMap((result, index) => result.status === "fulfilled" ? [{id: ids[index], value: result.value}] : []);
  if (!successes.length) throw initialError || results[0].reason;
  return {
    items: mergeCandidates([], successes.flatMap(row => annotate(row.value, row.id))),
    statuses: results.map((result, index) => ({source_id: ids[index], status: result.status === "fulfilled" ? "available" : "error", ok: result.status === "fulfilled", message: result.status === "rejected" ? result.reason?.message || "读取失败" : ""})),
    next_page: successes.some(row => row.value.next_page || row.value.has_more) ? page + 1 : null,
  };
}

export const SOURCE_STATUS_LABELS = {
  ok: "已读取",
  success: "已读取",
  available: "可用",
  healthy: "健康",
  timeout: "超时",
  unconfigured: "未配置",
  auth_required: "需要认证",
  network: "连接失败",
  challenge: "需人工验证",
  invalid_response: "响应格式错误",
  channel_unavailable: "频道不可访问",
  error: "失败",
  failed: "失败",
  blocked: "被阻止",
  unknown: "状态未知",
};
