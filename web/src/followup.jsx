import React, { useEffect, useState } from "react";
import { api } from "./api";
import { Button, Empty, useHashRoute } from "./ui";
import { buildHashRoute } from "./routes";

const kinds = {registered: "登记追更", baseline: "首次目录核对", update: "内容更新", source_replaced: "已接续新来源", completed: "完结归档", configured: "更新完结信息"};
const driveName = value => value === "baidu" ? "百度" : value === "quark" ? "夸克" : value || "网盘";
function time(value) {
  if (!value) return "尚未核对";
  return new Intl.DateTimeFormat("zh-CN", {timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false}).format(new Date(value));
}
const numbers = values => values?.length ? values.join("、") : "无";
function TitleHistory({ snapshot, current, error, label = "记录时片名" }) {
  if (error) return <small className="error-inline" role="alert">正式片名暂时无法核对：{error}</small>;
  if (!current || !snapshot || current === snapshot) return null;
  return <small className="muted">当前正式片名：{current} · {label}：{snapshot}</small>;
}

function UpdateRecords({ events }) {
  if (!events.length) return <Empty title="还没有更新记录" description="旧版任务产生的记录会显示在这里。" icon="history" />;
  return <div className="followup-events">{events.map(event => <article key={event.id}>
    <div><span className="status">{kinds[event.kind] || event.kind}</span><time dateTime={event.created_at}>{time(event.created_at)}</time></div>
    <h3>{event.current_title || event.title} <small>{driveName(event.detail.drive)} · {event.detail.account}</small></h3>
    <TitleHistory snapshot={event.title} current={event.current_title} error={event.title_error} />
    {event.kind === "update" ? <><p>新增文件 {event.detail.file_count} 个 · 新增正片集数：{numbers(event.detail.episodes)}</p>
      <details><summary>查看新增内容</summary><ul>{event.detail.files?.map((name, index) => <li key={index}>{name}</li>)}</ul>
        {event.detail.file_count > 500 ? <p>仅展示前 500 个文件名。</p> : null}</details></>
      : <p>{event.detail.message || (event.kind === "completed" ? "已核实全季文件齐全，已移除追更任务。" : "已保存核对结果")}</p>}
  </article>)}</div>;
}

function ArchivedWorks({ rows }) {
  if (!rows.length) return <Empty title="还没有完结归档" description="这里保留旧版任务的完结归档。" icon="check" />;
  return <div className="followup-list">{rows.map(row => <article className="followup-card" key={row.id}>
    <div className="followup-card-head"><div><h3>{row.title}</h3><TitleHistory snapshot={row.snapshot_title} current={row.title} error={row.title_error} /></div><span className="status good">已完结 · {row.total_episodes} 集</span></div>
    <p>{[driveName(row.drive), row.account, row.year, row.season && "第 " + row.season + " 季"].filter(Boolean).join(" · ")}</p>
    <p className="followup-path">{row.path}</p><p>{row.message}</p><small>最后核对：{time(row.last_checked)}</small>
    {row.work_key ? <a className="button text" href={buildHashRoute("resources", "detail", {work_key: row.work_key})}>作品详情 →</a> : null}
  </article>)}</div>;
}

export function FollowupHistory() {
  const route = useHashRoute();
  const work = route.params.get("work_key") || "";
  const registration = route.params.get("resource_id") || "";
  const view = route.params.get("view") === "completed" ? "completed" : "events";
  const [attempt, setAttempt] = useState(0);
  const [response, setResponse] = useState(null);
  useEffect(() => {
    const controller = new AbortController();
    const path = "followups" + (work ? "?" + new URLSearchParams({work_key: work}) : "");
    api(path, undefined, {signal: controller.signal}).then(state => {
      if (!controller.signal.aborted) setResponse({work, state});
    }).catch(error => {
      if (!controller.signal.aborted) setResponse({work, error: error.message});
    });
    return () => controller.abort();
  }, [work, attempt]);
  const result = response?.work === work ? response : null;
  if (result?.error) return <p role="alert">{result.error} <Button tone="text" onClick={() => setAttempt(value => value + 1)}>重试</Button></p>;
  if (!result) return <p role="status">正在读取历史记录…</p>;
  const {active = [], completed = [], events = []} = result.state;
  const belongs = row => (!work || row.work_key === work) && (!registration || String(row.resource_id) === registration);
  const ids = new Set([...active, ...completed].filter(belongs).map(row => row.id));
  const scopedEvents = registration ? events.filter(event => String(event.resource_id) === registration || ids.has(event.followup_id)) : events;
  const link = view => buildHashRoute("history", "followup", {view, work_key: work, resource_id: registration});
  return <>
    <nav className="inline-actions" aria-label="历史追更记录"><a className={`button ${view === "events" ? "primary" : "secondary"}`} href={link("events")}>更新记录</a>
      <a className={`button ${view === "completed" ? "primary" : "secondary"}`} href={link("completed")}>完结归档</a></nav>
    {view === "completed" ? <ArchivedWorks rows={completed.filter(belongs)} /> : <UpdateRecords events={scopedEvents} />}
  </>;
}
