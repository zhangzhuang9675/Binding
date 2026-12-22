import { notify, useFeedbackError } from "./feedback";
import React, { useEffect, useRef, useState } from "react";
import { Button, Field, Notice, PageNotes, Panel } from "./ui";
import { engineStream } from "./engine-api";
import { clone, EngineLoading, EngineModal, ObjectFields, RunLog, useEngineConfig } from "./engine-ui";

export const AUTOMATION_SECTIONS = [["schedule","定时规则"],["push","通知渠道"],["plugins","插件配置"],["magic","匹配规则"],["search","搜索服务"]];
const SECTION_FIELDS = {schedule:"crontab", push:"push_config", plugins:"plugins", magic:"magic_regex", search:"source"};

export function EngineAutomationSettings({section, run, busy}) {
  const state=useEngineConfig(run);
  const [draft,setDraft]=useState(null),[newKey,setNewKey]=useState(""),[error,setError]=useFeedbackError();
  const [log,setLog]=useState(null),[running,setRunning]=useState(false);
  const [confirmReload,setConfirmReload]=useState(false);
  const stream=useRef(null);
  useEffect(() => {if(state.config)setDraft(previous => previous ?? clone(state.config));},[state.config]);
  useEffect(() => () => stream.current?.abort(),[]);
  if(!draft)return AUTOMATION_SECTIONS.some(([id])=>id===section) ? <EngineLoading state={state} /> : null;
  const set=(key,value) => setDraft(previous => ({...previous,[key]:value}));
  const dirtySections=AUTOMATION_SECTIONS.filter(([id])=>JSON.stringify(draft[SECTION_FIELDS[id]])!==JSON.stringify(state.config[SECTION_FIELDS[id]]));
  const currentDirty=dirtySections.some(([id])=>id===section);
  async function save(event,patch) {
    event.preventDefault();setError("");
    const saved=await state.save(patch);
    if(saved)setDraft(previous=>{
      const next=clone(saved.config);
      Object.values(SECTION_FIELDS).forEach(key=>{
        if(!Object.hasOwn(patch,key) && JSON.stringify(previous[key])!==JSON.stringify(state.config[key])) {
          if(Object.hasOwn(previous,key))next[key]=clone(previous[key]);else delete next[key];
        }
      });
      return next;
    });
  }
  async function reload() {
    setConfirmReload(false);
    const snapshot=await state.reload();
    if(snapshot)setDraft(clone(snapshot.config));
  }
  function requestReload() {if(dirtySections.length)setConfirmReload(true);else reload();}
  async function testPush() {
    setLog({lines:[],result:null,startedAt:Date.now(),endedAt:null}); setRunning(true);
    const controller=new AbortController();stream.current=controller;
    try {const result=await engineStream("api/binding/admin/run",{quark_test:true},line => setLog(previous => ({...previous,lines:[...previous.lines,line].slice(-2000)})),controller.signal);setLog(previous=>({...previous,result:result.completed?{}:{error:"输出没有结束确认，请核对运行状态"}}));if(result.completed)notify("签到与通知测试输出已结束，请核对执行内容");}
    catch(failure){setLog(previous=>({...previous,result:{error:failure.message}}));}
    finally {setRunning(false);setLog(previous=>({...previous,endedAt:Date.now()}));}
  }
  const footer=<div className="form-footer"><span>仅保存当前分区</span><Button type="submit" disabled={busy}>保存当前设置</Button></div>;
  const plugins=draft.plugins || {}, disabled=(state.snapshot.plugin_flags || "").split(",");
  const configSource=state.snapshot.config_source;
  return <>
    {AUTOMATION_SECTIONS.some(([id])=>id===section) ? <div className="transfer-draft-bar"><div><strong>{AUTOMATION_SECTIONS.find(([id])=>id===section)?.[1]}</strong><span className={`status ${currentDirty ? "transfer-draft-pending" : ""}`}>{currentDirty ? "有未保存修改" : "已保存"}</span>{dirtySections.length > (currentDirty ? 1 : 0) ? <small>其他分区也有未保存草稿</small> : null}</div><Button type="button" tone="secondary" disabled={busy || state.loading || running} onClick={requestReload}>重新读取配置</Button></div> : null}
    {error && AUTOMATION_SECTIONS.some(([id])=>id===section) ? <Notice><span role="alert">{error}</span></Notice> : null}
    {state.error && AUTOMATION_SECTIONS.some(([id])=>id===section) ? <Notice><span role="alert">{state.error}</span></Notice> : null}
    <section className="module-pane" hidden={section!=="schedule"}><Panel title="自动转存定时规则" description="计划任务按北京时间运行，同时遵守每个任务的运行星期和截止日期">
      <form className="stack-form" onSubmit={event=>save(event,{crontab:draft.crontab || ""})}><Field label="Cron 表达式" hint="五段格式：分、时、日、月、周。支持用换行或分号填写多条规则。留空停止计划转存，不影响本地同步任务。"><textarea rows="3" value={draft.crontab || ""} onChange={event=>set("crontab",event.target.value)} placeholder="*/30 * * * *" /></Field><div className="inline-actions">{[["*/30 * * * *","每 30 分钟"],["0 */2 * * *","每 2 小时"],["0 8,20 * * *","每天 8 点、20 点"],["0 2 * * *","每天凌晨 2 点"]].map(([value,label])=><Button type="button" tone="secondary" key={value} onClick={()=>set("crontab",value)}>{label}</Button>)}</div>{footer}</form>
    </Panel></section>
    <section className="module-pane" hidden={section!=="push"}><Panel title="转存通知渠道" description="配置转存引擎的运行通知；作品更新群消息在“更新通知”配置" action={<Button tone="secondary" disabled={busy || running} onClick={testPush}>测试签到与通知</Button>}>
      <form className="stack-form" onSubmit={event=>save(event,{push_config:draft.push_config || {}})}><ObjectFields value={draft.push_config || {}} onChange={value=>set("push_config",value)} /><div className="engine-key-add"><Field label="新增通知参数名"><input value={newKey} onChange={event=>setNewKey(event.target.value)} placeholder="例如 PUSH_KEY、TG_BOT_TOKEN" /></Field><Button type="button" tone="secondary" disabled={!newKey.trim()} onClick={()=>{const key=newKey.trim();if(Object.hasOwn(draft.push_config || {},key)){setError("该参数已经存在");return;}set("push_config",{...draft.push_config,[key]:""});setNewKey("");}}>添加参数</Button></div><div className="inline-actions">{Object.keys(draft.push_config || {}).map(key=><Button key={key} type="button" tone="text" onClick={()=>{const value={...draft.push_config};delete value[key];set("push_config",value);}}>移除 {key}</Button>)}</div><Notice>测试使用已经保存的配置，并调用账号签到和通知测试。修改后请先保存再测试。</Notice>{footer}</form>
    </Panel></section>
    <section className="module-pane" hidden={section!=="plugins"}><Panel title="转存插件" description="全局插件参数在这里配置，单个任务的插件选项在转存任务中设置">
      <form className="stack-form" onSubmit={event=>save(event,{plugins:draft.plugins || {}})}>{Object.entries(plugins).length ? Object.entries(plugins).map(([name,values])=><details className="engine-settings-group" key={name}><summary>{name}{disabled.includes(`-${name}`) ? <span className="status">当前部署已禁用</span> : null}</summary><fieldset disabled={disabled.includes(`-${name}`)} className="workspace-controls"><ObjectFields value={values} onChange={value=>set("plugins",{...plugins,[name]:value})} /></fieldset></details>) : <Notice>当前没有加载插件配置。</Notice>}{footer}</form>
    </Panel></section>
    <section className="module-pane" hidden={section!=="magic"}><Panel title="文件匹配与重命名规则" description="保存规则宏，转存任务可引用宏名称；只影响使用规则的任务" action={<Button tone="secondary" disabled={busy} onClick={()=>{let n=1;while(Object.hasOwn(draft.magic_regex || {},`$RULE_${n}`))n++;set("magic_regex",{...draft.magic_regex,[`$RULE_${n}`]:{pattern:"",replace:""}});}}>添加规则</Button>}>
      <form className="stack-form" onSubmit={event=>save(event,{magic_regex:draft.magic_regex || {}})}>{Object.entries(draft.magic_regex || {}).map(([name,value])=><article className="engine-rule" key={name}><div className="form-grid"><Field label="规则名称"><input defaultValue={name} onBlur={event=>{const next=event.target.value.trim();if(next===name)return;if(!next || Object.hasOwn(draft.magic_regex,next)){event.target.value=name;setError("规则名称不能为空或重复");return;}const rules={...draft.magic_regex};delete rules[name];rules[next]=value;set("magic_regex",rules);}} /></Field><Field label="匹配表达式"><input value={value.pattern || ""} onChange={event=>set("magic_regex",{...draft.magic_regex,[name]:{...value,pattern:event.target.value}})} /></Field><Field label="替换表达式"><input value={value.replace || ""} onChange={event=>set("magic_regex",{...draft.magic_regex,[name]:{...value,replace:event.target.value}})} /></Field></div><Button type="button" tone="danger" onClick={()=>{const rules={...draft.magic_regex};delete rules[name];set("magic_regex",rules);}}>删除规则</Button></article>)}{footer}</form>
    </Panel></section>
    <section className="module-pane" hidden={section!=="search"}><Panel title="搜索服务配置" description="配置任务编辑时使用的搜索服务；自动选片使用基础配置中的已有资源来源">
      <form className="stack-form" onSubmit={event=>save(event,{source:draft.source || {}})}><ObjectFields value={draft.source || {net:{enable:false},cloudsaver:{server:"",username:"",password:""},pansou:{server:""}}} onChange={value=>set("source",value)} />{footer}</form>
    </Panel></section>
    {AUTOMATION_SECTIONS.some(([id]) => id === section) && configSource?.authority === "sync_records.db" &&
      <PageNotes title="配置存储说明">当前配置保存在 sync_records.db。quark_config.json 用于兼容回退。</PageNotes>}
    {confirmReload ? <EngineModal title="重新读取设置配置" onClose={()=>setConfirmReload(false)}><p>重新读取会放弃以下分区的未保存草稿：{dirtySections.map(([,label])=>label).join("、")}。</p><p className="muted">取消后可逐个分区保存。这里只重新读取配置，不执行转存或通知测试。</p><div className="engine-modal-footer"><Button type="button" tone="secondary" onClick={()=>setConfirmReload(false)}>保留草稿</Button><Button type="button" disabled={busy || state.loading} onClick={reload}>放弃草稿并重新读取</Button></div></EngineModal> : null}
    {log ? <EngineModal title="签到与通知测试输出" wide onClose={()=>{if(!running)setLog(null);}}><RunLog lines={log.lines} running={running} result={log.result} startedAt={log.startedAt} endedAt={log.endedAt} maxLines={2000}/>{running ? <Notice>正在执行，关闭页面前请等待输出结束。</Notice> : <Button tone="secondary" onClick={()=>setLog(null)}>关闭</Button>}</EngineModal> : null}
  </>;
}
