let csrf = "";
export function setCsrf(value) {
  csrf = value || "";
}

export function csrfHeaders() {
  return { "Content-Type": "application/json", "X-CSRF-Token": csrf };
}

export async function api(path, body) {
  const response = await fetch(`/api/${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers:
      body === undefined
        ? {}
        : { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    credentials: "same-origin",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401 && !["login", "setup"].includes(path))
      window.dispatchEvent(new Event("session-expired"));
    throw new Error(data.error || "请求失败，请重试");
  }
  return data;
}
