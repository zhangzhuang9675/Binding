import React, { useEffect, useState } from "react";
import { useFeedbackError } from "./feedback";
import { api } from "./api";
import { readEngineConfig, saveEngineConfig } from "./engine-api";
import { DRIVE_NAMES, EngineModal, KEEP_SECRET } from "./engine-ui";
import { Button, Field, Notice } from "./ui";
import { driveName, RemoteAccounts, RemoteFolderPicker } from "./remote";

function findAccount(snapshot, remoteAccount) {
  const matches = (snapshot.config?.accounts || []).filter(
    (account) =>
      account.drive_type === remoteAccount.drive &&
      account.name === remoteAccount.account,
  );
  if (matches.length !== 1) {
    throw new Error("没有找到对应的网盘账号，请刷新账号列表后重试");
  }
  return matches[0];
}

function AccountEditModal({ account, adding = false, run, busy, onClose }) {
  const [snapshot, setSnapshot] = useState(null);
  const [name, setName] = useState(account?.account || "");
  const [driveType, setDriveType] = useState(account?.drive || "quark");
  const [cookie, setCookie] = useState("");
  const [cookieConfigured, setCookieConfigured] = useState(false);
  const [syncRootFid, setSyncRootFid] = useState(account?.sync_root_fid || "0");
  const [syncRootPath, setSyncRootPath] = useState(account?.sync_root_path || "/");
  const [folderPickerOpen, setFolderPickerOpen] = useState(false);
  const [error, setError] = useFeedbackError();

  useEffect(() => {
    let active = true;
    readEngineConfig()
      .then((value) => {
        if (!active) return;
        setSnapshot(value);
        if (!adding) {
          const current = findAccount(value, account);
          setName(current.name);
          setDriveType(current.drive_type);
          setCookieConfigured(current.cookie === KEEP_SECRET);
          setSyncRootFid(current.sync_root_fid || "0");
          setSyncRootPath(current.sync_root_path || "/");
        }
      })
      .catch((failure) => {
        if (active) setError(failure.message);
      });
    return () => {
      active = false;
    };
  }, [account, adding, setError]);

  async function save(event) {
    event.preventDefault();
    if (!snapshot) return;
    setError("");
    try {
      const current = adding ? null : findAccount(snapshot, account);
      const existingAccounts = snapshot.config.accounts || [];
      const accounts = adding
        ? [
            ...existingAccounts,
            {
              name: name.trim(),
              drive_type: driveType,
              cookie: cookie.trim(),
              sync_root_fid: syncRootFid || "0",
              sync_root_path: syncRootPath || "/",
              enabled: true,
              default: existingAccounts.every((item) => !item.default),
            },
          ]
        : existingAccounts.map((item) =>
            item === current
              ? {
                  ...item,
                  name: name.trim(),
                  cookie: cookie.trim() || item.cookie,
                  sync_root_fid: syncRootFid || "0",
                  sync_root_path: syncRootPath || "/",
                }
              : item,
          );
      if (adding && !cookie.trim()) {
        throw new Error("新增账号需要填写 Cookie");
      }
      const result = await run(
        () => saveEngineConfig({ accounts }, snapshot.revision),
        adding ? "网盘账号已添加" : "网盘账号已更新",
      );
      if (result) {
        const shouldResync = adding || account?.linked === true;
        if (shouldResync) {
          await run(
            () => api("remote/sync", { drive: driveType, account: name.trim() }),
            "已按新的同步起始目录重新排队",
          );
        }
        onClose();
      }
    } catch (failure) {
      setError(failure.message);
    }
  }

  return (
    <>
      <EngineModal title={adding ? "添加网盘账号" : `修改${driveName(account.drive)}账号`} onClose={onClose}>
      {error ? <p className="error-inline" role="alert">{error}</p> : null}
      <form className="stack-form" onSubmit={save}>
        <Field label="账号名称" hint={adding ? "名称需要唯一，保存后会自动发现仓库。" : "改名会同步更新转存任务中的账号引用。"}>
          <input
            required
            maxLength={100}
            value={name}
            onChange={(event) => setName(event.target.value)}
            disabled={!snapshot || busy}
          />
        </Field>
        <Field label="网盘类型">
          {adding ? (
            <select value={driveType} onChange={(event) => setDriveType(event.target.value)} disabled={!snapshot || busy}>
              {Object.entries(DRIVE_NAMES).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
            </select>
          ) : <input value={driveName(driveType)} readOnly />}
        </Field>
        <Field label="同步起始目录" hint={adding ? "账号保存后可选择从哪个网盘文件夹开始读取。" : "只读取此目录及其下级目录，默认为根目录。"}>
          <div className="engine-input-action">
            <input readOnly value={syncRootPath || "/"} placeholder="/" />
            <Button
              type="button"
              tone="secondary"
              disabled={adding || !snapshot || busy || account?.linked !== true}
              onClick={() => setFolderPickerOpen(true)}
            >
              浏览目录
            </Button>
          </div>
        </Field>
        <Field
          label="登录凭据 / Cookie"
          hint={adding ? "新增账号必须填写 Cookie。" : cookieConfigured ? "已保存。留空保留原值，填写新值即可替换。" : "填写新的 Cookie 可更新登录状态。"}
        >
          <input
            type="password"
            autoComplete="new-password"
            value={cookie}
            placeholder={cookieConfigured ? "已保存，输入新 Cookie 可替换" : "输入 Cookie"}
            onChange={(event) => setCookie(event.target.value)}
            disabled={!snapshot || busy}
          />
        </Field>
        <Notice>{adding ? "Cookie 仅用于保存到当前 Binding 配置，不会在页面回显。" : "已保存的 Cookie 不会回显。保存时留空会继续使用现有凭据。"}</Notice>
        <div className="engine-modal-footer">
          <Button type="button" tone="secondary" onClick={onClose}>取消</Button>
          <Button type="submit" disabled={!snapshot || busy || !name.trim() || (adding && !cookie.trim())}>{adding ? "添加账号" : "保存修改"}</Button>
        </div>
      </form>
      </EngineModal>
      {folderPickerOpen ? (
        <RemoteFolderPicker
          drive={driveType}
          account={account?.account || name.trim()}
          busy={busy}
          onClose={() => setFolderPickerOpen(false)}
          onSelect={({ fid, path }) => {
            setSyncRootFid(fid);
            setSyncRootPath(path);
          }}
        />
      ) : null}
    </>
  );
}

function AccountRemoveModal({ account, run, busy, onClose }) {
  async function remove() {
    const result = await run(async () => {
      const snapshot = await readEngineConfig();
      const current = findAccount(snapshot, account);
      const accounts = snapshot.config.accounts.filter((item) => item !== current);
      return saveEngineConfig({ accounts }, snapshot.revision);
    }, "网盘账号已删除，作品仓库正在刷新");
    if (result) onClose();
  }

  return (
    <EngineModal title="解除关联并删除账号" onClose={onClose}>
      <p>确定删除“{account.account}”吗？这会从 Binding 的同步账号配置中删除该账号。</p>
      <p className="muted">如果仍有转存任务使用此账号，删除会被拒绝。请先修改这些任务的账号。</p>
      <div className="engine-modal-footer">
        <Button type="button" tone="secondary" onClick={onClose}>取消</Button>
        <Button type="button" tone="danger" disabled={busy} onClick={remove}>确认删除</Button>
      </div>
    </EngineModal>
  );
}

export function DriveAccountsPage({ data, run, busy }) {
  const [editing, setEditing] = useState(null);
  const [removing, setRemoving] = useState(null);
  const [adding, setAdding] = useState(false);

  return (
    <>
      <RemoteAccounts
        data={data}
        run={run}
        busy={busy}
        onEdit={setEditing}
        onUnlink={setRemoving}
        onAdd={() => setAdding(true)}
      />
      {adding ? <AccountEditModal adding run={run} busy={busy} onClose={() => setAdding(false)} /> : null}
      {editing ? (
        <AccountEditModal
          account={editing}
          run={run}
          busy={busy}
          onClose={() => setEditing(null)}
        />
      ) : null}
      {removing ? (
        <AccountRemoveModal
          account={removing}
          run={run}
          busy={busy}
          onClose={() => setRemoving(null)}
        />
      ) : null}
    </>
  );
}
