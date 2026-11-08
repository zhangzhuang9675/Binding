import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { Button, Empty, Field, Notice, Panel } from "./ui";
import { DiscoveryPanel } from "./discovery";

const fresh = () => ({title: "", year: "", season: "", source_page: "", description: "", baidu_url: "", quark_url: "", baidu_folder: "", quark_folder: "", poster_url: ""});
const modes = {watch: "建议持续追更", once: "建议单次转存", review: "更新信息待确认"};
const seriesNames = {ongoing: "连载中", completed: "已完结", unknown: "未明确"};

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
  const [form, setForm] = useState(fresh);
  const [correction, setCorrection] = useState({});
  const [preview, setPreview] = useState(null);
  const [listing, setListing] = useState({items: [], total: 0, page: 1, page_size: 20});
  const [error, setError] = useState("");
  const [plan, setPlan] = useState(null);
  const planRef = useRef(null);
  const [page, setPage] = useState(1);
  const sources = (data.settings.resource_sources || []).filter(item => item.enabled);
  const reload = useCallback(async () => {
    try { setListing(await api(`resources?page=${page}`)); setError(""); }
    catch (error) { setError(error.message); }
  }, [page]);
  useEffect(() => { reload(); }, [reload]);
  useEffect(() => { if (plan) planRef.current?.scrollIntoView({block: "start"}); }, [plan]);
  const update = (key, value) => {setForm(previous => ({...previous, [key]: value})); setPreview(null); setPlan(null);};
  const corrections = () => Object.fromEntries(Object.entries(correction).filter(([,value]) => value !== "" && value != null).map(([key,value]) => [key, key === "series_status" ? value : Number(value)]));
  const payload = () => ({...form, year: form.year === "" ? null : Number(form.year), season: form.season === "" ? null : Number(form.season), corrections: corrections()});
  function edit(row) {
    const next = fresh();
    for (const key of Object.keys(next)) next[key] = row[key] ?? "";
    setForm({...next, id: row.id}); setCorrection(row.corrections || {}); setPreview(row.analysis); setPlan(null);
    window.scrollTo(0, 0);
  }
  async function save(event) {
    event.preventDefault();
    const result = await run(() => api("resources", payload()), "已保存资源发现信息与追更建议");
    if (result) {edit(result); await reload();}
  }
  async function analyze() {
    const result = await run(() => api("resources/analyze", {description: form.description, corrections: corrections()}), "");
    setPreview(result);
  }
  async function draft(row) {
    setPlan(null);
    const result = await run(() => api("resources/plan", {id: row.id}), "");
    if (result) setPlan({...result, title: row.title});
  }
  async function submit() {
    const result = await run(() => api("resources/submit", {id: plan.resource_id}), "转存请求已处理，请核对各网盘结果");
    if (result) setPlan({...result, title: plan.title});
  }
  function acceptCandidate(candidate) {
    const next = fresh();
    for (const key of Object.keys(next)) next[key] = candidate[key] ?? "";
    setForm(next); setCorrection({}); setPreview(candidate.analysis || null); setPlan(null);
  }
  return <>
    <Notice>先查找并核对资源，再生成计划和提交转存。连载任务加入定时追更，完结资源执行一次；每个网盘分别记录结果。</Notice>
    <DiscoveryPanel sources={sources} onCandidate={acceptCandidate} />
    <p><a href="#followup">前往追更管理，登记已有转存任务、查看更新记录与完结归档 →</a></p>
    <Panel title={form.id ? "编辑资源记录" : "记录资源发现结果"} description="保留正式片名、来源说明和网盘原文件夹名称" action={form.id ? <Button tone="secondary" onClick={() => {setForm(fresh()); setCorrection({}); setPreview(null); setPlan(null);}}>新增记录</Button> : null}>
      <form onSubmit={save}>
        <div className="form-grid">
          <Field label="正式作品名称"><input required maxLength={200} value={form.title} onChange={e => update("title", e.target.value)} /></Field>
          <Field label="年份"><input type="number" min="1800" max="2200" value={form.year} onChange={e => update("year", e.target.value)} /></Field>
          <Field label="季数"><input type="number" min="1" value={form.season} onChange={e => update("season", e.target.value)} /></Field>
          <Field label="资源来源页面" hint="填写找到资源的具体页面，可留空"><input type="url" value={form.source_page} onChange={e => update("source_page", e.target.value)} /></Field>
          <Field label="海报地址（可选）" hint="保留来源页面的海报地址；当前群消息仍只发送文字"><input type="url" value={form.poster_url} onChange={e => update("poster_url", e.target.value)} /></Field>
        </div>
        <Field label="找到资源时的更新说明" hint="例如：连载中，共24集，更新至第8集。保留原文，方便核对判断依据。"><textarea required rows={4} maxLength={20000} value={form.description} onChange={e => update("description", e.target.value)} /></Field>
        <div className="form-grid">
          <Field label="百度分享链接"><input type="url" value={form.baidu_url} onChange={e => update("baidu_url", e.target.value)} /></Field>
          <Field label="百度来源原文件夹名"><input value={form.baidu_folder} maxLength={255} onChange={e => update("baidu_folder", e.target.value)} /></Field>
          <Field label="夸克分享链接"><input type="url" value={form.quark_url} onChange={e => update("quark_url", e.target.value)} /></Field>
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
        <div className="form-actions"><Button type="button" tone="secondary" onClick={analyze} disabled={busy || !form.description.trim()}>识别更新信息</Button><Button type="submit" disabled={busy}>保存资源记录</Button></div>
        <Progress value={preview} />
      </form>
    </Panel>
    <Panel title="已收集的资源" description={`共 ${listing.total} 条 · 相同作品和分享链接再次收集时更新已有记录`} action={<Button tone="secondary" onClick={reload} disabled={busy}>刷新记录</Button>}>
      {error ? <p role="alert">{error}</p> : null}
      {!listing.items.length ? <Empty title="还没有资源发现记录" description="保存找到资源时的更新说明后，会在这里显示判断依据和转存建议。" /> : <div className="resource-list">{listing.items.map(row => <article className="resource-card" key={row.id}>
        <div className="resource-card-heading"><div><h3>{row.title}</h3><small>{[row.year, row.season ? `第${row.season}季` : ""].filter(Boolean).join(" · ") || "年份与季数未填写"}</small></div><div className="resource-actions"><Button tone="secondary" onClick={() => edit(row)}>查看与修正</Button><Button tone="secondary" disabled={busy} onClick={() => draft(row)}>准备转存</Button></div></div>
        <Progress value={row.analysis} />
        <blockquote className="resource-evidence">{row.description}</blockquote>
        <div className="resource-source">{row.source_page ? <a href={row.source_page} target="_blank" rel="noreferrer">查看资源来源</a> : <span>未记录来源页面</span>}<span>最近记录：{new Date(row.updated_at).toLocaleString("zh-CN")}</span></div>
      </article>)}</div>}
      {listing.total > listing.page_size ? <div className="form-actions"><Button tone="secondary" disabled={page === 1 || busy} onClick={() => setPage(page-1)}>上一页</Button><span>第 {page} 页</span><Button tone="secondary" disabled={page*listing.page_size >= listing.total || busy} onClick={() => setPage(page+1)}>下一页</Button></div> : null}
    </Panel>
    {plan ? <div ref={planRef}><Panel title={`《${plan.title}》转存计划与结果`} description={`${modes[plan.mode]} · ${plan.reason}`}>
      <Notice>{plan.results ? "以下记录表示引擎对请求的响应。请在转存管理核实文件；提交成功不代表文件已经保存完成。" : "检查账号和保存位置后，点击提交。仓库必须完成同步；已有作品或相近名称会先要求核对。"}</Notice>
      {plan.results?.map(item => <article className="resource-card" key={item.drive}><h3>{item.drive === "baidu" ? "百度网盘" : "夸克网盘"} · {{submitted: "已提交，待核实文件", running: "执行中", existing: "仓库已有，已跳过", blocked: "暂不能提交", review: "需要核对", unknown: "结果不明，请勿重复操作", reserved: "提交处理中，请核对", failed: "提交失败"}[item.status] || item.status}</h3><p>{item.reason}</p><small>{item.scheduled ? "已登记定时任务" : "未登记定时任务"}{item.path ? ` · ${item.path}` : ""}</small></article>)}
      {plan.followups?.map(item => <p key={item.drive}>{item.drive === "baidu" ? "百度" : "夸克"}追更管理：{item.registered ? "已登记，可查看更新记录与完结归档" : item.reason}</p>)}
      {plan.blocked.map((item,index) => <p key={index}>{item.drive === "baidu" ? "百度：" : item.drive === "quark" ? "夸克：" : ""}{item.reason}</p>)}
      {plan.tasks.length ? <>{plan.tasks.map(task => <article className="resource-card" key={task.drive}>
        <h3>{task.drive === "baidu" ? "百度网盘" : "夸克网盘"}</h3>
        <dl className="resource-facts"><div><dt>执行方式</dt><dd>{task.execution === "scheduled" ? "定时检查，持续追更" : "单次转存"}</dd></div><div><dt>网盘账号</dt><dd>{task.payload.account_name}</dd></div><div><dt>保存位置</dt><dd>{task.payload.savepath}</dd></div></dl>
        <p>保留原文件夹名称，并检查子目录中的新增内容。</p>
      </article>)}{!plan.results ? <div className="form-actions"><Button disabled={busy} onClick={submit}>提交可用网盘的转存任务</Button></div> : null}<details className="resource-corrections"><summary>查看任务配置</summary><pre className="resource-draft">{JSON.stringify(plan.tasks, null, 2)}</pre></details></> : <p>暂时没有可生成的任务。请核对更新信息、原文件夹名称，并在<a href="#settings">基础配置</a>选择网盘账号和完成仓库同步。</p>}
    </Panel></div> : null}
  </>;
}
