import React, {useEffect, useRef, useState} from "react";
import {api} from "./api";
import {Button, Field, Panel} from "./ui";
import {changeSourceDraft, credentialState, isServiceSource, newSourceDraft, sourceDraft, sourceErrorLabel, sourceKindLabel, sourcePayload, SOURCE_KINDS} from "./resource-sources-model";
import "./resource-sources.css";

const CREDENTIAL_LABELS = {configured: "已配置", unconfigured: "未配置", identity_changed: "服务身份已变更，需重新填写", replacement: "已填写新值，待保存", cleared: "保存时清除"};

function CredentialField({row, name, label, disabled, onChange}) {
  const state = credentialState(row, name);
  return <div className="source-credential">
    <Field label={label} hint={state === "configured" ? "留空保留已保存值；输入新值替换。" : state === "identity_changed" ? "服务地址或用户名变更后，不会沿用原凭据。" : "仅写入，不会回显；按服务要求填写。"}>
      <input type="password" value={row[name]} autoComplete="new-password" spellCheck={false} disabled={disabled || row[`clear_${name}`]} maxLength={4000} onChange={event => onChange(name, event.target.value)} placeholder={state === "configured" ? "已配置，留空保留" : "可选"} />
    </Field>
    <div className="source-credential-status"><span className={`status ${state === "configured" ? "good" : ""}`} role="status">{label}：{CREDENTIAL_LABELS[state]}</span><label className="checkbox"><input type="checkbox" checked={row[`clear_${name}`]} disabled={disabled} onChange={event => onChange(`clear_${name}`, event.target.checked)} />清除{label}</label></div>
  </div>;
}

export function ResourceSources({data, run, busy}) {
  const [sources, setSources] = useState(() => (data.settings.resource_sources || []).map(sourceDraft));
  const [health, setHealth] = useState({});
  const [checking, setChecking] = useState("");
  const healthVersion = useRef(0);
  const active = useRef(true);
  useEffect(() => {active.current = true; return () => {active.current = false; healthVersion.current++;};}, []);
  useEffect(() => {
    let current = true;
    const version = ++healthVersion.current;
    setSources((data.settings.resource_sources || []).map(sourceDraft));
    setHealth({});
    api("resource-sources/health").then(result => {
      if (current && version === healthVersion.current) setHealth(Object.fromEntries((result.items || []).map(row => [row.source_id, row])));
    }).catch(() => {});
    return () => {current = false;};
  }, [data.settings.resource_sources]);

  function change(index, key, value) {
    healthVersion.current++;
    setHealth(current => ({...current, [sources[index].id]: null}));
    setSources(rows => rows.map((row, i) => i === index ? changeSourceDraft(row, key, value) : row));
  }
  async function check(row) {
    const version = ++healthVersion.current;
    setChecking(row.id); setHealth(current => ({...current, [row.id]: {loading: true}}));
    try {
      const result = await api("resource-sources/check", {source: sourcePayload(row)});
      if (active.current && version === healthVersion.current) setHealth(current => ({...current, [row.id]: result}));
    } catch (error) {
      if (active.current && version === healthVersion.current) setHealth(current => ({...current, [row.id]: {status: "error", reason: error.message, error_code: "network"}}));
    } finally {
      if (active.current) {
        setChecking("");
        if (version !== healthVersion.current) setHealth(current => ({...current, [row.id]: current[row.id]?.loading ? null : current[row.id]}));
      }
    }
  }
  async function save() {
    const result = await run(() => api("resource-sources", {sources: sources.map(sourcePayload)}), "资源来源已保存");
    if (!result || !active.current) return;
    const rows = Array.isArray(result) ? result : result.sources || result.items;
    if (Array.isArray(rows)) setSources(rows.map(sourceDraft));
  }

  return <Panel title="资源来源" description="配置网页、公开频道或你部署的搜索服务；启用后可在辅助读取中搜索" action={<Button type="button" tone="secondary" disabled={busy || sources.length >= 20} onClick={() => setSources(rows => [...rows, newSourceDraft()])}>添加来源</Button>}>
    <div className="source-config-list">{sources.map((row, index) => {
      const result = health[row.id];
      const service = isServiceSource(row.kind);
      const description = SOURCE_KINDS.find(kind => kind.value === row.kind)?.description;
      const unconfigured = service && !row.url.trim();
      return <article className="source-config-row acquisition-source-row" key={row.id} aria-label={`来源 ${index + 1}${row.name ? ` · ${row.name}` : ""}`}>
        <div className="source-config-primary">
          <Field label="来源名称"><input value={row.name} disabled={busy} maxLength={100} onChange={event => change(index, "name", event.target.value)} /></Field>
          <Field label="来源类型"><select value={row.kind} disabled={busy} onChange={event => change(index, "kind", event.target.value)}>{SOURCE_KINDS.map(kind => <option key={kind.value} value={kind.value}>{kind.label}</option>)}</select></Field>
          <label className="checkbox"><input type="checkbox" checked={row.enabled} disabled={busy} onChange={event => change(index, "enabled", event.target.checked)} />启用</label>
        </div>
        <p className="source-kind-description">{description}{service ? " 新服务默认关闭；可使用 Binding 能访问的本机、局域网或远端 HTTP(S) 地址。" : ""}</p>
        <Field label={row.kind === "telegram" ? "公开频道地址" : service ? "服务地址" : "网站地址"} hint={row.kind === "telegram" ? "格式：https://t.me/s/频道名。每一行配置一个频道。" : service ? "停用时可留空，准备好地址和认证后再启用。" : "仅支持公开 HTTPS 地址。"}>
          <input type="url" value={row.url} disabled={busy} maxLength={4000} onChange={event => change(index, "url", event.target.value)} placeholder={row.kind === "telegram" ? "https://t.me/s/channel" : service ? "http://localhost:端口" : "https://…"} />
        </Field>
        {row.kind === "telegram" || service ? <Field label="HTTP 代理地址（可选）" hint="由 Binding 服务访问来源；请使用不含用户名和密码的 HTTP 代理地址。"><input type="url" value={row.proxy_url} disabled={busy} maxLength={4000} onChange={event => change(index, "proxy_url", event.target.value)} placeholder="http://localhost:代理端口" /></Field> : null}
        {row.kind === "html" || row.kind === "rss" ? <div className="source-config-parameters"><Field label="搜索参数" hint={row.kind === "rss" ? "RSS 按已读取内容搜索" : "网站查询关键词的参数名"}><input value={row.search_param} disabled={busy || row.kind === "rss"} maxLength={32} onChange={event => change(index, "search_param", event.target.value)} /></Field><Field label="分页参数" hint={row.kind === "rss" ? "RSS 按本地分页" : "网站页码的参数名"}><input value={row.page_param} disabled={busy || row.kind === "rss"} maxLength={32} onChange={event => change(index, "page_param", event.target.value)} /></Field></div> : null}
        {service ? <div className="source-config-credentials">
          {row.kind === "cloudsaver" ? <><Field label="CloudSaver 用户名"><input value={row.username} autoComplete="off" disabled={busy} maxLength={200} onChange={event => change(index, "username", event.target.value)} /></Field><CredentialField row={row} name="password" label="密码" disabled={busy} onChange={(key, value) => change(index, key, value)} /></> : null}
          <CredentialField row={row} name="api_token" label="API token" disabled={busy} onChange={(key, value) => change(index, key, value)} />
        </div> : null}
        <div className="source-config-actions"><Button type="button" tone="secondary" disabled={busy || Boolean(checking) || !row.url.trim()} onClick={() => check(row)}>{checking === row.id ? "检测中…" : "检查来源"}</Button><Button type="button" tone="text" disabled={busy || Boolean(checking) || sources.length <= 1} onClick={() => {healthVersion.current++; setSources(rows => rows.filter((_, i) => i !== index));}}>删除来源</Button></div>
        {unconfigured ? <div className="source-config-health loading" role="status">未配置 · 请填写服务地址后检查</div> : result ? <div className={`source-config-health ${result.loading || result.status === "unknown" || result.status === "stale" ? "loading" : result.status === "available" ? "good" : "bad"}`} role="status">{result.loading ? "正在检查当前填写的来源…" : result.status === "available" ? `来源可用 · ${sourceKindLabel(row.kind)} · ${result.elapsed_ms ?? 0} ms` : result.status === "unknown" || result.status === "stale" ? "当前配置尚未检查" : `检查结果：${result.reason || sourceErrorLabel(result.error_code || result.status)}`}{result.last_success_at ? <small>上次成功：{new Date(result.last_success_at).toLocaleString("zh-CN", {hour12:false})}</small> : null}</div> : null}
        <small className="source-draft-note">检查使用当前填写值，修改后需重新检查；保存后其他页面才会使用新配置。</small>
      </article>;
    })}</div>
    {!sources.length ? <p className="muted">尚未配置来源，点击“添加来源”开始设置。</p> : null}
    <div className="panel-bottom"><span>检查与搜索只读取来源；候选回填后仍需核对并保存登记。</span><Button type="button" disabled={busy || Boolean(checking)} onClick={save}>保存资源来源</Button></div>
  </Panel>;
}
