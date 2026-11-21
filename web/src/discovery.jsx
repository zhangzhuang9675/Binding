import { useFeedbackError, notify } from "./feedback";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import { Button, Field, Notice, Panel } from "./ui";
import { buildHashRoute } from "./routes";
import { candidateDrives, candidateKey, candidateReadRequest, filterCandidates, mergeCandidates, normalizeCandidate, normalizeSourceStatuses, readableCandidateSource, searchDiscovery, SOURCE_STATUS_LABELS, TRANSFERABLE_DRIVES } from "./discovery-model";
import { canInspectSource, canParseSource, sourceKindLabel } from "./resource-sources-model";
import "./discovery.css";

const PAGE_SIZE = 20;
const STATUS_NAMES = {new: "待核对", ignored: "已忽略", registered: "已登记"};
const ERROR_NAMES = {unconfigured: "尚未配置", auth_required: "需要认证", network: "网络连接失败", timeout: "读取超时", challenge: "网站要求人工验证", channel_unavailable: "公开频道不可访问", fetch_failed: "无法读取来源", unavailable: "来源暂不可用", invalid_response: "来源响应不正确", response_too_large: "来源内容过大", unsafe_url: "来源地址未通过安全检查", invalid_source: "来源配置不正确", unsupported_page: "该服务不支持后续页，请重新搜索"};
const driveName = value => ({baidu: "百度", quark: "夸克"}[value] || value || "网盘");
const transferableDriveName = value => ({baidu: "百度", quark: "夸克"}[value] || value);
const statusName = row => SOURCE_STATUS_LABELS[row?.status] || (row?.status === "stale" ? "配置已变更，需重查" : row?.status || "尚未检查");
const errorName = value => ERROR_NAMES[value] || value || "";
const sourceName = (row, sources) => row.source_name || sources.find(source => String(source.id) === String(row.source_id))?.name || row.source_id || "未知来源";

function Association({ value }) {
  if (value.status === "matched") return <div className="discovery-association matched"><strong>已关联：{value.formal_title || "已有作品"}</strong>{value.resource_id != null ? <span>登记 #{value.resource_id}</span> : null}{value.work_key ? <a href={buildHashRoute("resources", "detail", {work_key: value.work_key, resource_id: value.resource_id})}>作品详情 →</a> : null}</div>;
  if (value.status === "ambiguous") return <div className="discovery-association ambiguous"><strong>已有登记需要选择</strong><span>{value.reason === "registered_exact" ? "存在多个精确来源关联，请逐一核对。" : value.reason || "发现多个关联候选，请在登记时明确选择。"}</span>{value.candidates.length ? <ul>{value.candidates.map((row, index) => <li key={`${row.work_key}:${index}`}>{row.formal_title || "已有作品"}{row.work_key ? <a href={buildHashRoute("resources", "detail", {work_key: row.work_key, resource_id: row.resource_id})}>核对详情 →</a> : null}</li>)}</ul> : null}</div>;
  return <small className="muted">尚未关联已有登记</small>;
}

function CandidateCard({ item, sources, busy, onInspect, onStatus }) {
  const [expanded, setExpanded] = useState(false);
  const readableSourceId = readableCandidateSource(item, sources);
  const readable = Boolean(readableSourceId);
  const source = sources.find(row => String(row.id) === String(readableSourceId));
  const canInspect = canInspectSource(source);
  const drives = candidateDrives(item);
  const transferable = drives.filter(drive => TRANSFERABLE_DRIVES.includes(drive));
  return <article className="resource-card discovery-card">
    <div className="resource-discovery-main">
      {item.poster_url ? <img className="resource-card-poster" src={item.poster_url} alt="" loading="lazy" /> : <div className="resource-card-poster resource-card-poster-empty" aria-hidden="true">无海报</div>}
      <div className="resource-discovery-copy">
        <div className="resource-card-heading"><div><h3>{item.title}</h3><small>{item.sourceEvidence.map(row => sourceName(row, sources)).filter((value, index, all) => all.indexOf(value) === index).join("、") || sourceName(item, sources)}{item.published_at ? ` · ${item.published_at}` : ""}</small></div><span className={`status ${item.status === "registered" ? "good" : ""}`}>{STATUS_NAMES[item.status] || item.status}</span></div>
        <Association value={item.association} />
        <small className={transferable.length ? "discovery-transferable good" : "discovery-transferable"}>
          {transferable.length ? "可直接转存：" + transferable.map(transferableDriveName).join("、") : "当前仅为其他网盘线索，暂不能直接转存"}
        </small>
        <div className="discovery-card-actions"><Button type="button" tone="secondary" disabled={busy || !readable} onClick={() => onInspect(item)}>{canInspect ? "读取并回填" : "回填登记草稿"}</Button>{item.status !== "registered" ? <Button type="button" tone="text" disabled={busy} onClick={() => onStatus(item, item.status === "ignored" ? "new" : "ignored")}>{item.status === "ignored" ? "恢复候选" : "忽略候选"}</Button> : null}<Button type="button" tone="text" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>{expanded ? "收起详情" : "查看详情"}</Button></div>
        {!readable ? <small className="muted">来源已停用或地址已变更，请在来源配置中核对。已保存的线索仍可查看。</small> : !canInspect ? <small className="muted">{sourceKindLabel(source?.kind)}候选使用已保存证据回填登记草稿，不访问分享地址。</small> : null}
      </div>
    </div>
    {expanded ? <div className="discovery-card-details">
      {item.tags.length ? <div className="resource-discovery-tags">{item.tags.slice(0, 8).map(tag => <span key={tag}>{tag}</span>)}</div> : null}
      {item.cloud_links.length ? <div className="resource-discovery-links"><strong>{item.cloud_type ? `${driveName(item.cloud_type)}网盘线索` : "网盘线索"}</strong>{item.cloud_links.map(link => <a key={link} href={link} target="_blank" rel="noreferrer">{link}</a>)}</div> : <p className="muted">暂未识别网盘链接，可读取页面后核对。</p>}
      <div className="discovery-source-evidence"><strong>来源证据</strong>{item.sourceEvidence.map((row, index) => <div key={`${row.source_id}:${index}`}><span>{sourceName(row, sources)}</span>{row.source_url || row.url ? <a href={row.source_url || row.url} target="_blank" rel="noreferrer">{row.source_url || row.url}</a> : null}</div>)}</div>
      <div className="discovery-card-meta"><span>首次发现：{item.first_seen_at || "未记录"}</span><span>最近发现：{item.last_seen_at || "未记录"}</span></div>
    </div> : null}
  </article>;
}

export function DiscoveryPanel({ sources = [], onCandidate }) {
  const sourceSignature = JSON.stringify(sources.map(({id, url, kind, enabled, search_param, page_param, username, proxy_url, password_configured, api_token_configured}) => ({id, url, kind, enabled, search_param, page_param, username, proxy_url, password_configured, api_token_configured})));
  const [selectedIds, setSelectedIds] = useState(() => sources.filter(row => row.enabled !== false).slice(0, 20).map(row => String(row.id)));
  const [sourceId, setSourceId] = useState(sources[0]?.id || "");
  const [keyword, setKeyword] = useState("");
  const [url, setUrl] = useState("");
  const [content, setContent] = useState("");
  const [searchResult, setSearchResult] = useState(null);
  const [searchDrive, setSearchDrive] = useState("all");
  const [health, setHealth] = useState([]);
  const [checking, setChecking] = useState("");
  const [listing, setListing] = useState({items: [], total: 0, page: 1, page_size: PAGE_SIZE});
  const [filters, setFilters] = useState({search: "", drive: "", status: ""});
  const [query, setQuery] = useState("");
  const [candidatePage, setCandidatePage] = useState(1);
  const [candidateRefresh, setCandidateRefresh] = useState(0);
  const [libraryLoading, setLibraryLoading] = useState(false);
  const [libraryUnavailable, setLibraryUnavailable] = useState(false);
  const [libraryError, setLibraryError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useFeedbackError();
  const requestId = useRef(0);
  const libraryRequestId = useRef(0);
  const active = useRef(true);
  const enabled = sources.filter(row => row.enabled !== false).slice(0, 20);
  const source = sources.find(row => String(row.id) === String(sourceId));

  useEffect(() => { active.current = true; return () => { active.current = false; requestId.current++; libraryRequestId.current++; }; }, []);
  useEffect(() => {
    requestId.current++; setBusy(false); setSearchResult(null); setSearchDrive("all");
    const allowed = sources.filter(row => row.enabled !== false).slice(0, 20).map(row => String(row.id));
    setSelectedIds(previous => previous.filter(id => allowed.includes(id)));
    if (!allowed.includes(String(sourceId))) setSourceId(allowed[0] || "");
  }, [sourceSignature]);
  useEffect(() => {
    let current = true;
    api("resource-sources/health").then(result => { if (current) setHealth(normalizeSourceStatuses(result)); }).catch(() => {});
    return () => { current = false; };
  }, [sourceSignature, candidateRefresh]);
  useEffect(() => {
    const request = ++libraryRequestId.current;
    setLibraryLoading(true); setLibraryError("");
    const params = new URLSearchParams({page: String(candidatePage), ...Object.fromEntries(Object.entries(filters).filter(([, value]) => value))});
    api(`resources/candidates?${params}`).then(result => {
      if (!active.current || request !== libraryRequestId.current) return;
      const total = Number(result.total) || 0;
      const pageSize = Number(result.page_size) || PAGE_SIZE;
      const lastPage = Math.max(1, Math.ceil(total / pageSize));
      if (candidatePage > lastPage) { setCandidatePage(lastPage); return; }
      setListing({...result, total, page_size: pageSize, items: (result.items || []).map(normalizeCandidate)});
      setLibraryUnavailable(false);
    }).catch(failure => {
      if (!active.current || request !== libraryRequestId.current) return;
      setLibraryUnavailable(true); setLibraryError(`候选库暂时无法读取：${failure.message}`);
    }).finally(() => { if (active.current && request === libraryRequestId.current) setLibraryLoading(false); });
    return () => { libraryRequestId.current++; };
  }, [candidatePage, filters.search, filters.drive, filters.status, candidateRefresh]);

  function invalidateSearch() { requestId.current++; setBusy(false); setSearchResult(null); }
  function toggleSource(id) { invalidateSearch(); setSelectedIds(previous => previous.includes(id) ? previous.filter(value => value !== id) : [...previous, id].slice(0, 20)); }
  async function search(page = 1) {
    const request = ++requestId.current;
    const context = `${keyword.trim()}|${[...selectedIds].sort().join(",")}`;
    setBusy(true); setError("");
    try {
      const result = await searchDiscovery(api, {sourceIds: selectedIds, keyword: keyword.trim(), page}, sources);
      if (!active.current || request !== requestId.current) return;
      setSearchResult(previous => ({items: mergeCandidates(page > 1 && previous?.context === context ? previous.items : [], result.items || []), page, next_page: result.next_page, statuses: result.statuses, context, keyword: keyword.trim()}));
      setCandidateRefresh(value => value + 1);
    } catch (failure) { if (active.current && request === requestId.current) setError(failure.message); }
    finally { if (active.current && request === requestId.current) setBusy(false); }
  }
  async function read(action, values, id = sourceId) {
    const request = ++requestId.current;
    setBusy(true); setError("");
    try { const result = await api(`resources/${action}`, {source_id: id, ...values}); if (active.current && request === requestId.current) onCandidate(result); }
    catch (failure) { if (active.current && request === requestId.current) setError(failure.message); }
    finally { if (active.current && request === requestId.current) setBusy(false); }
  }
  async function inspectCandidate(candidate) {
    const operation = candidateReadRequest(candidate, sources);
    if (!operation) return setError("候选尚未保存，或来源已停用、地址已变更，请刷新候选并核对来源配置。");
    const request = ++requestId.current;
    setUrl(candidate.url); setBusy(true); setError("");
    try {
      const result = await api(operation.path, operation.body);
      if (active.current && request === requestId.current) onCandidate(result);
    } catch (failure) { if (active.current && request === requestId.current) setError(failure.message); }
    finally { if (active.current && request === requestId.current) setBusy(false); }
  }
  async function checkSource(row) {
    setChecking(String(row.id)); setError("");
    try {
      const result = await api("resource-sources/check", {source_id: row.id});
      if (active.current) setHealth(previous => [...previous.filter(item => String(item.source_id) !== String(row.id)), ...normalizeSourceStatuses({sources: [{...result, source_id: row.id}]})]);
    } catch (failure) { if (active.current) setError(failure.message); }
    finally { if (active.current) setChecking(""); }
  }
  async function changeStatus(item, status) {
    setBusy(true); setError("");
    try {
      if (item.id == null) throw new Error("这条候选尚未保存到候选库，请刷新候选后再操作。");
      const result = await api("resources/candidates/status", {id: item.id, status});
      if (!active.current) return;
      const updated = normalizeCandidate(result.candidate || result.item || result);
      setSearchResult(previous => previous ? {...previous, items: previous.items.map(row => candidateKey(row) === candidateKey(item) ? {...row, ...updated} : row)} : previous);
      setCandidateRefresh(value => value + 1);
      notify(status === "ignored" ? "已忽略候选，可在“已忽略”筛选中恢复" : "已恢复候选");
    } catch (failure) { if (active.current) setError(failure.message); }
    finally { if (active.current) setBusy(false); }
  }
  function filter(key, value) { setCandidatePage(1); setFilters(previous => ({...previous, [key]: value})); }
  const localItems = useMemo(() => filterCandidates(searchResult?.items || [], {search: filters.search, drive: filters.drive, status: filters.status}), [searchResult, filters.search, filters.drive, filters.status]);
  const searchItems = useMemo(() => filterCandidates(searchResult?.items || [], {drive: searchDrive}), [searchResult, searchDrive]);
  const items = libraryUnavailable ? localItems.slice((candidatePage - 1) * PAGE_SIZE, candidatePage * PAGE_SIZE) : listing.items;
  const total = libraryUnavailable ? localItems.length : listing.total;
  const pageSize = libraryUnavailable ? PAGE_SIZE : listing.page_size;
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  const renderCards = rows => <div className="resource-list">{rows.map(item => <CandidateCard key={candidateKey(item)} item={item} sources={sources} busy={busy || libraryLoading} onStatus={changeStatus} onInspect={inspectCandidate} />)}</div>;

  return <Panel title="查找与读取资源页面" description="同时搜索已配置来源，保留候选与来源证据；核对后再回填登记">
    <div className="discovery-source-picker"><div className="discovery-section-heading"><div><strong>选择搜索来源</strong><p>最多 20 个来源，单个来源失败时仍保留其他结果。</p></div><a className="button text" href="#settings/sources">修改来源 →</a></div><div className="discovery-source-options">{enabled.map(row => {
      const id = String(row.id); const status = health.find(item => String(item.source_id) === id);
      return <div className="discovery-source-option" key={id}><label><input type="checkbox" checked={selectedIds.includes(id)} disabled={busy} onChange={() => toggleSource(id)} /><span><strong>{row.name || id}</strong><small>{sourceKindLabel(row.kind)}</small></span></label><span className={`discovery-health ${status?.ok ? "good" : status ? "bad" : ""}`}>{statusName(status)}{status?.error_code ? ` · ${errorName(status.error_code)}` : ""}</span><Button type="button" tone="text" disabled={!!checking || busy} onClick={() => checkSource(row)}>{checking === id ? "检查中…" : "检查"}</Button></div>;
    })}</div>{!enabled.length ? <p className="muted">还没有启用来源，请先到基础配置添加。</p> : null}</div>
    <form className="discovery-search-bar" onSubmit={event => {event.preventDefault(); search();}}><Field label="作品名称或搜索词"><input value={keyword} maxLength={200} disabled={busy} onChange={event => {invalidateSearch(); setKeyword(event.target.value);}} placeholder="输入正式作品名" /></Field><Button type="submit" disabled={busy || !selectedIds.length || !keyword.trim()}>{busy ? "处理中…" : `搜索 ${selectedIds.length} 个来源`}</Button></form>
    {error ? <Notice><span role="alert">{error}</span></Notice> : null}
    {searchResult ? <section className="discovery-search-results" aria-busy={busy}><div className="discovery-section-heading"><div><h3>本次搜索 · {searchResult.keyword}</h3><p>已读取至第 {searchResult.page} 页，共 {searchItems.length} 条可见候选（原始 {searchResult.items.length} 条）。</p></div><Field label="可转存网盘"><select value={searchDrive} disabled={busy} onChange={event => setSearchDrive(event.target.value)}><option value="all">全部结果</option><option value="transferable">百度或夸克</option><option value="baidu">百度</option><option value="quark">夸克</option><option value="other">其他网盘线索</option></select></Field></div><div className="discovery-source-results" role="status">{searchResult.statuses.map(row => <div key={row.source_id} className={row.ok ? "good" : "bad"}><strong>{sourceName(row, sources)}</strong><span>{statusName(row)}{row.elapsed_ms != null ? ` · ${row.elapsed_ms}ms` : ""}{row.message ? ` · ${errorName(row.message)}` : ""}</span></div>)}</div>{searchItems.length ? renderCards(searchItems) : <p className="muted">没有符合当前网盘筛选的候选。可以切换为“全部结果”查看其他网盘线索。</p>}{searchResult.next_page ? <div className="resource-discovery-more"><Button type="button" tone="secondary" disabled={busy} onClick={() => search(searchResult.next_page)}>加载第 {searchResult.next_page} 页</Button></div> : null}</section> : null}
    <section className="discovery-candidate-library"><div className="discovery-section-heading"><div><h3>已保存候选</h3><p>筛选与翻页只读取本机记录；候选核对后仍需手动保存登记。</p></div><Button type="button" tone="secondary" disabled={libraryLoading || busy} onClick={() => setCandidateRefresh(value => value + 1)}>刷新候选</Button></div><form className="discovery-candidate-filters" onSubmit={event => {event.preventDefault(); filter("search", query.trim());}}><Field label="候选关键词"><input value={query} maxLength={200} onChange={event => setQuery(event.target.value)} placeholder="片名、标签或来源" /></Field><Field label="网盘"><select value={filters.drive} onChange={event => filter("drive", event.target.value)}><option value="">全部网盘</option><option value="transferable">百度或夸克</option><option value="baidu">百度</option><option value="quark">夸克</option><option value="other">其他网盘线索</option></select></Field><Field label="处理状态"><select value={filters.status} onChange={event => filter("status", event.target.value)}><option value="">全部状态</option><option value="new">待核对</option><option value="registered">已登记</option><option value="ignored">已忽略</option></select></Field><Button type="submit" tone="secondary" disabled={busy}>筛选候选</Button></form>{libraryError ? <p className="error-inline" role="alert">{libraryError} 当前显示本页搜索结果；可点击“刷新候选”重试。</p> : null}{libraryLoading ? <p className="muted" role="status">正在读取候选库…</p> : null}{items.length ? renderCards(items) : !libraryLoading ? <p className="muted">没有符合当前筛选的候选。可调整筛选，或搜索更多来源。</p> : null}{total > pageSize ? <div className="form-actions discovery-pagination"><Button type="button" tone="secondary" disabled={candidatePage <= 1 || libraryLoading || busy} onClick={() => setCandidatePage(page => page - 1)}>上一页</Button><span>第 {candidatePage} / {pageCount} 页 · {total} 条</span><Button type="button" tone="secondary" disabled={candidatePage >= pageCount || libraryLoading || busy} onClick={() => setCandidatePage(page => page + 1)}>下一页</Button></div> : null}</section>
    <details className="resource-corrections">
      <summary>读取指定页面或粘贴内容</summary>
      <div className="source-direction">
        <Field label="读取页面使用的来源"><select value={sourceId} disabled={busy} onChange={event => setSourceId(event.target.value)}>{enabled.map(row => <option key={row.id} value={row.id}>{row.name} · {sourceKindLabel(row.kind)}</option>)}</select></Field>
        {source && canInspectSource(source) ? <a className="button secondary" href={source.url} target="_blank" rel="noreferrer">打开来源网站</a> : null}
      </div>
      {source && !canInspectSource(source) ? <p className="muted">{sourceKindLabel(source.kind)}来源不直接读取详情或粘贴解析；请从已保存候选回填登记草稿。</p> : <>
        <div className="source-direction"><Field label={source?.kind === "telegram" ? "频道消息地址" : "具体资源页面地址"}><input type="url" value={url} maxLength={4000} disabled={busy} onChange={event => setUrl(event.target.value)} placeholder="https://…" /></Field><Button type="button" tone="secondary" disabled={busy || !source || !url.trim()} onClick={() => read("inspect", {url})}>读取页面</Button></div>
        {source?.kind === "telegram" ? <p>仅可读取已配置公开频道的具体消息；多个频道请分别添加来源。</p> : <>
          <p>网站受阻时，粘贴已打开页面的正文或 HTML。提取后由你核对，不会自动转存或发送。</p>
          <Field label="页面内容"><textarea rows={5} maxLength={1000000} value={content} disabled={busy} onChange={event => setContent(event.target.value)} /></Field>
          <Button type="button" tone="secondary" disabled={busy || !source || !canParseSource(source) || !content.trim()} onClick={() => read("parse", {url, content})}>提取到登记表单</Button>
        </>}
      </>}
    </details>
  </Panel>;
}
