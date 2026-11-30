// The widget UI. All text is set with textContent, never as HTML.
(function () {
  "use strict";

  var POLL_MS = 10000;
  var SVG_NS = "http://www.w3.org/2000/svg";
  var timeFmt = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Stockholm", hour: "2-digit", minute: "2-digit",
  });

  var ERROR_TEXT = {
    401: "Wrong password",
    429: "Too many attempts – wait a minute",
    504: "The plug did not respond",
    409: "The plug has no contact",
    503: "Control is not responding right now",
    404: "The plug no longer exists – reload the page",
  };
  var GENERIC_ERROR = "Something went wrong – try again";

  var root = document.getElementById("widget");
  var state = {
    status: null,        // latest successful response from /api/status
    fetchFailed: false,
    updatedAt: null,     // Date of the latest successful fetch
    selected: null,      // id of the plug whose confirmation box is open
    draft: "",           // the password while it is being typed (memory only)
    pending: {},         // id -> true while the command and the next fetch are in progress
    errors: {},          // id -> error text
  };

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function fmtTime(value) {
    return timeFmt.format(typeof value === "string" ? new Date(value) : value);
  }

  function powerIcon() {
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    ["M12 3v8", "M6.3 7.2a8 8 0 1 0 11.4 0"].forEach(function (d) {
      var path = document.createElementNS(SVG_NS, "path");
      path.setAttribute("d", d);
      svg.appendChild(path);
    });
    return svg;
  }

  function delayText(seconds) {
    if (seconds % 3600 === 0) return seconds / 3600 + " h";
    return Math.round(seconds / 60) + " min";
  }

  function autoOffLine(plug) {
    if (plug.auto_off_ok === true && typeof plug.auto_off_delay === "number") {
      return "Turns off automatically after " + delayText(plug.auto_off_delay);
    }
    if (plug.auto_off_ok === false) return "Does not turn off automatically";
    return null;
  }

  function isLocked() {
    var s = state.status;
    return !s || !s.core_online || s.stale || state.fetchFailed;
  }

  function statusLine(plug) {
    if (!plug.reachable) return { text: "No contact", dim: true, label: "" };
    if (plug.output) {
      return { text: plug.auto_off_at ? "On · off at " + fmtTime(plug.auto_off_at) : "On",
               dim: true, label: "" };
    }
    if (plug.next_on_at) {
      var label = globalThis.mvDayLabel(new Date().toISOString(), plug.next_on_at);
      return { text: "Turns on " + fmtTime(plug.next_on_at), dim: false, label: label };
    }
    return { text: "Off", dim: false, label: "" };
  }

  function metaNode(plug) {
    var meta = el("div", "meta");
    if (!plug.reachable) return meta;
    if (plug.output) {
      if (plug.low_power) {
        meta.appendChild(el("span", "warn", Math.round(plug.apower) + " W ⚠"));
        meta.appendChild(el("span", "warn long", " drawing no power"));
      } else if (typeof plug.apower === "number") {
        meta.textContent = Math.round(plug.apower) + " W";
      }
    }
    return meta;
  }

  function closeConfirm() {
    state.selected = null;
    state.draft = "";
  }

  function openConfirm(plug) {
    if (state.selected === plug.id) {
      closeConfirm();
    } else {
      state.selected = plug.id;
      state.draft = "";
      delete state.errors[plug.id];
    }
    render(true);
  }

  function confirmBox(plug, className) {
    var form = el("form", "confirm " + className);
    var turningOn = !plug.output;
    form.appendChild(el("b", "", (turningOn ? "Turn on " : "Turn off ") + plug.name + " now?"));
    var line = turningOn ? autoOffLine(plug) : null;
    if (line) form.appendChild(el("span", "meta hint", line));
    var input = el("input");
    input.type = "password";
    input.placeholder = "Password";
    input.setAttribute("autocomplete", "current-password");
    input.value = state.draft;
    input.addEventListener("input", function () {
      state.draft = input.value;
      var others = root.querySelectorAll(".confirm input");
      for (var i = 0; i < others.length; i++) {
        if (others[i] !== input) others[i].value = state.draft;
      }
    });
    form.appendChild(input);
    var ok = el("button", "btn", turningOn ? "Turn on" : "Turn off");
    ok.type = "submit";
    form.appendChild(ok);
    var cancel = el("button", "btn sec", "Cancel");
    cancel.type = "button";
    cancel.addEventListener("click", function () { closeConfirm(); render(); });
    form.appendChild(cancel);
    if (state.errors[plug.id]) form.appendChild(el("div", "err", state.errors[plug.id]));
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      state.draft = input.value;
      submit(plug, turningOn);
    });
    return form;
  }

  function card(plug) {
    var info = statusLine(plug);
    var locked = isLocked();
    var cls = "c" + (plug.id === state.selected ? " sel" : "") +
              (plug.reachable ? "" : " unreachable");
    var node = el("div", cls);

    var btn = el("button", "pwr " + (!plug.reachable ? "nc" : plug.output ? "on" : "off"));
    btn.type = "button";
    btn.setAttribute("aria-label", plug.name);
    btn.appendChild(powerIcon());
    if (state.pending[plug.id]) btn.classList.add("pend");
    if (!plug.reachable || locked || state.pending[plug.id]) btn.disabled = true;
    btn.addEventListener("click", function () { openConfirm(plug); });
    node.appendChild(btn);

    var mid = el("div", "mid");
    mid.appendChild(el("div", "reg", plug.name));
    var ontime = el("div", "ontime" + (info.dim ? " dim" : ""), info.text);
    if (info.label) ontime.appendChild(el("span", "daylbl", " " + info.label));
    mid.appendChild(ontime);
    node.appendChild(mid);
    node.appendChild(metaNode(plug));

    var open = plug.id === state.selected && !locked;
    if (open) node.appendChild(confirmBox(plug, "in-card"));
    if (!open && state.errors[plug.id]) node.appendChild(el("div", "err", state.errors[plug.id]));
    return node;
  }

  // Fixed shell: heading, banner, content and footer. Only the content is rebuilt.
  var banner = el("div", "banner", "Control is not responding right now");
  banner.setAttribute("role", "alert");
  var content = el("div", "content");
  var foot = el("div", "foot");
  var shell = el("div", "w");
  shell.appendChild(el("h4", "", "Engine heaters"));
  [banner, content, foot].forEach(function (n) { shell.appendChild(n); });
  root.appendChild(shell);

  function updateChrome() {
    banner.hidden = !(isLocked() && (state.status || state.fetchFailed));
    foot.hidden = !state.updatedAt;
    foot.textContent = state.updatedAt ? "Updated " + fmtTime(state.updatedAt) : "";
  }

  function render(focus) {
    var s = state.status;
    updateChrome();
    var nodes = [];
    if (s && s.plugs && s.plugs.length === 0) {
      nodes.push(el("p", "empty", "No engine heaters are configured"));
    } else if (s && s.plugs) {
      var row = el("div", "row");
      var selectedPlug = null;
      s.plugs.forEach(function (plug) {
        row.appendChild(card(plug));
        if (plug.id === state.selected) selectedPlug = plug;
      });
      nodes.push(row);
      if (selectedPlug && !isLocked()) nodes.push(confirmBox(selectedPlug, "below"));
    }

    var active = document.activeElement;
    var hadFocus = !!active && active.tagName === "INPUT";
    content.replaceChildren.apply(content, nodes);
    if (focus || hadFocus) {
      var inputs = content.querySelectorAll(".confirm input");
      for (var i = 0; i < inputs.length; i++) {
        if (inputs[i].offsetParent !== null) { inputs[i].focus(); break; }
      }
    }
  }

  var FETCH_TIMEOUT_MS = 15000;

  // An AbortController that fires after FETCH_TIMEOUT_MS so a hanging request cannot freeze polling.
  function withTimeout() {
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, FETCH_TIMEOUT_MS);
    return { signal: controller.signal, done: function () { clearTimeout(timer); } };
  }

  var seq = 0;       // latest started fetch; older responses are discarded
  var inFlight = 0;
  var lastJson = null;

  function fetchStatus() {
    var mine = ++seq;
    inFlight++;
    var guard = withTimeout();
    return fetch("/api/status", { cache: "no-store", signal: guard.signal })
      .then(function (resp) {
        if (!resp.ok) throw new Error("status " + resp.status);
        return resp.text();
      })
      .then(function (text) { return { text: text, data: JSON.parse(text) }; })
      .catch(function () { return null; })  // network error, timeout, bad status or bad JSON
      .then(function (result) {
        guard.done();
        inFlight--;
        if (mine !== seq) return;
        var wasLocked = isLocked();
        var changed;
        if (result === null) {
          changed = !state.fetchFailed;
          state.fetchFailed = true;
        } else {
          changed = result.text !== lastJson || state.fetchFailed;
          lastJson = result.text;
          state.status = result.data;
          state.fetchFailed = false;
          // An old reading must not carry a fresh time.
          if (!result.data.stale && result.data.core_online) state.updatedAt = new Date();
        }
        // Do not redraw while a confirmation box is open (protects the cursor, IME and
        // password managers), unless the locked state changes.
        if (changed && (state.selected === null || isLocked() !== wasLocked)) render();
        else updateChrome();
      });
  }

  function submit(plug, turningOn) {
    var password = state.draft;
    var id = plug.id;
    closeConfirm();
    delete state.errors[id];
    state.pending[id] = true;
    render();
    var guard = withTimeout();
    fetch("/api/plug/" + encodeURIComponent(id) + "/" + (turningOn ? "on" : "off"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: password }),
      signal: guard.signal,
    })
      .then(function (resp) { return resp.status; }, function () { return 0; })
      .then(function (status) {
        guard.done();
        if (status === 200) return;
        state.errors[id] = ERROR_TEXT[status] || GENERIC_ERROR;
        if (status === 401 || status === 429) state.selected = id;
      })
      .then(fetchStatus)
      .then(function () {
        delete state.pending[id];
        render(state.selected === id);
      });
  }

  render();
  fetchStatus();
  setInterval(function () { if (inFlight === 0) fetchStatus(); }, POLL_MS);
})();
