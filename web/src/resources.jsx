import { notify, useFeedbackError } from "./feedback";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { Button, Empty, Field, ModuleTabs, Notice, Panel, useHashRoute, useModuleSection } from "./ui";
import { buildHashRoute } from "./routes";
import { WorkDetailPage } from "./work-detail";
import { DiscoveryPanel } from "./discovery";
import { AutoSelectionPanel } from "./auto-selection";
import { EngineModal } from "./engine-ui";
import { ResourceCatalogInfo, ResourceTitlePicker } from "./resource-title-picker";
import "./resources-ux.css";

const fresh = () => ({title: "", year: "", season: "", source_page: "", description: "", source_links: [], baidu_save_path: "", quark_save_path: "", baidu_url: "", baidu_pwd: "", quark_url: "", quark_pwd: "", poster_url: ""});
const modes = {watch: "建议持续追更", once: "建议单次转存", review: "更新信息待确认"};
const seriesNames = {ongoing: "连载中", completed: "已完结", unknown: "未明确"};
const RESOURCE_SECTIONS = [["register", "作品登记"], ["auto-selection", "自动选片"], ["discovery", "辅助读取"], ["detail", "作品详情"]];
const NEW_PRESET = "new";
const driveLabel = value => value === "baidu" ? "百度" : value === "quark" ? "夸克" : value || "网盘";
function splitAccessCode(value) {
  if (typeof value !== "string" || !value) return {url: value || "", code: ""};
  try {
    const parsed = new URL(value);
    const code = parsed.searchParams.get("pwd") || "";
    if (!code) return {url: value, code: ""};
    parsed.searchParams.delete("pwd");
    return {url: parsed.toString(), code};
  } catch {
    return {url: value, code: ""};
  }
}
function appendAccessCode(value, code) {
  if (!value || !code.trim()) return value;
  try {
    const parsed = new URL(value);
    parsed.searchParams.set("pwd", code.trim());
    return parsed.toString();
  } catch {
    return value;
  }
}
function newSourceLink(drive = "baidu") {
  return {id: `source-${Date.now()}-${Math.random().toString(16).slice(2)}`, drive, url: "", pwd: "", episodes: ""};
}
function normalizeSourceLinks(row) {
  if (Array.isArray(row?.source_links)) {
    return row.source_links.map((item, index) => ({
      id: item.id || `source-${index}`,
      drive: item.drive === "quark" ? "quark" : "baidu",
      url: splitAccessCode(item.url || item.source_url || item.shareurl || "").url,
      pwd: item.pwd || splitAccessCode(item.url || item.source_url || item.shareurl || "").code,
      episodes: item.episodes || item.episode_filter || "",
    }));
  }
  return ["baidu", "quark"].flatMap(drive => {
    const value = row?.[`${drive}_url`] || "";
    if (!value) return [];
    const split = splitAccessCode(value);
    return [{...newSourceLink(drive), url: split.url, pwd: split.code, episodes: row?.[`${drive}_episodes`] || ""}];
  });
}
function sourceFields(row) {
  const next = {};
  next.source_links = normalizeSourceLinks(row);
  for (const drive of ["baidu", "quark"]) {
    const split = splitAccessCode(row?.[`${drive}_url`] || "");
    next[`${drive}_url`] = split.url;
    next[`${drive}_pwd`] = split.code;
  }
  return next;
}
function associationCandidates(value) {
  if (!value) return [];
  if (Array.isArray(value.source_candidates)) return value.source_candidates;
  if (Array.isArray(value.associations)) return value.associations;
  if (Array.isArray(value.associations?.candidates)) return value.associations.candidates;
  if (value.associations?.selected) return [value.associations.selected];
  return [];
}
function candidateKey(candidate) {
  return candidate.task_key || `${candidate.task_index ?? candidate.index ?? ""}:${candidate.drive || ""}:${candidate.account || ""}:${candidate.save_path || candidate.path || ""}`;
}
function candidateLabel(candidate) {
  const task = candidate.name || candidate.task_name || (candidate.task_index != null ? `任务 #${candidate.task_index}` : "已有任务");
  return [task, driveLabel(candidate.drive), candidate.account, candidate.save_path || candidate.path].filter(Boolean).join(" · ");
}

function Progress({ value }) {
  if (!value) return null;
  return <div className="resource-progress" aria-label="更新信息判断">
    <span className={`status ${value.recommendation === "watch" ? "good" : ""}`}>{modes[value.recommendation]}</span>
    <dl className="resource-facts">
      <div><dt>作品状态</dt><dd>{seriesNames[value.series_status]}</dd></div>
      <div><dt>资源更新至</dt><dd>{value.latest_episode == null ? "未明确" : `第 ${value.latest_episode} 集`}</dd></div>
      <div><dt>总集数</dt><dd>{value.total_episodes == null ? "未明确" : `${value.total_episodes} 集`}</dd></div>
    </dl>
    <p>{value.reason}</p>
    <small>{value.corrected ? "包含人工修正 · " : ""}依据资源说明提取，实际文件完整性尚待核实。</small>
  </div>;
}

function ResourceTableAnalysis({ value }) {
  if (!value) return <span className="muted">未识别</span>;
  const recommendation = modes[value.recommendation] || "更新信息待确认";
  const seriesStatus = seriesNames[value.series_status] || "未明确";
  const reason = value.reason || "暂无识别说明";
  return <div className="resource-table-analysis">
    <div className="resource-table-analysis-line">
      <span className={`status ${value.recommendation === "watch" ? "good" : ""}`}>{recommendation}</span>
      <span>{seriesStatus}</span>
      <span className="resource-info-mark" role="img" title={reason} aria-label={`查看提示：${reason}`}>!</span>
    </div>
  </div>;
}

function ResourceTableSources({ row }) {
  const sourceLinks = Array.isArray(row.source_links) ? row.source_links : [];
  const links = [
    ...(sourceLinks.length ? ["baidu", "quark"].flatMap(drive => {
      const items = sourceLinks.filter(item => item.drive === drive && item.url);
      return items.length ? [<span className="resource-table-source-group" key={drive}>{items.map((item, index) => <a href={item.url} target="_blank" rel="noreferrer" key={`${drive}-${index}`}>{driveLabel(drive)}来源{items.length > 1 ? ` ${index + 1}` : ""}</a>)}</span>] : [];
    }) : [
      row.baidu_url ? <a href={row.baidu_url} target="_blank" rel="noreferrer" key="baidu">百度来源</a> : null,
      row.quark_url ? <a href={row.quark_url} target="_blank" rel="noreferrer" key="quark">夸克来源</a> : null,
    ]),
    row.source_page ? <a href={row.source_page} target="_blank" rel="noreferrer" key="page">来源页面</a> : null,
  ].filter(Boolean);
  return links.length ? <div className="resource-table-sources">{links}</div> : <span className="muted">未记录来源</span>;
}

export function ResourcesPage({ data, run, busy }) {
  const route = useHashRoute();
  const [section, selectSection] = useModuleSection("resources", RESOURCE_SECTIONS);
  const [deleting, setDeleting] = useState(false);
  const navigate = value => { window.location.hash = value; window.scrollTo(0, 0); };
  useEffect(() => {
    if (route.module === "resources" && route.section === "records") {
      window.location.hash = buildHashRoute("resources", "register", route.params);
    }
  }, [route]);
  return <>
    <ModuleTabs module="resources" items={RESOURCE_SECTIONS} value={section} onChange={selectSection} busy={busy || deleting} />
    {section === "detail" ? <WorkDetailPage data={data} workKey={route.params.get("work_key") || ""} resourceId={route.params.get("resource_id") || ""} navigate={navigate} busy={busy} /> : null}
    <div hidden={section === "detail"}><ResourceWorkspace data={data} run={run} busy={busy} route={route} deleting={deleting} setDeleting={setDeleting} /></div>
  </>;
}

function ResourceWorkspace({ data, run, busy, route, deleting, setDeleting }) {
  const [section, selectSection] = useModuleSection("resources", RESOURCE_SECTIONS);
  const scopedWorkKey = route.params.get("work_key") || "";
  const scopedResourceId = route.params.get("resource_id") || "";
  const resourceHref = (module, section, row = {}) => buildHashRoute(module, section, {work_key: row.work_key, resource_id: row.resource_id || row.id});
  const [form, setForm] = useState(fresh);
  const [registerOpen, setRegisterOpen] = useState(false);
  const [formWorkKey, setFormWorkKey] = useState("");
  const formMismatch = Boolean(scopedWorkKey && (formWorkKey !== scopedWorkKey
    || (scopedResourceId && String(form.id) !== scopedResourceId)));
  const [correction, setCorrection] = useState({});
  const [preview, setPreview] = useState(null);
  const [listing, setListing] = useState({items: [], total: 0, page: 1, page_size: 20});
  const [error, setError] = useFeedbackError();
  const [plan, setPlan] = useState(null);
  const [registerStep, setRegisterStep] = useState(1);
  const [catalogInfo, setCatalogInfo] = useState(null);
  const [prefilling, setPrefilling] = useState(false);
  const [prefillError, setPrefillError] = useFeedbackError();
  const [preset, setPreset] = useState("");
  const [prefillTitle, setPrefillTitle] = useState("");
  const [prefillUndo, setPrefillUndo] = useState(null);
  const [savedResource, setSavedResource] = useState(null);
  const [selectedAssociation, setSelectedAssociation] = useState("");
  const selectionRequest = useRef(0);
  const planRef = useRef(null);
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [listingLoading, setListingLoading] = useState(true);
  const [remove, setRemove] = useState(null);
  const [deleteError, setDeleteError] = useState("");
  const deleteRequest = useRef(false);
  const listRequest = useRef(0);
  const prefilledContext = useRef("");
  const mounted = useRef(true);
  const sources = (data.settings.resource_sources || []).filter(item => item.enabled);
  const reload = useCallback(async () => {
    const request = ++listRequest.current;
    setListingLoading(true);
    try {
      const association = scopedWorkKey ? await api(`work-associations?${new URLSearchParams({work_key: scopedWorkKey})}`) : null;
      if (association && (association.work_key !== scopedWorkKey || !Array.isArray(association.resources))) throw new Error("作品关联不一致，请返回作品详情重新读取");
      const result = association ? {items: association.resources.map(row => ({...row, work_key: association.work_key, display_title: association.formal_title || row.title, updated_at: row.updated_at || null})), total: association.resources.length, page: 1, page_size: Math.max(1, association.resources.length)}
        : await api(`resources?${new URLSearchParams({page: String(page), search})}`);
      if (!mounted.current || request !== listRequest.current) return;
      const lastPage = Math.max(1, Math.ceil(result.total / result.page_size));
      if (page > lastPage) { setPage(lastPage); return; }
      setListing({...result, scope: scopedWorkKey}); setError("");
    }
    catch (error) { if (mounted.current && request === listRequest.current) setError(error.message); }
    finally { if (mounted.current && request === listRequest.current) setListingLoading(false); }
  }, [page, search, scopedWorkKey]);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; listRequest.current += 1; selectionRequest.current++; }; }, []);
  useEffect(() => { if (section !== "detail") reload(); return () => { listRequest.current += 1; }; }, [reload, section]);
  useEffect(() => { if (section !== "register") setRegisterOpen(false); }, [section]);
  useEffect(() => { if (plan) planRef.current?.scrollIntoView({block: "start"}); }, [plan]);
  useEffect(() => {
    if (!scopedWorkKey || !scopedResourceId) { prefilledContext.current = ""; return; }
    if (section !== "register" || listingLoading || listing.scope !== scopedWorkKey) return;
    const context = `${scopedWorkKey}:${scopedResourceId}`;
    if (prefilledContext.current === context) return;
    const selected = listing.items.find(row => String(row.id) === scopedResourceId && row.work_key === scopedWorkKey);
    if (selected) { prefilledContext.current = context; edit(selected, false); }
    else setError("当前登记记录已移除或不属于此作品，请返回作品详情核对。");
  }, [section, scopedWorkKey, scopedResourceId, listing, listingLoading]);
  function clearSelection() {
    selectionRequest.current++; setCatalogInfo(null); setPrefilling(false); setPrefillError(""); setPreset(""); setSelectedAssociation("");
    setPrefillTitle(""); setPrefillUndo(null); setSavedResource(null);
  }
  const update = (key, value) => {
    if (key === "title" || prefilling) clearSelection();
    setForm(previous => ({...previous, [key]: value})); setPreview(null); setPlan(null);
    setPrefillUndo(null); setSavedResource(null);
  };
  function updateSourceLink(index, key, value) {
    setForm(previous => ({...previous, source_links: previous.source_links.map((item, itemIndex) => itemIndex === index ? {...item, [key]: value} : item)}));
    setPlan(null); setSavedResource(null);
  }
  function addSourceLink(drive = "baidu") {
    setForm(previous => ({...previous, source_links: [...previous.source_links, newSourceLink(drive)]}));
    setPlan(null); setSavedResource(null);
  }
  function removeSourceLink(index) {
    setForm(previous => ({...previous, source_links: previous.source_links.filter((_, itemIndex) => itemIndex !== index)}));
    setPlan(null); setSavedResource(null);
  }
  function updateCorrection(key, value) {
    if (prefilling) clearSelection();
    setCorrection(previous => ({...previous, [key]: value}));
    setPreview(null); setPlan(null); setPrefillUndo(null); setSavedResource(null);
  }
  function newRegistration(sameTitle = false) {
    setRegisterOpen(true);
    if (scopedWorkKey) { prefilledContext.current = ""; window.location.hash = "resources/register"; }
    if (sameTitle) {
      selectionRequest.current++;
      setPrefilling(false); setPrefillError(""); setPrefillTitle(""); setPreset(NEW_PRESET);
      setPrefillUndo(null); setSavedResource(null);
    } else clearSelection();
    setForm({...fresh(), title: sameTitle ? form.title : ""}); setFormWorkKey(""); setCorrection({}); setPreview(null); setPlan(null); setRegisterStep(1);
  }
  function applyPreset(row, title) {
    const next = fresh();
    for (const key of Object.keys(next)) next[key] = row[key] ?? "";
    Object.assign(next, sourceFields(row));
    setForm({...next, title, id: row.id}); setFormWorkKey(row.work_key || ""); setCorrection(row.corrections || {});
    setPreview(row.analysis || null); setPlan(null); setPreset(String(row.id));
    setSavedResource(null); setRegisterStep(1);
    if (scopedWorkKey && row.work_key && row.work_key !== scopedWorkKey) {
      prefilledContext.current = `${row.work_key}:${row.id}`;
      window.location.hash = buildHashRoute("resources", "register", {work_key: row.work_key, resource_id: row.id});
    }
  }
  async function selectTitle(title) {
    const request = ++selectionRequest.current;
    const previous = {form, formWorkKey, correction, preview, catalogInfo, preset, savedResource};
    setPrefillTitle(title); setPrefillError(""); setPrefilling(true);
    try {
      const result = await api(`resources/prefill?${new URLSearchParams({title})}`);
      if (!mounted.current || request !== selectionRequest.current) return;
      if (result.title !== title || !Array.isArray(result.records) || !Array.isArray(result.folders)
        || result.records.some(row => !Number.isSafeInteger(row.id) || row.id < 1)) {
        throw new Error("作品资料返回的片名或格式不正确，请重新选择");
      }
      setForm({...fresh(), title}); setFormWorkKey(""); setCorrection({}); setPreview(null); setPlan(null);
      setCatalogInfo(result); setPreset(""); setSavedResource(null); setPrefillUndo(previous); setSelectedAssociation("");
      const allCandidates = associationCandidates(result).filter(Boolean);
      const candidates = allCandidates.filter(item => item.needs_review !== true);
      if (result.records.length === 1) applyPreset(result.records[0], title);
      // Candidate ambiguity is scoped to one drive. A unique, trusted
      // candidate on each drive can safely fill its own source fields even
      // when the other drive still needs a manual choice. A single candidate
      // keeps the previous behavior and records the explicit association for
      // the save/link-task step.
      const byDrive = new Map();
      for (const candidate of allCandidates) {
        const drive = candidate.drive;
        if (!drive) continue;
        const group = byDrive.get(drive) || [];
        group.push(candidate);
        byDrive.set(drive, group);
      }
      const uniqueTrusted = [];
      for (const group of byDrive.values()) {
        if (group.length === 1 && group[0].needs_review !== true) uniqueTrusted.push(group[0]);
      }
      if (allCandidates.length === 1 && candidates.length === 1) {
        setSelectedAssociation(candidateKey(candidates[0]));
        applyAssociation(candidates[0], title);
      } else {
        for (const candidate of uniqueTrusted) applyAssociation(candidate, title);
      }
    } catch (failure) {
      if (mounted.current && request === selectionRequest.current) setPrefillError(failure.message);
    } finally {
      if (mounted.current && request === selectionRequest.current) setPrefilling(false);
    }
  }
  function undoPrefill() {
    if (!prefillUndo) return;
    const previous = prefillUndo;
    clearSelection();
    setForm(previous.form); setFormWorkKey(previous.formWorkKey); setCorrection(previous.correction); setPreview(previous.preview);
    if (scopedWorkKey && previous.formWorkKey && previous.form.id) {
      prefilledContext.current = `${previous.formWorkKey}:${previous.form.id}`;
      window.location.hash = buildHashRoute("resources", "register", {work_key: previous.formWorkKey, resource_id: previous.form.id});
    }
    setCatalogInfo(previous.catalogInfo); setPreset(previous.preset); setSavedResource(previous.savedResource); setPlan(null);
  }
  function selectPreset(identifier) {
    if (identifier === NEW_PRESET) { newRegistration(true); return; }
    setPreset(identifier);
    const row = catalogInfo?.records.find(item => String(item.id) === identifier);
    if (row) applyPreset(row, catalogInfo.title);
  }
  function applyAssociation(candidate, title = form.title) {
    if (!candidate) return;
    const source = splitAccessCode(candidate.source_url || candidate.shareurl || "");
    setForm(previous => {
      const links = previous.source_links || [];
      const candidateDrive = candidate.drive === "quark" ? "quark" : "baidu";
      const nextLink = {...newSourceLink(candidateDrive), url: source.url, pwd: source.code,
        episodes: candidate.episodes || candidate.episode_filter || ""};
      const sameDrive = links.findIndex(item => item.drive === candidateDrive && !item.url);
      const sourceLinks = sameDrive >= 0 ? links.map((item, index) => index === sameDrive ? {...item, ...nextLink, id: item.id} : item) : [...links, nextLink];
      return {...previous, title, source_links: sourceLinks,
        ...(candidate.source_url || candidate.shareurl ? {baidu_url: candidate.drive === "baidu" ? source.url : previous.baidu_url} : {}),
        ...(candidate.source_url || candidate.shareurl ? {quark_url: candidate.drive === "quark" ? source.url : previous.quark_url} : {}),
        ...(candidate.source_url || candidate.shareurl ? {[candidate.drive === "baidu" ? "baidu_pwd" : "quark_pwd"]: source.code} : {}),
      };
    });
  }
  function chooseAssociation(value) {
    setSelectedAssociation(value);
    const candidate = associationCandidates(catalogInfo).find(item => candidateKey(item) === value);
    if (candidate) applyAssociation(candidate, catalogInfo.title || form.title);
  }
  const corrections = () => Object.fromEntries(Object.entries(correction).filter(([,value]) => value !== "" && value != null).map(([key,value]) => [key, key === "series_status" ? value : Number(value)]));
  const payload = () => {
    const value = {...form, year: form.year === "" ? null : Number(form.year), season: form.season === "" ? null : Number(form.season), corrections: corrections()};
    value.source_links = (value.source_links || []).filter(item => item.url.trim()).map(item => ({
      drive: item.drive === "quark" ? "quark" : "baidu",
      url: appendAccessCode(item.url.trim(), item.pwd || ""),
      episodes: String(item.episodes || "").trim(),
    }));
    for (const drive of ["baidu", "quark"]) {
      const first = value.source_links.find(item => item.drive === drive);
      value[`${drive}_url`] = first?.url || "";
    }
    delete value.baidu_pwd; delete value.quark_pwd;
    return value;
  };
  function edit(row, scroll = true) {
    setRegisterOpen(true);
    clearSelection();
    const next = fresh();
    for (const key of Object.keys(next)) next[key] = row[key] ?? "";
    Object.assign(next, sourceFields(row));
    next.title = row.display_title || row.title || "";
    setForm({...next, id: row.id}); setFormWorkKey(row.work_key || scopedWorkKey); setCorrection(row.corrections || {}); setPreview(row.analysis); setPlan(null); setRegisterStep(1);
    if (scopedWorkKey) {
      const targetWorkKey = row.work_key || scopedWorkKey;
      prefilledContext.current = `${targetWorkKey}:${row.id}`;
      window.location.hash = buildHashRoute("resources", "register", {work_key: targetWorkKey, resource_id: row.id});
    } else selectSection("register");
    if (scroll) window.scrollTo(0, 0);
  }
  async function save(event) {
    event.preventDefault();
    if (formMismatch) { setError("登记资料与当前作品不一致，请重新选择后再保存"); return; }
    if (prefilling || (catalogInfo?.records.length > 1 && !preset)) return;
    const selected = selectedAssociation ? associationCandidates(catalogInfo).find(item => candidateKey(item) === selectedAssociation) : null;
    const result = await run(() => api("resources", payload()), "");
    if (result) {
      if (selected && (selected.index ?? selected.task_index) != null && selected.task_key) {
        await run(() => api("resources/link-task", {resource_id: result.id,
          task_index: selected.index ?? selected.task_index, task_key: selected.task_key}),
        "已保存作品，并关联现有转存任务");
      }
      const transfer = await run(() => api("resources/submit", {id: result.id}), "已自动生成并执行转存任务");
      if (transfer) {
        const view = {...transfer, work_key: result.work_key, resource_id: result.id,
          title: result.display_title || result.title};
        setPlan(view);
        const failed = Boolean(transfer.blocked?.length) || (transfer.results || []).some(row => ["failed", "unknown", "review", "blocked"].includes(row.status));
        notify(failed ? "登记已保存，但部分转存需要核对" : "登记已保存，转存任务已处理", failed ? "error" : "success");
      }
      setSavedResource(result); setRegisterOpen(false); selectSection("register"); await reload();
    }
  }
  async function analyze() {
    const result = await run(() => api("resources/analyze", {description: form.description, corrections: corrections()}), "");
    setPreview(result);
  }
  async function draft(row) {
    setPlan(null);
    const result = await run(() => api("resources/plan", {id: row.id}), "");
    if (result) { setRegisterOpen(false); selectSection("register"); setPlan({...result, work_key: row.work_key, resource_id: row.id, title: row.display_title || row.title}); }
  }
  async function submit() {
    if (!plan || (scopedWorkKey && plan.work_key !== scopedWorkKey)) { setError("转存计划不属于当前作品，请重新准备计划"); return; }
    const result = await run(() => api("resources/submit", {id: plan.resource_id}), "");
    if (result) {
      setPlan({...result, work_key: plan.work_key, resource_id: plan.resource_id, title: plan.title});
      const needsReview = (result.results || []).some(row => ["failed", "unknown", "review", "blocked"].includes(row.status));
      notify(needsReview ? "部分网盘转存失败或结果待核对，请查看各盘详情" : "转存请求已处理，请核对各网盘结果", needsReview ? "error" : "success");
    }
  }
  function closeDelete() {
    if (deleteRequest.current) return;
    setRemove(null); setDeleteError("");
  }
  async function deleteSelected() {
    if (!remove || busy || deleteRequest.current) return;
    const target = remove;
    deleteRequest.current = true; setDeleting(true); setDeleteError("");
    listRequest.current += 1;
    let confirmed = false;
    try {
      const result = await run(async () => {
        try {
          const response = await api("resources/delete", {id: target.id});
          if (response.deleted !== true || response.id !== target.id) throw new Error("删除结果未确认，请刷新列表后核对");
          confirmed = true;
          return response;
        } catch (failure) {
          if (mounted.current) setDeleteError(failure.message);
          throw failure;
        }
      }, "已删除登记作品");
      if (!confirmed || !mounted.current) return;
      listRequest.current += 1;
      setListing(previous => ({...previous, items: previous.items.filter(row => row.id !== target.id), total: Math.max(0, previous.total - 1)}));
      if (form.id === target.id) { clearSelection(); setForm(fresh()); setCorrection({}); setPreview(null); }
      setPlan(previous => previous?.resource_id === target.id ? null : previous);
      setRemove(null); setDeleteError("");
      const nextPage = Math.max(1, Math.min(page, Math.ceil((listing.total - 1) / listing.page_size)));
      if (nextPage !== page) setPage(nextPage); else await reload();
      if (!result) notify("登记记录已删除，其他页面状态未能刷新，请重新加载页面", "error");
    } finally {
      deleteRequest.current = false;
      if (mounted.current) setDeleting(false);
    }
  }
  function acceptCandidate(candidate) {
    clearSelection();
    const next = fresh();
    for (const key of Object.keys(next)) next[key] = candidate[key] ?? "";
    setForm(next); setFormWorkKey(""); setCorrection({}); setPreview(candidate.analysis || null); setPlan(null); setRegisterStep(1);
    if (scopedWorkKey) window.location.hash = "resources/register";
    else selectSection("register");
    setRegisterOpen(true);
    window.scrollTo(0, 0);
  }
  function searchRecords(value) {
    const next = value.trim();
    setQuery(value);
    if (next === search && page === 1) { reload(); return; }
    listRequest.current += 1;
    setListingLoading(true); setError(""); setPage(1); setSearch(next);
  }
  return <>
    {section === "register" && formMismatch ? <Panel title="选择当前作品的登记资料"><Empty title="当前尚未选择可编辑的登记" description="请从这部作品的登记记录进入编辑，或开始新的登记。当前不会编辑其他作品的资料。返回原作品可继续尚未保存的草稿。" action={<div className="resource-actions"><a className="button secondary" href={buildHashRoute("resources", "register", {work_key: scopedWorkKey})}>查看本作品登记</a><Button tone="secondary" onClick={() => newRegistration()}>开始新的登记</Button></div>} /></Panel> : null}
    {registerOpen ? <EngineModal title={form.id ? `修正登记作品 #${form.id}` : "新增登记作品"} wide onClose={() => setRegisterOpen(false)}><section className="resource-register-modal" hidden={section !== "register" || formMismatch}>
    <Panel title={form.id ? `编辑已登记作品 #${form.id}` : "登记作品与来源链接"} description="填写来源和目标目录后，保存时会按来源与集数生成转存任务" action={form.title ? <Button tone="secondary" disabled={busy || prefilling} onClick={() => newRegistration()}>登记其他作品</Button> : null}>
      <form className="resource-registration-form" onSubmit={save}>
        <div className="resource-wizard-steps" aria-label="登记步骤">
          {["作品信息", "更新信息", "转存来源"].map((label, index) => <button key={label} type="button" className={registerStep === index + 1 ? "active" : registerStep > index + 1 ? "done" : ""} onClick={() => setRegisterStep(index + 1)} disabled={busy || prefilling || (index > 0 && !form.title.trim()) || (index > 1 && !form.description.trim())}><span>{index + 1}</span>{label}</button>)}
        </div>
        {form.id ? <div className="resource-edit-context">
          <div><strong>正在编辑已有登记 #{form.id}</strong><p>保存会更新这条登记的资料。登记新一季或另一来源时，请先新增同名登记。</p></div>
          <Button type="button" tone="secondary" disabled={busy || prefilling} onClick={() => newRegistration(true)}>新增同名登记</Button>
        </div> : preset === NEW_PRESET ? <div className="resource-edit-context resource-new-context" role="status"><div><strong>新增《{form.title}》的登记资料</strong><p>填写这次的年份、季数和转存来源；相同作品与相同来源仍会合并到已有登记。</p></div></div> : null}
        <fieldset className="resource-form-group" hidden={registerStep !== 1} disabled={busy}>
        <legend>1 · 作品信息</legend>
        <div className="form-grid resource-identification-grid">
          <Field label="正式作品名称" hint="点击显示所有已有片名，输入可筛选；选中后自动回填已有资料"><ResourceTitlePicker value={form.title} disabled={busy}
            onChange={value => update("title", value)} onSelect={selectTitle} /></Field>
          <Field label="年份" hint="登记持续追更时需要，用于区分同名作品"><input type="number" min="1800" max="2200" value={form.year} onChange={e => update("year", e.target.value)} /></Field>
          <Field label="季数" hint="没有分季时填写 1"><input type="number" min="1" value={form.season} onChange={e => update("season", e.target.value)} /></Field>
        </div>
        {prefilling ? <p className="muted resource-prefill-status" role="status">正在读取《{prefillTitle}》的已有资料，当前输入暂时保留…</p> : null}
        {prefillError ? <div className="error-inline resource-prefill-status" role="alert"><span>《{prefillTitle}》的资料未能回填，已保留当前输入。{prefillError}</span><Button type="button" tone="text" disabled={busy || prefilling || !prefillTitle.trim()} onClick={() => selectTitle(prefillTitle)}>重新读取作品资料</Button></div> : null}
        {catalogInfo ? <div className="resource-prefill-summary">
          {associationCandidates(catalogInfo).length ? <Field label="选择已有转存任务（可选）" hint={associationCandidates(catalogInfo).length === 1 && associationCandidates(catalogInfo)[0].needs_review !== true ? "已按唯一精确候选回填；也可以改为手动填写" : "每个网盘仅自动回填唯一可信任务；同盘多个或待核对候选需明确选择"}>
            <select value={selectedAssociation} disabled={busy || prefilling} onChange={event => chooseAssociation(event.target.value)}>
              <option value="">手动填写来源</option>
              {associationCandidates(catalogInfo).map(candidate => <option key={candidateKey(candidate)} value={candidateKey(candidate)}>{candidateLabel(candidate)}{candidate.needs_review ? " · 需要核对" : ""}</option>)}
            </select>
          </Field> : null}
          {catalogInfo.records.length > 1 ? <Field label="选择回填已有登记，或新增同名登记" hint="回填后保存会更新选中的登记；新季数或新来源可选择新增">
            <select value={preset} disabled={busy || prefilling} onChange={event => selectPreset(event.target.value)}>
              <option value="" disabled>请选择一份已登记资料</option>
              <option value={NEW_PRESET}>新增同名登记 · 填写新季数或新来源</option>
              {catalogInfo.records.map(row => <option key={row.id} value={row.id}>{row.year || "年份未填"} · {row.season ? `第 ${row.season} 季` : "季数未填"} · {row.baidu_url && row.quark_url ? "百度 + 夸克" : row.baidu_url ? "百度" : "夸克"} · 登记 #{row.id}</option>)}
            </select>
          </Field> : null}
          {selectedAssociation ? <p className="resource-prefill-note" role="status">已回填已有转存任务的来源与保存位置；保存前仍请核对当前任务。</p> : null}
          {associationCandidates(catalogInfo).some(item => item.needs_review) ? <p className="resource-group-help" role="status">存在多个或未完全核对的转存候选。系统保留手动入口，不会静默绑定。</p> : null}
          {preset && preset !== NEW_PRESET ? <p className="resource-prefill-note" role="status">已回填登记 #{preset}，来源链接沿用这份登记；保存将更新该记录。</p>
            : !catalogInfo.records.length ? <p className="resource-prefill-note">已选中仓库正式片名。尚无已登记的来源资料，请补充转存来源、年份、季数和更新说明。</p> : null}
          {prefillUndo ? <Button type="button" tone="text" disabled={busy || prefilling} onClick={undoPrefill}>撤销本次回填，恢复之前的输入</Button> : null}
          <ResourceCatalogInfo value={catalogInfo} />
        </div> : null}
        </fieldset>
        <fieldset className="resource-form-group" hidden={registerStep !== 2} disabled={busy}>
        <legend>2 · 更新信息</legend>
        <Field label="更新说明" hint="例如：1080p，连载中，共24集，更新至第8集。持续更新请写“连载中”，未知总集数可先不填写。"><textarea required rows={4} maxLength={20000} value={form.description} onChange={e => update("description", e.target.value)} /></Field>
        <details className="resource-corrections">
          <summary>修正识别结果（可选）</summary>
          <p>留空按资源说明识别；修正后仍保留原文。</p>
          <div className="form-grid">
            <Field label="修正作品状态"><select value={correction.series_status || ""} onChange={e => updateCorrection("series_status", e.target.value)}><option value="">按原文识别</option><option value="ongoing">连载中</option><option value="completed">已完结</option><option value="unknown">未明确</option></select></Field>
            <Field label="修正资源集数"><input type="number" min="0" max="100000" value={correction.latest_episode ?? ""} onChange={e => updateCorrection("latest_episode", e.target.value)} /></Field>
            <Field label="修正总集数"><input type="number" min="1" max="100000" value={correction.total_episodes ?? ""} onChange={e => updateCorrection("total_episodes", e.target.value)} /></Field>
          </div>
        </details>
        <Button type="button" tone="secondary" onClick={analyze} disabled={busy || prefilling || !form.description.trim()}>识别更新信息</Button>
        <Progress value={preview} />
        </fieldset>
        <fieldset className="resource-form-group" hidden={registerStep !== 3} disabled={busy}>
        <legend>3 · 转存来源</legend>
        <p className="resource-group-help">同一个网盘可以添加多个来源。系统会按顺序尝试来源，并只提交目标目录中尚未保存的集数。来源文件名不需要填写。</p>
        <div className="resource-source-links">
          {form.source_links.map((source, index) => <div className="resource-source-link" key={source.id || index}>
            <Field label="网盘"><select value={source.drive} onChange={e => updateSourceLink(index, "drive", e.target.value)}><option value="baidu">百度网盘</option><option value="quark">夸克网盘</option></select></Field>
            <Field label="转存来源链接" hint="填写分享链接"><input type="url" value={source.url} onChange={e => updateSourceLink(index, "url", e.target.value)} /></Field>
            <Field label="提取码（可选）" hint="没有提取码可以留空"><input type="text" inputMode="text" autoComplete="off" value={source.pwd} maxLength={128} onChange={e => updateSourceLink(index, "pwd", e.target.value)} /></Field>
            <Field label="需要转存的集数（可选）" hint="例如 1-12, 15；留空表示来源中的未保存集数"><input type="text" inputMode="text" value={source.episodes} maxLength={500} placeholder="例如 1-12, 15" onChange={e => updateSourceLink(index, "episodes", e.target.value)} /></Field>
            <Button type="button" tone="text" disabled={busy || prefilling} onClick={() => removeSourceLink(index)}>删除此来源</Button>
          </div>)}
        </div>
        <div className="resource-source-actions"><Button type="button" tone="secondary" disabled={busy || prefilling} onClick={() => addSourceLink("baidu")}>添加百度来源</Button><Button type="button" tone="secondary" disabled={busy || prefilling} onClick={() => addSourceLink("quark")}>添加夸克来源</Button></div>
        {!form.source_links.length ? <p className="muted">尚未添加来源，请至少添加一个网盘来源链接。</p> : null}
        <div className="resource-destination-grid">
          <Field label="百度目标目录" hint="填写自己网盘中用于保存这部作品的目录路径"><input type="text" value={form.baidu_save_path} maxLength={1000} placeholder="例如 /影视/折月亮" onChange={e => update("baidu_save_path", e.target.value)} /></Field>
          <Field label="夸克目标目录" hint="填写自己网盘中用于保存这部作品的目录路径"><input type="text" value={form.quark_save_path} maxLength={1000} placeholder="例如 /影视/折月亮" onChange={e => update("quark_save_path", e.target.value)} /></Field>
        </div>
        <details className="resource-extra-details">
          <summary>补充来源页面与海报（可选）</summary>
          <div className="form-grid">
            <Field label="资源来源页面" hint="填写找到资源的具体页面，可留空"><input type="url" value={form.source_page} onChange={e => update("source_page", e.target.value)} /></Field>
            <Field label="海报地址（可选）" hint="保留来源页面的海报地址；当前群消息仍只发送文字"><input type="url" value={form.poster_url} onChange={e => update("poster_url", e.target.value)} /></Field>
          </div>
        </details>
        </fieldset>
        <div className="form-actions resource-save-actions">
          {registerStep > 1 ? <Button type="button" tone="secondary" disabled={busy || prefilling} onClick={() => setRegisterStep(value => value - 1)}>上一步</Button> : null}
          {registerStep < 3 ? <Button type="button" disabled={busy || prefilling} onClick={() => { if (registerStep === 1 && !form.title.trim()) { setError("请先填写正式作品名称"); return; } if (registerStep === 2 && !form.description.trim()) { setError("请先填写更新说明"); return; } setError(""); setRegisterStep(value => value + 1); }}>下一步：{registerStep === 1 ? "更新信息" : "转存来源"}</Button> : <Button type="submit" disabled={busy || prefilling || Boolean(catalogInfo?.records.length > 1 && !preset)}>{form.id ? "保存这条登记的修改" : "保存作品与链接"}</Button>}
          <Button type="button" tone="secondary" disabled={busy || prefilling} onClick={() => setRegisterOpen(false)}>返回作品列表</Button>
        </div>
        {catalogInfo?.records.length > 1 && !preset ? <p className="resource-group-help">请先选择要更新的登记，或选择“新增同名登记”。</p> : null}
        {savedResource ? <div className="resource-saved-next">
          <div role="status"><strong>《{savedResource.display_title || savedResource.title}》已保存</strong><p>已按来源、目标目录和集数筛选登记，并自动生成转存任务。</p></div>
          <div className="resource-actions"><a className="button secondary" href={resourceHref("resources", "detail", savedResource)}>作品详情</a></div>
        </div> : <p className="resource-save-hint">保存后会按来源、目标目录和集数筛选生成转存任务。</p>}
      </form>
    </Panel>
    </section></EngineModal> : null}
    <section className="module-pane" hidden={section !== "register" || registerOpen}>
      <Panel title="作品登记" description={`${search ? "搜索结果" : "共"} ${listing.total} 条 · 相同作品和来源链接再次保存时更新已有记录`} action={<div className="inline-actions"><Button onClick={() => newRegistration()}>新增登记</Button><Button tone="secondary" onClick={reload} disabled={busy || deleting || listingLoading}>刷新记录</Button></div>}>
      {!scopedWorkKey ? <form className="resource-record-search" role="search" aria-label="搜索已登记作品" onSubmit={event => { event.preventDefault(); searchRecords(query); }}>
        <Field label="按片名查找" hint="支持当前正式片名和登记时的片名"><input type="search" maxLength={200} placeholder="输入作品名称" value={query} disabled={busy || deleting} onChange={event => setQuery(event.target.value)} /></Field>
        <Button type="submit" tone="secondary" disabled={busy || deleting}>搜索</Button>
        {query || search ? <Button type="button" tone="text" disabled={busy || deleting} onClick={() => searchRecords("")}>清空搜索</Button> : null}
      </form> : null}
      {search ? <p className="resource-search-summary">当前筛选：{search}</p> : null}
      {listingLoading ? <p className="muted" role="status">正在读取已登记作品…</p> : null}
      {error ? <div className="error-inline resource-list-error" role="alert">{error}<Button type="button" tone="text" disabled={busy || deleting || listingLoading} onClick={reload}>重新读取</Button></div> : null}
      {!listing.items.length ? !listingLoading && !error ? <Empty title={search ? "没有找到匹配的登记" : "还没有登记作品"} description={search ? "换一个片名试试，也可以清空搜索查看全部登记。" : "填写片名、来源链接和目标目录后保存登记，系统会生成转存任务。"} action={search ? <Button tone="secondary" onClick={() => searchRecords("")}>清空搜索</Button> : <Button onClick={() => newRegistration()}>新增登记</Button>} /> : null : <div className="resource-table-scroll" aria-busy={listingLoading}>
        <table className="resource-record-table">
          <thead><tr><th scope="col">作品</th><th scope="col">年份 / 季数</th><th scope="col">作品状态</th><th scope="col">资源更新至</th><th scope="col">总集数</th><th scope="col">更新说明</th><th scope="col">转存来源</th><th scope="col">最近记录</th><th scope="col">操作</th></tr></thead>
          <tbody>{listing.items.map(row => {
            const analysis = row.analysis || {};
            return <tr key={row.id}>
              <td className="resource-record-title"><strong>{row.display_title || row.title}</strong>{row.display_title && row.display_title !== row.title ? <small className="muted">登记时片名：{row.title}</small> : null}{row.title_error ? <span className="resource-info-mark resource-info-mark-error" role="img" title={`正式片名暂时无法核对：${row.title_error}`} aria-label={`正式片名暂时无法核对：${row.title_error}`}>!</span> : null}<small>登记 #{row.id}</small></td>
              <td>{row.year || row.season ? <>{row.year || "年份未填"}{row.season ? ` · 第${row.season}季` : ""}</> : <span className="muted">年份与季数未填写</span>}</td>
              <td><ResourceTableAnalysis value={row.analysis} /></td>
              <td>{analysis.latest_episode == null ? <span className="muted">未明确</span> : `第 ${analysis.latest_episode} 集`}</td>
              <td>{analysis.total_episodes == null ? <span className="muted">未明确</span> : `${analysis.total_episodes} 集`}</td>
              <td className="resource-record-description" title={row.description || "暂无更新说明"}>{row.description || <span className="muted">暂无更新说明</span>}</td>
              <td><ResourceTableSources row={row} /></td>
              <td className="resource-record-updated">{row.updated_at ? new Date(row.updated_at).toLocaleString("zh-CN", { hour12: false }) : <span className="muted">暂无时间记录</span>}</td>
              <td><div className="resource-record-actions"><a className="button text" href={resourceHref("resources", "detail", row)}>详情</a><Button tone="secondary" disabled={busy || deleting || listingLoading} onClick={() => edit(row)}>编辑</Button><Button tone="danger" disabled={busy || deleting || listingLoading} onClick={() => { setRemove(row); setDeleteError(""); }} aria-label={`删除已登记作品${row.display_title || row.title}`}>删除</Button></div></td>
            </tr>;
          })}</tbody>
        </table>
      </div>}
      {listing.total > listing.page_size ? <div className="form-actions"><Button tone="secondary" disabled={page === 1 || busy || deleting || listingLoading} onClick={() => setPage(page-1)}>上一页</Button><span>第 {page} / {Math.max(1, Math.ceil(listing.total / listing.page_size))} 页</span><Button tone="secondary" disabled={page*listing.page_size >= listing.total || busy || deleting || listingLoading} onClick={() => setPage(page+1)}>下一页</Button></div> : null}
    </Panel>
    {plan && (!scopedWorkKey || plan.work_key === scopedWorkKey) ? <div ref={planRef}><Panel title={`《${plan.title}》转存计划与结果`} description={`${modes[plan.mode]} · ${plan.reason}`}>
      <Notice>{plan.results ? "以下记录表示引擎对请求的响应。请在转存管理核实文件；提交成功不代表文件已经保存完成。" : "检查账号和保存位置后，点击提交。仓库必须完成同步；已有作品或相近名称会先要求核对。"}</Notice>
      {plan.results?.map(item => <article className="resource-card" key={item.drive}><h3>{item.drive === "baidu" ? "百度网盘" : "夸克网盘"} · {{submitted: "已提交，待核实文件", running: "执行中", existing: "仓库已有，已跳过", blocked: "暂不能提交", review: "需要核对", unknown: "结果不明，请勿重复操作", reserved: "提交处理中，请核对", failed: "提交失败"}[item.status] || item.status}</h3><p>{item.reason}</p><small>{item.scheduled ? "已登记定时任务" : "未登记定时任务"}{item.path ? ` · ${item.path}` : ""}{item.source_index ? ` · 使用第 ${item.source_index} 个来源` : ""}</small>{item.source_results?.length > 1 ? <ul>{item.source_results.map(source => <li key={source.source_index}>来源 {source.source_index}：{source.status}{source.requested_episodes?.length ? `，提交第 ${source.requested_episodes.join("、")} 集` : ""}{source.reason ? `，${source.reason}` : ""}</li>)}</ul> : null}</article>)}
      {plan.followups?.map(item => <p key={item.drive}>{item.drive === "baidu" ? "百度" : "夸克"}追更管理：{item.registered ? "已登记，可查看更新记录与完结归档" : item.reason}</p>)}
      {plan.skipped_sources?.map(item => <p key={`${item.drive}:${item.source_order}`}>{driveLabel(item.drive)}来源 {item.source_order}：所选第 {item.episodes.join("、")} 集已在目标目录中，无需重复转存。</p>)}
      {plan.followups?.some(item => item.registered) ? <div className="updates-next-step"><strong>下一步：选择接收更新的群聊</strong><p>首次完整核对只建立基线。之后实际新增的剧集通过自有分享验证，才会生成群消息。</p><a className="button primary" href={resourceHref("updates", "settings", plan)}>配置更新通知</a></div> : null}
      {plan.blocked.map((item,index) => <p key={index}>{item.drive === "baidu" ? "百度：" : item.drive === "quark" ? "夸克：" : ""}{item.reason}</p>)}
      {plan.existing?.length ? <div className="resource-list">{plan.existing.map(task => <article className="resource-card" key={`${task.drive}:${task.task_key}`}><h3>{driveLabel(task.drive)} · {task.needs_review ? "任务候选需核对" : "已关联现有转存任务"}</h3><p>{candidateLabel(task)}</p><small>{task.needs_review ? "存在多个候选或任务版本已变化，确认前不会提交或复用。" : "沿用现有来源、账号和保存目录。"}</small><a className="button text" href={resourceHref("transfer", "tasks", plan)}>在转存任务中查看</a></article>)}</div> : null}
      {plan.tasks.length ? <>{plan.tasks.map(task => <article className="resource-card" key={`${task.drive}:${task.source_index}`}>
        <h3>{task.drive === "baidu" ? "百度网盘" : "夸克网盘"} · 来源 {task.source_order || 1}</h3>
        <dl className="resource-facts"><div><dt>执行方式</dt><dd>{task.execution === "scheduled" ? "定时检查，持续追更" : "单次转存"}</dd></div><div><dt>网盘账号</dt><dd>{task.payload.account_name}</dd></div><div><dt>保存位置</dt><dd>{task.payload.savepath}</dd></div></dl>
        <p>按当前网盘保存目录执行，并检查子目录中的新增内容。{task.requested_episodes?.length ? `本次提交第 ${task.requested_episodes.join("、")} 集。` : "已按目录中未保存的集数生成筛选。"}{task.skipped_episodes?.length ? `已跳过第 ${task.skipped_episodes.join("、")} 集。` : ""}</p>
      </article>)}{!plan.results ? <div className="form-actions">{plan.existing?.some(task => task.needs_review) ? <p className="error-inline" role="alert">任务候选存在歧义或版本变化，请先在转存任务中核对后再继续。</p> : <Button disabled={busy} onClick={submit}>提交可用网盘的转存任务</Button>}</div> : null}<details className="resource-corrections"><summary>查看任务配置</summary><pre className="resource-draft">{JSON.stringify(plan.tasks, null, 2)}</pre></details></> : plan.existing?.length ? <p>{plan.existing.some(task => task.needs_review) ? "请先核对转存任务候选，再进行追更登记。" : "当前作品已使用现有转存任务，可继续到"}{!plan.existing.some(task => task.needs_review) ? <><a href={resourceHref("followup", "register", plan)}>追更管理</a>或<a href={resourceHref("updates", "settings", plan)}>更新通知</a>完成后续设置。</> : null}</p> : <p>暂时没有可生成的任务。请核对更新信息，并在<a href="#settings">基础配置</a>选择网盘账号和完成仓库同步。</p>}
    </Panel></div> : null}
    </section>
    {section === "register" ? <details className="resource-page-help">
      <summary><span className="resource-info-mark" aria-hidden="true">!</span><span>页面提示</span></summary>
      <div className="resource-page-help-body">
        {scopedWorkKey ? <p>当前仅显示这部作品的登记资料。<a href={buildHashRoute("resources", "detail", {work_key: scopedWorkKey, resource_id: scopedResourceId})}>返回作品详情 →</a> · <a href="#resources/register">查看全部登记</a></p> : null}
        <p>可在“自动选片”保存热门作品与资源候选，核对后回填登记，也可手动提供作品和来源链接。实际保存并验证新增剧集后，再按更新通知设置发送群消息。</p>
        <div className="updates-flow-links"><a href={buildHashRoute("followup", "active", {work_key: scopedWorkKey, resource_id: scopedResourceId})}>查看追更进度与更新记录 →</a><a href={buildHashRoute("updates", "settings", {work_key: scopedWorkKey, resource_id: scopedResourceId})}>配置更新后的群消息 →</a></div>
      </div>
    </details> : null}
    {section === "auto-selection" ? <AutoSelectionPanel sources={sources} onCandidate={acceptCandidate} /> : null}
    <section className="module-pane" hidden={section !== "discovery"}>
      <DiscoveryPanel sources={sources} onCandidate={acceptCandidate} />
      <details className="resource-page-help resource-page-help-discovery"><summary><span className="resource-info-mark" aria-hidden="true">!</span><span>辅助读取说明</span></summary><div className="resource-page-help-body"><p>辅助读取为可选步骤。从你提供的页面提取内容后，会切换到“登记作品”，由你核对与保存。</p></div></details>
    </section>
    {remove ? <EngineModal title="删除已登记作品" onClose={closeDelete}>
      <p>确认删除《{remove.display_title || remove.title}》这条登记记录？</p>
      <p className="muted">此操作删除填写的登记信息。已有转存任务、追更、通知和执行记录，以及网盘文件会保留；如需停止任务或通知，请到对应模块处理。</p>
      {deleteError ? <p className="error-inline" role="alert">{deleteError}</p> : null}
      <div className="engine-modal-footer"><Button type="button" tone="secondary" disabled={busy || deleting} onClick={closeDelete}>取消</Button><Button type="button" tone="danger" disabled={busy || deleting} onClick={deleteSelected}>{deleting ? "正在删除…" : "确认删除"}</Button></div>
    </EngineModal> : null}
  </>;
}
