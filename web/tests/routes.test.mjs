import assert from "node:assert/strict";
import test from "node:test";

test("a work query does not become part of the module section", async () => {
  const { parseHashRoute } = await import("../src/routes.js");
  const route = parseHashRoute("#updates/records?work_key=work-b&resource_id=17");
  assert.equal(route.module, "updates");
  assert.equal(route.section, "records");
  assert.equal(route.params.get("work_key"), "work-b");
  assert.equal(route.params.get("resource_id"), "17");
});

test("legacy module routes and empty hashes remain readable", async () => {
  const { parseHashRoute } = await import("../src/routes.js");
  for (const [hash, module, section] of [["", "", ""], ["#home", "home", ""], ["followup/active", "resources", "register"], ["#updates?work_key=b", "updates", ""]]) {
    const route = parseHashRoute(hash);
    assert.equal(route.module, module);
    assert.equal(route.section, section);
  }
});

test("encoded work identity and directory paths stay in their own query values", async () => {
  const { parseHashRoute } = await import("../src/routes.js");
  const route = parseHashRoute("#catalog/inventory?work_key=%E4%BD%9C%E5%93%81%2F2026%3Fv%3D1%26season%3D2&path=%2F%E5%BD%B1%E8%A7%86%2FA%2BB&note=why?now");
  assert.equal(route.module, "catalog");
  assert.equal(route.section, "inventory");
  assert.equal(route.params.get("work_key"), "作品/2026?v=1&season=2");
  assert.equal(route.params.get("path"), "/影视/A+B");
  assert.equal(route.params.get("note"), "why?now");
});

test("detail links encode identifiers once and omit absent context", async () => {
  const { buildHashRoute } = await import("../src/routes.js");
  assert.equal(buildHashRoute("resources", "detail", { work_key: "作品/2026&2", resource_id: 17, missing: null, unset: undefined, empty: "" }), "#resources/detail?work_key=%E4%BD%9C%E5%93%81%2F2026%262&resource_id=17");
  assert.equal(buildHashRoute("followup", "active"), "#resources/register");
  assert.equal(buildHashRoute("home"), "#home");
});

test("old tracking bookmarks open the registered work, its notification settings or its history", async () => {
  const { parseHashRoute, buildHashRoute } = await import("../src/routes.js");
  for (const [view, module, section] of [
    ["active", "resources", "detail"], ["register", "updates", "settings"],
    ["events", "history", "followup"], ["completed", "history", "followup"],
  ]) {
    const query = "work_key=work%2F1&resource_id=4&tag=a&tag=b";
    const route = parseHashRoute(`#followup/${view}?${query}`);
    assert.deepEqual(parseHashRoute(`#resources/followup?view=${view}&${query}`), route);
    assert.equal(route.module, module);
    assert.equal(route.section, section);
    assert.equal(route.params.get("view"), module === "history" ? view : null);
    assert.equal(route.params.get("work_key"), "work/1");
    assert.equal(route.params.get("resource_id"), "4");
    assert.deepEqual(route.params.getAll("tag"), ["a", "b"]);
    assert.deepEqual(parseHashRoute(buildHashRoute(route.module, route.section, route.params)), route);
  }
});

test("module tabs can preserve every existing query value without mutating it", async () => {
  const { buildHashRoute, parseHashRoute } = await import("../src/routes.js");
  const route = parseHashRoute("#updates/settings?work_key=work-b&resource_id=17&drive=baidu&tag=one&tag=two");
  assert.equal(buildHashRoute("updates", "records", route.params), "#updates/records?work_key=work-b&resource_id=17&drive=baidu&tag=one&tag=two");
  assert.equal(route.params.toString(), "work_key=work-b&resource_id=17&drive=baidu&tag=one&tag=two");
});

test("zero and false query values are retained", async () => {
  const { buildHashRoute } = await import("../src/routes.js");
  assert.equal(buildHashRoute("transfer", "tasks", { task_index: 0, review: false }), "#transfer/tasks?task_index=0&review=false");
});
