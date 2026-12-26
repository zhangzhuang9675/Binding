import { notify, useFeedbackError } from "./feedback";
import React, { useEffect, useRef, useState } from "react";
import { Button, Empty, Field, Icon, ModuleTabs, Notice, Panel, useHashRoute, useModuleSection } from "./ui";
import { engineApi, engineStream, registrationTaskChange } from "./engine-api";
import { api } from "./api";
import { SourceLinkStatus, SourceStatusProvider, sourceStatusLabel } from "./source-link-status";
import { sourceRole } from "./registration-source-order";
import { clone, DRIVE_NAMES, EngineLoading, EngineModal, JsonEditor, RunLog, useEngineConfig } from "./engine-ui";
import { EngineFileBrowser } from "./engine-files";
import { EngineAutomationSettings } from "./engine-settings";
import "./operations.css";

const SECTIONS=[["tasks","任务列表"],["import","任务导入"],["schedule","定时规则"]];

const fresh=()=>({task_uid:crypto.randomUUID(),taskname:"",shareurl:"",savepath:"/影视",account_name:"",pattern:"",replace:"",ignore_extension:false,sort_index:1,startfid:"",update_subdir:"",update_subdir_resave_mode:false,enddate:"",runweek:[1,2,3,4,5,6,7],addition:{},sync_task_config:{enable:false,sync_task_id:"",delay_seconds:0}});
const beijingDate=()=>new Intl.DateTimeFormat("en-CA",{timeZone:"Asia/Shanghai",year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(new Date()).filter(part=>["year","month","day"].includes(part.type)).sort((a,b)=>["year","month","day"].indexOf(a.type)-["year","month","day"].indexOf(b.type)).map(part=>part.value).join("-");
function planState(task,cron,today) {
  if(task.shareurl_ban)return {label:"引擎已暂停来源",bad:true};
  if(task.runweek?.length===0)return {label:"已暂停"};
  if(task.enddate && task.enddate<today)return {label:"已过截止日期"};
  if(!cron?.trim())return {label:"未设置全局定时规则"};
  return {label:"已配置计划"};
}
function queueState(task,cron,today) {
  if (task.shareurl_ban) return "source_invalid";
  if (task.runweek?.length === 0) return "paused";
  if (task.enddate && task.enddate < today) return "expired";
  if (!cron?.trim()) return "unscheduled";
  return "scheduled";
}

function fallbackTriggers(unavailable, selected, tasks, groups) {
  const saved = new Map(tasks.map(task => [task._binding_task_key, task]));
  const queued = new Set(selected.map(task => task._binding_task_key));
  const today = beijingDate();
  const weekday = new Date(today + "T00:00:00Z").getUTCDay() || 7;
  const triggers = [];
  for (const source of unavailable) {
    const key = source._binding_task_key;
    const order = groups[key]?.task_keys;
    if (!Array.isArray(order) || !order.includes(key) || order.some(member => queued.has(member))) continue;
    const replacement = order.find(member => {
      const row = saved.get(member);
      return member !== key && groups[member]?.task_keys?.includes(key) && row && !row.shareurl_ban
        && (!row.enddate || row.enddate >= today)
        && (row.runweek === undefined || (Array.isArray(row.runweek) && row.runweek.includes(weekday)));
    });
    if (replacement) {
      queued.add(replacement);
      triggers.push({row: saved.get(replacement), priority: groups[replacement].priority});
    }
  }
  return triggers;
}
const RUN_FAILURE = /\b(error|failed|failure|exception|traceback|fatal)\b|失败|错误|异常|中断|失效|❌/i;
function summarizeRun(lines, tasks, error = "", nameOf = task => task.taskname) {
  const output = lines.flatMap(line => String(line).split("\n")).map(line => line.trim()).filter(Boolean);
  const failures = output.filter(line => RUN_FAILURE.test(line));
  if (error || failures.length) return {error: error || failures.slice(-3).join("；") || "引擎输出了疑似失败信息，请核对运行输出", needsReconcile: true};
  return {updated: [`已接收 ${tasks.length} 个转存任务的完整输出`, ...tasks.map(task => `任务“${nameOf(task) || "未命名任务"}”：来源 ${task.shareurl || "未显示"}，保存目录 ${task.savepath || "未设置"}`)], needsReconcile: true};
}
export function runStatus(run, task) {
  if (!run) return {engineLabel:"未运行", engineTone:"neutral", reconcileLabel:"待核对", reconcileTone:"warning", detail:"最近 100 次网页运行中未查到此任务"};
  const taskResult = Array.isArray(run.task_results) ? run.task_results.find(result =>
    task?.task_uid && result?.task_uid === task.task_uid) : null;
  const status = taskResult?.status || (task?.task_uid && Array.isArray(run.task_results) && run.task_results.length
    ? "unknown" : run.status);
  const detail = taskResult?.message || run.error_message;
  if (status === "success") return {engineLabel:"已完成", engineTone:"good", reconcileLabel:"结果待核对", reconcileTone:"warning", detail:detail || "引擎已结束，请核对网盘实际新增内容", needsCheck:true};
  if (status === "waiting_verification") return {engineLabel:"等待核验", engineTone:"bad", reconcileLabel:"先核验再重试", reconcileTone:"bad", detail:detail || taskResult?.next_action || "前置目录核验未完成", needsCheck:true};
  if (status === "partial_failed") return {engineLabel:"部分失败", engineTone:"bad", reconcileLabel:"逐项核对", reconcileTone:"bad", detail:detail || "部分任务失败，请按任务结果逐项核对", needsCheck:true};
  if (status === "failed") return {engineLabel:"执行失败", engineTone:"bad", reconcileLabel:"核对失败", reconcileTone:"bad", detail:detail || "运行失败"};
  if (status === "unknown") return {engineLabel:"结果待核对", engineTone:"bad", reconcileLabel:"结果待核对", reconcileTone:"warning", detail:detail || "运行结果尚未确认，请核对网盘和运行状态", needsCheck:true};
  if (run.status === "aborted") return {engineLabel:"运行已中断", engineTone:"bad", reconcileLabel:"结果待核对", reconcileTone:"warning", detail:run.error_message || "运行租约已中断，请核对网盘和运行状态", needsCheck:true};
  if (run.status === "needs_review") return {engineLabel:"需要核对", engineTone:"bad", reconcileLabel:"待处理", reconcileTone:"bad", detail:run.error_message || "运行需要人工核对"};
  return {engineLabel:"运行中", engineTone:"running", reconcileLabel:"待核对", reconcileTone:"warning", detail:run.error_message || "输出尚未确认实际转存结果"};
}
function latestRunForTask(history, task) {
  if (!Array.isArray(history) || !task) return null;
  const candidates = history.filter(run => {
    if (Array.isArray(run.task_context)) {
      return Boolean(task.task_uid && run.task_context.some(context => context?.task_uid === task.task_uid));
    }
    return run.source_url === task.shareurl && run.save_path === task.savepath
      && (!run.account || !task.account_name || run.account === task.account_name);
  });
  return candidates.sort((left, right) => {
    const time = run => Date.parse(run.ended_at || run.updated_at || run.started_at || run.created_at || "") || 0;
    return time(right) - time(left);
  })[0] || null;
}
function runTime(value) { return value ? new Date(value).toLocaleString("zh-CN", {hour12:false}) : ""; }
function shortLink(value) {
  try {
    const url = new URL(value);
    const path = url.pathname.replace(/\/+$/, "");
    return `${url.hostname}${path ? `${path.slice(0, 18)}${path.length > 18 ? "…" : ""}` : ""}`;
  } catch { return value ? `${value.slice(0, 26)}${value.length > 26 ? "…" : ""}` : "未填写来源"; }
}

function driveForTask(task) {
  if (task?.drive === "quark" || task?.drive === "baidu") return task.drive;
  try {
    const host = new URL(task?.shareurl || "").hostname.toLowerCase();
    if (host.includes("quark")) return "quark";
    if (host.includes("baidu")) return "baidu";
  } catch {}
  return typeof task?.account_name === "string" && task.account_name.toLowerCase().includes("quark") ? "quark" : "baidu";
}

function runTaskContext(task, latest) {
  if (!Array.isArray(latest?.task_context)) return null;
  return latest.task_context.find(context =>
    (task?.task_uid && context?.task_uid === task.task_uid)
    || (context?.taskname === task?.taskname && context?.savepath === task?.savepath)) || null;
}

function inventoryRoute(task, latest) {
  const params = new URLSearchParams({
    drive: driveForTask(task),
    path: task?.savepath || "",
  });
  const account = task?.account_name || runTaskContext(task, latest)?.account_name || latest?.account || "";
  if (account) params.set("account", account);
  return `catalog/inventory?${params}`;
}

function TaskRunStatus({last, latest, onCheck}) {
  return <div className="task-run-status">
    <div className="task-status-line"><span>引擎执行</span><span className={`status ${last.engineTone}`}>{last.engineLabel}</span></div>
    <div className="task-status-line"><span>网盘核对</span><span className={`status ${last.reconcileTone}`}>{last.reconcileLabel}</span></div>
    <small className="engine-table-detail">{runTime(latest?.ended_at || latest?.started_at)}</small>
    <small className="engine-table-detail">{last.detail}</small>
    {last.needsCheck ? <Button type="button" tone="secondary" className="task-check-button" onClick={onCheck}>核对网盘目录</Button> : null}
  </div>;
}

function SourceSuggestions({name,onSelect,onClose}) {
  const [rows,setRows]=useState(null),[error,setError]=useFeedbackError(),[loading,setLoading]=useState(false),[deep,setDeep]=useState(false);
  const active=useRef(null);
  useEffect(()=>()=>active.current?.abort(),[]);
  async function search(){const abort=new AbortController();active.current?.abort();active.current=abort;setLoading(true);setError("");try{const result=await engineApi(`task_suggestions?${new URLSearchParams({q:name,d:deep?"1":"0"})}`,undefined,{signal:abort.signal});if(!Array.isArray(result.data))throw new Error(result.message || "搜索服务未返回有效结果");setRows(result.data);}catch(failure){if(!abort.signal.aborted)setError(failure.message);}finally{if(!abort.signal.aborted)setLoading(false);}}
  return <EngineModal title="手动查找转存来源" onClose={onClose} wide><Notice>按任务名称“{name}”查询已配置的搜索服务。选择结果仅回填来源，不会保存或运行转存。</Notice><div className="inline-actions"><label className="checkbox"><input type="checkbox" checked={deep} onChange={event=>setDeep(event.target.checked)}/>深入搜索</label><Button type="button" disabled={loading} onClick={search}>{loading?"正在查询…":"开始查询"}</Button></div>{error?<p className="error-inline" role="alert">{error}</p>:null}{rows?.length?<div className="engine-source-results">{rows.map((row,index)=><article className="engine-rule" key={`${row.shareurl}-${index}`}><strong>{row.taskname || row.name || row.title || "搜索结果"}</strong><small className="engine-table-detail">{row.shareurl}</small>{row.datetime?<small className="engine-table-detail">{row.datetime}</small>:null}<Button type="button" tone="secondary" onClick={()=>{onSelect(row.shareurl);onClose();}}>使用此来源</Button></article>)}</div>:rows?<Empty title="没有找到来源" description="可以修改搜索服务配置，或直接粘贴你提供的链接。"/>:null}<div className="engine-modal-footer"><Button type="button" tone="secondary" onClick={onClose}>关闭</Button></div></EngineModal>;
}

function TaskEditor({task,setTask,formalTitle,accounts,config,syncTasks,busy,onSave,onBrowse,onCancel}) {
  const [search,setSearch]=useState(false);
  const update=(key,value)=>setTask(previous=>({...previous,[key]:value}));
  return <form className="stack-form" onSubmit={onSave}>
    <div className="form-grid"><Field label="转存任务名称"><input required readOnly={Boolean(formalTitle)} value={formalTitle || task.taskname} onChange={event=>update("taskname",event.target.value)} maxLength={300}/></Field><Field label="转存使用账号"><select value={task.account_name || ""} onChange={event=>update("account_name",event.target.value)}><option value="">按分享链接自动选择</option>{accounts.filter(row=>row.enabled!==false).map(row=><option value={row.name} key={row.name}>{row.name} · {DRIVE_NAMES[row.drive_type]}</option>)}</select></Field></div>
    <Field label="转存来源分享链接"><div className="engine-input-action"><input required value={task.shareurl} onChange={event=>setTask(previous=>{const next={...previous,shareurl:event.target.value,startfid:""};delete next.shareurl_ban;return next;})} placeholder="粘贴完整分享地址及提取码"/><Button type="button" tone="secondary" disabled={!task.shareurl || busy} onClick={()=>onBrowse("source")}>浏览来源目录</Button></div></Field>
    <div className="inline-actions"><Button type="button" tone="text" disabled={busy || !(formalTitle || task.taskname).trim()} onClick={()=>setSearch(true)}>按任务名称手动查找来源</Button></div>
    <Field label="任务保存目录"><div className="engine-input-action"><input required value={task.savepath} onChange={event=>update("savepath",event.target.value)} placeholder="/影视/作品名称"/><Button type="button" tone="secondary" disabled={busy || !accounts.length} onClick={()=>onBrowse("target")}>浏览网盘目录</Button></div></Field>
    <div className="form-grid"><Field label="文件匹配表达式"><input value={task.pattern || ""} list="engine-magic-rules" onChange={event=>update("pattern",event.target.value)} placeholder="留空保存全部文件"/><datalist id="engine-magic-rules">{Object.keys(config.magic_regex || {}).map(name=><option key={name} value={name}/>)}</datalist></Field><Field label="文件名替换表达式"><input value={task.replace || ""} onChange={event=>update("replace",event.target.value)}/></Field></div>
    <div className="inline-actions"><Button type="button" tone="secondary" disabled={!task.shareurl || busy} onClick={()=>onBrowse("preview")}>预览匹配与重命名</Button><Button type="button" tone="text" disabled={!config.magic_regex?.[task.pattern]} onClick={()=>{const rule=config.magic_regex[task.pattern];setTask(previous=>({...previous,pattern:rule.pattern,replace:previous.replace || rule.replace}));}}>展开规则宏</Button><label className="checkbox"><input type="checkbox" checked={Boolean(task.ignore_extension)} onChange={event=>update("ignore_extension",event.target.checked)}/>忽略文件后缀判断重复</label></div>
    <div className="engine-weekdays"><span>计划运行星期</span>{["一","二","三","四","五","六","日"].map((label,index)=><label className="checkbox" key={label}><input type="checkbox" checked={task.runweek.includes(index+1)} onChange={event=>update("runweek",event.target.checked?[...task.runweek,index+1].sort():task.runweek.filter(day=>day!==index+1))}/>周{label}</label>)}<Button type="button" tone="text" onClick={()=>update("runweek",task.runweek.length===7?[]:[1,2,3,4,5,6,7])}>{task.runweek.length===7?"全部暂停":"全选"}</Button></div>
    <details className="engine-settings-group"><summary>高级转存选项</summary><div className="stack-form"><div className="form-grid"><Field label="排序起始数字"><input type="number" min="1" value={task.sort_index ?? 1} onChange={event=>update("sort_index",Number(event.target.value))}/></Field><Field label="任务截止日期"><input type="date" value={task.enddate || ""} onChange={event=>update("enddate",event.target.value)}/></Field><Field label="起始文件 ID" hint="仅转存此文件更新日期之后的文件"><div className="engine-input-action"><input value={task.startfid || ""} onChange={event=>update("startfid",event.target.value)}/><Button type="button" tone="secondary" disabled={!task.shareurl} onClick={()=>onBrowse("start")}>选择文件</Button></div></Field><Field label="持续更新子目录" hint="匹配目录名的正则，例如 4k|1080p；.* 递归核对所有子目录"><input value={task.update_subdir || ""} onChange={event=>update("update_subdir",event.target.value)}/></Field></div><label className="checkbox"><input type="checkbox" checked={Boolean(task.update_subdir_resave_mode)} onChange={event=>update("update_subdir_resave_mode",event.target.checked)}/>启用子目录重存模式（执行时删除原目录文件后重新转存）</label><JsonEditor label="任务插件选项 addition" value={task.addition} onChange={value=>update("addition",value)}/><fieldset className="engine-nested-fields"><legend>转存后关联本地同步</legend><label className="checkbox"><input type="checkbox" checked={Boolean(task.sync_task_config?.enable)} onChange={event=>update("sync_task_config",{...task.sync_task_config,enable:event.target.checked})}/>启用关联同步</label><div className="form-grid"><Field label="关联的本地同步任务"><select value={task.sync_task_config?.sync_task_id || ""} onChange={event=>update("sync_task_config",{...task.sync_task_config,sync_task_id:event.target.value})}><option value="">请选择</option>{syncTasks.map(row=><option key={row.task_id} value={row.task_id}>{row.taskname || row.task_id}</option>)}</select></Field><Field label="延迟触发秒数"><input type="number" min="0" value={task.sync_task_config?.delay_seconds ?? 0} onChange={event=>update("sync_task_config",{...task.sync_task_config,delay_seconds:Number(event.target.value)})}/></Field></div></fieldset></div></details>
    {task.update_subdir_resave_mode?<Notice>重存模式会删除目标子目录已有文件，请确认后再保存并运行。</Notice>:null}
    <div className="form-footer"><span>保存会更新计划配置；“运行”操作才立即执行。</span><div className="inline-actions"><Button type="button" tone="secondary" onClick={onCancel}>返回列表</Button><Button type="submit" disabled={busy}>保存转存任务</Button></div></div>
    {search?<SourceSuggestions name={formalTitle || task.taskname} onClose={()=>setSearch(false)} onSelect={shareurl=>setTask(previous=>{const next={...previous,shareurl,startfid:""};delete next.shareurl_ban;return next;})}/>:null}
  </form>;
}

export function TransferTasksPage({data,run,busy,navigate}) {
  const route=useHashRoute(),[section,setSection]=useModuleSection("transfer",SECTIONS),state=useEngineConfig(run);
  const [moreFilters, setMoreFilters] = useState(false);
  const [task,setTask]=useState(fresh),[editing,setEditing]=useState(null),[editorOpen,setEditorOpen]=useState(false),[query,setQuery]=useState(""),[accountFilter,setAccountFilter]=useState(""),[pathFilter,setPathFilter]=useState(""),[statusFilter,setStatusFilter]=useState(""),[roleFilter,setRoleFilter]=useState(""),[planFilter,setPlanFilter]=useState("");
  const [remove,setRemove]=useState(null),[browser,setBrowser]=useState(null),[importText,setImportText]=useState(""),[error,setError]=useFeedbackError(),[syncTasks,setSyncTasks]=useState([]);
  const [lines,setLines]=useState([]),[running,setRunning]=useState(false),[result,setResult]=useState(null),[runTitle,setRunTitle]=useState(""),[runModal,setRunModal]=useState(false),[runConfirm,setRunConfirm]=useState(false);
  const [runTimes,setRunTimes]=useState({startedAt:null,endedAt:null}),[engineHistory,setEngineHistory]=useState([]);
  const history = [
    ...(Array.isArray(data.transfer_runs) ? data.transfer_runs : []),
    ...(Array.isArray(data.engine?.transfer_runs) ? data.engine.transfer_runs : []),
    ...engineHistory,
  ];
  const controller=useRef(null),runLinesRef=useRef([]);
  const pendingRefresh = useRef(false);
  const deferRefresh = busy || editorOpen || remove !== null || running;
  useEffect(() => {
    function refresh() {
      pendingRefresh.current = deferRefresh;
      if (!deferRefresh) state.reload();
    }
    function storageChanged(event) {
      if (event.key === registrationTaskChange) refresh();
    }
    if (pendingRefresh.current && !deferRefresh) refresh();
    window.addEventListener(registrationTaskChange, refresh);
    window.addEventListener("storage", storageChanged);
    return () => {
      window.removeEventListener(registrationTaskChange, refresh);
      window.removeEventListener("storage", storageChanged);
    };
  }, [deferRefresh, state.reload]);
  const scopedWorkKey=route.module === "transfer" ? route.params.get("work_key") || "" : "";
  const scopedResourceId=route.module === "transfer" ? route.params.get("resource_id") || "" : "";
  const scoped=Boolean(scopedWorkKey || scopedResourceId);
  const [associationScope,setAssociationScope]=useState(null);
  useEffect(()=>{engineApi("api/sync/tasks").then(value=>setSyncTasks(value.data.sync_tasks || [])).catch(()=>{});api("engine-runs?limit=100").then(value=>setEngineHistory(value.items || [])).catch(()=>{});return()=>controller.current?.abort();},[]);
  useEffect(()=>{
    let active=true;
    if(!scoped || !state.snapshot)return;
    const scope={key:scopedWorkKey,resourceId:scopedResourceId,snapshot:state.snapshot,tasks:[],stale:0,error:""};
    if(!scopedWorkKey){setAssociationScope({...scope,error:"当前入口缺少作品标识，请从作品登记重新进入。"});return;}
    api(`work-associations?${new URLSearchParams({work_key:scopedWorkKey})}`).then(value=>{
      if(!active)return;
      if(value.work_key!==scopedWorkKey || !Array.isArray(value.tasks))throw new Error("作品关联资料不一致，请刷新后重试");
      if(scopedResourceId){
        const row=value.resources?.find(item=>String(item.id)===scopedResourceId);
        if(!row)throw new Error("这条登记已移除或不属于当前作品。");
        if(!Array.isArray(row.transfer_tasks?.tasks))throw new Error("暂时无法核对这条登记的转存任务，请刷新任务重试。");
        setAssociationScope({...scope,tasks:row.transfer_tasks.tasks,stale:row.transfer_tasks.stale_count});
      }else{
        setAssociationScope({...scope,tasks:value.tasks.filter(item=>Number.isInteger(item.index ?? item.task_index))});
      }
    }).catch(failure=>{if(active)setAssociationScope({...scope,error:failure.message || "无法读取当前作品的转存任务"});});
    return()=>{active=false;};
  },[scoped,scopedWorkKey,scopedResourceId,state.snapshot]);
  const [projection,setProjection]=useState(null);
  const currentProjection = projection?.snapshot === state.snapshot ? projection : null;
  const taskTitles = currentProjection?.titles || {};
  const sourceGroups = currentProjection?.groups || {};
  useEffect(() => {
    let active = true;
    if (state.snapshot?.config?.tasklist?.some(row => row._binding_task_key)) {
      api("transfer-task-titles").then(value => {
        if (active) setProjection({snapshot:state.snapshot, titles:value.titles || {}, groups:value.source_groups || {}});
      }).catch(() => { if (active) setProjection(null); });
    }
    return () => { active = false; };
  }, [state.snapshot]);
  const nameOf = row => row && (taskTitles[row._binding_task_key] || row.taskname);
  const config=state.config,tasks=config?.tasklist || [],accounts=config?.accounts || [];
  async function restoreSource(index) {
    const next = tasks.map((row, i) => {
      if (i !== index) return row;
      const restored = {...row};
      delete restored.shareurl_ban;
      return restored;
    });
    await state.save({tasklist:next}, "来源暂停已解除，任务将按原计划执行");
  }
  const editingInitial = useRef(null);
  function edit(row,index) {
    const initial = {...fresh(),...clone(row),runweek:row.runweek ?? [1,2,3,4,5,6,7],
      addition:clone(row.addition || {}),sync_task_config:{...fresh().sync_task_config,...row.sync_task_config}};
    editingInitial.current = initial;
    setTask(initial);setEditing(index);setError("");setEditorOpen(true);
  }
  function add() {setTask({...fresh(),addition:clone(state.snapshot?.task_plugins_config_default || {})});setEditing(null);setError("");setEditorOpen(true);}
  async function save(event) {
    event.preventDefault();setError("");const next=tasks.map(clone);
    if(editing===null)next.push(task);
    else if(next[editing] && editingInitial.current?._binding_task_key === next[editing]._binding_task_key) {
      for (const [key,value] of Object.entries(task)) {
        if (JSON.stringify(value) !== JSON.stringify(editingInitial.current[key])) next[editing][key] = value;
      }
    } else {setError("任务列表已变化，请刷新后重试");return;}
    if(await state.save({tasklist:next},"转存任务已保存")){setEditing(null);setTask(fresh());setEditorOpen(false);setSection("tasks");}
  }
  async function execute(list,title) {
    if (controller.current || !list.length) return;
    const abort = new AbortController();
    controller.current = abort;
    const revision = state.snapshot.revision;
    runLinesRef.current = [];
    setLines([]);
    setResult(null);
    setRunTitle(title);
    setRunTimes({startedAt:Date.now(), endedAt:null});
    setRunModal(true);
    setRunning(true);
    function append(line) {
      runLinesRef.current = [...runLinesRef.current, line].slice(-3000);
      setLines(runLinesRef.current);
    }
    try {
      await run(async () => {
        let runId = null;
        const selected = [];
        const skipped = [];
        const unavailable = [];
        try {
          for (const row of list) {
            if (row.shareurl_ban) {
              append(`正在核验《${nameOf(row)}》的来源…`);
              let check = {status:"changed"};
              if (row._binding_task_key) {
                try {
                  check = await api("source-links/check", {task_key:row._binding_task_key}, {signal:abort.signal});
                } catch (error) {
                  if (abort.signal.aborted) throw error;
                  check = {status:"unavailable"};
                }
              }
              if (check.status !== "available") {
                const detail = `《${nameOf(row)}》：${sourceStatusLabel(check.status)}，本次已跳过`;
                skipped.push(detail);
                append(detail);
                if (row._binding_task_key && check.status !== "changed") unavailable.push(row);
                continue;
              }
            }
            selected.push(row);
          }
          if (unavailable.length) {
            let groups = {};
            try {
              const current = await api("transfer-task-titles", undefined, {signal:abort.signal});
              groups = current.source_groups || {};
            } catch (error) {
              if (abort.signal.aborted) throw error;
              append("暂时无法核对同组来源，请刷新任务后重试。");
            }
            for (const {row, priority} of fallbackTriggers(unavailable, selected, tasks, groups)) {
              selected.push(row);
              append(`已改用《${nameOf(row)}》的${sourceRole(priority)}核对缺集。`);
            }
          }
          if (!selected.length) {
            setResult({skipped, notStarted:true});
            return;
          }
          const body = {tasklist:selected, revision};
          if (selected.some(row => row.shareurl_ban)) body.retry_paused = true;
          const reply = await engineStream("api/binding/admin/run", body, append, abort.signal);
          runId = reply.runId;
          if (!reply.completed) throw new Error("未收到完整结束确认，请核对运行记录");
          setResult({...summarizeRun(runLinesRef.current.filter(line => !skipped.includes(line)), selected, "", nameOf),
            runId, skipped});
        } catch (failure) {
          if (!abort.signal.aborted) setResult({error:failure.message, runId:failure.runId || runId, skipped});
          throw failure;
        } finally {
          if (!abort.signal.aborted) {
            setRunning(false);
            setRunTimes(previous => ({...previous, endedAt:Date.now()}));
          }
        }
      }, "");
      if (!abort.signal.aborted) {
        api("engine-runs?limit=100").then(value => setEngineHistory(value.items || [])).catch(()=>{});
        await state.reload();
      }
    } finally {
      if (controller.current === abort) controller.current = null;
    }
  }
  async function importTasks(event) {
    event.preventDefault();setError("");
    try {const parsed=JSON.parse(importText),items=Array.isArray(parsed)?parsed:Array.isArray(parsed.tasklist)?parsed.tasklist:[parsed];if(!items.length || items.some(row=>!row || typeof row!=="object" || !row.taskname || !row.shareurl || !row.savepath))throw new Error("每项任务须包含 taskname、shareurl、savepath");const next=[...tasks,...items.map(row=>({...fresh(),...row,task_uid:crypto.randomUUID()}))];if(await state.save({tasklist:next},`已导入 ${items.length} 项任务`)){setImportText("");setSection("tasks");}}catch(failure){setError(failure.message);}
  }
  if(!data.engine?.bundled)return <Panel title="转存任务"><Notice>当前连接外部转存服务。完整任务配置使用一体化部署。</Notice></Panel>;
  if(!state.snapshot)return <EngineLoading state={state}/>;
  const search=query.trim().toLowerCase(),pathSearch=pathFilter.trim(),hasFilters=Boolean(search || accountFilter || pathSearch || statusFilter || roleFilter || planFilter),today=beijingDate();
  const extraFilterCount = Number(Boolean(accountFilter)) + Number(Boolean(pathSearch)) + Number(Boolean(roleFilter)) + Number(Boolean(planFilter));
  const scope=associationScope?.key===scopedWorkKey && associationScope.resourceId===scopedResourceId && associationScope.snapshot===state.snapshot ? associationScope : null;
  const linkedKeys=new Set(scope?.tasks.map(item=>item.task_key));
  const matching=tasks.map((row,index)=>({row,index})).filter(({row})=>!scoped || linkedKeys.has(row._binding_task_key));
  const visible=matching.filter(({row})=>{const plan=planState(row,config.crontab,today),priority=sourceGroups[row._binding_task_key]?.priority;return (!search || `${nameOf(row)} ${row.shareurl}`.toLowerCase().includes(search))&&(!accountFilter || (accountFilter==="auto" ? !row.account_name : row.account_name===accountFilter.slice(8)))&&(!pathSearch || row.savepath?.includes(pathSearch))&&(!statusFilter || queueState(row,config.crontab,today)===statusFilter)&&(!roleFilter || (roleFilter==="primary" ? priority===1 : priority>1))&&(!planFilter || (planFilter==="configured" ? ["已配置计划"].includes(plan.label) : planFilter==="unconfigured" ? !["已配置计划"].includes(plan.label) : true));});
  const pausedCount = tasks.filter(row => row.runweek?.length === 0).length;
  const sourceReviewCount = tasks.filter(row => row.shareurl_ban).length;
  const skippedCount = tasks.filter(row => row.shareurl_ban || row.runweek?.length === 0 || (row.enddate && row.enddate < today)).length;
  const runnableTasks = tasks.filter(row => !row.shareurl_ban && row.runweek?.length !== 0
    && !(row.enddate && row.enddate < today));
  let scopedEmpty = null;
  if (scoped && !matching.length) {
    if (!scope || scope.error) {
      scopedEmpty = <></>;
    } else {
      const title = scopedResourceId ? "这条登记暂无有效的关联任务" : "这部作品暂无关联任务";
      const description = scope.tasks.length ? "任务清单已变化，请刷新任务重新核对。" : scope.stale
        ? "原关联任务已删除或发生变化。"
        : "当前没有已确认的转存任务。";
      scopedEmpty = <Empty icon="transfer" title={title} description={description}/>;
    }
  }
  function clearFilters(){setQuery("");setAccountFilter("");setPathFilter("");setStatusFilter("");setRoleFilter("");setPlanFilter("");}
  return <>
    <ModuleTabs module="transfer" items={SECTIONS} value={section} onChange={setSection} busy={busy}/>
    {error?<Notice><span role="alert">{error}</span></Notice>:null}{state.error?<Notice><span role="alert">{state.error}</span></Notice>:null}
    <section className="module-pane" hidden={section!=="tasks"}><Panel title="转存任务" description="管理来源、保存目录和持续转存计划。执行完成后，请核对网盘实际新增内容。" action={<div className="inline-actions"><Button tone="secondary" disabled={busy || state.loading} onClick={state.reload}>{state.loading ? "正在读取…" : "刷新任务"}</Button><Button disabled={busy || state.loading} onClick={add}><Icon name="plus" size={16}/>新增任务</Button></div>}>
      {scoped ? <Notice>{!scope ? "正在读取关联的转存任务…" : scope.error || (scopedResourceId ? `当前仅显示登记 #${scopedResourceId} 关联的转存任务。` : "当前仅显示这部作品关联的转存任务。")} <a href="#transfer/tasks">查看全部任务</a></Notice> : null}
      <div className="engine-task-filters">
        <Field label="搜索任务"><input placeholder="任务名或分享地址" value={query} onChange={event=>setQuery(event.target.value)}/></Field>
        <Field label="任务状态"><select value={statusFilter} onChange={event=>setStatusFilter(event.target.value)}><option value="">全部状态</option><option value="scheduled">已配置计划</option><option value="paused">已暂停</option><option value="expired">已过截止日期</option><option value="source_invalid">引擎已暂停来源</option><option value="unscheduled">未设置定时</option></select></Field>
        <Button type="button" tone="text" aria-expanded={moreFilters} aria-controls="transfer-extra-filters" onClick={() => setMoreFilters(open => !open)}>
          {moreFilters ? "收起筛选" : "更多筛选"}{extraFilterCount > 0 && `（${extraFilterCount}）`}
        </Button>
      </div>
      <div id="transfer-extra-filters" hidden={!moreFilters}>
        <div className="engine-task-filters">
          <Field label="保存目录筛选"><input value={pathFilter} onChange={event=>setPathFilter(event.target.value)} placeholder="输入路径关键词"/></Field>
          <Field label="账号筛选"><select value={accountFilter} onChange={event=>setAccountFilter(event.target.value)}><option value="">全部账号</option><option value="auto">按分享类型自动选择</option>{accounts.map(row=><option key={row.name} value={`account:${row.name}`}>{row.name}</option>)}</select></Field>
          <Field label="来源角色"><select value={roleFilter} onChange={event=>setRoleFilter(event.target.value)}><option value="">全部来源</option><option value="primary">主来源</option><option value="backup">备用来源</option></select></Field>
          <Field label="是否配置计划"><select value={planFilter} onChange={event=>setPlanFilter(event.target.value)}><option value="">全部任务</option><option value="configured">已配置计划</option><option value="unconfigured">未配置计划</option></select></Field>
        </div>
      </div>
      <div className="transfer-list-summary"><span>{hasFilters ? `已筛选 ${visible.length} 项 · 共 ${tasks.length} 项任务` : `共 ${tasks.length} 项任务`}</span>{hasFilters ? <Button type="button" tone="text" onClick={clearFilters}>清空筛选</Button> : null}</div>
       {visible.length?<SourceStatusProvider targets={visible.filter(({row})=>row._binding_task_key).map(({row})=>({task_key:row._binding_task_key}))} snapshot={state.snapshot} autoVerify><div className="table-scroll"><table className="engine-task-table"><thead><tr><th scope="col">任务名称</th><th scope="col">来源状态</th><th scope="col">网盘与保存目录</th><th scope="col">计划状态</th><th scope="col">最近执行与核对</th><th scope="col">更多操作</th></tr></thead><tbody>{visible.map(({row,index})=>{const status=planState(row,config.crontab,today),latest=latestRunForTask(history,row),last=runStatus(latest,row),role=sourceGroups[row._binding_task_key]?.priority;return <tr key={row.task_uid || index}><td><strong title={nameOf(row)}>{nameOf(row)}</strong><details className="task-link-detail"><summary>{shortLink(row.shareurl)}</summary><p>{row.shareurl}</p></details></td><td>{role && <strong className="task-source-role">{sourceRole(role)}</strong>}<SourceLinkStatus target={row._binding_task_key ? {task_key:row._binding_task_key} : null} disabled={busy} onRestore={row.shareurl_ban ? ()=>restoreSource(index) : undefined}/></td><td><span title={row.account_name || "按分享类型自动选择"}>{row.account_name || "按分享类型自动选择"}</span><details className="task-path-detail"><summary>{row.savepath}</summary><p>{row.savepath}</p></details></td><td><span className={`status ${status.bad ? "bad" : ""}`}>{status.label}</span><small className="engine-table-detail">{row.runweek?.length===0 ? "无运行星期" : !row.runweek || row.runweek.length===7 ? "每天" : row.runweek.map(day=>`周${["","一","二","三","四","五","六","日"][day] || day}`).join("、")}</small>{row.enddate?<small className="engine-table-detail">截止 {row.enddate}</small>:null}</td><td><TaskRunStatus last={last} latest={latest} onCheck={()=>navigate(inventoryRoute(row, latest))}/></td><td><details className="task-actions-menu"><summary>更多操作</summary><div className="task-actions-menu-popover"><Button tone="text" disabled={busy} onClick={()=>edit(row,index)}>编辑</Button><Button tone="secondary" disabled={busy} onClick={()=>execute([row],nameOf(row))}>运行</Button><Button tone="text" disabled={busy} onClick={()=>{setTask({...fresh(),...clone(row),task_uid:crypto.randomUUID(),_binding_task_key:undefined,taskname:`${nameOf(row)}（副本）`});setEditing(null);setError("");setEditorOpen(true);}}>复制</Button><Button tone="danger" disabled={busy} onClick={()=>setRemove(index)}>删除</Button></div></details></td></tr>;})}</tbody></table></div><div className="transfer-task-cards">{visible.map(({row,index})=>{const status=planState(row,config.crontab,today),latest=latestRunForTask(history,row),last=runStatus(latest,row),role=sourceGroups[row._binding_task_key]?.priority;return <article className="transfer-task-card" key={`card-${row.task_uid || index}`}><div className="transfer-task-card-head"><div><strong title={nameOf(row)}>{nameOf(row)}</strong><small>{row.account_name || "按分享类型自动选择"}{role ? ` · ${sourceRole(role)}` : ""}</small></div><span className={`status ${status.bad ? "bad" : ""}`}>{status.label}</span></div><div className="transfer-task-card-row"><span>来源状态</span><SourceLinkStatus target={row._binding_task_key ? {task_key:row._binding_task_key} : null} disabled={busy} onRestore={row.shareurl_ban ? ()=>restoreSource(index) : undefined}/></div><div className="transfer-task-card-row"><span>保存目录</span><details><summary title={row.savepath}>{row.savepath}</summary><p>{row.savepath}</p></details></div><div className="transfer-task-card-row"><span>最近执行</span><TaskRunStatus last={last} latest={latest} onCheck={()=>navigate(inventoryRoute(row, latest))}/></div><details className="transfer-task-card-link"><summary>查看完整链接</summary><p>{row.shareurl}</p></details><details className="task-actions-menu"><summary>更多操作</summary><div className="task-actions-menu-popover"><Button tone="text" disabled={busy} onClick={()=>edit(row,index)}>编辑</Button><Button tone="secondary" disabled={busy} onClick={()=>execute([row],nameOf(row))}>运行</Button><Button tone="text" disabled={busy} onClick={()=>{setTask({...fresh(),...clone(row),task_uid:crypto.randomUUID(),_binding_task_key:undefined,taskname:`${nameOf(row)}（副本）`});setEditing(null);setError("");setEditorOpen(true);}}>复制</Button><Button tone="danger" disabled={busy} onClick={()=>setRemove(index)}>删除</Button></div></details></article>;})}</div></SourceStatusProvider>:scopedEmpty || <Empty icon="transfer" title={tasks.length?"没有匹配的任务":"还没有转存任务"} description={tasks.length ? "调整关键词、目录、账号或状态筛选，或清空筛选查看全部任务。" : "新增任务，或在作品与链接中登记作品并提交持续转存。"} action={tasks.length ? <Button disabled={busy} onClick={clearFilters}>清空筛选条件</Button> : <div className="inline-actions"><Button disabled={busy} onClick={()=>navigate("resources/register")}>登记作品与链接</Button><Button tone="secondary" disabled={busy} onClick={add}>新增转存任务</Button></div>}/>}
      <div className="panel-bottom"><div className="inline-actions"><Button tone="secondary" disabled={busy} onClick={()=>setSection("schedule")}>定时规则</Button><Button tone="secondary" disabled={busy || !tasks.length} onClick={()=>setRunConfirm(true)}>运行全部任务</Button><Button tone="secondary" disabled={busy} onClick={()=>run(()=>engineApi("api/scheduler/stop",{}),"已请求停止当前定时执行，后续计划仍按 Cron 规则运行")}>停止当前定时执行</Button></div><small className="transfer-stop-hint">停止当前正在执行的调度，不删除计划配置。</small></div>
    </Panel>
    </section>
    <section className="module-pane" hidden={section!=="import"}><Panel title="导入转存任务" description="支持单个任务、任务数组或含 tasklist 的 JSON 对象；追加保留现有任务"><form className="stack-form" onSubmit={importTasks}><Field label="任务 JSON"><textarea required rows={12} className="engine-json" value={importText} onChange={event=>setImportText(event.target.value)} placeholder={'[{"taskname":"示例","shareurl":"分享链接","savepath":"/影视/示例"}]'}/></Field><Button type="submit" disabled={busy}>检查并追加导入</Button></form><div className="panel-bottom"><span>导出不包含已保存的凭据；导入后须重新填写任务凭据。</span><Button tone="secondary" onClick={async()=>{try{await navigator.clipboard.writeText(JSON.stringify(tasks.map(({_binding_ref,_binding_task_key,...row})=>row),(_,value)=>value==="__BINDING_KEEP_SECRET__"?"":value,2));notify("任务配置已复制");}catch{setError("剪贴板不可用");}}}>复制全部任务 JSON</Button></div></Panel></section>
    {section==="schedule" ? <EngineAutomationSettings section={section} run={run} busy={busy} /> : null}
    {remove!==null?<EngineModal title="删除转存任务" onClose={()=>setRemove(null)}><p>从计划中删除“{nameOf(tasks[remove])}”？已保存的网盘文件会保留。</p><div className="align-right inline-actions"><Button tone="secondary" onClick={()=>setRemove(null)}>取消</Button><Button tone="danger" disabled={busy} onClick={async()=>{if(await state.save({tasklist:tasks.filter((_,index)=>index!==remove)},"转存任务已删除"))setRemove(null);}}>确认删除任务</Button></div></EngineModal>:null}
    {runConfirm?<EngineModal title="确认运行可执行任务" onClose={()=>setRunConfirm(false)}><p>将只运行当前未暂停、未过期且来源已核验的任务。引擎结束后，仍需到网盘核对实际新增内容。</p><dl className="transfer-run-confirm-facts"><div><dt>即将运行</dt><dd>{runnableTasks.length} 项任务</dd></div><div><dt>已暂停</dt><dd>{pausedCount} 项</dd></div><div><dt>来源需要重新核验</dt><dd>{sourceReviewCount} 项</dd></div><div><dt>本次排除</dt><dd>{skippedCount} 项</dd></div></dl><Notice>运行结果不会自动等同于网盘新增。结果待核对时，请使用“核对网盘目录”进入对应目录确认。</Notice><div className="engine-modal-footer"><Button type="button" tone="secondary" onClick={()=>setRunConfirm(false)}>取消</Button><Button type="button" disabled={busy || !runnableTasks.length} onClick={()=>{setRunConfirm(false);execute(runnableTasks,"全部可执行任务");}}>确认运行</Button></div></EngineModal>:null}
    {editorOpen?<EngineModal title={editing===null?"新增转存任务":"编辑转存任务"} onClose={()=>setEditorOpen(false)} wide><TaskEditor task={task} setTask={setTask} formalTitle={editing === null ? "" : taskTitles[task._binding_task_key]} accounts={accounts} config={config} syncTasks={syncTasks} busy={busy} onSave={save} onBrowse={setBrowser} onCancel={()=>setEditorOpen(false)}/></EngineModal>:null}
    {runModal?<EngineModal title={`运行结果 · ${runTitle || "转存任务"}`} onClose={()=>{if(!running)setRunModal(false);}}><RunLog lines={lines} running={running} result={result} startedAt={runTimes.startedAt} endedAt={runTimes.endedAt} maxLines={3000}/>{result?.skipped?.length > 0 && <div className="transfer-run-summary"><strong>本次跳过 {result.skipped.length} 项任务</strong><ul>{result.skipped.map((detail,index)=><li key={index}>{detail}</li>)}</ul></div>}{!running && result?.updated ? <div className="transfer-run-summary"><strong>输出已接收，结果待核对</strong><ul>{result.updated.map((item,index)=><li key={index}>{item}</li>)}</ul><p>输出流完整只说明引擎已结束响应，不代表网盘一定新增文件。请核对自有网盘实际目录后再发送通知。</p></div> : null}{!running && result?.error ? <div className="transfer-run-summary transfer-run-summary-error"><strong>运行失败或结果待核对</strong><p>{result.error}</p><p>请查看上方运行输出，并核对网盘中的实际状态；不会自动重试。</p></div> : null}<div className="engine-modal-footer"><Button type="button" tone="secondary" onClick={()=>setRunModal(false)} disabled={running}>关闭</Button></div></EngineModal>:null}
    {browser?<EngineFileBrowser mode={browser} task={task} accounts={accounts} magic={config.magic_regex || {}} onClose={()=>setBrowser(null)} onSelect={value=>{if(browser==="start")setTask(previous=>({...previous,startfid:value.fid}));else if(browser==="source")setTask(previous=>({...previous,shareurl:value.shareurl,startfid:"",account_name:value.account_name}));else if(browser==="target")setTask(previous=>({...previous,savepath:value.path,account_name:value.account_name}));}}/>:null}
  </>;
}
