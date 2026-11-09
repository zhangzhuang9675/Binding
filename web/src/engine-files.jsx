import { useFeedbackError } from "./feedback";
import React, { useEffect, useRef, useState } from "react";
import { Button, Empty, Field, Icon, Notice } from "./ui";
import { engineApi } from "./engine-api";
import { DRIVE_NAMES, EngineModal } from "./engine-ui";

function shareFolder(url, fid) {
  const root=url.split("#")[0];
  return !fid || fid === "0" ? root : `${root}#/list/share/${fid}`;
}

export function EngineFileBrowser({mode, task, accounts=[], magic={}, onSelect, onClose}) {
  const source=mode==="source" || mode==="start" || mode==="preview";
  const [account,setAccount]=useState(task.account_name || "");
  const [location,setLocation]=useState(source ? task.shareurl : task.savepath || "/");
  const [paths,setPaths]=useState([]),[data,setData]=useState(null),[error,setError]=useFeedbackError(),[loading,setLoading]=useState(true),[sort,setSort]=useState("name");
  const [deleting,setDeleting]=useState(null);
  const sequence=useRef(0),token=useRef("");
  async function read(where, trail) {
    const id=++sequence.current;setLoading(true);setError("");
    try {
      const result=source ? await engineApi("get_share_detail",{shareurl:where,stoken:token.current,account_name:account,task:mode==="preview"?task:undefined,magic_regex:magic}) : await engineApi(`get_savepath_detail?${new URLSearchParams({account_name:account,path:where})}`);
      if(id!==sequence.current)return;
      if(!Array.isArray(result.data?.list))throw new Error("目录返回格式异常");
      setData(result.data);setLocation(where);token.current=result.data.stoken || "";
      setPaths(result.data.paths?.length ? result.data.paths : trail || []);
    } catch(failure){if(id===sequence.current)setError(failure.message);}
    finally{if(id===sequence.current)setLoading(false);}
  }
  useEffect(()=>{token.current="";read(source?task.shareurl:task.savepath || "/",[]);return()=>{sequence.current++;};},[account]);
  const title={source:"选择来源目录",target:"浏览自己的网盘",start:"选择起始文件",preview:"预览文件匹配与重命名"}[mode];
  const path="/"+paths.map(item=>item.name).filter(Boolean).join("/");
  const select=(extra="")=>{onSelect({path:path+(extra?`/${extra}`:""),shareurl:location,account_name:account,drive_type:data?.drive_type});onClose();};
  const items=[...(data?.list || [])].sort((a,b)=>sort==="time" ? Number(b.updated_at || 0)-Number(a.updated_at || 0) : String(a.file_name).localeCompare(String(b.file_name),"zh-CN",{numeric:true}));
  async function remove() {
    try {await engineApi("delete_file",{fid:deleting.fid,account_name:account,drive_type:data.drive_type});setDeleting(null);await read(location,paths);}
    catch(failure){setError(failure.message);setDeleting(null);}
  }
  return <EngineModal title={title} onClose={onClose} wide>
    <div className="engine-browser-toolbar"><Field label="使用账号"><select value={account} onChange={event=>setAccount(event.target.value)}><option value="">按分享链接自动选择</option>{accounts.filter(row=>row.enabled!==false).map(row=><option key={row.name} value={row.name}>{row.name} · {DRIVE_NAMES[row.drive_type]}</option>)}</select></Field><Field label="文件排序"><select value={sort} onChange={event=>setSort(event.target.value)}><option value="name">文件名</option><option value="time">更新时间从新到旧</option></select></Field></div>
    <div className="directory-breadcrumbs"><Button tone="text" disabled={loading} onClick={()=>read(source?shareFolder(task.shareurl,"0"):"/",[])}>根目录</Button>{paths.map((item,index)=><Button tone="text" key={`${item.fid}-${index}`} disabled={loading} onClick={()=>read(source?shareFolder(task.shareurl,item.fid):"/"+paths.slice(0,index+1).map(row=>row.name).join("/"),paths.slice(0,index+1))}>{item.name}</Button>)}</div>
    <p className="directory-path">{path}</p>
    {loading?<Notice>正在读取网盘文件…</Notice>:error?<Notice><span role="alert">{error} <Button tone="text" onClick={()=>read(location,paths)}>重试</Button></span></Notice>:items.length?<div className="table-scroll engine-file-table"><table><thead><tr><th>文件名称</th><th>处理预览 / 大小</th><th>操作</th></tr></thead><tbody>{items.map((item,index)=>{
      const folder=item.dir===true || item.file_type===0;
      return <tr key={`${item.fid}-${index}`}><td><span className="folder-name"><Icon name={folder?"catalog":"template"} size={17}/>{item.file_name}</span></td><td>{mode==="preview"?<><span>{folder ? "文件夹" : item.file_name_re || item.new_name || "不匹配，跳过"}</span>{item.file_name_saved || item.preview_status ? <small className="engine-table-detail">{item.file_name_saved ? `已保存 / 跳过：${item.file_name_saved}` : item.preview_status}</small> : null}</>:folder?"文件夹":`${Math.ceil(Number(item.size || 0)/1024)} KB`}</td><td><div className="inline-actions">{folder?<Button tone="text" onClick={()=>read(source?shareFolder(task.shareurl,item.fid):path.replace(/\/$/,"")+"/"+item.file_name,[...paths,{fid:item.fid,name:item.file_name}])}>打开</Button>:mode==="start"?<Button tone="text" onClick={()=>{onSelect({fid:String(item.fid),name:item.file_name});onClose();}}>设为起始文件</Button>:null}{!source?<Button tone="text" disabled={!account} onClick={()=>setDeleting(item)}>删除</Button>:null}</div></td></tr>;
    })}</tbody></table></div>:<Empty title="此目录没有文件" description="可以选择当前目录，或者返回上一级继续查看。"/>}
    {data?.complete === false ? <Notice>目录未完整读取，请核对后再选择。</Notice> : null}
    <div className="engine-modal-footer"><Button tone="secondary" onClick={onClose}>取消</Button>{mode==="source" || mode==="target"?<><Button disabled={loading || Boolean(error)} onClick={()=>select()}>选择当前目录</Button>{mode==="target"?<Button tone="secondary" disabled={loading || Boolean(error)} onClick={()=>select(task.taskname)}>当前目录 / 任务名称</Button>:null}</>:null}</div>
    {deleting?<EngineModal title="删除网盘文件" onClose={()=>setDeleting(null)}><p>确定从自己的网盘删除“{deleting.file_name}”？此操作会实际删除网盘内容。</p><div className="align-right inline-actions"><Button tone="secondary" onClick={()=>setDeleting(null)}>取消</Button><Button tone="danger" onClick={remove}>确认删除</Button></div></EngineModal>:null}
  </EngineModal>;
}
