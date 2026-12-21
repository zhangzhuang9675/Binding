import { statusMeta } from "./status-model.js";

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
  const path = item.path || item.route || item.href;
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
    actionLabel: actionLabels[action] || "查看详情",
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

export function deriveAttention(data = {}, summary = {}) {
  summary = mergeOverviewSummary(data, summary);
  const accounts = Array.isArray(data.remote?.accounts) ? data.remote.accounts : [];
  const linked = accounts.filter(row => row.enabled && row.linked);
  const agent = data.sender_agent || {};
  const subscriptions = summary.notifications?.subscriptions?.filter(row => row.enabled) || [];
  const jobs = Array.isArray(summary.jobs) ? summary.jobs : [];
  const waiting = jobs.filter(row => row.status === "pending");
  const failed = jobs.filter(row => row.status === "failed");
  const uncertain = jobs.filter(row => row.status === "unknown");
  const notificationIssues = subscriptions.filter(row => ["needs_review", "waiting_verification", "blocked", "unavailable", "waiting_share"].includes(row.status));
  const notificationInfo = subscriptions.filter(row => ["waiting_baseline", "waiting_files", "waiting_update"].includes(row.status));
  const items = [
    ...(Array.isArray(summary.attention) ? summary.attention.map(item => normalizeAttention(item)) : []),
    ...(failed.length ? [{title: `${failed.length} 条消息发送失败`, hint: "查看红色失败原因，处理目标群或执行端问题。", path: "delivery/queue", tone: toneFor("failed")}] : []),
    ...(uncertain.length ? [{title: `${uncertain.length} 条消息结果待核对`, hint: "先查看目标群中的实际消息，再决定后续处理。", path: "delivery/queue", tone: toneFor("unknown")}] : []),
    ...(waiting.length ? [{title: `${waiting.length} 条消息${agent.online ? "等待执行" : "在等待执行端"}`, hint: agent.online ? "执行端在线，消息会按队列顺序领取。" : "执行端当前离线，启动后才会继续领取队列。", path: agent.online ? "delivery/queue" : "groups/connections", tone: agent.online ? "info" : "warning"}] : []),
    ...(notificationIssues.length ? [{title: `${notificationIssues.length} 部作品通知等待核对`, hint: "查看自有分享验证或目标群设置的具体原因。", path: "updates/settings", tone: toneFor("needs_review")}] : []),
    ...(notificationInfo.length ? [{title: `${notificationInfo.length} 部作品通知等待网盘进度`, hint: "后台会在各启用网盘存齐新内容后继续核对。", path: "updates/records", tone: "info"}] : []),
    ...linked.filter(row => row.issue).map(row => ({title: `${row.account} 仓库同步需要处理`, hint: row.issue, path: "catalog", tone: toneFor("degraded")})),
  ].filter(Boolean);
  const normalized = items.map(item => normalizeAttention(item) || item);
  const unique = new Map(normalized.map(item => [`${item.path}\u0000${item.title}`, item]));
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
  const jobs = Array.isArray(summary.jobs) ? summary.jobs : [];
  return [
    ["已登记作品", summary.resources?.total, "resources/register", "包含同名作品的不同登记资料"],
    ["已开启通知", summary.notifications ? subscriptions.length : null, "updates/settings", "所有启用网盘存齐后通知"],
    ["待发送消息", summary.jobs ? jobs.filter(row => row.status === "pending").length : null, "delivery/queue", "当前队列中等待执行端的任务"],
    ["需要处理", summary.jobs || summary.notifications || attention.length ? attention.length : null, "delivery/queue", "失败、结果待核对或通知配置问题"],
  ];
}
