import { useFeedbackError } from "./feedback";
import React, { useState } from "react";
import { api } from "./api";
import { Button, Field, Notice, Panel } from "./ui";

export function DiscoveryPanel({ sources, onCandidate }) {
  const [sourceId, setSourceId] = useState(sources[0]?.id || "");
  const [keyword, setKeyword] = useState("");
  const [url, setUrl] = useState("");
  const [content, setContent] = useState("");
  const [items, setItems] = useState(null);
  const [error, setError] = useFeedbackError();
  const [busy, setBusy] = useState(false);
  const source = sources.find(item => item.id === sourceId);
  async function request(action, values) {
    setBusy(true); setError("");
    try {
      const result = await api(`resources/${action}`, {source_id: sourceId, ...values});
      if (action === "search") setItems(result.items);
      else onCandidate(result);
    } catch (error) { setError(error.message); }
    finally { setBusy(false); }
  }
  return <Panel title="查找与读取资源页面" description="读取已配置网站的普通页面，提取链接与更新说明，再由你核对保存">
    <div className="source-direction">
      <Field label="资源来源"><select value={sourceId} onChange={e => {setSourceId(e.target.value); setItems(null); setError("");}}><option value="">请选择来源</option>{sources.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field>
      {source ? <a className="button secondary" href={source.url} target="_blank" rel="noreferrer">打开资源网站</a> : null}
      <a className="button text" href="#settings">修改来源 →</a>
    </div>
    <div className="source-direction">
      <Field label="作品名称或搜索词"><input value={keyword} maxLength={200} onChange={e => setKeyword(e.target.value)} placeholder="输入正式作品名" /></Field>
      <Button disabled={busy || !source || !keyword.trim()} onClick={() => request("search", {keyword})}>搜索页面</Button>
    </div>
    {error ? <Notice><span role="alert">{error}</span></Notice> : null}
    {items ? items.length ? <div className="resource-list">{items.map(item => <article className="resource-card" key={item.url}>
      <div className="resource-card-heading"><a href={item.url} target="_blank" rel="noreferrer">{item.title}</a><Button tone="secondary" disabled={busy} onClick={() => {setUrl(item.url); request("inspect", {url: item.url});}}>读取这条资源</Button></div>
    </article>)}</div> : <p>没有解析到资源结果，可打开网站核对，或粘贴页面内容。</p> : null}
    <div className="source-direction"><Field label="具体资源页面地址"><input type="url" value={url} maxLength={4000} onChange={e => setUrl(e.target.value)} placeholder="https://…" /></Field><Button tone="secondary" disabled={busy || !source || !url.trim()} onClick={() => request("inspect", {url})}>读取页面</Button></div>
    <details className="resource-corrections"><summary>网站受阻时，粘贴已打开页面的内容</summary>
      <p>粘贴正文或页面 HTML，系统只提取文字和链接。原文件夹名和正式片名需要核对；读取结果不会自动转存或发送。</p>
      <Field label="页面内容"><textarea rows={5} maxLength={1000000} value={content} onChange={e => setContent(e.target.value)} /></Field>
      <Button tone="secondary" disabled={busy || !source || !content.trim()} onClick={() => request("parse", {url, content})}>提取到登记表单</Button>
    </details>
  </Panel>;
}
