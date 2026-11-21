import test from "node:test";
import assert from "node:assert/strict";
import {
  candidateDrives,
  candidateKey,
  candidateReadRequest,
  readableCandidateSource,
  filterCandidates,
  mergeCandidates,
  normalizeAssociation,
  normalizeCandidate,
  normalizeSourceStatuses,
  searchDiscovery,
} from "./discovery-model.js";

test("service candidates use retained enabled source evidence without matching share and service hosts", () => {
  const candidate = {id: 12, source_id: "removed", url: "https://pan.quark.cn/s/example", sources: [{source_id: "service"}]};
  const source = {id: "service", kind: "pansou", url: "http://localhost:8888", enabled: true};
  assert.equal(readableCandidateSource(candidate, [source]), "service");
  assert.equal(readableCandidateSource(candidate, [{...source, enabled: false}]), "");
  assert.equal(readableCandidateSource(candidate, [{...source, id: "unrelated"}]), "");
  assert.deepEqual(candidateReadRequest(candidate, [source]), {path: "resources/candidates/prefill", body: {id: 12}});
  assert.equal(candidateReadRequest({...candidate, id: null}, [source]), null);
});

test("web and Telegram candidates keep the configured detail-reading route", () => {
  for (const [kind, sourceUrl, url] of [["html", "https://example.test/", "https://example.test/post"], ["rss", "https://example.test/rss", "https://example.test/post"], ["telegram", "https://t.me/s/sample", "https://t.me/sample/123"]]) {
    assert.deepEqual(candidateReadRequest({id: 3, source_id: kind, url}, [{id: kind, kind, url: sourceUrl, enabled: true}]), {path: "resources/inspect", body: {source_id: kind, url}});
  }
});

test("reads a persisted candidate through enabled same-origin evidence after primary source removal", () => {
  const candidate = normalizeCandidate({source_id:"old", url:"https://example.test/post", sources:[{source_id:"new",source_url:"https://example.test/post"}]});
  const sources = [{id:"old",url:"https://example.test/",enabled:false}, {id:"new",url:"https://example.test/feed",enabled:true}];
  assert.equal(readableCandidateSource(candidate, sources), "new");
  assert.equal(readableCandidateSource(candidate, [{id:"new",url:"https://changed.test/",enabled:true}]), "");
  assert.equal(readableCandidateSource(candidate, []), "");
});

test("reads candidates through only the hostname aliases accepted by the backend", () => {
  const readable = (sourceUrl, candidateUrl) => readableCandidateSource(
    {source_id:"source", url:candidateUrl}, [{id:"source",url:sourceUrl,enabled:true}],
  );
  assert.equal(readable("https://www.example.test/", "https://example.test/post"), "source");
  assert.equal(readable("https://example.test/", "https://www.example.test/post"), "source");
  assert.equal(readable("https://www.sub.example.test/", "https://sub.example.test/post"), "source");
  assert.equal(readable("https://sub.example.test/", "https://www.sub.example.test/post"), "");
  assert.equal(readable("https://example.test:443/", "https://example.test/post"), "source");
  assert.equal(readable("https://example.test/", "https://other.example.test/post"), "");
  assert.equal(readable("https://example.test/", "http://example.test/post"), "");
  assert.equal(readable("http://example.test/", "https://example.test/post"), "");
  assert.equal(readable("https://example.test/", "https://example.test:8443/post"), "");
  assert.equal(readable("https://example.test/", "https://user:secret@example.test/post"), "");
});

test("candidate identity removes tracking parameters but preserves meaningful query values", () => {
  const first = { id: 18, url: "https://example.test/post?id=7&utm_source=rss&fbclid=abc" };
  const second = { url: "https://example.test/post?utm_campaign=one&id=7" };
  assert.equal(candidateKey(first), "id:18");
  assert.equal(candidateKey(second), "url:https://example.test/post?id=7");
  assert.equal(candidateKey({ url: "https://example.test/post?id=7&utm_medium=mail" }), candidateKey(second));
});

test("merges pages by stable candidate key and retains distinct source evidence", () => {
  const first = normalizeCandidate({
    url: "https://example.test/post?id=7&utm_source=a",
    title: "示例剧",
    source_id: "a",
    source_name: "来源 A",
    cloud_links: ["https://pan.example/a"],
  });
  const second = normalizeCandidate({
    url: "https://example.test/post?id=7&utm_source=b",
    title: "示例剧",
    source_id: "b",
    source_name: "来源 B",
    tags: ["1080p"],
  });
  const merged = mergeCandidates([first], [second]);
  assert.equal(merged.length, 1);
  assert.deepEqual(merged[0].sourceEvidence.map(row => row.source_id), ["a", "b"]);
  assert.deepEqual(merged[0].cloud_links, ["https://pan.example/a"]);
  assert.deepEqual(merged[0].tags, ["1080p"]);
});

test("filters persisted candidates without changing their identity", () => {
  const items = [
    normalizeCandidate({ id: 1, title: "示例剧", drive: "baidu", status: "new" }),
    normalizeCandidate({ id: 2, title: "另一部", drive: "quark", status: "ignored" }),
    normalizeCandidate({ id: 3, title: "示例剧 2", drive: "baidu", status: "registered" }),
  ];
  assert.deepEqual(filterCandidates(items, { search: "示例", drive: "baidu", status: "new" }).map(row => row.id), [1]);
  assert.deepEqual(filterCandidates(items, { search: "", drive: "all", status: "all" }).map(row => row.id), [1, 2, 3]);
  assert.deepEqual(filterCandidates(items, { search: "另一", drive: "all", status: "all" }).map(row => row.id), [2]);
});

test("filters candidates by directly transferable drives while preserving other clues", () => {
  const items = [
    normalizeCandidate({id: 1, cloud_links: ["https://pan.baidu.com/s/one"]}),
    normalizeCandidate({id: 2, cloud_links: ["https://pan.xunlei.com/s/two"], cloud_type: "xunlei"}),
    normalizeCandidate({id: 3, cloud_links: ["https://pan.quark.cn/s/three", "https://drive.uc.cn/s/four"]}),
  ];
  assert.deepEqual(candidateDrives(items[0]), ["baidu"]);
  assert.deepEqual(filterCandidates(items, {drive: "transferable"}).map(row => row.id), [1, 3]);
  assert.deepEqual(filterCandidates(items, {drive: "baidu"}).map(row => row.id), [1]);
  assert.deepEqual(filterCandidates(items, {drive: "quark"}).map(row => row.id), [3]);
  assert.deepEqual(filterCandidates(items, {drive: "other"}).map(row => row.id), [2]);
});

test("normalizes source status responses from both map and list shapes", () => {
  assert.deepEqual(normalizeSourceStatuses({
    sources: [{ source_id: "a", status: "ok", elapsed_ms: 12 }, { id: "b", status: "timeout", error: "超时" }],
  }), [
    { source_id: "a", source_name: "", status: "ok", error_code: "", elapsed_ms: 12, message: "", ok: true },
    { source_id: "b", source_name: "", status: "timeout", error_code: "超时", elapsed_ms: null, message: "超时", ok: false },
  ]);
  assert.deepEqual(normalizeSourceStatuses({ sources: { a: { status: "available" } } }), [
    { source_id: "a", source_name: "", status: "available", error_code: "", elapsed_ms: null, message: "", ok: true },
  ]);
});

test("keeps ambiguous associations visible instead of selecting a work silently", () => {
  const association = normalizeAssociation({
    association_status: "ambiguous",
    candidates: [{ work_key: "work-a", formal_title: "示例剧" }, { work_key: "work-b", formal_title: "示例剧" }],
    reason: "同名作品存在多个登记",
  });
  assert.equal(association.status, "ambiguous");
  assert.equal(association.work_key, "");
  assert.equal(association.candidates.length, 2);
  assert.equal(association.reason, "同名作品存在多个登记");
});

test("normalized candidates keep the same key through repeated page merges", () => {
  const first = normalizeCandidate({ url: "https://example.test/a?utm_source=rss", title: "A" });
  assert.equal(candidateKey(normalizeCandidate(first)), candidateKey(first));
  assert.equal(mergeCandidates([first], [first]).length, 1);
});

test("projects backend exact and ambiguous associations without inventing a selection", () => {
  const exact = normalizeAssociation({ work_key: "work-a", title: "正式作品", reason: "registered_exact" });
  assert.equal(exact.status, "matched");
  assert.equal(exact.formal_title, "正式作品");
  const ambiguous = normalizeAssociation({ ambiguous: true, matches: [{work_key: "a", title: "作品 A"}, {work_key: "b", title: "作品 B"}] });
  assert.equal(ambiguous.status, "ambiguous");
  assert.equal(ambiguous.work_key, "");
  assert.equal(ambiguous.candidates[1].formal_title, "作品 B");
});

test("keeps multiple sources after normalizing a merged candidate again", () => {
  const merged = mergeCandidates([{id: 4, url: "https://example.test/a", source_id: "a"}], [{id: 4, url: "https://example.test/a", source_id: "b"}]);
  const repeated = mergeCandidates(merged, [{id: 4, url: "https://example.test/a", source_id: "c"}]);
  assert.deepEqual(repeated[0].sourceEvidence.map(row => row.source_id).sort(), ["a", "b", "c"]);
});

test("multi-source search preserves a successful old-service source when the first source fails", async () => {
  const calls = [];
  const result = await searchDiscovery(async (path, body) => {
    calls.push(body);
    if (body.source_ids) throw new Error("资源读取参数不正确");
    if (body.source_id === "bad") throw new Error("failed");
    return {items: [{title: "保存的结果", url: "https://example.test/found"}], next_page: 2};
  }, {sourceIds: ["bad", "good"], keyword: "作品", page: 1});
  assert.equal(result.items[0].source_id, "good");
  assert.equal(result.statuses.find(row => row.source_id === "bad").ok, false);
  assert.equal(result.statuses.find(row => row.source_id === "good").ok, true);
  assert.equal(result.next_page, 2);
  assert.equal(calls.length, 3);
});

test("new-service multi-source status remains authoritative with one request", async () => {
  let count = 0;
  const result = await searchDiscovery(async () => {
    count++;
    return {items: [{id: 8, title: "候选", url: "https://example.test/8"}], sources: [{source_id: "bad", status: "error", error: "timeout"}, {source_id: "good", status: "available"}], has_more: false};
  }, {sourceIds: ["bad", "good"], keyword: "作品", page: 1});
  assert.equal(count, 1);
  assert.equal(result.items.length, 1);
  assert.equal(result.statuses[0].message, "timeout");
  assert.equal(result.statuses[0].ok, false);
});

test("sends one source selector and never replays modern source failures", async () => {
  let count = 0;
  await assert.rejects(searchDiscovery(async (path, body) => {
    count++;
    assert.deepEqual(body.source_ids, ["a", "b"]);
    assert.equal("source_id" in body, false);
    throw new Error("全部来源读取失败");
  }, {sourceIds: ["a", "b"], keyword: "作品", page: 1}), /全部来源读取失败/);
  assert.equal(count, 1);
});
