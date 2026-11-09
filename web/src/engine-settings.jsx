import { notify, useFeedbackError } from "./feedback";
import React, { useEffect, useRef, useState } from "react";
import { Button, Field, Notice, Panel } from "./ui";
import { engineStream } from "./engine-api";
import { clone, EngineLoading, EngineModal, ObjectFields, RunLog, useEngineConfig } from "./engine-ui";

export const AUTOMATION_SECTIONS = [["schedule","定时规则"],["push","通知渠道"],["plugins","插件配置"],["magic","匹配规则"],["search","搜索服务"]];

export function EngineAutomationSettings({section, run, busy}) {
  const state=useEngineConfig(run);
  const [draft,setDraft]=useState(null),[newKey,setNewKey]=useState(""),[error,setError]=useFeedbackError();
  const [log,setLog]=useState(null),[running,setRunning]=useState(false);
  const stream=useRef(null);
  useEffect(() => {if(state.config)setDraft(clone(state.config));},[state.config]);
  useEffect(() => () => stream.current?.abort(),[]);
  if(!draft)return AUTOMATION_SECTIONS.some(([id])=>id===section) ? <EngineLoading state={state} /> : null;
  const set=(key,value) => setDraft(previous => ({...previous,[key]:value}));
  async function save(event,patch) {event.preventDefault();setError(""); await state.save(patch);}
  async function testPush() {
    setLog({lines:[],result:null}); setRunning(true);
    const controller=new AbortController();stream.current=controller;
    try {const result=await engineStream("api/binding/admin/run",{quark_test:true},line => setLog(previous => ({...previous,lines:[...previous.lines,line].slice(-2000)})),controller.signal);setLog(previous=>({...previous,result:result.completed?{}:{error:"输出没有结束确认，请核对运行状态"}}));if(result.completed)notify("签到与通知测试输出已结束，请核对执行内容");}
    catch(failure){setLog(previous=>({...previous,result:{error:failure.message}}));}
    finally {setRunning(false);}
  }
  const footer=<div className="form-footer"><span>只保存当前配置分区。</span><Button disabled={busy}>保存当前设置</Button></div>;
  const plugins=draft.plugins || {}, disabled=(state.snapshot.plugin_flags || "").split(",");
  return <>
    {error && AUTOMATION_SECTIONS.some(([id])=>id===section) ? <Notice><span role="alert">{error}</span></Notice> : null}
    <section className="module-pane" hidden={section!=="schedule"}><Panel title="自动转存定时规则" description="计划任务按北京时间运行，同时遵守每个任务的运行星期和截止日期" action={<Button tone="secondary" disabled={busy} onClick={state.reload}>重新读取</Button>}>
      <form className="stack-form" onSubmit={event=>save(event,{crontab:draft.crontab || ""})}><Field label="Cron 表达式" hint="五段格式：分、时、日、月、周。留空停止计划转存，不影响本地同步任务。"><input value={draft.crontab || ""} onChange={event=>set("crontab",event.target.value)} placeholder="*/30 * * * *" /></Field><div className="inline-actions">{[["*/30 * * * *","每 30 分钟"],["0 */2 * * *","每 2 小时"],["0 8,20 * * *","每天 8 点、20 点"],["0 2 * * *","每天凌晨 2 点"]].map(([value,label])=><Button type="button" tone="secondary" key={value} onClick={()=>set("crontab",value)}>{label}</Button>)}</div>{footer}</form>
    </Panel></section>
    <section className="module-pane" hidden={section!=="push"}><Panel title="转存通知渠道" description="配置转存引擎的运行通知；作品更新群消息在“更新通知”配置" action={<Button tone="secondary" disabled={busy || running} onClick={testPush}>测试签到与通知</Button>}>
      <form className="stack-form" onSubmit={event=>save(event,{push_config:draft.push_config || {}})}><ObjectFields value={draft.push_config || {}} onChange={value=>set("push_config",value)} /><div className="engine-key-add"><Field label="新增通知参数名"><input value={newKey} onChange={event=>setNewKey(event.target.value)} placeholder="例如 PUSH_KEY、TG_BOT_TOKEN" /></Field><Button type="button" tone="secondary" disabled={!newKey.trim()} onClick={()=>{const key=newKey.trim();if(Object.hasOwn(draft.push_config || {},key)){setError("该参数已经存在");return;}set("push_config",{...draft.push_config,[key]:""});setNewKey("");}}>添加参数</Button></div><div className="inline-actions">{Object.keys(draft.push_config || {}).map(key=><Button key={key} type="button" tone="text" onClick={()=>{const value={...draft.push_config};delete value[key];set("push_config",value);}}>移除 {key}</Button>)}</div><Notice>测试使用已经保存的配置，并调用账号签到和通知测试。修改后请先保存再测试。</Notice>{footer}</form>
    </Panel></section>
    <section className="module-pane" hidden={section!=="plugins"}><Panel title="转存插件" description="全局插件参数在这里配置，单个任务的插件选项在转存任务中设置">
      <form className="stack-form" onSubmit={event=>save(event,{plugins:draft.plugins || {}})}>{Object.entries(plugins).length ? Object.entries(plugins).map(([name,values])=><details className="engine-settings-group" key={name} open><summary>{name}{disabled.includes(`-${name}`) ? <span className="status">当前部署已禁用</span> : null}</summary><fieldset disabled={disabled.includes(`-${name}`)} className="workspace-controls"><ObjectFields value={values} onChange={value=>set("plugins",{...plugins,[name]:value})} /></fieldset></details>) : <Notice>当前没有加载插件配置。</Notice>}{footer}</form>
    </Panel></section>
    <section className="module-pane" hidden={section!=="magic"}><Panel title="文件匹配与重命名规则" description="保存规则宏，转存任务可引用宏名称；只影响使用规则的任务" action={<Button tone="secondary" disabled={busy} onClick={()=>{let n=1;while(Object.hasOwn(draft.magic_regex || {},`$RULE_${n}`))n++;set("magic_regex",{...draft.magic_regex,[`$RULE_${n}`]:{pattern:"",replace:""}});}}>添加规则</Button>}>
      <form className="stack-form" onSubmit={event=>save(event,{magic_regex:draft.magic_regex || {}})}>{Object.entries(draft.magic_regex || {}).map(([name,value])=><article className="engine-rule" key={name}><div className="form-grid"><Field label="规则名称"><input defaultValue={name} onBlur={event=>{const next=event.target.value.trim();if(next===name)return;if(!next || Object.hasOwn(draft.magic_regex,next)){event.target.value=name;setError("规则名称不能为空或重复");return;}const rules={...draft.magic_regex};delete rules[name];rules[next]=value;set("magic_regex",rules);}} /></Field><Field label="匹配表达式"><input value={value.pattern || ""} onChange={event=>set("magic_regex",{...draft.magic_regex,[name]:{...value,pattern:event.target.value}})} /></Field><Field label="替换表达式"><input value={value.replace || ""} onChange={event=>set("magic_regex",{...draft.magic_regex,[name]:{...value,replace:event.target.value}})} /></Field></div><Button type="button" tone="danger" onClick={()=>{const rules={...draft.magic_regex};delete rules[name];set("magic_regex",rules);}}>删除规则</Button></article>)}{footer}</form>
    </Panel></section>
    <section className="module-pane" hidden={section!=="search"}><Panel title="搜索服务配置" description="配置任务编辑时使用的搜索服务；自动选片仍按你的设置暂停">
      <form className="stack-form" onSubmit={event=>save(event,{source:draft.source || {}})}><ObjectFields value={draft.source || {net:{enable:false},cloudsaver:{server:"",username:"",password:""},pansou:{server:""}}} onChange={value=>set("source",value)} />{footer}</form>
    </Panel></section>
    {log ? <EngineModal title="签到与通知测试输出" wide onClose={()=>{if(!running)setLog(null);}}><RunLog lines={log.lines} running={running} result={log.result} />{running ? <Notice>正在执行，关闭页面前请等待输出结束。</Notice> : <Button tone="secondary" onClick={()=>setLog(null)}>关闭</Button>}</EngineModal> : null}
  </>;
}
