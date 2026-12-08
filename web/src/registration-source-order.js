export function sourceUrl(source) {
  const url = (source.url || "").trim();
  const code = (source.pwd || "").trim();
  if (!url || !code) return url;
  try {
    const parsed = new URL(url);
    parsed.searchParams.set("pwd", code);
    return parsed.toString();
  } catch {
    return url;
  }
}

export function sourcePriorities(links) {
  const orders = new Map();
  return links.map(source => {
    const key = sourceUrl(source);
    if (!key) return null;
    if (!orders.has(source.drive)) orders.set(source.drive, new Map());
    const order = orders.get(source.drive);
    if (!order.has(key)) order.set(key, order.size + 1);
    return order.get(key);
  });
}

export function sourceRole(priority) {
  if (!priority) return "来源（待填写）";
  return priority === 1 ? "主来源" : `备用来源 ${priority - 1}`;
}

export function promoteSource(links, selected) {
  const ordered = [selected, ...links.filter(source => source.drive === selected.drive && source !== selected)];
  let next = 0;
  return links.map(source => source.drive === selected.drive ? ordered[next++] : source);
}
