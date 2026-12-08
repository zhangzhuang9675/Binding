// Registered shows use season, unit, number and part together as their delivery identity.
export function instalmentText(items) {
  if (!Array.isArray(items)) return "";
  const groups = new Map();
  for (const item of items) {
    if (!Array.isArray(item)) continue;
    const [season, unit, number, parts] = item;
    if (!["集", "期"].includes(unit) || !Number.isInteger(number) || number < 1 || !Array.isArray(parts)) continue;
    const suffix = parts.join("、");
    const key = JSON.stringify([season, unit, suffix]);
    if (!groups.has(key)) groups.set(key, {season, unit, suffix, numbers: new Set()});
    groups.get(key).numbers.add(number);
  }
  return Array.from(groups.values(), ({season, unit, suffix, numbers}) => {
    const ranges = [];
    for (const number of Array.from(numbers).sort((a, b) => a - b)) {
      const previous = ranges.at(-1);
      if (previous && previous[1] + 1 === number) previous[1] = number;
      else ranges.push([number, number]);
    }
    const text = ranges.map(([first, last]) => first === last ? first : `${first}–${last}`).join("、");
    return `${season ? `第 ${season} 季 · ` : ""}第 ${text} ${unit}${suffix ? `（${suffix}）` : ""}`;
  }).join("；");
}
