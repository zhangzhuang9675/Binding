import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { notify, useFeedbackError } from "./feedback";
import { driveName } from "./remote";
import { EngineModal } from "./engine-ui";
import { Button, Empty, Icon, Notice, Panel } from "./ui";
import { autoFormalTitle } from "./catalog-title-model";

const METRICS = [["views", "浏览"], ["downloads", "下载"], ["saves", "保存"]];
const directorySegmenter = typeof Intl.Segmenter === "function"
  ? new Intl.Segmenter("zh-CN", { granularity: "grapheme" }) : null;
const compactDirectoryText = value => {
  const characters = directorySegmenter
    ? Array.from(directorySegmenter.segment(value), item => item.segment) : Array.from(value);
  return characters.length > 15 ? `${characters.slice(0, 14).join("")}…` : value;
};

// The integrated engine serializes share verification with transfer work.
// Keep catalog reads in one queue, with explicit copy actions ahead of previews.
const shareQueue = [];
let activeShare = false;
const shareCache = new Map();
const statisticsCache = new Map();
function nextShare() {
  if (activeShare || !shareQueue.length) return;
  const job = shareQueue.shift();
  activeShare = true;
  Promise.resolve().then(() => job.cancelled ? null : job.run())
    .then(job.resolve, job.reject)
    .finally(() => { activeShare = false; nextShare(); });
}
function scheduleShare(run, explicit) {
  const job = { run, cancelled: false };
  const promise = new Promise((resolve, reject) => { job.resolve = resolve; job.reject = reject; });
  if (explicit) shareQueue.unshift(job); else shareQueue.push(job);
  nextShare();
  return { promise, cancel: () => { job.cancelled = true; } };
}

function accountStatistics(group, force = false) {
  const key = `${group.drive}:${group.account}`;
  const cached = statisticsCache.get(key);
  if (!force && cached?.result) return Promise.resolve(cached.result);
  if (!force && cached?.promise) return cached.promise;
  const promise = api("inventory/statistics", { drive: group.drive, account: group.account })
    .then(result => {
      statisticsCache.set(key, { result });
      return result;
    })
    .catch(error => {
      const current = statisticsCache.get(key);
      if (current?.promise === promise) statisticsCache.delete(key);
      throw error;
    });
  statisticsCache.set(key, { promise });
  return promise;
}

function StatisticsCells({ folder, group, statistics, statisticsLoading }) {
  const entry = Object.hasOwn(statistics?.folder_stats || {}, folder.folder_id) ? statistics.folder_stats[folder.folder_id] : null;
  const unavailable = !folder.folder_id ? "虚拟父目录不参与统计，请展开查看真实目录"
    : !group.share_enabled ? "请先关联并同步此网盘账号"
      : statisticsLoading ? "正在读取网盘统计"
        : statistics?.state === "unavailable" || statistics?.state === "unsupported" ? statistics.reason || "网盘暂未提供统计"
          : !entry ? "没有可对应到此目录的统计记录，暂不显示为 0"
            : entry.share_count === 0 ? "网盘中未找到此目录的可识别分享记录"
              : `合计 ${entry.share_count} 条可识别分享记录，次数不代表去重人数${statistics?.complete === false ? "；分享记录未完整读取" : ""}`;
  return METRICS.map(([key, label]) => {
    const value = group.share_enabled && folder.folder_id && !statisticsLoading
      && !["unavailable", "unsupported"].includes(statistics?.state) ? entry?.[key] : null;
    const known = Number.isSafeInteger(value) && value >= 0;
    const reason = known || entry?.state === "no_shares" ? unavailable : entry && !statisticsLoading && !["unavailable", "unsupported"].includes(statistics?.state)
      ? statistics?.reason || `网盘未提供此目录的${label}次数` : unavailable;
    const formatted = known ? `${statistics?.complete === false ? "≥" : ""}${value.toLocaleString("zh-CN")}` : "--";
    return <span key={key} className={`catalog-stat-cell ${known ? "known" : "muted"}`} title={`${label}：${formatted}；${reason}`}
      aria-label={`${folder.name}${label}：${formatted}；${reason}`}>
      <span className="catalog-stat-label">{label}</span><span className="catalog-stat-value">{formatted}</span>
    </span>;
  });
}

function FolderList({ folders, group, search, version, busy, label, statistics, statisticsLoading, nested = false }) {
  return <div className={`catalog-folder-list${nested ? " nested" : ""}`} role="list" aria-label={label} tabIndex={0}>
    {folders.map(folder => <FolderRow key={`${folder.folder_id}:${folder.path}`} folder={folder} group={group} search={search} version={version} busy={busy} statistics={statistics} statisticsLoading={statisticsLoading} />)}
  </div>;
}

const titleMetadata = folder => ({
  formal_title: typeof folder.formal_title === "string" ? folder.formal_title : folder.name,
  title_customized: folder.title_customized === true,
  title_revision: Number.isSafeInteger(folder.title_revision) && folder.title_revision >= 0 ? folder.title_revision : 0,
});

function CatalogFolderActions({ folder, group, busy, share, sharing, shareError, shareDisabled, copyingLink, onCopyLink, onGetLink }) {
  const [metadata, setMetadata] = useState(() => titleMetadata(folder));
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const editRevision = useRef(0);
  const [saving, setSaving] = useState(false);
  const savePending = useRef(false);
  const savePromise = useRef(null);
  const cancelBlur = useRef(false);
  const [saveError, setSaveError] = useFeedbackError();
  const [previewOpen, setPreviewOpen] = useState(false);
  const [preview, setPreview] = useState(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useFeedbackError();
  const [copying, setCopying] = useState(false);
  const copyPending = useRef(false);
  const previewPending = useRef(false);
  const previewRequest = useRef(0);
  const previewJob = useRef(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; previewRequest.current++; previewJob.current?.cancel(); };
  }, []);
  useEffect(() => {
    setMetadata(titleMetadata(folder));
  }, [folder.name, folder.formal_title, folder.title_customized, folder.title_revision]);

  const identity = { drive: group.drive, account: group.account, folder_id: folder.folder_id, path: folder.path };
  const editable = !busy && Boolean(folder.folder_id);
  function openEditor() {
    if (!editable || savePending.current) return;
    cancelBlur.current = false;
    setDraft(metadata.formal_title); editRevision.current = metadata.title_revision;
    setSaveError(""); setEditing(true);
  }
  function cancelEditor() {
    if (savePending.current) return;
    cancelBlur.current = true;
    setDraft(metadata.formal_title); setSaveError(""); setEditing(false);
  }
  function saveTitle(value) {
    if (savePending.current) return savePromise.current;
    const title = value === null ? null : value.trim();
    if (title !== null && (!title || Array.from(title).length > 200 || /[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(title))) {
      setSaveError("正式片名需为 1–200 个字符，不能包含换行或控制字符");
      return Promise.resolve(false);
    }
    if (title === metadata.formal_title) {
      setSaveError(""); setEditing(false);
      return Promise.resolve(true);
    }
    const revision = editRevision.current;
    savePending.current = true; setSaving(true); setSaveError("");
    savePromise.current = (async () => {
      try {
        const result = await api("inventory/title", { ...identity, formal_title: title, title_revision: revision });
        if (!mounted.current) return false;
        if (typeof result.formal_title !== "string" || !result.formal_title.trim()
          || typeof result.title_customized !== "boolean" || !Number.isSafeInteger(result.title_revision)
          || result.title_revision !== revision + 1) {
          throw new Error("片名保存结果格式不正确，请刷新目录后核对");
        }
        editRevision.current = result.title_revision;
        setMetadata(result); setEditing(false);
        window.dispatchEvent(new CustomEvent("binding-catalog-title-updated", { detail: { ...identity, ...result } }));
        notify(title === null ? "正式片名已恢复为目录名称" : "正式片名已保存，后续分享和更新通知将使用此片名");
        return true;
      } catch (failure) {
        if (mounted.current) setSaveError(failure.message);
        return false;
      } finally {
        savePending.current = false; savePromise.current = null;
        if (mounted.current) setSaving(false);
      }
    })();
    return savePromise.current;
  }
  async function resetTitle() {
    if (editing || savePending.current) {
      if (!await (savePromise.current || saveTitle(draft))) return;
    } else {
      editRevision.current = metadata.title_revision;
    }
    if (mounted.current) await saveTitle(null);
  }
  function closePreview() {
    previewRequest.current++; previewJob.current?.cancel();
    setPreviewOpen(false); setPreviewLoading(false); setPreview(null); setPreviewError("");
  }
  async function loadPreview(copy = false) {
    if (previewPending.current || copyPending.current) return;
    previewPending.current = true;
    const request = ++previewRequest.current;
    previewJob.current?.cancel();
    setPreviewLoading(true); setPreviewError("");
    try {
      // Both preview and direct copy must wait for the inline title save.
      if (editing || savePending.current) {
        if (!await (savePromise.current || saveTitle(draft))) return;
      }
      if (!mounted.current || request !== previewRequest.current) return;
      if (!copy) setPreviewOpen(true);
      setPreview(null);
      const job = scheduleShare(() => mounted.current && request === previewRequest.current
        ? api("inventory/share-preview", { ...identity, refresh: false }) : null, true);
      previewJob.current = job;
      const result = await job.promise;
      if (!mounted.current || request !== previewRequest.current || !result) return;
      if (result.sent !== false || (result.links_verified !== true && result.links_verified_online !== true) || typeof result.text !== "string"
        || !result.text.trim() || typeof result.formal_title !== "string" || !result.formal_title.trim()) {
        throw new Error("分享文案或网盘链接尚未通过核对，请重试");
      }
      setPreview(result);
      if (copy) {
        copyPending.current = true; setCopying(true);
        try {
          await navigator.clipboard.writeText(result.text);
        } catch {
          throw new Error("剪贴板复制失败，请选中文案手动复制");
        }
        if (mounted.current && request === previewRequest.current) {
          notify("分享文案已复制，片名采用当前正式片名");
          if (result.warnings?.length) setPreviewOpen(true);
        }
      }
    } catch (failure) {
      if (mounted.current && request === previewRequest.current) {
        setPreviewOpen(true); setPreviewError(failure.message);
      }
    } finally {
      previewPending.current = false; copyPending.current = false;
      if (mounted.current && request === previewRequest.current) {
        setPreviewLoading(false); setCopying(false);
      }
    }
  }
  async function copyPreview() {
    if (!preview?.text || copyPending.current) return;
    const request = previewRequest.current;
    copyPending.current = true; setCopying(true); setPreviewError("");
    try {
      await navigator.clipboard.writeText(preview.text);
      if (mounted.current && request === previewRequest.current) notify("分享文案已复制，片名采用当前正式片名");
    } catch {
      if (mounted.current && request === previewRequest.current) setPreviewError("剪贴板复制失败，请选中文案手动复制");
    } finally {
      copyPending.current = false;
      if (mounted.current) setCopying(false);
    }
  }

  return <><div className={`catalog-formal-title${editing ? " editing" : ""}`}>
    <span className="catalog-formal-label">正式片名</span>
    {editing ? <input className="catalog-formal-input" autoFocus value={draft} readOnly={saving}
      aria-label={`${folder.name}的正式片名`} aria-busy={saving} aria-invalid={Boolean(saveError)}
      title={saving ? "正在保存正式片名…" : "点击其他位置或按回车保存，Esc 取消"} autoComplete="off"
      onFocus={event => event.currentTarget.select()}
      onChange={event => { setDraft(event.target.value); setSaveError(""); }}
      onBlur={() => { if (!cancelBlur.current) saveTitle(draft); }}
      onKeyDown={event => {
        if (event.nativeEvent.isComposing || event.keyCode === 229) return;
        if (event.key === "Enter") { event.preventDefault(); event.currentTarget.blur(); }
        else if (event.key === "Escape") { event.preventDefault(); cancelEditor(); }
      }} /> : folder.folder_id ? <button type="button" className="catalog-formal-name catalog-formal-edit"
      title={metadata.formal_title} disabled={!editable || saving} onClick={openEditor}
      aria-label={`编辑${folder.name}的正式片名`}>{compactDirectoryText(metadata.formal_title)}</button>
      : <span className="catalog-formal-name" title={metadata.formal_title}>{compactDirectoryText(metadata.formal_title)}</span>}
    {saveError ? <span className="catalog-title-save-error" role="alert" title={saveError}>未保存：{saveError}</span>
      : folder.folder_id ? metadata.title_customized ? <div className="catalog-title-actions">
        <Button type="button" tone="text" disabled={!editable} onClick={resetTitle}
          aria-label={`恢复${folder.name}的目录名称`}>恢复默认</Button>
      </div> : null : <span className="catalog-title-unavailable">展开后修改真实目录</span>}
    {previewOpen ? <EngineModal title="分享文案预览" onClose={closePreview}>
      <div className="catalog-title-form">
        {previewLoading ? <p className="muted" role="status">正在核对同一正式片名的已有分享链接…</p> : null}
        {preview ? <>
          <p className="catalog-title-original">分享片名：<strong>{preview.formal_title}</strong></p>
          <textarea aria-label="分享文案" className="catalog-share-preview" readOnly value={preview.text}
            rows={9} onFocus={event => event.target.select()} />
        </> : null}
        {previewError ? <div className="error-inline" role="alert">{previewError}</div> : null}
        {preview?.warnings?.length ? <div role="status" className="muted">{preview.warnings.map((reason, index) => <p key={index}>{reason}</p>)}</div> : null}
        <p className="muted">只合并正式片名完全一致的已有永久分享链接，文案标题采用该正式片名；没有链接的网盘不展示。</p>
        <div className="catalog-modal-actions">
          <Button type="button" tone="secondary" onClick={closePreview}>关闭</Button>
          {!preview && !previewLoading ? <Button type="button" onClick={() => loadPreview()}>重新生成</Button> : null}
          <Button type="button" disabled={!preview || previewLoading || copying} onClick={copyPreview}>{copying ? "复制中…" : "复制文案"}</Button>
        </div>
      </div>
    </EngineModal> : null}
  </div>
    <div className="catalog-share-field">
      {share ? <button type="button" className="catalog-share-link" disabled={shareDisabled || copyingLink}
        aria-label={`复制${folder.name}的永久分享链接`} title={`点击复制永久分享链接（含提取码）：${share}`}
        onClick={onCopyLink}>{share}</button>
        : !shareDisabled ? <button type="button" className="catalog-share-link catalog-share-get"
          onClick={onGetLink} title={shareError || "先核对已有永久分享，没有时再创建"}
          aria-label={`获取${folder.name}的永久分享链接`}>{shareError ? "重试获取永久分享链接" : "获取永久分享链接"}</button>
          : <span className="catalog-share-placeholder" role={sharing ? "status" : undefined}
            title={shareError || undefined}>{!folder.folder_id ? "父目录未收录，展开查看子目录" : !group.share_enabled ? "关联并同步账号后可获取" : sharing ? "正在自动获取永久链接…" : "永久分享链接将自动获取"}</span>}
      <Button type="button" className="catalog-share-copy" disabled={shareDisabled || previewLoading || copying}
        aria-label={`复制${folder.name}的分享文案`} title="复制当前正式片名和同名作品已有的永久分享链接"
        onClick={() => loadPreview(true)}>{copying ? "复制中…" : previewLoading ? "生成中…" : "复制文案"}</Button>
    </div>
  </>;
}

function FolderRow({ folder, group, search, version, busy, statistics, statisticsLoading }) {
  const [open, setOpen] = useState(false);
  const [identityOpen, setIdentityOpen] = useState(false);
  const [children, setChildren] = useState(null);
  const [loading, setLoading] = useState(false);
  const [retry, setRetry] = useState(0);
  const [error, setError] = useFeedbackError();
  const [shareError, setShareError] = useFeedbackError();
  const shareKey = `${group.drive}:${group.account}:${folder.folder_id}:${folder.path}`;
  const [share, setShare] = useState(() => shareCache.get(shareKey) || "");
  const [sharing, setSharing] = useState(false);
  const [copyingLink, setCopyingLink] = useState(false);
  const linkCopyPending = useRef(false);
  const shareRequest = useRef(false);
  const shareJob = useRef(null);
  const autoStarted = useRef(false);
  const rowElement = useRef(null);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; shareJob.current?.cancel(); }; }, []);
  useEffect(() => { setShare(shareCache.get(shareKey) || ""); }, [shareKey, version]);
  useEffect(() => {
    if (!open) return;
    let active = true;
    setLoading(true); setError("");
    const query = new URLSearchParams({ drive: group.drive, account: group.account, parent: folder.path, search });
    api(`inventory/tree?${query}`).then(result => {
      if (active) setChildren(result.folders || []);
    }).catch(e => { if (active) setError(e.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [open, folder.path, group.drive, group.account, search, version, retry]);

  async function copyLink() {
    if (!share || linkCopyPending.current) return;
    linkCopyPending.current = true; setCopyingLink(true); setShareError("");
    try {
      await navigator.clipboard.writeText(share);
      if (mounted.current) notify("永久分享链接已复制，链接包含提取码（如有）");
    } catch {
      if (mounted.current) setShareError("剪贴板复制失败，请选中链接手动复制");
    } finally {
      linkCopyPending.current = false;
      if (mounted.current) setCopyingLink(false);
    }
  }

  async function resolveShare(automatic = false) {
    if (shareRequest.current) return;
    if (automatic && shareCache.has(shareKey)) {
      setShare(shareCache.get(shareKey));
      autoStarted.current = true;
      return;
    }
    shareRequest.current = true;
    autoStarted.current = true;
    setSharing(true); setShareError("");
    let url = "";
    try {
      const job = scheduleShare(() => mounted.current ? api("remote/share", {
        drive: group.drive, account: group.account, folder_id: folder.folder_id, path: folder.path,
        refresh: !automatic,
      }) : null, !automatic);
      shareJob.current = job;
      const result = await job.promise;
      if (!mounted.current || !result) return;
      if (result.state !== "verified" || result.permanent !== true || !result.url) throw new Error("网盘尚未确认永久分享链接，请稍后再试");
      url = result.url; shareCache.set(shareKey, url); setShare(url);
      if (!automatic) notify("已获取并核对永久分享链接，点击链接即可复制");
    } catch (e) {
      if (mounted.current) {
        if (!url) setShare("");
        setShareError(e.message);
      }
    } finally {
      shareRequest.current = false;
      if (mounted.current) setSharing(false);
    }
  }
  useEffect(() => {
    if (busy || !group.share_enabled || !folder.folder_id || autoStarted.current) return;
    const element = rowElement.current;
    if (!element) return;
    if (!window.IntersectionObserver) { resolveShare(true); return; }
    const observer = new IntersectionObserver(entries => {
      if (!entries.some(entry => entry.isIntersecting) || autoStarted.current) return;
      observer.disconnect();
      resolveShare(true);
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [busy, group.share_enabled, folder.folder_id, folder.path, group.drive, group.account]);
  const shareDisabled = busy || sharing || !group.share_enabled || !folder.folder_id;

  return <article ref={rowElement} className="catalog-folder-item" role="listitem">
    <div className="catalog-folder-row">
      <div className="catalog-folder-identity">
        <button type="button" className="catalog-folder-toggle" disabled={!folder.has_children}
          aria-label={`${open ? "收起" : "展开"}${folder.name}`} aria-expanded={folder.has_children ? open : undefined}
          onClick={() => setOpen(value => !value)} title={folder.name}>
          <span className={`catalog-expander ${open ? "open" : ""} ${!folder.has_children ? "leaf" : ""}`}><Icon name="arrow" size={13} /></span>
          <Icon name="catalog" size={19} />
          <span className={`catalog-folder-title ${folder.matched ? "matched" : ""}`} title={folder.name}>{compactDirectoryText(folder.name)}</span>
        </button>
        <button type="button" className="catalog-folder-details catalog-path-details" title="查看完整名称和路径"
          aria-label={`查看${folder.name}的完整名称和路径`} onClick={() => setIdentityOpen(true)}>查看详情</button>
      </div>
      <StatisticsCells folder={folder} group={group} statistics={statistics} statisticsLoading={statisticsLoading} />
      <CatalogFolderActions folder={folder} group={group} busy={busy} share={share} sharing={sharing}
        shareError={shareError} shareDisabled={shareDisabled} copyingLink={copyingLink}
        onCopyLink={copyLink} onGetLink={() => resolveShare()} />
    </div>
    {shareError ? <div className="catalog-row-error" role="alert">{shareError}</div> : null}
    {identityOpen ? <EngineModal title="目录详情" onClose={() => setIdentityOpen(false)}><dl className="catalog-full-identity"><dt>目录名称</dt><dd>{folder.name}</dd><dt>完整路径</dt><dd>{folder.path}</dd></dl><div className="align-right"><Button tone="secondary" onClick={() => setIdentityOpen(false)}>关闭</Button></div></EngineModal> : null}
    {open ? <div className="catalog-folder-children">
      {loading ? <p className="muted" role="status">正在读取子目录…</p> : error ? <div className="catalog-row-error" role="alert">{error}<Button type="button" tone="text" onClick={() => setRetry(value => value + 1)}>重新读取</Button></div>
        : children?.length ? <FolderList folders={children} group={group} search={search} version={version} busy={busy} label={`${folder.name}的子目录`} statistics={statistics} statisticsLoading={statisticsLoading} nested />
          : <p className="muted">{search ? "当前搜索条件下没有子目录" : "没有已收录的子目录"}</p>}
    </div> : null}
  </article>;
}

function CatalogAccount({ group, search, version, busy }) {
  const [statistics, setStatistics] = useState(null);
  const [statisticsLoading, setStatisticsLoading] = useState(false);
  const [retry, setRetry] = useState(0);
  const [error, setError] = useFeedbackError();
  useEffect(() => {
    let active = true;
    setStatistics(null); setError("");
    if (!group.share_enabled) { setStatisticsLoading(false); return () => { active = false; }; }
    setStatisticsLoading(true);
    accountStatistics(group, retry > 0).then(result => {
      if (!active) return;
      if (result.drive !== group.drive || result.account !== group.account
        || !["available", "partial", "unavailable", "unsupported"].includes(result.state)) {
        throw new Error("网盘统计返回的账号或格式不一致，请重新读取");
      }
      setStatistics(result);
      if (result.state === "unavailable" || result.state === "partial") setError(result.reason || "网盘统计未能完整读取，请稍后重试");
    }).catch(failure => { if (active) { setStatistics({ state: "unavailable", reason: failure.message }); setError(failure.message); } })
      .finally(() => { if (active) setStatisticsLoading(false); });
    return () => { active = false; };
  }, [group.drive, group.account, group.share_enabled, retry]);
  const updated = statistics?.updated_at ? new Date(statistics.updated_at) : null;
  const updatedLabel = updated && !Number.isNaN(updated.getTime()) ? updated.toLocaleString("zh-CN", { hour12: false }) : "";
  return <section className="catalog-account" aria-label={`${driveName(group.drive)} · ${group.account}`}>
    <div className="catalog-account-head"><strong>{driveName(group.drive)} · {group.account}</strong><span>{group.folders.length} 个一级目录</span></div>
    <div className="catalog-statistics-meta">
      <span>浏览 / 下载 / 保存：合计此目录全部可识别分享记录的次数，非去重人数</span>
      {statisticsLoading ? <span role="status">正在读取网盘统计…</span>
        : !group.share_enabled ? <span>关联并同步账号后可读取统计</span>
          : updatedLabel ? <span>统计时间：<time dateTime={statistics.updated_at}>{updatedLabel}</time></span> : null}
      {group.share_enabled ? <Button type="button" tone="text" disabled={statisticsLoading} onClick={() => setRetry(value => value + 1)}
        aria-label={`重新读取${group.account}的统计`}>{statisticsLoading ? "读取中…" : error ? "重试统计" : "刷新统计"}</Button> : null}
    </div>
    {error ? <div className="catalog-statistics-error" role="alert">{error}</div>
      : statistics?.reason ? <p className="catalog-statistics-hint">{statistics.reason}</p> : null}
    <div className="catalog-column-head" aria-hidden="true"><span>目录名称</span><span className="catalog-stat-heading">浏览</span><span className="catalog-stat-heading">下载</span><span className="catalog-stat-heading">保存</span><span>正式片名</span><span>永久分享链接</span></div>
    {group.folders.length ? <FolderList folders={group.folders} group={group} search={search} version={version} busy={busy} label={`${group.account}的一级目录`} statistics={statistics} statisticsLoading={statisticsLoading} /> : <p className="muted catalog-account-empty">暂无已收录目录，请同步账号后查看。</p>}
  </section>;
}

function catalogWorkGroups(groups) {
  const works = new Map();
  for (const group of groups) {
    const folders = Array.isArray(group.folders) ? group.folders : [];
    const sourceFolders = folders.length ? folders : [{
      name: "未识别正式片名", formal_title: "未识别正式片名", folder_id: "", path: "",
    }];
    for (const folder of sourceFolders) {
      const rawTitle = typeof folder.formal_title === "string" && folder.formal_title.trim()
        ? folder.formal_title.trim() : folder.name || "未识别正式片名";
      const title = folder.title_customized === true
        ? rawTitle : folder.display_title || autoFormalTitle(rawTitle) || rawTitle;
      let work = works.get(title);
      if (!work) {
        work = { title, accounts: [], drives: { baidu: false, quark: false } };
        works.set(title, work);
      }
      let account = work.accounts.find(item => item.drive === group.drive && item.account === group.account);
      if (!account) {
        account = { ...group, folders: [], total: 0 };
        work.accounts.push(account);
      }
      if (folder.folder_id || folder.path) {
        account.folders.push(folder);
        if (group.drive === "baidu" || group.drive === "quark") work.drives[group.drive] = true;
      }
      account.total = account.folders.length;
    }
  }
  return [...works.values()].sort((left, right) => left.title.localeCompare(right.title, "zh-CN"));
}

function CatalogWorkRow({ work, search, version, busy }) {
  const [open, setOpen] = useState(false);
  const [copying, setCopying] = useState(false);
  const folderCount = work.accounts.reduce((sum, group) => sum + group.folders.length, 0);
  const copyTarget = work.accounts.flatMap(group => group.folders.map(folder => ({ group, folder })))
    .find(({ folder }) => folder.folder_id && folder.path);
  async function copyText() {
    if (!copyTarget || busy || copying) return;
    setCopying(true);
    try {
      const { group, folder } = copyTarget;
      const result = await api("inventory/share-preview", {
        drive: group.drive, account: group.account, folder_id: folder.folder_id, path: folder.path, refresh: false,
      });
      if (!result || result.sent !== false || result.links_verified !== true
        || typeof result.text !== "string" || !result.text.trim()) {
        throw new Error("分享文案尚未通过核对，请先在目录详情中获取永久分享链接");
      }
      await navigator.clipboard.writeText(result.text);
      notify("分享文案已复制，片名采用当前正式片名");
    } catch (failure) {
      notify(failure.message || "分享文案复制失败，请重试", "error");
    } finally {
      setCopying(false);
    }
  }
  return <article className={`catalog-work-row${open ? " open" : ""}`}>
    <div className="catalog-work-row-head">
      <button type="button" className="catalog-work-row-title" onClick={() => setOpen(value => !value)} aria-expanded={open}>
        <span className={`catalog-expander ${open ? "open" : ""}`}><Icon name="arrow" size={13} /></span>
        <strong title={work.title}>{work.title}</strong>
      </button>
      <span className={`catalog-work-drive-value ${work.drives.baidu ? "available" : "unavailable"}`}>{work.drives.baidu ? "有" : "无"}</span>
      <span className={`catalog-work-drive-value ${work.drives.quark ? "available" : "unavailable"}`}>{work.drives.quark ? "有" : "无"}</span>
      <span className="catalog-work-count">{folderCount} 个一级目录</span>
      <Button type="button" tone="text" disabled={!copyTarget || busy || copying} onClick={copyText}>
        {copying ? "复制中…" : "复制文案"}
      </Button>
    </div>
    {open ? <div className="catalog-work-row-details">
      {work.accounts.map(group => <CatalogAccount key={`${work.title}:${group.drive}:${group.account}`} group={group} search={search} version={version} busy={busy} />)}
    </div> : null}
  </article>;
}

export function CatalogInventory({ data, busy, onAccounts }) {
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [tree, setTree] = useState(null);
  const [loading, setLoading] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const refreshPending = useRef(false);
  const mounted = useRef(true);
  const [error, setError] = useFeedbackError();
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    function onTitleUpdated(event) {
      const detail = event.detail || {};
      if (!detail.drive || !detail.account || !detail.folder_id || !detail.path || typeof detail.formal_title !== "string") return;
      setTree(previous => {
        if (!previous?.groups) return previous;
        const same = folder => folder.drive === detail.drive && folder.account === detail.account
          && folder.folder_id === detail.folder_id && folder.path === detail.path;
        return { ...previous, groups: previous.groups.map(group => ({
          ...group,
          folders: group.folders.map(folder => same(folder) ? {
            ...folder, formal_title: detail.formal_title, title_customized: detail.title_customized === true,
            title_revision: Number.isSafeInteger(detail.title_revision) ? detail.title_revision : folder.title_revision,
          } : folder),
        })) };
      });
    }
    window.addEventListener("binding-catalog-title-updated", onTitleUpdated);
    return () => window.removeEventListener("binding-catalog-title-updated", onTitleUpdated);
  }, []);
  const remoteVersion = JSON.stringify(data.remote?.accounts || []);
  const folderCount = data.counts?.folders;
  useEffect(() => {
    let active = true;
    setLoading(true); setError("");
    api(`inventory/tree?${new URLSearchParams({ search })}`).then(result => {
      if (active) setTree(result);
    }).catch(e => { if (active) setError(e.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [search, remoteVersion, folderCount, refresh]);
  const groups = tree?.groups || [];
  const works = catalogWorkGroups(groups);
  const version = `${remoteVersion}:${folderCount}:${refresh}`;
  async function refreshCatalog() {
    if (refreshPending.current || busy || loading) return;
    refreshPending.current = true; setRefreshing(true); setError("");
    try {
      shareCache.clear();
      statisticsCache.clear();
      await api("inventory/shares/refresh", {});
      if (!mounted.current) return;
      setLoading(true); setRefresh(value => value + 1);
      notify("已提交目录刷新，正在重新读取分享链接");
    } catch (failure) {
      if (mounted.current) setError(failure.message);
    } finally {
      refreshPending.current = false;
      if (mounted.current) setRefreshing(false);
    }
  }
  return <Panel title="作品仓库" description="按正式片名查看所有网盘和账号的一级目录，点击目录名称展开下一级"
    action={<div className="inline-actions"><Button type="button" tone="secondary" disabled={busy || loading || refreshing} onClick={refreshCatalog}>{refreshing ? "刷新中…" : "刷新目录"}</Button><Button tone="secondary" disabled={busy || refreshing} onClick={onAccounts}>同步账号</Button></div>}>
    <form className="searchbar" onSubmit={event => { event.preventDefault(); setSearch(query.trim()); setRefresh(value => value + 1); }}>
      <input aria-label="搜索文件夹" placeholder="搜索目录名称、正式片名或路径" value={query} onChange={event => setQuery(event.target.value)} />
      <Button tone="secondary" type="submit" disabled={loading || refreshing}>搜索</Button>
    </form>
    {error ? <div className="error-inline" role="alert">{error}<Button tone="text" onClick={() => setRefresh(value => value + 1)}>重试</Button></div> : null}
    {loading || refreshing ? <p className="muted" role="status">{refreshing ? "正在刷新目录和分享链接…" : "正在读取仓库目录…"}</p> : !groups.length ? <Empty title={search ? "未找到匹配的文件夹" : "仓库索引还是空的"} description={search ? "换一个名称或路径关键词试试。" : "关联并同步网盘账号，或导入已有目录清单。"} /> : <div className="catalog-work-list" role="table" aria-label="作品仓库列表">
      <div className="catalog-work-list-head" role="row">
        <span role="columnheader">作品</span><span role="columnheader">百度网盘</span><span role="columnheader">夸克网盘</span><span role="columnheader">目录数量</span><span role="columnheader">复制文案</span>
      </div>
      {works.map(work => <CatalogWorkRow key={`${search}:${work.title}`} work={work} search={search} version={version} busy={busy} />)}
    </div>}
    <Notice>作品按一行列表展示，点击作品名称或“查看目录”展开网盘目录。子目录默认折叠，每个列表最多展示 10 行高度，更多内容可在列表内滚动。已获取的永久分享链接会持续保存，刷新页面、搜索和复制文案均沿用已保存的链接；只有点击“刷新目录”才重新读取。点击链接复制地址，右侧“复制文案”复制正式片名一致的已有链接文案。尚未获取的目录会首次获取，也可点击获取或重试，失败时显示原因。</Notice>
    <p className="muted catalog-index-hint">默认作品分组和仓库搜索会自动去掉英文、媒体质量标签和特殊符号，保留中文及数字；已手动设置的正式片名不自动改写。这个清理只用于分组和搜索，网盘原目录名和已保存的正式片名仍可在目录行中核对。</p>
    <p className="muted catalog-index-hint">正式片名默认使用目录名称，点击片名即可编辑，点击其他位置或按回车自动保存，Esc 取消；新生成的分享文案和更新通知使用正式片名。百度和夸克目录会合并到同一正式片名下，目录索引仍保留各网盘原名。扫描尚未完成时，未找到目录不代表网盘中没有该作品。</p>
    <p className="muted catalog-index-hint">统计由网盘提供，范围为能准确对应到此目录的分享记录；多目录混合分享等无法单独归属的记录不计入。0 表示已读取到零次，-- 表示暂无可确认的数据；网盘统计可能存在延迟。</p>
  </Panel>;
}
