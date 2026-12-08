import { notify, useErrorFeedback, useFeedbackError } from "./feedback";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button, Field, Notice } from "./ui";
import { readEngineConfig, saveEngineConfig } from "./engine-api";
import "./transfer-usability.css";

export const KEEP_SECRET = "__BINDING_KEEP_SECRET__";
export const DRIVE_NAMES = {quark:"夸克网盘", "115":"115 网盘", baidu:"百度网盘", xunlei:"迅雷网盘", aliyun:"阿里云盘", uc:"UC 网盘", "123pan":"123 网盘", cloud189:"天翼云盘"};
export const clone = value => JSON.parse(JSON.stringify(value));

export function useEngineConfig(run) {
  const [snapshot, setSnapshot] = useState(null);
  const [error, setError] = useFeedbackError();
  const [loading, setLoading] = useState(true);
  const request = useRef(0);
  const reload = useCallback(async () => {
    const id = ++request.current; setLoading(true);
    try {
      const value = await readEngineConfig();
      if (id === request.current) {setSnapshot(value); setError("");}
      return value;
    } catch (failure) {if (id === request.current) setError(failure.message); return null;}
    finally {if (id === request.current) setLoading(false);}
  }, []);
  useEffect(() => {reload(); return () => {request.current++;};}, [reload]);
  async function save(patch, message="配置已保存") {
    if (!snapshot) return null;
    const result = await run(() => saveEngineConfig(patch, snapshot.revision), message);
    if (result) {setSnapshot(result); setError("");}
    return result;
  }
  return {snapshot, config:snapshot?.config, loading, error, reload, save};
}

export function EngineLoading({state}) {
  return state.error ? <Notice><span role="alert">{state.error} <Button tone="text" onClick={state.reload}>重新读取</Button></span></Notice> : <Notice>正在读取配置…</Notice>;
}

export function JsonEditor({value, onChange, label="高级 JSON 配置", rows=7}) {
  const serialized = JSON.stringify(value ?? {}, null, 2);
  const [text, setText] = useState(serialized);
  const [error, setError] = useFeedbackError();
  const input = useRef(null);
  useEffect(() => {setText(serialized); setError(""); input.current?.setCustomValidity("");}, [serialized]);
  return <Field label={label}><textarea ref={input} aria-label={label} className="engine-json" rows={rows} value={text} spellCheck={false} onChange={event => {
    const next = event.target.value; setText(next);
    try {const parsed=JSON.parse(next); if (parsed === null || typeof parsed !== "object") throw new Error(); event.target.setCustomValidity(""); setError(""); onChange(parsed);}
    catch {event.target.setCustomValidity("请填写有效的 JSON 对象或数组"); setError("请填写有效的 JSON 对象或数组");}
  }} />{error ? <small className="error-inline" role="alert">{error}</small> : null}</Field>;
}

export function ValueField({label, value, onChange}) {
  if (typeof value === "boolean") return <label className="checkbox engine-option"><input type="checkbox" checked={value} onChange={event => onChange(event.target.checked)} />{label}</label>;
  if (Array.isArray(value)) return <JsonEditor label={label} value={value} onChange={onChange} rows={4} />;
  if (value !== null && typeof value === "object") return <fieldset className="engine-nested-fields"><legend>{label}</legend><ObjectFields value={value} onChange={onChange} /></fieldset>;
  const saved = value === KEEP_SECRET;
  const secret = saved || /cookie|password|token|secret|api_key|webhook/i.test(label);
  return <Field label={label} hint={saved ? "已保存。留空保留；填写新值替换。" : undefined}><div className="engine-secret-field"><input type={secret ? "password" : typeof value === "number" ? "number" : "text"} autoComplete={secret ? "new-password" : undefined} value={saved ? "" : value ?? ""} placeholder={saved ? "已保存，输入新值可替换" : ""} onChange={event => onChange(typeof value === "number" ? Number(event.target.value) : event.target.value)} />{saved ? <Button type="button" tone="text" onClick={() => onChange("")}>清除</Button> : null}</div></Field>;
}

export function ObjectFields({value={}, onChange, prefix=""}) {
  return <div className="engine-object-fields">{Object.entries(value).map(([key,item]) => key.startsWith("tips_") ? <Notice key={key}>{String(item).replace(/<[^>]*>/g," ")}</Notice> : <ValueField key={key} label={prefix ? `${prefix} / ${key}` : key} value={item} onChange={next => onChange({...value,[key]:next})} />)}</div>;
}

export function EngineModal({title, onClose, children, wide=false}) {
  const ref = useRef(null);
  useEffect(() => {
    const element=ref.current, focused=document.activeElement, overflow=document.body.style.overflow;
    element.showModal(); document.body.style.overflow="hidden";
    return () => {element.close(); document.body.style.overflow=overflow; if(focused?.isConnected) focused.focus();};
  }, []);
  return <dialog ref={ref} className={`engine-modal ${wide ? "wide" : ""}`} aria-label={title} onCancel={event => {event.preventDefault(); onClose();}} onClick={event => {if(event.target === ref.current){const box=ref.current.getBoundingClientRect(); if(event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) onClose();}}} onKeyDown={event => {
    if(event.key !== "Tab") return;
    const items=[...ref.current.querySelectorAll('button:not(:disabled),a[href],input:not(:disabled),textarea:not(:disabled),select:not(:disabled)')].filter(item => item.getClientRects().length);
    const first=items[0],last=items.at(-1);
    if(event.shiftKey && document.activeElement===first){event.preventDefault();last?.focus();}
    else if(!event.shiftKey && document.activeElement===last){event.preventDefault();first?.focus();}
  }}><div className="engine-modal-head"><h2>{title}</h2><Button tone="text" type="button" onClick={onClose} aria-label="关闭弹窗">×</Button></div><div className="engine-modal-body">{children}</div></dialog>;
}

const SUSPECT_LOG_LINE = /\b(error|failed|failure|exception|traceback|fatal)\b|失败|错误|异常|中断|失效|❌/i;
const logTime = value => new Date(value).toLocaleString("zh-CN", {hour12:false});

function LogTiming({startedAt, endedAt, running}) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!running || !startedAt) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [running, startedAt]);
  if (!startedAt) return null;
  const seconds = Math.max(0, Math.floor(((endedAt || now) - startedAt) / 1000));
  return <div className="transfer-log-timing"><span>开始：{logTime(startedAt)}</span><span>结束：{endedAt ? logTime(endedAt) : running ? "等待输出结束" : "—"}</span><span>{running ? "已用时" : "耗时"}：{seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`}</span></div>;
}

export function RunLog({lines, running, result, startedAt, endedAt, maxLines}) {
  useErrorFeedback(result?.error);
  const [query, setQuery] = useState("");
  const [onlySuspect, setOnlySuspect] = useState(false);
  const [followLatest, setFollowLatest] = useState(true);
  const [actionError, setActionError] = useFeedbackError();
  const output = useRef(null);
  const rows = useMemo(() => lines.flatMap(line => String(line).split("\n")).map((text, index) => ({text, index, suspect:SUSPECT_LOG_LINE.test(text)})), [lines]);
  const search = query.trim().toLowerCase();
  const visible = useMemo(() => rows.filter(row => (!onlySuspect || row.suspect) && (!search || row.text.toLowerCase().includes(search))), [rows, onlySuspect, search]);
  const suspectCount = useMemo(() => rows.filter(row => row.suspect).length, [rows]);
  useEffect(() => {
    if (followLatest && output.current) output.current.scrollTop = output.current.scrollHeight;
  }, [visible, followLatest]);
  async function copyOutput() {
    setActionError("");
    try {await navigator.clipboard.writeText(lines.join("\n")); notify("当前保留的全部输出已复制");}
    catch {setActionError("无法访问剪贴板，可使用“导出当前输出”保存文本。");}
  }
  function exportOutput() {
    setActionError("");
    try {
      const blob = new Blob([lines.join("\n")], {type:"text/plain;charset=utf-8"});
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `binding-output-${new Date(startedAt || Date.now()).toISOString().replace(/[:.]/g, "-")}.txt`;
      document.body.append(link); link.click(); link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      notify("已导出当前保留的全部输出");
    } catch {setActionError("导出输出失败，请重试或复制当前文本。");}
  }
  return <div className="transfer-run-output">
    <div className="engine-run-state"><span className={`status ${result?.error ? "bad" : ""}`}>{running ? "正在读取输出" : result?.notStarted ? "本次未启动转存" : result?.error ? "执行需核对" : "输出已结束，结果待核对"}</span><small>输出结束只表示连接已结束；实际网盘新增内容以追更核对结果为准。</small></div>
    <LogTiming startedAt={startedAt} endedAt={endedAt} running={running}/>
    <div className="transfer-log-tools">
      <Field label="搜索输出"><input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="输入输出中的关键词"/></Field>
      <label className="checkbox"><input type="checkbox" checked={onlySuspect} onChange={event => setOnlySuspect(event.target.checked)}/>仅看疑似错误（{suspectCount}）</label>
      <label className="checkbox"><input type="checkbox" checked={followLatest} onChange={event => setFollowLatest(event.target.checked)}/>跟随最新</label>
      <Button type="button" tone="secondary" disabled={!lines.length} onClick={copyOutput}>复制当前输出</Button>
      <Button type="button" tone="secondary" disabled={!lines.length} onClick={exportOutput}>导出当前输出</Button>
    </div>
    <p className="transfer-log-help">显示 {visible.length} / {rows.length} 行{maxLines ? ` · 最多保留最近 ${maxLines} 条输出` : ""}。红色标记仅按文本识别疑似错误，请结合上下文核对。筛选只影响显示，复制与导出包含当前保留的全部输出。</p>
    <pre ref={output} className="engine-run-log transfer-log-lines" tabIndex={0} aria-label="任务运行输出" aria-busy={running}>{visible.length ? visible.map(row => <span key={row.index} className={row.suspect ? "transfer-log-suspect" : undefined}>{row.text || " "}{"\n"}</span>) : rows.length ? "没有匹配的输出。请调整关键词或关闭疑似错误筛选。" : running ? "等待任务输出…" : "本次没有收到输出文本。"}</pre>
    {actionError ? <p className="error-inline" role="alert">{actionError}</p> : null}
    {result?.error ? <p className="error-inline" role="alert">{result.error}</p> : null}
  </div>;
}
