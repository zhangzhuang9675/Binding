import test from "node:test";
import assert from "node:assert/strict";
import { api } from "./api.js";

test("api uses a safe message when an error response has a non-string error", async () => {
  const previousFetch = globalThis.fetch;
  const previousWindow = globalThis.window;
  globalThis.window = { dispatchEvent() {} };
  globalThis.fetch = async () => ({
    ok: false,
    status: 500,
    async json() { return { error: { detail: "private error object" } }; },
  });
  try {
    await assert.rejects(api("state"), { message: "请求失败，请重试" });
  } finally {
    globalThis.fetch = previousFetch;
    globalThis.window = previousWindow;
  }
});

test("api preserves a server-provided string error", async () => {
  const previousFetch = globalThis.fetch;
  const previousWindow = globalThis.window;
  globalThis.window = { dispatchEvent() {} };
  globalThis.fetch = async () => ({
    ok: false,
    status: 400,
    async json() { return { error: "目标仍需核对" }; },
  });
  try {
    await assert.rejects(api("delivery/retry", { id: 1 }), { message: "目标仍需核对" });
  } finally {
    globalThis.fetch = previousFetch;
    globalThis.window = previousWindow;
  }
});
