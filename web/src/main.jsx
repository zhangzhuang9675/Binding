import { FeedbackViewport, notify, useFeedbackError } from "./feedback";
import React, { useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, setCsrf } from "./api";
import { Button, Empty, Field, Icon, Notice, Panel } from "./ui";
import { Settings, Groups, Templates, Catalog, History, DeliveryQueuePage } from "./pages";
import { TransferPage } from "./transfer";
import { DriveAccountsPage } from "./drive-accounts";
import { LocalSyncPage } from "./local-sync";
import { ResourcesPage } from "./resources";
import { FollowupPage } from "./followup";
import { UpdateNotificationsPage } from "./update-notifications";
import { HelpPanel } from "./help";
import "./styles.css";

const NAV = [
  ["home", "概览", "工作概览"],
  ["settings", "基础配置", "连接与网盘设置"],
  ["accounts", "网盘账号", "管理转存账号、登录凭据与仓库关联"],
  ["transfer", "转存任务", "配置、运行与管理持续转存任务"],
  ["sync", "本地同步", "管理本地目录同步和文件同步记录"],
  ["resources", "作品与链接", "手工登记作品和网盘来源，准备持续转存"],
  ["followup", "追更管理", "失效补源、内容更新记录与完结归档"],
  ["updates", "更新通知", "实际保存并验证新集后，自动通知预设群聊"],
  ["groups", "群聊管理", "管理你的分享目标"],
  ["delivery", "发送队列", "准备消息并跟踪各群发送状态"],
  ["template", "消息模板", "准备每一次分享"],
  ["catalog", "作品仓库", "识别作品与原文件夹"],
  ["history", "运行记录", "查看本地操作与任务"],
];

const NAV_GROUPS = [
  ["工作台", ["home"]],
  ["资源与转存", ["resources", "catalog", "accounts", "transfer", "followup", "sync"]],
  ["群聊与通知", ["updates", "groups", "delivery", "template"]],
  ["系统管理", ["settings", "history"]],
];

function pageFromHash() {
  const value = location.hash.slice(1).split("/")[0];
  return NAV.some(([id]) => id === value) ? value : "home";
}

function Login({ session, onLogin }) {
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useFeedbackError();
  const [busy, setBusy] = useState(false);
  const setup = session.needs_setup;
  async function submit(event) {
    event.preventDefault();
    setError("");
    if (setup && password !== confirm) return setError("两次输入的密码不一致");
    setBusy(true);
    try {
      onLogin(await api(setup ? "setup" : "login", { password }));
    } catch (error) {
      setError(error.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="login-layout">
      <div className="login-story">
        <div className="brand">
          <span className="brand-symbol">B</span>Binding
        </div>
        <div>
          <h1>
            把分享，
            <br />
            安排得井井有条。
          </h1>
          <p>
            连接你的网盘，整理作品与群聊。
            <br />
            从一个清晰的工作台开始。
          </p>
          <div className="story-flow">
            <span>作品仓库</span>
            <Icon name="arrow" />
            <span>网盘资源</span>
            <Icon name="arrow" />
            <span>群聊分享</span>
          </div>
        </div>
        <small>影视分享管理 · 本地部署</small>
      </div>
      <main className="login-main">
        <form className="login-form" onSubmit={submit}>
          <div className="login-lock">
            <Icon name="shield" size={25} />
          </div>
          <h2>{setup ? "设置你的管理密码" : "欢迎回来"}</h2>
          <p>
            {setup
              ? "首次使用，为这个本地工作台设置一个密码。"
              : "登录 Binding，继续使用转存与分享工作台。"}
          </p>
          <Field label="管理密码" hint="8–200 个字符">
            <input
              type="password"
              autoComplete={setup ? "new-password" : "current-password"}
              minLength={8}
              maxLength={200}
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </Field>
          {setup ? (
            <Field label="确认密码">
              <input
                type="password"
                autoComplete="new-password"
                minLength={8}
                required
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
              />
            </Field>
          ) : null}
          {error ? (
            <div className="error-inline" role="alert">
              {error}
            </div>
          ) : null}
          <Button disabled={busy} type="submit">
            {busy ? "正在处理…" : setup ? "创建密码并进入后台" : "登录管理后台"}
            <Icon name="arrow" size={17} />
          </Button>
          <small>配置与数据保存在部署电脑中。忘记密码时，在本机终端运行 <code>python -m film_share.admin_recovery --data-dir data</code>，按提示重置。</small>
        </form>
      </main>
    </div>
  );
}

function AccountMenu({ account, onLogout, onChanged, busy }) {
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ current_password: "", new_password: "", confirm_password: "" });
  const [error, setError] = useFeedbackError();
  async function submit(event) {
    event.preventDefault(); setError("");
    try { await onChanged(form); setForm({ current_password: "", new_password: "", confirm_password: "" }); setOpen(false); }
    catch (failure) { setError(failure.message); }
  }
  return <div className="account-menu-wrap"><button className="account-trigger" aria-expanded={open} onClick={() => {setOpen(value => !value); setError("");}}><span className="avatar">管</span><span>{account?.username || "admin"}</span><Icon name="arrow" size={14} /></button>{open ? <div className="account-menu"><div className="account-menu-title"><strong>{account?.username || "admin"}</strong><small>本地管理账户</small></div><form onSubmit={submit}><Field label="当前密码"><input type="password" autoComplete="current-password" required value={form.current_password} onChange={e => setForm({...form, current_password: e.target.value})} /></Field><Field label="新密码" hint="8–200 个字符"><input type="password" autoComplete="new-password" minLength={8} maxLength={200} required value={form.new_password} onChange={e => setForm({...form, new_password: e.target.value})} /></Field><Field label="确认新密码"><input type="password" autoComplete="new-password" minLength={8} maxLength={200} required value={form.confirm_password} onChange={e => setForm({...form, confirm_password: e.target.value})} /></Field>{error ? <div className="error-inline" role="alert">{error}</div> : null}<Button disabled={busy} type="submit">修改密码</Button></form><button className="account-logout" onClick={onLogout} disabled={busy}><Icon name="logout" size={16} />退出登录</button></div> : null}</div>;
}

function Overview({ data, navigate }) {
  const bundled = Boolean(data.engine?.bundled);
  const qqTextSending = Boolean(data.capabilities?.qq_group_text_sending);
  const qqSent = Boolean(data.sender_agent?.qq_last_sent_at);
  const ready = bundled ? Boolean(data.remote?.accounts?.length) : Boolean(data.probe);
  const setupPage = bundled ? "accounts" : "settings";
  const setupLabel = bundled ? "配置网盘账号" : "配置转存服务";
  const enabled = data.groups.filter((g) => g.enabled).length;
  const stats = [
    ["仓库文件夹", data.counts.folders, "catalog", "自动同步与手动导入索引"],
    ["已确认对应", data.counts.confirmed, "check", "作品与原文件夹"],
    ["已启用群目标", enabled, "groups", "QQ 群与小红书群"],
    ["转存任务记录", data.counts.transfers, "history", "来自本地执行记录"],
  ];
  const steps = [
    [
      bundled ? "配置网盘账号" : "连接转存服务",
      bundled ? "在网盘账号中添加账号，自动关联作品仓库" : "保存并连接，自动发现真实网盘账号",
      Boolean(data.remote?.accounts?.length),
      bundled ? "accounts" : "settings",
    ],
    [
      "同步作品仓库",
      data.remote?.active
        ? "账号目录正在后台扫描"
        : "查看同步状态，核对正式片名",
      Boolean(
        data.remote?.accounts?.some(
          (account) =>
            account.enabled && account.linked && account.status === "complete",
        ),
      ),
      "catalog",
    ],
    [
      "添加分享群聊",
      "填写 QQ 群和小红书群目标",
      data.groups.length > 0,
      "groups",
    ],
    ["登记作品与链接", "由你提供片名和网盘来源，准备持续转存", false, "resources"],
    ["开启更新通知", "选择作品和 QQ 群，验证新增剧集后自动入队", false, "updates"],
  ];
  return (
    <>
      <div className="welcome">
        <div>
          <h2>让每一步分享都有迹可循</h2>
          <p>由你提供作品和链接，持续转存并核对新集，再向预设群聊发送更新消息。</p>
          <Button onClick={() => navigate(ready ? "resources" : setupPage)}>
            {ready ? "登记作品与链接" : setupLabel}
            <Icon name="arrow" size={16} />
          </Button>
        </div>
        <div className="welcome-graphic" aria-hidden="true">
          <div>
            <Icon name="catalog" size={29} />
            <span>作品</span>
          </div>
          <i />
          <div>
            <Icon name="settings" size={29} />
            <span>网盘</span>
          </div>
          <i />
          <div>
            <Icon name="groups" size={29} />
            <span>群聊</span>
          </div>
        </div>
      </div>
      <Notice>
        已发现 {data.remote?.accounts?.length || 0} 个网盘账号 · 已关联{" "}
        {data.remote?.accounts?.filter(
          (account) => account.enabled && account.linked,
        ).length || 0}{" "}
        个 ·{" "}
        {data.remote?.active
          ? "仓库正在后台扫描，进度每 2 秒更新"
          : data.remote?.accounts?.some(
                (account) =>
                  account.enabled &&
                  account.linked &&
                  account.status === "complete",
              )
            ? "已有账号完成同步，可进入仓库核对片名"
            : "等待连接或完成仓库同步"}
        。自动选片已暂停；当前由你提供作品和链接。QQ 群文字消息由 Windows 执行端发送，QQ 频道和小红书群仍待接入。
      </Notice>
      <div className="stats">
        {stats.map(([label, value, icon, caption]) => (
          <div className="stat" key={label}>
            <div className="stat-top">
              <span>{label}</span>
              <Icon name={icon} />
            </div>
            <strong>{value}</strong>
            <small>{caption}</small>
          </div>
        ))}
      </div>
      <div className="overview-grid">
        <Panel title="开始配置" description="按这几个步骤准备工作台">
          <div className="setup-steps">
            {steps.map(([title, desc, done, page], index) => (
              <button key={title} onClick={() => navigate(page)}>
                <span className={`step-number ${done ? "done" : ""}`}>
                  {done ? <Icon name="check" size={16} /> : index + 1}
                </span>
                <span>
                  <strong>{title}</strong>
                  <small>{desc}</small>
                </span>
                <Icon name="arrow" size={16} />
              </button>
            ))}
          </div>
        </Panel>
        <Panel title="功能接入状态" description="这里显示当前版本的实际能力">
          <div className="capabilities">
            {bundled ? (
              <div>
                <span>网盘账号、转存任务与定时追更</span>
                <span className="status good">可使用</span>
              </div>
            ) : null}
            <div>
              <span>后台配置与消息预览</span>
              <span className="status good">可使用</span>
            </div>
            <div>
              <span>账号发现、仓库扫描与片名确认</span>
              <span className="status good">可使用</span>
            </div>
            <div>
              <span>作品更新检测与自动通知</span>
              <span className={data.capabilities?.update_notifications ? "status good" : "muted"}>{data.capabilities?.update_notifications ? "可配置" : "待接入"}</span>
            </div>
            <div>
              <span>自动选片</span>
              <span className="muted">已暂停</span>
            </div>
            <div>
              <span>QQ 群文字发送 · Windows OCR</span>
              <span className={qqTextSending ? "status good" : "muted"}>{qqSent ? "已有成功记录" : qqTextSending ? "需启动执行端" : "待接入"}</span>
            </div>
            <div>
              <span>QQ 频道 / 小红书群发送</span>
              <span className="muted">待校准</span>
            </div>
            <div>
              <span>小红书笔记发布</span>
              <span className="muted">已暂停</span>
            </div>
          </div>
          <Notice>
            QQ 群文字发送需要在部署电脑登录 QQ、保持桌面解锁，并启动已配对的 Windows 执行端。
            配对凭据仅表示已完成配置；每条消息的实际结果请到发送队列查看。
          </Notice>
        </Panel>
      </div>
      <Panel
        title="最近操作"
        action={
          <Button tone="text" onClick={() => navigate("history")}>
            全部记录
            <Icon name="arrow" size={15} />
          </Button>
        }
      >
        {data.activity.length ? (
          <div className="recent-list">
            {data.activity.slice(0, 4).map((row) => (
              <div key={row.id}>
                <span className="activity-dot" />
                <span>{row.detail}</span>
                <time>
                  {new Date(row.created).toLocaleString("zh-CN", {
                    hour12: false,
                  })}
                </time>
              </div>
            ))}
          </div>
        ) : (
          <Empty
            icon="history"
            title="工作台已准备就绪"
            description={bundled ? "配置网盘账号、同步仓库后，你的操作记录会显示在这里。" : "连接服务、同步仓库后，你的操作记录会显示在这里。"}
          />
        )}
      </Panel>
    </>
  );
}

function App() {
  const [session, setSession] = useState(null);
  const [data, setData] = useState(null);
  const [page, setPage] = useState(pageFromHash);
  const [busy, setBusy] = useState(false);
  const [startupError, setStartupError] = useFeedbackError();
  const [helpOpen, setHelpOpen] = useState(false);
  useEffect(() => {
    const title = NAV.find(([id]) => id === page)?.[1] || "工作台";
    document.title = `${title} · Binding 转存与分享工作台`;
  }, [page]);
  const load = useCallback(async () => {
    const next = await api("state");
    setData((previous) =>
      previous &&
      JSON.stringify(previous.settings) === JSON.stringify(next.settings)
        ? { ...next, settings: previous.settings }
        : next,
    );
  }, []);
  useEffect(() => {
    if (page !== "catalog" || !session?.authenticated || !data?.engine?.bundled) return;
    load().catch((error) => notify({ error: true, text: error.message }));
  }, [page, session?.authenticated, data?.engine?.bundled, load]);
  useEffect(() => {
    if (!session?.authenticated || (!data?.remote?.active && !["home", "delivery"].includes(page))) return;
    let pending = false;
    let cancelled = false;
    const timer = window.setInterval(async () => {
      if (pending || busy) return;
      pending = true;
      try {
        await load();
      } catch (error) {
        if (!cancelled) notify({ error: true, text: error.message });
      } finally {
        pending = false;
      }
    }, data?.remote?.active ? 2000 : 5000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [session?.authenticated, data?.remote?.active, page, busy, load]);
  const login = useCallback((value) => {
    setCsrf(value.csrf);
    setSession(value);
    setData(null);
  }, []);
  useEffect(() => {
    api("session")
      .then(login)
      .catch((error) => setStartupError(error.message));
  }, [login]);
  useEffect(() => {
    if (session?.authenticated)
      load().catch((error) => notify({ error: true, text: error.message }));
  }, [session, load]);
  useEffect(() => {
    const expired = () => {
      setSession({ authenticated: false, needs_setup: false });
      setData(null);
      setCsrf("");
    };
    window.addEventListener("session-expired", expired);
    return () => window.removeEventListener("session-expired", expired);
  }, []);
  useEffect(() => {
    const changed = () => {
      setPage(pageFromHash());
    };
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, []);
  const navigate = (value) => {
    setPage(value.split("/")[0]);
    location.hash = value;
    window.scrollTo(0, 0);
  };
  async function logout() {
    setBusy(true);
    try {
      await api("logout", {});
      login({ authenticated: false, needs_setup: false });
    } catch (error) {
      notify({ error: true, text: error.message });
    } finally {
      setBusy(false);
    }
  }
  async function changePassword(payload) {
    const result = await api("password", payload);
    setSession({ authenticated: false, needs_setup: false }); setData(null); setCsrf("");
    notify({ error: false, text: "密码已修改，请使用新密码重新登录" });
    return result;
  }
  async function run(fn, message = "已保存") {
    setBusy(true);
    try {
      const result = await fn();
      await load();
      if (message) notify({ error: false, text: message });
      return result;
    } catch (error) {
      try {
        await load();
      } catch {}
      notify({ error: true, text: error.message });
      return null;
    } finally {
      setBusy(false);
    }
  }
  if (startupError)
    return (
      <main className="startup">
        <h1>无法连接 Binding</h1>
        <p>{startupError}</p>
        <Button onClick={() => location.reload()}>重新连接</Button>
      </main>
    );
  if (!session) return <div className="startup">正在打开工作台…</div>;
  if (!session.authenticated)
    return <Login session={session} onLogin={login} />;
  const current = NAV.find((n) => n[0] === page);
  const currentGroup = NAV_GROUPS.find(([, ids]) => ids.includes(page))?.[0];
  return (
    <div className="app-layout">
      <aside className="sidebar">
        <a className="brand" href="#home" onClick={() => navigate("home")}>
          <span className="brand-symbol">B</span>Binding
        </a>
        <p className="brand-description">影视分享管理</p>
        <nav className="primary-navigation" aria-label="工作台模块">
          {NAV_GROUPS.map(([group, ids]) => <section className="nav-group" key={group}>
            <h2>{group}</h2>
            {ids.filter(id => !["accounts", "transfer", "sync"].includes(id) || data?.engine?.bundled).map(id => {
              const [, label] = NAV.find(([key]) => key === id);
              return (
            <button
              key={id}
              className={page === id ? "active" : ""}
              aria-label={label}
              title={label}
              aria-current={page === id ? "page" : undefined}
              disabled={busy}
              onClick={() => navigate(id)}
            >
              <Icon name={id === "updates" ? "template" : id === "accounts" ? "settings" : id === "sync" ? "transfer" : id} />
              <span>{label}</span>
            </button>
              );
            })}
          </section>)}
        </nav>
        <div className="sidebar-bottom">
          <div className="local-mode">
            <span />
            本地工作台
          </div>
          <small>配置保存在这台电脑上</small>
          <button onClick={logout} disabled={busy}>
            <Icon name="logout" size={18} />
            退出登录
          </button>
        </div>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <div className="breadcrumb">
            <span className="crumb-group">{currentGroup}</span><span className="crumb-separator">/</span><h1>{current[1]}</h1>
          </div>
          <span className="topbar-right"><button className="help-trigger" onClick={() => setHelpOpen(true)}><Icon name="info" size={17} />帮助</button><span className="local-dot" />本地运行<AccountMenu account={data?.account} onLogout={logout} onChanged={changePassword} busy={busy} /></span>
        </header>
        <main className="content">
          <fieldset className="workspace-controls" disabled={busy}>
            {!data ? (
              <Panel title="读取工作台">
                <p>正在读取本地数据…</p>
                <Button
                  tone="secondary"
                  onClick={() => run(() => Promise.resolve(), "")}
                >
                  重新读取
                </Button>
              </Panel>
            ) : (
              <>
                {page === "home" ? (
                  <Overview data={data} navigate={navigate} />
                ) : null}
                {page === "settings" ? (
                  <Settings data={data} run={run} busy={busy} />
                ) : null}
                {page === "transfer" ? (
                  <TransferPage data={data} run={run} busy={busy} navigate={navigate} />
                ) : null}
                {page === "accounts" ? <DriveAccountsPage data={data} run={run} busy={busy} /> : null}
                {page === "sync" ? <LocalSyncPage run={run} busy={busy} /> : null}
                {page === "resources" ? <ResourcesPage data={data} run={run} busy={busy} /> : null}
                {page === "followup" ? <FollowupPage run={run} busy={busy} navigate={navigate} /> : null}
                {page === "updates" ? <UpdateNotificationsPage data={data} run={run} busy={busy} navigate={navigate} /> : null}
                {page === "groups" ? (
                  <Groups data={data} run={run} busy={busy} />
                ) : null}
                {page === "delivery" ? (
                  <DeliveryQueuePage data={data} run={run} busy={busy} />
                ) : null}
                {page === "template" ? (
                  <Templates data={data} run={run} busy={busy} />
                ) : null}
                {page === "catalog" ? (
                  <Catalog data={data} run={run} busy={busy} />
                ) : null}
                {page === "history" ? (
                  <History data={data} busy={busy} />
                ) : null}
              </>
            )}
          </fieldset>
          <footer className="footer">
            Binding · 让影视分享更有条理
            <span>{data?.engine?.bundled ? "转存与仓库统一工作台" : "分享配置与仓库工作台"}</span>
          </footer>
        </main>
      </div>
      {helpOpen ? <HelpPanel onClose={() => setHelpOpen(false)} /> : null}
    </div>
  );
}

createRoot(document.getElementById("root")).render(<><App /><FeedbackViewport /></>);
