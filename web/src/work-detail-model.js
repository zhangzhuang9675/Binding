const DRIVE_NAMES = { baidu: "百度网盘", quark: "夸克网盘" };

function list(value) {
  return Array.isArray(value) ? value : [];
}

function firstText(...values) {
  return values.find(value => typeof value === "string" && value.trim())?.trim() || "";
}

function driveLabel(value) {
  return DRIVE_NAMES[value] || value || "网盘";
}

function compactTask(task = {}) {
  return {
    name: firstText(task.name, task.task_name) || (task.task_index != null ? `任务 #${task.task_index}` : "已有转存任务"),
    drive: task.drive || "",
    drive_name: driveLabel(task.drive),
    account: firstText(task.account, task.account_name),
    save_path: firstText(task.save_path, task.path),
    status: firstText(task.status) || (task.needs_review ? "needs_review" : "linked"),
    needs_review: task.needs_review === true,
    task_index: Number.isInteger(task.task_index) ? task.task_index : Number.isInteger(task.index) ? task.index : null,
  };
}

function compactResource(resource = {}) {
  return {
    id: Number.isInteger(resource.id) ? resource.id : null,
    title: firstText(resource.display_title, resource.title),
    season: Number.isInteger(resource.season) ? resource.season : null,
    description: firstText(resource.description),
    source_page: firstText(resource.source_page),
    baidu_url: firstText(resource.baidu_url),
    quark_url: firstText(resource.quark_url),
    analysis: resource.analysis && typeof resource.analysis === "object" ? resource.analysis : null,
  };
}

function mergeProgress(association, shares = []) {
  const destinations = list(association.progress ?? association.folders);
  const shareFor = row => list(shares).find(share => share.drive === row.drive
    && share.account === row.account && share.path === row.path)
    || (destinations.filter(item => item.drive === row.drive).length === 1
      ? list(shares).find(share => share.drive === row.drive && !share.account && !share.path) : null) || null;
  if (Array.isArray(association.progress)) return association.progress.map(row => ({
    drive: row.drive || "", drive_name: driveLabel(row.drive),
    account: firstText(row.account), path: firstText(row.path),
    episodes: Array.isArray(row.episodes) ? [...row.episodes] : null,
    missing_episodes: Array.isArray(row.missing_episodes) ? [...row.missing_episodes] : null,
    total_episodes: Number.isInteger(row.total_episodes) ? row.total_episodes : null,
    last_checked: row.last_checked || null, baseline_ready: row.baseline_ready === true,
    status: firstText(row.status) || "untracked", message: firstText(row.message),
    source_health: row.source_health && typeof row.source_health === "object" ? row.source_health : null,
    source_repairs: list(row.source_repairs),
    destination_snapshot: row.destination_snapshot && typeof row.destination_snapshot === "object" ? row.destination_snapshot : null,
    share: shareFor(row),
  }));
  const merged = new Map();
  const keyFor = row => [row.drive || "", row.account || "", row.path || row.save_path || ""].join("\u0000");
  for (const folder of list(association.folders)) {
    const key = keyFor(folder);
    merged.set(key, {
      drive: folder.drive || "",
      drive_name: driveLabel(folder.drive),
      account: firstText(folder.account),
      path: firstText(folder.path, folder.save_path),
      episodes: null,
      missing_episodes: null,
      total_episodes: null,
      last_checked: null,
      baseline_ready: false,
      status: "untracked",
      message: "尚未登记追更，实际集数暂不可核对。", share: null,
    });
  }
  for (const followup of list(association.followups)) {
    const key = keyFor(followup);
    const current = merged.get(key) || {
      drive: followup.drive || "",
      drive_name: driveLabel(followup.drive),
      account: firstText(followup.account),
      path: firstText(followup.path, followup.save_path),
    };
    merged.set(key, {
      ...current,
      episodes: Array.isArray(followup.episodes) ? [...followup.episodes] : null,
      missing_episodes: Array.isArray(followup.missing_episodes) ? [...followup.missing_episodes] : null,
      total_episodes: Number.isInteger(followup.total_episodes) ? followup.total_episodes : null,
      last_checked: followup.last_checked || null,
      baseline_ready: followup.baseline_ready === true || followup.baseline != null,
      status: firstText(followup.status) || "active",
      message: firstText(followup.message) || "已登记追更，等待下一次核对。",
      source_health: followup.source_health && typeof followup.source_health === "object" ? followup.source_health : null,
      source_repairs: list(followup.source_repairs),
      destination_snapshot: followup.destination_snapshot && typeof followup.destination_snapshot === "object" ? followup.destination_snapshot : null,
      share: shareFor({...current, ...followup}),
    });
  }
  return [...merged.values()].map(row => ({...row, share: shareFor(row)}));
}

function compactGroups(subscription, groups) {
  const byId = new Map(list(groups).filter(group => Number.isInteger(group.id)).map(group => [group.id, group]));
  return list(subscription?.group_ids).filter(Number.isInteger).map(id => {
    const group = byId.get(id);
    return group ? { id, name: firstText(group.name) || `群目标 #${id}`, channel: group.channel || "", enabled: group.enabled === true } : { id, name: `失效群目标 #${id}`, channel: "", enabled: false, missing: true };
  });
}

export function deriveWorkDetail(association = {}, appState = {}, requestedResourceId = "") {
  const resources = list(association.resources).map(compactResource);
  const resource = requestedResourceId ? resources.find(item => String(item.id) === String(requestedResourceId)) || null : resources[0] || null;
  const title = firstText(association.formal_title, resource?.title) || "未找到正式片名";
  const identity = { season: Number.isInteger(association.identity?.season) ? association.identity.season : resource?.season ?? null };
  const taskSummaries = list(association.tasks).map(compactTask);
  const repairs = list(association.repairs);
  const notifications = association.notifications && typeof association.notifications === "object" ? association.notifications : {};
  const subscription = list(notifications.subscriptions)[0] || null;
  const proofs = list(subscription?.drives).filter(row => row.account && row.path
    && (row.state || row.status) === "verified").map(row => ({...row, source: "notification_proof"}));
  const shares = [...proofs, ...list(association.shares)].filter(row => row && row.drive && typeof row.url === "string" && row.url).map(row => ({ drive: row.drive, drive_name: driveLabel(row.drive), account: firstText(row.account), path: firstText(row.path), url: row.url, source: row.source || "" }));
  const progress = mergeProgress(association, shares);
  const batches = list(notifications.batches);
  const latestBatch = batches[0] || null;
  const notification = {
    enabled: subscription?.enabled === true,
    status: firstText(subscription?.status) || (subscription?.enabled ? "enabled" : "disabled"),
    message: firstText(subscription?.message),
    groups: compactGroups(subscription, appState.groups),
  };
  const issues = [];
  if (!resource) issues.push({ code: "resource_missing", title: "没有找到登记资料", action: "resources/register", hint: "可以保留已有目录和任务，重新登记作品资料。" });
  if (taskSummaries.some(task => task.needs_review)) issues.push({ code: "task_review", title: "转存任务需要核对", action: "transfer", hint: "任务版本或对应关系发生变化，请先核对任务。" });
  if (repairs.some(item => ["pending_core", "pending_links", "needs_review"].includes(item.status))) issues.push({ code: "integration_pending", title: "关联待确认", action: "transfer", hint: "转存结果已保留，但资源、任务或追更关联尚未完全确认，请核对后继续。" });
  const followupIssue = progress.find(row => ["waiting_source", "unavailable", "needs_review"].includes(row.status));
  if (followupIssue) issues.push({ code: "followup_issue", title: `${followupIssue.drive_name}追更需要处理`, action: "followup/active", hint: followupIssue.message });
  else if (resource && !progress.some(row => row.status !== "untracked") && taskSummaries.length) issues.push({ code: "followup_missing", title: "尚未登记追更", action: "followup/register", hint: "登记后才能记录新集并触发更新通知。" });
  if (resource && !notification.enabled) issues.push({ code: "notification_disabled", title: "尚未开启更新通知", action: "updates/settings", hint: "选择接收群并保存通知设置。" });
  if (["blocked", "needs_review", "unavailable"].includes(notification.status)) issues.push({ code: "notification_issue", title: "更新通知需要核对", action: "updates/settings", hint: notification.message || "请查看通知设置中的具体原因。" });
  const jobIssue = latestBatch?.jobs?.find(job => ["failed", "unknown"].includes(job.status));
  if (jobIssue) issues.push({ code: "delivery_issue", title: "最近一批消息需要处理", action: "delivery/queue", hint: jobIssue.last_error || "请查看发送队列中的群结果。" });
  const sourceIssue = progress.find(row => ["invalid", "auth_required", "needs_review"].includes(row.source_health?.status));
  if (sourceIssue && !issues.some(issue => issue.code === "followup_issue")) {
    issues.push({ code: "source_health", title: `${sourceIssue.drive_name}来源需要核对`, action: "followup/active",
      hint: sourceIssue.source_health.last_error || "来源链接或网盘账号身份发生变化，请核对后再换源。" });
  }
  return { title, identity, resource, resources, progress, shares, taskSummaries, notification, latestBatch, batches, issues, warnings: list(association.warnings) };
}
