import { useErrorFeedback, useFeedbackError } from "./feedback";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Button, Field, Notice } from "./ui";
import { readEngineConfig, saveEngineConfig } from "./engine-api";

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

export function RunLog({lines, running, result}) {
  useErrorFeedback(result?.error);
  return <><div className="engine-run-state"><span className={`status ${running ? "" : result?.error ? "bad" : "good"}`}>{running ? "正在执行" : result?.error ? "执行需核对" : "输出已结束"}</span><small>任务输出用于核对执行过程；实际网盘新增内容以追更核对结果为准。</small></div><pre className="engine-run-log" aria-live="polite">{lines.length ? lines.join("\n") : "等待任务输出…"}</pre>{result?.error ? <p className="error-inline" role="alert">{result.error}</p> : null}</>;
}
