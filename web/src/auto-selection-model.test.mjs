import test from "node:test";
import assert from "node:assert/strict";
import {
  mergeSelectionSnapshot,
  selectionConfigPayload,
  selectionPrefillRequest,
  selectionStatus,
} from "./auto-selection-model.js";

test("selection configuration enforces a daily limit, time and supported media types", () => {
  assert.deepEqual(selectionConfigPayload({enabled: true, daily_limit: "2", run_time: "08:35", kinds: ["tv", "movie", "tv"]}), {
    enabled: true, daily_limit: 2, run_time: "08:35", kinds: ["movie", "tv"],
  });
  for (const daily_limit of ["", 0, 11, "1.5", "not a number"]) {
    assert.throws(() => selectionConfigPayload({daily_limit, run_time: "09:00", kinds: ["tv"]}), /1.*10/);
  }
  assert.throws(() => selectionConfigPayload({daily_limit: 1, run_time: "24:00", kinds: ["tv"]}), /时间/);
  assert.throws(() => selectionConfigPayload({daily_limit: 1, run_time: "09:00", kinds: []}), /电影.*电视剧/);
});

test("polling updates results without overwriting an unsaved selection configuration", () => {
  const snapshot = {settings: {enabled: true, daily_limit: 1, run_time: "09:00", kinds: ["movie", "tv"]}, status: {running: true}, items: [{id: 4, title: "新作"}], runs: []};
  const dirty = {draft: {enabled: false, daily_limit: "3", run_time: "10:10", kinds: ["tv"]}, dirty: true};
  const refreshed = mergeSelectionSnapshot(dirty, snapshot);
  assert.deepEqual(refreshed.draft, dirty.draft);
  assert.equal(refreshed.dirty, true);
  assert.equal(refreshed.data.status.running, true);
  assert.equal(refreshed.data.items[0].id, 4);
  const clean = mergeSelectionSnapshot({...dirty, dirty: false}, snapshot);
  assert.equal(clean.draft.daily_limit, 1);
  assert.equal(clean.draft.enabled, true);
});

test("prefill requires a pending item and explicit retained candidate evidence", () => {
  const item = {id: 7, status: "pending", candidate_ids: [12, 13], candidates: [{id: 12, source_id: "one"}, {id: 13, source_id: "two"}]};
  assert.deepEqual(selectionPrefillRequest(item, "13"), {path: "auto-selection/prefill", body: {id: 7, candidate_id: 13}});
  assert.throws(() => selectionPrefillRequest(item, ""), /选择.*候选/);
  assert.throws(() => selectionPrefillRequest(item, 99), /候选.*变化/);
  assert.throws(() => selectionPrefillRequest({...item, status: "ignored"}, 12), /待核对/);
  assert.throws(() => selectionPrefillRequest({...item, candidates: [{id: 13}]}, 12), /候选.*变化/);
});

test("missing or unsuccessful outcomes never appear as successful selections", () => {
  for (const status of ["error", "partial", "blocked", "failed", "interrupted", "no_result", "unsupported"]) {
    assert.equal(selectionStatus(status).problem, true, status);
    assert.notEqual(selectionStatus(status).label, "待核对");
  }
  assert.deepEqual(selectionStatus("pending"), {label: "待核对", problem: false});
  assert.deepEqual(selectionStatus("cancelled"), {label: "已取消", problem: false});
  assert.equal(selectionStatus("unknown-future-status").label, "待检查");
});
