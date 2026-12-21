import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { Button, Icon, Panel } from "./ui";
import { deriveAttention, deriveOverviewStats, deriveReadState, deriveSetupSteps } from "./overview-model";
import { OperationsPanel } from "./operations";
import "./operations.css";

const SOURCES = [
  ["resources", "作品登记", "resources"],
  ["notifications", "更新通知", "update-notifications"],
  ["jobs", "发送队列", "delivery?page=1&page_size=1"],
];

export function Overview({ data, navigate, reloadState }) {
  const [summary, setSummary] = useState({});
  const [errors, setErrors] = useState([]);
  const [loading, setLoading] = useState(true);
  const [updatedAt, setUpdatedAt] = useState(null);
  const request = useRef(0);
  const pending = useRef(false);
  const mounted = useRef(false);
  const refresh = useCallback(async (includeState = false) => {
    if (pending.current) return;
    const id = ++request.current;
    pending.current = true; setLoading(true);
    try {
      const sources = includeState ? [...SOURCES, ["state", "全局状态"]] : SOURCES;
      const results = await Promise.allSettled(sources.map(([key, , path]) => key === "state" ? reloadState() : api(path)));
      if (!mounted.current || id !== request.current) return;
      const next = {}, failures = [];
      results.forEach((result, index) => {
        const [key, label] = sources[index];
        if (key === "state" && result.status === "fulfilled") return;
        if (result.status === "fulfilled") next[key] = result.value;
        else failures.push(`${label}：${result.reason?.message || "读取失败"}`);
      });
      setSummary(next);
      setErrors(failures); setUpdatedAt(new Date());
    } finally {
      pending.current = false;
      if (mounted.current && id === request.current) setLoading(false);
    }
  }, [reloadState]);
  useEffect(() => {
    mounted.current = true; refresh();
    const timer = window.setInterval(() => { if (!document.hidden) refresh(); }, 15000);
    return () => { mounted.current = false; request.current++; window.clearInterval(timer); };
  }, [refresh]);

  const accounts = data.remote?.accounts || [];
  const stateSummary = {...(data.summary || {}), ...summary};
  const resourceCount = stateSummary.resources?.total ?? stateSummary.summary?.resources?.total;
  const agent = data.sender_agent || {};
  const stateReadErrors = Array.isArray(data.read_status?.errors)
    ? data.read_status.errors.map(item => item?.message).filter(Boolean)
    : [];
  const visibleErrors = [...new Set([...errors, ...stateReadErrors])];
  const steps = deriveSetupSteps(data, stateSummary);
  const readySteps = steps.filter(row => row.done === true).length;
  const attention = deriveAttention(data, stateSummary);
  const incomplete = !updatedAt || visibleErrors.length > 0;
  const primaryTask = attention[0]?.code?.endsWith("_read_failed") ? {
    ...attention[0], actionLabel: "重新读取", path: "",
  } : attention[0] || (incomplete ? {
    title: visibleErrors.length ? "状态尚未完整读取" : "正在核对工作状态",
    hint: "完成读取后才能判断是否存在待处理事项。", tone: "warning", actionLabel: "重新读取",
  } : null);
  const reload = () => refresh(true);
  const readState = deriveReadState({loading, updatedAt, errors: visibleErrors, sourceCount: SOURCES.length, senderAgent: agent});
  const readStateText = {
    loading: "正在读取作品、通知和发送队列…",
    error: "工作状态暂时无法读取，请检查网页服务后重试。",
    partial: "部分工作状态未能读取，下面的数量可能不完整。",
    offline: "发送执行端当前离线，待发消息会保留在队列中。",
    ready: updatedAt ? "工作状态已同步" : "等待首次同步",
  }[readState];
  const stats = deriveOverviewStats(stateSummary, attention);
  return <>
    <div className="workbench-heading">
      <div><h2>工作概况</h2>{updatedAt && <p>最近刷新 {updatedAt.toLocaleTimeString("zh-CN", {hour12: false})}</p>}</div>
      <Button tone="secondary" disabled={loading} onClick={reload}>{loading ? "正在刷新…" : "刷新工作状态"}</Button>
    </div>
    <div className={`workbench-state-banner ${readState}`} role="status" aria-live="polite">
      <span className="workbench-state-dot" aria-hidden="true" />
      <span>{readStateText}</span>
      {readState === "offline" ? <button type="button" className="button text" onClick={() => navigate("groups/connections")}>查看执行端</button> : null}
      {readState === "error" || readState === "partial" ? <Button tone="text" disabled={loading} onClick={reload}>重新读取</Button> : null}
    </div>
    {visibleErrors.length > 0 && <div className="workbench-read-error" role="alert">
      <strong>部分状态未能刷新</strong>
      {visibleErrors.map(error => <p key={error}>{error}</p>)}
      <Button tone="text" disabled={loading} onClick={reload}>重试读取状态</Button>
    </div>}
    <section className={`workbench-primary-task ${primaryTask ? `is-${primaryTask.tone || "warning"}` : "is-clear"}`} aria-live="polite">
      <div className="workbench-primary-icon"><Icon name={primaryTask ? (primaryTask.tone === "bad" ? "alert" : primaryTask.tone === "info" ? "info" : "clock") : "check"} size={22} /></div>
      <div className="workbench-primary-copy">
        <span className="workbench-eyebrow">当前最需要处理</span>
        <h3>{primaryTask ? primaryTask.title : "当前没有需要处理的事项"}</h3>
        <p>{primaryTask ? primaryTask.hint : "工作台状态已经就绪。你可以登记新作品，或继续同步作品仓库。"}</p>
      </div>
      <div className="workbench-primary-actions">
        <Button tone={primaryTask ? "primary" : "secondary"} disabled={!!primaryTask && !primaryTask.path && loading} onClick={() => primaryTask && !primaryTask.path ? reload() : navigate(primaryTask?.path || "resources/register")}>
          {primaryTask ? primaryTask.actionLabel : "登记作品"}<Icon name="arrow" size={16} />
        </Button>
        {!primaryTask ? <Button tone="text" onClick={() => navigate("catalog")}>打开作品仓库<Icon name="arrow" size={16} /></Button> : null}
      </div>
    </section>
    <div className="stats workbench-stats">{stats.map(([label, count, path, hint]) =>
      <button type="button" className="stat" key={label} title={hint} onClick={() => label === "需要处理" && !primaryTask?.path ? reload() : navigate(path)}>
        <div className="stat-top"><span>{label}</span><Icon name="arrow" size={17} /></div><strong>{count ?? "—"}</strong>
      </button>
    )}</div>
    <Panel title="待处理问题" description="按优先级列出会影响转存、核对或发送的事项">{attention.length ? <div className="workbench-attention">{attention.map((item, index) =>
      <button type="button" key={`${item.title}-${index}`} className={`attention-item ${item.tone}`} onClick={() => item.code?.endsWith("_read_failed") ? reload() : navigate(item.path)}>
        <Icon name={item.tone === "bad" ? "alert" : item.tone === "warning" ? "clock" : "info"} size={19} /><span><strong>{item.title}</strong><small>{item.hint}</small><small className="attention-action">建议操作 · {item.actionLabel}</small></span><Icon name="arrow" size={16} />
      </button>
    )}</div> : <p className="muted">{visibleErrors.length ? "状态尚未完整读取" : !updatedAt ? "正在核对工作状态…" : "暂未发现待处理问题"}</p>}
      {resourceCount === 0 && !accounts.length && !visibleErrors.length && <Button tone="text" onClick={() => navigate(steps[0].path)}>连接第一个网盘账号<Icon name="arrow" size={15} /></Button>}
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
      {data.activity?.length ? <div className="recent-list">{data.activity.slice(0, 4).map(row =>
        <div key={row.id}><span className="activity-dot" /><span>{row.detail}</span><time>{new Date(row.created).toLocaleString("zh-CN", {hour12: false})}</time></div>
      )}</div> : <p className="muted">还没有操作记录</p>}
    </Panel>
  </>;
}
