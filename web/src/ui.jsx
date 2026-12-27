import React, { useEffect, useState } from "react";
import { buildHashRoute, parseHashRoute } from "./routes";
import { statusMeta } from "./status-model";

export function useHashRoute() {
  const [route, setRoute] = useState(() => parseHashRoute());
  useEffect(() => {
    const changed = () => setRoute(parseHashRoute());
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, []);
  return route;
}

export function useModuleSection(module, items) {
  const read = () => {
    const { module: page, section } = parseHashRoute();
    return page === module && items.some(([id]) => id === section) ? section : items[0][0];
  };
  const [section, setSection] = useState(read);
  useEffect(() => {
    const changed = () => setSection(read());
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, [module, items]);
  const select = (next) => {
    if (!items.some(([id]) => id === next)) return;
    setSection(next);
    const route = parseHashRoute();
    window.location.hash = buildHashRoute(module, next, route.module === module ? route.params : {});
  };
  return [section, select];
}

export function ModuleTabs({ module, items, value, onChange, busy = false }) {
  const route = useHashRoute();
  return <nav className="module-tabs" aria-label="模块子功能">{items.map(([id, label]) => <a
    key={id}
    href={buildHashRoute(module, id, route.module === module ? route.params : {})}
    className={value === id ? "active" : ""}
    aria-current={value === id ? "page" : undefined}
    aria-disabled={busy || undefined}
    onClick={(event) => { event.preventDefault(); if (!busy) onChange(id); }}
  >{label}</a>)}</nav>;
}

const paths = {
  home: "M3 10 12 3l9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1Z",
  settings: "M4 7h16M4 17h16M8 4v6m8 4v6",
  menu: "M4 6h16M4 12h16M4 18h16",
  transfer: "M4 7h14m-4-4 4 4-4 4M20 17H6m4-4-4 4 4 4",
  resources: "M21 21l-5-5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z",
  followup: "M3 11a9 9 0 1 1 2.6 7M3 4v7h7m2-4v5l3 2",
  groups:
    "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2m20 0v-2a4 4 0 0 0-3-3.87M15 3a4 4 0 0 1 0 8M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
  template: "M4 4h16v13H9l-5 4Zm4 5h8m-8 4h5",
  catalog: "M3 7V4h6l2 3h10v13H3Zm0 4h18",
  history: "M3 11a9 9 0 1 1 2.6 7M3 4v7h7m2-4v5l3 2",
  arrow: "m9 5 7 7-7 7",
  plus: "M12 5v14M5 12h14",
  check: "m5 12 4 4L19 6",
  info: "M12 8h.01M12 11v6M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z",
  logout: "M9 4H4v16h5m6-12 4 4-4 4m-7-4h11",
  shield: "M12 3 4 6v6c0 5 8 9 8 9s8-4 8-9V6Zm-4 9 3 3 5-6",
  chevron: "m6 9 6 6 6-6",
  alert: "M12 3 2.7 20h18.6L12 3Zm0 6v5m0 3h.01",
  clock: "M12 7v5l3 2m6-2a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
  play: "m9 6 9 6-9 6V6Z",
  share: "M18 8a3 3 0 1 0-2.8-4M6 15a3 3 0 1 0 0 6 3 3 0 0 0 0-6Zm9-3-6-3m6 3-6 3",
};
export function Icon({ name, size = 20 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={paths[name] || paths.info} />
    </svg>
  );
}
export function Button({
  children,
  tone = "primary",
  className = "",
  type = "button",
  ...props
}) {
  return (
    <button type={type} className={`button ${tone} ${className}`} {...props}>
      {children}
    </button>
  );
}
export function Field({ label, hint, children }) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint ? <small>{hint}</small> : null}
    </label>
  );
}
export function Panel({
  title,
  description,
  action,
  children,
  className = "",
}) {
  return (
    <section className={`panel ${className}`}>
      <div className="panel-head">
        <div>
          <h2>{title}</h2>
          {description ? <p>{description}</p> : null}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}
export function Empty({ title, description, action, icon = "catalog" }) {
  return (
    <div className="empty">
      <div className="empty-icon">
        <Icon name={icon} size={27} />
      </div>
      <h3>{title}</h3>
      <p>{description}</p>
      {action}
    </div>
  );
}
export function Notice({ children }) {
  return (
    <div className="notice">
      <Icon name="info" size={18} />
      <div>{children}</div>
    </div>
  );
}
export function PageNotes({ title = "使用说明", children }) {
  return (
    <details className="page-notes">
      <summary>{title}</summary>
      <div className="page-notes-body">{children}</div>
    </details>
  );
}
export function Channel({ channel }) {
  return (
    <span className={`channel ${channel}`}>
      {channel === "qq" ? "QQ" : channel === "qq_channel" ? "频道" : "红"}
    </span>
  );
}
export function Status({ value, description, action }) {
  const icons = { failed: "alert", unknown: "alert", partial_failed: "alert", review: "info", needs_review: "info", waiting_verification: "info", pending: "clock", queued: "clock", running: "play", available: "share", saved: "check", confirmed: "check", completed: "check", success: "check" };
  const meta = statusMeta(value);
  return (
    <span className={`status ${meta.tone}`} title={description || undefined}>
      <Icon name={icons[value] || "info"} size={13} />
      <span>{meta.label}</span>
      {description ? <small>{description}</small> : null}
      {action ? <span className="status-action">{action}</span> : null}
    </span>
  );
}
