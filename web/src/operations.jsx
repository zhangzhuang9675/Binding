import React, { useEffect, useState } from "react";
import { api } from "./api";
import { Button, Notice, Panel } from "./ui";

const LABELS = {running: "正在运行", idle: "等待检查", error: "检查失败", stale: "心跳超时", stopped: "已停止", unknown: "状态未知", online: "在线", offline: "离线", unconfigured: "尚未连接", paused: "已暂停"};
const STAGES = {idle: "等待下一轮", checking: "核对中", processing: "处理中", starting: "启动中", stopped: "已停止", failed: "检查失败", scan:"扫描待核对作品", check:"核对网盘内容", verify:"验证自有分享", poll:"检查待通知更新", unknown:"阶段尚未确认"};
const ERRORS = {engine_unreachable:"无法连接转存引擎",engine_rejected:"转存服务拒绝了请求",engine_unknown:"引擎状态尚未确认",worker_database:"本地数据库读取失败",engine_result_unknown:"引擎执行结果需要核对",worker_timeout:"后台检查超时",worker_connection:"后台连接失败",worker_input:"检查数据需要核对",worker_exception:"后台检查发生异常",worker_unregistered:"检查器尚未启动",worker_unknown:"检查器状态尚未确认"};
const driveName = drive => ({baidu:"百度", quark:"夸克", "115":"115网盘", xunlei:"迅雷", aliyun:"阿里", uc:"UC", "123pan":"123网盘", cloud189:"天翼"})[drive] || drive;
const date = value => value ? new Date(value).toLocaleString("zh-CN", {hour12: false}) : "暂无记录";
export function useOperations(refreshKey = 0) {
  const [state, setState] = useState({data: null, error: "", loading: true});
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let active = true, pending = false;
    async function load() {
      if (pending) return;
      pending = true;
      setState(value => ({...value, loading: true}));
      try { const data = await api("operations"); if (active) setState({data, error: "", loading: false}); }
      catch (error) { if (active) setState(value => ({...value, error: error.message, loading: false})); }
      finally { pending = false; }
    }
    load();
    const timer = window.setInterval(() => {if (!document.hidden) load();}, 30000);
    return () => {active = false; window.clearInterval(timer);};
  }, [version, refreshKey]);
  return {...state, reload: () => setVersion(value => value + 1)};
}

export function ScheduleStatus({state}) {
  const scheduler = state.data?.scheduler;
  return <div className="runtime-schedule" role="status">
    <strong>调度器：{scheduler?.status === "stale" ? "计划时间已过，等待调度恢复" : LABELS[scheduler?.status] || "状态未知"}</strong>
    <span>{scheduler?.running === true ? "当前正在执行" : scheduler?.running === false ? "当前没有执行中的任务" : "执行状态尚未核实"}</span>
    <span>{scheduler?.status === "stale" ? "逾期计划" : "下次计划"}：{scheduler?.next_run_at ? date(scheduler.next_run_at) : "尚无已确认的执行时间"}</span>
    {state.error ? <span className="error-inline">运行状态读取失败，请刷新重试。</span> : null}
  </div>;
}

export function OperationsPanel() {
  const state = useOperations();
  const components = state.data?.components || {};
  const names = {web: "管理服务", engine: "转存引擎", followup: "追更核对", notifications: "更新通知", sender: "消息执行端"};
  const healthy = status => ["online", "running", "idle"].includes(status);
  const issues = Object.entries(names).flatMap(([key, name]) => {
    const row = components[key];
    if (!row || (healthy(row.status) && !row.error_code)) return [];
    const message = row.error_code ? ERRORS[row.error_code] || "运行状态需要核对" : LABELS[row.status] || "状态待核对";
    return [{name, message, error: Boolean(row.error_code) || ["error", "stale", "offline", "stopped"].includes(row.status)}];
  });
  const schedulerStatus = state.data?.scheduler?.status;
  if (schedulerStatus && !healthy(schedulerStatus)) {
    issues.push({name: "调度器", message: schedulerStatus === "stale" ? "计划时间已过，等待调度恢复" : LABELS[schedulerStatus] || "状态待核对", error: ["error", "stale", "offline", "stopped"].includes(schedulerStatus)});
  }
  const serviceSummary = state.data && Object.keys(names).every(key => components[key]) && healthy(schedulerStatus)
    ? "各服务运行正常"
    : "服务状态待核对";
  return <Panel title="服务运行状态" action={<Button tone="text" disabled={state.loading} onClick={state.reload}>{state.loading ? "读取中…" : "刷新运行状态"}</Button>}>
    {state.error && <Notice><span className="error-inline" role="alert">{state.error}{state.data && " · 当前显示上次读取结果"}</span></Notice>}
    {issues.length > 0
      ? <div>{issues.map(({name, message, error}) => <p key={name} className={error ? "error-inline" : "muted"}>{name}：{message}</p>)}</div>
      : !state.error && <p className="muted">{!state.data && state.loading ? "正在读取服务状态…" : serviceSummary}</p>}
    <details className="runtime-details"><summary>查看运行详情</summary>
    <div className="runtime-components">{Object.entries(names).map(([key, name]) => {const row = components[key]; return <div className="runtime-component" key={key}><div><strong>{name}</strong><span className={`status ${["online", "running", "idle"].includes(row?.status) ? "good" : ["error", "stale", "offline"].includes(row?.status) ? "bad" : ""}`}>{LABELS[row?.status] || "待读取"}</span></div>{row?.stage ? <small>{STAGES[row.stage] || "处理中"}</small> : null}{row?.last_heartbeat_at || row?.last_seen_at ? <small>最近心跳：{date(row.last_heartbeat_at || row.last_seen_at)}</small> : null}{row?.last_completed_at ? <small>上次完成：{date(row.last_completed_at)}</small> : null}{row?.next_check_at ? <small>下次检查：{date(row.next_check_at)}</small> : null}{row?.error_code ? <small className="error-inline" title={row.error_code}>{ERRORS[row.error_code] || "运行状态需要核对"}</small> : null}</div>;})}</div>
    <ScheduleStatus state={state}/>
    {state.data?.week_plan?.length ? <details className="runtime-details"><summary>每周转存安排 · {state.data.week_plan.length} 项</summary><p className="muted">运行星期属于计划；下方保存进度来自自己的目录核对记录。</p><div className="runtime-week-plan">{state.data.week_plan.map((row, index) => <article key={row.task_ref || index}><strong>{row.title || "未命名任务"}</strong><span>{row.runweek?.length ? row.runweek.map(day => `周${["", "一", "二", "三", "四", "五", "六", "日"][day] || day}`).join("、") : "已暂停"}</span><small>按全局定时规则执行：{row.schedule || "未设置"}</small></article>)}</div></details> : null}
    {state.data?.verified_progress?.length ? <details className="runtime-details"><summary>最近核实的网盘进度 · {state.data.verified_progress.length} 项</summary><div className="runtime-week-plan">{state.data.verified_progress.map((row, index) => <article key={`${row.work_key}-${row.drive}-${index}`}><strong>{row.title || "已关联作品"} · {({baidu:"百度", quark:"夸克"})[row.drive] || row.drive}</strong><span>{row.episodes?.length ? `已核实 ${row.episodes.length} 集` : "完整扫描未识别到正片集数"}</span><small>核对时间：{date(row.verified_at)}</small><a href={`#resources/detail?work_key=${encodeURIComponent(row.work_key)}`}>查看作品详情 →</a></article>)}</div></details> : null}
    <details className="runtime-details"><summary>网盘支持范围</summary><div className="runtime-capabilities">{(state.data?.capabilities?.drives || []).map(row => <div key={row.drive}><strong>{driveName(row.drive)}</strong><span>引擎转存：{row.engine_transfer ? "支持" : "未确认支持"}</span><span>登记 / 自有分享 / 追更 / 通知：{[row.binding_registration, row.binding_owned_share, row.binding_followup, row.binding_notifications].map(value => value ? "支持" : "未确认支持").join(" / ")}</span></div>)}</div><p className="muted">搜索中识别到某种网盘链接，只表示发现了线索；接入能力以这里的范围为准。</p></details>
    </details>
  </Panel>;
}
