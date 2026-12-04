// Booking time resolution and labels shared by the widget and admin.
// All instants are ISO strings (UTC, whole seconds); calendar logic uses Europe/Stockholm.
// Mirrors src/motorvarmare/booking.py: window = departure - 5 h .. departure + 1 h, margin 2 min.
(function () {
  "use strict";
  var TZ = "Europe/Stockholm";
  var MIN = 60000;
  var HOUR = 60 * MIN;
  var DAY_MS = 24 * HOUR;
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  var fmt = new Intl.DateTimeFormat("en-US", {
    timeZone: TZ, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric",
    hour: "numeric", minute: "numeric",
  });

  // Local calendar and clock fields at an instant. dayNo is a calendar day number,
  // comparable across DST changes (never a +24 h computation).
  function parts(ms) {
    var p = {};
    fmt.formatToParts(new Date(ms)).forEach(function (x) { p[x.type] = Number(x.value); });
    var dayNo = Date.UTC(p.year, p.month - 1, p.day) / DAY_MS;
    return {
      day: p.day, month: MONTHS[p.month - 1], hour: p.hour, minute: p.minute,
      dayNo: dayNo, weekday: WEEKDAYS[new Date(dayNo * DAY_MS).getUTCDay()],
    };
  }

  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function hhmm(ms) { var p = parts(ms); return pad(p.hour) + ":" + pad(p.minute); }
  function toIso(ms) { return new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z"); }

  // Local wall time on calendar day number dayNo -> epoch ms. A nonexistent time moves
  // forward 1 h; an ambiguous one is its first occurrence (the earlier instant).
  function localToMs(dayNo, hour, minute) {
    var wall = dayNo * DAY_MS + hour * HOUR + minute * MIN;
    var offsets = [2 * HOUR, HOUR]; // CEST first: the earlier instant wins when ambiguous
    for (var i = 0; i < offsets.length; i++) {
      var ms = wall - offsets[i];
      var p = parts(ms);
      if (p.dayNo === dayNo && p.hour === hour && p.minute === minute) return ms;
    }
    return localToMs(dayNo, hour + 1, minute); // inside the spring gap
  }

  function splitTime(time) {
    var m = /^(\d{1,2}):(\d{2})$/.exec(time);
    return { hour: Number(m[1]), minute: Number(m[2]) };
  }

  var api = {
    dayButtons: function (nowIso) {
      var today = parts(Date.parse(nowIso)).dayNo;
      var out = [];
      for (var offset = 1; offset <= 7; offset++) {
        var wd = WEEKDAYS[new Date((today + offset) * DAY_MS).getUTCDay()];
        out.push({ label: wd.slice(0, 2), offset: offset });
      }
      return out;
    },

    resolve: function (nowIso, time, offset) {
      var now = Date.parse(nowIso);
      var t = splitTime(time);
      var today = parts(now).dayNo;
      if (offset !== null && offset !== undefined) {
        return toIso(localToMs(today + offset, t.hour, t.minute));
      }
      var candidate = localToMs(today, t.hour, t.minute);
      if (candidate > now) return toIso(candidate);
      return toIso(localToMs(today + 1, t.hour, t.minute));
    },

    isActive: function (nowIso, depIso) {
      return Date.parse(depIso) + HOUR > Date.parse(nowIso);
    },

    departureLabel: function (nowIso, depIso) {
      var dep = Date.parse(depIso);
      var p = parts(dep);
      var diff = p.dayNo - parts(Date.parse(nowIso)).dayNo;
      if (diff === 0) return "today " + hhmm(dep);
      if (diff === 1) return "tomorrow " + hhmm(dep);
      // A weekday alone is ambiguous a week ahead and after midnight, so add the day of month.
      return p.weekday + " " + p.day + ", " + hhmm(dep);
    },

    // The widget's booking line: the plug's next departure, whichever source it comes from.
    nextDepartureLine: function (nowIso, plug) {
      if (!plug.next_departure_at) return "No booking";
      var word = plug.next_departure_source === "myweblog" ? "✈ Booked " : "✈ Departure ";
      return word + api.departureLabel(nowIso, plug.next_departure_at);
    },

    // The admin departure cell text. bookingId set means the departure comes from MyWeblog;
    // nextBooking ({booker, booking_type}) may be null or have null fields.
    adminDepartureText: function (nowIso, nextAt, bookingId, nextBooking) {
      if (!nextAt) return "–";
      var label = api.departureLabel(nowIso, nextAt);
      if (bookingId === null || bookingId === undefined) return label;
      var text = "Booked " + label;
      if (nextBooking && nextBooking.booker !== null && nextBooking.booker !== undefined) {
        text += ", " + nextBooking.booker;
      }
      if (nextBooking && nextBooking.booking_type !== null && nextBooking.booking_type !== undefined) {
        text += " (" + nextBooking.booking_type + ")";
      }
      return text;
    },

    preview: function (nowIso, depIso) {
      var now = Date.parse(nowIso);
      var dep = Date.parse(depIso);
      var p = parts(dep);
      var startsNow = dep - 5 * HOUR - 2 * MIN <= now;
      var mins = Math.max(0, Math.floor((dep - now) / MIN));
      var until = mins >= 60 ? Math.floor(mins / 60) + " h " + (mins % 60) + " min" : mins + " min";
      var date = startsNow && p.dayNo === parts(now).dayNo
        ? "Today " + hhmm(dep)
        : p.weekday + " " + p.day + " " + p.month + " " + hhmm(dep);
      return {
        date: date,
        heating: (startsNow ? "now" : hhmm(dep - 5 * HOUR)) + "–" + hhmm(dep + HOUR),
        startsNow: startsNow,
        until: until,
      };
    },

    // The time a new booking opens with: 5 h ahead of the current clock minute (seconds dropped),
    // rounded up to whole 10 minutes. Stockholm is a whole-hour offset from UTC, so rounding the
    // instant rounds the local minutes.
    defaultTime: function (nowIso) {
      var step = 10 * MIN;
      var minute = Math.floor(Date.parse(nowIso) / MIN) * MIN;
      return hhmm(Math.ceil((minute + 5 * HOUR) / step) * step);
    },

    preselect: function (nowIso, depIso) {
      var now = Date.parse(nowIso);
      var dep = Date.parse(depIso);
      if (dep <= now) return { time: "", offset: null };
      var time = hhmm(dep);
      if (api.resolve(nowIso, time, null) === toIso(dep)) return { time: time, offset: null };
      var offset = parts(dep).dayNo - parts(now).dayNo;
      return { time: time, offset: offset >= 1 && offset <= 7 ? offset : null };
    },
  };

  globalThis.mvBooking = api;
})();
