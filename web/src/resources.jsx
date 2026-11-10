import { notify, useFeedbackError } from "./feedback";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { Button, Empty, Field, ModuleTabs, Notice, Panel, useModuleSection } from "./ui";
import { DiscoveryPanel } from "./discovery";
import { EngineModal } from "./engine-ui";
import { ResourceCatalogInfo, ResourceTitlePicker } from "./resource-title-picker";

const fresh = () => ({title: "", year: "", season: "", source_page: "", description: "", baidu_url: "", quark_url: "", baidu_folder: "", quark_folder: "", poster_url: ""});
const modes = {watch: "建议持续追更", once: "建议单次转存", review: "更新信息待确认"};
const seriesNames = {ongoing: "连载中", completed: "已完结", unknown: "未明确"};
const RESOURCE_SECTIONS = [["register", "登记作品"], ["records", "已登记作品"], ["discovery", "辅助读取"]];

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

export function ResourcesPage({ data, run, busy }) {
  const [section, selectSection] = useModuleSection("resources", RESOURCE_SECTIONS);
  const [form, setForm] = useState(fresh);
  const [correction, setCorrection] = useState({});
  const [preview, setPreview] = useState(null);
  const [listing, setListing] = useState({items: [], total: 0, page: 1, page_size: 20});
  const [error, setError] = useFeedbackError();
  const [plan, setPlan] = useState(null);
  const [catalogInfo, setCatalogInfo] = useState(null);
  const [prefilling, setPrefilling] = useState(false);
  const [prefillError, setPrefillError] = useFeedbackError();
  const [preset, setPreset] = useState("");
  const selectionRequest = useRef(0);
  const planRef = useRef(null);
  const [page, setPage] = useState(1);
  const [remove, setRemove] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const deleteRequest = useRef(false);
  const listRequest = useRef(0);
  const mounted = useRef(true);
  const sources = (data.settings.resource_sources || []).filter(item => item.enabled);
  const reload = useCallback(async () => {
    const request = ++listRequest.current;
    try {
      const result = await api(`resources?page=${page}`);
      if (!mounted.current || request !== listRequest.current) return;
      const lastPage = Math.max(1, Math.ceil(result.total / result.page_size));
      if (page > lastPage) { setPage(lastPage); return; }
      setListing(result); setError("");
    }
    catch (error) { if (mounted.current && request === listRequest.current) setError(error.message); }
  }, [page]);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; listRequest.current += 1; selectionRequest.current++; }; }, []);
  useEffect(() => { reload(); return () => { listRequest.current += 1; }; }, [reload]);
  useEffect(() => { if (plan) planRef.current?.scrollIntoView({block: "start"}); }, [plan]);
  function clearSelection() {
    selectionRequest.current++; setCatalogInfo(null); setPrefilling(false); setPrefillError(""); setPreset("");
  }
  const update = (key, value) => {
    if (key === "title" || prefilling) clearSelection();
    setForm(previous => ({...previous, [key]: value})); setPreview(null); setPlan(null);
  };
  function applyPreset(row, title) {
    const next = fresh();
    for (const key of Object.keys(next)) next[key] = row[key] ?? "";
    setForm({...next, title, id: row.id}); setCorrection(row.corrections || {});
    setPreview(row.analysis || null); setPlan(null); setPreset(String(row.id));
  }
  async function selectTitle(title) {
    const request = ++selectionRequest.current;
    setForm({...fresh(), title}); setCorrection({}); setPreview(null); setPlan(null);
    setCatalogInfo(null); setPreset(""); setPrefillError(""); setPrefilling(true);
    try {
      const result = await api(`resources/prefill?${new URLSearchParams({title})}`);
      if (!mounted.current || request !== selectionRequest.current) return;
      if (result.title !== title || !Array.isArray(result.records) || !Array.isArray(result.folders)
        || result.records.some(row => !Number.isSafeInteger(row.id) || row.id < 1)) {
        throw new Error("作品资料返回的片名或格式不正确，请重新选择");
      }
      setCatalogInfo(result);
      if (result.records.length === 1) applyPreset(result.records[0], title);
    } catch (failure) {
      if (mounted.current && request === selectionRequest.current) setPrefillError(failure.message);
    } finally {
      if (mounted.current && request === selectionRequest.current) setPrefilling(false);
    }
  }
  function selectPreset(identifier) {
    setPreset(identifier);
    const row = catalogInfo?.records.find(item => String(item.id) === identifier);
    if (row) applyPreset(row, catalogInfo.title);
  }
  const corrections = () => Object.fromEntries(Object.entries(correction).filter(([,value]) => value !== "" && value != null).map(([key,value]) => [key, key === "series_status" ? value : Number(value)]));
  const payload = () => ({...form, year: form.year === "" ? null : Number(form.year), season: form.season === "" ? null : Number(form.season), corrections: corrections()});
  function edit(row) {
    clearSelection();
    const next = fresh();
    for (const key of Object.keys(next)) next[key] = row[key] ?? "";
    next.title = row.display_title || row.title || "";
    setForm({...next, id: row.id}); setCorrection(row.corrections || {}); setPreview(row.analysis); setPlan(null);
    selectSection("register");
    window.scrollTo(0, 0);
  }
  async function save(event) {
    event.preventDefault();
    if (prefilling || (catalogInfo?.records.length > 1 && !preset)) return;
    const result = await run(() => api("resources", payload()), "已保存作品、来源链接与追更信息");
    if (result) {edit(result); await reload();}
  }
  async function analyze() {
    const result = await run(() => api("resources/analyze", {description: form.description, corrections: corrections()}), "");
    setPreview(result);
  }
  async function draft(row) {
    setPlan(null);
    const result = await run(() => api("resources/plan", {id: row.id}), "");
    if (result) { selectSection("records"); setPlan({...result, title: row.display_title || row.title}); }
  }
  async function submit() {
    const result = await run(() => api("resources/submit", {id: plan.resource_id}), "");
    if (result) {
      setPlan({...result, title: plan.title});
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
    setForm(next); setCorrection({}); setPreview(candidate.analysis || null); setPlan(null);
    selectSection("register");
    window.scrollTo(0, 0);
  }
  return <>
    <ModuleTabs module="resources" items={RESOURCE_SECTIONS} value={section} onChange={selectSection} busy={busy || deleting} />
    <Notice>自动选片已暂停。由你提供作品和来源链接，提交持续转存后，在“更新通知”选择群聊；实际保存并验证新增剧集后再自动通知。</Notice>
    <div className="updates-flow-links"><a href="#followup">查看追更进度与更新记录 →</a><a href="#updates">配置更新后的群消息 →</a></div>
    <section className="module-pane" hidden={section !== "register"}>
    <Panel title={form.id ? "编辑作品与来源链接" : "登记作品与来源链接"} description="选择已有正式片名回填资料，也可手动填写新作品与转存来源" action={form.id ? <Button tone="secondary" onClick={() => {clearSelection(); setForm(fresh()); setCorrection({}); setPreview(null); setPlan(null);}}>新增作品</Button> : null}>
      <form onSubmit={save}>
        <div className="form-grid">
          <Field label="正式作品名称" hint="点击显示所有已有片名，输入可筛选；选中后自动回填已有资料"><ResourceTitlePicker value={form.title} disabled={busy}
            onChange={value => update("title", value)} onSelect={selectTitle} /></Field>
          <Field label="年份" hint="登记持续追更时需要，用于区分同名作品"><input type="number" min="1800" max="2200" value={form.year} onChange={e => update("year", e.target.value)} /></Field>
          <Field label="季数" hint="没有分季时填写 1"><input type="number" min="1" value={form.season} onChange={e => update("season", e.target.value)} /></Field>
          <Field label="资源来源页面" hint="填写找到资源的具体页面，可留空"><input type="url" value={form.source_page} onChange={e => update("source_page", e.target.value)} /></Field>
          <Field label="海报地址（可选）" hint="保留来源页面的海报地址；当前群消息仍只发送文字"><input type="url" value={form.poster_url} onChange={e => update("poster_url", e.target.value)} /></Field>
        </div>
        {prefilling ? <p className="muted resource-prefill-status" role="status">正在读取《{form.title}》的已有资料…</p> : null}
        {prefillError ? <div className="error-inline resource-prefill-status" role="alert">{prefillError}<Button type="button" tone="text" disabled={busy || prefilling || !form.title.trim()} onClick={() => selectTitle(form.title)}>重新读取作品资料</Button></div> : null}
        {catalogInfo ? <div className="resource-prefill-summary">
          {catalogInfo.records.length > 1 ? <Field label="选择已登记资料" hint="同一片名有多份资料，请按年份、季数和来源选择后回填">
            <select value={preset} disabled={busy} onChange={event => selectPreset(event.target.value)}>
              <option value="" disabled>请选择一份已登记资料</option>
              {catalogInfo.records.map(row => <option key={row.id} value={row.id}>{row.year || "年份未填"} · {row.season ? `第 ${row.season} 季` : "季数未填"} · {row.baidu_url && row.quark_url ? "百度 + 夸克" : row.baidu_url ? "百度" : "夸克"} · 登记 #{row.id}</option>)}
            </select>
          </Field> : null}
          {preset ? <p className="resource-prefill-note" role="status">已回填登记 #{preset} 的资料，可修改后保存；来源链接沿用这份登记记录。</p>
            : !catalogInfo.records.length ? <p className="resource-prefill-note">已选中仓库正式片名。尚无已登记的来源资料，请补充转存来源、年份、季数和更新说明。</p> : null}
          <ResourceCatalogInfo value={catalogInfo} />
        </div> : null}
        <Field label="更新说明" hint="例如：1080p，连载中，共24集，更新至第8集。持续更新请写“连载中”，未知总集数可先不填写。"><textarea required rows={4} maxLength={20000} value={form.description} onChange={e => update("description", e.target.value)} /></Field>
        <div className="form-grid">
          <Field label="百度转存来源链接" hint="用于转存，不会直接发给群友；有提取码时请包含在链接中"><input type="url" value={form.baidu_url} onChange={e => update("baidu_url", e.target.value)} /></Field>
          <Field label="百度来源原文件夹名"><input value={form.baidu_folder} maxLength={255} onChange={e => update("baidu_folder", e.target.value)} /></Field>
          <Field label="夸克转存来源链接" hint="至少填写一个网盘；群消息使用自己的分享地址"><input type="url" value={form.quark_url} onChange={e => update("quark_url", e.target.value)} /></Field>
          <Field label="夸克来源原文件夹名"><input value={form.quark_folder} maxLength={255} onChange={e => update("quark_folder", e.target.value)} /></Field>
        </div>
        <details className="resource-corrections">
          <summary>修正识别结果（可选）</summary>
          <p>留空按资源说明识别；修正后仍保留原文。</p>
          <div className="form-grid">
            <Field label="修正作品状态"><select value={correction.series_status || ""} onChange={e => {setCorrection({...correction, series_status: e.target.value}); setPreview(null);}}><option value="">按原文识别</option><option value="ongoing">连载中</option><option value="completed">已完结</option><option value="unknown">未明确</option></select></Field>
            <Field label="修正资源集数"><input type="number" min="0" max="100000" value={correction.latest_episode ?? ""} onChange={e => {setCorrection({...correction, latest_episode: e.target.value}); setPreview(null);}} /></Field>
            <Field label="修正总集数"><input type="number" min="1" max="100000" value={correction.total_episodes ?? ""} onChange={e => {setCorrection({...correction, total_episodes: e.target.value}); setPreview(null);}} /></Field>
          </div>
        </details>
        <div className="form-actions"><Button type="button" tone="secondary" onClick={analyze} disabled={busy || prefilling || !form.description.trim()}>识别更新信息</Button><Button type="submit" disabled={busy || prefilling || Boolean(catalogInfo?.records.length > 1 && !preset)}>保存作品与链接</Button>{form.id ? <Button type="button" tone="secondary" disabled={busy} onClick={() => selectSection("records")}>查看已登记作品</Button> : null}</div>
        <Progress value={preview} />
      </form>
    </Panel>
    </section>
    <section className="module-pane" hidden={section !== "records"}>
      <Panel title="已登记作品" description={`共 ${listing.total} 条 · 相同作品和来源链接再次保存时更新已有记录`} action={<Button tone="secondary" onClick={reload} disabled={busy || deleting}>刷新记录</Button>}>
      {error ? <p role="alert">{error}</p> : null}
      {!listing.items.length ? <Empty title="还没有登记作品" description="先填写片名、来源链接和更新说明，再准备持续转存任务。" action={<Button onClick={() => selectSection("register")}>登记作品</Button>} /> : <div className="resource-list">{listing.items.map(row => <article className="resource-card" key={row.id}>
        <div className="resource-card-heading"><div><h3>{row.display_title || row.title}</h3>{row.display_title && row.display_title !== row.title ? <small className="muted">登记时片名：{row.title}</small> : null}<small>{[row.year, row.season ? `第${row.season}季` : ""].filter(Boolean).join(" · ") || "年份与季数未填写"}</small>{row.title_error ? <small className="error-inline" role="alert">正式片名暂时无法核对：{row.title_error}</small> : null}</div><div className="resource-actions"><Button tone="secondary" disabled={busy || deleting} onClick={() => edit(row)}>查看与修正</Button><Button tone="secondary" disabled={busy || deleting} onClick={() => draft(row)}>准备转存</Button><Button tone="danger" disabled={busy || deleting} onClick={() => { setRemove(row); setDeleteError(""); }} aria-label={`删除已登记作品${row.display_title || row.title}`}>删除</Button></div></div>
        <Progress value={row.analysis} />
        <blockquote className="resource-evidence">{row.description}</blockquote>
        <div className="resource-source">{row.source_page ? <a href={row.source_page} target="_blank" rel="noreferrer">查看资源来源</a> : <span>未记录来源页面</span>}<span>最近记录：{new Date(row.updated_at).toLocaleString("zh-CN")}</span></div>
      </article>)}</div>}
      {listing.total > listing.page_size ? <div className="form-actions"><Button tone="secondary" disabled={page === 1 || busy || deleting} onClick={() => setPage(page-1)}>上一页</Button><span>第 {page} 页</span><Button tone="secondary" disabled={page*listing.page_size >= listing.total || busy || deleting} onClick={() => setPage(page+1)}>下一页</Button></div> : null}
    </Panel>
    {plan ? <div ref={planRef}><Panel title={`《${plan.title}》转存计划与结果`} description={`${modes[plan.mode]} · ${plan.reason}`}>
      <Notice>{plan.results ? "以下记录表示引擎对请求的响应。请在转存管理核实文件；提交成功不代表文件已经保存完成。" : "检查账号和保存位置后，点击提交。仓库必须完成同步；已有作品或相近名称会先要求核对。"}</Notice>
      {plan.results?.map(item => <article className="resource-card" key={item.drive}><h3>{item.drive === "baidu" ? "百度网盘" : "夸克网盘"} · {{submitted: "已提交，待核实文件", running: "执行中", existing: "仓库已有，已跳过", blocked: "暂不能提交", review: "需要核对", unknown: "结果不明，请勿重复操作", reserved: "提交处理中，请核对", failed: "提交失败"}[item.status] || item.status}</h3><p>{item.reason}</p><small>{item.scheduled ? "已登记定时任务" : "未登记定时任务"}{item.path ? ` · ${item.path}` : ""}</small></article>)}
      {plan.followups?.map(item => <p key={item.drive}>{item.drive === "baidu" ? "百度" : "夸克"}追更管理：{item.registered ? "已登记，可查看更新记录与完结归档" : item.reason}</p>)}
      {plan.followups?.some(item => item.registered) ? <div className="updates-next-step"><strong>下一步：选择接收更新的群聊</strong><p>首次完整核对只建立基线。之后实际新增的剧集通过自有分享验证，才会生成群消息。</p><a className="button primary" href="#updates">配置更新通知</a></div> : null}
      {plan.blocked.map((item,index) => <p key={index}>{item.drive === "baidu" ? "百度：" : item.drive === "quark" ? "夸克：" : ""}{item.reason}</p>)}
      {plan.tasks.length ? <>{plan.tasks.map(task => <article className="resource-card" key={task.drive}>
        <h3>{task.drive === "baidu" ? "百度网盘" : "夸克网盘"}</h3>
        <dl className="resource-facts"><div><dt>执行方式</dt><dd>{task.execution === "scheduled" ? "定时检查，持续追更" : "单次转存"}</dd></div><div><dt>网盘账号</dt><dd>{task.payload.account_name}</dd></div><div><dt>保存位置</dt><dd>{task.payload.savepath}</dd></div></dl>
        <p>保留原文件夹名称，并检查子目录中的新增内容。</p>
      </article>)}{!plan.results ? <div className="form-actions"><Button disabled={busy} onClick={submit}>提交可用网盘的转存任务</Button></div> : null}<details className="resource-corrections"><summary>查看任务配置</summary><pre className="resource-draft">{JSON.stringify(plan.tasks, null, 2)}</pre></details></> : <p>暂时没有可生成的任务。请核对更新信息、原文件夹名称，并在<a href="#settings">基础配置</a>选择网盘账号和完成仓库同步。</p>}
    </Panel></div> : null}
    </section>
    <section className="module-pane" hidden={section !== "discovery"}>
      <Notice>辅助读取为可选步骤。从你提供的页面提取内容后，会切换到“登记作品”，由你核对与保存。</Notice>
      <DiscoveryPanel sources={sources} onCandidate={acceptCandidate} />
    </section>
    {remove ? <EngineModal title="删除已登记作品" onClose={closeDelete}>
      <p>确认删除《{remove.display_title || remove.title}》这条登记记录？</p>
      <p className="muted">此操作删除填写的登记信息。已有转存任务、追更、通知和执行记录，以及网盘文件会保留；如需停止任务或通知，请到对应模块处理。</p>
      {deleteError ? <p className="error-inline" role="alert">{deleteError}</p> : null}
      <div className="engine-modal-footer"><Button type="button" tone="secondary" disabled={busy || deleting} onClick={closeDelete}>取消</Button><Button type="button" tone="danger" disabled={busy || deleting} onClick={deleteSelected}>{deleting ? "正在删除…" : "确认删除"}</Button></div>
    </EngineModal> : null}
  </>;
}
