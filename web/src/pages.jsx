import { useFeedbackError } from "./feedback";
import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import {
  Button,
  Channel,
  Empty,
  Field,
  Icon,
  Notice,
  Panel,
  Status,
  ModuleTabs,
  useModuleSection,
} from "./ui";
import sample from "../../examples/inventory.json";
import { CatalogInventory } from "./catalog-inventory";
import { DriveDirectory, RemoteAccounts, RemoteTasks } from "./remote";
import { ResourceTitlePicker } from "./resource-title-picker";

import { EngineAutomationSettings, AUTOMATION_SECTIONS } from "./engine-settings";
import { XiaohongshuSettings } from "./xiaohongshu-settings";

const SETTINGS_SECTIONS = [["connection", "运行服务"], ["accounts", "仓库关联"], ["directories", "保存目录"], ["sources", "资源来源"], ["xiaohongshu", "小红书"], ...AUTOMATION_SECTIONS];
const EXTERNAL_SETTINGS_SECTIONS = SETTINGS_SECTIONS.slice(0, 5);
const DELIVERY_SECTIONS = [["queue", "任务队列"], ["compose", "准备消息"], ["agent", "执行端设置"]];
const HISTORY_SECTIONS = [["activity", "操作记录"], ["transfers", "本地转存记录"], ["remote", "远程任务配置"]];
const CATALOG_SECTIONS = [["inventory", "仓库目录"], ["matching", "片名对应"], ["accounts", "同步账号"], ["import", "清单导入"]];

function ResourceSources({ data, run, busy }) {
  const [sources, setSources] = useState(data.settings.resource_sources || []);
  const [health, setHealth] = useState({});
  const [checking, setChecking] = useState("");
  const healthVersion = useRef(0);
  useEffect(() => {
    let active = true;
    const version = ++healthVersion.current;
    setSources(data.settings.resource_sources || []);
    setHealth({});
    api("resource-sources/health").then(result => {if (active && version === healthVersion.current) setHealth(Object.fromEntries((result.items || []).map(row => [row.source_id, row])));}).catch(() => {});
    return () => {active = false;};
  }, [data.settings.resource_sources]);
  const change = (index, key, value) => {
    healthVersion.current++;
    setHealth(current => ({...current, [sources[index].id]: null}));
    setSources(rows => rows.map((row, i) => i === index ? {...row, [key]: value} : row));
  };
  async function check(row) {
    const version = ++healthVersion.current;
    setChecking(row.id); setHealth(current => ({...current, [row.id]: {loading: true}}));
    try { const result = await api("resource-sources/check", {source: {...row, search_param: row.search_param || "s", page_param: row.page_param || "page"}}); if (version === healthVersion.current) setHealth(current => ({...current, [row.id]: result})); }
    catch (error) { if (version === healthVersion.current) setHealth(current => ({...current, [row.id]: {status: "error", reason: error.message}})); }
    finally { setChecking(""); if (version !== healthVersion.current) setHealth(current => ({...current, [row.id]: current[row.id]?.loading ? null : current[row.id]})); }
  }
  return <Panel title="资源来源方向" description="设置寻找资源的网站；资源收集页面会显示启用的来源，可随时修改" action={<Button type="button" tone="secondary" onClick={() => setSources(rows => [...rows, {id: `source-${Date.now()}`, name: "", url: "", kind: "html", search_param: "s", page_param: "page", enabled: true}])} disabled={busy || sources.length >= 20}>添加来源</Button>}>
    <div className="source-config-list">{sources.map((row, index) => { const result = health[row.id]; return <div className="source-config-row" key={row.id}>
      <Field label="来源名称"><input value={row.name} maxLength={100} onChange={e => change(index, "name", e.target.value)} /></Field>
      <Field label="网站地址"><input type="url" value={row.url} onChange={e => change(index, "url", e.target.value)} placeholder="https://…" /></Field>
      <Field label="来源类型"><select value={row.kind || "html"} onChange={e => change(index, "kind", e.target.value)}><option value="html">普通网页</option><option value="rss">RSS</option></select></Field>
      <label className="checkbox"><input type="checkbox" checked={row.enabled} onChange={e => change(index, "enabled", e.target.checked)} />启用</label>
      <div className="source-config-actions"><Button type="button" tone="secondary" disabled={busy || Boolean(checking) || !row.url} onClick={() => check(row)}>{checking === row.id ? "检测中…" : "检查来源"}</Button><Button type="button" tone="text" disabled={busy || Boolean(checking) || sources.length <= 1} onClick={() => setSources(rows => rows.filter((_, i) => i !== index))}>删除</Button></div>
      {row.kind === "rss" ? <><Field label="搜索参数" hint="RSS 不使用此项"><input value={row.search_param || "s"} disabled /></Field><Field label="分页参数" hint="RSS 按本地分页"><input value={row.page_param || "page"} disabled /></Field></> : <><Field label="搜索参数"><input value={row.search_param || "s"} maxLength={32} onChange={e => change(index, "search_param", e.target.value)} /></Field><Field label="分页参数"><input value={row.page_param || "page"} maxLength={32} onChange={e => change(index, "page_param", e.target.value)} /></Field></>}
      {result ? <div className={`source-config-health ${result.loading ? "loading" : result.status === "available" ? "good" : result.status === "unknown" ? "loading" : "bad"}`} role="status">{result.loading ? "正在检查当前填写的来源…" : result.status === "available" ? `来源可用 · ${row.kind === "rss" ? "RSS" : "网页"} · ${result.elapsed_ms ?? 0} ms` : result.status === "unknown" ? "当前配置尚未检查" : `检查失败：${result.reason || ({challenge:"网站要求浏览器验证", timeout:"读取超时", unsafe_url:"地址不符合公开 HTTPS 读取要求", network:"网络连接失败", unavailable:"来源暂不可用"})[result.error_code] || result.error_code || "来源不可用"}`}{result.last_success_at ? <small>上次成功：{new Date(result.last_success_at).toLocaleString("zh-CN", {hour12:false})}</small> : null}</div> : null}
      <small className="source-draft-note">检查使用当前填写值，修改后需重新检查；保存配置后其他页面才会使用新的来源。</small>
    </div>; })}</div>
    <div className="panel-bottom"><span>启用的来源可在资源收集页搜索、读取或粘贴解析。检查只读取来源，不保存正文，不创建转存或发送任务。</span><Button type="button" disabled={busy} onClick={() => run(() => api("resource-sources", {sources}), "资源来源已保存")}>保存资源来源</Button></div>
  </Panel>;
}

export function Settings({ data, run, busy }) {
  const bundled = Boolean(data.engine?.bundled);
  const sections = bundled ? SETTINGS_SECTIONS : EXTERNAL_SETTINGS_SECTIONS;
  const [section, setSection] = useModuleSection("settings", sections);
  const [directoryVersion, setDirectoryVersion] = useState(0);
  const [form, setForm] = useState({
    ...data.settings,
    cas_token: "",
    clear_cas_token: false,
  });
  useEffect(
    () => setForm({ ...data.settings, cas_token: "", clear_cas_token: false }),
    [data.settings],
  );
  const change = (key, value) =>
    setForm((current) => ({ ...current, [key]: value }));
  async function save(event) {
    event.preventDefault();
    const payload = Object.fromEntries(
      Object.entries(form).filter(([key]) =>
        bundled
          ? !key.startsWith("cas_") && key !== "clear_cas_token" && key !== "resource_sources"
          : key !== "cas_token_configured" && key !== "resource_sources",
      ),
    );
    const result = await run(() => api("settings", payload), "配置已保存");
    if (result) {
      setForm((value) => ({ ...value, cas_token: "", clear_cas_token: false }));
      setDirectoryVersion((value) => value + 1);
    }
  }
  return (
    <>
      <ModuleTabs module="settings" items={sections} value={section} onChange={setSection} busy={busy} />
      {section === "xiaohongshu" ? <XiaohongshuSettings data={data} run={run} busy={busy} /> : null}
      <section className="module-pane" hidden={section !== "connection"}>
      <form onSubmit={save}>
      {bundled ? (
        <Panel
          title="转存与仓库服务"
          description={`网盘适配与定时执行已集成 · 引擎版本 ${data.engine.version || ""}`}
          action={<span className="status good">内置引擎</span>}
        >
          <p className="muted">网盘账号、转存任务、定时规则与本地同步统一在左侧导航和基础配置中管理。账号保存后会自动更新仓库关联。</p>
          <div className="connection-actions">
            <a className="button primary" href="#accounts">网盘账号<Icon name="arrow" size={16} /></a>
            <a className="button secondary" href="#transfer">转存任务</a>
            <Button
              type="button"
              tone="secondary"
              disabled={busy}
              onClick={async () => {
                const result = await run(
                  () => api("engine/refresh", {}),
                  "账号与仓库已更新，新账号已进入同步队列",
                );
                if (result) setDirectoryVersion((value) => value + 1);
              }}
            >更新账号与仓库</Button>
          </div>
        </Panel>
      ) : (
      <Panel
        title="转存服务连接"
        description="连接你已部署的 cloud-auto-save v0.8.18"
        action={
          <span className={`connection-state ${data.probe ? "connected" : ""}`}>
            <span />
            {data.probe ? "最近测试通过" : "尚未验证连接"}
          </span>
        }
      >
        <div className="form-grid">
          <Field
            label="服务地址"
            hint="填写从 Binding 服务所在环境能够访问的地址。"
          >
            <input
              type="url"
              placeholder="http://127.0.0.1:5005"
              value={form.cas_base_url}
              onChange={(e) => change("cas_base_url", e.target.value)}
            />
          </Field>
          <Field
            label="API 令牌"
            hint={
              data.settings.cas_token_configured
                ? "已配置。留空保存会保留已有令牌。"
                : "填写现有转存服务的 API 令牌。"
            }
          >
            <input
              type="password"
              autoComplete="new-password"
              placeholder={
                data.settings.cas_token_configured
                  ? "已配置，输入新令牌可替换"
                  : "输入 API 令牌"
              }
              value={form.cas_token}
              onChange={(e) => change("cas_token", e.target.value)}
            />
          </Field>
        </div>
        <div className="connection-actions">
          <label className="checkbox">
            <input
              type="checkbox"
              checked={form.clear_cas_token}
              onChange={(e) => change("clear_cas_token", e.target.checked)}
            />
            清除已保存令牌
          </label>
          <Button
            type="button"
            disabled={busy || !form.cas_base_url}
            onClick={async () => {
              const { cas_token_configured, ...payload } = form;
              const result = await run(
                () => api("connect", payload),
                "连接成功，已发现账号并启动新账号仓库同步",
              );
              if (result) {
                setForm((value) => ({
                  ...value,
                  cas_token: "",
                  clear_cas_token: false,
                }));
                setDirectoryVersion((value) => value + 1);
              }
            }}
          >
            保存并连接
          </Button>
          <Button
            tone="secondary"
            type="button"
            disabled={
              busy ||
              !data.settings.cas_base_url ||
              !data.settings.cas_token_configured
            }
            onClick={async () => {
              const result = await run(
                () => api("probe-cas", {}),
                "已刷新连接与账号发现，新账号已进入同步队列",
              );
              if (result) setDirectoryVersion((value) => value + 1);
            }}
          >
            刷新已保存的连接
          </Button>
        </div>
        {data.probe ? (
          <div className="probe-summary">
            <Icon name="check" size={17} />
            <span>
              最近一次测试读取到 {(data.probe.accounts || []).length} 个账号、
              {data.probe.task_count} 项任务。
            </span>
          </div>
        ) : null}
        <Notice>
          保存并连接会发现真实账号，并自动扫描新发现的已启用账号；不执行转存或发送群消息。Docker
          中访问 Windows 宿主机服务时，可使用 host.docker.internal。
        </Notice>
      </Panel>
      )}
      {!bundled ? <div className="form-footer">
        <span>配置保存在本机，更新项目后保留。</span>
        <Button type="submit" disabled={busy}>{busy ? "正在处理…" : "保存配置"}</Button>
      </div> : null}
      </form>
      </section>
      <section className="module-pane" hidden={section !== "accounts"}>
      <RemoteAccounts data={data} run={run} busy={busy} />
      </section>
      <section className="module-pane" hidden={section !== "directories"}>
      <form onSubmit={save}>
      <Panel
        title="网盘账号与保存目录"
        description="选择已关联账号和真实目录，登录凭据在网盘账号中统一管理"
      >
        {["baidu", "quark"].map((drive) => (
          <DriveDirectory
            key={`${drive}:${directoryVersion}`}
            drive={drive}
            accounts={data.remote?.accounts || []}
            form={form}
            setForm={setForm}
            run={run}
            busy={busy}
          />
        ))}
        <Notice>
          保存目录用于资源转存配置。QQ 群文字消息可由 Windows 执行端发送；自动选片、QQ 频道和小红书群仍待接入。扫描不会重命名网盘内容。
        </Notice>
      </Panel>
      <div className="form-footer">
        <span>配置保存在本机，更新项目后保留。</span>
        <Button type="submit" disabled={busy}>
          {busy ? "正在处理…" : "保存配置"}
        </Button>
      </div>
      </form>
      </section>
      <section className="module-pane" hidden={section !== "sources"}>
        <ResourceSources data={data} run={run} busy={busy} />
      </section>
      {bundled ? <EngineAutomationSettings section={section} run={run} busy={busy} /> : null}
    </>
  );
}

const EMPTY_GROUP = { channel: "qq", name: "", identifier: "", subchannel: "", enabled: true };
export function Groups({ data, run, busy }) {
  const [form, setForm] = useState({ ...EMPTY_GROUP });
  const [remove, setRemove] = useState(null);
  const change = (key, value) => setForm({ ...form, [key]: value, ...(key === "channel" ? { subchannel: "" } : {}) });
  async function save(event) {
    event.preventDefault();
    const result = await run(() => api("groups", form), "群目标已保存");
    if (result) setForm({ ...EMPTY_GROUP });
  }
  return (
    <>
      <Notice>
        发送目标由你预先配置。保存目标不会发送消息；发送内容须先加入发送队列。
      </Notice>
      <div className="groups-grid">
        <Panel
          title="分享群聊"
          description={`共 ${data.groups.length} 个群，${data.groups.filter((g) => g.enabled).length} 个已启用`}
        >
          <div className="group-list">
            {data.groups.length ? (
              data.groups.map((group) => (
                <article className="group-row" key={group.id}>
                  <Channel channel={group.channel} />
                  <div className="group-details">
                    <h3>{group.name}</h3>
                    <p>
                      {group.channel === "qq" ? "QQ 群" : group.channel === "qq_channel" ? "QQ 频道" : "小红书群"} ·{" "}
                      {group.identifier}
                    </p>
                    {group.channel === "qq_channel" ? <p>子频道 · {group.subchannel}</p> : null}
                    {remove === group.id ? (
                      <div className="delete-confirm">
                        <span>确认删除这个群配置？</span>
                        <Button
                          tone="danger"
                          disabled={busy}
                          onClick={async () => {
                            const result = await run(
                              () => api("groups/delete", { id: group.id }),
                              "群目标已删除",
                            );
                            if (result) setRemove(null);
                            if (form.id === group.id)
                              setForm({ ...EMPTY_GROUP });
                          }}
                        >
                          确认删除
                        </Button>
                        <Button tone="text" onClick={() => setRemove(null)}>
                          取消
                        </Button>
                      </div>
                    ) : (
                      <div className="row-actions">
                        <button
                          onClick={() => {
                            setForm({ ...group });
                            setRemove(null);
                          }}
                        >
                          编辑
                        </button>
                        <button
                          className="danger-text"
                          onClick={() => setRemove(group.id)}
                        >
                          删除
                        </button>
                      </div>
                    )}
                  </div>
                  <button
                    type="button"
                    className={`switch ${group.enabled ? "on" : ""}`}
                    role="switch"
                    aria-checked={group.enabled}
                    aria-label={`${group.name}启用状态`}
                    disabled={busy}
                    onClick={() =>
                      run(
                        () =>
                          api("groups", { ...group, enabled: !group.enabled }),
                        "群目标状态已更新",
                      )
                    }
                  >
                    <span />
                  </button>
                </article>
              ))
            ) : (
              <Empty
                icon="groups"
                title="还没有添加群聊"
                description="在右侧添加 QQ 群、QQ 频道或小红书群。"
              />
            )}
          </div>
        </Panel>
        <Panel
          title={form.id ? "编辑群目标" : "添加群目标"}
          description="名称便于辨认，群标识用于后续定位"
        >
          <form onSubmit={save} className="stack-form">
            <Field label="分享渠道">
              <select
                value={form.channel}
                onChange={(e) => change("channel", e.target.value)}
              >
                <option value="qq">QQ 群</option>
                <option value="qq_channel">QQ 频道</option>
                <option value="xiaohongshu">小红书群</option>
              </select>
            </Field>
            <Field label={form.channel === "qq_channel" ? "频道名称" : "群名称"}>
              <input
                required
                maxLength={200}
                placeholder="例如：追剧分享一群"
                value={form.name}
                onChange={(e) => change("name", e.target.value)}
              />
            </Field>
            <Field
              label={form.channel === "qq_channel" ? "频道标识" : "群标识"}
              hint={
                form.channel === "qq"
                  ? "填写实际 QQ 群号。"
                  : form.channel === "qq_channel" ? "填写 QQ 频道 ID。" : "填写群链接或发送端可识别的群标识。"
              }
            >
              <input
                required
                maxLength={200}
                placeholder={
                  form.channel === "qq" ? "输入 QQ 群号" : form.channel === "qq_channel" ? "输入频道 ID" : "输入小红书群标识"
                }
                value={form.identifier}
                onChange={(e) => change("identifier", e.target.value)}
              />
            </Field>
            {form.channel === "qq_channel" ? (
              <Field label="子频道 ID" hint="发送时会进入这个子频道">
                <input required maxLength={200} placeholder="输入子频道 ID" value={form.subchannel || ""} onChange={(e) => change("subchannel", e.target.value)} />
              </Field>
            ) : null}
            <label className="checkbox">
              <input
                type="checkbox"
                checked={form.enabled}
                onChange={(e) => change("enabled", e.target.checked)}
              />
              启用这个群目标
            </label>
            <div className="inline-actions">
              <Button disabled={busy} type="submit">
                {form.id ? "保存修改" : "添加群目标"}
              </Button>
              {form.id ? (
                <Button
                  tone="secondary"
                  type="button"
                  onClick={() => setForm({ ...EMPTY_GROUP })}
                >
                  取消编辑
                </Button>
              ) : null}
            </div>
          </form>
        </Panel>
      </div>
    </>
  );
}

const DELIVERY_STATUS = {
  pending: "等待执行端",
  sending: "发送中",
  sent: "已发送",
  failed: "发送失败",
  unknown: "结果待核对",
};

export function DeliveryQueuePage({ data, run, busy }) {
  const [section, setSection] = useModuleSection("delivery", DELIVERY_SECTIONS);
  const enabledGroups = data.groups.filter((group) => group.enabled);
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [selected, setSelected] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [channelFilter, setChannelFilter] = useState("all");
  const [queueRefreshing, setQueueRefreshing] = useState(false);
  const [loadError, setLoadError] = useFeedbackError();
  const [agentToken, setAgentToken] = useState("");
  const [operationId, setOperationId] = useState(() => crypto.randomUUID());

  useEffect(() => {
    setSelected(enabledGroups.map((group) => group.id));
  }, [data.groups.map((group) => `${group.id}:${group.enabled}`).join("|")]);
  useEffect(() => {
    let active = true;
    const refresh = () => api("delivery").then((items) => {
      if (active) { setJobs(items); setLoadError(""); }
    }).catch((error) => { if (active) setLoadError(error.message); });
    refresh();
    const timer = window.setInterval(refresh, 5000);
    return () => { active = false; window.clearInterval(timer); };
  }, []);

  async function enqueue(event) {
    event.preventDefault();
    const result = await run(
      () => api("delivery/enqueue", {
        group_ids: selected,
        operation_id: operationId,
        message: { title, text },
      }),
      "消息已加入发送队列",
    );
    if (result) { setTitle(""); setText(""); setOperationId(crypto.randomUUID()); setSection("queue"); setJobs(await api("delivery")); }
  }

  async function pairAgent() {
    const result = await run(() => api("agent/token", {}), "执行端令牌已生成，请立即复制保存");
    if (result?.token) setAgentToken(result.token);
  }

  async function refreshQueue() {
    setQueueRefreshing(true);
    try { setJobs(await api("delivery")); setLoadError(""); }
    catch (error) { setLoadError(error.message); }
    finally { setQueueRefreshing(false); }
  }
  async function retryJob(id) {
    const result = await run(() => api("delivery/retry", { id }), "任务已重新加入发送队列");
    if (result) await refreshQueue();
  }
  async function reconcileJob(id, status) {
    const result = await run(
      () => api("delivery/reconcile", { id, status }),
      status === "sent" ? "已记录为发送成功，不会重复发送" : "已记录为未发送，可按需手动重试",
    );
    if (result) await refreshQueue();
  }
  const visibleJobs = jobs.filter(job => (statusFilter === "all" || job.status === statusFilter)
    && (channelFilter === "all" || job.target_channel === channelFilter)
    && (!query.trim() || `${job.current_title || ""} ${job.title || ""} ${job.target_name || ""} ${job.last_error || ""}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())));
  const pendingCount = jobs.filter(job => job.status === "pending").length;
  const filtered = query || statusFilter !== "all" || channelFilter !== "all";
  function clearFilters() { setQuery(""); setStatusFilter("all"); setChannelFilter("all"); }

  return (
    <>
      <ModuleTabs module="delivery" items={DELIVERY_SECTIONS} value={section} onChange={setSection} busy={busy} />
      <section className="module-pane" hidden={section !== "agent"}>
      <Panel title="Windows 本机执行端" description={data.sender_agent?.paired ? "已生成配对凭据。QQ 群文字发送已接入，需要在登录 QQ 的 Windows 桌面启动执行端；配对状态不代表执行端正在运行。重新生成令牌会立即使旧令牌失效。" : "QQ 群文字发送已接入。先生成令牌并保存到部署电脑的执行端配置，再启动执行端领取队列任务。"}>
        <p><span className={`status ${data.sender_agent?.online ? "good" : ""}`}>{data.sender_agent?.online ? {idle: "执行端在线 · 等待任务", sending: "执行端在线 · 正在发送", error: "执行端在线 · 遇到错误"}[data.sender_agent.state] || "执行端在线" : "执行端离线"}</span>{data.sender_agent?.last_seen_at ? <small> 最近心跳：{new Date(data.sender_agent.last_seen_at).toLocaleString("zh-CN", {hour12: false})}</small> : null}</p>
        <div className="inline-actions">
          <Button tone="secondary" disabled={busy} onClick={pairAgent}>{data.sender_agent?.paired ? "重新生成执行端令牌" : "生成执行端令牌"}</Button>
        </div>
        {agentToken ? <div className="agent-token"><code>{agentToken}</code><Button tone="secondary" onClick={() => run(async () => { await navigator.clipboard.writeText(agentToken); return true; }, "执行端令牌已复制")}>复制令牌</Button><small>令牌只显示在这里一次。请只保存在部署电脑本机配置中。</small></div> : null}
        <Notice>
          请保持 QQ 已登录、桌面解锁。执行端通过本机文字识别核对群名和消息回显；QQ 频道与小红书群仍需校准，小红书笔记发布已暂停。
          {data.sender_agent?.qq_last_sent_at ? ` 最近一次 QQ 发送成功记录：${new Date(data.sender_agent.qq_last_sent_at).toLocaleString("zh-CN", { hour12: false })}。` : "尚无已确认的 QQ 发送成功记录。"}
        </Notice>
        <details>
          <summary>执行端启动说明</summary>
          <ol>
            <li>在部署电脑的项目目录安装 <code>requirements-sender.txt</code> 中的依赖，并登录 QQ。</li>
            <li>首次运行 <code>python -m film_share sender-agent --init --config data/sender/sender.json</code>，在生成的本地配置中填写当前后台地址和执行端令牌。</li>
            <li>运行 <code>python -m film_share sender-agent --config data/sender/sender.json</code>。执行端按队列顺序领取任务；关闭它会停止领取新任务。</li>
          </ol>
        </details>
      </Panel>
      </section>
      <section className="module-pane" hidden={section !== "compose"}>
      <Panel title="准备群消息" description="一条消息会按目标拆分成独立任务，分别记录发送结果。">
        <Notice>作品自动更新消息在<a href="#updates/settings">更新通知</a>配置；这里用于手动准备一条群消息。{!data.sender_agent?.online ? <> 执行端当前离线，入队后会等待它上线。<a href="#delivery/agent">查看执行端</a></> : null}</Notice>
        <form className="stack-form" onSubmit={enqueue}>
          <Field label="作品或消息标题">
            <input required maxLength={500} value={title} onChange={(event) => setTitle(event.target.value)} />
          </Field>
          <Field label="消息正文">
            <textarea required rows={6} maxLength={10000} value={text} onChange={(event) => setText(event.target.value)} />
          </Field>
          <fieldset className="delivery-targets">
            <legend>发送到已启用的目标</legend>
            {enabledGroups.length ? <div className="queue-selection-actions"><span>已选择 {selected.length} / {enabledGroups.length} 个目标</span><Button type="button" tone="text" onClick={() => setSelected(enabledGroups.map(group => group.id))}>全选</Button><Button type="button" tone="text" onClick={() => setSelected([])}>取消全选</Button></div> : null}
            {enabledGroups.length ? enabledGroups.map((group) => (
              <label className="checkbox" key={group.id}>
                <input type="checkbox" checked={selected.includes(group.id)} onChange={(event) => setSelected(event.target.checked ? [...selected, group.id] : selected.filter((id) => id !== group.id))} />
                <span>{group.name} · {group.channel === "qq" ? "QQ 群" : group.channel === "qq_channel" ? `QQ 频道 / ${group.subchannel} · 待校准` : "小红书群 · 待校准"}</span>
              </label>
            )) : <p className="muted">请先在群聊管理添加并启用目标。</p>}
          </fieldset>
          <div className="form-footer">
            <span>入队后不会重复创建完全相同目标与内容的任务。</span>
            <Button type="submit" disabled={busy || !selected.length}>加入发送队列</Button>
          </div>
        </form>
      </Panel>
      </section>
      <section className="module-pane" hidden={section !== "queue"}>
      <Panel title="发送队列" description={`显示 ${visibleJobs.length} / 共 ${jobs.length} 条目标任务，状态每 5 秒刷新`} action={<div className="inline-actions"><Button tone="secondary" disabled={busy || queueRefreshing} onClick={refreshQueue}>{queueRefreshing ? "正在刷新…" : "刷新队列"}</Button><Button disabled={busy} onClick={() => setSection("compose")}>准备消息<Icon name="plus" size={16} /></Button></div>}>
        <div className={`queue-health ${data.sender_agent?.online ? "" : "offline"}`}><span className={`status ${data.sender_agent?.online ? "good" : ""}`}>{data.sender_agent?.online ? "执行端在线" : "执行端离线"}</span><p>{data.sender_agent?.online ? "执行端已连接，按队列领取任务；以每条消息的实际结果为准。" : pendingCount ? `${pendingCount} 条任务正在等待。请在登录 QQ 的 Windows 桌面启动执行端。` : "需要发送时，请先启动已配对的 Windows 执行端。"}</p><a href="#delivery/agent">执行端设置 →</a></div>
        {loadError ? <div className="queue-load-error" role="alert">队列刷新失败：{loadError}。已加载内容仍保留。<Button tone="text" onClick={refreshQueue} disabled={queueRefreshing}>重试</Button></div> : null}
        <Notice>“已发送”表示执行端确认了消息回显；“结果待核对”表示发送可能已发生，请先查看目标群，避免重复发送。</Notice>
        <div className="queue-counts" aria-label="按发送状态筛选">{[["all", "全部"], ...Object.entries(DELIVERY_STATUS)].map(([value, label]) => <button type="button" key={value} aria-pressed={statusFilter === value} className={`${statusFilter === value ? "active" : ""} ${value === "failed" ? "bad" : ""}`} onClick={() => setStatusFilter(value)}>{label} {value === "all" ? jobs.length : jobs.filter(job => job.status === value).length}</button>)}</div>
        <div className="queue-filters"><Field label="搜索作品、群名或失败原因"><input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="输入片名、群名或错误关键词" /></Field><Field label="目标平台"><select value={channelFilter} onChange={event => setChannelFilter(event.target.value)}><option value="all">全部平台</option><option value="qq">QQ 群</option><option value="qq_channel">QQ 频道</option><option value="xiaohongshu">小红书群</option></select></Field>{filtered ? <Button tone="secondary" onClick={clearFilters}>清空筛选</Button> : null}</div>
        {visibleJobs.length ? <div className="delivery-list">{visibleJobs.map((job) => (
          <article className="delivery-row" key={job.id}>
            <div><strong>{job.current_title || job.title}</strong>{job.current_title && job.title && job.current_title !== job.title ? <small className="muted">当前正式片名：{job.current_title} · 发送时片名：{job.title}</small> : null}{job.title_error ? <small className="error-inline" role="alert">正式片名暂时无法核对：{job.title_error}</small> : null}<p>{job.target_name} · {job.target_channel === "qq" ? "QQ 群" : job.target_channel === "qq_channel" ? `QQ 频道 / ${job.target_subchannel}` : "小红书群"}</p></div>
            <span className={`status ${job.status === "sent" ? "good" : job.status === "failed" ? "bad" : ""}`}>{DELIVERY_STATUS[job.status] || job.status}</span>
            {job.last_error ? <small className={job.status === "failed" ? "delivery-failure" : undefined}>{job.last_error}</small> : null}
            {job.waiting_reason ? <small className="muted">{job.waiting_reason}</small> : null}
            {job.status === "failed" ? <div className="delivery-row-actions"><Button type="button" tone="secondary" disabled={busy} onClick={() => retryJob(job.id)}>仅重试此条</Button></div> : null}
            {job.status === "unknown" ? <div className="delivery-row-actions"><span className="muted">请先查看目标群，再选择核对结果：</span><Button type="button" tone="secondary" disabled={busy} onClick={() => reconcileJob(job.id, "sent")}>确认已发送</Button><Button type="button" tone="text" disabled={busy} onClick={() => reconcileJob(job.id, "failed")}>确认未发送</Button></div> : null}
            <time>{new Date(job.updated_at).toLocaleString("zh-CN", { hour12: false })}</time>
          </article>
        ))}</div> : <Empty icon="groups" title={jobs.length || filtered ? "没有匹配的发送任务" : "队列为空"} description={jobs.length || filtered ? "试试其他关键词，或清空筛选查看全部任务。" : "准备一条消息并选择目标后，任务会显示在这里。"} action={jobs.length || filtered ? <Button tone="secondary" onClick={clearFilters}>清空筛选</Button> : <Button tone="secondary" disabled={busy} onClick={() => setSection("compose")}>准备消息</Button>} />}
      </Panel>
      </section>
    </>
  );
}

export function Templates({ data, run, busy }) {
  const [template, setTemplate] = useState(data.settings.message_template);
  const [preview, setPreview] = useState(null);
  const [catalog, setCatalog] = useState(null);
  const [catalogError, setCatalogError] = useState("");
  const [advancedLinks, setAdvancedLinks] = useState(false);
  const titleRequest = useRef(0);
  const [fields, setFields] = useState({
    title: "",
    progress: "",
    baidu_url: "",
    quark_url: "",
  });
  const change = (key, value) => {
    setFields({ ...fields, [key]: value });
    setPreview(null);
  };
  async function selectTitle(title) {
    const request = ++titleRequest.current;
    setCatalog(null);
    setCatalogError("");
    setAdvancedLinks(false);
    setFields(current => ({ ...current, title, baidu_url: "", quark_url: "" }));
    setPreview(null);
    try {
      const result = await api(`resources/prefill?${new URLSearchParams({ title })}`);
      if (request !== titleRequest.current) return;
      if (result.title !== title || !Array.isArray(result.folders)) throw new Error("作品资料返回的片名或格式不正确，请重新选择");
      const links = { baidu: [], quark: [] };
      for (const folder of result.folders) {
        if (!links[folder.drive] || !folder.share_url) continue;
        if (!links[folder.drive].some(item => item.url === folder.share_url)) {
          links[folder.drive].push({ url: folder.share_url, label: folder.path || folder.name || folder.account });
        }
      }
      const rawVerified = result.verified_links || result.associations?.verified_links || {};
      const verified = Array.isArray(rawVerified) ? rawVerified.reduce((value, item) => {
        if (item?.drive && item.url) value[item.drive] = item.url;
        return value;
      }, {}) : rawVerified;
      const verifiedLinks = {baidu: verified.baidu || verified.baidu_url || "", quark: verified.quark || verified.quark_url || ""};
      setCatalog({ ...result, links, verifiedLinks, linkSource: result.link_source || result.associations?.link_source || "作品仓库已验证分享" });
      setFields(current => ({ ...current,
        title,
        baidu_url: verifiedLinks.baidu || (links.baidu.length === 1 ? links.baidu[0].url : ""),
        quark_url: verifiedLinks.quark || (links.quark.length === 1 ? links.quark[0].url : ""),
      }));
    } catch (failure) {
      if (request !== titleRequest.current) return;
      setCatalogError(failure.message);
    }
  }
  function linkChoices(drive, key) {
    const choices = catalog?.links?.[drive] || [];
    if (choices.length < 2) return null;
    return <Field label={`${drive === "baidu" ? "百度" : "夸克"}自有分享链接选择`} hint="同一网盘有多个目录时不会自动任选，请明确选择后再预览">
      <select value={fields[key]} onChange={event => change(key, event.target.value)}>
        <option value="">暂不选择</option>
        {choices.map(item => <option key={item.url} value={item.url}>{item.label} · {item.url}</option>)}
      </select>
    </Field>;
  }
  useEffect(
    () => setTemplate(data.settings.message_template),
    [data.settings.message_template],
  );
  return (
    <>
      <div className="template-grid">
        <Panel title="群消息模板" description="同一份模板用于 QQ 群和小红书群">
          <Field label="消息正文">
            <textarea
              className="template-editor"
              rows={10}
              value={template}
              onChange={(e) => {
                setTemplate(e.target.value);
                setPreview(null);
              }}
              maxLength={10000}
            />
          </Field>
          <div className="variables-label">点击插入变量</div>
          <div className="variables">
            {[
              ["title", "作品名称"],
              ["progress", "更新情况"],
              ["baidu_url", "百度链接"],
              ["quark_url", "夸克链接"],
            ].map(([key, label]) => (
              <button
                key={key}
                onClick={() => {
                  setTemplate((value) => value + `{${key}}`);
                  setPreview(null);
                }}
              >
                <code>{`{${key}}`}</code>
                <span>{label}</span>
              </button>
            ))}
          </div>
          <div className="panel-bottom">
            <span>模板只保存格式，不包含账号凭据。</span>
            <Button
              disabled={busy}
              onClick={() =>
                run(
                  () => api("settings", { message_template: template }),
                  "消息模板已保存",
                )
              }
            >
              保存模板
            </Button>
          </div>
        </Panel>
        <Panel title="消息预览" description="预览不会向任何群聊发送内容">
          <div className="message-preview">
            {preview ? (
              <>
                <div className="preview-sender">
                  <span className="brand-symbol small">B</span>
                  <span>Binding 分享助手</span>
                </div>
                <pre>{preview.text}</pre>
              </>
            ) : (
              <Empty
                icon="template"
                title="先预览，再分享"
                description="在下方填写作品和分享链接，检查实际生成的群消息。"
              />
            )}
          </div>
          <Notice>
            链接仅检查格式与网盘类型，预览不代表在线可用性已验证。QQ 群文字消息可在发送队列中准备；海报发送、QQ 频道和小红书群仍待接入。
          </Notice>
          {preview ? (
            <Button
              tone="secondary"
              disabled={busy}
              onClick={() =>
                run(async () => {
                  await navigator.clipboard.writeText(preview.text);
                  return {};
                }, "预览内容已复制")
              }
            >
              复制消息文本
            </Button>
          ) : null}
        </Panel>
      </div>
      <Panel
        title="预览资料"
        description="至少填写一个百度或夸克分享链接；这里的内容不会保存到模板"
      >
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            const result = await run(
              () => api("preview", { ...fields, template }),
              "预览已生成，未发送",
            );
            if (result) setPreview(result);
          }}
        >
          <div className="form-grid">
            <Field label="作品名称">
              <ResourceTitlePicker value={fields.title} disabled={busy} onChange={(value) => { titleRequest.current++; change("title", value); setCatalog(null); setCatalogError(""); }} onSelect={selectTitle} />
            </Field>
            <Field label="更新情况">
              <input
                placeholder="例如：更新至第 6 集 / 已完结"
                value={fields.progress}
                onChange={(e) => change("progress", e.target.value)}
              />
            </Field>
            <Field label="百度网盘分享链接">
              <input
                type="url"
                placeholder="https://pan.baidu.com/s/…"
                readOnly={Boolean(catalog?.verifiedLinks?.baidu) && !advancedLinks}
                value={fields.baidu_url}
                onChange={(e) => change("baidu_url", e.target.value)}
              />
            </Field>
            {linkChoices("baidu", "baidu_url")}
            <Field label="夸克网盘分享链接">
              <input
                type="url"
                placeholder="https://pan.quark.cn/s/…"
                readOnly={Boolean(catalog?.verifiedLinks?.quark) && !advancedLinks}
                value={fields.quark_url}
                onChange={(e) => change("quark_url", e.target.value)}
              />
            </Field>
            {linkChoices("quark", "quark_url")}
          </div>
          {catalog?.verifiedLinks && (catalog.verifiedLinks.baidu || catalog.verifiedLinks.quark) ? <details className="template-advanced-links" open={advancedLinks} onToggle={event => setAdvancedLinks(event.currentTarget.open)}>
            <summary>高级：手动覆盖已验证链接</summary>
            <p className="muted">默认使用{catalog.linkSource || "作品仓库已验证分享"}；确认链接归属后才需要覆盖。</p>
          </details> : null}
          {catalogError ? <p className="error-inline" role="alert">{catalogError}</p> : null}
          {catalog?.warnings?.length ? <div className="muted">{catalog.warnings.map((warning, index) => <p key={index}>{warning}</p>)}</div> : null}
          {catalog ? <p className="muted">预览只使用仓库中已经保存的自有永久分享链接；转存来源链接不会自动带入。{catalog.links.baidu.length > 1 || catalog.links.quark.length > 1 ? "同一网盘存在多个自有链接，请选择一个或手动填写。" : "没有已保存的自有链接时请先到作品仓库获取。"}</p> : null}
          <div className="align-right">
            <Button disabled={busy} type="submit">
              生成预览
              <Icon name="arrow" size={16} />
            </Button>
          </div>
        </form>
      </Panel>
    </>
  );
}

export function Catalog({ data, run, busy }) {
  const [section, setSection] = useModuleSection("catalog", CATALOG_SECTIONS);
  const [error, setError] = useFeedbackError();
  const [work, setWork] = useState({ title: "", year: "", season: "" });
  const [match, setMatch] = useState(null);
  const [matchPrefill, setMatchPrefill] = useState(null);
  const [matchPrefillError, setMatchPrefillError] = useState("");
  const matchRequest = useRef(0);
  const workPayload = () => ({
    title: work.title,
    year: work.year ? Number(work.year) : null,
    season: work.season ? Number(work.season) : null,
  });
  async function selectFormalTitle(title) {
    const request = ++matchRequest.current;
    setMatch(null);
    setMatchPrefill(null);
    setMatchPrefillError("");
    setWork(current => ({ ...current, title, year: "", season: "" }));
    try {
      const result = await api(`resources/prefill?${new URLSearchParams({ title })}`);
      if (request !== matchRequest.current) return;
      if (result.title !== title || !Array.isArray(result.records)) throw new Error("作品资料返回的片名或格式不正确，请重新选择");
      setMatchPrefill(result);
      if (result.records.length === 1) {
        const row = result.records[0];
        setWork(current => ({ ...current, title, year: row.year == null ? "" : String(row.year), season: row.season == null ? "" : String(row.season) }));
      }
    } catch (failure) {
      if (request !== matchRequest.current) return;
      setMatchPrefillError(failure.message);
    }
  }
  return (
    <>
      <ModuleTabs module="catalog" items={CATALOG_SECTIONS} value={section} onChange={setSection} busy={busy} />
      <section className="module-pane" hidden={section !== "accounts"}>
      <RemoteAccounts data={data} run={run} busy={busy} />
      </section>
      <section className="module-pane" hidden={section !== "inventory"}>
      <CatalogInventory data={data} busy={busy} onAccounts={() => setSection("accounts")} onMatching={() => setSection("matching")} />
      </section>
      <section className="module-pane" hidden={section !== "matching"}>
      <Panel
        title="核对正式片名"
        description="相近名称只生成候选，确认后可重复使用，不会重命名网盘内容"
      >
        <form
          className="match-form"
          onSubmit={async (e) => {
            e.preventDefault();
            const result = await run(
              () => api("match", workPayload()),
              "已查询作品对应关系",
            );
            if (result) setMatch(result);
          }}
        >
          <Field label="正式作品名">
            <ResourceTitlePicker value={work.title} disabled={busy} onChange={(value) => { matchRequest.current++; setWork(current => ({ ...current, title: value })); setMatchPrefill(null); setMatchPrefillError(""); }} onSelect={selectFormalTitle} />
          </Field>
          <Field label="年份（选填）">
            <input
              type="number"
              min={1800}
              max={2200}
              value={work.year}
              placeholder="2026"
              onChange={(e) => setWork({ ...work, year: e.target.value })}
            />
          </Field>
          <Field label="季数（选填）">
            <input
              type="number"
              min={1}
              value={work.season}
              placeholder="1"
              onChange={(e) => setWork({ ...work, season: e.target.value })}
            />
          </Field>
          <Button disabled={busy} type="submit">
            查询对应
          </Button>
        </form>
        {matchPrefillError ? <p className="error-inline" role="alert">{matchPrefillError}</p> : null}
        {matchPrefill?.records?.length > 1 ? <p className="muted">这个正式片名有多份登记资料，请手动确认年份和季数后再查询对应关系。</p> : matchPrefill?.records?.length === 1 ? <p className="muted">已按唯一登记资料回填年份和季数；如需匹配其他版本，可以手动修改。</p> : matchPrefill ? <p className="muted">仓库中有这个正式片名，但还没有登记资料，年份和季数需要手动填写。</p> : null}
        {match ? (
          <div className="match-results">
            <div className="match-title">
              <h3>
                {match.work.title}
                {match.work.year ? ` · ${match.work.year}` : ""}
                {match.work.season ? ` · 第 ${match.work.season} 季` : ""}
              </h3>
              <Status value={match.status} />
            </div>
            {match.folders.length ? (
              match.folders.map((f) => (
                <div
                  className="match-row"
                  key={`${f.drive}:${f.account}:${f.folder_id}`}
                >
                  <Icon name="catalog" />
                  <div>
                    <strong>{f.name}</strong>
                    <small>
                      {f.drive === "baidu" ? "百度" : "夸克"} · {f.account} ·{" "}
                      {f.path}
                    </small>
                  </div>
                  {!f.confirmed ? (
                    <Button
                      tone="secondary"
                      disabled={busy}
                      onClick={async () => {
                        const result = await run(
                          () =>
                            api("confirm-match", {
                              ...match.work,
                              ...f,
                              title: match.work.title,
                            }),
                          "片名对应关系已确认",
                        );
                        if (result) setMatch(result);
                      }}
                    >
                      确认是此作品
                    </Button>
                  ) : (
                    <span className="muted">已建立对应</span>
                  )}
                </div>
              ))
            ) : (
              <p className="muted">
                当前仓库索引中没有名称候选，请检查账号关联与扫描完整性。
              </p>
            )}
          </div>
        ) : null}
      </Panel>
      </section>
      <section className="module-pane" hidden={section !== "import"}>
        <Panel title="导入辅助仓库清单" description="优先同步已关联的网盘账号；已有 JSON 清单也可在此导入本机索引">
          <Notice>清单导入只更新 Binding 的仓库索引，不会转存、移动或重命名网盘文件。单份清单最多 2 MiB。</Notice>
          <div className="connection-actions">
            <a
              className="button secondary"
              download="inventory-example.json"
              href={`data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(sample, null, 2))}`}
            >下载清单样例</a>
            <label className={`button primary file-button ${busy ? "disabled" : ""}`}>
              <Icon name="plus" size={17} />导入 JSON 清单
              <input
                aria-label="导入 JSON 清单"
                type="file"
                accept=".json,application/json"
                disabled={busy}
                onChange={async (e) => {
                  const file = e.target.files[0];
                  if (!file) return;
                  const result = await run(async () => {
                    if (file.size > 2 * 1024 * 1024)
                      throw new Error("文件超过 2 MiB，请拆分后导入");
                    let rows;
                    try { rows = JSON.parse(await file.text()); }
                    catch { throw new Error("文件不是有效的 JSON 清单"); }
                    return api("inventory/import", { folders: rows });
                  }, "仓库清单已导入");
                  e.target.value = "";
                  if (result) setSection("inventory");
                }}
              />
            </label>
          </div>
        </Panel>
      </section>
    </>
  );
}

export function History({ data, busy }) {
  const [tab, setTab] = useModuleSection("history", HISTORY_SECTIONS);
  const [filter, setFilter] = useState("all");
  const names = {
    settings: "配置",
    group: "群目标",
    probe: "连接测试",
    inventory: "仓库导入",
    match: "片名确认",
    auth: "账号",
  };
  const rows = data.activity.filter(
    (row) => filter === "all" || row.action === filter,
  );
  return (
    <>
    <ModuleTabs module="history" items={HISTORY_SECTIONS} value={tab} onChange={setTab} busy={busy} />
    <Panel
      title="操作与任务记录"
      description="区分本地操作、实际转存记录与远程已有任务配置；时间按当前电脑时区显示"
    >
      <div className="history-toolbar">
        {tab === "activity" ? (
          <select
            aria-label="筛选记录类型"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          >
            <option value="all">全部操作</option>
            {Object.entries(names).map(([key, name]) => (
              <option key={key} value={key}>
                {name}
              </option>
            ))}
          </select>
        ) : null}
      </div>
      {tab === "remote" ? (
        <RemoteTasks tasks={data.remote?.tasks || []} />
      ) : tab === "activity" ? (
        rows.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>时间</th>
                  <th>类型</th>
                  <th>操作内容</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.id}>
                    <td className="time-cell">
                      {new Date(row.created).toLocaleString("zh-CN", {
                        hour12: false,
                      })}
                    </td>
                    <td>{names[row.action] || row.action}</td>
                    <td>{row.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            icon="history"
            title="暂无操作记录"
            description="保存配置、测试连接或导入清单后，记录会显示在这里。"
          />
        )
      ) : data.transfers.length ? (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>作品</th>
                <th>网盘 / 账号</th>
                <th>保存目录</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              {data.transfers.map((row, i) => (
                <tr key={i}>
                  <td>{row.display_title || row.title}{row.display_title && row.display_title !== row.title ? <small className="muted">记录时片名：{row.title}</small> : null}{row.title_error ? <small className="error-inline" role="alert">{row.title_error}</small> : null}</td>
                  <td>
                    {row.drive === "baidu" ? "百度" : "夸克"} / {row.account}
                  </td>
                  <td>{row.save_path}</td>
                  <td>
                    <Status value={row.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty
          icon="history"
          title="还没有转存任务记录"
          description="转存任务可在转存管理中配置。QQ 群消息及其发送结果请到发送队列查看。"
        />
      )}
      <p className="table-footnote">
        最多展示最近 100 条记录。群消息的等待、成功、失败和待核对状态在发送队列中查看。
      </p>
    </Panel>
    </>
  );
}
