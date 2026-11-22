import { useFeedbackError } from "./feedback";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { Button, Empty, Field, ModuleTabs, Notice, Panel, useHashRoute, useModuleSection } from "./ui";
import { buildHashRoute } from "./routes";
import { EngineAutomationSettings } from "./engine-settings";

const DRIVE_NAMES = { baidu: "百度网盘", quark: "夸克网盘" };
const STATUS_NAMES = {
  active: "已开启", enabled: "已开启", paused: "已暂停", disabled: "已暂停",
  ready: "已验证", verified: "已验证", blocked: "暂不能通知", waiting: "等待核对",
  waiting_baseline: "等待首次核对", waiting_update: "等待新增剧集", waiting_share: "等待分享验证",
  waiting_verification: "等待验证", waiting_files: "等待新集保存", unavailable: "暂时无法验证", needs_review: "需要核对",
  pending: "等待执行端", queued: "已加入队列", sending: "正在发送", sent: "已发送",
  failed: "发送失败", unknown: "结果待核对", cancelled: "已取消", partial: "部分目标已处理",
};
const GOOD_STATUSES = new Set(["active", "enabled", "ready", "verified", "sent"]);
const BAD_STATUSES = new Set(["blocked", "failed", "needs_review"]);
const UPDATE_SECTIONS = [["settings", "通知设置"], ["records", "通知记录"], ["channels", "通知渠道"]];
const EXTERNAL_UPDATE_SECTIONS = UPDATE_SECTIONS.filter(([id]) => id !== "channels");
const TIME_FORMAT = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
});

function formatTime(value) {
  if (!value) return "尚未核对";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "时间待核对" : TIME_FORMAT.format(date);
}

function episodeText(values) {
  if (!values?.length) return "暂无可确认的正片集数";
  const episodes = [...new Set(values)].sort((a, b) => a - b);
  const ranges = [];
  let first = episodes[0];
  let last = first;
  for (const episode of episodes.slice(1)) {
    if (episode === last + 1) last = episode;
    else { ranges.push(first === last ? `${first}` : `${first}–${last}`); first = episode; last = episode; }
  }
  ranges.push(first === last ? `${first}` : `${first}–${last}`);
  return `第 ${ranges.join("、")} 集`;
}

function statusName(value) {
  return STATUS_NAMES[value] || value || "等待核对";
}

function StatusBadge({ value, label }) {
  return <span className={`status ${GOOD_STATUSES.has(value) ? "good" : BAD_STATUSES.has(value) ? "bad" : ""}`}>{label || statusName(value)}</span>;
}

function TitleHistory({ snapshot, current, error, label = "消息片名" }) {
  if (error) return <small className="error-inline" role="alert">正式片名暂时无法核对：{error}</small>;
  if (!current || !snapshot || current === snapshot) return null;
  return <small className="muted">当前正式片名：{current} · {label}：{snapshot}</small>;
}

function validateState(value) {
  if (!value || !Array.isArray(value.works) || !Array.isArray(value.subscriptions) || !Array.isArray(value.batches)) {
    throw new Error("更新通知数据不完整，请刷新页面或检查后台版本");
  }
  return value;
}

function verifiedLinks(work, subscription) {
  const raw = work?.verified_links || work?.associations?.verified_links || subscription?.verified_links || {};
  const links = Array.isArray(raw) ? raw.reduce((result, item) => {
    if (item?.drive && item.url) result[item.drive] = item.url;
    return result;
  }, {}) : raw;
  return {
    baidu: links.baidu || links.baidu_url || "",
    quark: links.quark || links.quark_url || "",
    source: work?.link_source || work?.associations?.link_source || subscription?.link_source || "作品仓库已验证分享",
  };
}

function NotificationForm({ work, subscription, groups, busy, onSave, resourceId, xhsReady }) {
  const linked = verifiedLinks(work, subscription);
  const hasExplicitLinks = Boolean(subscription?.baidu_url || subscription?.quark_url);
  const [advanced, setAdvanced] = useState(hasExplicitLinks && (!linked.baidu || subscription?.baidu_url !== linked.baidu || !linked.quark || subscription?.quark_url !== linked.quark));
  const [form, setForm] = useState(() => ({
    enabled: subscription?.enabled ?? false,
    group_ids: subscription?.group_ids || [],
    baidu_url: subscription?.baidu_url || linked.baidu || "",
    quark_url: subscription?.quark_url || linked.quark || "",
  }));
  const selected = new Set(form.group_ids);
  const targetGroups = groups.filter(group => group.channel === "qq" || (group.channel === "xiaohongshu" && xhsReady));
  const availableIds = new Set(targetGroups.map(group => group.id));
  const missingIds = form.group_ids.filter(id => !availableIds.has(id));
  const change = (key, value) => setForm(current => ({ ...current, [key]: value }));
  function toggleGroup(id, enabled) {
    setForm(current => ({ ...current, group_ids: enabled
      ? [...new Set([...current.group_ids, id])]
      : current.group_ids.filter(value => value !== id) }));
  }
  const hasInvalidGroup = missingIds.length > 0 || targetGroups.some(group => selected.has(group.id) && !group.enabled);
  const invalidSelection = form.enabled && (!form.group_ids.length || hasInvalidGroup);
  function save(event) {
    event.preventDefault();
    onSave({work_key: work.work_key, ...form, baidu_url: advanced ? form.baidu_url : linked.baidu, quark_url: advanced ? form.quark_url : linked.quark});
  }
  return <form className="updates-config-form" onSubmit={save}>
    <label className="updates-switch">
      <input type="checkbox" checked={form.enabled} onChange={event => change("enabled", event.target.checked)} />
      <span><strong>自动发送这部作品的更新消息</strong><small>首次完整核对建立基线；启用前和暂停期间的历史更新不会补发。</small></span>
    </label>
    <fieldset className="updates-targets">
      <legend>接收更新的群聊</legend>
      {targetGroups.length ? targetGroups.map(group => <label className="checkbox" key={group.id}>
        <input type="checkbox" checked={selected.has(group.id)} disabled={!group.enabled && !selected.has(group.id)} onChange={event => toggleGroup(group.id, event.target.checked)} />
        <span>{group.name}<small>{group.channel === "xiaohongshu" ? "小红书群 · " : "QQ 群 · "}{group.identifier}{group.enabled ? "" : " · 已停用，请取消选择或到群聊管理启用"}</small></span>
      </label>) : <p>还没有可用的群聊目标。<a href="#groups">先到群聊管理添加 →</a></p>}
      {missingIds.map(id => <label className="checkbox" key={`missing-${id}`}><input type="checkbox" checked onChange={() => toggleGroup(id, false)} /><span>失效的群目标 #{id}<small>目标已删除或不支持此通知，请取消选择。</small></span></label>)}
    </fieldset>
    <p className="updates-form-note">QQ 群和已登录校准的小红书群都可以接收文字更新通知。QQ 频道、图片和笔记发布仍未接入。</p>
    {linked.baidu || linked.quark ? <div className="updates-linked-links" aria-live="polite">
      <strong>作品仓库已验证的自有分享</strong><small>{linked.source}。链接默认只读，保存时自动使用。</small>
      {linked.baidu ? <label className="field"><span>百度网盘分享链接</span><input type="url" readOnly value={linked.baidu} /></label> : null}
      {linked.quark ? <label className="field"><span>夸克网盘分享链接</span><input type="url" readOnly value={linked.quark} /></label> : null}
    </div> : <p className="updates-form-note">自有分享链接可以留空并保存通知设置。后台会按已关联目录创建或验证自己的分享，确认新增剧集后才通知；也可在<a href={buildHashRoute("catalog", "inventory", {work_key: work.work_key, resource_id: resourceId})}>作品仓库</a>查看。</p>}
    <details className="updates-advanced-links" open={advanced} onToggle={event => setAdvanced(event.currentTarget.open)}>
      <summary>高级：手动覆盖分享链接</summary>
      <p className="updates-form-note">仅在确认链接归属和新增集数后使用。留空时后台沿用已验证链接，或按已关联目录创建并验证自己的分享。</p>
      <Field label="百度自有分享链接覆盖（可选）" hint="用于发给群友；转存来源链接不会自动带入。">
        <input type="url" maxLength={4000} value={form.baidu_url} placeholder={linked.baidu || "https://pan.baidu.com/s/…"} onChange={event => change("baidu_url", event.target.value)} />
      </Field>
      <Field label="夸克自有分享链接覆盖（可选）" hint="链接会在保存通知设置时按覆盖值提交。">
        <input type="url" maxLength={4000} value={form.quark_url} placeholder={linked.quark || "https://pan.quark.cn/s/…"} onChange={event => change("quark_url", event.target.value)} />
      </Field>
    </details>
    <p className="updates-form-note">至少一个网盘的实际文件和自有分享都验证包含新集后，才会生成消息。百度和夸克分别标注进度，同一次更新按群去重。</p>
    {invalidSelection ? <p className="error-inline updates-config-error" role="alert">开启通知前，请选择至少一个已启用且已校准的群聊，并移除失效目标。</p> : null}
    <div className="form-actions"><Button type="submit" disabled={busy || invalidSelection}>保存通知设置</Button><a className="button text" href="#delivery">查看发送队列 →</a></div>
  </form>;
}

function DriveVerification({ work, subscription, resourceId }) {
  const linked = verifiedLinks(work, subscription);
  return <>
    {work.title_error ? <p className="error-inline" role="alert">{work.title_error} <a href={buildHashRoute("catalog", "inventory", {work_key: work.work_key, resource_id: resourceId})}>前往作品仓库 →</a></p> : null}
    <div className="updates-health"><StatusBadge value={subscription?.enabled ? subscription.status : "paused"} label={!subscription ? "尚未配置" : undefined} /><p>{subscription?.message || "保存通知设置后，后台会核对已保存内容和自己的分享。"}</p></div>
    {["blocked", "waiting_verification", "needs_review"].includes(subscription?.status) ? <div className="updates-blocked">当前更新尚未满足发送条件。请按下方每个网盘的原因处理，再立即核对。</div> : null}
    <div className="updates-drive-list">{work.drives.map(drive => {
      const verification = subscription?.drives?.find(row => row.drive === drive.drive && row.account === drive.account && row.path === drive.path);
      const shareUrl = verification?.url || (work.drives.filter(row => row.drive === drive.drive).length === 1 ? linked[drive.drive] : "");
      return <article className="updates-drive" key={`${drive.drive}:${drive.account}:${drive.path}`}>
        <div className="updates-drive-heading"><strong>{DRIVE_NAMES[drive.drive] || drive.drive}</strong><StatusBadge value={verification?.status || (drive.baseline_ready ? "waiting_verification" : "waiting_baseline")} label={!drive.baseline_ready ? "等待首次完整核对" : undefined} /></div>
        <p>{drive.account} · {drive.path}</p>
        <p>实际已存：{episodeText(drive.episodes)}</p>
        {verification?.episodes?.length ? <p>分享已核对：{episodeText(verification.episodes)}</p> : null}
        <small>{verification?.message || (drive.baseline_ready ? "等待验证自己的分享内容。" : "首次完整目录只建立基线，不发送历史剧集通知。")}</small>
        {shareUrl ? <div><a href={shareUrl} target="_blank" rel="noreferrer">查看自己的分享 ↗</a></div> : null}
      </article>;
    })}</div>
  </>;
}

function NotificationBatch({ batch, resourceId }) {
  const title = batch.current_title || batch.title;
  return <article className="updates-batch">
    <div className="updates-batch-head"><div><h3>{title}</h3><TitleHistory snapshot={batch.title} current={batch.current_title} error={batch.title_error} /><small>本次新增：{episodeText(batch.episodes)} · 通知 #{batch.id}</small></div><div><StatusBadge value={batch.status} /><div><time dateTime={batch.created_at}>{formatTime(batch.created_at)}</time></div></div></div>
    {batch.work_key ? <a className="button text" href={buildHashRoute("resources", "detail", {work_key: batch.work_key, resource_id: resourceId})}>作品详情 →</a> : null}
    <pre className="updates-message">{batch.text}</pre>
    {batch.jobs?.length ? batch.jobs.map(job => <div className="updates-job" key={job.id}><strong>{job.target_name} <span className="muted">· 任务 #{job.id}</span></strong><StatusBadge value={job.status} />{job.current_title || job.title ? <TitleHistory snapshot={job.title} current={job.current_title} error={job.title_error} /> : null}{job.last_error ? <small className={job.status === "failed" ? "delivery-failure" : undefined}>{job.last_error}</small> : null}</div>) : <p className="updates-jobs-empty">尚未创建群发送任务。</p>}
  </article>;
}

export function UpdateNotificationsPage({ data, run, busy, navigate }) {
  const updateSections = data.engine?.bundled ? UPDATE_SECTIONS : EXTERNAL_UPDATE_SECTIONS;
  const [section, selectSection] = useModuleSection("updates", updateSections);
  const route = useHashRoute();
  const scoped = route.module === "updates" && (route.params.has("work_key") || route.params.has("resource_id"));
  const workKey = scoped ? route.params.get("work_key") || "" : "";
  const resourceId = route.module === "updates" ? route.params.get("resource_id") || "" : "";
  const [state, setState] = useState(null);
  const [error, setError] = useFeedbackError();
  const [formVersion, setFormVersion] = useState(0);
  const [checking, setChecking] = useState(false);
  const requestId = useRef(0);
  const reload = useCallback(async () => {
    const id = ++requestId.current;
    try {
      const next = validateState(await api(`update-notifications${workKey ? `?${new URLSearchParams({work_key: workKey})}` : ""}`));
      if (id === requestId.current) { setState(next); setError(""); }
      return next;
    } catch (failure) {
      if (id === requestId.current) setError(failure.message);
      return null;
    }
  }, [workKey]);
  useEffect(() => {
    let disposed = false;
    let pending = false;
    setState(null);
    reload();
    const timer = window.setInterval(async () => {
      if (disposed || pending || document.hidden) return;
      pending = true;
      try { await reload(); } finally { pending = false; }
    }, 20000);
    return () => { disposed = true; window.clearInterval(timer); requestId.current += 1; };
  }, [reload]);
  const works = state?.works || [];
  const work = scoped ? works.find(row => row.work_key === workKey) : works[0];
  const subscription = state?.subscriptions.find(row => row.work_key === work?.work_key);
  const batches = scoped ? state?.batches.filter(row => row.work_key === workKey) || [] : state?.batches || [];
  const context = {work_key: work?.work_key || workKey, resource_id: resourceId};
  function chooseWork(next) {
    const params = new URLSearchParams(route.params);
    params.set("work_key", next);
    if (next !== workKey) params.delete("resource_id");
    window.location.hash = buildHashRoute("updates", section, params);
  }
  function chooseRecordView(next) {
    if (next === "selected" && work) { chooseWork(work.work_key); return; }
    const params = new URLSearchParams(route.params);
    params.delete("work_key"); params.delete("resource_id");
    window.location.hash = buildHashRoute("updates", "records", params);
  }
  async function save(payload) {
    const result = await run(() => api("update-notifications/configure", payload), payload.enabled ? "已保存更新通知，后续新集验证通过后自动入队" : "已暂停这部作品的更新通知");
    if (result) { await reload(); setFormVersion(version => version + 1); }
  }
  async function process() {
    setChecking(true);
    try {
      const result = await run(() => api("update-notifications/process", {}), "已请求核对更新与分享，请查看各作品的处理结果");
      if (result) await reload();
    } finally { setChecking(false); }
  }
  return <>
    <ModuleTabs module="updates" items={updateSections} value={section} onChange={selectSection} busy={busy || checking} />
    <section className="module-pane" hidden={section !== "channels"}>
      <Notice>这里配置转存引擎的运行通知渠道。作品更新群消息的目标和发送测试请到群聊管理的连接状态中操作。</Notice>
      <EngineAutomationSettings section="push" run={run} busy={busy || checking} />
    </section>
    {error ? <Notice><span role="alert">{error} <Button tone="text" onClick={reload}>重新读取</Button></span></Notice> : null}
    {scoped ? <Notice>当前仅显示这部作品的通知设置与记录。<a href={buildHashRoute("resources", "detail", context)}>作品详情 →</a> · <a href="#updates/settings">查看全部作品</a></Notice> : null}
    <section className="module-pane" hidden={section !== "settings"}>
    <Notice>你提供作品和转存来源，后台持续核对自己的网盘。实际新增剧集通过自有分享验证后，自动加入选定 QQ 群或已校准小红书群的发送队列；首次基线不群发，重复扫描不重复通知。</Notice>
    <div className="updates-steps" aria-label="自动更新通知流程">
      {[["登记作品", "你填写片名和来源链接"], ["确认新集", "核对实际保存的正片"], ["验证分享", "创建或检查自己的链接"], ["自动通知", "按预设群聊逐一发送"]].map(([title, hint], index) => <div key={title}><i>{index + 1}</i><span><strong>{title}</strong><small>{hint}</small></span></div>)}
    </div>
    {!state ? <Panel title="读取更新通知"><p>{error ? "暂时未能读取配置，请重试。" : "正在读取作品、通知设置与发送记录…"}</p></Panel> : works.length || scoped ? <>
      <div className="updates-toolbar">
        <Field label="选择已登记追更的作品"><select value={work?.work_key || ""} onChange={event => chooseWork(event.target.value)}>{!work ? <option value="" disabled>指定作品当前不可通知，请选择作品</option> : null}{works.map(row => <option key={row.work_key} value={row.work_key}>{row.title} · {row.year} · 第 {row.season} 季</option>)}</select></Field>
        {work ? <a className="button secondary" href={buildHashRoute("resources", "detail", context)}>作品详情</a> : null}
        <Button tone="secondary" onClick={reload} disabled={busy || checking}>刷新状态</Button>
        <Button onClick={process} disabled={busy || checking || !works.length}>{checking ? "正在核对…" : "立即核对全部更新"}</Button>
      </div>
      <div className="updates-poll-note"><span className="local-dot" />后台约每 {state.poll_seconds || 60} 秒处理更新通知 · 追更目录按原核对周期扫描 · 结果每 10 秒刷新</div>
      {work ? <div className="updates-layout">
        <Panel title={`《${work.title}》通知设置`} description="来源链接与发送给群友的自有分享分别管理" action={subscription?.enabled ? <Button tone="secondary" disabled={busy || checking} onClick={() => save({work_key: work.work_key, group_ids: subscription.group_ids, baidu_url: subscription.baidu_url || "", quark_url: subscription.quark_url || "", enabled: false})}>暂停通知</Button> : null}>
          <NotificationForm key={`${work.work_key}:${formVersion}`} work={work} subscription={subscription} groups={data.groups} xhsReady={Boolean(data.capabilities?.xiaohongshu_group_text_calibrated)} busy={busy || checking} onSave={save} resourceId={resourceId} />
        </Panel>
        <Panel title="网盘进度与分享验证" description="只按当前网盘已确认的内容表述进度"><DriveVerification work={work} subscription={subscription} resourceId={resourceId} /><p className="updates-form-note" style={{marginTop:16}}>QQ 发送还需要已配对的 Windows 执行端在线，并保持 QQ 登录和桌面可操作。<a href="#delivery">查看执行端与队列 →</a></p></Panel>
      </div> : <Panel title="当前作品暂不可配置通知"><Empty title="没有找到这部作品的追更资料" description="请在作品详情核对登记与追更状态。已有通知记录仍可在“通知记录”查看。" action={<a className="button secondary" href={buildHashRoute("resources", "detail", context)}>查看当前作品详情</a>} icon="followup" /></Panel>}
    </> : <Panel title="开始接收作品更新"><Empty title="还没有可通知的追更作品" description="先登记作品与来源链接，提交持续转存任务；已存在的转存任务也可以在追更管理登记。" action={<div className="resource-actions"><Button onClick={() => navigate("resources")}>登记作品与链接</Button><Button tone="secondary" onClick={() => navigate("followup")}>登记已有追更</Button></div>} icon="followup" /></Panel>}
    </section>
    <section className="module-pane" hidden={section !== "records"}>
    {state ? <Panel title="更新通知记录" description="每批更新保留消息内容和各群发送结果；结果待核对时不会自动重发" action={works.length || scoped ? <select aria-label="筛选通知记录" value={scoped ? "selected" : "all"} onChange={event => chooseRecordView(event.target.value)} style={{width:"auto",minWidth:140}}><option value="all">全部作品</option><option value="selected" disabled={!work && !scoped}>当前作品{work ? `：${work.title}` : ""}</option></select> : null}>
      {batches.length ? <div className="updates-batch-list">{batches.map(batch => <NotificationBatch key={batch.id} batch={batch} resourceId={batch.work_key === workKey ? resourceId : undefined} />)}</div> : <Empty title="还没有更新通知" description="首次扫描只建立基线。之后出现已保存、已验证的新集，消息和各群结果会显示在这里。" icon="template" />}
    </Panel> : <Panel title="读取通知记录"><p>{error ? "暂时未能读取记录，请重试。" : "正在读取更新消息与各群发送结果…"}</p></Panel>}
    </section>
  </>;
}
