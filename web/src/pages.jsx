import React, { useEffect, useState } from "react";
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
} from "./ui";
import sample from "../../examples/inventory.json";
import { DriveDirectory, RemoteAccounts, RemoteTasks } from "./remote";

function ResourceSources({ data, run, busy }) {
  const [sources, setSources] = useState(data.settings.resource_sources || []);
  useEffect(() => setSources(data.settings.resource_sources || []), [data.settings.resource_sources]);
  const change = (index, key, value) => setSources(rows => rows.map((row, i) => i === index ? {...row, [key]: value} : row));
  return <Panel title="资源来源方向" description="设置寻找资源的网站；资源收集页面会显示启用的来源，可随时修改" action={<Button type="button" tone="secondary" onClick={() => setSources(rows => [...rows, {id: `source-${Date.now()}`, name: "", url: "", enabled: true}])} disabled={busy || sources.length >= 20}>添加来源</Button>}>
    <div className="source-config-list">{sources.map((row, index) => <div className="source-config-row" key={row.id}><Field label="来源名称"><input value={row.name} maxLength={100} onChange={e => change(index, "name", e.target.value)} /></Field><Field label="网站地址"><input type="url" value={row.url} onChange={e => change(index, "url", e.target.value)} placeholder="https://…" /></Field><label className="checkbox"><input type="checkbox" checked={row.enabled} onChange={e => change(index, "enabled", e.target.checked)} />启用</label><Button type="button" tone="text" disabled={busy || sources.length <= 1} onClick={() => setSources(rows => rows.filter((_, i) => i !== index))}>删除</Button></div>)}</div>
    <div className="panel-bottom"><span>启用的来源可在资源收集页搜索、读取或粘贴解析。网站验证受阻时会提示原因。</span><Button type="button" disabled={busy} onClick={() => run(() => api("resource-sources", {sources}), "资源来源已保存")}>保存资源来源</Button></div>
  </Panel>;
}

export function Settings({ data, run, busy }) {
  const bundled = Boolean(data.engine?.bundled);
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
    <form onSubmit={save}>
      <ResourceSources data={data} run={run} busy={busy} />
      {bundled ? (
        <Panel
          title="内置转存引擎"
          description={`cloud-auto-save ${data.engine.version || ""} · 已自动连接`}
          action={<span className="status good">内置引擎</span>}
        >
          <p className="muted">在转存管理中配置网盘账号、转存任务与定时追更，保存后会自动更新账号与仓库。</p>
          <div className="connection-actions">
            <a className="button primary" href="#transfer">管理网盘账号和转存任务<Icon name="arrow" size={16} /></a>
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
      <RemoteAccounts data={data} run={run} busy={busy} />
      <Panel
        title="网盘账号与保存目录"
        description="选择已关联账号和真实目录，网盘登录凭据继续由转存服务管理"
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
  const enabledGroups = data.groups.filter((group) => group.enabled);
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [selected, setSelected] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [loadError, setLoadError] = useState("");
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
    if (result) { setTitle(""); setText(""); setOperationId(crypto.randomUUID()); setJobs(await api("delivery")); }
  }

  async function pairAgent() {
    const result = await run(() => api("agent/token", {}), "执行端令牌已生成，请立即复制保存");
    if (result?.token) setAgentToken(result.token);
  }

  return (
    <div className="delivery-layout">
      <Panel title="Windows 本机执行端" description={data.sender_agent?.paired ? "已生成配对凭据。QQ 群文字发送已接入，需要在登录 QQ 的 Windows 桌面启动执行端；配对状态不代表执行端正在运行。重新生成令牌会立即使旧令牌失效。" : "QQ 群文字发送已接入。先生成令牌并保存到部署电脑的执行端配置，再启动执行端领取队列任务。"}>
        <p><span className={`status ${data.sender_agent?.online ? "good" : ""}`}>{data.sender_agent?.online ? {idle: "执行端在线 · 等待任务", sending: "执行端在线 · 正在发送", error: "执行端在线 · 遇到错误"}[data.sender_agent.state] || "执行端在线" : "执行端离线"}</span>{data.sender_agent?.last_seen_at ? <small> 最近心跳：{new Date(data.sender_agent.last_seen_at).toLocaleString("zh-CN", {hour12: false})}</small> : null}</p>
        <div className="inline-actions">
          <Button tone="secondary" disabled={busy} onClick={pairAgent}>{data.sender_agent?.paired ? "重新生成执行端令牌" : "生成执行端令牌"}</Button>
        </div>
        {agentToken ? <div className="agent-token"><code>{agentToken}</code><Button tone="secondary" onClick={() => navigator.clipboard.writeText(agentToken)}>复制令牌</Button><small>令牌只显示在这里一次。请只保存在部署电脑本机配置中。</small></div> : null}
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
      <Panel title="准备群消息" description="一条消息会按目标拆分成独立任务，分别记录发送结果。">
        <form className="stack-form" onSubmit={enqueue}>
          <Field label="作品或消息标题">
            <input required maxLength={500} value={title} onChange={(event) => setTitle(event.target.value)} />
          </Field>
          <Field label="消息正文">
            <textarea required rows={6} maxLength={10000} value={text} onChange={(event) => setText(event.target.value)} />
          </Field>
          <fieldset className="delivery-targets">
            <legend>发送到已启用的目标</legend>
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
      <Panel title="发送队列" description={loadError || `${jobs.length} 条目标任务，状态每 5 秒刷新`}>
        <Notice>“已发送”表示执行端确认了消息回显；“结果待核对”表示发送可能已发生，请先查看目标群，避免重复发送。</Notice>
        {jobs.length ? <div className="delivery-list">{jobs.map((job) => (
          <article className="delivery-row" key={job.id}>
            <div><strong>{job.title}</strong><p>{job.target_name} · {job.target_channel === "qq" ? "QQ 群" : job.target_channel === "qq_channel" ? `QQ 频道 / ${job.target_subchannel}` : "小红书群"}</p></div>
            <span className={`status ${job.status === "sent" ? "good" : job.status === "failed" ? "bad" : ""}`}>{DELIVERY_STATUS[job.status] || job.status}</span>
            {job.last_error ? <small>{job.last_error}</small> : null}
            <time>{new Date(job.updated_at).toLocaleString("zh-CN", { hour12: false })}</time>
          </article>
        ))}</div> : <Empty icon="groups" title="队列为空" description="准备一条消息并选择目标后，任务会显示在这里。" />}
      </Panel>
    </div>
  );
}

export function Templates({ data, run, busy }) {
  const [template, setTemplate] = useState(data.settings.message_template);
  const [preview, setPreview] = useState(null);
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
              <input
                required
                placeholder="输入正式片名"
                value={fields.title}
                onChange={(e) => change("title", e.target.value)}
              />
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
                value={fields.baidu_url}
                onChange={(e) => change("baidu_url", e.target.value)}
              />
            </Field>
            <Field label="夸克网盘分享链接">
              <input
                type="url"
                placeholder="https://pan.quark.cn/s/…"
                value={fields.quark_url}
                onChange={(e) => change("quark_url", e.target.value)}
              />
            </Field>
          </div>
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
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [inventory, setInventory] = useState(null);
  const [error, setError] = useState("");
  const [work, setWork] = useState({ title: "", year: "", season: "" });
  const [match, setMatch] = useState(null);
  useEffect(() => {
    let active = true;
    setError("");
    api(`inventory?search=${encodeURIComponent(search)}&page=${page}`)
      .then((value) => {
        if (active) setInventory(value);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [data, search, page]);
  const workPayload = () => ({
    title: work.title,
    year: work.year ? Number(work.year) : null,
    season: work.season ? Number(work.season) : null,
  });
  return (
    <>
      <RemoteAccounts data={data} run={run} busy={busy} />
      <Panel
        title="仓库文件夹索引"
        description="自动同步关联账号，保留网盘原名；JSON 导入作为辅助入口"
        action={
          <div className="inline-actions">
            <a
              className="button secondary"
              download="inventory-example.json"
              href={`data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(sample, null, 2))}`}
            >
              下载清单样例
            </a>
            <label
              className={`button secondary file-button ${busy ? "disabled" : ""}`}
            >
              <Icon name="plus" size={17} />
              导入 JSON 清单
              <input
                aria-label="导入 JSON 清单"
                type="file"
                accept=".json,application/json"
                disabled={busy}
                onChange={async (e) => {
                  const file = e.target.files[0];
                  if (!file) return;
                  await run(async () => {
                    if (file.size > 2 * 1024 * 1024)
                      throw new Error("文件超过 2 MiB，请拆分后导入");
                    let rows;
                    try {
                      rows = JSON.parse(await file.text());
                    } catch {
                      throw new Error("文件不是有效的 JSON 清单");
                    }
                    return api("inventory/import", { folders: rows });
                  }, "仓库清单已导入");
                  e.target.value = "";
                }}
              />
            </label>
          </div>
        }
      >
        <form
          className="searchbar"
          onSubmit={(e) => {
            e.preventDefault();
            setSearch(query);
            setPage(1);
          }}
        >
          <input
            aria-label="搜索文件夹"
            placeholder="搜索原文件夹名称或路径"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <Button tone="secondary" type="submit">
            搜索
          </Button>
        </form>
        {error ? (
          <div className="error-inline" role="alert">
            {error}
          </div>
        ) : null}
        {!inventory ? (
          <p className="muted">正在读取仓库索引…</p>
        ) : inventory.folders.length ? (
          <>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>原文件夹名称</th>
                    <th>网盘</th>
                    <th>账号</th>
                    <th>路径</th>
                  </tr>
                </thead>
                <tbody>
                  {inventory.folders.map((f) => (
                    <tr key={`${f.drive}:${f.account}:${f.folder_id}`}>
                      <td>
                        <span className="folder-name">
                          <Icon name="catalog" size={18} />
                          {f.name}
                        </span>
                      </td>
                      <td>{f.drive === "baidu" ? "百度" : "夸克"}</td>
                      <td>{f.account}</td>
                      <td className="path-cell">{f.path}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : (
          <Empty
            title={search ? "未找到匹配的文件夹" : "仓库索引还是空的"}
            description={
              search
                ? "换一个名称或路径关键词试试。"
                : "连接转存服务并同步关联账号，或使用 JSON 导入辅助清单。"
            }
          />
        )}
        <div className="pagination">
          <span>共 {inventory?.total ?? 0} 条 · 每页 50 条</span>
          <div>
            <Button
              tone="secondary"
              disabled={page <= 1}
              onClick={() => setPage((p) => p - 1)}
            >
              上一页
            </Button>
            <span>第 {page} 页</span>
            <Button
              tone="secondary"
              disabled={!inventory || page * 50 >= inventory.total}
              onClick={() => setPage((p) => p + 1)}
            >
              下一页
            </Button>
          </div>
        </div>
        <Notice>
          当前索引包含关联账号同步目录和手动导入清单。扫描进行中或不完整时，查询不到候选不代表网盘里没有该作品。
        </Notice>
      </Panel>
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
            <input
              required
              value={work.title}
              placeholder="例如：示例剧"
              onChange={(e) => setWork({ ...work, title: e.target.value })}
            />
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
    </>
  );
}

export function History({ data, busy }) {
  const [tab, setTab] = useState("activity");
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
    <Panel
      title="操作与任务记录"
      description="区分本地操作、实际转存记录与远程已有任务配置；时间按当前电脑时区显示"
    >
      <div className="history-toolbar">
        <div className="tabs">
          <button
            className={tab === "activity" ? "selected" : ""}
            onClick={() => setTab("activity")}
          >
            操作记录<span>{data.activity.length}</span>
          </button>
          <button
            className={tab === "transfers" ? "selected" : ""}
            onClick={() => setTab("transfers")}
          >
            本地转存记录<span>{data.transfers.length}</span>
          </button>
          <button
            disabled={busy}
            className={tab === "remote" ? "selected" : ""}
            onClick={() => setTab("remote")}
          >
            远程任务配置<span>{data.remote?.tasks?.length || 0}</span>
          </button>
        </div>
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
                  <td>{row.title}</td>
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
  );
}
