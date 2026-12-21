import React, { useEffect, useMemo, useState } from "react";
import { api } from "./api";
import { buildHashRoute } from "./routes";
import { Button, Empty, Notice, Panel, Status as SharedStatus } from "./ui";
import { deriveWorkDetail } from "./work-detail-model";
import { statusLabel, statusMeta } from "./status-model";
import { instalmentText } from "./instalment-text";
import { RegistrationStatus } from "./registration-status";
import { notify } from "./feedback";
import "./work-detail.css";

function statusName(value) {
  return statusLabel(value);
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
  function actionHref(action, issue) {
    if (issue?.code === "delivery_issue") {
      return buildHashRoute("delivery", "queue", issue.jobId ? {id: issue.jobId} : {status: issue.status});
    }
    const [module, section = ""] = action.split("/");
    return href(module, section, issue?.code === "resource_missing" ? {resource_id: ""} : {});
  }
  async function copyLink(url) {
    try {
      if (!navigator.clipboard) throw new Error("当前浏览器无法访问剪贴板，请打开链接后手动复制");
      await navigator.clipboard.writeText(url);
      notify("已复制自有分享链接");
    } catch (failure) { notify(failure.message || "复制失败，请重试", "error"); }
  }

  if (!workKey) {
    return <Panel title="作品详情" description="请从作品登记或通知记录进入一部具体作品。">
      <Empty title="尚未选择作品" description="详情页需要一个明确的正式作品身份。请返回作品登记，在对应行点击“详情”。" action={<Button onClick={() => navigate("resources/register")}>返回作品登记</Button>} />
    </Panel>;
  }
  if (loading) return <Panel title="作品详情"><p role="status">正在读取作品关联…</p></Panel>;
  if (error) return <Panel title="作品详情"><div className="error-inline" role="alert">{error}<Button type="button" tone="text" onClick={() => setRequestId(value => value + 1)}>重新读取</Button></div></Panel>;
  if (association?.exists === false && detail?.warnings.length) return <Panel title="作品详情"><Empty title="作品资料暂时无法读取" description={detail.warnings.join("；")} action={<Button tone="secondary" onClick={() => setRequestId(value => value + 1)}>重新读取</Button>} /></Panel>;
  if (association?.exists === false) return <Panel title="作品详情"><Empty title="没有找到这部作品" description="记录可能已移除，或当前连接的服务已发生变化。请返回作品登记选择。" action={<Button tone="secondary" onClick={() => navigate("resources/register")}>返回作品登记</Button>} /></Panel>;
  if (!detail) return null;
  return <div className="work-detail-page">
    <div className="work-detail-heading">
      <div><p className="workbench-eyebrow">作品详情</p><h2>{detail.title}</h2><p>{detail.identity.season ? `第 ${detail.identity.season} 季` : "季数未填写"}{resource?.id ? ` · 登记 #${resource.id}` : ""}</p></div>
      <div className="resource-actions"><Button tone="secondary" disabled={busy} onClick={() => setRequestId(value => value + 1)}>刷新详情</Button>{resource ? <ActionLink href={href("resources", "register", {resource_id: resource.id})}>编辑登记</ActionLink> : null}<Button tone="secondary" disabled={busy} onClick={() => navigate("resources/register")}>返回作品登记</Button></div>
    </div>
    {detail.warnings?.length ? <Notice>{detail.warnings.join("；")}</Notice> : null}
    {detail.issues.length ? <div className="work-detail-issues" aria-label="待处理事项">{detail.issues.map(issue => {
      const meta = statusMeta(issue.status || (issue.code === "delivery_issue" ? "unknown" : "needs_review"));
      return <Notice key={issue.code}><strong>{issue.title}</strong> · {issue.hint} <ActionLink href={actionHref(issue.action, issue)}>去处理</ActionLink><small className={`status ${meta.tone}`}>{meta.label}</small></Notice>;
    })}</div> : null}
    <nav className="work-flow" aria-label="作品流程">
      {detail.flow.map(step => {
        const [module, section] = step.href.split("/");
        const content = <><span>{step.label}</span><strong>{step.text}</strong></>;
        return module === "transfer" && !data.engine?.bundled
          ? <div key={module}>{content}</div>
          : <a href={href(module, section)} key={step.label}>{content}</a>;
      })}
    </nav>
    <Panel title="网盘进度与自有分享" description="按网盘查看已保存的集数、期数和可用分享">
      {detail.progress.length ? <><div className="work-detail-table-wrap work-detail-drive-table-wrap"><table className="work-detail-table work-detail-drive-table">
        <thead><tr><th>网盘</th><th>账号 / 保存目录</th><th>状态</th><th>实际已存</th><th>自有分享</th><th>操作</th></tr></thead>
        <tbody>{detail.progress.map(row => {
          const share = row.share;
          const owned = resource?.[`${row.drive}_save_path`] === row.path ? resource.owned_progress[row.drive] : null;
          const check = resource?.[`${row.drive}_save_path`] === row.path ? resource.owned_verification?.[row.drive] : null;
          const oldCount = owned && check && !["verified", "partial"].includes(check.status);
          const ownedUnit = owned?.kind === "issue" ? "期" : "集";
          return <tr key={`${row.drive}:${row.account}:${row.path}`}>
            <th scope="row">{row.drive_name}</th>
            <td>{row.account || "账号待确认"}<small>{row.path || "保存目录待确认"}</small></td>
            <td>{oldCount ? <SharedStatus value={check.status === "unbound" ? "review" : "needs_review"} description={check.status === "unbound" ? "请重新关联目标目录" : "请重新核实目录快照"} /> : owned ? <SharedStatus value={check?.status === "partial" ? "partial" : "confirmed"} /> : <SharedStatus value={row.status} />}</td>
            <td>{owned ? <>{oldCount && "上次核实 · "}{owned.kind === "empty" ? "已存 0 集/期" : `已存 ${owned.count} ${ownedUnit}`}{owned.latest != null && <small>第 {owned.latest} {ownedUnit}{owned.parts?.length > 0 && `（${owned.parts.join("、")}）`}</small>}</> : episodes(row.episodes)}{!owned && row.total_episodes ? <small>共 {row.total_episodes} 集</small> : null}{!owned && row.missing_episodes?.length ? <small className="work-detail-error">缺集：{episodes(row.missing_episodes)}</small> : null}</td>
            <td>{share ? <div className="work-detail-cell-stack"><a className="share-link" href={share.url} target="_blank" rel="noreferrer">查看自有分享 ↗</a><Button tone="text" onClick={() => copyLink(share.url)}>复制链接</Button></div> : <span className="muted">暂无已保存的自有分享</span>}</td>
            <td><ActionLink href={href("catalog", "inventory", {drive: row.drive, account: row.account, path: row.path})}>打开作品仓库</ActionLink></td>
          </tr>;
        })}</tbody>
      </table></div><div className="work-detail-drive-cards">{detail.progress.map(row => { const share = row.share; const owned = resource?.[`${row.drive}_save_path`] === row.path ? resource.owned_progress[row.drive] : null; const check = resource?.[`${row.drive}_save_path`] === row.path ? resource.owned_verification?.[row.drive] : null; const oldCount = owned && check && !["verified", "partial"].includes(check.status); const ownedUnit = owned?.kind === "issue" ? "期" : "集"; return <article className="work-detail-drive-card" key={`mobile-${row.drive}:${row.account}:${row.path}`}><h3>{row.drive_name}</h3><dl><div><dt>账号 / 保存目录</dt><dd>{row.account || "账号待确认"}<small>{row.path || "保存目录待确认"}</small></dd></div><div><dt>实际已存</dt><dd>{owned ? <>{oldCount && "上次核实 · "}{owned.kind === "empty" ? "已存 0 集/期" : `已存 ${owned.count} ${ownedUnit}`}</> : episodes(row.episodes)}{!owned && row.missing_episodes?.length ? <small className="work-detail-error">缺集：{episodes(row.missing_episodes)}</small> : null}</dd></div><div><dt>自有分享</dt><dd>{share ? <div className="work-detail-cell-stack"><a className="share-link" href={share.url} target="_blank" rel="noreferrer">查看自有分享 ↗</a><Button tone="text" onClick={() => copyLink(share.url)}>复制链接</Button></div> : <span className="muted">暂无已保存的自有分享</span>}</dd></div><div><dt>当前状态</dt><dd>{oldCount ? <SharedStatus value={check.status === "unbound" ? "review" : "needs_review"} /> : owned ? <SharedStatus value={check?.status === "partial" ? "partial" : "confirmed"} /> : <SharedStatus value={row.status} />}</dd></div></dl><ActionLink href={href("catalog", "inventory", {drive: row.drive, account: row.account, path: row.path})}>打开作品仓库</ActionLink></article>; })}</div></> : <Empty title="暂无可展示的网盘目录" description="请先完成账号关联和仓库同步，或检查已登记作品是否仍有对应目录。" action={<ActionLink href="#catalog/accounts">去查看同步账号</ActionLink>} />}
    </Panel>
    <Panel title="登记与更新通知" description="查看当前状态并进入对应模块处理">
      <div className="work-detail-table-wrap"><table className="work-detail-table"><thead><tr><th>模块</th><th>状态</th><th>最近进度</th><th>操作</th></tr></thead><tbody>
        {resource && <tr><th scope="row">作品状态</th><td><RegistrationStatus resource={resource} /></td><td>{resource.lifecycle?.message || "等待核对登记资料"}</td><td><ActionLink href={href("resources", "register", {resource_id: ""})}>查看作品登记</ActionLink></td></tr>}
        <tr><th scope="row">更新通知</th><td><SharedStatus value={detail.notification.enabled ? detail.notification.status : "disabled"} /></td><td>{detail.notification.enabled ? `接收群：${detail.notification.groups.length ? detail.notification.groups.map(group => group.name).join("、") : "尚未选择接收群"}` : detail.latestBatch ? `最近批次：${instalmentText(detail.latestBatch.instalments) || episodes(detail.latestBatch.episodes)} · ${statusName(detail.latestBatch.status)} · ${time(detail.latestBatch.created_at)}` : "尚未开启自动通知"}</td><td><ActionLink href={href("updates", "settings")}>打开更新通知</ActionLink></td></tr>
      </tbody></table></div>
    </Panel>
    <details className="work-detail-more"><summary>查看来源、转存任务与历史记录</summary>
      <div className="work-detail-more-grid">
        <section><h3>转存任务</h3><div className="work-detail-table-wrap"><table className="work-detail-table"><thead><tr><th>网盘</th><th>任务</th><th>账号</th><th>保存目录</th><th>状态</th></tr></thead><tbody>{detail.taskSummaries.length ? detail.taskSummaries.map(task => <tr key={`${task.drive}:${task.account}:${task.save_path}`}><td>{task.drive_name}</td><td>{task.name}</td><td>{task.account || "账号待确认"}</td><td>{task.save_path || "保存目录待确认"}</td><td><SharedStatus value={task.status} /></td></tr>) : <tr><td colSpan="5" className="muted">暂无关联转存任务。</td></tr>}{(association.repairs || []).map(repair => <tr key={`repair:${repair.id}`}><td colSpan="5"><SharedStatus value={repair.status} /> · {repair.last_error || "等待系统继续核对"} · {time(repair.updated_at)}</td></tr>)}</tbody></table></div><ActionLink href={href("transfer", "tasks")}>打开转存任务</ActionLink></section>
        <section><h3>资源来源</h3><div className="work-detail-table-wrap"><table className="work-detail-table"><thead><tr><th>登记</th><th>来源页面</th><th>百度来源</th><th>夸克来源</th><th>更新说明</th></tr></thead><tbody>{detail.resources.length ? detail.resources.map(item => <tr key={item.id}><th scope="row">#{item.id}</th><td>{item.source_page ? <a href={item.source_page} target="_blank" rel="noreferrer">打开来源页面 ↗</a> : <span className="muted">未记录</span>}</td><td>{item.baidu_url ? <a href={item.baidu_url} target="_blank" rel="noreferrer">打开链接 ↗</a> : <span className="muted">无</span>}</td><td>{item.quark_url ? <a href={item.quark_url} target="_blank" rel="noreferrer">打开链接 ↗</a> : <span className="muted">无</span>}</td><td>{item.description || "暂无更新说明"}</td></tr>) : <tr><td colSpan="5" className="muted">暂无登记来源。</td></tr>}</tbody></table></div></section>
        <section><h3>最近通知记录</h3><div className="work-detail-table-wrap"><table className="work-detail-table"><thead><tr><th>编号</th><th>新增集 / 期</th><th>状态</th><th>时间</th></tr></thead><tbody>{detail.batches.length ? detail.batches.slice(0, 5).map(batch => <tr key={batch.id}><th scope="row">#{batch.id}</th><td>{instalmentText(batch.instalments) || episodes(batch.episodes)}</td><td><SharedStatus value={batch.status} /></td><td>{time(batch.created_at)}</td></tr>) : <tr><td colSpan="4" className="muted">暂无通知记录。</td></tr>}</tbody></table></div><ActionLink href={href("updates", "records")}>查看全部通知记录</ActionLink></section>
      </div>
    </details>
  </div>;
}
