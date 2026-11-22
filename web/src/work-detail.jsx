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
  const hasTrackedProgress = detail.progress.some(row => row.status !== "untracked");
  const hasBaseline = detail.progress.some(row => row.baseline_ready);
  const followupIssue = detail.progress.find(row => ["waiting_source", "unavailable", "needs_review"].includes(row.status));
  return <div className="work-detail-page">
    <div className="work-detail-heading">
      <div><p className="workbench-eyebrow">作品详情</p><h2>{detail.title}</h2><p>{detail.identity.season ? `第 ${detail.identity.season} 季` : "季数未填写"}{resource?.id ? ` · 登记 #${resource.id}` : ""}</p></div>
      <div className="resource-actions"><Button tone="secondary" disabled={busy} onClick={() => setRequestId(value => value + 1)}>刷新详情</Button>{resource ? <ActionLink href={href("resources", "register", {resource_id: resource.id})}>编辑登记</ActionLink> : null}<Button tone="secondary" disabled={busy} onClick={() => navigate("resources/register")}>返回作品登记</Button></div>
    </div>
    {detail.warnings?.length ? <Notice>{detail.warnings.join("；")}</Notice> : null}
    {primaryIssue ? <Notice><strong>{primaryIssue.title}</strong> · {primaryIssue.hint} <ActionLink href={actionHref(primaryIssue.action)}>去处理</ActionLink>{detail.issues.length > 1 ? <span className="muted"> · 还有 {detail.issues.length - 1} 项待处理</span> : null}</Notice> : null}
    <Panel title="网盘进度与自有分享" description="按网盘查看已保存集数和可用分享">
      {detail.progress.length ? <div className="work-detail-table-wrap"><table className="work-detail-table work-detail-drive-table">
        <thead><tr><th>网盘</th><th>账号 / 保存目录</th><th>状态</th><th>实际已存</th><th>自有分享</th><th>操作</th></tr></thead>
        <tbody>{detail.progress.map(row => {
          const share = row.share;
          return <tr key={`${row.drive}:${row.account}:${row.path}`}>
            <th scope="row">{row.drive_name}</th>
            <td>{row.account || "账号待确认"}<small>{row.path || "保存目录待确认"}</small></td>
            <td><Status value={row.status} /></td>
            <td>{episodes(row.episodes)}{row.total_episodes ? <small>共 {row.total_episodes} 集</small> : null}{row.missing_episodes?.length ? <small className="work-detail-error">缺集：{episodes(row.missing_episodes)}</small> : null}</td>
            <td>{share ? <div className="work-detail-cell-stack"><a className="share-link" href={share.url} target="_blank" rel="noreferrer">查看自有分享 ↗</a><Button tone="text" onClick={() => copyLink(share.url)}>复制链接</Button></div> : <span className="muted">暂无已保存的自有分享</span>}</td>
            <td><ActionLink href={href("catalog", "inventory", {drive: row.drive, account: row.account, path: row.path})}>打开作品仓库</ActionLink></td>
          </tr>;
        })}</tbody>
      </table></div> : <Empty title="暂无可展示的网盘目录" description="请先完成账号关联和仓库同步，或检查已登记作品是否仍有对应目录。" action={<ActionLink href="#catalog/accounts">去查看同步账号</ActionLink>} />}
    </Panel>
    <Panel title="追更与更新通知" description="查看当前状态并进入对应模块处理">
      <div className="work-detail-table-wrap"><table className="work-detail-table"><thead><tr><th>模块</th><th>状态</th><th>最近进度</th><th>操作</th></tr></thead><tbody>
        <tr><th scope="row">追更状态</th><td><Status value={followupIssue?.status || (hasBaseline ? "completed" : hasTrackedProgress ? "active" : "untracked")} /></td><td>{detail.progress.some(row => row.status !== "untracked") ? <div className="work-detail-cell-stack">{detail.progress.filter(row => row.status !== "untracked").map(row => <span key={`${row.drive}:${row.account}:${row.path}`}><strong>{row.drive_name}</strong> · {row.message || "等待下一次核对"}{row.last_checked ? ` · ${time(row.last_checked)}` : ""}</span>)}</div> : <span className="muted">尚未登记追更</span>}</td><td><ActionLink href={href("followup", "active")}>打开追更管理</ActionLink></td></tr>
        <tr><th scope="row">更新通知</th><td><Status value={detail.notification.enabled ? detail.notification.status : "disabled"} /></td><td>{detail.notification.enabled ? `接收群：${detail.notification.groups.length ? detail.notification.groups.map(group => group.name).join("、") : "尚未选择接收群"}` : detail.latestBatch ? `最近批次：${episodes(detail.latestBatch.episodes)} · ${statusName(detail.latestBatch.status)} · ${time(detail.latestBatch.created_at)}` : "尚未开启自动通知"}</td><td><ActionLink href={href("updates", "settings")}>打开更新通知</ActionLink></td></tr>
      </tbody></table></div>
    </Panel>
    <details className="work-detail-more"><summary>查看来源、转存任务与历史记录</summary>
      <div className="work-detail-more-grid">
        <section><h3>转存任务</h3><div className="work-detail-table-wrap"><table className="work-detail-table"><thead><tr><th>网盘</th><th>任务</th><th>账号</th><th>保存目录</th><th>状态</th></tr></thead><tbody>{detail.taskSummaries.length ? detail.taskSummaries.map(task => <tr key={`${task.drive}:${task.account}:${task.save_path}`}><td>{task.drive_name}</td><td>{task.name}</td><td>{task.account || "账号待确认"}</td><td>{task.save_path || "保存目录待确认"}</td><td><Status value={task.status} /></td></tr>) : <tr><td colSpan="5" className="muted">暂无关联转存任务。</td></tr>}{(association.repairs || []).map(repair => <tr key={`repair:${repair.id}`}><td colSpan="5"><Status value={repair.status} /> · {repair.last_error || "等待系统继续核对"} · {time(repair.updated_at)}</td></tr>)}</tbody></table></div><ActionLink href={href("transfer", "tasks")}>打开转存任务</ActionLink></section>
        <section><h3>资源来源</h3><div className="work-detail-table-wrap"><table className="work-detail-table"><thead><tr><th>登记</th><th>来源页面</th><th>百度来源</th><th>夸克来源</th><th>更新说明</th></tr></thead><tbody>{detail.resources.length ? detail.resources.map(item => <tr key={item.id}><th scope="row">#{item.id}</th><td>{item.source_page ? <a href={item.source_page} target="_blank" rel="noreferrer">打开来源页面 ↗</a> : <span className="muted">未记录</span>}</td><td>{item.baidu_url ? <a href={item.baidu_url} target="_blank" rel="noreferrer">打开链接 ↗</a> : <span className="muted">无</span>}</td><td>{item.quark_url ? <a href={item.quark_url} target="_blank" rel="noreferrer">打开链接 ↗</a> : <span className="muted">无</span>}</td><td>{item.description || "暂无更新说明"}</td></tr>) : <tr><td colSpan="5" className="muted">暂无登记来源。</td></tr>}</tbody></table></div></section>
        <section><h3>最近通知记录</h3><div className="work-detail-table-wrap"><table className="work-detail-table"><thead><tr><th>编号</th><th>新增集数</th><th>状态</th><th>时间</th></tr></thead><tbody>{detail.batches.length ? detail.batches.slice(0, 5).map(batch => <tr key={batch.id}><th scope="row">#{batch.id}</th><td>{episodes(batch.episodes)}</td><td><Status value={batch.status} /></td><td>{time(batch.created_at)}</td></tr>) : <tr><td colSpan="4" className="muted">暂无通知记录。</td></tr>}</tbody></table></div><ActionLink href={href("updates", "records")}>查看全部通知记录</ActionLink></section>
      </div>
    </details>
  </div>;
}
