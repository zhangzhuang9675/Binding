let csrf = "";
export function setCsrf(value) {
  csrf = value || "";
}

export function csrfHeaders() {
  return { "Content-Type": "application/json", "X-CSRF-Token": csrf };
}

export async function api(path, body, {signal} = {}) {
  const response = await fetch(`/api/${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers:
      body === undefined
        ? {}
        : { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    credentials: "same-origin",
    signal,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 401 && !["login", "setup"].includes(path))
    window.dispatchEvent(new Event("session-expired"));
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error(response.ok ? "服务响应异常，请刷新页面重试" : "服务暂时不可用，请刷新页面重试");
  }
  if (!response.ok) {
    const message = data && typeof data === "object" && typeof data.error === "string" ? data.error : "请求失败，请重试";
    throw new Error(message);
  }
  return data;
}
