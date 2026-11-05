import React, { useEffect, useRef } from "react";
import { api } from "./api";
import { Button, Icon, Notice, Panel } from "./ui";

export function TransferPage({ data, run, busy }) {
  const iframe = useRef(null);
  const latestRun = useRef(run);
  const bundled = Boolean(data.engine?.bundled);

  useEffect(() => {
    latestRun.current = run;
  }, [run]);

  useEffect(() => {
    if (!bundled) return;
    const timers = new Set();
    const updated = (event) => {
      if (
        event.origin !== window.location.origin ||
        event.source !== iframe.current?.contentWindow ||
        event.data?.type !== "binding-engine-updated"
      ) return;

      for (const timer of timers) window.clearTimeout(timer);
      timers.clear();
      // The proxy already refreshes accounts after saving. Read its progress
      // without launching another discovery or directory scan.
      for (const delay of [500, 2500, 6500]) {
        const timer = window.setTimeout(() => {
          timers.delete(timer);
          latestRun.current(() => Promise.resolve(), "");
        }, delay);
        timers.add(timer);
      }
    };
    window.addEventListener("message", updated);
    return () => {
      window.removeEventListener("message", updated);
      for (const timer of timers) window.clearTimeout(timer);
    };
  }, [bundled]);

  if (!bundled) {
    return (
      <Panel title="转存管理由外部服务提供">
        <p>当前使用外部转存服务。请在已有服务中管理网盘账号与转存任务，再返回基础配置刷新连接。</p>
        <div className="connection-actions">
          <a className="button primary" href="#settings">前往基础配置<Icon name="arrow" size={16} /></a>
        </div>
      </Panel>
    );
  }

  return (
    <section className="transfer-workspace" aria-label="内置转存管理">
      <div className="transfer-toolbar">
        <div>
          <strong>网盘账号、转存任务与定时追更</strong>
          <p>在下方管理并保存，账号与作品仓库会自动更新；返回作品仓库可查看同步进度。</p>
        </div>
        <Button
          type="button"
          tone="secondary"
          disabled={busy}
          onClick={() => run(
            () => api("engine/refresh", {}),
            "账号与仓库已更新，新账号已进入同步队列",
          )}
        >更新账号与仓库</Button>
      </div>
      <Notice>已通过 Binding 登录，可直接使用下方转存管理。首次使用请先添加网盘账号。</Notice>
      <iframe ref={iframe} src="/transfer/" title="转存管理" className="transfer-frame" />
      <p className="transfer-source">
        内置 cloud-auto-save {data.engine.version} · AGPL-3.0 ·{" "}
        <a href="https://github.com/OzoO0/cloud-auto-save/tree/v0.8.18" target="_blank" rel="noreferrer">引擎源代码</a>
        {" · "}<a href="https://github.com/zhangzhuang9675/Binding" target="_blank" rel="noreferrer">Binding 源代码</a>
      </p>
    </section>
  );
}
