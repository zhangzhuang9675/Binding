/**
 * Shared presentation metadata for backend statuses.
 *
 * Pages can keep domain-specific copy in their own components while using
 * this model for consistent tone, problem detection, and next-action hints.
 */
const COMMON_STATUS = {
  active: {label: "已开启", tone: "good", problem: false, action: "none"},
  enabled: {label: "已开启", tone: "good", problem: false, action: "none"},
  ready: {label: "已验证", tone: "good", problem: false, action: "none"},
  verified: {label: "已验证", tone: "good", problem: false, action: "none"},
  sent: {label: "已发送", tone: "good", problem: false, action: "none"},
  complete: {label: "已完成", tone: "good", problem: false, action: "none"},
  completed: {label: "已完成", tone: "good", problem: false, action: "none"},
  registered: {label: "已登记", tone: "good", problem: false, action: "none"},
  linked: {label: "已关联", tone: "good", problem: false, action: "none"},
  confirmed: {label: "已确认", tone: "good", problem: false, action: "none"},
  available: {label: "分享可用", tone: "good", problem: false, action: "none"},
  saved: {label: "已转存", tone: "good", problem: false, action: "none"},
  healthy: {label: "健康", tone: "good", problem: false, action: "none"},
  success: {label: "已结束", tone: "good", problem: false, action: "review"},

  pending: {label: "等待处理", tone: "neutral", problem: false, action: "none"},
  queued: {label: "已加入队列", tone: "neutral", problem: false, action: "none"},
  waiting: {label: "等待核对", tone: "neutral", problem: false, action: "review"},
  waiting_baseline: {label: "等待首次核对", tone: "neutral", problem: false, action: "review"},
  waiting_update: {label: "等待新集或新一期", tone: "neutral", problem: false, action: "none"},
  waiting_share: {label: "等待分享验证", tone: "neutral", problem: false, action: "review"},
  waiting_verification: {label: "等待验证", tone: "neutral", problem: false, action: "review"},
  waiting_files: {label: "等待各盘存齐", tone: "neutral", problem: false, action: "none"},
  running: {label: "运行中", tone: "neutral", problem: false, action: "none"},
  sending: {label: "正在发送", tone: "neutral", problem: false, action: "none"},
  reserved: {label: "已预留", tone: "neutral", problem: false, action: "none"},
  submitted: {label: "已提交", tone: "neutral", problem: false, action: "none"},
  claimed: {label: "发送中", tone: "neutral", problem: false, action: "none"},
  reconciling: {label: "核对变更中", tone: "neutral", problem: false, action: "none"},

  paused: {label: "已暂停", tone: "neutral", problem: false, action: "none"},
  disabled: {label: "已停用", tone: "neutral", problem: false, action: "none"},
  ignored: {label: "已忽略", tone: "neutral", problem: false, action: "none"},
  cancelled: {label: "已取消", tone: "neutral", problem: false, action: "none"},

  needs_review: {label: "需要核对", tone: "warning", problem: true, action: "review"},
  review: {label: "需要核对", tone: "warning", problem: true, action: "review"},
  ambiguous: {label: "存在多个候选", tone: "warning", problem: true, action: "review"},
  partial: {label: "部分完成", tone: "warning", problem: true, action: "review"},
  partial_failed: {label: "部分失败", tone: "warning", problem: true, action: "review"},
  unknown: {label: "结果待核对", tone: "warning", problem: true, action: "reconcile"},
  blocked: {label: "暂不能继续", tone: "warning", problem: true, action: "review"},
  unavailable: {label: "暂时无法验证", tone: "warning", problem: true, action: "retry"},
  stale: {label: "配置已变更，需重查", tone: "warning", problem: true, action: "refresh"},

  failed: {label: "失败", tone: "bad", problem: true, action: "retry"},
  error: {label: "发生错误", tone: "bad", problem: true, action: "retry"},
  interrupted: {label: "运行中断", tone: "bad", problem: true, action: "review"},
  invalid: {label: "无效", tone: "bad", problem: true, action: "review"},
  auth_required: {label: "需要重新登录", tone: "bad", problem: true, action: "reauthenticate"},
  verification_required: {label: "需要验证", tone: "bad", problem: true, action: "review"},
  aborted: {label: "已隔离", tone: "bad", problem: true, action: "review"},
  stale_lease: {label: "租约已过期", tone: "bad", problem: true, action: "review"},
  degraded: {label: "扫描退避中", tone: "warning", problem: true, action: "review"},
  source_health: {label: "来源需要核对", tone: "warning", problem: true, action: "review"},
  pending_core: {label: "等待核心记录", tone: "warning", problem: true, action: "review"},
  pending_links: {label: "待补关联", tone: "warning", problem: true, action: "review"},
  untracked: {label: "等待目录核对", tone: "neutral", problem: false, action: "review"},
  waiting_source: {label: "等待补源", tone: "warning", problem: true, action: "review"},
};

const DOMAIN_STATUS = {
  selection: {
    pending: {label: "待核对", tone: "neutral", problem: false, action: "review"},
    existing: {label: "仓库已有", tone: "neutral", problem: false, action: "none"},
    registered: {label: "已经登记", tone: "good", problem: false, action: "none"},
    review: {label: "需核对相近片名", tone: "warning", problem: true, action: "review"},
    no_result: {label: "未找到可用候选", tone: "warning", problem: true, action: "search"},
    unsupported: {label: "暂不支持", tone: "warning", problem: true, action: "review"},
    partial: {label: "部分完成", tone: "warning", problem: true, action: "review"},
    blocked: {label: "暂无法选片", tone: "warning", problem: true, action: "review"},
    interrupted: {label: "运行中断", tone: "bad", problem: true, action: "review"},
  },
  delivery: {
    pending: {label: "等待结果", tone: "neutral", problem: false, action: "none"},
    timeout: {label: "超时待核对", tone: "warning", problem: true, action: "reconcile"},
    unknown: {label: "结果待核对", tone: "warning", problem: true, action: "reconcile"},
  },
  source: {
    available: {label: "来源可用", tone: "good", problem: false, action: "none"},
    unknown: {label: "当前配置尚未检查", tone: "neutral", problem: false, action: "check"},
    stale: {label: "配置已变更，需重查", tone: "warning", problem: true, action: "check"},
  },
};

const FALLBACK_STATUS = {label: "待检查", tone: "warning", problem: true, action: "inspect"};

function cloneMeta(meta) {
  return {...meta};
}

export function statusMeta(value, domain = "common") {
  const key = typeof value === "string" ? value : "";
  return cloneMeta(DOMAIN_STATUS[domain]?.[key] || COMMON_STATUS[key] || FALLBACK_STATUS);
}

export function statusLabel(value, domain = "common") {
  return statusMeta(value, domain).label;
}

export function statusTone(value, domain = "common") {
  return statusMeta(value, domain).tone;
}

export function statusIsProblem(value, domain = "common") {
  return statusMeta(value, domain).problem;
}

export function statusAction(value, domain = "common") {
  return statusMeta(value, domain).action;
}
