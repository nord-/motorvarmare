import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

vm.runInThisContext(readFileSync("src/motorvarmare/web/static/booking.js", "utf8"));
const b = globalThis.mvBooking;

// Tue 2026-12-01 10:41 local (CET, UTC+1)
const NOW = "2026-12-01T09:41:00Z";
const iso = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");
const plus = (nowIso, minutes) => iso(Date.parse(nowIso) + minutes * 60000);

test("test_day_buttons_start_tomorrow", () => {
  const buttons = b.dayButtons(NOW);
  assert.deepEqual(buttons.map((x) => x.label), ["We", "Th", "Fr", "Sa", "Su", "Mo", "Tu"]);
  assert.deepEqual(buttons.map((x) => x.offset), [1, 2, 3, 4, 5, 6, 7]);
});

test("test_resolve_no_day_tomorrow", () => {
  assert.equal(b.resolve(NOW, "08:00", null), "2026-12-02T07:00:00Z");
});

test("test_resolve_no_day_later_today", () => {
  assert.equal(b.resolve(NOW, "13:30", null), "2026-12-01T12:30:00Z");
});

test("test_resolve_tuesday_is_next_week", () => {
  assert.equal(b.resolve(NOW, "08:00", 7), "2026-12-08T07:00:00Z");
});

test("test_resolve_dst_spring_gap", () => {
  // 2027-03-28 02:30 does not exist; moves forward 1 h to 03:30 local (CEST) = 01:30Z.
  assert.equal(b.resolve("2027-03-27T12:00:00Z", "02:30", 1), "2027-03-28T01:30:00Z");
  assert.equal(b.resolve("2027-03-27T12:00:00Z", "02:30", null), "2027-03-28T01:30:00Z");
});

test("test_resolve_dst_autumn_first_occurrence", () => {
  // 2027-10-31 02:30 occurs twice; the first is CEST = 00:30Z.
  assert.equal(b.resolve("2027-10-30T12:00:00Z", "02:30", 1), "2027-10-31T00:30:00Z");
});

test("test_departure_label_today_tomorrow_and_date", () => {
  assert.equal(b.departureLabel(NOW, "2026-12-01T13:00:00Z"), "today 14:00");
  assert.equal(b.departureLabel(NOW, "2026-12-02T08:00:00Z"), "tomorrow 09:00");
  assert.equal(b.departureLabel(NOW, "2026-12-03T08:00:00Z"), "Thu 3, 09:00");
});

test("test_departure_label_a_week_ahead_is_not_labelled_like_today", () => {
  const wed = "2026-12-02T07:00:00Z"; // Wed 2 Dec 08:00
  assert.equal(b.departureLabel(wed, "2026-12-09T08:00:00Z"), "Wed 9, 09:00");
});

test("test_departure_label_after_midnight_names_the_past_day", () => {
  // Thu 00:10 local, a Wed 23:30 departure is still booked (active until departure + 1 h).
  assert.equal(b.departureLabel("2026-12-02T23:10:00Z", "2026-12-02T22:30:00Z"), "Wed 2, 23:30");
});

test("test_preview_heating_line", () => {
  const p = b.preview(NOW, "2026-12-02T08:00:00Z");
  assert.equal(p.date, "Wed 2 Dec 09:00");
  assert.equal(p.heating, "04:00–10:00");
  assert.equal(p.startsNow, false);
});

test("test_preview_starts_now_threshold", () => {
  assert.equal(b.preview(NOW, plus(NOW, 5 * 60 + 1)).startsNow, true);
  assert.equal(b.preview(NOW, plus(NOW, 5 * 60 + 2)).startsNow, true);
  assert.equal(b.preview(NOW, plus(NOW, 5 * 60 + 3)).startsNow, false);
  const p = b.preview(NOW, "2026-12-01T12:30:00Z");
  assert.equal(p.startsNow, true);
  assert.equal(p.date, "Today 13:30");
  assert.equal(p.heating, "now–14:30");
  assert.equal(p.until, "2 h 49 min");
});

test("test_preselect_rules", () => {
  // Departure is the next occurrence of its time: no day.
  assert.deepEqual(b.preselect(NOW, "2026-12-02T07:00:00Z"), { time: "08:00", offset: null });
  // Tomorrow at a time that has not yet passed today: day selected.
  assert.deepEqual(b.preselect(NOW, "2026-12-02T12:30:00Z"), { time: "13:30", offset: 1 });
  assert.deepEqual(b.preselect(NOW, "2026-12-05T07:00:00Z"), { time: "08:00", offset: 4 });
  // Departure passed, window still running.
  assert.deepEqual(b.preselect(NOW, "2026-12-01T08:00:00Z"), { time: "", offset: null });
});

test("test_is_active", () => {
  assert.equal(b.isActive(NOW, "2026-12-01T08:41:01Z"), true);
  assert.equal(b.isActive(NOW, "2026-12-01T08:41:00Z"), false);
  assert.equal(b.isActive(NOW, "2026-12-02T08:00:00Z"), true);
});

test("test_default_time_five_hours_rounded_up_to_ten_minutes", () => {
  // Rounding follows the clock, not the 2 min margin (Rickard, 2026-12-02: 10:29 gives 15:30).
  // 10:41 local + 5 h = 15:41 -> 15:50
  assert.equal(b.defaultTime(NOW), "15:50");
  // 10:29 local + 5 h = 15:29 -> 15:30
  assert.equal(b.defaultTime("2026-12-01T09:29:00Z"), "15:30");
  // 10:29:30 local + 5 h = 15:29:30 -> 15:30
  assert.equal(b.defaultTime("2026-12-01T09:29:30Z"), "15:30");
  // 10:30 local + 5 h = 15:30 exactly stays 15:30, also later within that minute
  assert.equal(b.defaultTime("2026-12-01T09:30:00Z"), "15:30");
  assert.equal(b.defaultTime("2026-12-01T09:30:45Z"), "15:30");
  // 10:31 local + 5 h = 15:31 -> 15:40
  assert.equal(b.defaultTime("2026-12-01T09:31:00Z"), "15:40");
  // 22:30 local + 5 h = 03:30, which resolves to tomorrow
  const late = "2026-12-01T21:30:00Z";
  assert.equal(b.defaultTime(late), "03:30");
  assert.equal(b.resolve(late, b.defaultTime(late), null), "2026-12-02T02:30:00Z");
});

// Slice 3: the departure texts that tell a MyWeblog booking from a manual one.
test("test_next_departure_line_myweblog", () => {
  const plug = { next_departure_at: "2026-12-01T13:00:00Z", next_departure_source: "myweblog" };
  assert.equal(b.nextDepartureLine(NOW, plug), "✈ Booked today 14:00");
});

test("test_next_departure_line_manual", () => {
  const plug = { next_departure_at: "2026-12-02T13:00:00Z", next_departure_source: "manual" };
  assert.equal(b.nextDepartureLine(NOW, plug), "✈ Departure tomorrow 14:00");
});

test("test_next_departure_line_none", () => {
  const plug = { next_departure_at: null, next_departure_source: null };
  assert.equal(b.nextDepartureLine(NOW, plug), "No booking");
});

test("test_admin_departure_text_manual", () => {
  assert.equal(b.adminDepartureText(NOW, "2026-12-01T13:00:00Z", null, null), "today 14:00");
});

test("test_admin_departure_text_myweblog_full", () => {
  const nb = { booker: "Test Pilot", booking_type: "Rental" };
  assert.equal(b.adminDepartureText(NOW, "2026-12-01T13:00:00Z", 7, nb),
               "Booked today 14:00, Test Pilot (Rental)");
});

test("test_admin_departure_text_myweblog_null_fallbacks", () => {
  const at = "2026-12-01T13:00:00Z";
  assert.equal(b.adminDepartureText(NOW, at, 7, { booker: null, booking_type: "Rental" }),
               "Booked today 14:00 (Rental)");
  assert.equal(b.adminDepartureText(NOW, at, 7, { booker: "Test Pilot", booking_type: null }),
               "Booked today 14:00, Test Pilot");
  assert.equal(b.adminDepartureText(NOW, at, 7, { booker: null, booking_type: null }),
               "Booked today 14:00");
  assert.equal(b.adminDepartureText(NOW, at, 7, null), "Booked today 14:00");
});

test("test_admin_departure_text_none", () => {
  assert.equal(b.adminDepartureText(NOW, null, null, null), "–");
});
