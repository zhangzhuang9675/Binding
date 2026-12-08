import assert from "node:assert/strict";
import test from "node:test";
import { promoteSource, sourcePriorities } from "../src/registration-source-order.js";

const sources = [
  {drive: "baidu", url: "a", pwd: "first", start_episode: 10},
  {drive: "quark", url: "q"},
  {drive: "baidu", url: "b", episodes: "3,5"},
  {drive: "baidu", url: "c", pwd: "backup"},
  {drive: "quark", url: "r"},
];

test("promoting a Baidu backup keeps the other source fields, fallback order and Quark positions", () => {
  const next = promoteSource(sources, sources[3]);
  assert.deepEqual(next, [sources[3], sources[1], sources[0], sources[2], sources[4]]);
  assert.deepEqual(sourcePriorities(next), [1, 1, 2, 3, 2]);
  assert.deepEqual(sources.map(row => row.url), ["a", "q", "b", "c", "r"]);
  assert.deepEqual(sourcePriorities(next.slice(1)), [1, 1, 2, 2]);
});

test("only filled and distinct source URLs count toward each drive's priority", () => {
  assert.deepEqual(sourcePriorities([
    {drive: "baidu", url: " "}, ...sources, {...sources[0]}, {drive: "quark", id: "empty"},
    {drive: "quark", url: "https://pan.quark.cn/s/example?pwd=abcd"},
    {drive: "quark", url: "https://pan.quark.cn/s/example", pwd: "abcd"},
  ]), [null, 1, 1, 2, 3, 2, 1, null, 3, 3]);
});
