import React, {createContext, useContext, useEffect, useRef, useState} from "react";
import {api} from "./api";
import {Button} from "./ui";

const SourceStatuses = createContext(null);
const labels = {unchecked:"未核验", available:"可读取内容", empty:"目录为空", invalid:"已失效", unavailable:"暂时无法核验",
  auth_required:"需核对账号", access_denied:"需核对提取码", unsupported:"暂不支持", changed:"来源已变更"};

export function sourceStatusLabel(status) {
  return labels[status] || labels.unavailable;
}

async function probeSource(target) {
  try {
    const result = await api("source-links/check", target);
    if (result?.status) return result;
  } catch {
    // The source cannot be verified during this attempt.
  }
  return {status:"unavailable"};
}

export function SourceLinkSummary({sources, canRecheck = false}) {
  const {results, check} = useContext(SourceStatuses);
  const [busy, setBusy] = useState(false);
  const failed = sources.filter(source => {
    const result = results.get(JSON.stringify(source.target));
    return result && result.status !== "available";
  });
  const loading = sources.some(source => !results.has(JSON.stringify(source.target)));
  const abnormal = !loading && (!sources.length || failed.length > 0);
  async function recheck() {
    setBusy(true);
    try {
      for (const source of sources) await check(source.target);
    } finally {
      setBusy(false);
    }
  }
  return <div className="source-link-check">
    <div aria-live="polite">
      {abnormal ? <span className="status bad">异常</span>
        : loading ? <span className="muted" aria-label="正在核验来源">…</span>
        : <span className="status good">正常</span>}
    </div>
    {!sources.length && <small>未登记转存来源</small>}
    {failed.map(source => <small key={JSON.stringify(source.target)}>{source.label}：{sourceStatusLabel(results.get(JSON.stringify(source.target)).status)}</small>)}
    {canRecheck && sources.length > 0 && <Button type="button" tone="text" disabled={busy || loading} onClick={recheck}>{busy ? "正在核验…" : "重新核验"}</Button>}
  </div>;
}

export function SourceStatusProvider({targets, snapshot, children, autoVerify = false}) {
  const signature = JSON.stringify(targets);
  const [results, setResults] = useState(new Map());
  const generation = useRef(0);
  useEffect(() => {
    const version = ++generation.current;
    setResults(new Map());
    const items = JSON.parse(signature);
    async function read() {
      for (let offset = 0; offset < items.length && generation.current === version; offset += 100) {
        const batch = items.slice(offset, offset + 100);
        let values;
        try {
          const reply = await api("source-links/status", {targets:batch});
          values = reply.items;
        } catch {
          values = [];
        }
        if (generation.current !== version) return;
        const pending = [];
        const loaded = new Map();
        batch.forEach((item, index) => {
          const value = values?.[index] || {status:"unavailable"};
          const lastCheck = Date.parse(value.checked_at);
          if (autoVerify && (value.status === "unchecked" ||
              (Number.isFinite(lastCheck) && Date.now() - lastCheck >= 30 * 60 * 1000))) {
            pending.push(item);
          } else {
            loaded.set(JSON.stringify(item), value);
          }
        });
        setResults(previous => new Map([...previous, ...loaded]));
        for (const item of pending) {
          if (generation.current !== version) return;
          const result = await probeSource(item);
          if (generation.current !== version) return;
          setResults(previous => new Map(previous).set(JSON.stringify(item), result));
        }
      }
    }
    read();
    return () => { generation.current++; };
  }, [signature, snapshot, autoVerify]);

  async function check(target) {
    const version = generation.current;
    const key = JSON.stringify(target);
    const result = await probeSource(target);
    if (generation.current !== version) return {status:"changed"};
    setResults(previous => new Map(previous).set(key, result));
    return result;
  }
  return <SourceStatuses.Provider value={{results, check}}>{children}</SourceStatuses.Provider>;
}

export function SourceLinkStatus({target, label, onRestore, disabled=false}) {
  const {results, check} = useContext(SourceStatuses);
  const [busy, setBusy] = useState(false);
  const value = target ? results.get(JSON.stringify(target)) : {status:"unsupported"};
  const status = value?.status;
  const time = value?.checked_at ? new Date(value.checked_at).toLocaleString("zh-CN", {hour12:false}) : "";
  async function verify(restore) {
    setBusy(true);
    try {
      const checked = await check(target);
      if (restore && checked.status === "available") await onRestore();
    } finally {
      setBusy(false);
    }
  }
  return <div className="source-link-check">
    {label && <small>{label}</small>}
    <div><span aria-live="polite" className={`status ${status === "available" ? "good" : status === "invalid" ? "bad" : ""}`}>{busy ? "核验中…" : value ? sourceStatusLabel(status) : "读取中…"}</span>
      {value && target && !["unsupported", "changed"].includes(status) && <Button type="button" tone="text" disabled={busy || disabled} onClick={()=>verify(false)}>{time ? "重新核验" : "核验"}</Button>}
    </div>
    {onRestore && target && <Button type="button" tone="text" disabled={busy || disabled || !value}
      title="重新读取此来源目录，有内容时解除来源暂停，后续按原计划执行"
      onClick={()=>verify(true)}>核验并恢复</Button>}
    {time && <small title="最近核验时间">{time}</small>}
  </div>;
}
