import { csrfHeaders } from "./api";

function target(path) {
  if (!path || path.startsWith("/") || path.includes("..") || path.includes("\\")) throw new Error("操作地址不正确");
  return `/api/engine/${path}`;
}

export async function engineApi(path, body, options = {}) {
  const response = await fetch(target(path), {
    method: body === undefined ? "GET" : "POST",
    credentials: "same-origin",
    headers: body === undefined ? {} : csrfHeaders(),
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: options.signal,
  });
  let result;
  try { result = await response.json(); } catch { throw new Error("转存操作响应异常，请查看运行记录后重试"); }
  if (response.status === 401) window.dispatchEvent(new Event("session-expired"));
  if (!response.ok || (result.success === false && !(options.allowChallenge && (result.require_captcha || result.require_second_valid)))) throw new Error(result.error || result.message || result.data?.error || "转存操作失败");
  return result;
}

export const registrationTaskChange = "binding-registration-tasks-changed";

export function signalRegistrationTaskChange() {
  window.dispatchEvent(new Event(registrationTaskChange));
  try {
    localStorage.setItem(registrationTaskChange, String(Math.random()));
  } catch {
    // Storage can be disabled in private browsing.
  }
}

export async function readEngineConfig(options) {
  const result = await engineApi("api/binding/admin/config", undefined, options);
  return result.data;
}

export async function saveEngineConfig(patch, revision) {
  const result = await engineApi("api/binding/admin/config", {patch, revision});
  window.dispatchEvent(new Event("binding-config-updated"));
  return result.data;
}

export async function engineStream(path, body, onEvent, signal) {
  const response = await fetch(target(path), {
    method: body === undefined ? "GET" : "POST",
    credentials: "same-origin",
    headers: body === undefined ? {} : csrfHeaders(),
    body: body === undefined ? undefined : JSON.stringify(body), signal,
  });
  if (response.status === 401) window.dispatchEvent(new Event("session-expired"));
  if (!response.ok || !response.headers.get("content-type")?.includes("text/event-stream")) {
    let message = "无法读取任务输出，请核对运行状态";
    try { const result = await response.json(); message = result.error || result.message || message; } catch {}
    throw new Error(message);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "", completed = false;
  const runId = Number(response.headers.get("X-Binding-Run-ID")) || null;
  try {
    while (true) {
      const {value, done} = await reader.read();
      buffer += decoder.decode(value, {stream: !done});
      buffer = buffer.replace(/\r\n/g, "\n");
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) !== -1) {
        const frame = buffer.slice(0, boundary); buffer = buffer.slice(boundary + 2);
        const event = frame.split("\n").find(line => line.startsWith("event:"))?.slice(6).trim() || "message";
        const data = frame.split("\n").filter(line => line.startsWith("data:")).map(line => line.slice(5).replace(/^ /, "")).join("\n");
        if (event === "binding-error") { const error = new Error("任务输出连接中断，请核对运行状态；不会自动重试"); error.runId = runId; throw error; }
        if (data === "[DONE]") completed = true;
        if (data) onEvent(data, event);
      }
      if (done) break;
    }
    return {completed, runId};
  } finally { reader.releaseLock(); }
}
