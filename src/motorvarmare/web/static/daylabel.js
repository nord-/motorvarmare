// Day label for "Turns on HH:MM": "" (today), "tomorrow" or the capitalised weekday.
// Dates are compared as calendar dates in Europe/Stockholm, never as +24 h (DST changes).
(function () {
  "use strict";
  var TZ = "Europe/Stockholm";
  var dateParts = new Intl.DateTimeFormat("en-US", {
    timeZone: TZ, year: "numeric", month: "numeric", day: "numeric",
  });
  var weekdayFmt = new Intl.DateTimeFormat("en-GB", { weekday: "long", timeZone: TZ });

  function dayNumber(date) {
    var p = {};
    dateParts.formatToParts(date).forEach(function (part) { p[part.type] = Number(part.value); });
    return Date.UTC(p.year, p.month - 1, p.day) / 86400000;
  }

  globalThis.mvDayLabel = function (nowIso, targetIso) {
    var target = new Date(targetIso);
    var diff = Math.round(dayNumber(target) - dayNumber(new Date(nowIso)));
    if (diff === 0) return "";
    if (diff === 1) return "tomorrow";
    return weekdayFmt.format(target);
  };
})();
