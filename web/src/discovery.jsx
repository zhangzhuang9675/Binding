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
  const [page, setPage] = useState(1);
  const [nextPage, setNextPage] = useState(null);
  const [sourceResult, setSourceResult] = useState(null);
  const [checkingSource, setCheckingSource] = useState(false);
  const [error, setError] = useFeedbackError();
  const [busy, setBusy] = useState(false);
  const source = sources.find(item => item.id === sourceId);
  function chooseSource(value) {
    setSourceId(value); setItems(null); setPage(1); setNextPage(null); setSourceResult(null); setError("");
  }
  async function request(action, values) {
    setBusy(true); setError("");
    try {
      const result = await api(`resources/${action}`, {source_id: sourceId, ...values});
      if (action === "search") {
        const requestedPage = values.page || 1;
        setPage(requestedPage);
        setItems(previous => {
          const merged = requestedPage > 1 ? [...(previous || []), ...(result.items || [])] : (result.items || []);
          return [...new Map(merged.map(item => [item.url, item])).values()];
        });
        setNextPage(result.next_page || null);
      }
      else onCandidate(result);
    } catch (error) { setError(error.message); }
    finally { setBusy(false); }
  }
  async function checkSource() {
    if (!source) return;
    setCheckingSource(true); setError(""); setSourceResult(null);
    try { setSourceResult(await api("resource-sources/check", {source_id: sourceId})); }
    catch (error) { setError(error.message); }
    finally { setCheckingSource(false); }
  }
  return <Panel title="查找与读取资源页面" description="读取已配置网站的普通页面，提取链接与更新说明，再由你核对保存">
    <div className="source-direction">
      <Field label="资源来源" hint={source ? `${source.kind === "rss" ? "RSS" : "网页"} · 只读读取` : ""}><select value={sourceId} onChange={e => chooseSource(e.target.value)}><option value="">请选择来源</option>{sources.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field>
      {source ? <a className="button secondary" href={source.url} target="_blank" rel="noreferrer">打开资源网站</a> : null}
      <Button type="button" tone="secondary" disabled={checkingSource || !source} onClick={checkSource}>{checkingSource ? "检测中…" : "检查来源"}</Button>
      <a className="button text" href="#settings">修改来源 →</a>
    </div>
    {sourceResult ? <div className="source-health good" role="status"><strong>来源可用</strong><span>{sourceResult.content_type === "feed" ? "RSS 已读取" : "网页已读取"} · {sourceResult.url}</span></div> : null}
    <div className="source-direction">
      <Field label="作品名称或搜索词"><input value={keyword} maxLength={200} onChange={e => setKeyword(e.target.value)} placeholder="输入正式作品名" /></Field>
      <Button type="button" disabled={busy || !source || !keyword.trim()} onClick={() => request("search", {keyword, page: 1})}>搜索页面</Button>
    </div>
    {error ? <Notice><span role="alert">{error}</span></Notice> : null}
    {items ? items.length ? <div className="resource-discovery-results" aria-busy={busy}>
      <p className="resource-search-summary">已找到 {items.length} 条候选 · 第 {page} 页结果已去重；候选只用于核对，不会自动转存或发送。</p>
      <div className="resource-list">{items.map(item => <article className="resource-card resource-discovery-card" key={item.url}>
        <div className="resource-discovery-main">
          {item.poster_url ? <img className="resource-card-poster" src={item.poster_url} alt="" loading="lazy" /> : <div className="resource-card-poster resource-card-poster-empty" aria-hidden="true">无海报</div>}
          <div className="resource-discovery-copy"><div className="resource-card-heading"><div><h3>{item.title}</h3><small>{item.source_name || source?.name || "未知来源"}{item.pub_date ? ` · ${item.pub_date}` : ""}</small></div><Button type="button" tone="secondary" disabled={busy} onClick={() => {setUrl(item.url); request("inspect", {url: item.url});}}>读取这条资源</Button></div>
            {item.tags?.length ? <div className="resource-discovery-tags">{item.tags.slice(0, 6).map(tag => <span key={tag}>{tag}</span>)}</div> : null}
            {item.cloud_links?.length ? <div className="resource-discovery-links"><strong>{item.cloud_type ? `${item.cloud_type} 网盘线索` : "网盘线索"}</strong>{item.cloud_links.slice(0, 3).map(link => <a key={link} href={link} target="_blank" rel="noreferrer">{link}</a>)}</div> : <small className="muted">暂未识别网盘链接，读取详情后再核对。</small>}
          </div>
        </div>
      </article>)}</div>
      {nextPage ? <div className="resource-discovery-more"><Button type="button" tone="secondary" disabled={busy} onClick={() => request("search", {keyword, page: nextPage})}>加载第 {nextPage} 页</Button></div> : <small className="muted">当前来源没有更多候选页。</small>}
    </div> : <p>没有解析到资源结果，可打开网站核对，或粘贴页面内容。</p> : null}
    <div className="source-direction"><Field label="具体资源页面地址"><input type="url" value={url} maxLength={4000} onChange={e => setUrl(e.target.value)} placeholder="https://…" /></Field><Button tone="secondary" disabled={busy || !source || !url.trim()} onClick={() => request("inspect", {url})}>读取页面</Button></div>
    <details className="resource-corrections"><summary>网站受阻时，粘贴已打开页面的内容</summary>
      <p>粘贴正文或页面 HTML，系统只提取文字和链接。原文件夹名和正式片名需要核对；读取结果不会自动转存或发送。</p>
      <Field label="页面内容"><textarea rows={5} maxLength={1000000} value={content} onChange={e => setContent(e.target.value)} /></Field>
      <Button tone="secondary" disabled={busy || !source || !content.trim()} onClick={() => request("parse", {url, content})}>提取到登记表单</Button>
    </details>
  </Panel>;
}
