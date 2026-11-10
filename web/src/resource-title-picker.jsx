import React, { useEffect, useId, useRef, useState } from "react";
import { api } from "./api";
import { Button } from "./ui";
import { notify, useFeedbackError } from "./feedback";
import { driveName } from "./remote";

export function ResourceTitlePicker({ value, disabled, onChange, onSelect }) {
  const listId = useId();
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState([]);
  const [filter, setFilter] = useState("");
  const [active, setActive] = useState(-1);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useFeedbackError();
  const pending = useRef(false);
  const mounted = useRef(true);
  const options = items.filter(item => item.title.toLocaleLowerCase().includes(filter.trim().toLocaleLowerCase()));
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    if (open && active >= 0) document.getElementById(`${listId}-${active}`)?.scrollIntoView({ block: "nearest" });
  }, [open, active, listId]);

  async function readTitles() {
    if (pending.current) return;
    pending.current = true; setLoading(true); setError("");
    try {
      const result = await api("resources/titles");
      if (!Array.isArray(result.items) || result.items.some(item => typeof item.title !== "string" || !item.title.trim())) {
        throw new Error("正式片名列表格式不正确，请重试");
      }
      if (mounted.current) { setItems(result.items); setActive(-1); }
    } catch (failure) {
      if (mounted.current) { setItems([]); setError(failure.message); }
    } finally {
      pending.current = false;
      if (mounted.current) setLoading(false);
    }
  }
  function showAll() {
    setFilter(""); setActive(-1); setOpen(true); readTitles();
  }
  function choose(title) {
    setOpen(false); setActive(-1); onSelect(title);
  }
  return <div className="resource-title-picker" onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) { setOpen(false); setActive(-1); }
  }}>
    <input required maxLength={200} role="combobox" aria-autocomplete="list" aria-expanded={open}
      aria-controls={open ? listId : undefined} aria-activedescendant={open && active >= 0 && options[active] ? `${listId}-${active}` : undefined}
      aria-label="正式作品名称" autoComplete="off" disabled={disabled} value={value}
      onFocus={showAll} onClick={() => { if (!open) showAll(); }}
      onChange={event => { onChange(event.target.value); setFilter(event.target.value); setOpen(true); setActive(-1); }}
      onKeyDown={event => {
        if (event.nativeEvent.isComposing || event.keyCode === 229) return;
        if (event.key === "Escape") { event.preventDefault(); setOpen(false); setActive(-1); }
        else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          if (!open) { showAll(); return; }
          if (options.length) setActive(previous => event.key === "ArrowDown"
            ? (previous + 1) % options.length : previous <= 0 ? options.length - 1 : previous - 1);
        } else if (event.key === "Enter" && open) {
          event.preventDefault();
          if (options[active]) choose(options[active].title);
          else if (options.length === 1) choose(options[0].title);
        }
      }} placeholder="点击选择已有正式片名，也可输入新片名" />
    {open ? <div className="resource-title-dropdown">
      {loading ? <p role="status">正在读取正式片名…</p> : error ? <div className="resource-title-load-error" role="alert">
        <p>{error}</p><Button type="button" tone="text" onClick={readTitles}>重试读取片名</Button>
      </div> : null}
      <div className="resource-title-options" id={listId} role="listbox" aria-label="现有正式片名" aria-busy={loading}>
        {!loading && !error ? options.map((item, index) => <button key={item.title} id={`${listId}-${index}`}
          type="button" role="option" aria-label={item.title} aria-selected={active === index} tabIndex={-1}
          className={active === index ? "active" : ""} onMouseDown={event => event.preventDefault()}
          onClick={event => { event.preventDefault(); choose(item.title); }}>
          <span>{item.title}</span><small>{item.folder_count ? `${item.folder_count} 个仓库目录` : ""}{item.folder_count && item.record_count ? " · " : ""}{item.record_count ? `${item.record_count} 份已登记资料` : ""}</small>
        </button>) : null}
      </div>
      {!loading && !error ? <p className="resource-title-count">{options.length ? `共 ${options.length} 个正式片名，选择后回填已有资料` : "暂无匹配片名，可继续手动输入"}</p> : null}
    </div> : null}
  </div>;
}

export function ResourceCatalogInfo({ value }) {
  if (!value?.folders?.length && !value?.warnings?.length) return null;
  async function copyLink(url) {
    try { await navigator.clipboard.writeText(url); notify("自有永久分享链接已复制"); }
    catch { notify("剪贴板复制失败，请选中链接手动复制", "error"); }
  }
  return <div className="resource-catalog-info">
    {value.folders?.length ? <details open>
      <summary>对应仓库目录与自有分享链接</summary>
      <p>这里是你自己的仓库信息；转存来源使用下方已登记的来源链接。</p>
      <div className="resource-catalog-folders">{value.folders.map(folder => <div key={`${folder.drive}:${folder.account}:${folder.folder_id}:${folder.path}`}>
        <strong>{driveName(folder.drive)} · {folder.account}</strong>
        <span title={folder.path}>{folder.path}</span>
        {folder.share_url ? <button type="button" className="resource-owned-link" title="点击复制自有分享链接"
          onClick={() => copyLink(folder.share_url)} aria-label={`复制${folder.account} ${folder.name}的自有分享链接`}>{folder.share_url}</button>
          : <small>尚无已保存的自有分享链接</small>}
      </div>)}</div>
    </details> : null}
    {value.warnings?.map((warning, index) => <p key={index} className="muted">{warning}</p>)}
  </div>;
}
