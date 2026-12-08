import { notify, useFeedbackError } from "./feedback";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { signalRegistrationTaskChange } from "./engine-api";
import { Button, Empty, Field, ModuleTabs, Notice, PageNotes, Panel, useHashRoute, useModuleSection } from "./ui";
import { buildHashRoute } from "./routes";
import { SourceLinkSummary, SourceStatusProvider } from "./source-link-status";
import { WorkDetailPage } from "./work-detail";
import { RegistrationStatus } from "./registration-status";
import { DiscoveryPanel } from "./discovery";
import { AutoSelectionPanel } from "./auto-selection";
import { EngineFileBrowser } from "./engine-files";
import { EngineModal } from "./engine-ui";
import { ResourceCatalogInfo, ResourceTitlePicker } from "./resource-title-picker";
import { promoteSource, sourcePriorities, sourceRole, sourceUrl } from "./registration-source-order";
import { instalmentText } from "./instalment-text";
import "./resources-ux.css";

const fresh = () => ({title: "", year: "", season: "", source_page: "", description: "", source_links: [], baidu_save_path: "", quark_save_path: "", baidu_url: "", baidu_pwd: "", quark_url: "", quark_pwd: "", poster_url: ""});
const modes = {watch: "建议持续转存", once: "建议单次转存", review: "更新信息待确认"};
const seriesNames = {ongoing: "连载中", completed: "已完结", unknown: "未明确"};
const RESOURCE_SECTIONS = [["register", "作品登记"], ["auto-selection", "自动选片"], ["discovery", "辅助读取"], ["detail", "作品详情"]];
const NEW_PRESET = "new";
const driveLabel = value => value === "baidu" ? "百度" : value === "quark" ? "夸克" : value || "网盘";
function destinationAccounts(data, drive) {
  const configured = [
    ...(Array.isArray(data?.engine?.accounts) ? data.engine.accounts : []),
    ...(Array.isArray(data?.remote?.accounts) ? data.remote.accounts : []),
  ];
  const seen = new Set();
  const accounts = configured.map(account => ({
    name: account.name || account.account || "",
    drive_type: account.drive_type || account.drive || "",
    enabled: account.enabled !== false && account.linked !== false && account.status !== "unavailable",
  })).filter(account => {
    if (!account.name || account.drive_type !== drive || seen.has(account.name)) return false;
    seen.add(account.name);
    return account.enabled;
  });
  const configuredName = data?.settings?.[`${drive}_account`] || "";
  const knownConfiguredAccount = configured.some(account =>
    (account.name || account.account) === configuredName && (account.drive_type || account.drive) === drive);
  if (configuredName && !knownConfiguredAccount && !accounts.some(account => account.name === configuredName)) {
    accounts.unshift({name: configuredName, drive_type: drive, enabled: true});
  }
  return accounts;
}
function catalogPaths(selection, data, drive) {
  const accounts = destinationAccounts(data, drive);
  const account = data.settings?.[`${drive}_account`] || (accounts.length === 1 ? accounts[0].name : "");
  if (!account || !accounts.some(item => item.name === account)) return [];
  return [...new Set((selection?.folders || [])
    .filter(folder => folder.drive === drive && folder.account === account && folder.path)
    .map(folder => folder.path))];
}
function catalogDestinations(selection, data) {
  const fields = {};
  for (const drive of ["baidu", "quark"]) {
    const paths = catalogPaths(selection, data, drive);
    if (paths.length === 1) fields[`${drive}_save_path`] = paths[0];
  }
  return fields;
}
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
function shareIdentity(value) {
  try {
    const url = new URL(value);
    return url.origin + url.pathname + "?" + (url.searchParams.get("surl") || "");
  } catch {
    return "";
  }
}
function newSourceLink(drive = "baidu") {
  return {id: `source-${Date.now()}-${Math.random().toString(16).slice(2)}`, drive, url: "", pwd: "", start_episode: "", episodes: ""};
}
function normalizeSourceLinks(row) {
  if (Array.isArray(row?.source_links)) {
    return row.source_links.map((item, index) => ({
      id: item.id || `source-${index}`,
      drive: item.drive === "quark" ? "quark" : "baidu",
      url: splitAccessCode(item.url || item.source_url || item.shareurl || "").url,
      pwd: item.pwd || splitAccessCode(item.url || item.source_url || item.shareurl || "").code,
      start_episode: item.start_episode ?? "",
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

function RegistrationTaskLink({ row, href }) {
  const links = row.transfer_tasks;
  const tasks = links?.tasks || [];
  const text = !links ? "暂时无法核对" : links.stale_count ? "原关联已失效" : "暂无关联任务";
  return <a className="resource-task-link" href={href} aria-label={`查看登记 #${row.id} 关联的转存任务`}>
    {tasks.length ? tasks.map(task => <span key={task.task_key}>{driveLabel(task.drive)}{task.source_priority ? sourceRole(task.source_priority) : ""} · {task.name || "未命名任务"}</span>) : text}
    {tasks.length > 0 && links.stale_count > 0 && <span>另有 {links.stale_count} 项关联失效</span>}
  </a>;
}

const checkLabels = {pending: "待核实", unavailable: "本次未核实", unbound: "待关联目录"};

function RegistrationOwnedProgress({ row, drive }) {
  const progress = row.owned_progress?.[drive];
  const check = row.owned_verification?.[drive];
  if (row.owned_verification && !check) return <span className="muted">未配置</span>;
  if (check && checkLabels[check.status]) return <span>{checkLabels[check.status]}{progress && ` · 上次已存 ${progress.count} ${progress.kind === "issue" ? "期" : "集"}`}</span>;
  if (!progress) return <span className="muted">尚未核实</span>;

  const { kind, count, latest, parts = [], season, observed_at } = progress;
  const seasonText = season ? `第 ${season} 季 · ` : "";
  const unit = kind === "issue" ? "期" : "集";
  const position = latest == null ? "" : `${seasonText}第 ${latest} ${unit}`;
  const checkedAt = observed_at ? new Date(observed_at).toLocaleString("zh-CN", { hour12: false }) : "";
  return <div className="registration-owned-progress">
    <span>{kind === "empty" ? "已存 0 集/期" : `已存 ${count} ${unit}`}</span>
    {check?.status === "partial" && <small>另有文件归属待核实</small>}
    {check?.instalments?.length > 0 && <small>{instalmentText(check.instalments)}</small>}
    {position && <span>最新{position}{parts.length > 0 && `（${parts.join("、")}）`}</span>}
    {checkedAt && <small className="muted">核对于 <time dateTime={observed_at}>{checkedAt}</time></small>}
  </div>;
}

function RegistrationSaveResult({ resource, notificationHref }) {
  const tasks = resource.registration_tasks?.items || [];
  const priorities = sourcePriorities(resource.source_links || []);
  return <div className="resource-saved-next">
    <div role="status"><strong>《{resource.display_title || resource.title}》登记已保存</strong>
      {tasks.map((task, index) => {
        const priority = task.source_priority || priorities[task.source_index - 1];
        return <p key={index}>{driveLabel(task.drive)}{priority && sourceRole(priority)} · {{created: "已生成转存任务", existing: "已关联已有转存任务", review: "转存任务需要核对"}[task.status] || task.status}{task.reason ? ` · ${task.reason}` : ""}</p>;
      })}
    </div>
    <a className="button secondary" href={notificationHref}>选择通知群聊</a>
  </div>;
}

function registrationSources(row) {
  return ["baidu", "quark"].flatMap(drive => {
    const saved = (row.source_links || []).filter(item => item.drive === drive && item.url).map(item => item.url);
    const urls = saved.length ? [...new Set(saved)] : row[drive + "_url"] ? [row[drive + "_url"]] : [];
    return urls.map((url, index) => ({url, label:driveLabel(drive) + sourceRole(index + 1),
      target:{resource_id:row.id, url}}));
  });
}

function ResourceTableSources({ row, sources }) {
  if (!sources.length && !row.source_page) return <span className="muted">未记录来源</span>;
  return <div className="resource-table-sources">
    {sources.map((source, index) => <a key={index} href={source.url} target="_blank" rel="noreferrer">{source.label}</a>)}
    {row.source_page && <a href={row.source_page} target="_blank" rel="noreferrer">来源页面</a>}
  </div>;
}

const summaryHeaders = ["作品", "作品状态", "资源更新至", "网盘已存", "转存来源链接状态", "操作"];
const registrationFields = {
  "年份 / 季数": ({row}) => [row.year, row.season && `第 ${row.season} 季`].filter(Boolean).join(" · ") || "未填写",
  "作品状态": ({row}) => <RegistrationStatus resource={row} details />,
  "资源更新至": ({latestText}) => latestText,
  "总集数": ({row, synced}) => {
    const total = synced.total_episodes ?? row.analysis?.total_episodes;
    return total == null ? "未明确" : `${total} ${synced.total_unit || "集"}`;
  },
  "更新说明": ({row, synced}) => <>
    <span className="registration-description" title={synced.description ?? row.description}>{(synced.description ?? row.description) || "暂无更新说明"}</span>
    {synced.observed_at && <small>来源核对 {new Date(synced.observed_at).toLocaleString("zh-CN", {hour12:false})}</small>}
  </>,
  "百度已存进度": ({row}) => <RegistrationOwnedProgress row={row} drive="baidu" />,
  "夸克已存进度": ({row}) => <RegistrationOwnedProgress row={row} drive="quark" />,
  "转存来源": ({row, sources}) => <ResourceTableSources row={row} sources={sources} />,
  "转存来源链接状态": ({sources}) => <SourceLinkSummary sources={sources} canRecheck />,
  "关联的转存任务": ({row, taskHref}) => <RegistrationTaskLink row={row} href={taskHref} />,
  "最近记录": ({row}) => row.updated_at ? new Date(row.updated_at).toLocaleString("zh-CN", {hour12:false}) : "暂无时间记录",
};
const detailHeaders = Object.keys(registrationFields);

function OwnedCounts({row}) {
  const drives = row.owned_verification ? Object.keys(row.owned_verification) :
    ["baidu", "quark"].filter(d => row.owned_progress?.[d] || row[d + "_url"] || row.source_links?.some(s => s.drive === d));
  if (!drives.length) return <span className="muted">未配置网盘</span>;
  return <div className="registration-drive-counts">{drives.map(drive => {
    const item = row.owned_progress?.[drive];
    const check = row.owned_verification?.[drive];
    const label = checkLabels[check?.status];
    const amount = item && `${item.count} ${item.kind === "issue" ? "期" : item.kind === "empty" ? "集/期" : "集"}`;
    return <span key={drive} title={instalmentText(check?.instalments) || undefined}><small>{driveLabel(drive)}</small> {label || amount || "待核实"}{check?.status === "partial" && "（部分核实）"}{label && amount && `（上次 ${amount}）`}</span>;
  })}</div>;
}

function RegistrationRow({row, full, expanded, onToggle, onEdit, onDelete, disabled, resourceHref}) {
  const title = row.display_title || row.title;
  const sources = registrationSources(row);
  const synced = row.source_progress || {};
  const latest = synced.latest_episode ?? row.analysis?.latest_episode;
  const season = synced.latest_episode != null && synced.season && !row.season ? `第 ${synced.season} 季 · ` : "";
  const latestText = latest == null ? "未明确" : `${season}第 ${latest} ${synced.latest_unit || "集"}`;
  const info = {row, synced, sources, latestText, taskHref: resourceHref("transfer", "tasks", row)};
  const notificationLink = <a className="button text" href={resourceHref("updates", "settings", row)} aria-label={`配置《${title}》更新通知`}>通知</a>;
  const extraActions = <div className="resource-record-actions">
    <a className="button text" href={resourceHref("resources", "detail", row)}>详情</a>
    {full && <Button tone="secondary" disabled={disabled} onClick={onEdit}>编辑</Button>}
    {full && notificationLink}
    <Button tone="danger" disabled={disabled} onClick={onDelete} aria-label={`删除已登记作品${title}`}>删除</Button>
  </div>;
  const identity = <><strong>{title}</strong><small>登记 #{row.id}{row.display_title && row.display_title !== row.title ? ` · 登记时片名：${row.title}` : ""}</small>
    {row.title_error && <small className="registration-warning">正式片名待核对：{row.title_error}</small>}</>;
  if (full) return <tr>
    <td className="resource-record-title">{identity}</td>
    {detailHeaders.map(label => <td key={label}>{registrationFields[label](info)}</td>)}
    <td>{extraActions}</td>
  </tr>;

  const meta = [row.year, row.season && `第 ${row.season} 季`].filter(value => value && value !== "未明确");
  const warnings = [];
  if (row.title_error) warnings.push("片名待核对");
  if (row.transfer_tasks?.stale_count > 0) warnings.push("任务关联失效");
  return <>
    <tr className={`registration-summary-row${expanded ? " is-expanded" : ""}`}>
      <td className="registration-name"><strong title={title}>{title}</strong>{meta.length > 0 && <small>{meta.join(" · ")}</small>}</td>
      <td className="registration-lifecycle"><span className="registration-mobile-label" aria-hidden="true">作品状态</span>
        <RegistrationStatus resource={row} />
        {row.lifecycle?.ready_to_delete && <Button type="button" tone="text" disabled={disabled} onClick={onDelete}>删除登记</Button>}
      </td>
      <td className="registration-latest"><span className="registration-mobile-label" aria-hidden="true">资源更新至</span>{latestText}</td>
      <td className="registration-owned"><span className="registration-mobile-label" aria-hidden="true">网盘已存</span><OwnedCounts row={row} /></td>
      <td className="registration-health"><span className="registration-mobile-label" aria-hidden="true">转存来源链接状态</span><SourceLinkSummary sources={sources} />
        {warnings.length > 0 && <small className="registration-warning" title={warnings.join("、")}>{warnings[0]}{warnings.length > 1 && `等 ${warnings.length} 项`}</small>}
      </td>
      <td className="registration-controls"><div className="resource-record-actions">
        {notificationLink}
        <Button type="button" tone="secondary" disabled={disabled} onClick={onEdit}>编辑</Button>
        <Button type="button" tone="text" aria-expanded={expanded} aria-controls={expanded ? `registration-detail-${row.id}` : undefined} aria-label={`${expanded ? "收起" : "展开"}《${title}》登记 #${row.id}`} onClick={onToggle}>{expanded ? "收起" : "展开"}</Button>
      </div></td>
    </tr>
    {expanded && <tr className="registration-expanded-row" id={`registration-detail-${row.id}`}><td colSpan={summaryHeaders.length}>
      <div className="registration-detail-head"><div className="resource-record-title">{identity}</div>{extraActions}</div>
      <dl className="registration-detail-fields">{detailHeaders.map(label =>
        <div key={label}><dt>{label}</dt><dd>{registrationFields[label](info)}</dd></div>
      )}</dl>
    </td></tr>}
  </>;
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
    <ResourceWorkspace data={data} run={run} busy={busy} route={route} deleting={deleting} setDeleting={setDeleting} />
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
  const [destinationBrowser, setDestinationBrowser] = useState(null);
  const selectionRequest = useRef(0);
  const planRef = useRef(null);
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [listingLoading, setListingLoading] = useState(true);
  const [allFields, setAllFields] = useState(false);
  const [expandedId, setExpandedId] = useState(null);
  const [remove, setRemove] = useState(null);
  const [deleteError, setDeleteError] = useState("");
  const deleteRequest = useRef(false);
  const listRequest = useRef(0);
  const manualRequest = useRef(null);
  const [checkingDirectories, setCheckingDirectories] = useState(false);
  const prefilledContext = useRef("");
  const mounted = useRef(true);
  const sources = (data.settings.resource_sources || []).filter(item => item.enabled);
  const priorities = sourcePriorities(form.source_links);
  const destinationDrive = destinationBrowser?.drive || "";
  const destinationBrowserAccounts = destinationDrive ? destinationAccounts(data, destinationDrive) : [];
  const destinationAccount = destinationDrive
    ? data.settings?.[`${destinationDrive}_account`] || (destinationBrowserAccounts.length === 1 ? destinationBrowserAccounts[0].name : "")
    : "";
  const destinationPickerAccounts = destinationAccount
    ? destinationBrowserAccounts.filter(account => account.name === destinationAccount)
    : destinationBrowserAccounts;
  const reload = useCallback(async (mode = "list") => {
    const manual = mode === "directories";
    const background = mode === true;
    if ((background || manual) && manualRequest.current !== null) return;
    const request = ++listRequest.current;
    if (manual) {
      manualRequest.current = request;
      setCheckingDirectories(true);
    }
    if (!background) setListingLoading(true);
    try {
      const refreshed = manual ? await api("resources/refresh-owned", scopedWorkKey ? {work_key: scopedWorkKey} : {search, page}) : null;
      if (manual && !(scopedWorkKey ? Array.isArray(refreshed?.resources) : Array.isArray(refreshed?.items))) throw new Error("网盘核对响应不完整，请重新刷新目录");
      const association = scopedWorkKey ? refreshed ?? await api(`work-associations?${new URLSearchParams({work_key: scopedWorkKey})}`) : null;
      if (association && (association.work_key !== scopedWorkKey || !Array.isArray(association.resources))) throw new Error("作品关联不一致，请返回作品详情重新读取");
      const result = association ? {items: association.resources.map(row => ({...row, work_key: association.work_key, display_title: association.formal_title || row.title, updated_at: row.updated_at || null})), total: association.resources.length, page: 1, page_size: Math.max(1, association.resources.length)}
        : refreshed ?? await api(`resources?${new URLSearchParams({page: String(page), search})}`);
      if (!mounted.current || request !== listRequest.current) return;
      const lastPage = Math.max(1, Math.ceil(result.total / result.page_size));
      if (page > lastPage) { setPage(lastPage); return; }
      setListing({...result, scope: scopedWorkKey}); setError("");
    }
    catch (failure) {
      if (!background && mounted.current && request === listRequest.current) {
        if (manual) setListing(previous => ({...previous, items: []}));
        setError(manual ? `本次网盘进度未核实。${failure.message}` : failure.message);
      }
    } finally {
      if (manual && manualRequest.current === request) {
        manualRequest.current = null;
        if (mounted.current) setCheckingDirectories(false);
      }
      if (mounted.current && request === listRequest.current) setListingLoading(false);
    }
  }, [page, search, scopedWorkKey]);
  useEffect(() => {
    if (section !== "register" || registerOpen || busy || deleting) return;
    const refreshVisible = () => { if (!document.hidden) reload(true); };
    const timer = window.setInterval(refreshVisible, 60000);
    document.addEventListener("visibilitychange", refreshVisible);
    return () => { window.clearInterval(timer); document.removeEventListener("visibilitychange", refreshVisible); };
  }, [section, registerOpen, busy, deleting, reload]);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; listRequest.current += 1; selectionRequest.current++; }; }, []);
  useEffect(() => { if (section !== "detail") reload(); return () => { listRequest.current += 1; }; }, [reload, section]);
  useEffect(() => {
    if (section !== "register") { prefilledContext.current = ""; setRegisterOpen(false); }
  }, [section]);
  useEffect(() => { if (plan) planRef.current?.scrollIntoView({block: "start"}); }, [plan]);
  useEffect(() => {
    if (!scopedWorkKey || !scopedResourceId) { prefilledContext.current = ""; return; }
    if (section !== "register" || listingLoading || listing.scope !== scopedWorkKey) return;
    const context = `${scopedWorkKey}:${scopedResourceId}`;
    if (prefilledContext.current === context) return;
    const selected = listing.items.find(row => String(row.id) === scopedResourceId && row.work_key === scopedWorkKey);
    if (selected) {
      prefilledContext.current = context;
      if (String(form.id) === scopedResourceId && formWorkKey === scopedWorkKey) setRegisterOpen(true);
      else edit(selected, false);
    }
    else setError("当前登记记录已移除或不属于此作品，请返回作品详情核对。");
  }, [section, scopedWorkKey, scopedResourceId, listing, listingLoading]);
  function clearSelection() {
    selectionRequest.current++; setCatalogInfo(null); setPrefilling(false); setPrefillError(""); setPreset(""); setSelectedAssociation("");
    setPrefillTitle(""); setPrefillUndo(null); setSavedResource(null);
  }
  const update = (key, value) => {
    if (key === "title" || prefilling) clearSelection();
    const resetPaths = {};
    if (key === "title" && value !== form.title) {
      for (const [field, path] of Object.entries(catalogDestinations(catalogInfo, data))) {
        if (form[field] === path) resetPaths[field] = "";
      }
    }
    setForm(previous => ({...previous, ...resetPaths, [key]: value})); setPreview(null); setPlan(null);
    setPrefillUndo(null); setSavedResource(null);
  };
  function updateSourceLink(index, key, value, normalizeUrl = false) {
    setForm(previous => ({...previous, source_links: previous.source_links.map((item, itemIndex) => {
      if (itemIndex !== index) return item;
      if (key !== "url") return {...item, [key]: value};
      const parsed = splitAccessCode(value);
      const changedShare = item.url && shareIdentity(item.url) !== shareIdentity(value);
      const removedCode = !parsed.code && splitAccessCode(item.url).code;
      return {...item, url: normalizeUrl ? parsed.url : value, pwd: parsed.code || (changedShare || removedCode ? "" : item.pwd)};
    })}));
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
  function makePrimary(index) {
    setForm(previous => ({...previous, source_links: promoteSource(previous.source_links, previous.source_links[index])}));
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
    setForm({...fresh(), ...(sameTitle ? catalogDestinations(catalogInfo, data) : {}), title: sameTitle ? form.title : ""}); setFormWorkKey(""); setCorrection({}); setPreview(null); setPlan(null); setRegisterStep(1);
  }
  function applyPreset(row, title, selection) {
    const next = fresh();
    for (const key of Object.keys(next)) next[key] = row[key] ?? "";
    Object.assign(next, sourceFields(row));
    setForm({...next, ...catalogDestinations(selection, data), title, id: row.id}); setFormWorkKey(row.work_key || ""); setCorrection(row.corrections || {});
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
      setForm({...fresh(), ...catalogDestinations(result, data), title}); setFormWorkKey(""); setCorrection({}); setPreview(null); setPlan(null);
      setCatalogInfo(result); setPreset(""); setSavedResource(null); setPrefillUndo(previous); setSelectedAssociation("");
      const allCandidates = associationCandidates(result).filter(Boolean);
      const candidates = allCandidates.filter(item => item.needs_review !== true);
      if (result.records.length === 1) applyPreset(result.records[0], title, result);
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
    if (row) applyPreset(row, catalogInfo.title, catalogInfo);
  }
  function applyAssociation(candidate, title = form.title) {
    if (!candidate) return;
    const source = splitAccessCode(candidate.source_url || candidate.shareurl || "");
    setForm(previous => {
      const links = previous.source_links || [];
      const candidateDrive = candidate.drive === "quark" ? "quark" : "baidu";
      const nextLink = {...newSourceLink(candidateDrive), url: source.url, pwd: source.code,
        start_episode: candidate.start_episode ?? "", episodes: candidate.episodes || candidate.episode_filter || ""};
      const existing = links.some(item => item.drive === candidateDrive && item.url === source.url && item.pwd === source.code);
      let sourceLinks = links;
      if (!existing) {
        const empty = links.findIndex(item => item.drive === candidateDrive && !item.url);
        sourceLinks = empty < 0 ? [...links, nextLink] : links.map((item, index) => {
          if (index !== empty) return item;
          if (item.episodes || item.start_episode) return {...item, url: source.url, pwd: source.code};
          return {...nextLink, id: item.id};
        });
      }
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
  const chosenStatus = ["ongoing", "completed"].includes(correction.series_status) ? seriesNames[correction.series_status] : "";
  const description = form.description.trim() ? form.description : chosenStatus;
  const payload = () => {
    const value = {...form, description, year: form.year === "" ? null : Number(form.year), season: form.season === "" ? null : Number(form.season), corrections: corrections()};
    value.source_links = (value.source_links || []).filter(item => item.url.trim()).map(item => ({
      drive: item.drive === "quark" ? "quark" : "baidu",
      url: sourceUrl(item),
      episodes: String(item.episodes || "").trim(),
      ...(item.start_episode !== "" && item.start_episode != null ? {start_episode: Number(item.start_episode)} : {}),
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
    if (registerStep !== 3) return;
    if (formMismatch) { setError("登记资料与当前作品不一致，请重新选择后再保存"); return; }
    if (prefilling || (catalogInfo?.records.length > 1 && !preset)) return;
    const selected = selectedAssociation ? associationCandidates(catalogInfo).find(item => candidateKey(item) === selectedAssociation) : null;
    const values = payload();
    for (const drive of ["baidu", "quark"]) {
      if (values[`${drive}_url`] && !values[`${drive}_save_path`]?.trim() && catalogPaths(catalogInfo, data, drive).length > 1) {
        setError(`这部作品在${driveLabel(drive)}有多个仓库目录，请选择目标目录`); return;
      }
    }
    const destination = selected && values[`${selected.drive}_save_path`];
    const selectedUrl = selected && splitAccessCode(selected.source_url || selected.shareurl || "");
    const stillSelected = selected && values.source_links.some(source =>
      source.drive === selected.drive && source.url === sourceUrl({url: selectedUrl.url, pwd: selectedUrl.code}));
    if (stillSelected && (!destination || destination === (selected.save_path || selected.path)) && (selected.index ?? selected.task_index) != null && selected.task_key) {
      values.selected_task = {task_index: selected.index ?? selected.task_index, task_key: selected.task_key};
    }
    const result = await run(() => api("resources", values), "");
    if (result) {
      signalRegistrationTaskChange();
      const tasks = result.registration_tasks?.items || [];
      const needsReview = tasks.some(item => item.status === "review");
      const message = needsReview ? "作品登记已保存，部分任务需要核对" : tasks.some(item => ["created", "existing"].includes(item.status)) ? "作品登记已保存，对应转存任务已关联" : "作品登记已保存";
      notify(message, needsReview ? "error" : "success");
      setPlan(null);
      setSavedResource(result); setRegisterOpen(false); selectSection("register"); await reload();
    }
  }
  async function analyze() {
    const result = await run(() => api("resources/analyze", {description, corrections: corrections()}), "");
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
      setSavedResource(previous => previous?.id === target.id ? null : previous);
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
    setExpandedId(null);
    const next = value.trim();
    setQuery(value);
    if (next === search && page === 1) { reload(); return; }
    listRequest.current += 1;
    setListingLoading(true); setError(""); setPage(1); setSearch(next);
  }
  if (section === "detail") return null;
  const editingResource = form.id && (listing.items.find(row => row.id === form.id && row.work_key === formWorkKey)
    || catalogInfo?.records.find(row => row.id === form.id));
  return <>
    {section === "register" && formMismatch ? <Panel title="选择当前作品的登记资料"><Empty title="当前尚未选择可编辑的登记" description="请从这部作品的登记记录进入编辑，或开始新的登记。当前不会编辑其他作品的资料。返回原作品可继续尚未保存的草稿。" action={<div className="resource-actions"><a className="button secondary" href={buildHashRoute("resources", "register", {work_key: scopedWorkKey})}>查看本作品登记</a><Button tone="secondary" onClick={() => newRegistration()}>开始新的登记</Button></div>} /></Panel> : null}
    {registerOpen ? <EngineModal title={form.id ? `修正登记作品 #${form.id}` : "新增登记作品"} wide onClose={() => setRegisterOpen(false)}><section className="resource-register-modal" hidden={section !== "register" || formMismatch}>
    <Panel title={form.id ? `编辑已登记作品 #${form.id}` : "登记作品与来源链接"} description="填写来源并选择目标目录。保存后可在更新通知中选择接收群聊。" action={form.title ? <Button tone="secondary" disabled={busy || prefilling} onClick={() => newRegistration()}>登记其他作品</Button> : null}>
      <form className="resource-registration-form" onSubmit={save}>
        <div className="resource-wizard-steps" aria-label="登记步骤">
          {["作品信息", "更新信息", "转存来源"].map((label, index) => <button key={label} type="button" className={registerStep === index + 1 ? "active" : registerStep > index + 1 ? "done" : ""} onClick={() => setRegisterStep(index + 1)} disabled={busy || prefilling || (index > 0 && !form.title.trim()) || (index > 1 && !description)}><span>{index + 1}</span>{label}</button>)}
        </div>
        {form.id ? <div className="resource-edit-context">
          <div><strong>正在编辑已有登记 #{form.id}</strong><p>同一季的备用来源可直接加在这条登记里。登记新一季时，请选择“新增同名登记”。</p>{editingResource && <RegistrationStatus resource={editingResource} details />}</div>
          <div className="resource-actions">{editingResource ? <a className="button secondary" href={resourceHref("updates", "settings", editingResource)}>配置更新通知</a> : null}
            <Button type="button" tone="secondary" disabled={busy || prefilling} onClick={() => newRegistration(true)}>新增同名登记</Button></div>
        </div> : preset === NEW_PRESET ? <div className="resource-edit-context resource-new-context" role="status"><div><strong>新增《{form.title}》的登记资料</strong><p>填写这次的年份、季数和转存来源；相同作品与相同来源仍会合并到已有登记。</p></div></div> : null}
        <fieldset className="resource-form-group" hidden={registerStep !== 1} disabled={busy}>
        <legend>1 · 作品信息</legend>
        <div className="form-grid resource-identification-grid">
          <Field label="正式作品名称" hint="点击显示所有已有片名，输入可筛选；选中后自动回填已有资料"><ResourceTitlePicker value={form.title} disabled={busy}
            onChange={value => update("title", value)} onSelect={selectTitle} /></Field>
          <Field label="年份" hint="用于区分同名作品和核对补源候选"><input type="number" min="1800" max="2200" value={form.year} onChange={e => update("year", e.target.value)} /></Field>
          <Field label="季数" hint="分季作品按季核对集数或期数"><input type="number" min="1" value={form.season} onChange={e => update("season", e.target.value)} /></Field>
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
          {catalogInfo.records.length > 1 ? <Field label="选择回填已有登记，或新增同名登记" hint="请选择对应季数的登记。回填后可在“转存来源”添加备用链接。">
            <select value={preset} disabled={busy || prefilling} onChange={event => selectPreset(event.target.value)}>
              <option value="" disabled>请选择一份已登记资料</option>
              <option value={NEW_PRESET}>新增同名登记 · 填写新季数</option>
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
        <Field label="作品状态" hint="可按播出情况手动确认。已完结且启用的网盘都存齐后，列表会提醒删除登记。"><select value={correction.series_status || ""} onChange={e => updateCorrection("series_status", e.target.value)}><option value="">按更新说明识别</option><option value="ongoing">更新中</option><option value="completed">已完结</option><option value="unknown">未明确</option></select></Field>
        <Field label="更新说明" hint="可填写“共 24 集，更新至第 8 集”。已选择连载中或已完结时可留空。"><textarea required={!chosenStatus} rows={4} maxLength={20000} value={form.description} onChange={e => update("description", e.target.value)} /></Field>
        <details className="resource-corrections">
          <summary>修正识别结果（可选）</summary>
          <p>留空按资源说明识别；修正后仍保留原文。</p>
          <div className="form-grid">
            <Field label="修正资源集数 / 期数"><input type="number" min="0" max="100000" value={correction.latest_episode ?? ""} onChange={e => updateCorrection("latest_episode", e.target.value)} /></Field>
            <Field label="修正总集数 / 总期数"><input type="number" min="1" max="100000" value={correction.total_episodes ?? ""} onChange={e => updateCorrection("total_episodes", e.target.value)} /></Field>
          </div>
        </details>
        <Button type="button" tone="secondary" onClick={analyze} disabled={busy || prefilling || !description}>识别更新信息</Button>
        <Progress value={preview} />
        </fieldset>
        <fieldset className="resource-form-group" hidden={registerStep !== 3} disabled={busy}>
        <legend>3 · 转存来源</legend>
        <p className="resource-group-help">百度和夸克各自优先使用主来源，备用来源按顺序补缺。网盘里已有的集数或同一期的同一部分会自动跳过。</p>
        <div className="resource-source-links">
          {form.source_links.map((source, index) => <div className="resource-source-link" key={source.id || index} role="group" aria-labelledby={`source-role-${source.id}`}>
            <div className="resource-source-heading">
              <strong id={`source-role-${source.id}`}>{driveLabel(source.drive)}{sourceRole(priorities[index])}</strong>
              {priorities[index] > 1 && <Button type="button" tone="text" disabled={busy || prefilling} onClick={() => makePrimary(index)}>设为主来源</Button>}
            </div>
            <Field label="网盘"><select value={source.drive} onChange={e => updateSourceLink(index, "drive", e.target.value)}><option value="baidu">百度网盘</option><option value="quark">夸克网盘</option></select></Field>
            <Field label="转存来源链接" hint="填写分享链接"><input type="url" value={source.url} onChange={e => updateSourceLink(index, "url", e.target.value)} onBlur={e => {
              const value = e.target.value;
              if (splitAccessCode(value).code) updateSourceLink(index, "url", value, true);
            }} /></Field>
            <Field label="提取码（可选）" hint="没有提取码可以留空"><input type="text" inputMode="text" autoComplete="off" value={source.pwd} maxLength={128} onChange={e => updateSourceLink(index, "pwd", e.target.value)} /></Field>
            {source.episodes ? <div>
              <Field label="原登记的转存集数"><input readOnly value={source.episodes} /></Field>
              <Button type="button" tone="text" onClick={() => updateSourceLink(index, "episodes", "")}>改用起始集数</Button>
            </div> : <Field label="从第几集开始转存（可选）" hint="包含起始集。留空时转存所有未保存的集数。">
              <input type="number" min="1" max="10000" step="1" inputMode="numeric" value={source.start_episode ?? ""} placeholder="例如 12" onChange={e => updateSourceLink(index, "start_episode", e.target.value)} />
            </Field>}
            <Button type="button" tone="text" disabled={busy || prefilling} onClick={() => removeSourceLink(index)}>删除此来源</Button>
          </div>)}
        </div>
        <div className="resource-source-actions"><Button type="button" tone="secondary" disabled={busy || prefilling} onClick={() => addSourceLink("baidu")}>添加百度来源</Button><Button type="button" tone="secondary" disabled={busy || prefilling} onClick={() => addSourceLink("quark")}>添加夸克来源</Button></div>
        {!form.source_links.length ? <p className="muted">尚未添加来源，请至少添加一个网盘来源链接。</p> : null}
        <div className="resource-destination-grid">
          {["baidu", "quark"].map(drive => {
            const account = data.settings?.[`${drive}_account`] || "";
            const accounts = destinationAccounts(data, drive);
            const canBrowse = Boolean(account || accounts.length === 1) && accounts.length > 0;
            const paths = catalogPaths(catalogInfo, data, drive);
            return <Field key={drive} label={`${driveLabel(drive)}目标目录`} hint={paths.length > 1 ? "此片名对应多个仓库目录，请选择本次保存位置" : paths.length === 1 && form[`${drive}_save_path`] === paths[0] ? "已按正式片名填入仓库目录，可手动修改" : canBrowse ? `已按${driveLabel(drive)}账号读取，可直接选择目录；也可以手动修改路径` : `请先在基础配置中选择已关联的${driveLabel(drive)}账号`}>
              <div className="engine-input-action">
                <input type="text" value={form[`${drive}_save_path`]} maxLength={1000} placeholder="例如 /影视/折月亮" onChange={e => update(`${drive}_save_path`, e.target.value)} />
                <Button type="button" tone="secondary" disabled={busy || prefilling || !canBrowse} onClick={() => setDestinationBrowser({drive})}>浏览网盘目录</Button>
              </div>
            </Field>;
          })}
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
          {registerStep < 3 ? <Button key="next" type="button" disabled={busy || prefilling} onClick={event => { event.preventDefault(); if (registerStep === 1 && !form.title.trim()) { setError("请先填写正式作品名称"); return; } if (registerStep === 2 && !description) { setError("请选择作品状态或填写更新说明"); return; } setError(""); setRegisterStep(value => value + 1); }}>下一步：{registerStep === 1 ? "更新信息" : "转存来源"}</Button> : <Button key="save" type="submit" disabled={busy || prefilling || Boolean(catalogInfo?.records.length > 1 && !preset)}>{form.id ? "保存这条登记的修改" : "保存作品与链接"}</Button>}
          <Button type="button" tone="secondary" disabled={busy || prefilling} onClick={() => setRegisterOpen(false)}>返回作品列表</Button>
        </div>
        {catalogInfo?.records.length > 1 && !preset ? <p className="resource-group-help">请先选择要更新的登记，或选择“新增同名登记”。</p> : null}
        {registerStep === 3 ? <p className="resource-save-hint">保存后可查看各网盘进度，并为这部作品选择通知群聊。</p> : null}
      </form>
    </Panel>
    </section></EngineModal> : null}
    {destinationBrowser ? <EngineFileBrowser
      mode="target"
      task={{taskname: form.title || "登记作品", savepath: form[`${destinationBrowser.drive}_save_path`] || "/", account_name: destinationAccount}}
      accounts={destinationPickerAccounts}
      onClose={() => setDestinationBrowser(null)}
      onSelect={value => {
        if (value?.path) update(`${destinationBrowser.drive}_save_path`, value.path);
      }}
    /> : null}
    <section className="module-pane" hidden={section !== "register" || registerOpen}>
      <Panel title="作品登记" description={`${search ? "搜索结果" : "共"} ${listing.total} 条`} action={<div className="inline-actions">{listing.items.length > 0 && <Button type="button" tone="text" aria-expanded={allFields} onClick={() => { setExpandedId(null); setAllFields(value => !value); }}>{allFields ? "显示常用字段" : "显示全部字段"}</Button>}<Button onClick={() => newRegistration()}>新增登记</Button><Button tone="secondary" onClick={() => reload("directories")} disabled={busy || deleting || listingLoading || checkingDirectories}>{checkingDirectories ? "正在核对网盘…" : "刷新目录"}</Button></div>}>
      {savedResource && (!scopedWorkKey || scopedWorkKey === savedResource.work_key) ? <RegistrationSaveResult resource={savedResource} notificationHref={resourceHref("updates", "settings", savedResource)} /> : null}
      {!scopedWorkKey ? <form className="resource-record-search" role="search" aria-label="搜索已登记作品" onSubmit={event => { event.preventDefault(); searchRecords(query); }}>
        <Field label="按片名查找"><input type="search" maxLength={200} placeholder="正式片名或登记时的片名" value={query} disabled={busy || deleting} onChange={event => setQuery(event.target.value)} /></Field>
        <Button type="submit" tone="secondary" disabled={busy || deleting}>搜索</Button>
        {query || search ? <Button type="button" tone="text" disabled={busy || deleting} onClick={() => searchRecords("")}>清空搜索</Button> : null}
      </form> : null}
      {search ? <p className="resource-search-summary">当前筛选：{search}</p> : null}
      {listingLoading ? <p className="muted" role="status">{checkingDirectories ? "正在读取网盘目录，核对已存集数和期数…" : "正在读取已登记作品…"}</p> : null}
      {error ? <div className="error-inline resource-list-error" role="alert">{error}<Button type="button" tone="text" disabled={busy || deleting || listingLoading} onClick={() => reload("directories")}>重新读取</Button></div> : null}
      {!listing.items.length ? !listingLoading && !error ? <Empty title={search ? "没有找到匹配的登记" : "还没有登记作品"} description={search ? "换一个片名试试，也可以清空搜索查看全部登记。" : "填写片名、来源链接和目标目录后保存登记，系统会生成转存任务。"} action={search ? <Button tone="secondary" onClick={() => searchRecords("")}>清空搜索</Button> : <Button onClick={() => newRegistration()}>新增登记</Button>} /> : null : !checkingDirectories && <div className="resource-table-scroll" aria-busy={listingLoading}>
        <SourceStatusProvider targets={listing.items.flatMap(row => registrationSources(row).map(source => source.target))} snapshot={listing} autoVerify={section === "register" && !registerOpen}>
        <table className={allFields ? "resource-record-table" : "registration-summary-table"} aria-label="已登记作品">
          <thead><tr>{(allFields ? ["作品", ...detailHeaders, "操作"] : summaryHeaders).map(label =>
            <th key={label} scope="col">{label}</th>
          )}</tr></thead>
          <tbody>{listing.items.map(row => <RegistrationRow key={row.id} row={row} full={allFields}
            expanded={expandedId === row.id} onToggle={() => setExpandedId(current => current === row.id ? null : row.id)}
            disabled={busy || deleting || listingLoading} resourceHref={resourceHref}
            onEdit={() => edit(row)}
            onDelete={() => { setRemove(row); setDeleteError(""); }} />
          )}</tbody>
        </table></SourceStatusProvider>
      </div>}
      {listing.total > listing.page_size ? <div className="form-actions"><Button tone="secondary" disabled={page === 1 || busy || deleting || listingLoading} onClick={() => setPage(page-1)}>上一页</Button><span>第 {page} / {Math.max(1, Math.ceil(listing.total / listing.page_size))} 页</span><Button tone="secondary" disabled={page*listing.page_size >= listing.total || busy || deleting || listingLoading} onClick={() => setPage(page+1)}>下一页</Button></div> : null}
    </Panel>
    {plan && (!scopedWorkKey || plan.work_key === scopedWorkKey) ? <div ref={planRef}><Panel title={`《${plan.title}》转存计划与结果`} description={`${modes[plan.mode]} · ${plan.reason}`}>
      <Notice>{plan.results ? "以下记录表示引擎对请求的响应。请在转存管理核实文件；提交成功不代表文件已经保存完成。" : "检查账号和保存位置后，点击提交。仓库必须完成同步；已有作品或相近名称会先要求核对。"}</Notice>
      {plan.results?.map(item => <article className="resource-card" key={item.drive}><h3>{item.drive === "baidu" ? "百度网盘" : "夸克网盘"} · {{submitted: "已提交，待核实文件", running: "执行中", existing: "仓库已有，已跳过", blocked: "暂不能提交", review: "需要核对", unknown: "结果不明，请勿重复操作", reserved: "提交处理中，请核对", failed: "提交失败"}[item.status] || item.status}</h3><p>{item.reason}</p><small>{item.scheduled ? "已登记定时任务" : "未登记定时任务"}{item.path ? ` · ${item.path}` : ""}{item.source_index ? ` · 使用第 ${item.source_index} 个来源` : ""}</small>{item.source_results?.length > 1 ? <ul>{item.source_results.map(source => <li key={source.source_index}>来源 {source.source_index}：{source.status}{source.requested_episodes?.length ? `，提交第 ${source.requested_episodes.join("、")} 集` : ""}{source.reason ? `，${source.reason}` : ""}</li>)}</ul> : null}</article>)}
      {plan.skipped_sources?.map(item => <p key={`${item.drive}:${item.source_order}`}>{driveLabel(item.drive)}来源 {item.source_order}：所选第 {item.episodes.join("、")} 集已在目标目录中，无需重复转存。</p>)}
      <a className="button secondary" href={resourceHref("updates", "settings", plan)}>选择通知群聊</a>
      {plan.blocked.map((item,index) => <p key={index}>{item.drive === "baidu" ? "百度：" : item.drive === "quark" ? "夸克：" : ""}{item.reason}</p>)}
      {plan.existing?.length ? <div className="resource-list">{plan.existing.map(task => <article className="resource-card" key={`${task.drive}:${task.task_key}`}><h3>{driveLabel(task.drive)} · {task.needs_review ? "任务候选需核对" : "已关联现有转存任务"}</h3><p>{candidateLabel(task)}</p><small>{task.needs_review ? "存在多个候选或任务版本已变化，确认前不会提交或复用。" : "沿用现有来源、账号和保存目录。"}</small><a className="button text" href={resourceHref("transfer", "tasks", plan)}>在转存任务中查看</a></article>)}</div> : null}
      {plan.tasks.length ? <>{plan.tasks.map(task => <article className="resource-card" key={`${task.drive}:${task.source_index}`}>
        <h3>{task.drive === "baidu" ? "百度网盘" : "夸克网盘"} · 来源 {task.source_order || 1}</h3>
        <dl className="resource-facts"><div><dt>执行方式</dt><dd>{task.execution === "scheduled" ? "按定时规则转存" : "单次转存"}</dd></div><div><dt>网盘账号</dt><dd>{task.payload.account_name}</dd></div><div><dt>保存位置</dt><dd>{task.payload.savepath}</dd></div></dl>
        <p>{task.start_episode ? `从第 ${task.start_episode} 集起转存未保存的剧集文件。` : task.requested_episodes?.length ? `本次提交第 ${task.requested_episodes.join("、")} 集。` : "已按目录中未保存的集数生成筛选。"}{task.skipped_episodes?.length ? `已跳过第 ${task.skipped_episodes.join("、")} 集。` : ""}</p>
      </article>)}{!plan.results ? <div className="form-actions">{plan.existing?.some(task => task.needs_review) ? <p className="error-inline" role="alert">任务候选存在歧义或版本变化，请先在转存任务中核对后再继续。</p> : <Button disabled={busy} onClick={submit}>提交可用网盘的转存任务</Button>}</div> : null}<details className="resource-corrections"><summary>查看任务配置</summary><pre className="resource-draft">{JSON.stringify(plan.tasks, null, 2)}</pre></details></> : plan.existing?.length ? <p>{plan.existing.some(task => task.needs_review) ? "请核对这部作品关联的转存任务。" : <>当前作品已使用现有转存任务，可<a href={resourceHref("updates", "settings", plan)}>配置更新通知</a>。</>}</p> : <p>暂时没有可生成的任务。请核对更新信息，并在<a href="#settings">基础配置</a>选择网盘账号和完成仓库同步。</p>}
    </Panel></div> : null}
    </section>
    {section === "register" ? <PageNotes title="作品登记说明">
        {scopedWorkKey ? <p>当前仅显示这部作品的登记资料。<a href={buildHashRoute("resources", "detail", {work_key: scopedWorkKey, resource_id: scopedResourceId})}>返回作品详情 →</a> · <a href="#resources/register">查看全部登记</a></p> : null}
        <p>相同作品和来源链接再次保存时更新已有记录。也可以从“自动选片”回填，核对后再登记。验证网盘新增剧集后，会按更新通知设置发送群消息。</p>
        <div className="updates-flow-links"><a href={buildHashRoute("updates", "settings", {work_key: scopedWorkKey, resource_id: scopedResourceId})}>配置更新后的群消息 →</a></div>
    </PageNotes> : null}
    {section === "auto-selection" ? <AutoSelectionPanel sources={sources} onCandidate={acceptCandidate} /> : null}
    <section className="module-pane" hidden={section !== "discovery"}>
      <DiscoveryPanel sources={sources} onCandidate={acceptCandidate} />
      <PageNotes title="辅助读取说明">提取来源页面后，可在作品登记里核对并保存。</PageNotes>
    </section>
    {remove ? <EngineModal title="删除已登记作品" onClose={closeDelete}>
      <p>确认删除《{remove.display_title || remove.title}》这条登记记录？</p>
      <p className="muted">删除后将停止这条登记对应的自动转存和更新通知。已存的网盘文件、转存记录和群消息历史会保留。</p>
      {deleteError ? <p className="error-inline" role="alert">{deleteError}</p> : null}
      <div className="engine-modal-footer"><Button type="button" tone="secondary" disabled={busy || deleting} onClick={closeDelete}>取消</Button><Button type="button" tone="danger" disabled={busy || deleting} onClick={deleteSelected}>{deleting ? "正在删除…" : "确认删除"}</Button></div>
    </EngineModal> : null}
  </>;
}
