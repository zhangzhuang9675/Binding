import test from "node:test";
import assert from "node:assert/strict";
import { autoFormalTitle } from "./catalog-title-model.js";

test("keeps the Chinese title and removes English and punctuation", () => {
  assert.equal(autoFormalTitle("苍兰诀 - The Long Ballad"), "苍兰诀");
});

test("keeps Chinese and numeric season information", () => {
  assert.equal(autoFormalTitle("庆余年：第二季 [2024]"), "庆余年第二季 2024");
});

test("drops English-only metadata tokens", () => {
  assert.equal(autoFormalTitle("斗破苍穹 4K WEB-DL"), "斗破苍穹");
});

test("drops quality tags attached to a Chinese directory name", () => {
  assert.equal(autoFormalTitle("天道（2008）1080P"), "天道2008");
  assert.equal(autoFormalTitle("书丨倦一梦（4K）"), "书倦一梦");
});

test("does not turn an English-only title into an empty label", () => {
  assert.equal(autoFormalTitle("The Bear"), "The Bear");
});

test("does not change an already clean title", () => {
  assert.equal(autoFormalTitle("琅琊榜"), "琅琊榜");
});
