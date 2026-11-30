import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

vm.runInThisContext(readFileSync("src/motorvarmare/web/static/daylabel.js", "utf8"));
const label = globalThis.mvDayLabel;

test("test_day_label_today", () => {
  assert.equal(label("2027-03-27T10:00:00Z", "2027-03-27T21:00:00Z"), "");
});

test("test_day_label_dst_spring_23h", () => {
  assert.equal(label("2027-03-27T23:30:00Z", "2027-03-28T22:30:00Z"), "tomorrow");
});

test("test_day_label_dst_autumn_25h", () => {
  assert.equal(label("2027-10-30T22:30:00Z", "2027-10-31T23:15:00Z"), "tomorrow");
});

test("test_day_label_weekday_not_naive_24h", () => {
  assert.equal(label("2027-03-27T10:00:00Z", "2027-03-28T22:30:00Z"), "Monday");
});
