import { notify } from "./feedback";
import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { Button, Empty, Field, Icon, Notice, PageNotes, Panel } from "./ui";

const STATUS = {
  idle: "待同步",
  queued: "排队中",
  running: "扫描中",
  complete: "同步完成",
  partial: "扫描不完整",
  stopped: "已停止",
  unavailable: "不可访问",
};
export const driveName = (drive) =>
  drive === "baidu" ? "百度网盘" : drive === "quark" ? "夸克网盘" : drive;
export function usableAccount(account, accounts) {
  return (
    account.enabled &&
    account.linked &&
    account.status !== "unavailable" &&
    accounts.filter(
      (other) =>
        other.drive === account.drive && other.account === account.account,
    ).length === 1
  );
}

export function RemoteAccounts({ data, run, busy, onEdit, onUnlink, onAdd }) {
  const accounts = data.remote?.accounts || [];
  const linked = accounts.filter((a) => usableAccount(a, accounts));
  const retryable = accounts.some(
    (account) => account.retryable && usableAccount(account, accounts),
  );
  return (
    <Panel
      title="同步账号"
      action={
        <div className="inline-actions">
          {onAdd ? (
            <Button type="button" disabled={busy} onClick={onAdd}>
              添加账号
            </Button>
          ) : null}
          <Button
            type="button"
            tone="secondary"
            disabled={busy || !linked.length || data.remote?.active}
            onClick={() =>
              run(() => api("remote/sync", {}), "已加入后台同步队列")
            }
          >
            同步已关联账号
          </Button>
          <Button
            type="button"
            tone="secondary"
            disabled={busy || !retryable || data.remote?.active}
            onClick={() =>
              run(() => api("remote/retry-failed", {}), "失败目录已重新排队")
            }
          >
            重试所有失败目录
          </Button>
          <Button
            type="button"
            tone="secondary"
            disabled={busy || !data.remote?.active}
            onClick={() =>
              run(() => api("remote/cancel", {}), "已请求停止扫描")
            }
          >
            停止扫描
          </Button>
        </div>
      }
    >
      {accounts.length ? (
        <div className="remote-account-list">
          {accounts.map((account, index) => {
            const duplicate =
              accounts.filter(
                (other) =>
                  other.drive === account.drive &&
                  other.account === account.account,
              ).length > 1;
            const accessible =
              account.enabled && !duplicate && account.status !== "unavailable";
            const active = ["queued", "running"].includes(account.status);
            const tokenState = account.health || "unknown";
            const tokenHealthy = tokenState === "healthy";
            const tokenUnverified = tokenState === "unknown";
            const tokenLabel = tokenHealthy
              ? "连接正常"
              : tokenUnverified
                ? "待验证"
                : "连接异常";
            const tokenReason = tokenState === "auth_required"
              ? "网盘要求重新登录或当前令牌已失效"
              : tokenState === "degraded"
                ? account.issue || "最近一次网盘访问失败，请重试同步"
                : "尚未完成网盘令牌验证";
            return (
              <article
                className="remote-account"
                key={`${account.drive}:${account.account}:${index}`}
              >
                <div className="remote-account-heading">
                  <div>
                    <span className={`drive-label ${account.drive}-drive`}>
                      {driveName(account.drive)}
                    </span>
                    <h3>{account.account || "未命名账号"}</h3>
                  </div>
                  <div className="remote-account-statuses">
                    <span
                      className={`status ${account.status === "complete" ? "good" : account.status === "unavailable" ? "bad" : ""}`}
                    >
                      {!account.enabled
                        ? "已停用"
                        : duplicate
                          ? "账号名称重复"
                          : !account.linked
                            ? "未关联"
                            : STATUS[account.status] || account.status}
                    </span>
                    <span className={`status ${tokenHealthy ? "good" : tokenUnverified ? "" : "bad"}`} title={tokenHealthy ? "最近一次网盘访问已通过令牌验证" : tokenReason}>
                      Token {tokenLabel}
                    </span>
                  </div>
                </div>
                <p className="remote-progress" role="status">
                  已扫描 {account.scanned ?? 0} 个目录 · 访问状态{" "}
                  {account.accessible ? "已验证" : "未验证"} · 已收录{" "}
                  {account.folders ?? 0} · 待扫描 {account.pending ?? 0}
                </p>
                <p className="muted">同步起始目录：{account.sync_root_path || "/"}</p>
                <p className="muted">
                  最近同步：
                  {account.last_sync
                    ? new Date(account.last_sync).toLocaleString("zh-CN", {
                        hour12: false,
                      })
                    : "尚无完整同步记录"}
                </p>
                {account.issue ? (
                  <div className="error-inline" role="alert">
                    {account.issue}
                  </div>
                ) : null}
                {account.failed ? (
                  <Notice>
                    有 {account.failed} 个目录读取失败，可只重试失败目录，不会重扫已完成目录。
                  </Notice>
                ) : null}
                {duplicate ? (
                  <Notice>
                    请在转存服务中为同一网盘设置唯一账号名称，再刷新发现。
                  </Notice>
                ) : null}
                {["partial", "stopped"].includes(account.status) ? (
                  <Notice>
                    本次扫描未完整结束，已保留读取到的目录和历史缓存；查询不到候选不代表网盘中没有该作品。
                  </Notice>
                ) : null}
                <div className="inline-actions">
                  {onEdit ? (
                    <Button
                      type="button"
                      tone="secondary"
                      disabled={busy}
                      onClick={() => onEdit(account)}
                    >
                      修改
                    </Button>
                  ) : null}
                  <Button
                    type="button"
                    tone="secondary"
                    disabled={busy || (!account.linked && !accessible)}
                    onClick={() => {
                      if (account.linked && onUnlink) return onUnlink(account);
                      return run(
                        () =>
                          api("remote/link", {
                            drive: account.drive,
                            account: account.account,
                            linked: !account.linked,
                          }),
                        account.linked
                          ? "已解除关联，缓存从当前仓库隐藏"
                          : "账号已关联",
                      );
                    }}
                  >
                    {account.linked ? "解除关联" : "关联账号"}
                  </Button>
                  <Button
                    type="button"
                    tone="secondary"
                    disabled={busy || !accessible || !account.linked || active}
                    onClick={() =>
                      run(
                        () =>
                          api("remote/sync", {
                            drive: account.drive,
                            account: account.account,
                          }),
                        "账号已加入同步队列",
                      )
                    }
                  >
                    重新同步
                  </Button>
                  {account.retryable && !active ? (
                    <Button
                      type="button"
                      tone="secondary"
                      disabled={busy || !accessible || !account.linked}
                      onClick={() =>
                        run(
                          () =>
                            api("remote/retry-failed", {
                              drive: account.drive,
                              account: account.account,
                            }),
                          "该账号的失败目录已重新排队",
                        )
                      }
                    >
                      重试失败目录
                    </Button>
                  ) : null}
                  {active ? (
                    <Button
                      type="button"
                      tone="secondary"
                      disabled={busy}
                      onClick={() =>
                        run(
                          () =>
                            api("remote/cancel", {
                              drive: account.drive,
                              account: account.account,
                            }),
                          "已请求停止此账号扫描",
                        )
                      }
                    >
                      停止此账号
                    </Button>
                  ) : null}
                </div>
              </article>
            );
          })}
        </div>
      ) : (
        <Empty
          title="等待发现网盘账号"
          description={onAdd ? "点击「添加账号」连接网盘，并选择同步起始目录。" : "在基础配置中填写服务地址与令牌，然后点击「保存并连接」。"}
        />
      )}
      <PageNotes title="目录扫描与账号关联说明">
        <p>首次发现已启用的账号后，会自动关联并从起始目录向下扫描。「重新同步」重扫该账号，「重试失败目录」只处理本轮失败的目录。部分同步或失败时会保留历史缓存。</p>
        <p>{onUnlink ? "解除关联会从 Binding 删除同步账号。若有转存任务使用它，请先调整任务。" : "解除关联只会隐藏该账号的仓库缓存。"}</p>
      </PageNotes>
    </Panel>
  );
}

export function DirectoryDialog({ title, account, purpose = "选择保存目录", onClose, children }) {
  const dialogRef = useRef(null);
  useEffect(() => {
    const dialog = dialogRef.current;
    const previousFocus = document.activeElement;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    dialog.showModal();
    return () => {
      dialog.close();
      document.body.style.overflow = previousOverflow;
      if (previousFocus instanceof HTMLElement && previousFocus.isConnected) previousFocus.focus();
    };
  }, []);
  return <dialog
    ref={dialogRef}
    className="directory-dialog"
    aria-labelledby="directory-dialog-title"
    aria-describedby="directory-dialog-account"
    onCancel={(event) => { event.preventDefault(); onClose(); }}
    onKeyDown={(event) => {
      if (event.key !== "Tab") return;
      const controls = event.currentTarget.querySelectorAll("button:not(:disabled)");
      const first = controls[0], last = controls[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    }}
    onClick={(event) => {
      if (event.target !== event.currentTarget) return;
      const bounds = event.currentTarget.getBoundingClientRect();
      if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) onClose();
    }}
  >
    <div className="directory-dialog-head">
      <div><h2 id="directory-dialog-title">{title} · {purpose}</h2><p id="directory-dialog-account">账号：{account}</p></div>
      <button type="button" className="icon-button" aria-label="关闭目录弹窗" onClick={onClose}>×</button>
    </div>
    {children}
  </dialog>;
}

export function RemoteFolderPicker({ drive, account, onClose, onSelect, busy }) {
  const [browser, setBrowser] = useState({
    account,
    stack: [{ fid: "0", name: "根目录" }],
    folders: [],
    complete: true,
    loading: true,
    error: "",
  });
  const requestId = useRef(0);

  async function browse(stack) {
    const id = ++requestId.current;
    setBrowser({ account, stack, folders: [], complete: true, loading: true, error: "" });
    try {
      const result = await api("remote/directory", {
        drive,
        account,
        fid: stack[stack.length - 1].fid,
      });
      if (id !== requestId.current) return;
      setBrowser({ account, stack, folders: result.folders || [], complete: result.complete, loading: false, error: "" });
    } catch (error) {
      if (id !== requestId.current) return;
      setBrowser({ account, stack, folders: [], complete: true, loading: false, error: error.message || "目录读取失败，请重试" });
      notify(error.message || "目录读取失败，请重试", "error");
    }
  }

  useEffect(() => {
    requestId.current += 1;
    browse([{ fid: "0", name: "根目录" }]);
    return () => { requestId.current += 1; };
  }, [drive, account]);

  const path = "/" + browser.stack.slice(1).map((entry) => entry.name).join("/");
  return (
    <DirectoryDialog title={driveName(drive)} purpose="选择同步起始目录" account={account} onClose={onClose}>
      <div className="directory-browser" aria-busy={browser.loading}>
        <div className="directory-breadcrumbs" aria-label="目录路径">
          {browser.stack.map((entry, index) => (
            <Button
              type="button"
              tone="text"
              disabled={busy || browser.loading}
              key={`${entry.fid}:${index}`}
              onClick={() => browse(browser.stack.slice(0, index + 1))}
            >
              {entry.name}{index < browser.stack.length - 1 ? " /" : ""}
            </Button>
          ))}
        </div>
        <p className="directory-path">{path}</p>
        {!browser.loading && browser.complete === false ? (
          <Notice>此目录列表可能不完整，尚未显示的目录不能据此判断不存在。</Notice>
        ) : null}
        <div className="directory-list" aria-live="polite">
          {browser.loading ? <p className="directory-loading" role="status">正在读取目录…</p> : browser.error ? (
            <div className="directory-error" role="alert"><p>{browser.error}</p><Button type="button" tone="secondary" onClick={() => browse(browser.stack)}>重新读取</Button></div>
          ) : browser.folders.length ? (
            browser.folders.map((folder) => (
              <Button
                type="button"
                tone="secondary"
                disabled={busy || browser.stack.some((entry) => String(entry.fid) === String(folder.fid))}
                key={folder.fid}
                onClick={() => browse([...browser.stack, { fid: folder.fid, name: folder.name }])}
              >
                <Icon name="catalog" size={17} />
                <span className="directory-folder-name">{folder.name}</span>
                <Icon name="arrow" size={15} />
              </Button>
            ))
          ) : <p className="muted">当前目录没有可浏览的子文件夹。</p>}
        </div>
      </div>
      <div className="directory-dialog-actions">
        <span>选择后将从此目录开始同步，并包含其下级目录。</span>
        <Button type="button" tone="secondary" onClick={onClose}>取消</Button>
        <Button
          type="button"
          disabled={busy || browser.loading || Boolean(browser.error)}
          onClick={() => {
            const current = browser.stack[browser.stack.length - 1];
            onSelect({ fid: String(current.fid), path });
            onClose();
          }}
        >
          选择当前目录
        </Button>
      </div>
    </DirectoryDialog>
  );
}

export function DriveDirectory({ drive, accounts, form, setForm, busy }) {
  const [browser, setBrowser] = useState(null);
  const requestId = useRef(0);
  const accountName = form[`${drive}_account`] || "";
  const selected = accounts.find(
    (a) =>
      a.drive === drive &&
      a.account === accountName &&
      usableAccount(a, accounts),
  );
  useEffect(() => {
    requestId.current += 1;
    setBrowser(null);
    return () => { requestId.current += 1; };
  }, [accountName, selected?.account]);
  function closeBrowser() {
    requestId.current += 1;
    setBrowser(null);
  }
  async function browse(stack) {
    const id = ++requestId.current;
    const requestedAccount = accountName;
    setBrowser({ account: requestedAccount, stack, folders: [], complete: true, loading: true, error: "" });
    try {
      const result = await api("remote/directory", {
          drive,
          account: requestedAccount,
          fid: stack[stack.length - 1].fid,
        });
      if (id !== requestId.current) return;
      setBrowser({
        account: requestedAccount,
        stack,
        folders: result.folders || [],
        complete: result.complete,
        loading: false,
        error: "",
      });
    } catch (error) {
      if (id !== requestId.current) return;
      setBrowser({ account: requestedAccount, stack, folders: [], loading: false, error: error.message || "目录读取失败，请重试" });
      notify(error.message || "目录读取失败，请重试", "error");
    }
  }
  const visibleBrowser = browser?.account === accountName ? browser : null;
  const path = visibleBrowser
    ? "/" +
      visibleBrowser.stack
        .slice(1)
        .map((entry) => entry.name)
        .join("/")
    : "/";
  return (
    <div className="drive-form">
      <div className={`drive-label ${drive}-drive`}>{driveName(drive)}</div>
      <div className="form-grid">
        <Field
          label="已关联账号"
          hint="仅可选择真实发现、已启用且名称唯一的关联账号。"
        >
          <select
            value={accountName}
            onChange={(event) => {
              setForm((value) => ({
                ...value,
                [`${drive}_account`]: event.target.value,
                [`${drive}_save_path`]: "/",
              }));
              closeBrowser();
            }}
          >
            <option value="">请选择账号</option>
            {accountName && !selected ? (
              <option value={accountName} disabled>
                {accountName}（当前不可用）
              </option>
            ) : null}
            {accounts
              .filter((a) => a.drive === drive && usableAccount(a, accounts))
              .map((a) => (
                <option value={a.account} key={a.account}>
                  {a.account}
                </option>
              ))}
          </select>
        </Field>
        <Field
          label="新增资源保存目录"
          hint="切换账号时目录重置为根目录 /；浏览选择后点击「保存配置」。"
        >
          <input
            readOnly
            value={form[`${drive}_save_path`] || ""}
            placeholder="尚未选择目录"
          />
        </Field>
      </div>
      <Button
        type="button"
        tone="secondary"
        disabled={busy || !selected}
        onClick={() => browse([{ fid: "0", name: "根目录" }])}
      >
        <Icon name="catalog" size={17} />
        浏览目录
      </Button>
      {visibleBrowser && selected ? (
        <DirectoryDialog title={driveName(drive)} account={accountName} onClose={closeBrowser}>
        <div className="directory-browser" aria-busy={visibleBrowser.loading}>
          <div className="directory-breadcrumbs" aria-label="目录路径">
            {visibleBrowser.stack.map((entry, index) => (
              <Button
                type="button"
                tone="text"
                disabled={busy || visibleBrowser.loading}
                key={`${entry.fid}:${index}`}
                onClick={() => browse(visibleBrowser.stack.slice(0, index + 1))}
              >
                {entry.name}
                {index < visibleBrowser.stack.length - 1 ? " /" : ""}
              </Button>
            ))}
          </div>
          <p className="directory-path">{path}</p>
          {!visibleBrowser.loading && visibleBrowser.complete === false ? (
            <Notice>
              此目录列表可能不完整，尚未显示的目录不能据此判断不存在。
            </Notice>
          ) : null}
          <div className="directory-list" aria-live="polite">
            {visibleBrowser.loading ? <p className="directory-loading" role="status">正在读取目录…</p> : visibleBrowser.error ? (
              <div className="directory-error" role="alert"><p>{visibleBrowser.error}</p><Button type="button" tone="secondary" onClick={() => browse(visibleBrowser.stack)}>重新读取</Button></div>
            ) : visibleBrowser.folders.length ? (
              visibleBrowser.folders.map((folder) => (
                <Button
                  type="button"
                  tone="secondary"
                  disabled={
                    busy ||
                    visibleBrowser.stack.some(
                      (entry) => String(entry.fid) === String(folder.fid),
                    )
                  }
                  key={folder.fid}
                  onClick={() =>
                    browse([
                      ...visibleBrowser.stack,
                      { fid: folder.fid, name: folder.name },
                    ])
                  }
                >
                  <Icon name="catalog" size={17} />
                  <span className="directory-folder-name">{folder.name}</span>
                  <Icon name="arrow" size={15} />
                </Button>
              ))
            ) : (
              <p className="muted">当前目录没有可浏览的子文件夹。</p>
            )}
          </div>
        </div>
          <div className="directory-dialog-actions">
            <span>选择后回填路径，再点击页面的“保存配置”。</span>
            <Button type="button" tone="secondary" onClick={closeBrowser}>取消</Button>
            <Button
              type="button"
              disabled={busy || visibleBrowser.loading || Boolean(visibleBrowser.error)}
              onClick={() => {
                setForm((value) => ({
                  ...value,
                  [`${drive}_account`]: accountName,
                  [`${drive}_save_path`]: path,
                }));
                closeBrowser();
              }}
            >
              选择当前目录
            </Button>
          </div>
        </DirectoryDialog>
      ) : null}
    </div>
  );
}

export function RemoteTasks({ tasks }) {
  return (
    <>
      <Notice>
        以下是 cloud-auto-save
        已有的远程任务配置摘要。它们不代表本地已提交、执行或转存成功。
      </Notice>
      {tasks.length ? (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>任务名称</th>
                <th>账号</th>
                <th>保存目录</th>
                <th>来源</th>
              </tr>
            </thead>
            <tbody>
              {tasks.map((task, index) => (
                <tr key={index}>
                  <td>{task.taskname || "未命名任务"}</td>
                  <td>{task.account_name || "未指定"}</td>
                  <td className="path-cell">{task.savepath || "未指定"}</td>
                  <td>远程配置</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty
          title="暂无远程任务配置"
          description="连接服务后，在这里查看发现的已有任务摘要。"
        />
      )}
    </>
  );
}
