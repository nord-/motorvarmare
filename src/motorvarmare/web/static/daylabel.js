// Day label for "Turns on HH:MM": "" (today), "tomorrow" or "Wed 9" (weekday and day of month).
// Dates are compared as calendar dates in Europe/Stockholm, never as +24 h (DST changes).
(function () {
  "use strict";
  var TZ = "Europe/Stockholm";
  var dateParts = new Intl.DateTimeFormat("en-US", {
    timeZone: TZ, year: "numeric", month: "numeric", day: "numeric",
  });
  var weekdayFmt = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", timeZone: TZ });

  function dayNumber(date) {
    var p = {};
    dateParts.formatToParts(date).forEach(function (part) { p[part.type] = Number(part.value); });
    return Date.UTC(p.year, p.month - 1, p.day) / 86400000;
  }

  // Stockholm calendar day of `date` as a number; changes exactly at local midnight.
  globalThis.mvDayNumber = dayNumber;

  // "Wed 9": the form for any day other than today or tomorrow.
  function dateLabel(date) {
    var p = {};
    weekdayFmt.formatToParts(date).forEach(function (part) { p[part.type] = part.value; });
    return p.weekday + " " + p.day;
  }

  globalThis.mvDayLabel = function (nowIso, targetIso) {
    var target = new Date(targetIso);
    var diff = Math.round(dayNumber(target) - dayNumber(new Date(nowIso)));
    if (diff === 0) return "";
    if (diff === 1) return "tomorrow";
    return dateLabel(target);
  };
})();
