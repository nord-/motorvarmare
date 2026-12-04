// MyWeblog texts for the admin page: aircraft labels and options, fetch status, error lines.
// Uses mvBooking.departureLabel for day labels (load booking.js first).
(function () {
  "use strict";

  function aircraftLabel(obj) {
    if (obj.registration === null || obj.registration === undefined) return "#" + obj.id;
    return obj.type_designator ? obj.registration + " · " + obj.type_designator : obj.registration;
  }

  function byRegistration(a, b) {
    var ra = a.registration || "";
    var rb = b.registration || "";
    return ra < rb ? -1 : ra > rb ? 1 : a.id - b.id;
  }

  // Options for the Aircraft select: none, the active objects, and the linked one if it is
  // inactive or no longer in MyWeblog (so the current link is always shown).
  function aircraftOptions(objects, linkedId) {
    var linked = linkedId === null || linkedId === undefined ? null : linkedId;
    var options = [{ value: "", label: "– none –" }];
    var found = false;
    objects.slice().sort(byRegistration).forEach(function (obj) {
      var isLinked = obj.id === linked;
      if (isLinked) found = true;
      if (obj.active) {
        options.push({ value: String(obj.id), label: aircraftLabel(obj) });
      } else if (isLinked) {
        options.push({ value: String(obj.id), label: aircraftLabel(obj) + " (inactive)" });
      }
    });
    if (linked !== null && !found) {
      options.push({ value: String(linked), label: "#" + linked + " (not in MyWeblog)" });
    }
    return options;
  }

  function statusText(nowIso, mw) {
    if (!mw.next_at) return "MyWeblog: not fetched yet";
    var fetched = mw.fetched_at ? "fetched " + mvBooking.departureLabel(nowIso, mw.fetched_at)
                                : "not fetched yet";
    return "MyWeblog: " + fetched + " · next " + mvBooking.departureLabel(nowIso, mw.next_at);
  }

  function errorLines(nowIso, mw) {
    var lines = [];
    if (!mw.online) lines.push("The MyWeblog service is not running");
    var line = mw.error === "unauthorized" ? "MyWeblog: the API key was rejected"
             : mw.error === "unavailable" ? "MyWeblog is not responding" : null;
    if (line) {
      if (mw.fetched_at) {
        line += " – using bookings fetched " + mvBooking.departureLabel(nowIso, mw.fetched_at);
      }
      lines.push(line);
    }
    return lines;
  }

  // The link command's fields for an Aircraft select value: linking an aircraft turns
  // following on; "– none –" (value "") keeps the current setting.
  function linkChoice(value, currentFollow) {
    if (value === "") return { object_id: null, follow: currentFollow };
    return { object_id: Number(value), follow: true };
  }

  globalThis.mvMyweblog = {
    linkChoice: linkChoice,
    aircraftLabel: aircraftLabel,
    aircraftOptions: aircraftOptions,
    statusText: statusText,
    errorLines: errorLines,
  };
})();
