import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { Button, Icon, Panel } from "./ui";
import { statusMeta } from "./status-model";
import { OperationsPanel } from "./operations";
import "./operations.css";

const SOURCES = [
  ["resources", "作品登记", "resources"],
  ["notifications", "更新通知", "update-notifications"],
  ["jobs", "发送队列", "delivery"],
];

export function Overview({ data, navigate }) {
  const [summary, setSummary] = useState({});
  const [errors, setErrors] = useState([]);
  const [loading, setLoading] = useState(true);
  const [updatedAt, setUpdatedAt] = useState(null);
  const request = useRef(0);
  const pending = useRef(false);
  const mounted = useRef(false);
  const refresh = useCallback(async () => {
    if (pending.current) return;
    const id = ++request.current;
    pending.current = true; setLoading(true);
    try {
      const results = await Promise.allSettled(SOURCES.map(([, , path]) => api(path)));
      if (!mounted.current || id !== request.current) return;
      const next = {}, failures = [];
      results.forEach((result, index) => {
        const [key, label] = SOURCES[index];
        if (result.status === "fulfilled") next[key] = result.value;
        else failures.push(`${label}：${result.reason?.message || "读取失败"}`);
      });
      setSummary(previous => ({ ...previous, ...next }));
      setErrors(failures); setUpdatedAt(new Date());
    } finally {
      pending.current = false;
      if (mounted.current && id === request.current) setLoading(false);
    }
  }, []);
  useEffect(() => {
    mounted.current = true; refresh();
    const timer = window.setInterval(() => { if (!document.hidden) refresh(); }, 15000);
    return () => { mounted.current = false; request.current++; window.clearInterval(timer); };
  }, [refresh]);

  const accounts = data.remote?.accounts || [];
  const linked = accounts.filter(row => row.enabled && row.linked);
  const synced = linked.some(row => row.status === "complete");
  const groups = data.groups.filter(row => row.enabled && (row.channel === "qq" || (row.channel === "xiaohongshu" && data.xiaohongshu?.ready)));
  const subscriptions = summary.notifications?.subscriptions.filter(row => row.enabled) || [];
  const jobs = Array.isArray(summary.jobs) ? summary.jobs : [];
  const waiting = jobs.filter(row => row.status === "pending");
  const failed = jobs.filter(row => row.status === "failed");
  const uncertain = jobs.filter(row => row.status === "unknown");
  const notificationIssues = subscriptions.filter(row => ["needs_review", "waiting_verification", "blocked", "unavailable", "waiting_share"].includes(row.status));
  const notificationInfo = subscriptions.filter(row => ["waiting_baseline", "waiting_files", "waiting_update"].includes(row.status));
  const resourceCount = summary.resources?.total;
  const agent = data.sender_agent || {};
  const bundled = data.engine?.bundled;
  const steps = [
    { title: "连接网盘与同步仓库", done: synced, path: bundled ? "catalog/accounts" : "settings", hint: data.remote?.active ? "仓库正在扫描，可在作品仓库查看进度" : synced ? `${linked.length} 个账号已关联，已有仓库同步完成` : linked.length ? "账号已关联，等待完成仓库扫描" : "添加网盘账号，保存后自动关联仓库" },
    { title: "登记作品与来源链接", done: resourceCount == null ? null : resourceCount > 0, path: "resources/register", hint: resourceCount == null ? "读取登记数量…" : resourceCount ? `已登记 ${resourceCount} 条资料，可继续新增或管理` : "填写正式片名、来源链接和更新说明" },
    { title: "设置接收通知的群聊", done: groups.length > 0, path: "groups", hint: groups.length ? `${groups.length} 个群聊已启用，通知时按作品选择` : "添加 QQ 群或已校准的小红书群" },
    { title: "开启作品更新通知", done: summary.notifications ? subscriptions.length > 0 : null, path: "updates/settings", hint: summary.notifications ? subscriptions.length ? `${subscriptions.length} 部作品已开启，首次扫描只建立基线` : "选择登记作品和接收群，启用的网盘存齐新增内容后通知" : "读取通知设置…" },
    { title: "保持发送执行端在线", done: Boolean(agent.online), path: "groups/connections", hint: agent.online ? "执行端在线，消息发送结果请看发送队列" : agent.paired ? "已配对，等待 Windows 执行端连接" : "配对 Windows 执行端并检查平台登录状态" },
  ];
  const readySteps = steps.filter(row => row.done === true).length;
  const toneFor = status => {
    const tone = statusMeta(status).tone;
    return tone === "neutral" ? "info" : tone;
  };
  const attention = [
    ...(failed.length ? [{ title: `${failed.length} 条消息发送失败`, hint: "查看红色失败原因，处理目标群或执行端问题。", path: "delivery/queue", tone: toneFor("failed") }] : []),
    ...(uncertain.length ? [{ title: `${uncertain.length} 条消息结果待核对`, hint: "先查看目标群中的实际消息，再决定后续处理。", path: "delivery/queue", tone: toneFor("unknown") }] : []),
    ...(waiting.length ? [{ title: `${waiting.length} 条消息${agent.online ? "等待执行" : "在等待执行端"}`, hint: agent.online ? "执行端在线，消息会按队列顺序领取。" : "执行端当前离线，启动后才会继续领取队列。", path: agent.online ? "delivery/queue" : "groups/connections", tone: agent.online ? "info" : "warning" }] : []),
    ...(notificationIssues.length ? [{ title: `${notificationIssues.length} 部作品通知等待核对`, hint: "查看自有分享验证或目标群设置的具体原因。", path: "updates/settings", tone: toneFor("needs_review") }] : []),
    ...(notificationInfo.length ? [{ title: `${notificationInfo.length} 部作品通知等待网盘进度`, hint: "后台会在各启用网盘存齐新内容后继续核对。", path: "updates/records", tone: "info" }] : []),
    ...linked.filter(row => row.issue).map(row => ({ title: `${row.account} 仓库同步需要处理`, hint: row.issue, path: "catalog", tone: toneFor("degraded") })),
  ].sort((left, right) => ({bad: 0, warning: 1, info: 2}[left.tone] ?? 3) - ({bad: 0, warning: 1, info: 2}[right.tone] ?? 3));
  const primaryTask = attention[0] || null;
  const stats = [
    ["已登记作品", resourceCount, "resources/register", "包含同名作品的不同登记资料"],
    ["已开启通知", summary.notifications ? subscriptions.length : null, "updates/settings", "所有启用网盘存齐后通知"],
    ["待发送消息", summary.jobs ? waiting.length : null, "delivery/queue", "当前队列中等待执行端的任务"],
  ];
  return <>
    <div className="workbench-heading">
      <div><h2>工作概况</h2>{updatedAt && <p>最近刷新 {updatedAt.toLocaleTimeString("zh-CN", {hour12: false})}</p>}</div>
      <Button tone="secondary" disabled={loading} onClick={refresh}>{loading ? "正在刷新…" : "刷新工作状态"}</Button>
    </div>
    {errors.length > 0 && <div className="workbench-read-error" role="alert">
      <strong>部分状态未能刷新</strong>
      {errors.map(error => <p key={error}>{error}</p>)}
      <Button tone="text" disabled={loading} onClick={refresh}>重试读取状态</Button>
    </div>}
    <section className={`workbench-primary-task ${primaryTask ? `is-${primaryTask.tone || "warning"}` : "is-clear"}`} aria-live="polite">
      <div className="workbench-primary-icon"><Icon name={primaryTask ? (primaryTask.tone === "bad" ? "alert" : primaryTask.tone === "info" ? "info" : "clock") : "check"} size={22} /></div>
      <div className="workbench-primary-copy">
        <span className="workbench-eyebrow">当前最需要处理</span>
        <h3>{primaryTask ? primaryTask.title : "当前没有需要处理的事项"}</h3>
        <p>{primaryTask ? primaryTask.hint : "工作台状态已经就绪。你可以登记新作品，或继续同步作品仓库。"}</p>
        {primaryTask ? <small>影响范围 · {primaryTask.tone === "bad" ? "可能影响消息发送结果" : primaryTask.tone === "warning" ? "需要完成核对后继续自动流程" : "当前流程可以继续运行"}</small> : null}
      </div>
      <div className="workbench-primary-actions">
        <Button tone={primaryTask ? "primary" : "secondary"} onClick={() => navigate(primaryTask?.path || "resources/register")}>
          {primaryTask ? "立即处理" : "登记作品"}<Icon name="arrow" size={16} />
        </Button>
        {!primaryTask ? <Button tone="text" onClick={() => navigate("catalog")}>打开作品仓库<Icon name="arrow" size={16} /></Button> : null}
      </div>
    </section>
    <div className="stats workbench-stats">{stats.map(([label, count, path, hint]) =>
      <button type="button" className="stat" key={label} title={hint} onClick={() => navigate(path)}>
        <div className="stat-top"><span>{label}</span><Icon name="arrow" size={17} /></div><strong>{count ?? "—"}</strong>
      </button>
    )}</div>
    <Panel title="待处理问题" description="按优先级列出会影响转存、核对或发送的事项">{attention.length ? <div className="workbench-attention">{attention.map((item, index) =>
      <button type="button" key={`${item.title}-${index}`} className={`attention-item ${item.tone}`} onClick={() => navigate(item.path)}>
        <Icon name={item.tone === "bad" ? "alert" : item.tone === "warning" ? "clock" : "info"} size={19} /><span><strong>{item.title}</strong><small>{item.hint}</small></span><Icon name="arrow" size={16} />
      </button>
    )}</div> : <p className="muted">{errors.length ? "状态尚未完整读取" : !updatedAt ? "正在核对工作状态…" : "暂未发现待处理问题"}</p>}
      {resourceCount === 0 && !accounts.length && !errors.length && <Button tone="text" onClick={() => navigate(steps[0].path)}>连接第一个网盘账号<Icon name="arrow" size={15} /></Button>}
    </Panel>
    <OperationsPanel />
    <details className="panel engine-settings-group">
      <summary>工作流程 · {readySteps} / {steps.length} 项已就绪</summary>
      <div className="workbench-grid"><div className="setup-steps">{steps.map((step, index) =>
        <button key={step.title} type="button" onClick={() => navigate(step.path)}>
          <span className={`step-number ${step.done ? "done" : ""}`}>{step.done ? <Icon name="check" size={16} /> : index + 1}</span>
          <span className="workbench-step-copy"><strong>{step.title}</strong><small>{step.hint}</small></span>
          <span className={`workflow-step-state ${step.done ? "good" : ""}`}>{step.done == null ? "待读取" : step.done ? "已就绪" : "待处理"}</span>
          <Icon name="arrow" size={16} />
        </button>
      )}</div></div>
    </details>
    <Panel title="最近操作" action={<Button tone="text" onClick={() => navigate("history")}>全部记录<Icon name="arrow" size={15} /></Button>}>
      {data.activity.length ? <div className="recent-list">{data.activity.slice(0, 4).map(row =>
        <div key={row.id}><span className="activity-dot" /><span>{row.detail}</span><time>{new Date(row.created).toLocaleString("zh-CN", {hour12: false})}</time></div>
      )}</div> : <p className="muted">还没有操作记录</p>}
    </Panel>
  </>;
}
