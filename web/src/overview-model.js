import { statusMeta } from "./status-model.js";
import {buildHashRoute} from "./routes.js";
import {queuePath} from "./delivery-model.js";

const PRIORITY = {bad: 0, warning: 1, info: 2};

function toneFor(status) {
  const tone = statusMeta(status).tone;
  return tone === "neutral" ? "info" : tone;
}

function snapshotOf(summary = {}) {
  return summary.summary && typeof summary.summary === "object"
    ? {...summary.summary, ...summary}
    : summary;
}

function mergeOverviewSummary(data = {}, summary = {}) {
  const fromState = snapshotOf(data.summary || {});
  const fromLocal = snapshotOf(summary);
  return {
    ...fromState,
    ...fromLocal,
    attention: [
      ...(Array.isArray(fromState.attention) ? fromState.attention : []),
      ...(Array.isArray(data.attention) ? data.attention : []),
      ...(Array.isArray(fromLocal.attention) ? fromLocal.attention : []),
    ],
  };
}

function normalizeAttention(item, fallback = {}) {
  if (!item || typeof item !== "object") return null;
  let path = item.path || item.route || item.href;
  if (item.work_key && ["notification", "followup", "repair"].includes(item.domain)) {
    path = item.domain === "notification"
      ? buildHashRoute("updates", item.id ? "records" : "settings", {work_key: item.work_key})
      : buildHashRoute("resources", "detail", {work_key: item.work_key});
  }
  const title = item.title || item.label || item.message;
  if (!path || !title) return null;
  const severityTone = {blocker: "bad", bad: "bad", warning: "warning", info: "info"};
  const tone = severityTone[item.severity] || item.tone || toneFor(item.status || "needs_review");
  const actionLabels = {
    retry: "重试任务",
    reconcile: "核对结果",
    reconnect: "恢复连接",
    check: "检查状态",
    review: "人工核对",
    search_source: "查找来源",
  };
  const action = String(item.action || fallback.action || "review");
  return {
    title: String(title),
    hint: String(item.hint || item.description || item.message || fallback.hint || "请打开对应页面查看详情。"),
    path: String(path).replace(/^#/, ""),
    tone: PRIORITY[tone] == null ? "info" : tone,
    action,
    actionLabel: Object.hasOwn(actionLabels, action) ? actionLabels[action] : "查看详情",
    id: item.id,
    code: typeof item.code === "string" ? item.code : "",
  };
}

export function deriveSetupSteps(data = {}, summary = {}) {
  summary = snapshotOf(summary);
  const accounts = Array.isArray(data.remote?.accounts) ? data.remote.accounts : [];
  const linked = accounts.filter(row => row.enabled && row.linked);
  const groups = (data.groups || []).filter(row => row.enabled && (row.channel === "qq" || (row.channel === "xiaohongshu" && data.xiaohongshu?.ready)));
  const resourceCount = summary.resources?.total;
  const subscriptions = summary.notifications?.subscriptions?.filter(row => row.enabled) || [];
  const agent = data.sender_agent || {};
  return [
    {title: "连接网盘与同步仓库", done: linked.some(row => row.status === "complete"), path: data.engine?.bundled ? "catalog/accounts" : "settings", hint: data.remote?.active ? "仓库正在扫描，可在作品仓库查看进度" : linked.length ? "账号已关联，等待完成仓库扫描" : "添加网盘账号，保存后自动关联仓库"},
    {title: "登记作品与来源链接", done: resourceCount == null ? null : resourceCount > 0, path: "resources/register", hint: resourceCount == null ? "读取登记数量…" : resourceCount ? `已登记 ${resourceCount} 条资料，可继续新增或管理` : "填写正式片名、来源链接和更新说明"},
    {title: "设置接收通知的群聊", done: groups.length > 0, path: "groups", hint: groups.length ? `${groups.length} 个群聊已启用，通知时按作品选择` : "添加 QQ 群或已校准的小红书群"},
    {title: "开启作品更新通知", done: summary.notifications ? subscriptions.length > 0 : null, path: "updates/settings", hint: summary.notifications ? subscriptions.length ? `${subscriptions.length} 部作品已开启，首次扫描只建立基线` : "选择登记作品和接收群，启用的网盘存齐新增内容后通知" : "读取通知设置…"},
    {title: "保持发送执行端在线", done: Boolean(agent.online), path: "groups/connections", hint: agent.online ? "执行端在线，消息发送结果请看发送队列" : agent.paired ? "已配对，等待 Windows 执行端连接" : "配对 Windows 执行端并检查平台登录状态"},
  ];
}

function deliveryCounts(jobs) {
  if (Array.isArray(jobs)) {
    const counts = {};
    for (const job of jobs) counts[job.status] = (counts[job.status] || 0) + 1;
    return counts;
  }
  return jobs?.counts;
}

export function deriveAttention(data = {}, summary = {}) {
  summary = mergeOverviewSummary(data, summary);
  const accounts = Array.isArray(data.remote?.accounts) ? data.remote.accounts : [];
  const linked = accounts.filter(row => row.enabled && row.linked);
  const agent = data.sender_agent || {};
  const subscriptions = summary.notifications?.subscriptions?.filter(row => row.enabled) || [];
  const counts = deliveryCounts(summary.jobs);
  const backend = summary.attention.filter(Boolean);
  const other = backend.filter(item => item.domain !== "delivery" || !["unknown", "failed"].includes(item.code));
  const count = status => counts ? counts[status] || 0
    : backend.filter(item => item.domain === "delivery" && item.code === status).length;
  const waiting = count("pending"), failed = count("failed"), uncertain = count("unknown");
  const notificationIssues = subscriptions.filter(row => ["needs_review", "unknown", "waiting_verification", "blocked", "unavailable", "waiting_share"].includes(row.status));
  const notificationInfo = subscriptions.filter(row => ["waiting_baseline", "waiting_files", "waiting_update"].includes(row.status));
  const items = [
    ...other.filter(item => item.severity === "blocker"),
    ...(uncertain ? [{title: uncertain + " 条消息结果待核对", hint: "先在目标群核对正文和时间，确认未发送后才可手动重试。", path: queuePath("unknown"), tone: "bad", action: "reconcile"}] : []),
    ...other.filter(item => item.severity !== "blocker"),
    ...(failed ? [{title: failed + " 条消息发送失败", hint: "核对失败原因和接收群，处理后可逐条重试。", path: queuePath("failed"), tone: toneFor("failed"), action: "review"}] : []),
    ...(waiting ? [{title: waiting + (agent.online ? " 条消息等待执行" : " 条消息在等待执行端"), hint: agent.online ? "查看每条消息的等待原因。" : "执行端当前离线，启动后才会继续领取队列。", path: agent.online ? queuePath("pending") : "groups/connections", tone: agent.online ? "info" : "warning", action: agent.online ? "check" : "reconnect"}] : []),
    ...notificationIssues.filter(row => !other.some(item => item.domain === "notification" && item.work_key === row.work_key && !item.id)).map(row => ({
      title: (row.title || "作品") + "通知等待核对", hint: row.message || "查看自有分享验证或目标群设置的具体原因。",
      path: buildHashRoute("updates", "settings", {work_key: row.work_key}), tone: toneFor("needs_review"), action: "check",
    })),
    ...(notificationInfo.length ? [{title: `${notificationInfo.length} 部作品通知等待网盘进度`, hint: "后台会在各启用网盘存齐新内容后继续核对。", path: "updates/records", tone: "info", action: "check"}] : []),
    ...linked.filter(row => row.issue).map(row => ({title: `${row.account} 仓库同步需要处理`, hint: row.issue, path: "catalog", tone: toneFor("degraded")})),
  ].filter(Boolean);
  const normalized = items.map(item => normalizeAttention(item)).filter(Boolean);
  const unique = new Map(normalized.map(item => [
    JSON.stringify([item.path, item.title, item.code, item.id, item.hint]), item,
  ]));
  return [...unique.values()].sort((left, right) => (PRIORITY[left.tone] ?? 3) - (PRIORITY[right.tone] ?? 3));
}

export function deriveReadState({loading, updatedAt, errors = [], sourceCount = 3, senderAgent = {}} = {}) {
  if (loading && !updatedAt) return "loading";
  if (errors.length >= sourceCount) return "error";
  if (errors.length) return "partial";
  if (senderAgent.paired && !senderAgent.online) return "offline";
  return "ready";
}

export function deriveOverviewStats(summary = {}, attention = []) {
  summary = snapshotOf(summary);
  const subscriptions = summary.notifications?.subscriptions?.filter(row => row.enabled) || [];
  const counts = deliveryCounts(summary.jobs);
  return [
    ["已登记作品", summary.resources?.total, "resources/register", "包含同名作品的不同登记资料"],
    ["已开启通知", summary.notifications ? subscriptions.length : null, "updates/settings", "所有启用网盘存齐后通知"],
    ["待发送消息", counts ? counts.pending || 0 : null, "delivery/queue?status=pending", "当前队列中等待执行端的任务"],
    ["需要处理", attention.length || (summary.jobs && summary.notifications ? 0 : null), attention[0]?.path || "delivery/queue", "按类别和任务汇总，点击打开首项"],
  ];
}
