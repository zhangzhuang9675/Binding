import React, { useState } from "react";
import { api } from "./api";
import { Button, Empty, Field, Icon, Notice, Panel } from "./ui";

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

export function RemoteAccounts({ data, run, busy }) {
  const accounts = data.remote?.accounts || [];
  const linked = accounts.filter((a) => usableAccount(a, accounts));
  return (
    <Panel
      title="自动关联的网盘仓库"
      description="连接后发现账号，首次发现的已启用账号会自动关联并递归同步目录"
      action={
        <div className="inline-actions">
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
                </div>
                <p className="remote-progress" role="status">
                  已扫描 {account.scanned ?? 0} 个目录 · 访问状态{" "}
                  {account.accessible ? "已验证" : "未验证"} · 已收录{" "}
                  {account.folders ?? 0} · 待扫描 {account.pending ?? 0}
                </p>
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
                  <Button
                    type="button"
                    tone="secondary"
                    disabled={busy || (!account.linked && !accessible)}
                    onClick={() =>
                      run(
                        () =>
                          api("remote/link", {
                            drive: account.drive,
                            account: account.account,
                            linked: !account.linked,
                          }),
                        account.linked
                          ? "已解除关联，缓存从当前仓库隐藏"
                          : "账号已关联",
                      )
                    }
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
          description="在基础配置中填写服务地址与令牌，点击「保存并连接」。账号凭据继续由转存服务管理。"
        />
      )}
      <Notice>
        目录扫描只读取网盘内容。停用、移除或解除关联的账号不参与当前仓库；部分同步或失败会保留历史缓存，请结合账号状态判断清单完整性。
      </Notice>
    </Panel>
  );
}

export function DriveDirectory({ drive, accounts, form, setForm, run, busy }) {
  const [browser, setBrowser] = useState(null);
  const accountName = form[`${drive}_account`] || "";
  const selected = accounts.find(
    (a) =>
      a.drive === drive &&
      a.account === accountName &&
      usableAccount(a, accounts),
  );
  async function browse(stack) {
    const requestedAccount = accountName;
    const result = await run(
      () =>
        api("remote/directory", {
          drive,
          account: requestedAccount,
          fid: stack[stack.length - 1].fid,
        }),
      "",
    );
    if (result)
      setBrowser({
        account: requestedAccount,
        stack,
        folders: result.folders || [],
        complete: result.complete,
      });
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
              setBrowser(null);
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
        <div className="directory-browser">
          <div className="directory-breadcrumbs" aria-label="目录路径">
            {visibleBrowser.stack.map((entry, index) => (
              <Button
                type="button"
                tone="text"
                disabled={busy}
                key={`${entry.fid}:${index}`}
                onClick={() => browse(visibleBrowser.stack.slice(0, index + 1))}
              >
                {entry.name}
                {index < visibleBrowser.stack.length - 1 ? " /" : ""}
              </Button>
            ))}
          </div>
          <p className="directory-path">{path}</p>
          {visibleBrowser.complete === false ? (
            <Notice>
              此目录列表可能不完整，尚未显示的目录不能据此判断不存在。
            </Notice>
          ) : null}
          <div className="directory-list">
            {visibleBrowser.folders.length ? (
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
                  {folder.name}
                  <Icon name="arrow" size={15} />
                </Button>
              ))
            ) : (
              <p className="muted">当前目录没有可浏览的子文件夹。</p>
            )}
          </div>
          <div className="inline-actions">
            <Button
              type="button"
              disabled={busy}
              onClick={() => {
                setForm((value) => ({
                  ...value,
                  [`${drive}_account`]: accountName,
                  [`${drive}_save_path`]: path,
                }));
                setBrowser(null);
              }}
            >
              选择当前目录
            </Button>
            <Button
              type="button"
              tone="text"
              disabled={busy}
              onClick={() => setBrowser(null)}
            >
              关闭
            </Button>
          </div>
        </div>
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
