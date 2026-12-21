import test from "node:test";
import assert from "node:assert/strict";
import { deriveWorkDetail } from "./work-detail-model.js";

test("normalizes a work association into compact detail sections", () => {
  const detail = deriveWorkDetail({
    formal_title: "示例剧",
    resources: [{ id: 7, title: "示例剧", year: 2026, season: 1, description: "连载中" }],
    folders: [{ drive: "baidu", account: "百度账号", path: "/影视/示例剧" }],
    shares: [{ drive: "baidu", url: "https://pan.baidu.com/s/example" }],
    followups: [{ id: 3, drive: "baidu", account: "百度账号", path: "/影视/示例剧", episodes: [1, 2], total_episodes: 12, status: "active", last_checked: "2026-11-11T08:00:00Z" }],
    notifications: {
      subscriptions: [{ work_key: "work:example", enabled: true, group_ids: [4], status: "waiting_update" }],
      batches: [{ id: 8, episodes: [1], status: "sent", created_at: "2026-11-11T08:00:00Z", jobs: [{ target_name: "123", status: "sent" }] }],
    },
  }, { groups: [{ id: 4, name: "123", channel: "qq", enabled: true }] });

  assert.equal(detail.title, "示例剧");
  assert.deepEqual(detail.identity, { season: 1 });
  assert.equal(detail.progress[0].drive, "baidu");
  assert.deepEqual(detail.progress[0].episodes, [1, 2]);
  assert.equal(detail.shares[0].url, "https://pan.baidu.com/s/example");
  assert.equal(detail.notification.enabled, true);
  assert.equal(detail.notification.groups[0].name, "123");
  assert.equal(detail.latestBatch.status, "sent");
  assert.deepEqual(detail.issues, []);
});

test("reports the next actionable problem without treating missing data as success", () => {
  const detail = deriveWorkDetail({
    work_key: "work:missing",
    resources: [],
    tasks: [{ drive: "quark", needs_review: true, name: "旧任务" }],
    folders: [],
    followups: [],
    notifications: { subscriptions: [], batches: [] },
    shares: [],
  }, { groups: [] });

  assert.equal(detail.title, "未找到正式片名");
  assert.equal(detail.issues[0].code, "resource_missing");
  assert.equal(detail.issues.some(issue => issue.code === "task_review"), true);
  assert.equal(detail.notification.enabled, false);
});

test("does not expose internal task payloads in the compact model", () => {
  const detail = deriveWorkDetail({
    formal_title: "安全测试",
    resources: [{ id: 1, title: "安全测试", year: 2026, season: 1 }],
    tasks: [{ task_key: "secret-task", cookie: "secret-cookie", token: "secret-token", name: "任务" }],
    notifications: { subscriptions: [], batches: [] },
  }, { groups: [] });
  const serialized = JSON.stringify(detail);
  assert.equal(serialized.includes("secret-cookie"), false);
  assert.equal(serialized.includes("secret-token"), false);
  assert.equal(serialized.includes("secret-task"), false);
});

test("uses checked progress and keeps unread directories unknown", () => {
  const detail = deriveWorkDetail({
    formal_title: "示例剧", identity: { season: 2, year: 2026 },
    resources: [{ id: 1, title: "示例剧" }],
    progress: [
      { drive: "baidu", account: "B", path: "/B", episodes: [1, 2], baseline_ready: true, status: "active" },
      { drive: "quark", account: "Q", path: "/Q", episodes: null, baseline_ready: false, status: "untracked" },
    ],
    notifications: { subscriptions: [{ enabled: true, group_ids: [999] }], batches: [] },
  }, { groups: [] });
  assert.equal(detail.progress[0].drive_name, "百度网盘");
  assert.equal(detail.progress[1].episodes, null);
  assert.deepEqual(detail.identity, { season: 2 });
  assert.equal(detail.notification.groups[0].missing, true);
});

test("keeps shares tied to an exact destination and does not borrow a same-drive link", () => {
  const detail = deriveWorkDetail({
    formal_title: "双目录作品", resources: [{ id: 1, title: "双目录作品" }],
    progress: [{ drive: "quark", account: "Q", path: "/A" }, { drive: "quark", account: "Q", path: "/B" }],
    shares: [{ drive: "quark", account: "Q", path: "/A", url: "https://pan.quark.cn/s/own-a" }],
  });
  assert.equal(detail.progress[0].share?.url, "https://pan.quark.cn/s/own-a");
  assert.equal(detail.progress[1].share, null);
});

test("selects the requested registration and never falls back to another one", () => {
  const association = { resources: [{id: 1, title: "资料一"}, {id: 2, title: "资料二"}] };
  assert.equal(deriveWorkDetail(association, {}, "2").resource.id, 2);
  const missing = deriveWorkDetail(association, {}, "3");
  assert.equal(missing.resource, null);
  assert.equal(missing.issues[0].code, "resource_missing");
});

test("uses an exact verified notification proof without creating or borrowing a share", () => {
  const detail = deriveWorkDetail({
    formal_title: "通知作品", resources: [{id: 1, title: "通知作品"}],
    progress: [{drive: "quark", account: "Q", path: "/A"}, {drive: "quark", account: "Q", path: "/B"}],
    shares: [], notifications: {subscriptions: [{enabled: true, drives: [
      {drive: "quark", account: "Q", path: "/A", state: "verified", url: "https://pan.quark.cn/s/own-proof"},
      {drive: "quark", account: "Q", path: "/B", state: "unavailable", url: "https://pan.quark.cn/s/not-verified"},
    ]}]},
  });
  assert.equal(detail.progress[0].share?.url, "https://pan.quark.cn/s/own-proof");
  assert.equal(detail.progress[0].share?.source, "notification_proof");
  assert.equal(detail.flow[3].text, "1 个网盘有验证记录");
  assert.equal(detail.progress[1].share, null);
});

test("offers group setup for a registered work without requiring a separate followup", () => {
  const detail = deriveWorkDetail({
    resources: [{id: 1, title: "有任务无追更"}], tasks: [{drive: "quark", account: "Q", save_path: "/A"}],
    progress: [{drive: "quark", account: "Q", path: "/A", status: "untracked"}], followups: [],
  });
  assert.equal(detail.issues.some(issue => issue.code === "followup_missing"), false);
  assert.equal(detail.issues.find(issue => issue.code === "notification_disabled")?.action, "updates/settings");
});

test("keeps source health and destination snapshot evidence visible", () => {
  const detail = deriveWorkDetail({
    formal_title: "核对作品",
    resources: [{ id: 4, title: "核对作品" }],
    progress: [{
      drive: "quark", account: "Q", path: "/核对作品", episodes: [1], status: "active",
      source_health: { status: "auth_required", last_error: "账号身份发生变化" },
      source_repairs: [{ id: 3, status: "searching" }],
      destination_snapshot: { complete: true, latest_episode: 1, observed_at: "2026-11-15T00:00:00Z" },
    }],
    notifications: { subscriptions: [], batches: [] },
  });
  assert.equal(detail.progress[0].source_health.status, "auth_required");
  assert.equal(detail.progress[0].source_repairs[0].status, "searching");
  assert.equal(detail.progress[0].destination_snapshot.latest_episode, 1);
  assert.equal(detail.issues.some(issue => issue.code === "source_health"), true);
});

test("retains unresolved results from earlier batches and prioritizes verification", () => {
  const detail = deriveWorkDetail({notifications: {batches: [
    {jobs: [{id: 20, status: "failed"}]}, {jobs: [{id: 17, status: "unknown"}]},
  ]}});
  const issue = detail.issues.find(item => item.code === "delivery_issue");
  assert.equal(issue.jobId, 17);
  assert.equal(issue.status, "unknown");
});

test("workflow separates linked tasks and cached URLs from verified shares and confirmed sends", () => {
  const detail = deriveWorkDetail({
    tasks: [{needs_review: true}], shares: [{drive: "quark", url: "https://example.invalid"}],
    notifications: {batches: [{jobs: [{status: "unknown"}, {status: "sent"}]}]},
  });
  assert.equal(detail.flow[1].text, "待核对");
  assert.equal(detail.flow[3].text, "暂无通知验证记录");
  assert.equal(detail.flow[4].text, "已发送 1 / 2");
});
