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

test("test_day_label_date_not_naive_24h", () => {
  assert.equal(label("2027-03-27T10:00:00Z", "2027-03-28T22:30:00Z"), "Mon 29");
});

test("test_day_label_a_week_ahead_carries_the_day_of_month", () => {
  assert.equal(label("2026-12-02T07:00:00Z", "2026-12-09T08:00:00Z"), "Wed 9");
});

test("test_day_number_changes_at_stockholm_midnight", () => {
  const num = globalThis.mvDayNumber;
  // Winter (UTC+1): 22:59Z is 23:59 local, 23:00Z is 00:00 the next day.
  assert.equal(num(new Date("2027-01-10T22:59:59Z")), num(new Date("2027-01-10T12:00:00Z")));
  assert.equal(num(new Date("2027-01-10T23:00:00Z")), num(new Date("2027-01-10T12:00:00Z")) + 1);
});
