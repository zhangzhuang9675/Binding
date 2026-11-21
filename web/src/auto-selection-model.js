export const DEFAULT_SELECTION_SETTINGS = {enabled: true, daily_limit: 1, run_time: "09:00", kinds: ["movie", "tv"]};

export function selectionSettingsDraft(settings = {}) {
  return {
    enabled: settings.enabled ?? DEFAULT_SELECTION_SETTINGS.enabled,
    daily_limit: settings.daily_limit ?? DEFAULT_SELECTION_SETTINGS.daily_limit,
    run_time: settings.run_time || DEFAULT_SELECTION_SETTINGS.run_time,
    kinds: Array.isArray(settings.kinds) ? ["movie", "tv"].filter(kind => settings.kinds.includes(kind)) : [...DEFAULT_SELECTION_SETTINGS.kinds],
  };
}

export function selectionConfigPayload(draft) {
  const daily_limit = Number(draft.daily_limit);
  if (!String(draft.daily_limit).trim() || !Number.isInteger(daily_limit) || daily_limit < 1 || daily_limit > 10) throw new Error("每日数量须为 1 到 10 部的整数");
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(draft.run_time)) throw new Error("请选择有效的运行时间");
  const kinds = ["movie", "tv"].filter(kind => draft.kinds?.includes(kind));
  if (!kinds.length) throw new Error("请至少选择电影或电视剧中的一种");
  return {enabled: Boolean(draft.enabled), daily_limit, run_time: draft.run_time, kinds};
}

export function mergeSelectionSnapshot(previous, snapshot) {
  const data = {
    settings: selectionSettingsDraft(snapshot?.settings),
    status: {running: false, issues: [], ...snapshot?.status},
    items: Array.isArray(snapshot?.items) ? snapshot.items : [],
    runs: Array.isArray(snapshot?.runs) ? snapshot.runs : [],
  };
  data.status.issues = Array.isArray(data.status.issues) ? data.status.issues : [];
  return {data, draft: previous.dirty ? previous.draft : selectionSettingsDraft(data.settings), dirty: Boolean(previous.dirty)};
}

export function selectionPrefillRequest(item, candidateId) {
  if (item.status !== "pending") throw new Error("请先恢复为待核对作品，再回填登记");
  if (candidateId === "" || candidateId == null) throw new Error("请选择一条资源候选");
  const candidate_id = Number(candidateId);
  if (!Number.isInteger(candidate_id) || candidate_id < 1 || !(item.candidate_ids || []).some(id => Number(id) === candidate_id) || !(item.candidates || []).some(row => Number(row.id) === candidate_id)) throw new Error("候选已发生变化，请刷新后重新选择");
  return {path: "auto-selection/prefill", body: {id: item.id, candidate_id}};
}

const STATUS = {
  pending: ["待核对", false], ignored: ["已忽略", false], existing: ["仓库已有", false], registered: ["已经登记", false],
  review: ["需核对相近片名", true], no_result: ["未找到可用候选", true], error: ["选片异常", true],
  unsupported: ["暂不支持", true], running: ["运行中", false], queued: ["等待运行", false],
  completed: ["已完成", false], partial: ["部分完成", true], cancelled: ["已取消", false], failed: ["运行失败", true], blocked: ["暂无法选片", true], interrupted: ["运行中断", true],
};

export function selectionStatus(status) {
  const [label, problem] = STATUS[status] || ["待检查", true];
  return {label, problem};
}
