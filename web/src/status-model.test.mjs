import test from "node:test";
import assert from "node:assert/strict";
import {statusAction, statusIsProblem, statusLabel, statusMeta, statusTone} from "./status-model.js";

test("returns shared metadata for common statuses", () => {
  assert.deepEqual(statusMeta("sent"), {label: "已发送", tone: "good", problem: false, action: "none"});
  assert.equal(statusLabel("failed"), "失败");
  assert.equal(statusTone("failed"), "bad");
  assert.equal(statusIsProblem("failed"), true);
  assert.equal(statusAction("failed"), "retry");
});

test("supports domain-specific status wording and actions", () => {
  assert.deepEqual(statusMeta("pending", "selection"), {label: "待核对", tone: "neutral", problem: false, action: "review"});
  assert.deepEqual(statusMeta("pending", "delivery"), {label: "等待结果", tone: "neutral", problem: false, action: "none"});
  assert.equal(statusMeta("timeout", "delivery").action, "reconcile");
  assert.equal(statusMeta("available", "source").tone, "good");
});

test("falls back safely for missing and future statuses", () => {
  assert.deepEqual(statusMeta("future_status"), {label: "待检查", tone: "warning", problem: true, action: "inspect"});
  assert.equal(statusLabel(null), "待检查");
  assert.equal(statusIsProblem(undefined), true);
});

test("does not expose mutable shared metadata", () => {
  const first = statusMeta("sent");
  first.label = "改写";
  assert.equal(statusLabel("sent"), "已发送");
});

test("keeps engine run statuses canonical for shared status badges", () => {
  assert.equal(statusLabel("success"), "已结束");
  assert.equal(statusTone("partial_failed"), "warning");
  assert.equal(statusAction("unknown"), "reconcile");
});
