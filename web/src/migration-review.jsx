import React, { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "./api";
import { Button, Empty, Notice, Panel } from "./ui";

const DRIVE_NAMES = { baidu: "百度网盘", quark: "夸克网盘" };
const STATUS_NAMES = {
  linked: "已关联",
  suggested: "建议关联",
  needs_review: "需要核对",
  unmatched: "未找到",
};

function driveName(value) {
  return DRIVE_NAMES[value] || value || "未识别网盘";
}

function statusName(value) {
  return STATUS_NAMES[value] || value || "待核对";
}

function candidateIdentity(candidate) {
  return String(candidate?.resource_id ?? candidate?.id ?? candidate?.work_key ?? "");
}

function taskIdentity(task) {
  return `${task?.task_key || ""}:${task?.task_index ?? task?.index ?? ""}`;
}

function normalize(value) {
  if (!value || typeof value !== "object") return [];
  const items = Array.isArray(value) ? value : value.items || value.tasks;
  return Array.isArray(items) ? items : [];
}

function MigrationTask({ task, busy, onConfirm }) {
  const candidates = Array.isArray(task.candidates)
    ? task.candidates
    : Array.isArray(task.associations)
      ? task.associations
      : [];
  const directoryCandidates = Array.isArray(task.directory_candidates) ? task.directory_candidates : [];
  const linked = task.linked || (task.status === "linked" ? candidates[0] : null);
  const [selected, setSelected] = useState(() => candidateIdentity(linked));
  const selectedCandidate = candidates.find((candidate) => candidateIdentity(candidate) === selected);
  const confirmable = Boolean(selectedCandidate && task.status !== "linked");
  const taskKey = task.task_key || "";
  const taskIndex = task.task_index ?? task.index;

  useEffect(() => {
    setSelected(candidateIdentity(linked));
  }, [task.task_key, task.task_index, task.status, candidateIdentity(linked)]);

  return (
    <article className="migration-task-card">
      <div className="migration-task-head">
        <div>
          <h3>{task.name || task.task_name || `任务 #${taskIndex ?? "?"}`}</h3>
          <p>{driveName(task.drive)} · {task.account || "未指定账号"}</p>
        </div>
        <span className={`status ${task.status === "linked" ? "good" : task.status === "unmatched" ? "bad" : ""}`}>
          {statusName(task.status)}
        </span>
      </div>
      <dl className="migration-task-facts">
        <div><dt>保存目录</dt><dd>{task.save_path || task.path || "未指定"}</dd></div>
        <div><dt>任务标识</dt><dd>{taskKey || `索引 ${taskIndex ?? "?"}`}</dd></div>
      </dl>
      {task.source_url ? (
        <details className="migration-task-source">
          <summary>查看转存来源</summary>
          <a href={task.source_url} target="_blank" rel="noreferrer">{task.source_url}</a>
        </details>
      ) : null}
      {task.reason || task.status_reason ? <p className={`migration-task-reason ${task.status === "unmatched" ? "error-inline" : "muted"}`}>{task.reason || task.status_reason}</p> : null}
      {task.status === "linked" && linked ? (
        <div className="migration-linked-result">
          <strong>已关联作品</strong>
          <span>{linked.display_title || linked.title || linked.work_key || "已登记作品"}</span>
          {linked.work_key ? <a href={`#resources/detail?work_key=${encodeURIComponent(linked.work_key)}&resource_id=${encodeURIComponent(linked.resource_id || "")}`}>查看作品详情 →</a> : null}
        </div>
      ) : candidates.length ? (
        <div className="migration-candidates">
          <div className="migration-candidates-head">
            <strong>{task.status === "suggested" ? "系统找到一个建议关联" : "请选择要关联的作品"}</strong>
            <small>{task.status === "suggested" ? "仍需点击确认才会写入关系" : "相近片名不会自动关联"}</small>
          </div>
          {candidates.map((candidate) => {
            const id = candidateIdentity(candidate);
            return (
              <label className="migration-candidate" key={id}>
                <input type="radio" name={`migration-${taskIdentity(task)}`} checked={selected === id} onChange={() => setSelected(id)} disabled={busy} />
                <span>
                  <strong>{candidate.display_title || candidate.title || "未命名作品"}</strong>
                  <small>{[candidate.year, candidate.season ? `第 ${candidate.season} 季` : "", candidate.reason || candidate.match_reason].filter(Boolean).join(" · ")}</small>
                </span>
              </label>
            );
          })}
          <Button
            type="button"
            disabled={busy || !confirmable || taskIndex == null || !taskKey}
            onClick={() => onConfirm({
              task_index: taskIndex,
              task_key: taskKey,
              resource_id: selectedCandidate.resource_id ?? selectedCandidate.id,
            })}
          >
            确认关联
          </Button>
        </div>
      ) : directoryCandidates.length ? (
        <div className="migration-directory-candidates">
          <strong>已找到目标目录，等待作品登记确认</strong>
          <small>系统只按任务名称和精确保存目录生成建议，不会自动创建作品或任务关联。</small>
          {directoryCandidates.map((candidate) => (
            <div className="migration-directory-candidate" key={`${candidate.drive}:${candidate.account}:${candidate.folder_id}`}>
              <span><strong>{candidate.suggested_title || "待填写正式片名"}</strong><small>{driveName(candidate.drive)} · {candidate.account} · {candidate.path}</small></span>
              <span className="status">待确认</span>
            </div>
          ))}
          <a className="button text" href="#catalog/inventory">去作品仓库登记正式片名 →</a>
        </div>
      ) : (
        <div className="migration-no-candidate">当前没有可以安全关联的作品。请先登记作品并核对网盘来源、账号和保存目录。</div>
      )}
    </article>
  );
}

export function MigrationReview({ run, busy }) {
  const [items, setItems] = useState([]);
  const [summary, setSummary] = useState(null);
  const [filter, setFilter] = useState("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const result = await api("migration-associations");
      const nextItems = normalize(result);
      setItems(nextItems);
      const nextSummary = result && typeof result === "object" && !Array.isArray(result) ? result.summary || result.counts || null : null;
      setSummary(nextSummary ? {...nextSummary, total: nextSummary.total ?? nextItems.length} : null);
      setError(result?.status === "unavailable" ? (result.message || "当前转存任务暂时无法读取") : "");
    } catch (failure) {
      setError(failure.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { reload(); }, [reload]);

  async function confirm(payload) {
    const result = await run(() => api("migration-associations/confirm", payload), "已确认迁移关联");
    if (result) await reload();
  }

  const visible = useMemo(() => filter === "all" ? items : items.filter((item) => item.status === filter), [items, filter]);
  const counts = summary || items.reduce((result, item) => {
    result[item.status] = (result[item.status] || 0) + 1;
    result.total = (result.total || 0) + 1;
    return result;
  }, {});

  return (
    <Panel
      title="迁移后的业务关系核对"
      description="只读取当前内置转存任务和 Binding 已登记作品；确认后才写入作品与任务关系。"
      action={<Button type="button" tone="secondary" disabled={busy || loading} onClick={reload}>刷新核对</Button>}
    >
      <Notice>
        迁移工具只复制旧项目的引擎配置和数据文件。这里不会复制 Cookie、令牌或浏览器资料，也不会因为片名相近而自动绑定；“建议关联”仍需管理员明确确认。
      </Notice>
      {error ? <div className="migration-error" role="alert">{error} <Button type="button" tone="text" onClick={reload}>重新读取</Button></div> : null}
      <div className="migration-summary" aria-label="迁移核对状态">
        {[['all', '全部', counts.total], ['suggested', '建议关联', counts.suggested], ['needs_review', '需要核对', counts.needs_review], ['unmatched', '未找到', counts.unmatched], ['linked', '已关联', counts.linked]].map(([value, label, count]) => (
          <button type="button" key={value} className={filter === value ? "active" : ""} aria-pressed={filter === value} onClick={() => setFilter(value)}>{label} {count || 0}</button>
        ))}
      </div>
      {loading ? <p className="muted">正在读取当前转存任务和作品关联…</p> : visible.length ? (
        <div className="migration-task-list">
          {visible.map((task) => <MigrationTask key={taskIdentity(task)} task={task} busy={busy || loading} onConfirm={confirm} />)}
        </div>
      ) : (
        <Empty icon="history" title={items.length ? "没有符合筛选条件的任务" : "没有待核对的迁移任务"} description={items.length ? "切换上方状态筛选查看其他任务。" : "连接内置引擎并登记作品后，已有任务会在这里显示。"} />
      )}
      <p className="table-footnote">确认只写入 Binding 自己的关联表，不修改 cloud-auto-save 任务配置，也不会启动转存或发送群消息。</p>
    </Panel>
  );
}
