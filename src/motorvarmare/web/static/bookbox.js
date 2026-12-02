// The booking box shared by the widget and admin: title, time, day buttons, the preview with
// its 5 h warning, and the buttons. All text is set with textContent, never as HTML.
// Needs booking.js. The page keeps its own wiring (password field, errors, where the box sits).
(function () {
  "use strict";
  var SVG_NS = "http://www.w3.org/2000/svg";

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function nowIso() { return new Date().toISOString(); }

  function calendarIcon() {
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    ["M4 6h16v14H4z", "M4 10h16", "M8 3v4", "M16 3v4"].forEach(function (d) {
      var path = document.createElementNS(SVG_NS, "path");
      path.setAttribute("d", d);
      svg.appendChild(path);
    });
    return svg;
  }

  // Fills `form` and gives it `form.mvUpdate()`, which recomputes everything from the current
  // time. o.book is { time, offset, departure }; the departure shown is kept in o.book.departure
  // and is exactly what Book/Save sends (never a fresh resolve at click time).
  //   o.name, o.existing  the plug's name and whether it has a booking
  //   o.password          optional node, placed under the preview
  //   o.onChange()        called after the time or the day changed (refresh every open box)
  //   o.onSubmit(iso), o.onRemove(), o.onCancel(), o.error (text shown in the box, or "")
  function fill(form, o) {
    var book = o.book;
    form.appendChild(el("b", "title", (o.existing ? "Booking for " : "Book ") + o.name));

    var timeRow = el("label", "timerow");
    timeRow.appendChild(el("span", "", "Departure"));
    var time = el("input");
    time.type = "text";
    time.value = book.time;
    // The vendored picker (vendor/vanilla-js-timepicker-*): 24 h, minutes in 10-minute steps.
    // The field is read-only, so the picker is the only way in. It opens on click or key, not on
    // focus, so tabbing through the box does not pop it up.
    var picker = new VanillaTimepicker(time, {
      format: "HH:mm",
      minuteStep: 10,
      theme: "light",
      allowManualInput: false,
      openOnFocus: false,
      onChange: function (value) {
        if (value === book.time) return;
        book.time = value;
        o.onChange();
      },
    });
    time.addEventListener("click", function () { picker.open(); });
    time.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " " || event.key === "ArrowDown") {
        event.preventDefault();
        picker.open();
      }
    });
    timeRow.appendChild(time);
    form.appendChild(timeRow);

    var days = el("div", "days");
    var dayNodes = [];
    for (var n = 0; n < 7; n++) {
      var d = el("button", "day");
      d.type = "button";
      (function (btn, index) {
        btn.addEventListener("click", function () {
          var offset = mvBooking.dayButtons(nowIso())[index].offset;
          book.offset = book.offset === offset ? null : offset;
          o.onChange();
        });
      })(d, n);
      dayNodes.push(d);
      days.appendChild(d);
    }
    form.appendChild(days);

    var preview = el("div", "preview");
    form.appendChild(preview);
    if (o.password) form.appendChild(o.password);

    var ok = el("button", "btn");
    ok.type = "submit";
    form.appendChild(ok);
    if (o.existing) {
      var remove = el("button", "btn sec", "Remove");
      remove.appendChild(el("span", "long", " booking"));
      remove.type = "button";
      remove.addEventListener("click", o.onRemove);
      form.appendChild(remove);
    }
    var cancel = el("button", "btn sec", "Cancel");
    cancel.type = "button";
    cancel.addEventListener("click", o.onCancel);
    form.appendChild(cancel);
    if (o.error) form.appendChild(el("div", "err", o.error));

    form.mvUpdate = function () {
      var now = nowIso();
      if (picker.getValue() !== book.time) picker.setValue(book.time);
      var buttons = mvBooking.dayButtons(now);
      dayNodes.forEach(function (node, i) {
        var selected = book.offset === buttons[i].offset;
        node.textContent = buttons[i].label;
        node.classList.toggle("sel", selected);
        node.setAttribute("aria-pressed", String(selected));
      });
      preview.replaceChildren();
      preview.className = "preview";
      var startsNow = false;
      // Without a time the preview stays as an empty line, so the password and the buttons
      // keep their row instead of jumping up beside the day buttons.
      if (!book.time) {
        book.departure = null;
      } else {
        book.departure = mvBooking.resolve(now, book.time, book.offset);
        var p = mvBooking.preview(now, book.departure);
        startsNow = p.startsNow;
        if (startsNow) {
          preview.className = "preview warnbox";
          preview.appendChild(document.createTextNode("⚠ "));
          preview.appendChild(el("b", "", p.date));
          preview.appendChild(document.createTextNode(", in " + p.until +
            " – the heater starts as soon as you book and gets less than 5 h. Heating " +
            p.heating + "."));
        } else {
          preview.appendChild(el("b", "", p.date));
          preview.appendChild(document.createTextNode(" · heating " + p.heating));
        }
      }
      ok.textContent = startsNow ? "Book and start now" : o.existing ? "Save" : "Book";
      ok.disabled = !book.departure;
    };
    form.mvUpdate();

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (book.departure) o.onSubmit(book.departure);
    });
  }

  globalThis.mvBookBox = { fill: fill, calendarIcon: calendarIcon };
})();
