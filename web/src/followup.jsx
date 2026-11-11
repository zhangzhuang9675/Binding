import { useFeedbackError } from "./feedback";
import React, { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { Button, Empty, Field, ModuleTabs, Notice, Panel, useModuleSection } from "./ui";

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
    <Field label="本季总集数" hint="未知可留空；确认完结前须填写准确总集数"><input type="number" min="1" max="1000" value={total} onChange={e => onTotal(e.target.value)} /></Field>
    <label className="followup-checkbox"><input type="checkbox" checked={completed} onChange={e => onCompleted(e.target.checked)} /><span>我已核实本季已播完，且总集数准确<small>链接失效时，只有网盘第 1 集至最后一集全部齐全，才移除任务并归档。</small></span></label>
  </div>;
}

function TrackingRow({ row, run, busy, reload }) {
  const [completed, setCompleted] = useState(row.series_completed);
  const [total, setTotal] = useState(row.total_episodes ?? "");
  useEffect(() => {setCompleted(row.series_completed); setTotal(row.total_episodes ?? "");}, [row.series_completed, row.total_episodes]);
  async function check() {
    const result = await run(() => api("followups/check", {id: row.id}), "已核对追更状态");
    if (result) await reload();
  }
  async function configure(event) {
    event.preventDefault();
    const result = await run(() => api("followups/configure", {id: row.id, series_completed: completed, total_episodes: total === "" ? null : Number(total)}), "已保存完结信息");
    if (result) await reload();
  }
  return <article className="followup-card">
    <div className="followup-card-head"><div><h3>{row.title} <small>{row.year} · 第 {row.season} 季</small></h3><TitleHistory snapshot={row.snapshot_title} current={row.title} error={row.title_error} /><p>{driveName(row.drive)} · {row.account}</p></div><span className={`status ${row.status === "active" ? "good" : ""}`}>{statuses[row.status] || row.status}</span></div>
    <p className="followup-path">保存位置：{row.path}</p>
    <div className="followup-progress"><strong>已存 {row.episodes.length}{row.total_episodes ? ` / ${row.total_episodes}` : ""} 集</strong><span>缺集：{row.total_episodes ? numbers(row.missing_episodes) : "总集数待确认"}</span></div>
    <p>{row.message}</p>
    <div className="followup-card-foot"><small>上次核对：{time(row.last_checked)} · 北京时间</small><Button tone="secondary" disabled={busy} onClick={check}>立即核对</Button></div>
    <details className="resource-corrections"><summary>完结信息与已存集数</summary><p>已存集数：{numbers(row.episodes)}。这里只统计识别成功的正片文件。</p><form onSubmit={configure}><CompletionFields completed={completed} total={total} onCompleted={setCompleted} onTotal={setTotal} /><Button tone="secondary" type="submit" disabled={busy || row.status === "reconciling"}>保存完结信息</Button></form></details>
  </article>;
}

export function FollowupPage({ run, busy, navigate }) {
  const [view, setView] = useModuleSection("followup", SECTIONS);
  const [state, setState] = useState({active: [], completed: [], events: []});
  const [error, setError] = useFeedbackError();
  const [tasks, setTasks] = useState(null);
  const [resources, setResources] = useState({items: [], total: 0});
  const [search, setSearch] = useState("");
  const [resourceId, setResourceId] = useState("");
  const [taskIndex, setTaskIndex] = useState("");
  const [completed, setCompleted] = useState(false);
  const [total, setTotal] = useState("");
  const reload = useCallback(async () => {
    try {setState(await api("followups")); setError("");} catch (e) {setError(e.message);}
  }, []);
  useEffect(() => {reload(); const timer = setInterval(() => {if (!document.hidden) reload();}, 15000); return () => clearInterval(timer);}, [reload]);
  async function loadTasks(resource = resourceId) {
    const suffix = resource ? `?resource_id=${encodeURIComponent(resource)}` : "";
    const result = await run(() => api(`followups/tasks${suffix}`), "");
    if (result) {
      setTasks(result);
      const allCandidates = taskCandidates(result).filter(Boolean);
      const candidates = allCandidates.filter(item => item.needs_review !== true);
      const selected = result.selected && (result.selected.task_index != null || result.selected.index != null) ? result.selected : allCandidates.length === 1 && candidates.length === 1 ? candidates[0] : null;
      setTaskIndex(selected && getTaskIndex(selected) != null ? String(getTaskIndex(selected)) : "");
    }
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
    setTotal(resource?.analysis.total_episodes ?? ""); setCompleted(false);
    setTasks(null); setTaskIndex("");
    if (value) loadTasks(value);
  }
  return <>
    <ModuleTabs module="followup" items={SECTIONS} value={view} onChange={setView} busy={busy} />
    <Notice>这里核对实际保存内容并记录更新。需要更新后自动发群消息，请在<a href="#updates">更新通知</a>选择作品和群聊。来源失效时先核对已存内容；没有合适候选会保留目录等待你补充新链接。</Notice>
    <section className="module-pane" hidden={view === "register"}>
    <Panel title="追更进度" description="百度和夸克分别追踪 · 每 5 分钟核对 · 时间均为北京时间" action={<div className="resource-actions"><Button tone="secondary" disabled={busy} onClick={() => navigate("updates")}>配置更新通知</Button><Button tone="secondary" disabled={busy} onClick={reload}>刷新列表</Button></div>}>
      <div className="module-summary"><span>追更任务 <strong>{state.active.length}</strong></span><span>更新记录 <strong>{state.events.length}</strong></span><span>完结归档 <strong>{state.completed.length}</strong></span></div>
      {error ? <p role="alert" className="error-inline">{error}</p> : null}
      <div className="module-pane" hidden={view !== "active"}>{state.active.length ? <div className="followup-list">{state.active.map(row => <TrackingRow key={row.id} row={row} run={run} busy={busy} reload={reload} />)}</div> : <Empty title="还没有登记追更" description="选择已经建立的转存任务与对应作品，开始记录更新和核对完结情况。" icon="history" action={<Button onClick={() => setView("register")} disabled={busy}>登记任务</Button>} />}</div>
      <div className="module-pane" hidden={view !== "events"}>{state.events.length ? <div className="followup-events">{state.events.map(event => <article key={event.id}><div><span className="status">{kinds[event.kind] || event.kind}</span><time dateTime={event.created_at}>{time(event.created_at)}</time></div><h3>{event.current_title || event.title} <small>{driveName(event.detail.drive)} · {event.detail.account}</small></h3><TitleHistory snapshot={event.title} current={event.current_title} error={event.title_error} />{event.kind === "update" ? <><p>发现新增文件 {event.detail.file_count} 个 · 新增正片集数：{numbers(event.detail.episodes)}</p><details><summary>查看新增内容</summary><ul>{event.detail.files?.map((name, index) => <li key={`${name}-${index}`}>{name}</li>)}</ul>{event.detail.file_count > 500 ? <p>仅展示前 500 个文件名。</p> : null}</details></> : <p>{event.detail.message || (event.kind === "completed" ? `已核实第 1–${event.detail.total} 集齐全，已移除追更任务。` : "已保存核对结果")}</p>}</article>)}</div> : <Empty title="还没有更新记录" description="首次核对建立基线；之后检测到的新增文件会记录在这里。检测时间可能晚于实际转存时间。" icon="history" />}</div>
      <div className="module-pane" hidden={view !== "completed"}>{state.completed.length ? <div className="followup-list">{state.completed.map(row => <article className="followup-card" key={row.id}><div className="followup-card-head"><div><h3>{row.title}</h3><TitleHistory snapshot={row.snapshot_title} current={row.title} error={row.title_error} /></div><span className="status good">已完结 · {row.total_episodes} 集</span></div><p>{driveName(row.drive)} · {row.account} · {row.year} · 第 {row.season} 季</p><p className="followup-path">{row.path}</p><p>{row.message}</p><small>最后内容核对：{time(row.last_checked)}</small></article>)}</div> : <Empty title="还没有完结归档" description="来源失效后，已核实播完且网盘全集齐全的任务会自动移到这里。网盘文件和更新记录会保留。" icon="check" />}</div>
    </Panel>
    </section>
    <section className="module-pane" hidden={view !== "register"}>
    <Panel title="登记已有转存任务" description="先在转存管理建立任务，并在资源收集保存相同来源；这里只管理你明确选中的任务">
      <div className="followup-registration-tools"><Button tone="secondary" onClick={() => loadTasks()} disabled={busy}>读取转存任务</Button><Button tone="secondary" onClick={() => navigate("resources")} disabled={busy}>去收集替代来源</Button></div>
      {tasks && !tasks.supported ? <Notice>{tasks.reason}</Notice> : null}
      <form onSubmit={loadResources} className="followup-search"><Field label="查找已收集资源" hint="最多显示 20 条，请输入作品名称缩小范围"><input value={search} onChange={e => setSearch(e.target.value)} placeholder="输入正式片名" maxLength={200} /></Field><Button tone="secondary" type="submit" disabled={busy}>查找资源</Button></form>
      <form onSubmit={register}>
        <div className="form-grid"><Field label="对应资源"><select required value={resourceId} onChange={e => selectResource(e.target.value)}><option value="">请选择资源（先查找）</option>{resources.items.map(item => <option key={item.id} value={item.id}>{item.display_title || item.title} · {item.year || "年份待补"} · 第 {item.season || "?"} 季 · #{item.id}</option>)}</select></Field><Field label="现有转存任务" hint={tasks?.needs_review || taskCandidates(tasks).some(item => item.needs_review) ? "存在多个或未核对的候选，请明确选择；系统不会静默绑定" : taskCandidates(tasks).length === 1 || tasks?.selected ? "已按唯一精确候选回填" : "请选择任务（先读取）"}><select required value={taskIndex} onChange={e => setTaskIndex(e.target.value)}><option value="">请选择任务（先读取）</option>{(tasks?.tasks || taskCandidates(tasks)).map(task => <option key={getTaskIndex(task)} value={getTaskIndex(task)}>{taskText(task)}</option>)}</select></Field></div>
        {tasks?.selected ? <p className="followup-help" role="status">已关联当前作品的任务：{taskText(tasks.selected)}。提交前仍会校验任务版本。</p> : null}
        {taskCandidates(tasks).some(item => item.needs_review) || tasks?.needs_review ? <p className="error-inline" role="alert">当前作品有多个或发生变化的任务候选，请核对网盘、账号和保存位置后再登记。</p> : null}
        <CompletionFields completed={completed} total={total} onCompleted={setCompleted} onTotal={setTotal} />
        <p className="followup-help">换源按正式片名、年份、季数和版本标记核对。请在资源说明中保留 1080p、4K、国语等版本信息；复杂子目录、重命名或覆盖目录规则需要人工核对。</p>
        <Button type="submit" disabled={busy || !resourceId || taskIndex === ""}>加入追更管理</Button>
      </form>
    </Panel>
    </section>
  </>;
}