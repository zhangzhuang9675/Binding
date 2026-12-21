import {buildHashRoute} from "./routes.js";

const STATUSES = new Set(["pending", "sending", "sent", "failed", "unknown", "cancelled"]);

function target(group) {
  return [group.channel, group.name, group.channel === "qq" ? group.identifier : ""];
}

export function expectedTargets(groups) {
  return Object.fromEntries(groups.map(group => [group.id, target(group)]));
}

export function currentTargets(choices, available) {
  const live = new Map(available.filter(group => group.enabled).map(group => [group.id, target(group)]));
  return choices.filter(group => {
    const next = live.get(group.id);
    return next && target(group).every((field, index) => field === next[index]);
  });
}

export function queueFilters(params) {
  const status = params.get("status");
  const id = params.get("id");
  return {
    status: STATUSES.has(status) ? status : "all",
    id: /^[1-9][0-9]*$/.test(id) && Number.isSafeInteger(Number(id)) ? id : "",
  };
}

export function queuePath(status) {
  return buildHashRoute("delivery", "queue", {status: STATUSES.has(status) ? status : ""});
}

export function queueParams({page, statusFilter, channelFilter, query, jobId}) {
  const params = new URLSearchParams({page: String(page), page_size: "50"});
  if (jobId) params.set("id", jobId);
  if (statusFilter !== "all") params.set("status", statusFilter);
  if (channelFilter !== "all") params.set("channel", channelFilter);
  if (query.trim()) params.set("q", query.trim());
  return "delivery?" + params;
}

export function retryFeedback(result) {
  if (result.status === "pending") return {error: false, text: "任务已重新加入发送队列"};
  return {error: true, text: result.status === "cancelled"
    ? "目标群或通知设置已变化，任务已取消，请核对配置"
    : "未确认重新入队，请刷新队列核对"};
}

// Web Crypto randomUUID is only exposed on secure origins. Local network
// deployments can still generate an operation key with getRandomValues.
export function newOperationId(source = globalThis.crypto) {
  if (source.randomUUID) return source.randomUUID();
  return Array.from(source.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
}
