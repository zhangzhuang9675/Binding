import test from "node:test";
import assert from "node:assert/strict";
import {deriveAttention, deriveOverviewStats, deriveReadState, deriveSetupSteps} from "./overview-model.js";

test("derives first-use steps from existing state fields", () => {
  const steps = deriveSetupSteps({engine: {bundled: true}, remote: {accounts: [{enabled: true, linked: true, status: "complete"}]}, groups: []}, {resources: {total: 0}});
  assert.equal(steps[0].done, true);
  assert.equal(steps[1].done, false);
  assert.equal(steps[0].path, "catalog/accounts");
});

test("merges backend attention with legacy summary fields and sorts priority", () => {
  const attention = deriveAttention({sender_agent: {paired: false}, attention: [{title: "后端阻断", path: "groups/connections", severity: "blocker"}]}, {
    attention: [{title: "提示", path: "resources/register", tone: "info"}],
    jobs: [{status: "failed"}, {status: "unknown"}],
  });
  assert.deepEqual(attention.map(item => item.tone), ["bad", "bad", "bad", "info"]);
  assert.equal(attention[0].path, "groups/connections");
});

test("reads attention and summary from the top-level state response", () => {
  const attention = deriveAttention({
    summary: {jobs: [{status: "unknown"}]},
    attention: [{title: "需要登录", path: "settings", severity: "blocker"}],
  }, {});
  assert.equal(attention[0].title, "需要登录");
  assert.equal(attention[0].tone, "bad");
  assert.equal(attention[1].title, "1 条消息结果待核对");
});

test("shows the persisted transfer failure reason in the overview", () => {
  const attention = deriveAttention({
    attention: [{domain: "transfer", code: "engine_failed", title: "转存执行失败",
      path: "transfer/tasks", severity: "bad", message: "来源链接已失效"}],
  }, {});
  assert.equal(attention[0].path, "transfer/tasks");
  assert.equal(attention[0].title, "转存执行失败");
  assert.equal(attention[0].hint, "来源链接已失效");
});

test("keeps an actionable recovery instruction for attention items", () => {
  const attention = deriveAttention({
    attention: [{title: "消息发送失败", path: "delivery/queue", severity: "bad", action: "retry"}],
  }, {});
  assert.equal(attention[0].action, "retry");
  assert.equal(attention[0].actionLabel, "重试任务");
});

test("handles loading, partial failure, offline and ready states", () => {
  assert.equal(deriveReadState({loading: true}), "loading");
  assert.equal(deriveReadState({loading: false, errors: ["a"]}), "partial");
  assert.equal(deriveReadState({loading: false, errors: ["a", "b", "c"]}), "error");
  assert.equal(deriveReadState({loading: false, senderAgent: {paired: true, online: false}}), "offline");
  assert.equal(deriveReadState({loading: false, updatedAt: "now"}), "ready");
});

test("keeps metric values unavailable until their source has loaded", () => {
  const stats = deriveOverviewStats({}, []);
  assert.equal(stats[0][1], undefined);
  assert.equal(stats[1][1], null);
  assert.equal(stats[2][1], null);
});

test("counts queue issues once, sends operators to matching filters and trusts empty refreshes", () => {
  const data = {attention: [{domain: "delivery", code: "unknown", title: "待处理", path: "delivery/queue"}]};
  const summary = {jobs: {counts: {unknown: 3, failed: 10, pending: 4}}};
  const items = deriveAttention(data, summary);
  assert.equal(items.length, 3);
  assert.equal(items[0].path, "delivery/queue?status=unknown");
  assert.equal(items[0].action, "reconcile");
  assert.equal(items[1].path, "delivery/queue?status=failed");
  assert.equal(items[2].action, "reconnect");
  assert.equal(deriveOverviewStats(summary, items)[2][1], 4);
  assert.equal(deriveOverviewStats(summary, items)[3][2], items[0].path);
  assert.deepEqual(deriveAttention(data, {jobs: {counts: {}}}), []);
});

test("keeps distinct works and runs even when their labels match", () => {
  const items = deriveAttention({attention: [
    ...["a&b", "a"].map(work_key => ({domain: "notification", title: "核对", work_key})),
    ...[1, 2].map(id => ({domain: "transfer", title: "检查", path: "transfer/tasks", id})),
  ]});
  assert.equal(items.length, 4);
  assert.equal(items[0].path, "updates/settings?work_key=a%26b");
});
