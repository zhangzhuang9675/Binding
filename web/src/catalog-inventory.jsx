import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { notify, useFeedbackError } from "./feedback";
import { driveName } from "./remote";
import { Button, Empty, Icon, Notice, Panel } from "./ui";

function FolderList({ folders, group, search, version, busy, label }) {
  return <div className="catalog-folder-list" role="list" aria-label={label} tabIndex={0}>
    {folders.map(folder => <FolderRow key={`${folder.folder_id}:${folder.path}`} folder={folder} group={group} search={search} version={version} busy={busy} />)}
  </div>;
}

function FolderRow({ folder, group, search, version, busy }) {
  const [open, setOpen] = useState(false);
  const [children, setChildren] = useState(null);
  const [loading, setLoading] = useState(false);
  const [retry, setRetry] = useState(0);
  const [error, setError] = useFeedbackError();
  const [shareError, setShareError] = useFeedbackError();
  const [share, setShare] = useState("");
  const [sharing, setSharing] = useState(false);
  const shareRequest = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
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

  async function resolveShare(copy = false) {
    if (shareRequest.current) return;
    shareRequest.current = true;
    setSharing(true); setShareError("");
    let url = "";
    try {
      const result = await api("remote/share", {
        drive: group.drive, account: group.account, folder_id: folder.folder_id, path: folder.path,
      });
      if (!mounted.current) return;
      if (result.state !== "verified" || result.permanent !== true || !result.url) throw new Error("网盘尚未确认永久分享链接，请稍后再试");
      url = result.url; setShare(url);
      if (copy) {
        await navigator.clipboard.writeText(url);
        if (mounted.current) notify("永久分享链接已复制，链接包含提取码（如有）");
      } else {
        notify("已获取并核对永久分享链接");
      }
    } catch (e) {
      if (mounted.current) {
        if (!url) setShare("");
        setShareError(url ? "链接已获取，剪贴板复制失败，请选中链接手动复制" : e.message);
      }
    } finally {
      shareRequest.current = false;
      if (mounted.current) setSharing(false);
    }
  }
  const shareDisabled = busy || sharing || !group.share_enabled || !folder.folder_id;

  return <article className="catalog-folder-item" role="listitem">
    <div className="catalog-folder-row">
      <button type="button" className="catalog-folder-toggle" disabled={!folder.has_children}
        aria-label={`${open ? "收起" : "展开"}${folder.name}`} aria-expanded={folder.has_children ? open : undefined}
        onClick={() => setOpen(value => !value)} title={folder.path}>
        <span className={`catalog-expander ${open ? "open" : ""} ${!folder.has_children ? "leaf" : ""}`}><Icon name="arrow" size={13} /></span>
        <Icon name="catalog" size={19} />
        <span className={`catalog-folder-title ${folder.matched ? "matched" : ""}`}>{folder.name}</span>
      </button>
      <span className="catalog-folder-path" title={folder.path}>{folder.path}</span>
      <div className="catalog-share-field">
        {share ? <input aria-label={`${folder.name}的永久分享链接`} value={share} readOnly onFocus={event => event.target.select()} />
          : <button type="button" className="catalog-share-get" disabled={shareDisabled} onClick={() => resolveShare(false)}
            aria-label={`获取${folder.name}的永久分享链接`}>{!folder.folder_id ? "父目录未收录，展开查看子目录" : !group.share_enabled ? "关联并同步账号后可获取" : sharing ? "正在核对永久分享…" : "获取永久分享链接"}</button>}
        <Button type="button" tone="text" disabled={shareDisabled}
          onClick={() => resolveShare(true)}>{sharing ? "获取中…" : share ? "复制链接" : "获取并复制"}</Button>
      </div>
    </div>
    {shareError ? <div className="catalog-row-error" role="alert">{shareError}</div> : null}
    {open ? <div className="catalog-folder-children">
      {loading ? <p className="muted" role="status">正在读取子目录…</p> : error ? <div className="catalog-row-error" role="alert">{error}<Button type="button" tone="text" onClick={() => setRetry(value => value + 1)}>重新读取</Button></div>
        : children?.length ? <FolderList folders={children} group={group} search={search} version={version} busy={busy} label={`${folder.name}的子目录`} />
          : <p className="muted">{search ? "当前搜索条件下没有子目录" : "没有已收录的子目录"}</p>}
    </div> : null}
  </article>;
}

export function CatalogInventory({ data, busy, onAccounts, onMatching }) {
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [tree, setTree] = useState(null);
  const [drive, setDrive] = useState("");
  const [loading, setLoading] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useFeedbackError();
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
  const drives = [...new Set(groups.map(group => group.drive))];
  const selected = drives.includes(drive) ? drive : drives[0];
  const visible = groups.filter(group => group.drive === selected);
  const version = `${remoteVersion}:${folderCount}:${refresh}`;
  const refreshCatalog = () => setRefresh(value => value + 1);
  return <Panel title="作品仓库" description="按网盘和账号查看一级目录，点击目录名称展开下一级"
    action={<div className="inline-actions"><Button type="button" tone="secondary" disabled={busy || loading} onClick={refreshCatalog}>刷新目录</Button><Button tone="secondary" disabled={busy} onClick={onAccounts}>同步账号</Button><Button tone="secondary" disabled={busy} onClick={onMatching}>核对片名</Button></div>}>
    <form className="searchbar" onSubmit={event => { event.preventDefault(); setSearch(query.trim()); setRefresh(value => value + 1); }}>
      <input aria-label="搜索文件夹" placeholder="搜索名称或路径，保留所属一级目录" value={query} onChange={event => setQuery(event.target.value)} />
      <Button tone="secondary" type="submit" disabled={loading}>搜索</Button>
    </form>
    {error ? <div className="error-inline" role="alert">{error}<Button tone="text" onClick={() => setRefresh(value => value + 1)}>重试</Button></div> : null}
    {loading ? <p className="muted" role="status">正在读取仓库目录…</p> : !groups.length ? <Empty title={search ? "未找到匹配的文件夹" : "仓库索引还是空的"} description={search ? "换一个名称或路径关键词试试。" : "关联并同步网盘账号，或导入已有目录清单。"} /> : <>
      <div className="catalog-drive-tabs" role="tablist" aria-label="仓库网盘">{drives.map(kind => <button type="button" role="tab" key={kind} aria-selected={kind === selected}
        className={kind === selected ? "active" : ""} onClick={() => setDrive(kind)}>{driveName(kind)}<span>{groups.filter(group => group.drive === kind).reduce((sum, group) => sum + group.folders.length, 0)} 个一级目录</span></button>)}</div>
      {visible.map(group => <section className="catalog-account" key={`${search}:${group.drive}:${group.account}`} aria-label={`${driveName(group.drive)} · ${group.account}`}>
        <div className="catalog-account-head"><strong>{group.account}</strong><span>{group.folders.length} 个一级目录 · 共收录 {group.total} 个目录</span></div>
        <div className="catalog-column-head" aria-hidden="true"><span>目录名称</span><span>路径</span><span>永久分享链接</span></div>
        {group.folders.length ? <FolderList folders={group.folders} group={group} search={search} version={version} busy={busy} label={`${group.account}的一级目录`} /> : <p className="muted catalog-account-empty">暂无已收录目录，请同步账号后查看。</p>}
      </section>)}
    </>}
    <Notice>子目录默认折叠，每个列表最多展示 10 行高度，更多内容可在列表内滚动。获取和复制都会先核对已有永久分享，有则复用，没有才创建；网盘限制分享或无法确认有效期时会显示原因。</Notice>
    <p className="muted catalog-index-hint">目录索引来自已关联账号和导入清单，保留网盘原名。扫描尚未完成时，未找到目录不代表网盘中没有该作品。</p>
  </Panel>;
}
