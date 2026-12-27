import { notify, useFeedbackError } from "./feedback";
import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import {
  Button,
  Channel,
  Empty,
  Field,
  Icon,
  Notice,
  PageNotes,
  Panel,
  Status,
  ModuleTabs,
  useModuleSection,
  useHashRoute,
} from "./ui";
import { expectedTargets, currentTargets, newOperationId, queueFilters, queuePath, queueParams, retryFeedback } from "./delivery-model";
import { CatalogInventory } from "./catalog-inventory";
import { DriveDirectory, RemoteAccounts, RemoteTasks } from "./remote";
import { DriveAccountsPage } from "./drive-accounts";
import { ResourceTitlePicker } from "./resource-title-picker";
import { FollowupHistory } from "./followup";
import { MigrationReview } from "./migration-review";

import { EngineAutomationSettings, AUTOMATION_SECTIONS } from "./engine-settings";
import { ResourceSources } from "./resource-sources";

const SETTINGS_BASE_SECTIONS = [["connection", "运行服务"], ["directories", "保存目录"], ["sources", "资源来源"]];
const SETTINGS_ENGINE_SECTIONS = AUTOMATION_SECTIONS.filter(([id]) => !["schedule", "push"].includes(id));
const SETTINGS_SECTIONS = [...SETTINGS_BASE_SECTIONS, ...SETTINGS_ENGINE_SECTIONS];
const EXTERNAL_SETTINGS_SECTIONS = SETTINGS_BASE_SECTIONS;
const DELIVERY_SECTIONS = [["queue", "任务队列"], ["compose", "准备消息"]];
const HISTORY_SECTIONS = [["activity", "操作记录"], ["followup", "历史追更记录"], ["transfers", "本地转存记录"], ["engine", "引擎运行记录"], ["remote", "远程任务配置"], ["migration", "迁移核对"]];
const CATALOG_SECTIONS = [["inventory", "仓库目录"], ["accounts", "同步账号"]];
const ENGINE_RUN_LABELS = {success: "已结束待核对", failed: "执行失败", unknown: "结果待核对", waiting_verification: "等待核验", partial_failed: "部分失败", running: "运行中", aborted: "已中断"};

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
      <section className="module-pane" hidden={section !== "connection"}>
      <form onSubmit={save}>
      {bundled ? (
        <Panel
          title="转存与仓库服务"
          description={data.engine.version ? `引擎版本 ${data.engine.version}` : undefined}
          action={<span className="status good">内置引擎</span>}
        >
          <div className="connection-actions">
            <a className="button primary" href="#catalog/accounts">同步账号<Icon name="arrow" size={16} /></a>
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
        <PageNotes title="连接与账号发现">
          <p>连接后会自动扫描新发现的已启用账号。Docker 中连接 Windows 宿主机时，可使用 host.docker.internal。</p>
        </PageNotes>
      </Panel>
      )}
      {!bundled ? <div className="form-footer">
        <span>配置保存在本机，更新项目后保留。</span>
        <Button type="submit" disabled={busy}>{busy ? "正在处理…" : "保存配置"}</Button>
      </div> : null}
      </form>
      </section>
      <section className="module-pane" hidden={section !== "directories"}>
      <form onSubmit={save}>
      <Panel
        title="转存保存目录"
        description="为已关联的网盘账号选择转存目录"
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
        <a href="#catalog/accounts">管理同步账号 →</a>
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

const GROUP_SECTIONS = [["targets", "群聊目标"], ["connections", "连接状态"]];
const EMPTY_GROUP = { channel: "qq", name: "", identifier: "", subchannel: "", enabled: true };
const XHS_STATUS_LABELS = {
  agent_offline: "执行端离线", not_checked: "等待检测", not_configured: "尚未配置",
  not_logged_in: "未登录", expired: "登录失效", logged_in: "已登录",
  browser_closed: "浏览器未连接", check_error: "检测异常", verification_required: "需要验证", stale: "检测已超时",
};
const XHS_COMMAND_ERRORS = {
  browser_error: "专用浏览器打开失败，请检查部署电脑是否安装 Chrome、桌面是否可用，以及本机浏览器配置。",
  interrupted: "上次操作因执行端切换而中断，请重新操作。",
  expired: "操作已超时，请确认执行端正常后重试。",
};

async function testGroupConnectivity(group, run, setTestState) {
  if (!group) return;
  setTestState({ status: "pending", message: "正在准备测试消息…", jobs: [] });
  const result = await run(() => api("delivery/enqueue", {
    group_ids: [group.id],
    expected_targets: expectedTargets([group]),
    operation_id: newOperationId(),
    message: {
      title: "Binding 连通性测试",
      text: `这是一条 Binding 群聊连通性测试消息。\n目标：${group.name}\n请确认目标群聊中是否收到这条测试消息。`,
    },
  }), "测试消息已加入发送队列，正在等待执行端");
  if (!result?.length) {
    setTestState({ status: "unknown", message: "未收到入队确认。请先检查发送队列和目标群，避免重复测试。", jobs: [] });
    return;
  }
  const jobId = result[0].id;
  let jobs = result;
  const deadline = Date.now() + 30000;
  setTestState({ status: "pending", message: "已入队，正在等待执行端发送…", jobs });
  while (Date.now() < deadline && jobs.some((job) => ["pending", "sending"].includes(job.status))) {
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
    try {
      const current = await api("delivery?id=" + jobId);
      const found = current.items.find(job => job.id === jobId);
      if (!found) throw new Error("未找到原任务，请核对发送队列");
      jobs = [found];
      setTestState((previous) => ({ ...previous, jobs, message: jobs[0]?.status === "sending" ? "执行端正在发送测试消息…" : "已入队，正在等待执行端发送…" }));
    } catch (error) {
      setTestState((previous) => ({ ...previous, message: `已入队，但暂时无法读取发送结果：${error.message}` }));
    }
  }
  const job = jobs[0];
  if (!job || ["pending", "sending"].includes(job.status)) {
    setTestState({ status: "timeout", message: "测试消息仍在队列中，超过 30 秒未收到执行结果。请检查执行端和发送队列。", jobs });
    return;
  }
  const message = job.status === "sent"
    ? "执行端已确认发送成功，请在目标群聊中核对消息。"
    : job.status === "unknown"
      ? "执行端结果待核对，请在目标群聊和发送队列中确认是否收到。"
      : job.last_error || "测试消息发送失败，请检查执行端、登录状态和目标群配置。";
  setTestState({ status: job.status === "sent" ? "sent" : job.status, message, jobs });
}

function GroupTestResult({ state }) {
  if (!state) return null;
  return <div className={`group-test-result ${state.status}`} role={["failed", "cancelled"].includes(state.status) ? "alert" : "status"} aria-live="polite">
    <span className={`status ${state.status === "sent" ? "good" : ["failed", "cancelled"].includes(state.status) ? "bad" : ""}`}>
      {state.status === "sent" ? "已发送" : state.status === "pending" ? "等待结果" : state.status === "timeout" ? "超时待核对" : state.status === "unknown" ? "结果待核对" : state.status === "cancelled" ? "已取消" : "发送失败"}
    </span>
    <p>{state.message}</p>
    <a href={state.jobs?.length ? "#delivery/queue?id=" + state.jobs[0].id : "#delivery/queue"}>查看发送任务 →</a>
    {state.jobs?.[0]?.last_error ? <small>{state.jobs[0].last_error}</small> : null}
  </div>;
}

function GroupConnections({ data, run, busy }) {
  const xhs = data.xiaohongshu || { status: "not_checked" };
  const sender = data.sender_agent || {};
  const [agentToken, setAgentToken] = useState("");
  const xhsReady = Boolean(xhs.ready);
  const xhsTone = xhsReady ? "good" : xhs.status === "expired" ? "bad" : "";
  const qqTone = sender.online ? "good" : "";
  const xhsCommand = xhs.command;
  const xhsWorking = xhsCommand && ["pending", "taken"].includes(xhsCommand.status);
  async function pairAgent() {
    const result = await run(() => api("agent/token", {}), "执行端令牌已生成，请立即复制保存");
    if (result?.token) setAgentToken(result.token);
  }
  async function startAgent() {
    await run(() => api("agent/start", {}), "已请求启动执行端");
  }
  return <>
    <Panel title="执行端">
      <div className="group-agent-column">
        <div className="group-agent-row">
          <div>
            <strong>{sender.online ? "执行端已开启" : "开启执行端"}</strong>
            <p>{sender.online ? (sender.state === "sending" ? "执行端正在处理发送任务。" : "执行端已连接，能够领取发送队列。") : sender.paired ? "已配对，等待执行端连接。Windows 本地项目默认会自动启动执行端。" : "请先生成执行端令牌并完成本机配对。"}</p>
          </div>
          <Button type="button" tone="secondary" disabled={busy || sender.online || !sender.paired} onClick={startAgent}>
            {sender.online ? "已开启" : "开启执行端"}
          </Button>
        </div>
        <div className="group-agent-row group-agent-settings-row">
          <div>
            <strong>执行端设置</strong>
            <p>重新生成令牌会立即使旧令牌失效。</p>
          </div>
          <Button type="button" tone="secondary" disabled={busy} onClick={pairAgent}>
            重新生成执行端令牌
          </Button>
        </div>
        {agentToken ? <div className="agent-token"><code>{agentToken}</code><Button tone="secondary" onClick={() => run(async () => { await navigator.clipboard.writeText(agentToken); return true; }, "执行端令牌已复制")}>复制令牌</Button><small>令牌只显示在这里一次。请只保存在部署电脑本机配置中。</small></div> : null}
      </div>
    </Panel>
    <Panel title="平台连接状态">
    <div className="group-connection-grid">
      <article className="group-connection-card">
        <div className="group-connection-heading">
          <Channel channel="qq" />
          <div>
            <h3>QQ 群</h3>
            <span className={`status ${qqTone}`}>{sender.online ? "执行端在线" : sender.paired ? "执行端离线" : "未配对执行端"}</span>
          </div>
        </div>
        <p>{sender.online ? sender.state === "sending" ? "QQ 执行端正在发送消息。" : "QQ 执行端已连接，能够领取发送队列。" : sender.paired ? "已配对，等待 Windows 执行端连接。请在执行端所在电脑登录 QQ。" : "尚未配对执行端，请先生成配对令牌。"}</p>
        {sender.qq_last_sent_at ? <small>最近确认发送：{new Date(sender.qq_last_sent_at).toLocaleString("zh-CN", { hour12: false })}</small> : null}
      </article>
      <article className="group-connection-card">
        <div className="group-connection-heading">
          <Channel channel="xiaohongshu" />
          <div>
            <h3>小红书</h3>
            <span className={`status ${xhsTone}`}>{xhsReady ? "已登录并校准" : XHS_STATUS_LABELS[xhs.status] || "等待检测"}</span>
          </div>
        </div>
        <p>{xhs.message || "等待执行端检查小红书登录状态。"}</p>
        {!xhs.calibrated && xhs.status === "logged_in" ? <small>请完成群消息校准。</small> : null}
        <div className="inline-actions">
          <Button type="button" disabled={busy || !sender.online || Boolean(xhsWorking)} onClick={() => run(() => api("xiaohongshu/login", {}), "已请求打开小红书专用窗口，请在部署电脑完成登录")}>{["expired", "not_logged_in", "verification_required"].includes(xhs.status) ? "重新登录小红书" : "登录小红书"}</Button>
          <Button type="button" tone="secondary" disabled={busy || !sender.online || Boolean(xhsWorking)} onClick={() => run(() => api("xiaohongshu/check", {}), "已请求检测，结果会自动更新")}>立即检测</Button>
        </div>
        {xhsWorking ? <p className="muted">{xhsCommand.status === "taken" ? "执行端正在处理，请稍候…" : "等待执行端处理…"}</p> : null}
        {xhsCommand?.status === "failed" ? <p className="error-inline" role="alert">{XHS_COMMAND_ERRORS[xhsCommand.error] || "操作失败，请检查执行端后重试。"}</p> : null}
        {!sender.online ? <p className="muted">请先启动已配对的 Windows 执行端，再登录或检测小红书。</p> : null}
      </article>
    </div>
  </Panel>
  </>;
}

export function Groups({ data, run, busy }) {
  const [section, setSection] = useModuleSection("groups", GROUP_SECTIONS);
  const [form, setForm] = useState({ ...EMPTY_GROUP });
  const [editing, setEditing] = useState(false);
  const addButton = useRef(null);
  const [remove, setRemove] = useState(null);
  const [testState, setTestState] = useState(null);
  const formRef = useRef(null);
  function openEditor(group) {
    setForm({ ...group });
    setRemove(null);
    setTestState(null);
    setEditing(true);
    requestAnimationFrame(() => formRef.current?.querySelector("select")?.focus());
  }
  function closeEditor() {
    setEditing(false);
    setForm({ ...EMPTY_GROUP });
    setTestState(null);
    requestAnimationFrame(() => addButton.current?.focus());
  }
  const change = (key, value) => setForm({
    ...form,
    [key]: value,
    ...(key === "channel" ? {
      subchannel: "",
      ...(value === "xiaohongshu" ? { identifier: "" } : {}),
    } : {}),
  });
  function changeForm(key, value) {
    setTestState(null);
    change(key, value);
  }
  async function save(event) {
    event.preventDefault();
    const result = await run(() => api("groups", form), "群目标已保存");
    if (result) closeEditor();
  }
  async function testFormGroup() {
    if (!formRef.current?.reportValidity()) return;
    if (!form.enabled) {
      setTestState({ status: "failed", message: "请先启用这个群目标，再进行连通性测试。", jobs: [] });
      return;
    }
    if (form.channel === "qq_channel") {
      setTestState({ status: "failed", message: "QQ 频道发送链路尚未接入，不能进行连通性测试或入队。", jobs: [] });
      return;
    }
    if (!data.sender_agent?.online) {
      setTestState({ status: "failed", message: "执行端当前离线，请先在连接状态中开启执行端。", jobs: [] });
      return;
    }
    if (form.channel === "xiaohongshu" && !data.xiaohongshu?.ready) {
      setTestState({ status: "failed", message: "小红书尚未完成登录和群消息校准，请先在连接状态中完成校准。", jobs: [] });
      return;
    }
    const latest = data.groups.find(group => group.id === form.id && group.name === form.name
      && group.channel === form.channel && (group.channel !== "qq" || group.identifier === form.identifier))?.last_delivery;
    if (latest && ["pending", "sending", "unknown"].includes(latest.status)) {
      setTestState({status: "unknown", message: "当前目标还有未确认的任务，请先核对队列，避免重复测试。", jobs: [latest]});
      return;
    }
    const saved = await run(() => api("groups", form), "群目标已保存，正在测试连通性");
    if (!saved) return;
    setForm(saved);
    await testGroupConnectivity(saved, run, setTestState);
  }
  return (
    <>
      <ModuleTabs module="groups" items={GROUP_SECTIONS} value={section} onChange={setSection} busy={busy} />
      <section className="module-pane" hidden={section !== "connections"}>
        <GroupConnections data={data} run={run} busy={busy} />
      </section>
      <section className="module-pane" hidden={section !== "targets"}>
      <div className={editing ? "groups-grid" : undefined}>
        <Panel
          title="分享群聊"
          description={`共 ${data.groups.length} 个群，${data.groups.filter((g) => g.enabled).length} 个已启用`}
          action={!editing ? <button className="button primary" type="button" ref={addButton} onClick={() => openEditor(EMPTY_GROUP)}><Icon name="plus" size={16} />添加群目标</button> : null}
        >
          <div className="group-list">
            {data.groups.length ? (
              data.groups.map((group) => (
                <article className="group-row" key={group.id}>
                  <Channel channel={group.channel} />
                  <div className="group-details">
                    <h3>{group.name}</h3>
                    {group.last_delivery ? <a className="group-outcome" href={"#delivery/queue?id=" + group.last_delivery.id}>
                      最近任务 · {DELIVERY_STATUS[group.last_delivery.status] || "待核对"} · {new Date(group.last_delivery.updated_at).toLocaleString("zh-CN", {hour12: false})} →
                    </a> : <small className="muted">{group.channel === "qq_channel" ? "暂不支持发送" : "当前目标暂无发送记录"}</small>}
                    <p>
                      {group.channel === "qq" ? "QQ 群 · " : group.channel === "qq_channel" ? "QQ 频道 · " : "小红书群"}
                      {group.channel === "xiaohongshu" ? null : group.identifier}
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
                            if (result && form.id === group.id) closeEditor();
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
                          disabled={busy || testState?.status === "pending"}
                          onClick={() => openEditor(group)}
                        >
                          编辑
                        </button>
                        <button
                          className="danger-text"
                          disabled={busy || testState?.status === "pending"}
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
                    disabled={busy || testState?.status === "pending"}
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
                description="添加群目标后，可以在这里启用或编辑。"
              />
            )}
          </div>
        </Panel>
        {editing ? <Panel title={form.id ? "编辑群目标" : "添加群目标"}>
          <form ref={formRef} onSubmit={save} className="stack-form">
            <fieldset className="group-test-fields" disabled={busy || testState?.status === "pending"}>
            <Field label="分享渠道">
              <select
                value={form.channel}
                onChange={(e) => changeForm("channel", e.target.value)}
              >
                <option value="qq">QQ 群</option>
                <option value="qq_channel">QQ 频道</option>
                <option value="xiaohongshu">小红书群</option>
              </select>
            </Field>
            {form.channel === "qq_channel" ? (
              <Notice>QQ 频道和子频道目前仅保存目标配置，发送链路尚未接入。该目标不会出现在自动更新通知或手工发送的可用目标中。</Notice>
            ) : null}
            <Field label={form.channel === "qq_channel" ? "频道名称" : "群名称"} hint={form.channel === "xiaohongshu" ? "填写小红书中显示的完整群名。" : undefined}>
              <input
                required
                maxLength={200}
                placeholder="例如：追剧分享一群"
                value={form.name}
                onChange={(e) => changeForm("name", e.target.value)}
              />
            </Field>
            {form.channel !== "xiaohongshu" ? (
              <Field
                label={form.channel === "qq_channel" ? "频道标识" : "群标识"}
                hint={form.channel === "qq" ? "填写实际 QQ 群号。" : "填写 QQ 频道 ID。"}
              >
                <input
                  required
                  maxLength={200}
                  placeholder={form.channel === "qq" ? "输入 QQ 群号" : "输入频道 ID"}
                  value={form.identifier}
                  onChange={(e) => changeForm("identifier", e.target.value)}
                />
              </Field>
            ) : null}
            {form.channel === "qq_channel" ? (
              <Field label="子频道 ID" hint="发送时会进入这个子频道">
                <input required maxLength={200} placeholder="输入子频道 ID" value={form.subchannel || ""} onChange={(e) => changeForm("subchannel", e.target.value)} />
              </Field>
            ) : null}
            <label className="checkbox">
              <input
                type="checkbox"
                checked={form.enabled}
                onChange={(e) => changeForm("enabled", e.target.checked)}
              />
              启用这个群目标
            </label>
            <div className="inline-actions">
              <Button disabled={busy} type="submit">
                {form.id ? "保存修改" : "添加群目标"}
              </Button>
              <Button
                tone="secondary"
                disabled={busy || ["pending", "unknown", "timeout"].includes(testState?.status)}
                type="button"
                onClick={testFormGroup}
              >
                {testState?.status === "pending" ? "正在测试…" : "测试连通性"}
              </Button>
              <Button tone="text" type="button" disabled={busy || testState?.status === "pending"} onClick={closeEditor}>取消</Button>
            </div>
            <p className="muted">测试前会先保存当前群目标，然后发送一条明确标注的测试消息。QQ 频道目标暂不支持测试。</p>
            </fieldset>
            <GroupTestResult state={testState} />
          </form>
        </Panel> : null}
      </div>
      </section>
    </>
  );
}

const DELIVERY_STATUS = {
  pending: "等待执行端",
  sending: "发送中",
  sent: "已发送",
  failed: "发送失败",
  unknown: "结果待核对",
  cancelled: "已取消",
};

export function DeliveryQueuePage({ data, run, busy }) {
  const [section, setSection] = useModuleSection("delivery", DELIVERY_SECTIONS);
  const xhsReady = Boolean(data.xiaohongshu?.ready);
  const enabledGroups = data.groups.filter((group) => group.enabled && (group.channel === "qq" || (group.channel === "xiaohongshu" && xhsReady)));
  const unavailableGroups = data.groups.filter((group) => group.enabled && !enabledGroups.includes(group));
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [choices, setChoices] = useState([]);
  const selectedGroups = currentTargets(choices, enabledGroups);
  const selected = selectedGroups.map(group => group.id);
  const route = useHashRoute();
  const {status: statusFilter, id: jobId} = queueFilters(route.params);
  const [queue, setQueue] = useState({ items: [], total: 0, page: 1, page_size: 50, counts: {} });
  const [query, setQuery] = useState("");
  const [channelFilter, setChannelFilter] = useState("all");
  const [page, setPage] = useState(1);
  const [queueRefreshing, setQueueRefreshing] = useState(false);
  const [loadError, setLoadError] = useFeedbackError();
  const [operationId, setOperationId] = useState(() => newOperationId());
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [review, setReview] = useState(null);
  const requestPath = queueParams({page, statusFilter, channelFilter, query, jobId});

  useEffect(() => {
    if (selectedGroups.length !== choices.length) {
      setChoices(selectedGroups);
      notify("可用群目标已变化，已移除失效选择，请核对接收群。", "error");
    }
  }, [selectedGroups, choices]);
  useEffect(() => {
    let active = true, pending = false;
    const controller = new AbortController();
    async function refresh(manual) {
      if (pending) return;
      pending = true;
      if (manual) setQueueRefreshing(true);
      try {
        const value = await api(requestPath, undefined, {signal: controller.signal});
        if (!active) return;
        const last = Math.max(1, Math.ceil(value.total / value.page_size));
        if (page > last) { setPage(last); return; }
        setQueue({...value, requestPath});
        setLoadError("");
      } catch (error) {
        if (active) setLoadError(error.message);
      } finally {
        pending = false;
        if (active) setQueueRefreshing(false);
      }
    }
    refresh(true);
    const timer = window.setInterval(() => {
      if (!document.hidden) refresh(false);
    }, 5000);
    return () => { active = false; controller.abort(); window.clearInterval(timer); };
  }, [requestPath, page, refreshVersion, setLoadError]);

  const samePage = queue.requestPath === requestPath;
  const jobs = samePage ? queue.items : [];
  const totalJobs = samePage ? queue.total : 0;
  const counts = samePage ? queue.counts : {};
  const allCount = Object.values(counts).reduce((total, count) => total + count, 0);

  function refreshQueue(targetPage = page) {
    setPage(targetPage);
    setRefreshVersion(value => value + 1);
  }
  function filterStatus(status) {
    setPage(1);
    setReview(null);
    window.location.hash = queuePath(status);
  }

  async function enqueue(event) {
    event.preventDefault();
    if (!selected.length || busy || !title.trim() || !text.trim()) return;
    const result = await run(
      () => api("delivery/enqueue", {
        group_ids: selected,
        expected_targets: expectedTargets(selectedGroups),
        operation_id: operationId,
        message: { title, text },
      }),
      "",
    );
    if (!result?.length) {
      notify("未确认入队。请先核对队列和目标群，避免重复发送。", "error");
      return;
    }
    setTitle(""); setText(""); setChoices([]); setOperationId(newOperationId());
    clearFilters();
    refreshQueue(1);
    notify("已取得 " + result.length + " 条任务，请以队列中的发送状态为准");
  }

  async function retryJob({id, attempts}) {
    const result = await run(() => api("delivery/retry", { id, expected_attempts: attempts }), "");
    if (result) notify(retryFeedback(result));
    refreshQueue();
  }
  async function reconcileJob({id, attempts}, status) {
    await run(
      () => api("delivery/reconcile", { id, status, expected_attempts: attempts }),
      status === "sent" ? "已记录为发送成功，不会重复发送" : "已记录为未发送，可按需手动重试",
    );
    setReview(null);
    refreshQueue();
  }
  const visibleJobs = jobs;
  const pendingCount = Number(counts.pending || 0);
  const filtered = jobId || query || statusFilter !== "all" || channelFilter !== "all";
  function clearFilters() { setQuery(""); setChannelFilter("all"); filterStatus("all"); }

  return (
    <>
      <ModuleTabs module="delivery" items={DELIVERY_SECTIONS} value={section} onChange={setSection} busy={busy} />
      <section className="module-pane" hidden={section !== "compose"}>
      <Panel title="准备群消息" description="一条消息会按目标拆分成独立任务，分别记录发送结果。">
        {!data.sender_agent?.online ? <Notice>执行端离线，消息入队后会等待上线。<a href="#groups/connections">开启执行端</a></Notice> : null}
        <form className="stack-form" onSubmit={enqueue}>
          <Field label="作品或消息标题">
            <input required maxLength={500} value={title} onChange={(event) => setTitle(event.target.value)} />
          </Field>
          <Field label="消息正文">
            <textarea required rows={6} maxLength={10000} value={text} onChange={(event) => setText(event.target.value)} />
          </Field>
          <fieldset className="delivery-targets" disabled={busy}>
            <legend>发送到已启用的目标</legend>
            {enabledGroups.length ? <div className="queue-selection-actions"><span>已选择 {selected.length} / {enabledGroups.length} 个可发送目标</span><Button type="button" tone="text" onClick={() => setChoices(enabledGroups)}>全选</Button><Button type="button" tone="text" onClick={() => setChoices([])}>取消全选</Button></div> : null}
            {enabledGroups.length ? enabledGroups.map((group) => (
              <label className="checkbox" key={group.id}>
                <input type="checkbox" checked={selected.includes(group.id)} onChange={(event) => setChoices(event.target.checked ? [...selectedGroups, group] : selectedGroups.filter(row => row.id !== group.id))} />
                <span>{group.name} · {group.channel === "qq" ? "QQ 群 · " + group.identifier : "小红书群"}</span>
              </label>
            )) : <p className="muted">请先在群聊管理添加并启用目标。</p>}
            {unavailableGroups.length ? <p className="muted">暂不可入队：{unavailableGroups.map(group => `${group.name}（${group.channel === "qq_channel" ? "QQ 频道尚未接入" : "小红书未登录或未校准"}）`).join("、")}</p> : null}
          </fieldset>
          <div className="form-footer">
            <span>请逐一核对接收群。入队后，在线执行端会自动发送。</span>
            <Button type="submit" disabled={busy || !selected.length || !title.trim() || !text.trim()}>加入发送队列</Button>
          </div>
        </form>
      </Panel>
      </section>
      <section className="module-pane" hidden={section !== "queue"}>
      <Panel title="发送队列" description={`显示当前页 ${visibleJobs.length} 条 / 匹配 ${totalJobs} 条目标任务，状态每 5 秒刷新`} action={<div className="inline-actions"><Button tone="secondary" disabled={busy || queueRefreshing} onClick={() => refreshQueue(page)}>{queueRefreshing ? "正在刷新…" : "刷新队列"}</Button><Button disabled={busy} onClick={() => setSection("compose")}>准备消息<Icon name="plus" size={16} /></Button></div>}>
        <div className={`queue-health ${data.sender_agent?.online ? "" : "offline"}`}><span className={`status ${data.sender_agent?.online ? "good" : ""}`}>{data.sender_agent?.online ? "执行端在线" : "执行端离线"}</span><p>{data.sender_agent?.online ? "执行端已连接，按队列领取任务；以每条消息的实际结果为准。" : pendingCount ? `${pendingCount} 条任务正在等待执行端连接。` : "可在连接状态中查看配对和执行端状态。"}</p><a href="#groups/connections">执行端设置 →</a></div>
        {loadError ? <div className="queue-load-error" role="alert">队列刷新失败：{loadError}。{samePage ? "保留上次结果，请刷新后再操作。" : ""}<Button tone="text" onClick={() => refreshQueue(page)} disabled={queueRefreshing}>重试</Button></div> : null}
        {jobId ? <Notice>正在查看任务 #{jobId} <Button tone="text" onClick={clearFilters}>查看全部任务</Button></Notice> : null}
        <div className="queue-counts" aria-label="按发送状态筛选">{[["all", "全部"], ...Object.entries(DELIVERY_STATUS)].map(([value, label]) => <button type="button" key={value} aria-pressed={statusFilter === value} className={`${statusFilter === value ? "active" : ""} ${value === "failed" ? "bad" : ""}`} onClick={() => { filterStatus(value); }}>{label} {value === "all" ? allCount : counts[value] || 0}</button>)}</div>
        <div className="queue-filters"><Field label="搜索作品、群名或失败原因"><input type="search" maxLength={200} value={query} onChange={event => { setPage(1); setQuery(event.target.value); }} placeholder="输入片名、群名或错误关键词" /></Field><Field label="目标平台"><select value={channelFilter} onChange={event => { setPage(1); setChannelFilter(event.target.value); }}><option value="all">全部平台</option><option value="qq">QQ 群</option><option value="qq_channel">QQ 频道</option><option value="xiaohongshu">小红书群</option></select></Field>{filtered ? <Button tone="secondary" onClick={clearFilters}>清空筛选</Button> : null}</div>
        {!samePage ? <p role="status">{loadError ? "当前筛选结果暂时无法读取" : "正在读取发送任务…"}</p> : visibleJobs.length ? <div className="delivery-list">{visibleJobs.map((job) => (
          <article className="delivery-row" key={job.id}>
            <div><strong>{job.current_title || job.title}</strong>{job.current_title && job.title && job.current_title !== job.title ? <small className="muted">当前正式片名：{job.current_title} · 发送时片名：{job.title}</small> : null}{job.title_error ? <small className="error-inline" role="alert">正式片名暂时无法核对：{job.title_error}</small> : null}<p>#{job.id} · {job.target_name} · {job.target_channel === "qq" ? "QQ 群 " + job.target_identifier : job.target_channel === "qq_channel" ? `QQ 频道 / ${job.target_subchannel}` : "小红书群"}</p></div>
            <span className={`status ${job.status === "sent" ? "good" : job.status === "failed" ? "bad" : ""}`}>{DELIVERY_STATUS[job.status] || job.status}</span>
            {job.last_error ? <small className={job.status === "failed" ? "delivery-failure" : undefined}>{job.last_error}</small> : null}
            {job.waiting_reason ? <small className="muted">{job.waiting_reason}</small> : null}
            {job.status === "failed" ? <div className="delivery-row-actions"><Button type="button" tone="secondary" disabled={busy || Boolean(loadError)} onClick={() => retryJob(job)}>仅重试此条</Button></div> : null}
            {job.status === "unknown" ? <div className="delivery-review">
              <p>请核对目标群、消息正文和发送时间。无法确认时保留待核对状态。</p>
              {review?.id === job.id && review.attempts === job.attempts ? <>
                <pre>{job.text}</pre>
                <label className="checkbox"><input type="checkbox" checked={review.checked} onChange={event => setReview({...review, checked: event.target.checked})} />我已在目标群核对这条消息</label>
                <div className="delivery-row-actions">
                  <Button tone="secondary" disabled={busy || !!loadError || !review.checked} onClick={() => reconcileJob(job, "sent")}>确认已发送</Button>
                  <Button tone="text" disabled={busy || !!loadError || !review.checked} onClick={() => reconcileJob(job, "failed")}>确认未发送，不自动重试</Button>
                  <Button tone="text" disabled={busy} onClick={() => setReview(null)}>暂不处理</Button>
                </div>
              </> : <Button tone="secondary" disabled={busy || !!loadError} onClick={() => setReview({id: job.id, attempts: job.attempts, checked: false})}>核对这条消息</Button>}
            </div> : null}
            <time>已尝试 {job.attempts || 0} 次 · 状态更新于 {new Date(job.updated_at).toLocaleString("zh-CN", { hour12: false })}</time>
          </article>
        ))}</div> : <Empty icon="groups" title={totalJobs || filtered ? "没有匹配的发送任务" : "队列为空"} description={totalJobs || filtered ? "试试其他关键词，或清空筛选查看全部任务。" : "准备一条消息并选择目标后，任务会显示在这里。"} action={totalJobs || filtered ? <Button tone="secondary" onClick={clearFilters}>清空筛选</Button> : <Button tone="secondary" disabled={busy} onClick={() => setSection("compose")}>准备消息</Button>} />}
        {totalJobs ? <div className="queue-pagination"><span>第 {page} 页，共 {Math.max(1, Math.ceil(totalJobs / (queue.page_size || 50)))} 页</span><div className="inline-actions"><Button type="button" tone="secondary" disabled={page <= 1 || queueRefreshing} onClick={() => refreshQueue(page - 1)}>上一页</Button><Button type="button" tone="secondary" disabled={page >= Math.ceil(totalJobs / (queue.page_size || 50)) || queueRefreshing} onClick={() => refreshQueue(page + 1)}>下一页</Button></div></div> : null}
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
          {preview ? <p className="muted">预览仅检查链接格式，分享可用性需单独核实。</p> : null}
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
  const route = useHashRoute();
  const [section, setSection] = useModuleSection("catalog", CATALOG_SECTIONS);
  const focusDrive = route.module === "catalog" && route.section === "inventory" ? route.params.get("drive") || "" : "";
  const focusAccount = route.module === "catalog" && route.section === "inventory" ? route.params.get("account") || "" : "";
  const focusPath = route.module === "catalog" && route.section === "inventory" ? route.params.get("path") || "" : "";
  return (
    <>
      <ModuleTabs module="catalog" items={CATALOG_SECTIONS} value={section} onChange={setSection} busy={busy} />
      <section className="module-pane" hidden={section !== "accounts"}>
      {data.engine?.bundled ? <DriveAccountsPage data={data} run={run} busy={busy} /> : <RemoteAccounts data={data} run={run} busy={busy} />}
      </section>
      <section className="module-pane" hidden={section !== "inventory"}>
        <CatalogInventory
          data={data}
          busy={busy}
          onAccounts={() => setSection("accounts")}
          focusDrive={focusDrive}
          focusAccount={focusAccount}
          focusPath={focusPath}
        />
      </section>
    </>
  );
}

export function History({ data, run, busy }) {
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
      {tab === "followup" ? <FollowupHistory /> : tab === "engine" ? (
        Array.isArray(data.engine_runs) && data.engine_runs.length ? <div className="table-scroll"><table><thead><tr><th>时间</th><th>任务数</th><th>状态</th><th>阶段</th><th>说明</th></tr></thead><tbody>{data.engine_runs.map(row => <tr key={row.id}><td className="time-cell">{new Date(row.ended_at || row.started_at || row.created_at).toLocaleString("zh-CN", {hour12:false})}</td><td>{row.task_count ?? "—"}</td><td><Status value={row.status} description={ENGINE_RUN_LABELS[row.status] || row.status} /></td><td>{row.phase || row.stage || "—"}</td><td>{row.error_message || row.next_action || (row.status === "success" ? "引擎已结束，请核对网盘实际新增内容" : "请核对运行状态")}</td></tr>)}</tbody></table></div> : <Empty icon="history" title="还没有引擎运行记录" description="手动、旧引擎和定时任务执行后，记录会显示在这里。" />
      ) : tab === "migration" ? (
        <MigrationReview run={run} busy={busy} />
      ) : tab === "remote" ? (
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
