import React, { useEffect, useMemo, useState } from "react";
import { api } from "./api";
import { buildHashRoute } from "./routes";
import { Button, Empty, Notice, Panel } from "./ui";
import { deriveWorkDetail } from "./work-detail-model";
import { notify } from "./feedback";
import "./work-detail.css";

const STATUS_NAMES = {
  active: "持续追更", waiting_source: "等待补源", unavailable: "暂时无法核对", needs_review: "需要核对",
  completed: "已完结", untracked: "尚未登记追更", waiting_update: "等待新增剧集", waiting_baseline: "等待首次核对",
  ready: "已验证", verified: "已验证", enabled: "已开启", disabled: "未开启", paused: "已暂停",
  sent: "已发送", failed: "发送失败", unknown: "结果待核对", partial: "部分目标已处理",
  linked: "已关联", blocked: "暂不能通知", waiting_verification: "等待分享验证", queued: "等待执行端",
  pending: "待处理", pending_core: "等待核心记录", pending_links: "待补关联", claimed: "发送中", reconciling: "核对变更中",
  healthy: "健康", auth_required: "账号需要重新核验", degraded: "扫描退避中", stale: "数据可能过期",
  aborted: "已隔离", stale_lease: "租约已过期", source_health: "来源需要核对",
};

function statusName(value) {
  return STATUS_NAMES[value] || value || "待核对";
}

function statusClass(value) {
  if (["active", "completed", "ready", "verified", "enabled", "sent"].includes(value)) return "good";
  if (["needs_review", "unavailable", "failed", "unknown", "blocked", "pending_core", "pending_links", "auth_required", "degraded", "stale", "aborted", "stale_lease"].includes(value)) return "bad";
  if (["healthy"].includes(value)) return "good";
  return "";
}

function time(value) {
  if (!value) return "尚未核对";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "时间待核对" : new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
  }).format(date);
}

function episodes(value) {
  if (!Array.isArray(value)) return "暂不可核对";
  if (!value.length) return "已读取到 0 集";
  const sorted = [...new Set(value)].sort((a, b) => a - b);
  const ranges = [];
  let first = sorted[0], last = first;
  for (const current of sorted.slice(1)) {
    if (current === last + 1) last = current;
    else { ranges.push(first === last ? `${first}` : `${first}–${last}`); first = current; last = current; }
  }
  ranges.push(first === last ? `${first}` : `${first}–${last}`);
  return `第 ${ranges.join("、")} 集`;
}

function Status({ value }) {
  return <span className={`status ${statusClass(value)}`}>{statusName(value)}</span>;
}

function ActionLink({ href, children }) {
  return <a className="button text" href={href}>{children} →</a>;
}

function WorkflowStep({ index, title, state, hint, href }) {
  return <article className={`work-detail-workflow-step ${state.tone || ""}`}>
    <span className="work-detail-workflow-index">{index}</span>
    <div>
      <div className="work-detail-workflow-title"><strong>{title}</strong><Status value={state.value} /></div>
      <p>{hint}</p>
      {href ? <ActionLink href={href}>{state.action}</ActionLink> : null}
    </div>
  </article>;
}

export function WorkDetailPage({ data, workKey, resourceId, navigate, busy }) {
  const [association, setAssociation] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [requestId, setRequestId] = useState(0);
  useEffect(() => {
    let active = true;
    setLoading(true); setError(""); setAssociation(null);
    if (!workKey) { setLoading(false); return () => { active = false; }; }
    api(`work-associations?work_key=${encodeURIComponent(workKey)}`).then(value => {
      if (value.work_key !== workKey) throw new Error("作品关联不一致，请重新读取");
      if (active) setAssociation(value);
    }).catch(failure => {
      if (active) setError(failure.message || "作品详情读取失败");
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [workKey, requestId]);

  const detail = useMemo(() => association ? deriveWorkDetail(association, data, resourceId) : null, [association, data, resourceId]);
  const context = { work_key: workKey, ...(resourceId ? { resource_id: resourceId } : {}) };
  const href = (module, section, extra = {}) => buildHashRoute(module, section, {...context, ...extra});
  const resource = detail?.resource;
  const primaryIssue = detail?.issues?.[0];
  function actionHref(action) {
    const [module, section = ""] = action.split("/");
    return href(module, section, primaryIssue?.code === "resource_missing" ? {resource_id: ""} : {});
  }
  async function copyLink(url) {
    try {
      if (!navigator.clipboard) throw new Error("当前浏览器无法访问剪贴板，请打开链接后手动复制");
      await navigator.clipboard.writeText(url);
      notify("已复制自有分享链接");
    } catch (failure) { notify(failure.message || "复制失败，请重试", "error"); }
  }

  if (!workKey) {
    return <Panel title="作品详情" description="请从作品登记、追更或通知记录进入一部具体作品。">
      <Empty title="尚未选择作品" description="详情页需要一个明确的正式作品身份。请返回作品登记，在对应行点击“详情”。" action={<Button onClick={() => navigate("resources/register")}>返回作品登记</Button>} />
    </Panel>;
  }
  if (loading) return <Panel title="作品详情"><p role="status">正在读取作品关联…</p></Panel>;
  if (error) return <Panel title="作品详情"><div className="error-inline" role="alert">{error}<Button type="button" tone="text" onClick={() => setRequestId(value => value + 1)}>重新读取</Button></div></Panel>;
  if (association?.exists === false && detail?.warnings.length) return <Panel title="作品详情"><Empty title="作品资料暂时无法读取" description={detail.warnings.join("；")} action={<Button tone="secondary" onClick={() => setRequestId(value => value + 1)}>重新读取</Button>} /></Panel>;
  if (association?.exists === false) return <Panel title="作品详情"><Empty title="没有找到这部作品" description="记录可能已移除，或当前连接的服务已发生变化。请返回作品登记选择。" action={<Button tone="secondary" onClick={() => navigate("resources/register")}>返回作品登记</Button>} /></Panel>;
  if (!detail) return null;
  const taskReview = detail.taskSummaries.some(task => task.needs_review);
  const hasTask = detail.taskSummaries.length > 0;
  const hasTrackedProgress = detail.progress.some(row => row.status !== "untracked");
  const hasBaseline = detail.progress.some(row => row.baseline_ready);
  const followupIssue = detail.progress.some(row => ["waiting_source", "unavailable", "needs_review"].includes(row.status));
  const workflow = [
    {title: "登记作品与来源", state: detail.resource ? {value: "completed", action: "查看登记"} : {value: "pending", action: "登记作品"}, hint: detail.resource ? "正式片名、来源和作品资料已保存" : "先确认正式片名、年份、季数和转存来源", href: href("resources", detail.resource ? "register" : "register", detail.resource ? {resource_id: detail.resource.id} : {})},
    {title: "建立转存任务", state: taskReview ? {value: "needs_review", action: "核对任务", tone: "warning"} : hasTask ? {value: "completed", action: "查看任务"} : {value: "pending", action: "准备转存", tone: "warning"}, hint: taskReview ? "任务版本或对应关系需要确认" : hasTask ? "账号、保存目录和来源已建立关联" : "根据已保存来源生成转存计划", href: taskReview ? href("transfer", "tasks") : hasTask ? href("transfer", "tasks") : href("resources", "register")},
    {title: "核对实际保存", state: hasBaseline ? {value: "completed", action: "查看进度"} : hasTrackedProgress ? {value: "waiting_baseline", action: "立即核对", tone: "warning"} : {value: "pending", action: "等待转存"}, hint: hasBaseline ? "已按网盘目录建立实际内容基线" : hasTrackedProgress ? "任务已建立，首次完整目录核对尚未完成" : "提交转存后，系统会在这里核对实际文件", href: hasTrackedProgress ? href("followup", "active") : null},
    {title: "追更与更新通知", state: detail.notification.enabled ? {value: "enabled", action: "查看通知"} : hasTrackedProgress ? {value: "pending", action: "配置通知", tone: "warning"} : {value: "pending", action: "等待前一步"}, hint: followupIssue ? "来源或追更状态需要处理" : detail.notification.enabled ? "新增内容核实后会进入发送队列" : "可在首次核对完成后开启自动通知", href: hasTrackedProgress ? href(detail.notification.enabled ? "updates" : "followup", detail.notification.enabled ? "settings" : "active") : null},
  ];
  return <div className="work-detail-page">
    <div className="work-detail-heading">
      <div><p className="workbench-eyebrow">作品详情</p><h2>{detail.title}</h2><p>{detail.identity.season ? `第 ${detail.identity.season} 季` : "季数未填写"}{resource?.id ? ` · 登记 #${resource.id}` : ""}</p></div>
      <div className="resource-actions"><Button tone="secondary" disabled={busy} onClick={() => setRequestId(value => value + 1)}>刷新详情</Button><Button tone="secondary" disabled={busy} onClick={() => navigate("resources/register")}>返回作品登记</Button></div>
    </div>
    {detail.warnings?.length ? <Notice>{detail.warnings.join("；")}</Notice> : null}
    <section className="work-detail-workflow" aria-label="作品处理流程">
      <div className="work-detail-workflow-head"><div><p className="workbench-eyebrow">当前流程</p><h3>从来源到通知</h3></div><span className="muted">每一步都保留在这部作品下</span></div>
      <div className="work-detail-workflow-list">{workflow.map((step, index) => <WorkflowStep key={step.title} index={index + 1} {...step} />)}</div>
    </section>
    <section className="work-detail-summary" aria-label="作品摘要">
      <Panel title="当前问题" description="只显示下一步最需要处理的事项">
        {primaryIssue ? <div className="work-detail-issue"><strong>{primaryIssue.title}</strong><p>{primaryIssue.hint}</p><ActionLink href={actionHref(primaryIssue.action)}>去处理</ActionLink></div> : <div className="work-detail-ok"><strong>当前没有待处理问题</strong><p>已登记的信息、追更和通知状态可以继续从下方查看。</p></div>}
        {detail.issues.length > 1 ? <details><summary>查看其他问题（{detail.issues.length - 1}）</summary><ul>{detail.issues.slice(1).map(issue => <li key={issue.code}>{issue.title}：{issue.hint}</li>)}</ul></details> : null}
      </Panel>
      <Panel title="作品身份" description="正式片名是跨模块关联依据">
        <dl className="work-detail-facts"><div><dt>正式片名</dt><dd>{detail.title}</dd></div><div><dt>季数</dt><dd>{detail.identity.season || "未填写"}</dd></div><div><dt>登记资料</dt><dd>{resource ? `#${resource.id}` : "未找到"}</dd></div></dl>
        <div className="inline-actions"><ActionLink href={href("resources", "register")}>查看登记记录</ActionLink>{resource ? <ActionLink href={href("resources", "register", {resource_id: resource.id})}>修正登记资料</ActionLink> : null}</div>
      </Panel>
    </section>
    <Panel title="网盘进度与自有分享" description="只展示已经核实的网盘内容；未核对的目录不会被当作已保存">
      {detail.progress.length ? <div className="work-detail-drive-list">{detail.progress.map(row => {
        const share = row.share;
        return <article className="work-detail-drive" key={`${row.drive}:${row.account}:${row.path}`}>
          <div className="work-detail-drive-head"><div><strong>{row.drive_name}</strong><small>{row.account || "账号待确认"} · {row.path || "保存目录待确认"}</small></div><Status value={row.status} /></div>
          <p>实际已存：{episodes(row.episodes)}{row.total_episodes ? ` / 共 ${row.total_episodes} 集` : ""}</p>
          {row.missing_episodes?.length ? <small>缺集：{episodes(row.missing_episodes)}</small> : null}
          <small>{row.message || "暂无核对说明"} · 上次核对：{time(row.last_checked)}</small>
          {row.destination_snapshot ? <small>快照：{row.destination_snapshot.complete ? "完整" : "不完整"}{row.destination_snapshot.latest_episode ? ` · 最新第 ${row.destination_snapshot.latest_episode} 集` : ""} · {time(row.destination_snapshot.observed_at)}</small> : null}
          {row.source_health && row.source_health.status !== "available" ? <small className="work-detail-error">来源：<Status value={row.source_health.status} />{row.source_health.last_error ? ` · ${row.source_health.last_error}` : " · 等待下一次核对"}</small> : null}
          <div className="work-detail-drive-actions">{share ? <><a className="share-link" href={share.url} target="_blank" rel="noreferrer">查看自有分享 ↗</a><Button tone="text" onClick={() => copyLink(share.url)}>复制链接</Button></> : <span className="muted">暂无已保存的自有分享</span>}<ActionLink href={href("catalog", "inventory", {drive: row.drive, account: row.account, path: row.path})}>打开作品仓库</ActionLink></div>
        </article>;
      })}</div> : <Empty title="暂无可展示的网盘目录" description="请先完成账号关联和仓库同步，或检查已登记作品是否仍有对应目录。" action={<ActionLink href="#catalog/accounts">去查看同步账号</ActionLink>} />}
    </Panel>
    <section className="work-detail-grid">
      <Panel title="追更状态" description="实际保存内容和来源状态">
        {detail.progress.some(row => row.status !== "untracked") ? <div className="work-detail-status-list">{detail.progress.filter(row => row.status !== "untracked").map(row => <div key={`${row.drive}:${row.account}:${row.path}`}><strong>{row.drive_name}</strong><Status value={row.status} /><small>{row.message || "等待下一次核对"}</small></div>)}</div> : <p className="muted">尚未登记追更。</p>}
        <ActionLink href={href("followup", "active")}>打开追更管理</ActionLink>
      </Panel>
      <Panel title="更新通知" description="只针对已验证的新集生成消息">
        <div className="work-detail-notification-state"><Status value={detail.notification.enabled ? detail.notification.status : "disabled"} /><strong>{detail.notification.enabled ? "已开启自动通知" : "尚未开启自动通知"}</strong><small>{detail.notification.groups.length ? `接收群：${detail.notification.groups.map(group => group.name).join("、")}` : "尚未选择接收群"}</small></div>
        {detail.latestBatch ? <p className="muted">最近一批：{episodes(detail.latestBatch.episodes)} · {statusName(detail.latestBatch.status)} · {time(detail.latestBatch.created_at)}</p> : <p className="muted">还没有通知批次。</p>}
        <ActionLink href={href("updates", "settings")}>打开更新通知</ActionLink>
      </Panel>
    </section>
    <details className="work-detail-more"><summary>查看来源、转存任务与历史记录</summary>
      <div className="work-detail-more-grid">
        <div><h3>转存任务</h3>{detail.taskSummaries.length ? detail.taskSummaries.map(task => <p key={`${task.drive}:${task.account}:${task.save_path}`}><strong>{task.drive_name}</strong> · {task.name} · {task.account || "账号待确认"} · {task.save_path || "保存目录待确认"} <Status value={task.status} /></p>) : <p className="muted">暂无关联转存任务。</p>}{(association.repairs || []).length ? <div className="work-detail-source"><strong>关联修复</strong>{(association.repairs || []).map(repair => <p key={repair.id}><Status value={repair.status} /> · {repair.last_error || "等待系统继续核对"} · {time(repair.updated_at)}</p>)}</div> : null}<ActionLink href={href("transfer", "tasks")}>打开转存任务</ActionLink></div>
        <div><h3>资源来源</h3>{detail.resources.length ? detail.resources.map(item => <div className="work-detail-source" key={item.id}><strong>登记 #{item.id}</strong>{item.source_page ? <a href={item.source_page} target="_blank" rel="noreferrer">打开资源来源页面 ↗</a> : null}{item.baidu_url ? <a href={item.baidu_url} target="_blank" rel="noreferrer">百度转存来源 ↗</a> : null}{item.quark_url ? <a href={item.quark_url} target="_blank" rel="noreferrer">夸克转存来源 ↗</a> : null}<p>{item.description || "暂无更新说明。"}</p></div>) : <p className="muted">暂无登记来源。</p>}</div>
        <div><h3>最近通知记录</h3>{detail.batches.length ? detail.batches.slice(0, 5).map(batch => <p key={batch.id}>#{batch.id} · {episodes(batch.episodes)} · {statusName(batch.status)} · {time(batch.created_at)}</p>) : <p className="muted">暂无通知记录。</p>}<ActionLink href={href("updates", "records")}>查看全部通知记录</ActionLink></div>
      </div>
    </details>
  </div>;
}
