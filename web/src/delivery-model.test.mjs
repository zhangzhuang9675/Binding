import test from "node:test";
import assert from "node:assert/strict";
import {currentTargets, expectedTargets, newOperationId, queueFilters, queueParams, queuePath, retryFeedback} from "./delivery-model.js";

const qq = {channel: "qq", name: "群甲", identifier: "10001", id: 1, enabled: true};
const xhs = {channel: "xiaohongshu", name: "群乙", id: 2, enabled: true};

test("updates never expand a selection or carry it across identity changes", () => {
  assert.deepEqual(currentTargets([], [qq, xhs]), []);
  assert.deepEqual(currentTargets([qq], [xhs, qq]), [qq]);
  assert.deepEqual(currentTargets([qq, xhs], [{...qq, identifier: "10002"}, {...xhs, name: "群丙"}]), []);
  assert.deepEqual(currentTargets([qq, xhs], [{...qq, enabled: false}]), []);
  assert.deepEqual(expectedTargets([qq, xhs]), {1: ["qq", "群甲", "10001"], 2: ["xiaohongshu", "群乙", ""]});
});

test("links preserve only valid queue statuses and positive job ids", () => {
  assert.deepEqual(queueFilters(new URLSearchParams("id=4&status=unknown")), {id: "4", status: "unknown"});
  assert.deepEqual(queueFilters(new URLSearchParams("id=-1&status=constructor")), {id: "", status: "all"});
  assert.equal(queuePath("failed"), "#delivery/queue?status=failed");
  assert.equal(queuePath("all"), "#delivery/queue");
  const path = queueParams({page: 1, statusFilter: "all", channelFilter: "qq", query: " a&b ", jobId: 12});
  assert.equal(path, "delivery?page=1&page_size=50&id=12&channel=qq&q=a%26b");
});

test("a cancelled or uncertain retry never shows a success toast", () => {
  assert.equal(retryFeedback({status: "pending"}).error, false);
  for (const status of ["unknown", "cancelled", "sent"]) assert.equal(retryFeedback({status}).error, true);
});

test("LAN clients without randomUUID get a stable length operation key", () => {
  assert.equal(newOperationId({getRandomValues: bytes => bytes.fill(5)}), "05".repeat(16));
});
