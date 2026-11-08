import React, { useEffect, useMemo, useState } from "react";
import { Button, Icon } from "./ui";

export const HELP_SECTIONS = [
  ["home", "概览", "查看网盘账号、作品仓库、群目标和转存记录的整体状态；按“开始配置”逐步进入对应模块。"],
  ["settings", "基础配置", "配置内置转存引擎使用的百度/夸克账号和保存目录，编辑资源来源方向，以及消息模板。保存账号后可在转存管理中继续配置任务。"],
  ["transfer", "转存管理", "这里是 cloud-auto-save v0.8.18 的统一入口：添加网盘账号、查看账号目录、创建单次或定时转存任务，并查看任务状态。内置引擎在后台私有端口运行，页面通过登录后的代理访问。"],
  ["resources", "资源收集", "输入作品名搜索普通资源页面，或粘贴已打开页面的内容，提取链接、海报地址和更新说明。网站验证受阻会显示原因。核对正式片名、年份、季数和原文件夹名后保存；生成计划并提交时，系统逐盘检查仓库与重复请求。连载加入定时任务，完结资源单次运行。提交响应不代表文件保存完成，请在转存管理核实。"],
  ["followup", "追更管理", "登记已有转存任务后，系统会周期性核对网盘目录。来源失效时，完结且全集齐全的任务进入完结归档；未完结任务等待新的来源并保留更新记录。"],
  ["groups", "群聊管理", "维护 QQ 群、QQ 频道和小红书群目标的名称、标识与启用状态。QQ 频道需要同时填写频道 ID 与子频道 ID。"],
  ["delivery", "发送队列", "将准备好的消息分发为每个群目标独立任务，并分别查看等待、发送中、成功、失败或待核对状态。QQ 群文字发送已接入 Windows 执行端：在部署电脑登录 QQ、保持桌面解锁，将本页生成的配对令牌保存到本地 sender.json 并启动 sender-agent。令牌配对不代表执行端在线。执行端会核对群名、输入内容和发送后的消息回显；结果待核对时请先查看目标群，避免重复发送。QQ 频道和小红书群仍需校准，小红书笔记发布已暂停。"],
  ["template", "消息模板", "编辑群消息格式，使用 {title}、{progress}、{baidu_url}、{quark_url} 变量；下方预览不会发送消息。"],
  ["catalog", "作品仓库", "查看已关联网盘账号同步的原文件夹名称和路径，用正式片名、年份、季数核对相近名称，并确认作品与原文件夹的对应关系。"],
  ["history", "运行记录", "查看本地操作、实际转存记录和远程任务配置。追更新增文件、替代来源和完结归档在追更管理中查看。"],
  ["account", "账户与安全", "点击右上角头像查看账户名并修改密码。保存后旧会话失效。忘记当前密码时，在部署电脑的交互终端运行 python -m film_share.admin_recovery --data-dir data（替换为实际数据目录），按隐藏提示输入两次新密码。网页不提供免登录重置入口。"],
];

export function HelpPanel({ onClose }) {
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState("home");
  useEffect(() => {
    const close = (event) => event.key === "Escape" && onClose();
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);
  const sections = useMemo(() => HELP_SECTIONS.filter(([, title, text]) => `${title} ${text}`.toLowerCase().includes(query.toLowerCase())), [query]);
  const current = HELP_SECTIONS.find(([id]) => id === selected) || sections[0] || HELP_SECTIONS[0];
  return <div className="help-backdrop" role="presentation" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
    <section className="help-panel" role="dialog" aria-modal="true" aria-labelledby="help-title">
      <div className="help-head"><div><h2 id="help-title">Binding 使用帮助</h2><p>每个模块的用途、操作方法和状态说明</p></div><button className="icon-button" aria-label="关闭帮助" onClick={onClose}>×</button></div>
      <div className="help-search"><Icon name="resources" size={17} /><input aria-label="搜索帮助" placeholder="搜索模块或功能" value={query} onChange={(event) => setQuery(event.target.value)} /></div>
      <div className="help-body"><nav className="help-nav">{sections.map(([id, title]) => <button className={current[0] === id ? "selected" : ""} key={id} onClick={() => setSelected(id)}>{title}</button>)}</nav><article className="help-copy"><span className="help-kicker">使用说明</span><h3>{current[1]}</h3><p>{current[2]}</p><h4>常用步骤</h4><ol><li>先在基础配置或转存管理中完成账号连接。</li><li>根据页面提示保存配置，再回到概览确认状态。</li><li>遇到待核对、等待补源或连接失败时，查看对应模块的说明和运行记录。</li></ol></article></div>
    </section>
  </div>;
}
