import React, { useEffect, useMemo, useState } from "react";
import { Button, Icon } from "./ui";

export const HELP_SECTIONS = [
  ["home", "概览", "查看网盘账号、作品仓库、群目标和转存记录的整体状态；按“开始配置”逐步进入对应模块。"],
  ["settings", "基础配置", "统一设置保存目录、转存 Cron 定时规则、运行通知渠道、插件参数、匹配与重命名规则、搜索服务及资源来源。每个标签只保存当前分区。已保存凭据不回显；保留占位值会继续使用原凭据。"],
  ["accounts", "网盘账号", "原生管理夸克、115、百度、迅雷、阿里、UC、123 和天翼账号。支持启用、默认账号、改名、删除、令牌维护、阿里扫码与天翼验证码登录。账号改名会同步更新转存任务；仍被任务引用时不能直接删除。百度和夸克账号保存后会自动发现并关联仓库。"],
  ["transfer", "转存任务", "创建、编辑、复制、导入和运行转存任务。可浏览来源与目标目录、选择起始文件、预览文件匹配与重命名、设置运行星期和截止日期、插件选项及转存后本地同步。手动运行会立即执行并显示本次输出；输出结束不等于网盘新增内容已验证。"],
  ["sync", "本地同步", "管理部署设备 datafiles 下的目录同步任务，支持增量或覆盖、文件名或 MD5 匹配、文件类型与正则筛选、计划和通知。支持执行输出、停止、回滚与释放锁，以及分页或目录树查看同步记录。回滚会删除本次已同步的目标文件；清理记录会保留文件，但后续增量同步可能重新处理。Docker 需要挂载本地目录。"],
  ["resources", "作品与链接", "点击正式作品名称输入框会列出所有已有正式片名，输入可筛选，也可直接填写新片名。选择已有片名后，自动回填已有登记的年份、季数、转存来源链接、原文件夹名和更新说明等资料；有多份同名资料时需按年份、季数和来源选择。自己的仓库目录及已保存分享链接单独展示，不会填入转存来源。缺失资料留空，回填后仍需保存。也可手工提供片名和用于转存的百度/夸克来源链接，补全年份、季数、原文件夹名和更新说明。自动选片已暂停，网页读取保留为辅助。系统逐盘查重，连载加入定时任务，完结资源单次运行；已有部分内容时可沿唯一已确认目录续更。提交响应不代表文件保存完成。"],
  ["followup", "追更管理", "登记已有转存任务后，系统会周期性核对网盘目录。来源失效时，完结且全集齐全的任务进入完结归档；未完结任务等待新的来源并保留更新记录。"],
  ["updates", "更新通知", "为已登记追更的作品选择预设 QQ 群并开启通知。首次完整扫描仅建基线；后续自己的网盘确实新增正片，且自己的分享归属和新文件均通过验证后才入队。自有链接留空时自动创建并复用，不能填转存来源链接。双盘分别描述实际进度，同集不重复通知。暂停会取消未领取任务，恢复不补发暂停期间历史。真实发送需要 Windows QQ 执行端在线；小红书群、频道、图片仍待接入。"],
  ["groups", "群聊管理", "维护 QQ 群、QQ 频道和小红书群目标的名称、标识与启用状态。QQ 频道需要同时填写频道 ID 与子频道 ID。"],
  ["delivery", "发送队列", "将准备好的消息分发为每个群目标独立任务，并分别查看等待、发送中、成功、失败或待核对状态。QQ 群文字发送已接入 Windows 执行端：在部署电脑登录 QQ、保持桌面解锁，将本页生成的配对令牌保存到本地 sender.json 并启动 sender-agent。令牌配对不代表执行端在线。执行端会核对群名、输入内容和发送后的消息回显；结果待核对时请先查看目标群，避免重复发送。QQ 频道和小红书群仍需校准，小红书笔记发布已暂停。"],
  ["template", "消息模板", "编辑群消息格式，使用 {title}、{progress}、{baidu_url}、{quark_url} 变量；下方预览不会发送消息。"],
  ["catalog", "作品仓库", "按百度/夸克网盘和账号查看一级目录，点击展开下一级；列表超过 10 行高度后滚动查看，搜索保留上层目录。右上角“刷新目录”重新读取索引并更新各网盘的分享链接，“同步账号”重新扫描网盘文件。已获取的永久分享链接会一直保存在本地；刷新页面、搜索、切换网盘、展开目录和重启均复用原链接，复制文案也复用原链接，只有主动点击“刷新目录”才重新核对。账号或目录身份变化时需要重新获取。浏览、下载、保存三列使用网盘原始计数，合计可精确对应单个目录的全部分享记录，不代表去重人数；多目录混合分享不分摊。账号栏显示统计时间并支持单独刷新统计。0 表示已读取到零次，-- 表示未分享、缺少数据或无法核实，可悬停查看原因；读取不完整时标明小计。百度已接入，夸克暂时无法可靠确认目录归属，显示暂不提供。尚未获取链接的真实目录首次进入可见区域时会自动排队获取，已经获取的目录直接复用；首次获取成功不弹窗。链接采用等宽字体，点击已显示的永久分享链接即可直接复制当前地址和提取码，不会为复制再次请求网盘。右侧加粗蓝色“复制文案”按钮会使用当前正式片名，只合并正式片名完全一致的已有永久分享链接，并直接复制完整文案；没有链接的网盘不展示，文案查询不会创建分享。正式片名支持点击编辑、失焦或回车保存。片名下方不再设置重复的“分享文案”预览入口，统一使用右侧“复制文案”；没有可展示的链接或复制失败时显示具体原因，复制失败会保留文案供手动选择或重试。未取得链接时可点击“获取永久分享链接”或失败后的重试入口；获取过程优先复用已有永久分享，无可复用链接且分享历史核对完整时才创建，确认所属账号、目录和永久有效期，保留提取码。仅导入的清单需先关联并同步真实账号；分享历史读取不完整或无法确认有效期时显示原因。用正式片名、年份、季数核对相近名称并确认对应关系。"],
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
      <div className="help-body"><nav className="help-nav">{sections.map(([id, title]) => <button className={current[0] === id ? "selected" : ""} key={id} onClick={() => setSelected(id)}>{title}</button>)}</nav><article className="help-copy"><span className="help-kicker">使用说明</span><h3>{current[1]}</h3><p>{current[2]}</p><h4>常用步骤</h4><ol><li>先在网盘账号中保存账号，再设置保存目录和转存任务。</li><li>根据页面提示保存配置，再回到概览确认状态。</li><li>遇到待核对、等待补源或连接失败时，查看对应模块的说明和运行记录。</li></ol></article></div>
    </section>
  </div>;
}
