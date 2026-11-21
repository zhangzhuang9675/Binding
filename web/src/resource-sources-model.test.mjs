import test from "node:test";
import assert from "node:assert/strict";
import {changeSourceDraft, credentialState, newSourceDraft, sourceDraft, sourcePayload, SOURCE_KINDS, sourceErrorLabel} from "./resource-sources-model.js";

test("new external services start disabled and without a predefined address", () => {
  assert.deepEqual(SOURCE_KINDS.map(row => row.value), ["html", "rss", "telegram", "cloudsaver", "pansou", "pansousuo", "net"]);
  for (const kind of ["cloudsaver", "pansou", "pansousuo", "net"]) {
    const row = newSourceDraft(kind, "new");
    assert.equal(row.enabled, false);
    assert.equal(row.url, "");
    assert.equal(changeSourceDraft(newSourceDraft("html", "new"), "kind", kind).enabled, false);
  }
});

test("public source drafts never prepopulate returned credentials and payloads omit private metadata", () => {
  const row = sourceDraft({id: "cloud", name: "Cloud", kind: "cloudsaver", url: "http://localhost:8888", username: "reader", password_configured: true, api_token_configured: true, password: "must-not-prefill", _password: "private", api_token: "must-not-prefill"});
  assert.equal(row.password, "");
  assert.equal(row.api_token, "");
  assert.equal(credentialState(row, "password"), "configured");
  const body = sourcePayload(row);
  assert.equal(body.password, "");
  assert.equal(body.clear_password, false);
  assert.equal("password_configured" in body, false);
  assert.equal("_password" in body, false);
  assert.equal(Object.keys(body).some(key => key.startsWith("_")), false);
});

test("service source payload preserves an explicit HTTP proxy", () => {
  const row = sourceDraft({id: "ps", kind: "pansousuo", url: "https://www.pansousuo.com", proxy_url: "http://127.0.0.1:10808"});
  assert.equal(sourcePayload(row).proxy_url, "http://127.0.0.1:10808");
});

test("credential status follows identity changes and explicit replacement or removal", () => {
  const row = sourceDraft({id:"a", kind:"cloudsaver", url:"http://localhost:8888", username:"reader", password_configured:true});
  assert.equal(credentialState(changeSourceDraft(row, "url", "http://localhost:9999"), "password"), "identity_changed");
  assert.equal(credentialState(changeSourceDraft(row, "username", "other"), "password"), "identity_changed");
  assert.equal(credentialState(changeSourceDraft(changeSourceDraft(row, "username", "other"), "username", "reader"), "password"), "configured");
  const replacement = changeSourceDraft(row, "password", "new-secret");
  assert.equal(credentialState(replacement, "password"), "replacement");
  const cleared = changeSourceDraft(replacement, "clear_password", true);
  assert.equal(cleared.password, "");
  assert.equal(credentialState(cleared, "password"), "cleared");
  assert.equal(sourcePayload(cleared).clear_password, true);
});

test("source errors distinguish configuration, authorization and remote failures without echoing unknown text", () => {
  const codes = ["unconfigured", "auth_required", "network", "timeout", "challenge", "invalid_response", "channel_unavailable"];
  assert.equal(new Set(codes.map(sourceErrorLabel)).size, codes.length);
  assert.equal(sourceErrorLabel("upstream secret body"), "来源暂不可用");
});
