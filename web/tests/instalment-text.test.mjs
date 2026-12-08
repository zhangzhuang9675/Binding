import assert from "node:assert/strict";
import test from "node:test";
import { instalmentText } from "../src/instalment-text.js";

test("registration notifications keep episode, issue, season and part distinct", () => {
  assert.equal(instalmentText([[1, "集", 2, []], [1, "集", 1, []], [1, "集", 2, []],
    [4, "期", 8, ["下"]], [4, "期", 9, ["上"]]]), "第 1 季 · 第 1–2 集；第 4 季 · 第 8 期（下）；第 4 季 · 第 9 期（上）");
  assert.equal(instalmentText(undefined), "");
});
