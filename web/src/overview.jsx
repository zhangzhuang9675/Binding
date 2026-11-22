import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { Button, Empty, Icon, Notice, Panel } from "./ui";
import { OperationsPanel } from "./operations";
import "./operations.css";

const SOURCES = [
  ["resources", "作品登记", "resources/register"],
  ["followups", "追更状态", "followups"],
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
  const groups = data.groups.filter(row => row.enabled && row.channel === "qq");
  const active = summary.followups?.active || [];
  const completed = summary.followups?.completed || [];
  const subscriptions = summary.notifications?.subscriptions.filter(row => row.enabled) || [];
  const jobs = Array.isArray(summary.jobs) ? summary.jobs : [];
  const waiting = jobs.filter(row => row.status === "pending");
  const failed = jobs.filter(row => row.status === "failed");
  const uncertain = jobs.filter(row => row.status === "unknown");
  const followupIssues = active.filter(row => ["waiting_source", "unavailable", "needs_review"].includes(row.status));
  const notificationIssues = subscriptions.filter(row => ["needs_review", "waiting_verification"].includes(row.status));
  const resourceCount = summary.resources?.total;
  const tracked = summary.followups ? active.length + completed.length : null;
  const agent = data.sender_agent || {};
  const bundled = data.engine?.bundled;
  const steps = [
    { title: "连接网盘与同步仓库", done: synced, path: bundled ? "catalog/accounts" : "settings", hint: data.remote?.active ? "仓库正在扫描，可在作品仓库查看进度" : synced ? `${linked.length} 个账号已关联，已有仓库同步完成` : linked.length ? "账号已关联，等待完成仓库扫描" : "添加网盘账号，保存后自动关联仓库" },
    { title: "登记作品与来源链接", done: resourceCount == null ? null : resourceCount > 0, path: "resources/register", hint: resourceCount == null ? "读取登记数量…" : resourceCount ? `已登记 ${resourceCount} 条资料，可继续新增或管理` : "填写正式片名、来源链接和更新说明" },
    { title: "提交转存并登记追更", done: tracked == null ? null : tracked > 0, path: tracked ? "followup/active" : "resources/register", hint: tracked == null ? "读取追更状态…" : tracked ? `${active.length} 项追更中，${completed.length} 项已完结归档` : "在作品登记中准备计划，核对后提交" },
    { title: "设置接收通知的 QQ 群", done: groups.length > 0, path: "groups", hint: groups.length ? `${groups.length} 个 QQ 群已启用，通知时按作品选择` : "先添加并启用 QQ 群目标" },
    { title: "开启作品更新通知", done: summary.notifications ? subscriptions.length > 0 : null, path: "updates/settings", hint: summary.notifications ? subscriptions.length ? `${subscriptions.length} 部作品已开启，首次扫描只建立基线` : "选择作品和目标群，后续新集验证通过才通知" : "读取通知设置…" },
    { title: "保持发送执行端在线", done: Boolean(agent.online), path: "groups/connections", hint: agent.online ? "执行端在线，消息发送结果请看发送队列" : agent.paired ? "已配对但当前离线，请在登录 QQ 的电脑启动执行端" : "配对 Windows 执行端，并保持 QQ 登录" },
  ];
  const nextStep = steps.find(row => row.done === false) || steps[1];
  const attention = [
    ...(failed.length ? [{ title: `${failed.length} 条消息发送失败`, hint: "查看红色失败原因，处理目标群或执行端问题。", path: "delivery/queue", tone: "bad" }] : []),
    ...(uncertain.length ? [{ title: `${uncertain.length} 条消息结果待核对`, hint: "先查看目标群中的实际消息，再决定后续处理。", path: "delivery/queue", tone: "warning" }] : []),
    ...(waiting.length && !agent.online ? [{ title: `${waiting.length} 条消息在等待执行端`, hint: "执行端当前离线，启动后才会继续领取队列。", path: "groups/connections", tone: "warning" }] : []),
    ...(followupIssues.length ? [{ title: `${followupIssues.length} 项追更需要处理`, hint: "检查来源是否失效，或核对任务、目录与完结信息。", path: "followup/active", tone: "warning" }] : []),
    ...(notificationIssues.length ? [{ title: `${notificationIssues.length} 部作品通知等待核对`, hint: "查看自有分享验证或目标群设置的具体原因。", path: "updates/settings", tone: "warning" }] : []),
    ...linked.filter(row => row.issue).map(row => ({ title: `${row.account} 仓库同步需要处理`, hint: row.issue, path: "catalog", tone: "warning" })),
  ];
  const stats = [
    ["已登记作品", resourceCount, "resources/register", "包含同名作品的不同登记资料"],
    ["持续追更", summary.followups ? active.length : null, "followup/active", "查看网盘实际进度与来源状态"],
    ["已开启通知", summary.notifications ? subscriptions.length : null, "updates/settings", "只通知已验证的新集"],
    ["待发送消息", summary.jobs ? waiting.length : null, "delivery/queue", "当前队列中等待执行端的任务"],
  ];
  return <>
    <div className="workbench-heading"><div><h2>今天的工作台</h2><p>登记来源 → 持续转存 → 核对新集 → 通知群聊</p></div><Button tone="secondary" disabled={loading} onClick={refresh}>{loading ? "正在读取状态…" : "刷新工作状态"}</Button></div>
    <div className="workbench-next"><div><span className="workbench-eyebrow">接下来可以做</span><h3>{nextStep.title}</h3><p>{nextStep.hint}</p></div><Button onClick={() => navigate(nextStep.path)}>前往处理<Icon name="arrow" size={16} /></Button></div>
    {errors.length ? <div className="workbench-read-error" role="alert"><strong>部分状态未能刷新，已读取的数据仍保留。</strong>{errors.map(error => <p key={error}>{error}</p>)}<Button tone="text" disabled={loading} onClick={refresh}>重试读取状态</Button></div> : null}
    <div className="stats workbench-stats">{stats.map(([label, count, path, hint]) => <button type="button" className="stat" key={label} onClick={() => navigate(path)}><div className="stat-top"><span>{label}</span><Icon name="arrow" size={17} /></div><strong>{count ?? "—"}</strong><small>{hint}</small></button>)}</div>
    <div className="overview-grid workbench-grid">
      <Panel title="需要处理" description="把影响转存和通知的问题集中在这里">{attention.length ? <div className="workbench-attention">{attention.map((item, index) => <button type="button" key={`${item.title}-${index}`} className={`attention-item ${item.tone}`} onClick={() => navigate(item.path)}><Icon name="info" size={19} /><span><strong>{item.title}</strong><small>{item.hint}</small></span><Icon name="arrow" size={16} /></button>)}</div> : <Empty icon="check" title={loading ? "正在核对工作状态" : errors.length ? "状态尚未完整读取" : "暂未发现待处理问题"} description={errors.length ? "重试读取后再查看完整状态。" : "失败消息、待核对结果和追更异常会集中显示在这里。"} />}</Panel>
      <Panel title="工作流程" description="根据真实登记、追更和通知设置显示进度"><div className="setup-steps">{steps.map((step, index) => <button key={step.title} type="button" onClick={() => navigate(step.path)}><span className={`step-number ${step.done ? "done" : ""}`}>{step.done ? <Icon name="check" size={16} /> : index + 1}</span><span className="workbench-step-copy"><strong>{step.title}</strong><small>{step.hint}</small></span><span className={`workflow-step-state ${step.done ? "good" : ""}`}>{step.done == null ? "待读取" : step.done ? "已就绪" : "待处理"}</span><Icon name="arrow" size={16} /></button>)}</div></Panel>
    </div>
    <OperationsPanel />
    <Notice>QQ 群文字消息需要 Windows 执行端在线、QQ 已登录且桌面可操作；小红书消息需要专用 Chrome 已登录并完成目标群校准。QQ 频道和笔记发布仍待接入。<a href="#groups/connections">查看执行端设置 →</a></Notice>
    <Panel title="最近操作" action={<Button tone="text" onClick={() => navigate("history")}>全部记录<Icon name="arrow" size={15} /></Button>}>{data.activity.length ? <div className="recent-list">{data.activity.slice(0, 4).map(row => <div key={row.id}><span className="activity-dot" /><span>{row.detail}</span><time>{new Date(row.created).toLocaleString("zh-CN", {hour12: false})}</time></div>)}</div> : <Empty icon="history" title="还没有操作记录" description="保存配置、登记作品或提交任务后，记录会显示在这里。" />}</Panel>
    <p className="workbench-updated">{updatedAt ? `最近读取：${updatedAt.toLocaleTimeString("zh-CN", {hour12: false})} · 工作统计约每 15 秒刷新` : "正在读取工作统计…"} · 读取状态不会执行转存或发送消息</p>
  </>;
}
