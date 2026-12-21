import { useFeedbackError } from "./feedback";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { expectedTargets } from "./delivery-model";
import { api } from "./api";
import { Button, Empty, Field, ModuleTabs, Notice, PageNotes, Panel, useHashRoute, useModuleSection } from "./ui";
import { buildHashRoute } from "./routes";
import { instalmentText } from "./instalment-text";
import { EngineAutomationSettings } from "./engine-settings";

const DRIVE_NAMES = { baidu: "百度网盘", quark: "夸克网盘" };
const STATUS_NAMES = {
  active: "已开启", enabled: "已开启", paused: "已暂停", disabled: "已暂停",
  ready: "已验证", verified: "已验证", blocked: "暂不能通知", waiting: "等待核对",
  waiting_baseline: "等待首次核对", waiting_update: "等待新集或新一期", waiting_share: "等待分享验证",
  waiting_verification: "等待验证", waiting_files: "等待各盘存齐", unavailable: "暂时无法验证", needs_review: "需要核对",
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
    enabled: subscription?.enabled ?? true,
    group_ids: subscription?.group_ids || [],
    baidu_url: subscription?.baidu_url || linked.baidu || "",
    quark_url: subscription?.quark_url || linked.quark || "",
  }));
  const [targetSnapshots, setTargetSnapshots] = useState(() => expectedTargets(groups));
  const selected = new Set(form.group_ids);
  const targetGroups = groups.filter(group => group.channel === "qq" || (group.channel === "xiaohongshu" && xhsReady));
  const availableIds = new Set(targetGroups.map(group => group.id));
  const missingIds = form.group_ids.filter(id => !availableIds.has(id));
  const change = (key, value) => setForm(current => ({ ...current, [key]: value }));
  function toggleGroup(id, enabled) {
    if (enabled) setTargetSnapshots(current => ({...current, ...expectedTargets(groups.filter(group => group.id === id))}));
    setForm(current => ({ ...current, group_ids: enabled
      ? [...new Set([...current.group_ids, id])]
      : current.group_ids.filter(value => value !== id) }));
  }
  const expected = expectedTargets(targetGroups.filter(group => selected.has(group.id)));
  const changed = Object.keys(expected).some(key => expected[key].some((field, i) => targetSnapshots[key]?.[i] !== field));
  const hasInvalidGroup = changed || missingIds.length > 0 || targetGroups.some(group => selected.has(group.id) && !group.enabled);
  const invalidSelection = form.enabled && (!form.group_ids.length || hasInvalidGroup);
  function save(event) {
    event.preventDefault();
    if (invalidSelection) return;
    onSave({work_key: work.work_key, ...form,
      ...(form.enabled ? {expected_targets: expected} : {}),
      baidu_url: advanced ? form.baidu_url : linked.baidu, quark_url: advanced ? form.quark_url : linked.quark});
  }
  return <form className="updates-config-form" onSubmit={save}>
    <label className="updates-switch">
      <input type="checkbox" checked={form.enabled} onChange={event => change("enabled", event.target.checked)} />
      <span><strong>自动发送这部作品的更新消息</strong><small>首次核对记录现有内容。之后，同一集或同一期的同一部分在所有启用网盘存好后，才向勾选的群发一次。</small></span>
    </label>
    <fieldset className="updates-targets">
      <legend>接收更新的群聊</legend>
      {changed && <p role="alert">接收群已修改，请取消勾选后重新选择，核对目标再保存。</p>}
      {targetGroups.length ? targetGroups.map(group => <label className="checkbox" key={group.id}>
        <input type="checkbox" checked={selected.has(group.id)} disabled={!group.enabled && !selected.has(group.id)} onChange={event => toggleGroup(group.id, event.target.checked)} />
        <span>{group.name}<small>{group.channel === "xiaohongshu" ? "小红书群" : `QQ 群 · ${group.identifier}`}{group.enabled ? "" : " · 已停用，请取消选择或到群聊管理启用"}</small></span>
      </label>) : <p>还没有可用的群聊目标。<a href="#groups">先到群聊管理添加 →</a></p>}
      {missingIds.map(id => <label className="checkbox" key={`missing-${id}`}><input type="checkbox" checked onChange={() => toggleGroup(id, false)} /><span>失效的群目标 #{id}<small>目标已删除或不支持此通知，请取消选择。</small></span></label>)}
    </fieldset>
    {linked.baidu || linked.quark ? <PageNotes title={`已验证的分享链接（${[linked.baidu && "百度", linked.quark && "夸克"].filter(Boolean).join("、")}）`}>
      <small>{linked.source}，保存时自动使用。</small>
      {linked.baidu ? <label className="field"><span>百度网盘分享链接</span><input type="url" readOnly value={linked.baidu} /></label> : null}
      {linked.quark ? <label className="field"><span>夸克网盘分享链接</span><input type="url" readOnly value={linked.quark} /></label> : null}
    </PageNotes> : <p className="updates-form-note">保存后将按已关联目录核对自有分享。<a href={buildHashRoute("catalog", "inventory", {work_key: work.work_key, resource_id: resourceId})}>查看作品仓库 →</a></p>}
    <details className="updates-advanced-links" open={advanced} onToggle={event => setAdvanced(event.currentTarget.open)}>
      <summary>高级：手动覆盖分享链接</summary>
      <p className="updates-form-note">仅在确认链接归属和新增内容后使用。留空时后台沿用已验证链接，或按已关联目录创建并验证自己的分享。</p>
      <Field label="百度自有分享链接覆盖（可选）" hint="用于发给群友；转存来源链接不会自动带入。">
        <input type="url" maxLength={4000} value={form.baidu_url} placeholder={linked.baidu || "https://pan.baidu.com/s/…"} onChange={event => change("baidu_url", event.target.value)} />
      </Field>
      <Field label="夸克自有分享链接覆盖（可选）" hint="链接会在保存通知设置时按覆盖值提交。">
        <input type="url" maxLength={4000} value={form.quark_url} placeholder={linked.quark || "https://pan.quark.cn/s/…"} onChange={event => change("quark_url", event.target.value)} />
      </Field>
    </details>
    {form.enabled && hasInvalidGroup ? <p className="error-inline updates-config-error" role="alert">请取消已停用或失效的群目标，再保存通知设置。</p> : null}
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
        <p>实际已存：{instalmentText(drive.instalments) || episodeText(drive.episodes)}</p>
        {(verification?.instalments?.length || verification?.episodes?.length) ? <p>分享已核对：{instalmentText(verification.instalments) || episodeText(verification.episodes)}</p> : null}
        <small>{verification?.message || (drive.baseline_ready ? "等待验证自己的分享内容。" : "首次核对会记录已有集数和期数。")}</small>
        {shareUrl ? <div><a href={shareUrl} target="_blank" rel="noreferrer">查看自己的分享 ↗</a></div> : null}
      </article>;
    })}</div>
  </>;
}

function NotificationBatch({ batch, resourceId }) {
  const title = batch.current_title || batch.title;
  return <article className="updates-batch">
    <div className="updates-batch-head"><div><h3>{title}</h3><TitleHistory snapshot={batch.title} current={batch.current_title} error={batch.title_error} /><small>本次新增：{instalmentText(batch.instalments) || episodeText(batch.episodes)} · 通知 #{batch.id}</small></div><div><StatusBadge value={batch.status} /><div><time dateTime={batch.created_at}>{formatTime(batch.created_at)}</time></div></div></div>
    {batch.work_key ? <a className="button text" href={buildHashRoute("resources", "detail", {work_key: batch.work_key, resource_id: resourceId})}>作品详情 →</a> : null}
    {batch.text ? <PageNotes title="查看消息正文"><pre className="updates-message">{batch.text}</pre></PageNotes> : null}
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
  const recordWorkKey = section === "records" ? workKey : "";
  const reload = useCallback(async () => {
    const id = ++requestId.current;
    try {
      const next = validateState(await api(`update-notifications${recordWorkKey ? `?${new URLSearchParams({work_key: recordWorkKey})}` : ""}`));
      if (id === requestId.current) { setState(next); setError(""); }
      return next;
    } catch (failure) {
      if (id === requestId.current) setError(failure.message);
      return null;
    }
  }, [recordWorkKey, setError]);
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
    const result = await run(() => api("update-notifications/configure", payload), payload.enabled ? "已保存更新通知，各启用网盘存好并验证后自动通知" : "已暂停这部作品的更新通知");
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
      <EngineAutomationSettings section="push" run={run} busy={busy || checking} />
      <PageNotes title="群聊目标与发送测试">
        <p>要设置作品更新的收件群或测试群聊连通性，请打开<a href="#groups/targets">群聊目标</a>。</p>
      </PageNotes>
    </section>
    {error ? <Notice><span role="alert">{error} <Button tone="text" onClick={reload}>重新读取</Button></span></Notice> : null}
    {scoped ? <Notice>当前作品的通知设置与记录。<a href={buildHashRoute("resources", "detail", context)}>作品详情 →</a> · <a href="#updates/settings">查看全部作品</a></Notice> : null}
    <section className="module-pane" hidden={section !== "settings"}>
    {data.sender_agent && !(state?.sender_online ?? data.sender_agent.online) ? <Notice>
      群消息执行端{data.sender_agent.paired ? "已离线" : "尚未配对"}，待发消息会在执行端在线后投递。
      <a href="#groups/connections">查看执行端连接</a>
    </Notice> : null}
    {!state ? <Panel title="读取更新通知"><p>{error ? "暂时未能读取配置，请重试。" : "正在读取作品、通知设置与发送记录…"}</p></Panel> : works.length || scoped ? <>
      <div className="updates-toolbar">
        <Field label="选择已登记的作品"><select value={work?.work_key || ""} onChange={event => chooseWork(event.target.value)}>{!work ? <option value="" disabled>指定作品当前不可通知，请选择作品</option> : null}{works.map(row => <option key={row.work_key} value={row.work_key}>{[row.title, row.year, row.season && `第 ${row.season} 季`].filter(Boolean).join(" · ")}</option>)}</select></Field>
        {work ? <a className="button secondary" href={buildHashRoute("resources", "detail", context)}>作品详情</a> : null}
        <Button tone="secondary" onClick={reload} disabled={busy || checking}>刷新状态</Button>
        <Button onClick={process} disabled={busy || checking || !works.length}>{checking ? "正在核对…" : "立即核对全部更新"}</Button>
      </div>
      {work ? <div className="updates-layout">
        <Panel title={`《${work.title}》通知设置`} action={subscription?.enabled ? <Button tone="secondary" disabled={busy || checking} onClick={() => save({work_key: work.work_key, group_ids: subscription.group_ids, baidu_url: subscription.baidu_url || "", quark_url: subscription.quark_url || "", enabled: false})}>暂停通知</Button> : null}>
          <NotificationForm key={`${work.work_key}:${formVersion}`} work={work} subscription={subscription} groups={data.groups} xhsReady={Boolean(data.capabilities?.xiaohongshu_group_text_calibrated)} busy={busy || checking} onSave={save} resourceId={resourceId} />
        </Panel>
        <Panel title="网盘进度与分享验证"><DriveVerification work={work} subscription={subscription} resourceId={resourceId} /></Panel>
      </div> : <Panel title="当前作品暂不可配置通知"><Empty title="这部作品没有有效的登记" description="可以选择其他已登记作品，或在「通知记录」查看这部作品的历史消息。" action={<a className="button secondary" href={buildHashRoute("resources", "detail", context)}>查看当前作品详情</a>} icon="followup" /></Panel>}
    </> : <Panel title="开始接收作品更新"><Empty title="还没有已登记作品" description="在作品登记中保存作品及来源后，即可在这里选择作品和接收群聊。" action={<Button onClick={() => navigate("resources/register")}>打开作品登记</Button>} icon="followup" /></Panel>}
    <PageNotes title="更新通知如何发送">
      <p>首次扫描记录各网盘的现有内容。同一集、同一期或同一期的同一部分在所有启用网盘都存好，且各盘的自有分享通过验证后，系统才向选中的群发送一次。</p>
      <p>QQ 发送需要执行端在线、QQ 已登录且桌面可操作；小红书需要登录并完成群消息校准。<a href="#groups/connections">查看连接状态 →</a></p>
      {state ? <p>后台约每 {state.poll_seconds || 60} 秒处理更新通知，页面每 20 秒刷新结果。</p> : null}
    </PageNotes>
    </section>
    <section className="module-pane" hidden={section !== "records"}>
    {state ? <Panel title="更新通知记录" description="每批更新保留消息内容和各群发送结果；结果待核对时不会自动重发" action={works.length || scoped ? <select aria-label="筛选通知记录" value={scoped ? "selected" : "all"} onChange={event => chooseRecordView(event.target.value)} style={{width:"auto",minWidth:140}}><option value="all">全部作品</option><option value="selected" disabled={!work && !scoped}>当前作品{work ? `：${work.title}` : ""}</option></select> : null}>
      {batches.length ? <div className="updates-batch-list">{batches.map(batch => <NotificationBatch key={batch.id} batch={batch} resourceId={batch.work_key === workKey ? resourceId : undefined} />)}</div> : <Empty title="还没有更新通知" description="首次扫描只建立基线。各启用网盘存齐并验证新的集、期或分段后，消息和各群结果会显示在这里。" icon="template" />}
    </Panel> : <Panel title="读取通知记录"><p>{error ? "暂时未能读取记录，请重试。" : "正在读取更新消息与各群发送结果…"}</p></Panel>}
    </section>
  </>;
}
