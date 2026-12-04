import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

vm.runInThisContext(readFileSync("src/motorvarmare/web/static/booking.js", "utf8"));
vm.runInThisContext(readFileSync("src/motorvarmare/web/static/myweblog.js", "utf8"));
const m = globalThis.mvMyweblog;

// Thu 2026-12-03 10:00 local (CET, UTC+1)
const NOW = "2026-12-03T09:00:00Z";
const xaa = { id: 1, registration: "SE-XAA", type_designator: "C172", active: true };
const xbb = { id: 2, registration: "SE-XBB", type_designator: null, active: true };
const old = { id: 3, registration: "SE-XOO", type_designator: "PA28", active: false };

test("test_aircraft_label", () => {
  assert.equal(m.aircraftLabel(xaa), "SE-XAA · C172");
});

test("test_aircraft_label_null_type", () => {
  assert.equal(m.aircraftLabel(xbb), "SE-XBB");
});

test("test_aircraft_label_null_registration", () => {
  const obj = { id: 9, registration: null, type_designator: "C172", active: true };
  assert.equal(m.aircraftLabel(obj), "#9");
});

test("test_aircraft_options_sorted_active_with_none_first", () => {
  const opts = m.aircraftOptions([xbb, old, xaa], null);
  assert.deepEqual(opts, [
    { value: "", label: "– none –" },
    { value: "1", label: "SE-XAA · C172" },
    { value: "2", label: "SE-XBB" },
  ]);
});

test("test_aircraft_options_linked_inactive", () => {
  const opts = m.aircraftOptions([xaa, old], 3);
  assert.deepEqual(opts.map((o) => o.label),
                   ["– none –", "SE-XAA · C172", "SE-XOO · PA28 (inactive)"]);
  assert.equal(opts[2].value, "3");
});

test("test_aircraft_options_linked_missing", () => {
  const opts = m.aircraftOptions([xaa], 0);
  assert.deepEqual(opts[2], { value: "0", label: "#0 (not in MyWeblog)" });
});

test("test_link_choice_aircraft_sets_follow_on", () => {
  assert.deepEqual(m.linkChoice("0", false), { object_id: 0, follow: true });
  assert.deepEqual(m.linkChoice("5", true), { object_id: 5, follow: true });
});

test("test_link_choice_none_keeps_current_follow", () => {
  assert.deepEqual(m.linkChoice("", false), { object_id: null, follow: false });
  assert.deepEqual(m.linkChoice("", true), { object_id: null, follow: true });
});

test("test_status_text_fetched_today", () => {
  const mw = { fetched_at: "2026-12-03T13:30:00Z", next_at: "2026-12-03T14:00:00Z" };
  assert.equal(m.statusText(NOW, mw), "MyWeblog: fetched today 14:30 · next today 15:00");
});

test("test_status_text_past_day", () => {
  const mw = { fetched_at: "2026-12-02T13:00:00Z", next_at: "2026-12-03T14:00:00Z" };
  assert.equal(m.statusText(NOW, mw), "MyWeblog: fetched Wed 2, 14:00 · next today 15:00");
});

test("test_status_text_not_fetched_yet", () => {
  const mw = { fetched_at: null, next_at: "2026-12-03T14:00:00Z" };
  assert.equal(m.statusText(NOW, mw), "MyWeblog: not fetched yet · next today 15:00");
});

test("test_status_text_before_any_data", () => {
  assert.equal(m.statusText(NOW, { fetched_at: null, next_at: null }),
               "MyWeblog: not fetched yet");
});

test("test_error_lines_none", () => {
  assert.deepEqual(m.errorLines(NOW, { online: true, error: null, fetched_at: null }), []);
});

test("test_error_lines_service_offline", () => {
  assert.deepEqual(m.errorLines(NOW, { online: false, error: null, fetched_at: null }),
                   ["The MyWeblog service is not running"]);
});

test("test_error_lines_unauthorized", () => {
  assert.deepEqual(m.errorLines(NOW, { online: true, error: "unauthorized", fetched_at: null }),
                   ["MyWeblog: the API key was rejected"]);
});

test("test_error_lines_unavailable_with_fetched", () => {
  const mw = { online: true, error: "unavailable", fetched_at: "2026-12-03T13:00:00Z" };
  assert.deepEqual(m.errorLines(NOW, mw),
                   ["MyWeblog is not responding – using bookings fetched today 14:00"]);
});

test("test_error_lines_offline_and_error", () => {
  const mw = { online: false, error: "unauthorized", fetched_at: "2026-12-03T13:00:00Z" };
  assert.deepEqual(m.errorLines(NOW, mw), [
    "The MyWeblog service is not running",
    "MyWeblog: the API key was rejected – using bookings fetched today 14:00",
  ]);
});
