import React, { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import { notify, useFeedbackError } from "./feedback";
import { driveName } from "./remote";
import { EngineModal } from "./engine-ui";
import { Button, Empty, Icon, PageNotes, Panel } from "./ui";
import { autoFormalTitle } from "./catalog-title-model";

const METRICS = [["views", "浏览"], ["downloads", "下载"], ["saves", "保存"]];
const updateTimeFormat = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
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

function FolderList({ folders, group, search, version, busy, label, nested = false }) {
  return <div className={`catalog-folder-list${nested ? " nested" : ""}`} role="list" aria-label={label} tabIndex={0}>
    {folders.map(folder => <FolderRow key={`${folder.folder_id}:${folder.path}`} folder={folder} group={group} search={search} version={version} busy={busy} />)}
  </div>;
}

const titleMetadata = folder => ({
  formal_title: typeof folder.formal_title === "string" ? folder.formal_title : folder.name,
  title_customized: folder.title_customized === true,
  title_revision: Number.isSafeInteger(folder.title_revision) && folder.title_revision >= 0 ? folder.title_revision : 0,
});
const titleUpdates = detail => (Array.isArray(detail?.synced_folders) && detail.synced_folders.length
  ? detail.synced_folders : [detail]).filter(item => item && item.drive && item.account && item.folder_id && item.path
    && typeof item.formal_title === "string");
const applyTitleUpdates = (folders, updates) => folders.map(folder => {
  const update = updates.find(item => item.drive === folder.drive && item.account === folder.account
    && item.folder_id === folder.folder_id && item.path === folder.path);
  return update ? {
    ...folder, formal_title: update.formal_title, title_customized: update.title_customized === true,
    title_revision: Number.isSafeInteger(update.title_revision) ? update.title_revision : folder.title_revision,
  } : folder;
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
        notify(title === null ? "正式片名已恢复为清理后的目录名称" : "正式片名已保存，后续分享和更新通知将使用此片名");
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
          aria-label={`恢复${folder.name}的默认正式片名`}>恢复默认</Button>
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

function FolderRow({ folder, group, search, version, busy }) {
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
  useEffect(() => {
    function onTitleUpdated(event) {
      const updates = titleUpdates(event.detail);
      if (!updates.length) return;
      setChildren(previous => previous ? applyTitleUpdates(previous, updates) : previous);
    }
    window.addEventListener("binding-catalog-title-updated", onTitleUpdated);
    return () => window.removeEventListener("binding-catalog-title-updated", onTitleUpdated);
  }, []);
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
      <CatalogFolderActions folder={folder} group={group} busy={busy} share={share} sharing={sharing}
        shareError={shareError} shareDisabled={shareDisabled} copyingLink={copyingLink}
        onCopyLink={copyLink} onGetLink={() => resolveShare()} />
    </div>
    {shareError ? <div className="catalog-row-error" role="alert">{shareError}</div> : null}
    {identityOpen ? <EngineModal title="目录详情" onClose={() => setIdentityOpen(false)}><dl className="catalog-full-identity"><dt>目录名称</dt><dd>{folder.name}</dd><dt>完整路径</dt><dd>{folder.path}</dd></dl><div className="align-right"><Button tone="secondary" onClick={() => setIdentityOpen(false)}>关闭</Button></div></EngineModal> : null}
    {open ? <div className="catalog-folder-children">
      {loading ? <p className="muted" role="status">正在读取子目录…</p> : error ? <div className="catalog-row-error" role="alert">{error}<Button type="button" tone="text" onClick={() => setRetry(value => value + 1)}>重新读取</Button></div>
        : children?.length ? <FolderList folders={children} group={group} search={search} version={version} busy={busy} label={`${folder.name}的子目录`} nested />
          : <p className="muted">{search ? "当前搜索条件下没有子目录" : "没有已收录的子目录"}</p>}
    </div> : null}
  </article>;
}

function CatalogAccount({ group, search, version, busy }) {
  return <section className="catalog-account" aria-label={`${driveName(group.drive)} · ${group.account}`}>
    <div className="catalog-account-head"><strong>{driveName(group.drive)} · {group.account}</strong><span>{group.folders.length} 个起始目录下的一级目录</span></div>
    <div className="catalog-column-head" aria-hidden="true"><span>目录名称</span><span>正式片名</span><span>永久分享链接</span></div>
    {group.folders.length ? <FolderList folders={group.folders} group={group} search={search} version={version} busy={busy} label={`${group.account}起始目录下的一级目录`} /> : <p className="muted catalog-account-empty">暂无已收录目录，请同步账号后查看。</p>}
  </section>;
}

function catalogWorkGroups(groups, order) {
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
        work = { title, accounts: [], drives: { baidu: false, quark: false }, latestFileMs: null };
        works.set(title, work);
      }
      let account = work.accounts.find(item => item.drive === group.drive && item.account === group.account);
      if (!account) {
        account = { ...group, folders: [], total: 0 };
        work.accounts.push(account);
      }
      if (folder.folder_id || folder.path) {
        if (Number.isSafeInteger(folder.work_latest_file_ms) && folder.work_latest_file_ms > 0) {
          work.latestFileMs = Math.max(work.latestFileMs || 0, folder.work_latest_file_ms);
        }
        account.folders.push(folder);
        if (group.drive === "baidu" || group.drive === "quark") work.drives[group.drive] = true;
      }
      account.total = account.folders.length;
    }
  }
  return [...works.values()].sort((left, right) => {
    if (order !== "title" && left.latestFileMs !== right.latestFileMs) {
      if (left.latestFileMs === null) return 1;
      if (right.latestFileMs === null) return -1;
      return order === "oldest" ? left.latestFileMs - right.latestFileMs : right.latestFileMs - left.latestFileMs;
    }
    return left.title.localeCompare(right.title, "zh-CN");
  });
}

function CatalogWorkRow({ work, search, version, busy }) {
  const [open, setOpen] = useState(false);
  const [copying, setCopying] = useState(false);
  const [workStatistics, setWorkStatistics] = useState({ loading: true, values: {}, known: {}, complete: false, error: "" });
  const statisticsKey = work.accounts.map(group => `${group.drive}:${group.account}:${group.share_enabled ? "linked" : "unlinked"}:${group.folders.map(folder => `${folder.folder_id}:${folder.path}`).join(",")}`).join("|");
  const folderCount = work.accounts.reduce((sum, group) => sum + group.folders.length, 0);
  const copyTarget = work.accounts.flatMap(group => group.folders.map(folder => ({ group, folder })))
    .find(({ folder }) => folder.folder_id && folder.path);
  useEffect(() => {
    let active = true;
    setWorkStatistics({ loading: true, values: {}, known: {}, complete: false, error: "" });
    const groups = work.accounts.filter(group => group.share_enabled);
    if (!groups.length) {
      setWorkStatistics({ loading: false, values: {}, known: {}, complete: false, error: "未关联账号，暂时无法读取统计" });
      return () => { active = false; };
    }
    Promise.all(groups.map(group => accountStatistics(group).catch(error => ({ error }))))
      .then(results => {
        if (!active) return;
        const values = Object.fromEntries(METRICS.map(([key]) => [key, 0]));
        const known = Object.fromEntries(METRICS.map(([key]) => [key, false]));
        let complete = true;
        let error = "";
        groups.forEach((group, index) => {
          const result = results[index];
          if (!result || result.error || !["available", "partial"].includes(result.state)) {
            complete = false;
            error = result?.error?.message || result?.reason || "网盘统计暂时无法读取";
            return;
          }
          if (result.complete !== true || result.state === "partial") complete = false;
          for (const folder of group.folders) {
            const entry = result.folder_stats?.[folder.folder_id];
            for (const [key] of METRICS) {
              if (Number.isSafeInteger(entry?.[key]) && entry[key] >= 0) {
                values[key] += entry[key];
                known[key] = true;
              } else {
                complete = false;
              }
            }
          }
        });
        setWorkStatistics({ loading: false, values, known, complete, error });
      });
    return () => { active = false; };
  }, [statisticsKey, version]);
  const statisticCells = METRICS.map(([key, label]) => {
    const known = !workStatistics.loading && workStatistics.known[key];
    const formatted = known
      ? `${workStatistics.complete ? "" : "≥"}${workStatistics.values[key].toLocaleString("zh-CN")}`
      : workStatistics.loading ? "读取中…" : "--";
    const reason = workStatistics.error || (known
      ? "合计同一正式片名下所有已识别目录的分享记录次数，次数不代表去重人数"
      : "暂时没有可确认的数据");
    return <span key={key} className={`catalog-work-stat ${known ? "known" : "muted"}`} title={`${label}：${formatted}；${reason}`}
      aria-label={`${work.title}${label}：${formatted}；${reason}`}>
      <span className="catalog-stat-label">{label}</span><span className="catalog-stat-value">{formatted}</span>
    </span>;
  });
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
      <span className="catalog-work-updated" title="两盘已索引文件中最新的修改时间（北京时间）">
        <span className="catalog-updated-label">最近更新 </span>
        {work.latestFileMs ? <time dateTime={new Date(work.latestFileMs).toISOString()}>{updateTimeFormat.format(work.latestFileMs)}</time> : "暂无数据"}
      </span>
      {statisticCells}
      <span data-drive-label="百度" className={`catalog-work-drive-value ${work.drives.baidu ? "available" : "unavailable"}`}>{work.drives.baidu ? "有" : "无"}</span>
      <span data-drive-label="夸克" className={`catalog-work-drive-value ${work.drives.quark ? "available" : "unavailable"}`}>{work.drives.quark ? "有" : "无"}</span>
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

export function CatalogInventory({ data, busy, onAccounts, focusDrive = "", focusAccount = "", focusPath = "" }) {
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [order, setOrder] = useState("newest");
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
      const updates = titleUpdates(event.detail);
      if (!updates.length) return;
      setRefresh(value => value + 1);
      setTree(previous => {
        if (!previous?.groups) return previous;
        return { ...previous, groups: previous.groups.map(group => ({
          ...group,
          folders: applyTitleUpdates(group.folders, updates),
        })) };
      });
    }
    window.addEventListener("binding-catalog-title-updated", onTitleUpdated);
    return () => window.removeEventListener("binding-catalog-title-updated", onTitleUpdated);
  }, []);
  const focused = Boolean(focusDrive || focusAccount || focusPath);
  const focusLabel = focusDrive && focusAccount
    ? `${driveName(focusDrive)} · ${focusAccount}${focusPath ? ` · ${focusPath}` : ""}`
    : focusPath ? `${focusDrive ? driveName(focusDrive) : "按目录路径"} · ${focusPath}` : "";
  const remoteVersion = JSON.stringify(data.remote?.accounts || []);
  const folderCount = data.counts?.folders;
  useEffect(() => {
    let active = true;
    setLoading(true); setError("");
    const scopedAccount = Boolean(focusDrive && focusAccount);
    const params = new URLSearchParams({ search: scopedAccount ? search || scopedName : search || focusPath });
    if (scopedAccount) {
      params.set("drive", focusDrive);
      params.set("account", focusAccount);
      params.set("parent", focusPath || "/");
    }
    api(`inventory/tree?${params}`).then(result => {
      if (!active) return;
      if (scopedAccount) {
        const remoteAccount = (data.remote?.accounts || []).find(item => item.drive === focusDrive && item.account === focusAccount);
        setTree({
          ...result,
          groups: [{
            drive: focusDrive,
            account: focusAccount,
            folders: Array.isArray(result?.folders) ? result.folders : [],
            total: result?.total || 0,
            share_enabled: Boolean(remoteAccount?.enabled && remoteAccount?.linked),
          }],
        });
      } else if (focusDrive && Array.isArray(result?.groups)) {
        setTree({ ...result, groups: result.groups.filter(group => group.drive === focusDrive) });
      } else {
        setTree(result);
      }
    }).catch(e => { if (active) setError(e.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [search, focusDrive, focusAccount, focusPath, remoteVersion, folderCount, refresh]);
  const works = useMemo(() => catalogWorkGroups(tree?.groups || [], order), [tree, order]);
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
  return <Panel title="作品仓库"
    action={<div className="inline-actions"><Button type="button" tone="secondary" disabled={busy || loading || refreshing} onClick={refreshCatalog}>{refreshing ? "刷新中…" : "刷新目录"}</Button><Button tone="secondary" disabled={busy || refreshing} onClick={onAccounts}>同步账号</Button></div>}>
    {focused ? <p className="muted catalog-focus-note" role="status">当前核对范围：{focusLabel}。<a href="#catalog/inventory">查看完整仓库</a></p> : null}
    <div className="catalog-list-controls">
      <form className="searchbar" onSubmit={event => { event.preventDefault(); setSearch(query.trim()); setRefresh(value => value + 1); }}>
        <input aria-label="搜索文件夹" placeholder="搜索目录名称、正式片名或路径" value={query} onChange={event => setQuery(event.target.value)} />
        <Button tone="secondary" type="submit" disabled={loading || refreshing}>搜索</Button>
      </form>
      <label>作品排序
        <select value={order} onChange={event => setOrder(event.target.value)}>
          <option value="newest">最新更新优先</option>
          <option value="oldest">最早更新优先</option>
          <option value="title">按片名排序</option>
        </select>
      </label>
    </div>
    {error ? <div className="error-inline" role="alert">{error}<Button tone="text" onClick={() => setRefresh(value => value + 1)}>重试</Button></div> : null}
    {loading || refreshing ? <p className="muted" role="status">{refreshing ? "正在刷新目录和分享链接…" : "正在读取仓库目录…"}</p> : !works.length ? <Empty title={focused ? "没有找到目标目录" : search ? "未找到匹配的文件夹" : "仓库索引还是空的"} description={focused ? "请刷新仓库，或检查任务使用的网盘账号和保存目录。" : search ? "换一个名称或路径关键词试试。" : "关联并同步网盘账号，或导入已有目录清单。"} /> : <div className="catalog-work-list" role="table" aria-label="作品仓库列表">
      <div className="catalog-work-list-head" role="row">
        <span role="columnheader" aria-sort={order === "title" ? "ascending" : undefined}>作品</span>
        <span role="columnheader" aria-sort={order === "title" ? undefined : order === "oldest" ? "ascending" : "descending"}>最近更新</span>
        <span role="columnheader">浏览</span><span role="columnheader">下载</span><span role="columnheader">保存</span><span role="columnheader">百度网盘</span><span role="columnheader">夸克网盘</span><span role="columnheader">目录数量</span><span role="columnheader">复制文案</span>
      </div>
      {works.map(work => <CatalogWorkRow key={`${search}:${work.title}`} work={work} search={search} version={version} busy={busy} />)}
    </div>}
    <PageNotes title="片名、分享与统计说明">
      <p>百度和夸克的同名作品合并为一行。展开作品可查看同步起始目录下的文件夹。扫描完成前，部分目录可能尚未收录。</p>
      <p>默认片名取自目录名，保留中文和数字，去掉英文、画质标签和特殊符号。点击正式片名可修改，按回车或移开焦点保存，Esc 取消。分享文案和更新通知使用这个片名。</p>
      <p>点击链接复制地址，点击「复制文案」可复制该作品已有的分享链接。需要重新获取链接时，点击「刷新目录」。</p>
      <p>浏览、下载和保存分别累计可归属到该作品的分享次数。0 表示已确认零次，-- 表示暂无可确认的数据。网盘统计可能有延迟。</p>
    </PageNotes>
  </Panel>;
}
