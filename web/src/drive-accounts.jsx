import { notify, useFeedbackError } from "./feedback";
import React, { useEffect, useState } from "react";
import { Button, Empty, Field, Icon, Notice, Panel } from "./ui";
import { engineApi } from "./engine-api";
import { clone, DRIVE_NAMES, EngineLoading, EngineModal, KEEP_SECRET, useEngineConfig, ValueField } from "./engine-ui";
import { RemoteAccounts } from "./remote";

function AccountLogin({account, onClose, onUpdated}) {
  const [state, setState] = useState(null), [error, setError] = useFeedbackError(), [working, setWorking] = useState(false);
  const [code, setCode] = useState(""), [password, setPassword] = useState(""), [qr, setQr] = useState("");
  const isAli = account.drive_type === "aliyun";
  async function call(path, body) {
    setWorking(true); setError("");
    try {
      const result = await engineApi(path, body, {allowChallenge:true});
      setState(previous => path.endsWith("/send_sms") && result.success ? {...previous,message:result.message || "短信已发送",data:{...previous?.data,...result.data}} : result);
      if (result.success && !isAli) {notify(path.endsWith("/send_sms") ? "短信验证码已发送" : "登录成功，凭据已保存");if(!path.endsWith("/send_sms"))await onUpdated();}
      return result;
    } catch(failure) {setError(failure.message); return null;}
    finally {setWorking(false);}
  }
  useEffect(() => {
    let disposed=false;
    if (isAli) {
      engineApi("aliyun/qrcode/generate").then(async result => {
        const content = new URL(result.data.qrCodeUrl).searchParams.get("data");
        if (!content) throw new Error("二维码内容为空，请重新生成");
        const QRCode = await import("qrcode");
        const image=await QRCode.toDataURL(content,{width:240,margin:2});
        if(!disposed) {setQr(image); setState(result);}
      }).catch(failure => {if(!disposed)setError(failure.message);});
    } else call("cloud189/login/start", {account_name:account.name});
    return () => {disposed=true;};
  }, []);
  useEffect(() => {
    if(!isAli || !state?.data?.t || !state?.data?.ck || state.data.status === "CONFIRMED") return;
    let disposed=false,pending=false;
    const timer=setInterval(async () => {
      if(pending)return; pending=true;
      try {
        const query=new URLSearchParams({t:state.data.t,ck:state.data.ck});
        const result=await engineApi(`aliyun/qrcode/query?${query}`);
        if(disposed)return;
        if(result.data.status === "CONFIRMED" && result.data.refresh_token) {
          await engineApi("account/update_token", {account_name:account.name,drive_type:"aliyun",new_token:result.data.refresh_token});
          setState(previous => ({...previous,data:{...previous.data,status:"CONFIRMED",message:"登录成功，凭据已保存"}}));
          notify("登录成功，凭据已保存");
          await onUpdated();
        } else if(["EXPIRED","CANCELED"].includes(result.data.status)) {setError("二维码已失效，请关闭后重新扫码"); clearInterval(timer);}
        else setState(previous => ({...previous,data:{...previous.data,message:result.data.message}}));
      } catch(failure) {if(!disposed)setError(failure.message);}
      finally {pending=false;}
    },3000);
    return () => {disposed=true;clearInterval(timer);};
  }, [isAli,state?.data?.t,state?.data?.ck,state?.data?.status]);
  const detail=state?.data || {};
  return <EngineModal title={`${account.name} · ${isAli ? "扫码登录" : "登录验证"}`} onClose={onClose}>
    {error ? <p className="error-inline" role="alert">{error}</p> : null}
    {isAli ? <div className="engine-qrcode">{qr ? <img src={qr} width="240" height="240" alt="阿里云盘登录二维码" /> : <p>正在生成二维码…</p>}<p>{detail.message || "使用阿里云盘 App 扫码并确认登录"}</p></div> : <>
      <Notice>{state?.message || "正在验证账号登录…"}</Notice>
      {state?.require_captcha ? <form className="stack-form" onSubmit={event => {event.preventDefault();call("cloud189/login/submit",{login_session_id:detail.login_session_id,captcha_code:code});}}><img className="engine-captcha" alt="天翼登录验证码" src={`data:${detail.captcha_image_mime || "image/png"};base64,${detail.captcha_image_base64}`} /><Field label="图片验证码"><input required value={code} onChange={event => setCode(event.target.value)} autoComplete="off" /></Field><Button disabled={working}>提交验证码</Button></form> : null}
      {state?.require_second_valid ? <div className="stack-form"><Field label="二次验证密码"><input type="password" value={password} onChange={event => setPassword(event.target.value)} autoComplete="new-password" /></Field><Button disabled={working || !password} onClick={() => call("cloud189/second_valid/submit_password",{login_session_id:detail.login_session_id,password})}>使用密码验证</Button><Button tone="secondary" disabled={working} onClick={() => call("cloud189/second_valid/send_sms",{login_session_id:detail.login_session_id})}>发送短信验证码</Button><Field label="短信验证码"><input value={code} onChange={event => setCode(event.target.value)} autoComplete="one-time-code" /></Field><Button disabled={working || !code} onClick={() => call("cloud189/second_valid/submit_sms",{login_session_id:detail.login_session_id,sms_code:code})}>提交短信验证码</Button></div> : null}
    </>}
    <div className="align-right"><Button tone="secondary" onClick={onClose}>关闭</Button></div>
  </EngineModal>;
}

export function DriveAccountsPage({data, run, busy}) {
  const state=useEngineConfig(run);
  const [accounts,setAccounts]=useState([]),[login,setLogin]=useState(null),[remove,setRemove]=useState(null),[token,setToken]=useState(null),[tokenText,setTokenText]=useState("");
  const [confirmRefresh,setConfirmRefresh]=useState(false);
  useEffect(() => {if(state.config)setAccounts(clone(state.config.accounts || []));},[state.config]);
  const change=(index,key,value) => setAccounts(rows => rows.map((row,i) => i === index ? {...row,[key]:value} : row));
  const dirty=state.config && JSON.stringify(accounts)!==JSON.stringify(state.config.accounts || []);
  function refresh() {if(dirty)setConfirmRefresh(true);else state.reload();}
  async function save(event) {event?.preventDefault(); return state.save({accounts},"网盘账号已保存，账号与仓库正在更新");}
  async function maintain(path,body,message) {
    const result=await run(() => engineApi(path,body),message);
    if(result)await state.reload();
    return result;
  }
  if(!state.snapshot)return <EngineLoading state={state} />;
  return <>
    <Panel title="网盘账号" description="账号直接用于转存任务；百度和夸克账号保存后自动发现并关联仓库" action={<div className="inline-actions"><Button tone="secondary" disabled={busy || state.loading} onClick={refresh}>刷新账号</Button><Button disabled={busy} onClick={() => setAccounts(rows => [...rows,{name:"",drive_type:"quark",cookie:"",enabled:true,default:!rows.length}])}><Icon name="plus" size={16} />添加账号</Button></div>}>
      {state.error ? <p className="error-inline" role="alert">{state.error}</p> : null}
      {dirty ? <div className="transfer-draft-bar"><div><span className="status transfer-draft-pending">账号有未保存修改</span><span>保存后才能进行登录验证或令牌维护。</span></div><Button type="submit" form="engine-account-settings" tone="secondary" disabled={busy}>保存账号修改</Button></div> : null}
      <form id="engine-account-settings" className="stack-form" onSubmit={save}>
      {accounts.length ? accounts.map((account,index) => <article className="engine-account" key={account._binding_ref ?? `new-${index}`}>
        <div className="engine-card-head"><strong>{account.name || `新账号 ${index+1}`}</strong><span className={`status ${account.enabled ? "good" : ""}`}>{account.enabled ? "已启用" : "已停用"}{account.default ? " · 默认" : ""}</span></div>
        <div className="form-grid"><Field label="账号名称" hint="名称全局唯一；改名会一起更新转存任务引用"><input required maxLength={100} value={account.name} onChange={event => change(index,"name",event.target.value)} /></Field><Field label="网盘类型"><select value={account.drive_type} disabled={["aliyun","xunlei"].includes(account.drive_type) && account.cookie === KEEP_SECRET} onChange={event => change(index,"drive_type",event.target.value)}>{Object.entries(DRIVE_NAMES).map(([id,label]) => <option value={id} key={id}>{label}</option>)}</select></Field></div>
        <ValueField label={["aliyun","xunlei"].includes(account.drive_type) ? "登录令牌 / refresh_token" : "登录凭据 / Cookie"} value={account.cookie || ""} onChange={value => change(index,"cookie",value)} />
        {account.drive_type === "cloud189" ? <small className="muted">凭据支持 username=账号;password=密码；保存后点击“登录验证”完成验证码或短信校验。</small> : null}
        <div className="engine-card-actions"><label className="checkbox"><input type="checkbox" checked={account.enabled !== false} onChange={event => change(index,"enabled",event.target.checked)} />启用账号</label><label className="checkbox"><input type="radio" name="default-account" checked={Boolean(account.default)} onChange={() => setAccounts(rows => rows.map((row,i) => ({...row,default:i===index})))} />默认账号</label>
          {["aliyun","xunlei"].includes(account.drive_type) ? <><Button type="button" tone="secondary" disabled={busy || dirty || !account.cookie} onClick={() => maintain(`${account.drive_type}/token/refresh`,{account_name:account.name},"令牌已刷新")}>刷新令牌</Button><Button type="button" tone="secondary" disabled={busy || dirty} onClick={() => {setToken(account);setTokenText("");}}>更新令牌</Button></> : null}
          {["aliyun","cloud189"].includes(account.drive_type) ? <Button type="button" tone="secondary" disabled={busy || dirty || !account.name} onClick={() => setLogin(account)}>{account.drive_type === "aliyun" ? "扫码登录" : "登录验证"}</Button> : null}
          <Button type="button" tone="danger" disabled={busy} onClick={() => setRemove(index)}>删除账号</Button>
        </div>
        {dirty && ["aliyun","xunlei","cloud189"].includes(account.drive_type) ? <p className="transfer-inline-help">登录验证和令牌维护使用已保存的账号配置。请先保存本页账号修改，再进行这些操作。</p> : null}
      </article>) : <Empty icon="settings" title="还没有网盘账号" description="添加账号并保存后，即可在转存任务中选择。" />}
      <div className="form-footer"><span>{dirty ? "有尚未保存的账号修改。登录和令牌维护前请先保存。" : "已保存的凭据不回显；留空保留原值。"}</span><Button type="submit" disabled={busy}>保存网盘账号</Button></div>
      </form>
    </Panel>
    <RemoteAccounts data={data} run={run} busy={busy} />
    {confirmRefresh ? <EngineModal title="刷新网盘账号" onClose={()=>setConfirmRefresh(false)}><p>刷新会放弃本页尚未保存的账号修改，包括新填写的登录凭据。</p><p className="muted">保留修改后，可先保存账号再刷新。</p><div className="engine-modal-footer"><Button type="button" tone="secondary" onClick={()=>setConfirmRefresh(false)}>保留修改</Button><Button type="button" disabled={busy || state.loading} onClick={()=>{setConfirmRefresh(false);state.reload();}}>放弃修改并刷新</Button></div></EngineModal> : null}
    {remove !== null ? <EngineModal title="删除网盘账号" onClose={() => setRemove(null)}><p>从配置中删除“{accounts[remove]?.name || "新账号"}”？账号仍被任务引用时会要求先调整任务。</p><div className="align-right inline-actions"><Button tone="secondary" onClick={() => setRemove(null)}>取消</Button><Button tone="danger" onClick={() => {setAccounts(rows => rows.filter((_,i) => i!==remove));setRemove(null);}}>确认移除，稍后保存</Button></div></EngineModal> : null}
    {token ? <EngineModal title={`更新 ${token.name} 的登录令牌`} onClose={() => setToken(null)}><form className="stack-form" onSubmit={async event => {event.preventDefault();if(await maintain("account/update_token",{account_name:token.name,drive_type:token.drive_type,new_token:tokenText},"登录令牌已更新"))setToken(null);}}><Field label="新令牌"><input required type="password" autoComplete="new-password" value={tokenText} onChange={event => setTokenText(event.target.value)} /></Field><Button disabled={busy}>保存新令牌</Button></form></EngineModal> : null}
    {login ? <AccountLogin account={login} onClose={() => setLogin(null)} onUpdated={state.reload} /> : null}
  </>;
}
