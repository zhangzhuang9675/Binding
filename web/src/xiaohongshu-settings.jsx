import React from "react";
import { api } from "./api";
import { Button, Notice, Panel } from "./ui";

const LABELS = {
  agent_offline: "执行端离线", not_checked: "等待检测", not_configured: "尚未配置",
  not_logged_in: "未登录", expired: "登录失效", logged_in: "已登录",
  browser_closed: "浏览器未连接", check_error: "检测异常",
  verification_required: "需要验证", stale: "检测已超时",
};
const COMMAND_ERRORS = {
  browser_error: "专用浏览器打开失败，请检查部署电脑是否安装 Chrome、桌面是否可用，以及本机浏览器配置。",
  interrupted: "上次操作因执行端切换而中断，请重新操作。",
  expired: "操作已超时，请确认执行端正常后重试。",
};

export function XiaohongshuSettings({ data, run, busy }) {
  const session = data.xiaohongshu || { status: "not_checked" };
  const online = Boolean(data.sender_agent?.online);
  const command = session.command;
  const working = command && ["pending", "taken"].includes(command.status);
  const tone = session.status === "expired" ? "bad" : session.status === "logged_in" ? "good" : "";
  return <Panel title="小红书账号" description="登录一次专用浏览器，后续复用登录状态；每 60 秒自动检查">
    <div className={`xhs-login-state ${session.status === "expired" ? "expired" : ""}`} role="status" aria-live="polite">
      <span className={`status ${tone}`}>{LABELS[session.status] || "等待检测"}</span>
      <p>{session.message || "等待执行端检查小红书登录状态"}</p>
    </div>
    <dl className="xhs-session-details">
      <div><dt>最近检测</dt><dd>{session.checked_at ? new Date(session.checked_at).toLocaleString("zh-CN", { hour12: false }) : "尚未检测"}</dd></div>
      <div><dt>群消息配置</dt><dd>{session.calibrated ? "已有校准配置，发送时仍会核对目标群" : "待校准 · 登录成功后还需确认群目标"}</dd></div>
      <div><dt>待发消息</dt><dd>{session.ready ? "可继续领取小红书文字任务" : "保留小红书待发任务，QQ 任务照常执行"}</dd></div>
    </dl>
    <div className="inline-actions">
      <Button type="button" disabled={busy || !online || Boolean(working)} onClick={() => run(() => api("xiaohongshu/login", {}), "已请求打开小红书专用窗口，请在部署电脑完成登录")}>{["expired", "not_logged_in", "verification_required"].includes(session.status) ? "重新登录小红书" : "登录小红书"}</Button>
      <Button type="button" tone="secondary" disabled={busy || !online || Boolean(working)} onClick={() => run(() => api("xiaohongshu/check", {}), "已请求检测，结果会自动更新")}>立即检测</Button>
    </div>
    {working ? <p className="muted">{command.status === "taken" ? "执行端正在处理，请稍候…" : "等待执行端处理；正在发送的消息结束后会继续…"}</p> : null}
    {command?.status === "failed" ? <p className="error-inline" role="alert">{COMMAND_ERRORS[command.error] || "操作失败，请检查执行端后重试。"}</p> : null}
    {!online ? <Notice>请先在部署电脑启动已配对的 Windows 执行端，再登录或检测小红书。<a href="#delivery/agent">查看执行端设置 →</a></Notice> : null}
    <Notice>点击登录会在运行执行端的电脑上打开专用 Chrome 窗口。请在该窗口扫码登录，并保留窗口运行。登录失效后重新登录即可继续待发任务；结果待核对的消息仍需先核对。本页检测不会发送消息，笔记发布尚未接入。</Notice>
  </Panel>;
}
