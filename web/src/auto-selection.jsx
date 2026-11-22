import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { notify } from "./feedback";
import { Button, Empty, Field, Panel } from "./ui";
import { mergeSelectionSnapshot, selectionConfigPayload, selectionPrefillRequest, selectionSettingsDraft, selectionStatus } from "./auto-selection-model";
import "./auto-selection.css";

const driveName = value => ({baidu: "百度", quark: "夸克"}[value] || value);
const mediaName = value => ({movie: "电影", tv: "电视剧"}[value] || "作品");
function timeLabel(value) {
  if (!value) return "尚无记录";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString("zh-CN", {timeZone: "Asia/Shanghai", hour12: false});
}
function candidateName(candidate, sources) {
  const source = sources.find(row => String(row.id) === String(candidate.source_id));
  const drives = (candidate.drives || []).map(driveName).join(" + ");
  return `${source?.name || "已保存来源"}${drives ? ` · ${drives}` : ""}`;
}

function SelectionCard({item, sources, busy, onPrefill, onStatus}) {
  const candidates = (item.candidates || []).filter(row => (item.candidate_ids || []).some(id => String(id) === String(row.id)));
  const signature = candidates.map(row => row.id).join(",");
  const [candidateId, setCandidateId] = useState(candidates.length === 1 ? String(candidates[0].id) : "");
  useEffect(() => {
    setCandidateId(previous => candidates.some(row => String(row.id) === previous) ? previous : candidates.length === 1 ? String(candidates[0].id) : "");
  }, [signature]);
  const status = selectionStatus(item.status);
  const selected = candidates.find(row => String(row.id) === candidateId);
  return <article className="auto-selection-card">
    <div className="auto-selection-card-main">
      {item.poster_url ? <img className="auto-selection-poster" src={item.poster_url} alt="" loading="lazy" referrerPolicy="no-referrer" /> : <div className="auto-selection-poster auto-selection-no-poster" aria-hidden="true">暂无海报</div>}
      <div className="auto-selection-card-copy">
        <div className="auto-selection-card-heading"><h3>{item.title || "未命名作品"}</h3><span className={`status ${status.problem ? "auto-selection-problem" : item.status === "pending" ? "good" : ""}`}>{status.label}</span></div>
        <p className="auto-selection-meta">{mediaName(item.media_type)} · {item.day || "未记录日期"}{item.rank ? ` · 热门序号 ${item.rank}` : ""}</p>
        <div className="auto-selection-tags">{(item.drives || []).map(drive => <span key={drive}>{driveName(drive)}</span>)}</div>
        {item.reason ? <p className={status.problem ? "auto-selection-problem" : "auto-selection-reason"}>{item.reason}</p> : null}
        {item.status === "pending" ? candidates.length ? <>
          <Field label={`《${item.title}》的资源候选`} hint={candidates.length > 1 ? "请选择一条来源证据；不同候选不会自动合并" : "已保存的来源证据，回填后仍需核对与保存"}>
            <select value={candidateId} disabled={busy} onChange={event => setCandidateId(event.target.value)}>
              {candidates.length > 1 ? <option value="">请选择资源候选</option> : null}
              {candidates.map((candidate, index) => <option value={candidate.id} key={candidate.id}>{index + 1}. {candidateName(candidate, sources)}</option>)}
            </select>
          </Field>
          {selected?.source_url ? <a className="auto-selection-source" href={selected.source_url} target="_blank" rel="noreferrer">查看选中候选的来源 →</a> : null}
        </> : <p className="auto-selection-problem">未保留可用候选，请刷新或查看运行记录。</p> : null}
        <div className="auto-selection-card-actions">
          {item.status === "pending" ? <Button type="button" disabled={busy || !selected} onClick={() => onPrefill(item, candidateId)}>回填登记</Button> : null}
          {["pending", "ignored"].includes(item.status) ? <Button type="button" tone="text" disabled={busy} onClick={() => onStatus(item, item.status === "ignored" ? "pending" : "ignored")}>{item.status === "ignored" ? "恢复待核对" : "忽略作品"}</Button> : null}
        </div>
        {item.status === "pending" ? <small className="muted">回填登记只生成草稿，不执行转存。</small> : null}
        <details className="auto-selection-evidence"><summary>查看选片依据</summary>
          {item.provider_url ? <p><a href={item.provider_url} target="_blank" rel="noreferrer">查看热门作品信息 →</a></p> : null}
          {candidates.length ? <ul>{candidates.map((candidate, index) => <li key={candidate.id}><span>{index + 1}. {candidateName(candidate, sources)}</span>{candidate.source_url ? <a href={candidate.source_url} target="_blank" rel="noreferrer">查看来源</a> : null}</li>)}</ul> : <p className="muted">尚无资源候选证据。</p>}
          <small className="muted">最近更新：{timeLabel(item.updated_at || item.selected_at)}</small>
        </details>
      </div>
    </div>
  </article>;
}

export function AutoSelectionPanel({sources = [], onCandidate}) {
  const [view, setView] = useState(() => ({data: null, draft: selectionSettingsDraft(), dirty: false}));
  const [loading, setLoading] = useState(true);
  const [action, setAction] = useState("");
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("pending");
  const mounted = useRef(false);
  const requestId = useRef(0);
  const actionLock = useRef(false);
  const readPending = useRef(false);

  const reload = useCallback(async (feedback = false) => {
    const request = ++requestId.current;
    readPending.current = true;
    try {
      const result = await api("auto-selection");
      if (!mounted.current || request !== requestId.current) return null;
      setView(previous => mergeSelectionSnapshot(previous, result));
      setError("");
      return result;
    } catch (failure) {
      if (mounted.current && request === requestId.current) {
        setError(failure.message);
        if (feedback) notify(failure.message, "error");
      }
      return null;
    } finally {
      if (request === requestId.current) {
        readPending.current = false;
        if (mounted.current) setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    reload(true);
    const timer = window.setInterval(() => { if (!document.hidden && !actionLock.current && !readPending.current) reload(); }, 10000);
    return () => { mounted.current = false; requestId.current++; window.clearInterval(timer); };
  }, [reload]);

  async function perform(name, operation) {
    if (actionLock.current) return;
    actionLock.current = true;
    setAction(name); setError("");
    try { await operation(); }
    catch (failure) { if (mounted.current) { setError(failure.message); notify(failure.message, "error"); } }
    finally { actionLock.current = false; if (mounted.current) setAction(""); }
  }
  function update(key, value) {
    setView(previous => ({...previous, dirty: true, draft: {...previous.draft, [key]: value}}));
  }
  function toggleKind(kind) {
    update("kinds", view.draft.kinds.includes(kind) ? view.draft.kinds.filter(value => value !== kind) : [...view.draft.kinds, kind]);
  }
  async function save(event) {
    event.preventDefault();
    await perform("save", async () => {
      const payload = selectionConfigPayload(view.draft);
      await api("auto-selection/configure", payload);
      if (!mounted.current) return;
      setView(previous => ({...previous, draft: payload, dirty: false}));
      notify("自动选片配置已保存");
      await reload();
    });
  }
  function start() {
    perform("run", async () => {
      const result = await api("auto-selection/run", {});
      if (!mounted.current) return;
      const outcome = selectionStatus(result.status);
      if (outcome.problem) throw new Error(result.reason || "选片请求未能启动，请查看当前问题和运行记录");
      setView(previous => previous.data ? {...previous, data: {...previous.data, status: {...previous.data.status, running: true}}} : previous);
      notify("已提交选片请求，请查看运行状态和待核对作品");
      await reload();
    });
  }
  function retryFailed() {
    perform("retry", async () => {
      const result = await api("auto-selection/retry", {});
      if (!mounted.current) return;
      setView(previous => previous.data ? {...previous, data: {...previous.data, status: {...previous.data.status, running: true}}} : previous);
      notify("已提交失败条目重试，请查看运行状态");
      if (result) await reload();
    });
  }
  function changeStatus(item, status) {
    perform(`status:${item.id}`, async () => {
      await api("auto-selection/status", {id: item.id, status});
      if (!mounted.current) return;
      notify(status === "ignored" ? "作品已忽略，仍可在“已忽略”中恢复" : "已恢复为待核对作品");
      await reload();
    });
  }
  function prefill(item, candidateId) {
    perform(`prefill:${item.id}`, async () => {
      const operation = selectionPrefillRequest(item, candidateId);
      const result = await api(operation.path, operation.body);
      if (!mounted.current) return;
      onCandidate(result);
      notify("已回填登记草稿，请核对作品和来源后保存");
    });
  }

  const data = view.data;
  const {draft} = view;
  const busy = Boolean(action);
  const running = Boolean(data?.status.running);
  const lastRun = data?.status.last_run;
  const lastStatus = lastRun ? selectionStatus(lastRun.status) : null;
  const items = data?.items || [];
  const visible = items.filter(item => filter === "all" || (filter === "other" ? !["pending", "ignored"].includes(item.status) : item.status === filter));
  const pendingCount = items.filter(item => item.status === "pending").length;
  const errorCount = items.filter(item => item.status === "error").length;

  return <div className="auto-selection-page" aria-busy={loading || busy}>
    {error ? <p className="auto-selection-problem auto-selection-error" role="alert">{error}</p> : null}
    <Panel title="自动选片设置" description="不限地区 · 使用已有资源来源 · 时间均为北京时间（Asia/Shanghai）">
      <form className="auto-selection-config" onSubmit={save}>
        <fieldset disabled={busy || !data}>
          <label className="auto-selection-switch"><input type="checkbox" checked={draft.enabled} onChange={event => update("enabled", event.target.checked)} /><span><strong>启用每日自动选片</strong><small>启用后在下一个计划时间运行；关闭后暂停定时与立即选片。</small></span></label>
          <div className="auto-selection-config-grid">
            <Field label="每日选片数量" hint="当天已入选作品计入额度；重复运行不会重复入选"><input type="number" min="1" max="10" step="1" value={draft.daily_limit} onChange={event => update("daily_limit", event.target.value)} /></Field>
            <Field label="每日运行时间" hint="北京时间"><input type="time" value={draft.run_time} onChange={event => update("run_time", event.target.value)} /></Field>
          </div>
          <div className="auto-selection-kinds" role="group" aria-label="选片类型"><strong>选片类型</strong><label><input type="checkbox" checked={draft.kinds.includes("movie")} onChange={() => toggleKind("movie")} />电影</label><label><input type="checkbox" checked={draft.kinds.includes("tv")} onChange={() => toggleKind("tv")} />电视剧</label></div>
          <div className="auto-selection-actions"><Button type="submit" disabled={!view.dirty}>{action === "save" ? "保存中…" : "保存选片设置"}</Button><span className="muted" role="status">{view.dirty ? "有未保存的修改，刷新状态不会覆盖" : data ? "配置已同步" : "正在读取配置…"}</span></div>
        </fieldset>
      </form>
    </Panel>
    <Panel title="选片运行状态" action={<div className="auto-selection-actions"><Button type="button" tone="secondary" disabled={busy || loading} onClick={() => perform("refresh", () => reload(true))}>{action === "refresh" ? "刷新中…" : "刷新状态"}</Button>{errorCount ? <Button type="button" tone="secondary" disabled={busy || running || !data?.settings.enabled} onClick={retryFailed}>{action === "retry" ? "提交中…" : `重试失败条目（${errorCount}）`}</Button> : null}<Button type="button" disabled={busy || running || !data?.settings.enabled} onClick={start}>{action === "run" ? "提交中…" : running ? "选片运行中…" : data && !data.settings.enabled ? "请先启用选片" : "立即选片"}</Button></div>}>
      <dl className="auto-selection-facts">
        <div><dt>当前状态</dt><dd>{running ? "正在选片并查找候选" : data?.settings.enabled ? "等待下次计划" : data ? "定时选片已关闭" : "正在读取…"}</dd></div>
        <div><dt>下次运行</dt><dd>{data?.status.next_run_at ? timeLabel(data.status.next_run_at) : "暂无计划"}</dd></div>
        <div><dt>最近运行</dt><dd className={lastStatus?.problem ? "auto-selection-problem" : ""}>{lastStatus ? `${lastStatus.label} · ${timeLabel(lastRun.ended_at || lastRun.started_at || lastRun.created_at)}` : "尚未运行"}</dd></div>
        <div><dt>待核对作品</dt><dd>{pendingCount} 部</dd></div>
      </dl>
      {lastRun?.reason ? <p className={lastStatus?.problem ? "auto-selection-problem" : "muted"}>{lastRun.reason}</p> : null}
      {errorCount ? <p className="auto-selection-problem" role="status">当前有 {errorCount} 条资源搜索失败记录，可以重试失败条目。重试会重新搜索来源，不会执行转存。</p> : null}
      {data?.status.issues.length ? <div className="auto-selection-issues" role="status"><strong>当前问题</strong><ul>{data.status.issues.map((issue, index) => <li key={index}>{issue}</li>)}</ul><a href="#settings/sources">检查已有来源配置 →</a></div> : null}
      <p className="muted">运行时会自动更新状态。目录索引不完整、来源不可用或没有合适候选时，会保留原因供核对。</p>
    </Panel>
    <Panel title="选片结果" description="保留最近 100 条选片记录；回填使用所选候选的已保存证据" action={<Field label="选片结果筛选"><select value={filter} disabled={busy} onChange={event => setFilter(event.target.value)}><option value="pending">待核对（{pendingCount}）</option><option value="ignored">已忽略</option><option value="other">未入选原因</option><option value="all">全部记录</option></select></Field>}>
      {visible.length ? <div className="auto-selection-list">{visible.map(item => <SelectionCard key={item.id} item={item} sources={sources} busy={busy || loading} onPrefill={prefill} onStatus={changeStatus} />)}</div> : <Empty title={loading ? "正在读取选片记录" : "暂无符合筛选的选片记录"} description={loading ? "请稍候。" : "可以点击“立即选片”，或切换筛选查看未入选原因和已忽略作品。"} />}
    </Panel>
    <Panel title="运行记录" description="最近 20 次运行；展开查看各次运行的问题与时间">
      {data?.runs.length ? <div className="auto-selection-runs">{data.runs.map(run => {
        const status = selectionStatus(run.status);
        return <details key={run.id} className="auto-selection-run"><summary><span className={status.problem ? "auto-selection-problem" : ""}>{status.label}</span><span>{run.trigger === "manual" ? "手动选片" : "定时选片"} · {timeLabel(run.created_at || run.started_at)}</span></summary><div><p className={status.problem ? "auto-selection-problem" : ""}>{run.reason || "未记录补充说明"}</p>{Array.isArray(run.issues) && run.issues.length ? <ul className="auto-selection-problem">{run.issues.map((issue, index) => <li key={index}>{issue}</li>)}</ul> : null}<p className="muted">开始：{timeLabel(run.started_at)}<br />结束：{timeLabel(run.ended_at)}</p></div></details>;
      })}</div> : <p className="muted">还没有运行记录。保存设置本身不会立即发起搜索。</p>}
    </Panel>
    <details className="resource-page-help resource-page-help-selection">
      <summary><span className="resource-info-mark" aria-hidden="true">!</span><span>自动选片说明</span></summary>
      <div className="resource-page-help-body"><p>根据近期热门自动保存选片结果和资源候选，仓库已有作品会跳过；优先百度与夸克双盘，只有一个盘可用也会保留。核对后再登记转存。</p></div>
    </details>
  </div>;
}
