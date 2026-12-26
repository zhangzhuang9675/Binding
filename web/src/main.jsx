import { FeedbackViewport, notify, useFeedbackError } from "./feedback";
import React, { lazy, useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, setCsrf } from "./api";
import { Button, Field, Icon, Panel } from "./ui";
import { buildHashRoute, parseHashRoute } from "./routes";

class AppErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { failed: false };
  }

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (this.state.failed) {
      return (
        <main className="startup" role="alert">
          <h1>工作台暂时无法显示</h1>
          <p>页面遇到未预期错误，已有数据不会因此被修改。请重新加载页面后继续。</p>
          <button type="button" className="button primary" onClick={() => location.reload()}>
            重新加载工作台
          </button>
        </main>
      );
    }
    return this.props.children;
  }
}
const loadPages = () => import("./pages");
const Settings = lazy(() => loadPages().then(module => ({ default: module.Settings })));
const Groups = lazy(() => loadPages().then(module => ({ default: module.Groups })));
const Templates = lazy(() => loadPages().then(module => ({ default: module.Templates })));
const Catalog = lazy(() => loadPages().then(module => ({ default: module.Catalog })));
const History = lazy(() => loadPages().then(module => ({ default: module.History })));
const DeliveryQueuePage = lazy(() => loadPages().then(module => ({ default: module.DeliveryQueuePage })));
const TransferPage = lazy(() => import("./transfer").then(module => ({ default: module.TransferPage })));
const LocalSyncPage = lazy(() => import("./local-sync").then(module => ({ default: module.LocalSyncPage })));
const ResourcesPage = lazy(() => import("./resources").then(module => ({ default: module.ResourcesPage })));
const UpdateNotificationsPage = lazy(() => import("./update-notifications").then(module => ({ default: module.UpdateNotificationsPage })));
const HelpPanel = lazy(() => import("./help").then(module => ({ default: module.HelpPanel })));
const Overview = lazy(() => import("./overview").then(module => ({ default: module.Overview })));
import "./usability.css";
import "./styles.css";

const NAV = [
  ["home", "概览", "工作概览"],
  ["settings", "基础配置", "连接与网盘设置"],
  ["transfer", "转存任务", "配置、运行与管理持续转存任务"],
  ["sync", "本地同步", "管理本地目录同步和文件同步记录"],
  ["resources", "作品与链接", "登记作品和网盘来源，查看转存进度"],
  ["updates", "更新通知", "启用网盘存齐新集或新一期后，自动通知所选群聊"],
  ["groups", "群聊管理", "管理你的分享目标"],
  ["delivery", "发送队列", "准备消息并跟踪各群发送状态"],
  ["template", "消息模板", "准备每一次分享"],
  ["catalog", "作品仓库", "识别作品与原文件夹"],
  ["history", "运行记录", "查看本地操作与任务"],
];

const NAV_GROUPS = [
  ["工作台", ["home"]],
  ["作品与资源", ["resources", "catalog"]],
  ["转存与同步", ["transfer", "sync"]],
  ["通知与发送", ["updates", "delivery", "groups", "template"]],
  ["系统管理", ["settings", "history"]],
];

function pageFromHash() {
  const value = parseHashRoute().module;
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
          <small className="login-recovery">配置与数据保存在部署电脑中。忘记密码时，可在部署电脑终端运行 <code>python -m film_share.admin_recovery --data-dir data</code>，按提示重置。</small>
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


function App() {
  const [session, setSession] = useState(null);
  const [data, setData] = useState(null);
  const [page, setPage] = useState(pageFromHash);
  const [busy, setBusy] = useState(false);
  const [startupError, setStartupError] = useFeedbackError();
  const [helpOpen, setHelpOpen] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const loadRequest = useRef(0);
  useEffect(() => {
    const title = NAV.find(([id]) => id === page)?.[1] || "工作台";
    document.title = `${title} · Binding 转存与分享工作台`;
  }, [page]);
  const load = useCallback(async () => {
    const requestId = ++loadRequest.current;
    const next = await api("state");
    if (requestId !== loadRequest.current) return next;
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
    if (!session?.authenticated || (!data?.remote?.active && !["home", "delivery", "settings", "groups"].includes(page))) return;
    let pending = false;
    let cancelled = false;
    const timer = window.setInterval(async () => {
      if (pending || busy || document.hidden) return;
      pending = true;
      try {
        await load();
      } catch (error) {
        if (!cancelled) notify({ error: true, text: error.message });
      } finally {
        pending = false;
      }
    }, data?.remote?.active ? 5000 : 10000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [session?.authenticated, data?.remote?.active, page, busy, load]);
  const login = useCallback((value) => {
    loadRequest.current += 1;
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
      loadRequest.current += 1;
      setSession({ authenticated: false, needs_setup: false });
      setData(null);
      setCsrf("");
    };
    window.addEventListener("session-expired", expired);
    return () => window.removeEventListener("session-expired", expired);
  }, []);
  useEffect(() => {
    const changed = () => {
      if (/^#(?:followup|resources\/followup)(?:[/?]|$)/.test(location.hash)) {
        const { module, section, params } = parseHashRoute();
        window.history.replaceState(window.history.state, "", buildHashRoute(module, section, params));
      }
      setPage(pageFromHash());
    };
    changed();
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, []);
  const navigate = (value) => {
    const route = String(value || "").replace(/^#/, "");
    setPage(parseHashRoute(`#${route}`).module || "home");
    setMobileNavOpen(false);
    location.hash = route;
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
      try {
        await load();
        if (message) notify({ error: false, text: message });
      } catch (refreshError) {
        notify({ error: true, text: `操作已处理，但工作台状态刷新失败：${refreshError.message}。请刷新状态核对。` });
      }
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
      {mobileNavOpen ? <button className="mobile-nav-backdrop" aria-label="关闭模块菜单" onClick={() => setMobileNavOpen(false)} /> : null}
      <aside className={`sidebar${mobileNavOpen ? " mobile-open" : ""}`}>
        <a className="brand" href="#home" onClick={() => navigate("home")}>
          <span className="brand-symbol">B</span>Binding
        </a>
        <button className="mobile-nav-close" type="button" aria-label="关闭模块菜单" onClick={() => setMobileNavOpen(false)}>×</button>
        <p className="brand-description">影视分享管理</p>
        <nav className="primary-navigation" aria-label="工作台模块">
          {NAV_GROUPS.map(([group, ids]) => <section className="nav-group" key={group}>
            <h2>{group}</h2>
            {ids.filter(id => !["transfer", "sync"].includes(id) || data?.engine?.bundled).map(id => {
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
              <Icon name={id === "updates" ? "template" : id === "sync" ? "transfer" : id} />
              <span>{label}</span>
            </button>
              );
            })}
          </section>)}
        </nav>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <div className="breadcrumb">
            <button className="mobile-nav-trigger" type="button" aria-label="打开模块菜单" aria-expanded={mobileNavOpen} onClick={() => setMobileNavOpen(true)}><Icon name="menu" size={18} /></button>
            <span className="crumb-group">{currentGroup}</span><span className="crumb-separator">/</span><h1>{current[1]}</h1>
          </div>
          <span className="topbar-right"><button className="help-trigger" onClick={() => setHelpOpen(true)}><Icon name="info" size={17} />帮助</button><span className="local-dot" />本地运行<AccountMenu account={data?.account} onLogout={logout} onChanged={changePassword} busy={busy} /></span>
        </header>
        <main className="content">
          <fieldset className="workspace-controls" disabled={busy && page !== "transfer"}>
            <React.Suspense fallback={<Panel title="打开模块"><p>正在加载页面…</p></Panel>}>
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
                  <Overview data={data} navigate={navigate} reloadState={load} />
                ) : null}
                {page === "settings" ? (
                  <Settings data={data} run={run} busy={busy} />
                ) : null}
                {page === "transfer" ? (
                  <TransferPage data={data} run={run} busy={busy} navigate={navigate} />
                ) : null}
                {page === "sync" ? <LocalSyncPage run={run} busy={busy} /> : null}
                {page === "resources" ? <ResourcesPage data={data} run={run} busy={busy} /> : null}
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
                  <History data={data} run={run} busy={busy} />
                ) : null}
                </>
              )}
            </React.Suspense>
          </fieldset>
        </main>
      </div>
      <React.Suspense fallback={null}>{helpOpen ? <HelpPanel onClose={() => setHelpOpen(false)} /> : null}</React.Suspense>
    </div>
  );
}

createRoot(document.getElementById("root")).render(<><AppErrorBoundary><App /></AppErrorBoundary><FeedbackViewport /></>);
