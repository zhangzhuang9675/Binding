import { useFeedbackError } from "./feedback";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { Button, Empty, Field, ModuleTabs, Notice, Panel, useHashRoute, useModuleSection } from "./ui";
import { buildHashRoute } from "./routes";

const SECTIONS = [["active", "追更任务"], ["events", "更新记录"], ["completed", "完结归档"], ["register", "登记任务"]];

const statuses = {active: "持续追更", waiting_source: "等待补源", unavailable: "稍后重试", needs_review: "需要核对", reconciling: "核对变更中", completed: "已完结"};
const kinds = {registered: "登记追更", baseline: "首次目录核对", update: "内容更新", source_replaced: "已接续新来源", completed: "完结归档", configured: "更新完结信息"};
const driveName = value => value === "baidu" ? "百度" : value === "quark" ? "夸克" : value || "网盘";
function time(value) {
  if (!value) return "尚未核对";
  return new Intl.DateTimeFormat("zh-CN", {timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false}).format(new Date(value));
}
const numbers = values => values?.length ? values.join("、") : "无";
const getTaskIndex = task => task?.task_index ?? task?.index;
const taskText = task => [task?.name || task?.task_name || (getTaskIndex(task) != null ? `任务 #${getTaskIndex(task)}` : "已有任务"), driveName(task?.drive), task?.account, task?.path || task?.save_path].filter(Boolean).join(" · ");
function taskCandidates(value) {
  if (!value) return [];
  if (Array.isArray(value.candidates)) return value.candidates;
  if (Array.isArray(value.associations)) return value.associations;
  return [];
}

function TitleHistory({ snapshot, current, error, label = "记录时片名" }) {
  if (error) return <small className="error-inline" role="alert">正式片名暂时无法核对：{error}</small>;
  if (!current || !snapshot || current === snapshot) return null;
  return <small className="muted">当前正式片名：{current} · {label}：{snapshot}</small>;
}

function CompletionFields({ completed, total, onCompleted, onTotal }) {
  return <div className="form-grid followup-completion">
    <Field label="本季总集数" hint="未知可留空；确认完结前须填写准确总集数"><input type="number" min="1" max="10000" value={total} onChange={e => onTotal(e.target.value)} /></Field>
    <label className="followup-checkbox"><input type="checkbox" checked={completed} onChange={e => onCompleted(e.target.checked)} /><span>我已核实本季已播完，且总集数准确<small>链接失效时，只有网盘第 1 集至最后一集全部齐全，才移除任务并归档。</small></span></label>
  </div>;
}

function normalizePath(value) {
  if (typeof value !== "string") return "";
  const normalized = value.trim().replace(/\\/g, "/").replace(/\/{2,}/g, "/").replace(/\/$/, "");
  return normalized ? (normalized.startsWith("/") ? normalized : `/${normalized}`) : "/";
}

function RebindControl({ row, run, busy, reload }) {
  const [options, setOptions] = useState(null);
  const [taskKey, setTaskKey] = useState("");
  const identityBlocked = ["identity_changed", "account_unavailable"].includes(row.source_health?.error_code);
  if (!identityBlocked) return null;
  async function loadOptions() {
    const result = await run(() => api("followups/tasks"), "");
    if (!result) return;
    const current = (result.tasks || []).filter(task => task.account === row.account
      && task.drive === row.drive && normalizePath(task.path) === normalizePath(row.path));
    setOptions(current);
    setTaskKey(current.length === 1 ? current[0].task_key : "");
  }
  async function rebind(event) {
    event.preventDefault();
    if (!taskKey) return;
    const result = await run(() => api("followups/rebind", {id: row.id, task_key: taskKey}), "已恢复追更账号绑定");
    if (result) { setOptions(null); setTaskKey(""); await reload(); }
  }
  return <div className="followup-rebind">
    <p className="error-inline" role="alert">当前账号身份已变化，自动核对已暂停。请核对当前任务后恢复。</p>
    {options === null ? <Button type="button" tone="secondary" disabled={busy} onClick={loadOptions}>读取当前任务并重绑定</Button> : options.length ? <form onSubmit={rebind} className="followup-rebind-form">
      <select aria-label="选择要恢复的转存任务" value={taskKey} onChange={event => setTaskKey(event.target.value)} disabled={busy}>
        <option value="">请选择当前任务</option>
        {options.map(task => <option key={task.task_key} value={task.task_key}>{task.name || "未命名任务"} · {task.drive} · {task.path}</option>)}
      </select>
      <Button type="submit" tone="secondary" disabled={busy || !taskKey}>确认重绑定</Button>
    </form> : <p className="error-inline" role="alert">当前没有找到同账号、同保存目录的任务，请先在转存管理核对。</p>}
  </div>;
}

function TrackingRow({ row, run, busy, reload }) {
  const [completed, setCompleted] = useState(row.series_completed);
  const [total, setTotal] = useState(row.total_episodes ?? "");
  const latestRepair = Array.isArray(row.source_repairs) ? row.source_repairs[0] : null;
  // A retry is meaningful only for an actual replacement review. Account
  // identity, task edits, and custom rename/filter rules need the matching
  // controls above and cannot be fixed by searching another source.
  const canRetryReplacement = row.status === "needs_review"
    && ["needs_review", "waiting_source"].includes(latestRepair?.result);
  useEffect(() => {setCompleted(row.series_completed); setTotal(row.total_episodes ?? "");}, [row.series_completed, row.total_episodes]);
  async function check() {
    const result = await run(() => api("followups/check", {id: row.id}), "已核对追更状态");
    if (result) await reload();
  }
  async function retryReplacement() {
    const result = await run(() => api("followups/check", {id: row.id, force_repair: true}), "已重新搜索补源");
    if (result) await reload();
  }
  async function configure(event) {
    event.preventDefault();
    const result = await run(() => api("followups/configure", {id: row.id, series_completed: completed, total_episodes: total === "" ? null : Number(total)}), "已保存完结信息");
    if (result) await reload();
  }
  return <article className="followup-card">
    <div className="followup-card-head"><div><h3>{row.title} <small>{row.year} · 第 {row.season} 季</small></h3><TitleHistory snapshot={row.snapshot_title} current={row.title} error={row.title_error} /><p>{driveName(row.drive)} · {row.account}</p></div><span className={`status ${row.status === "active" ? "good" : ""}`}>{statuses[row.status] || row.status}</span></div>
    <p className="followup-path">保存位置：{row.path}</p>{row.work_key ? <a className="button text" href={buildHashRoute("resources", "detail", {work_key: row.work_key})}>作品详情 →</a> : null}
    <div className="followup-progress"><strong>已存 {row.episodes.length}{row.total_episodes ? ` / ${row.total_episodes}` : ""} 集</strong><span>缺集：{row.total_episodes ? numbers(row.missing_episodes) : "总集数待确认"}</span></div>
    <p>{row.message}</p>
    <RebindControl row={row} run={run} busy={busy} reload={reload} />
    <div className="followup-card-foot"><small>上次核对：{time(row.last_checked)} · 北京时间</small><div className="inline-actions"><Button tone="secondary" disabled={busy} onClick={check}>立即核对</Button>{canRetryReplacement ? <Button tone="text" disabled={busy} onClick={retryReplacement}>重新搜索补源</Button> : null}</div></div>
    <details className="resource-corrections"><summary>完结信息与已存集数</summary><p>已存集数：{numbers(row.episodes)}。这里只统计识别成功的正片文件。</p><form onSubmit={configure}><CompletionFields completed={completed} total={total} onCompleted={setCompleted} onTotal={setTotal} /><Button tone="secondary" type="submit" disabled={busy || row.status === "reconciling"}>保存完结信息</Button></form></details>
  </article>;
}

export function FollowupPage({ run, busy, navigate }) {
  const [view, setView] = useModuleSection("followup", SECTIONS);
  const route = useHashRoute();
  const scoped = route.module === "followup" && (route.params.has("work_key") || route.params.has("resource_id"));
  const workKey = scoped ? route.params.get("work_key") || "" : "";
  const targetResourceId = route.module === "followup" ? route.params.get("resource_id") || "" : "";
  const [state, setState] = useState({active: [], completed: [], events: []});
  const [error, setError] = useFeedbackError();
  const [tasks, setTasks] = useState(null);
  const [resources, setResources] = useState({items: [], total: 0});
  const [search, setSearch] = useState("");
  const [resourceId, setResourceId] = useState("");
  const [taskIndex, setTaskIndex] = useState("");
  const [completed, setCompleted] = useState(false);
  const [total, setTotal] = useState("");
  const [contextLoading, setContextLoading] = useState(false);
  const [contextError, setContextError] = useState("");
  const taskRequest = useRef(0);
  const stateRequest = useRef(0);
  const reload = useCallback(async () => {
    const request = ++stateRequest.current;
    try {
      const next = await api(`followups${workKey ? `?${new URLSearchParams({work_key: workKey})}` : ""}`);
      if (request === stateRequest.current) { setState(next); setError(""); }
    } catch (e) { if (request === stateRequest.current) setError(e.message); }
  }, [workKey]);
  useEffect(() => {setState({active: [], completed: [], events: []}); reload(); const timer = setInterval(() => {if (!document.hidden) reload();}, 15000); return () => { clearInterval(timer); stateRequest.current += 1; };}, [reload]);
  useEffect(() => {
    if (view !== "register" || !scoped) {
      setContextLoading(false);
      if (!scoped) setContextError("");
      return;
    }
    let active = true;
    const request = ++taskRequest.current;
    setResources({items: [], total: 0}); setResourceId(""); setTasks(null); setTaskIndex("");
    setTotal(""); setCompleted(false); setContextError(""); setContextLoading(true);
    async function preload() {
      try {
        if (!workKey) throw new Error("此链接缺少作品标识，请从作品详情重新进入登记任务。");
        const result = await api(`work-associations?${new URLSearchParams({work_key: workKey})}`);
        if (result.work_key !== workKey || !Array.isArray(result.resources)) throw new Error("作品关联资料不一致，请重新读取。");
        if (!active) return;
        const items = result.resources.map(row => ({...row, work_key: workKey, display_title: row.display_title || result.formal_title || row.title}));
        setResources({items, total: items.length});
        if (!targetResourceId) return;
        const selected = items.find(row => String(row.id) === targetResourceId);
        if (!selected) throw new Error("当前登记记录未找到，或不属于此作品。请返回作品详情核对。");
        setResourceId(String(selected.id)); setTotal(selected.analysis?.total_episodes ?? "");
        const choices = await api(`followups/tasks?${new URLSearchParams({resource_id: String(selected.id)})}`);
        if (active && request === taskRequest.current) applyTasks(choices);
      } catch (failure) {
        if (active) setContextError(failure.message);
      } finally {
        if (active) setContextLoading(false);
      }
    }
    preload();
    return () => { active = false; taskRequest.current += 1; };
  }, [view, scoped, workKey, targetResourceId]);
  function applyTasks(result) {
    setTasks(result);
    const allCandidates = taskCandidates(result).filter(Boolean);
    const candidates = allCandidates.filter(item => item.needs_review !== true);
    const selected = result.selected && getTaskIndex(result.selected) != null ? result.selected : allCandidates.length === 1 && candidates.length === 1 ? candidates[0] : null;
    setTaskIndex(selected && getTaskIndex(selected) != null ? String(getTaskIndex(selected)) : "");
  }
  async function loadTasks(resource = resourceId) {
    const request = ++taskRequest.current;
    const suffix = resource ? `?resource_id=${encodeURIComponent(resource)}` : "";
    const result = await run(() => api(`followups/tasks${suffix}`), "");
    if (result && request === taskRequest.current) { applyTasks(result); setContextError(""); }
  }
  async function loadResources(event) {
    event?.preventDefault();
    const result = await run(() => api(`resources?search=${encodeURIComponent(search)}`), "");
    if (result) {setResources(result); setResourceId("");}
  }
  async function register(event) {
    event.preventDefault();
    const task = (tasks?.tasks || taskCandidates(tasks)).find(item => getTaskIndex(item) === Number(taskIndex));
    if (!task || taskIndex === "") return;
    const result = await run(() => api("followups/register", {resource_id: Number(resourceId), task_index: task.index, task_key: task.task_key, series_completed: completed, total_episodes: total === "" ? null : Number(total)}), "已加入追更管理，后台将每 5 分钟核对一次");
    if (result) {setTaskIndex(""); await reload(); setView("active");}
  }
  function selectResource(value) {
    setResourceId(value);
    const resource = resources.items.find(item => item.id === Number(value));
    setTotal(resource?.analysis?.total_episodes ?? ""); setCompleted(false);
    setTasks(null); setTaskIndex("");
    if (scoped) {
      const params = new URLSearchParams(route.params);
      if (value) params.set("resource_id", value); else params.delete("resource_id");
      window.location.hash = buildHashRoute("followup", "register", params);
      return;
    }
    if (value) loadTasks(value);
  }
  const related = [...state.active, ...state.completed];
  const byFollowup = new Map(related.map(row => [row.id, row.work_key]));
  const active = scoped ? state.active.filter(row => row.work_key === workKey) : state.active;
  const archived = scoped ? state.completed.filter(row => row.work_key === workKey) : state.completed;
  const events = scoped ? state.events.filter(event => (event.work_key || byFollowup.get(event.followup_id)) === workKey) : state.events;
  const context = {work_key: scoped ? workKey : undefined, resource_id: targetResourceId};
  return <>
    <ModuleTabs module="followup" items={SECTIONS} value={view} onChange={setView} busy={busy} />
    {scoped ? <Notice>当前仅显示这部作品的追更与更新记录。<a href={buildHashRoute("resources", "detail", context)}>作品详情 →</a> · <a href="#followup/active">查看全部追更</a></Notice> : null}
    <Notice>这里核对实际保存内容并记录更新。需要更新后自动发群消息，请在<a href={buildHashRoute("updates", "settings", context)}>更新通知</a>选择作品和群聊。来源失效且作品未完结时，会先核对已登记候选，再搜索已启用资源来源；只有唯一候选通过片名、网盘、版本和缺集核验才会接续，多个候选会停在待核对。</Notice>
    <section className="module-pane" hidden={view === "register"}>
    <Panel title="追更进度" description="百度和夸克分别追踪 · 每 5 分钟核对 · 时间均为北京时间" action={<div className="resource-actions"><a className="button secondary" href={buildHashRoute("updates", "settings", context)}>配置更新通知</a><Button tone="secondary" disabled={busy} onClick={reload}>刷新列表</Button></div>}>
      <div className="module-summary"><span>追更任务 <strong>{active.length}</strong></span><span>更新记录 <strong>{events.length}</strong></span><span>完结归档 <strong>{archived.length}</strong></span></div>
      {error ? <p role="alert" className="error-inline">{error}</p> : null}
      <div className="module-pane" hidden={view !== "active"}>{active.length ? <div className="followup-list">{active.map(row => <TrackingRow key={row.id} row={row} run={run} busy={busy} reload={reload} />)}</div> : <Empty title="还没有登记追更" description="选择已经建立的转存任务与对应作品，开始记录更新和核对完结情况。" icon="history" action={<Button onClick={() => setView("register")} disabled={busy}>登记任务</Button>} />}</div>
      <div className="module-pane" hidden={view !== "events"}>{events.length ? <div className="followup-events">{events.map(event => <article key={event.id}><div><span className="status">{kinds[event.kind] || event.kind}</span><time dateTime={event.created_at}>{time(event.created_at)}</time></div><h3>{event.current_title || event.title} <small>{driveName(event.detail.drive)} · {event.detail.account}</small></h3><TitleHistory snapshot={event.title} current={event.current_title} error={event.title_error} />{event.kind === "update" ? <><p>发现新增文件 {event.detail.file_count} 个 · 新增正片集数：{numbers(event.detail.episodes)}</p><details><summary>查看新增内容</summary><ul>{event.detail.files?.map((name, index) => <li key={`${name}-${index}`}>{name}</li>)}</ul>{event.detail.file_count > 500 ? <p>仅展示前 500 个文件名。</p> : null}</details></> : <p>{event.detail.message || (event.kind === "completed" ? `已核实第 1–${event.detail.total} 集齐全，已移除追更任务。` : "已保存核对结果")}</p>}</article>)}</div> : <Empty title="还没有更新记录" description="首次核对建立基线；之后检测到的新增文件会记录在这里。检测时间可能晚于实际转存时间。" icon="history" />}</div>
      <div className="module-pane" hidden={view !== "completed"}>{archived.length ? <div className="followup-list">{archived.map(row => <article className="followup-card" key={row.id}><div className="followup-card-head"><div><h3>{row.title}</h3><TitleHistory snapshot={row.snapshot_title} current={row.title} error={row.title_error} /></div><span className="status good">已完结 · {row.total_episodes} 集</span></div><p>{driveName(row.drive)} · {row.account} · {row.year} · 第 {row.season} 季</p><p className="followup-path">{row.path}</p><p>{row.message}</p><small>最后内容核对：{time(row.last_checked)}</small>{row.work_key ? <a className="button text" href={buildHashRoute("resources", "detail", {work_key: row.work_key})}>作品详情 →</a> : null}</article>)}</div> : <Empty title="还没有完结归档" description="来源失效后，已核实播完且网盘全集齐全的任务会自动移到这里。网盘文件和更新记录会保留。" icon="check" />}</div>
    </Panel>
    </section>
    <section className="module-pane" hidden={view !== "register"}>
    <Panel title="登记已有转存任务" description="先在转存管理建立任务，并在资源收集保存相同来源；这里只管理你明确选中的任务">
      <div className="followup-registration-tools"><Button tone="secondary" onClick={() => loadTasks()} disabled={busy || contextLoading || (scoped && !resourceId)}>读取转存任务</Button>{scoped ? <a className="button secondary" href={buildHashRoute("resources", "detail", context)}>返回作品详情</a> : <Button tone="secondary" onClick={() => navigate("resources")} disabled={busy}>去收集替代来源</Button>}</div>
      {contextLoading ? <p className="muted" role="status">正在读取当前作品的登记资料与任务候选…</p> : null}
      {contextError ? <p className="error-inline" role="alert">{contextError}</p> : null}
      {tasks && !tasks.supported ? <Notice>{tasks.reason}</Notice> : null}
      {!scoped ? <form onSubmit={loadResources} className="followup-search"><Field label="查找已收集资源" hint="最多显示 20 条，请输入作品名称缩小范围"><input value={search} onChange={e => setSearch(e.target.value)} placeholder="输入正式片名" maxLength={200} /></Field><Button tone="secondary" type="submit" disabled={busy}>查找资源</Button></form> : null}
      <form onSubmit={register}>
        <div className="form-grid"><Field label="对应资源"><select required value={resourceId} disabled={contextLoading} onChange={e => selectResource(e.target.value)}><option value="">{scoped ? "请选择此作品的登记记录" : "请选择资源（先查找）"}</option>{resources.items.map(item => <option key={item.id} value={item.id}>{item.display_title || item.title} · {item.year || "年份待补"} · 第 {item.season || "?"} 季 · #{item.id}</option>)}</select></Field><Field label="现有转存任务" hint={tasks?.needs_review || taskCandidates(tasks).some(item => item.needs_review) ? "存在多个或未核对的候选，请明确选择；系统不会静默绑定" : taskCandidates(tasks).length === 1 || tasks?.selected ? "已按唯一精确候选回填" : "请选择任务（先读取）"}><select required value={taskIndex} disabled={contextLoading} onChange={e => setTaskIndex(e.target.value)}><option value="">请选择任务（先读取）</option>{(tasks?.tasks || taskCandidates(tasks)).map(task => <option key={getTaskIndex(task)} value={getTaskIndex(task)}>{taskText(task)}</option>)}</select></Field></div>
        {tasks?.selected ? <p className="followup-help" role="status">已关联当前作品的任务：{taskText(tasks.selected)}。提交前仍会校验任务版本。</p> : null}
        {taskCandidates(tasks).some(item => item.needs_review) || tasks?.needs_review ? <p className="error-inline" role="alert">当前作品有多个或发生变化的任务候选，请核对网盘、账号和保存位置后再登记。</p> : null}
        <CompletionFields completed={completed} total={total} onCompleted={setCompleted} onTotal={setTotal} />
        <p className="followup-help">换源按正式片名、年份、季数和版本标记核对。请在资源说明中保留 1080p、4K、国语等版本信息；复杂子目录、重命名或覆盖目录规则需要人工核对。</p>
        <Button type="submit" disabled={busy || contextLoading || Boolean(contextError) || !resourceId || taskIndex === ""}>加入追更管理</Button>
      </form>
    </Panel>
    </section>
  </>;
}
