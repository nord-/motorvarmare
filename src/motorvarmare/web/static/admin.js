// The admin page. All text is set with textContent, never as HTML.
(function () {
  "use strict";

  var POLL_MS = 5000;
  var SVG_NS = "http://www.w3.org/2000/svg";
  var ERROR_MS = 8000;
  var NAME_MAX = 20;   // same cap as core
  var GENERIC_ERROR = "Something went wrong – try again";
  var timeFmt = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Stockholm", hour: "2-digit", minute: "2-digit",
  });

  var root = document.getElementById("admin");
  var state = {
    data: null,          // latest successful response from /admin/api/state
    fetchFailed: false,
    confirming: null,    // id of the plug whose removal awaits confirmation
    dragging: false,
    error: "",           // latest error from a command
  };

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function fmtTime(value) {
    return timeFmt.format(new Date(value));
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

  function relativeTime(value) {
    var seconds = Math.max(0, Math.round((Date.now() - new Date(value).getTime()) / 1000));
    if (seconds < 5) return "just now";
    if (seconds < 60) return seconds + " s ago";
    if (seconds < 3600) return Math.floor(seconds / 60) + " min ago";
    if (seconds < 86400) return Math.floor(seconds / 3600) + " h ago";
    return Math.floor(seconds / 86400) + " d ago";
  }

  function isLocked() {
    var d = state.data;
    return !d || !d.core_online || d.stale || state.fetchFailed;
  }

  // The page is not redrawn while a field, a confirmation or a drag is active.
  function busy() {
    var active = document.activeElement;
    var typing = !!active && active.tagName === "INPUT" && root.contains(active);
    return typing || state.confirming !== null || state.dragging;
  }

  // ---- commands ----

  function goToLogin() {
    window.location.href = "/login";
  }

  var FETCH_TIMEOUT_MS = 15000;

  // An AbortController that fires after FETCH_TIMEOUT_MS so a hanging request cannot freeze the page.
  function withTimeout() {
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, FETCH_TIMEOUT_MS);
    return { signal: controller.signal, done: function () { clearTimeout(timer); } };
  }

  function post(path, body) {
    var guard = withTimeout();
    return fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: guard.signal,
    }).then(function (resp) {
      if (resp.status === 401) { goToLogin(); return null; }
      return resp.json().catch(function () { return {}; }).then(function (json) {
        return { status: resp.status, json: json };
      });
    }).then(function (result) { guard.done(); return result; },
            function (err) { guard.done(); throw err; });
  }

  function command(body) {
    state.error = "";
    return post("/admin/api/command", body)
      .catch(function () { return { status: 0, json: {} }; })
      .then(function (result) {
        if (result === null) return;
        if (result.status !== 200) {
          var shown = result.json.message || GENERIC_ERROR;
          state.error = shown;
          // The error stays for a while, but only if no newer one has replaced it.
          setTimeout(function () {
            if (state.error === shown) { state.error = ""; updateChrome(); }
          }, ERROR_MS);
        }
      })
      .then(fetchState);
  }

  // ---- drawing ----

  function discoveredRow(d) {
    var row = el("div", "new");
    row.appendChild(el("b", "", "New plug discovered"));
    row.appendChild(el("span", "mono", d.prefix));
    row.appendChild(el("span", "muted", "connected " + fmtTime(d.first_seen)));
    var input = el("input", "nm");
    input.type = "text";
    input.placeholder = "Name";
    input.maxLength = NAME_MAX;
    input.setAttribute("aria-label", "Name of " + d.prefix);
    row.appendChild(input);
    var add = el("button", "btn", "Add");
    add.type = "button";
    add.disabled = isLocked();
    function adopt() {
      input.blur();  // release focus so the page can be redrawn once the plug is adopted
      command({ action: "adopt", prefix: d.prefix, name: input.value.trim() });
    }
    add.addEventListener("click", adopt);
    input.addEventListener("keydown", function (event) {
      if (event.key === "Enter") { event.preventDefault(); adopt(); }
    });
    row.appendChild(add);
    return row;
  }

  function td(className, text) {
    return el("td", className, text);
  }

  function statusText(s) {
    if (!s || !s.reachable) return "No contact";
    if (s.output) return s.auto_off_at ? "On · off at " + fmtTime(s.auto_off_at) : "On";
    return "Off";
  }

  function powerCell(s) {
    var cell = td("");
    if (!s || !s.reachable) {
      var nc = el("span", "pwr nc");
      nc.appendChild(powerIcon());
      cell.appendChild(nc);
      return cell;
    }
    var btn = el("button", "pwr " + (s.output ? "on" : "off"));
    btn.type = "button";
    btn.setAttribute("aria-label", s.output ? "Turn off " + s.name : "Turn on " + s.name);
    btn.disabled = isLocked();
    btn.appendChild(powerIcon());
    btn.addEventListener("click", function () {
      command({ action: s.output ? "off" : "on", plug: s.id });
    });
    cell.appendChild(btn);
    return cell;
  }

  function nameCell(plug) {
    var cell = td("");
    var input = el("input", "nm");
    input.type = "text";
    input.value = plug.name;
    input.maxLength = NAME_MAX;
    input.setAttribute("aria-label", "Name");
    input.addEventListener("keydown", function (event) {
      if (event.key === "Enter") { event.preventDefault(); input.blur(); }
      if (event.key === "Escape") { input.value = plug.name; input.blur(); }
    });
    input.addEventListener("blur", function () {
      var name = input.value.trim();
      if (name === "" || name === plug.name) {
        input.value = plug.name;
        fetchState();
        return;
      }
      command({ action: "rename", plug: plug.id, name: name });
    });
    cell.appendChild(input);
    return cell;
  }

  function powerText(s) {
    if (!s || !s.reachable) return td("muted", "–");
    if (s.output && s.low_power) return td("bad", Math.round(s.apower) + " W ⚠");
    if (typeof s.apower !== "number") return td("muted", "–");
    return td(s.output ? "" : "muted", Math.round(s.apower) + " W");
  }

  function autoOffText(s) {
    if (!s || !s.reachable) return td("muted", "–");
    if (s.auto_off_ok === true && typeof s.auto_off_delay === "number") {
      return td("ok", "✓ " + delayText(s.auto_off_delay));
    }
    if (s.auto_off_ok === false) return td("bad", "⚠ off");
    // Reachable but never read: the adopt-time configuration may not have been applied.
    return td("bad", "⚠ unknown");
  }

  function removeCell(plug, s) {
    var cell = td("act");
    if (state.confirming === plug.id) {
      var text = "Remove " + plug.name + "? " +
        (s && s.output ? "It is on and will stay on." : "The plug is not affected.");
      cell.appendChild(el("span", "confirm-text", text));
      var yes = el("button", "btn", "Remove");
      yes.type = "button";
      yes.addEventListener("click", function () {
        state.confirming = null;
        command({ action: "remove", plug: plug.id });
      });
      var no = el("button", "btn sec", "Cancel");
      no.type = "button";
      no.addEventListener("click", function () { state.confirming = null; render(); });
      cell.appendChild(yes);
      cell.appendChild(no);
      return cell;
    }
    var btn = el("button", "btn sec", "Remove");
    btn.type = "button";
    btn.addEventListener("click", function () { state.confirming = plug.id; render(true); });
    cell.appendChild(btn);
    return cell;
  }

  var dragged = null;

  function plugRow(plug, s, tbody) {
    var tr = el("tr");
    tr.dataset.id = plug.id;

    var handle = td("handle", "⋮⋮");
    handle.title = "Drag to change the order";
    handle.addEventListener("mousedown", function () { tr.draggable = true; });
    handle.addEventListener("mouseup", function () { tr.draggable = false; });
    tr.addEventListener("dragstart", function (event) {
      dragged = tr;
      state.dragging = true;
      tr.classList.add("dragging");
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", plug.id);
    });
    tr.addEventListener("dragend", function () {
      tr.draggable = false;
      tr.classList.remove("dragging");
      state.dragging = false;
      dragged = null;
      var order = Array.prototype.map.call(tbody.children, function (r) { return r.dataset.id; });
      var before = state.data.config.plugs.map(function (p) { return p.id; });
      if (order.join("\n") !== before.join("\n")) command({ action: "reorder", order: order });
      else render();
    });
    tr.appendChild(handle);

    tr.appendChild(powerCell(s));
    tr.appendChild(nameCell(plug));
    tr.appendChild(td(!s || !s.reachable ? "muted" : "", statusText(s)));
    tr.appendChild(powerText(s));
    tr.appendChild(autoOffText(s));
    var reachable = s && s.reachable;
    tr.appendChild(td(reachable ? "" : "muted",
                      reachable && typeof s.rssi === "number" ? s.rssi + " dBm" : "–"));
    var seen = s && s.last_seen ? relativeTime(s.last_seen) : "–";
    tr.appendChild(td(reachable ? "" : (s && s.last_seen ? "bad" : "muted"), seen));
    var pf = td("mono", plug.prefix);
    pf.appendChild(document.createElement("br"));
    pf.appendChild(document.createTextNode(s && s.fw ? s.fw : "–"));
    tr.appendChild(pf);
    tr.appendChild(removeCell(plug, s));
    return tr;
  }

  function plugTable() {
    var panel = el("div", "panel");
    panel.appendChild(el("h5", "", "Plugs"));
    var plugs = state.data && state.data.config ? state.data.config.plugs : [];
    if (plugs.length === 0) {
      panel.appendChild(el("p", "muted", "No plugs have been adopted yet."));
      return panel;
    }
    var statuses = {};
    ((state.data.state && state.data.state.plugs) || []).forEach(function (s) {
      statuses[s.id] = s;
    });
    var wrap = el("div", "scroll");
    var table = el("table");
    var head = el("tr");
    ["", "", "Name", "Status", "Power", "auto_off", "WiFi", "Last heard",
     "Prefix / firmware", ""].forEach(function (h) { head.appendChild(el("th", "", h)); });
    table.appendChild(el("thead")).appendChild(head);
    var tbody = el("tbody");
    tbody.addEventListener("dragover", function (event) {
      if (!dragged) return;
      event.preventDefault();
      var target = event.target.closest("tr");
      if (!target || target === dragged || target.parentNode !== tbody) return;
      var rect = target.getBoundingClientRect();
      var after = event.clientY > rect.top + rect.height / 2;
      tbody.insertBefore(dragged, after ? target.nextSibling : target);
    });
    tbody.addEventListener("drop", function (event) { event.preventDefault(); });
    plugs.forEach(function (plug) { tbody.appendChild(plugRow(plug, statuses[plug.id], tbody)); });
    table.appendChild(tbody);
    wrap.appendChild(table);
    panel.appendChild(wrap);
    return panel;
  }

  // Fixed shell: top bar, error bar, discovered plugs, table and system row.
  var errorBar = el("div", "errbar");
  errorBar.setAttribute("role", "alert");
  var discovered = el("div", "disc");
  var tableHost = el("div");
  var sys = el("div", "sys");
  var shell = el("div", "ad");
  var top = el("div", "top");
  top.appendChild(el("b", "", "Engine heaters · admin"));
  var logout = el("a", "", "Log out");
  logout.href = "/login";
  logout.addEventListener("click", function (event) {
    event.preventDefault();
    post("/logout", {}).then(goToLogin, goToLogin);
  });
  top.appendChild(logout);
  var body = el("div", "body");
  [errorBar, discovered, tableHost, sys].forEach(function (n) { body.appendChild(n); });
  shell.appendChild(top);
  shell.appendChild(body);
  root.appendChild(shell);

  function sysItem(label, valueNode) {
    var item = el("span", "", label + ": ");
    item.appendChild(valueNode);
    return item;
  }

  function updateChrome() {
    var d = state.data;
    errorBar.hidden = !(state.error || state.fetchFailed);
    errorBar.textContent = state.fetchFailed ? "Could not fetch status – retrying" : state.error;

    var items = [];
    if (d) {
      items.push(sysItem("Core", el("b", d.core_online ? "ok" : "bad",
                                      d.core_online ? "online" : "offline")));
      var age = d.state_age_seconds;
      items.push(el("span", d.stale ? "bad" : "",
                    "Status: " + (typeof age === "number" ? Math.round(age) + " s old"
                                                          : "none received")));
      if (d.public_url) {
        var url = el("span", "mono", d.public_url.replace(/\/+$/, "") + "/widget");
        items.push(sysItem("Widget", url));
      }
    }
    sys.replaceChildren.apply(sys, items);
  }

  function render(force) {
    updateChrome();
    if (!force && busy()) return;
    var d = state.data;
    var items = ((d && d.state && d.state.discovered) || []).map(discoveredRow);
    discovered.replaceChildren.apply(discovered, items);
    tableHost.replaceChildren(plugTable());
  }

  var seq = 0;
  var inFlight = 0;

  function fetchState() {
    var mine = ++seq;
    inFlight++;
    var guard = withTimeout();
    return fetch("/admin/api/state", { cache: "no-store", signal: guard.signal })
      .then(function (resp) {
        if (resp.status === 401) { goToLogin(); return { data: undefined }; }
        if (!resp.ok) throw new Error("status " + resp.status);
        return resp.text().then(function (text) { return { data: JSON.parse(text) }; });
      })
      .catch(function () { return null; })  // network error, timeout, bad status or bad JSON
      .then(function (result) {
        guard.done();
        inFlight--;
        if (mine !== seq) return;
        if (result === null) {
          state.fetchFailed = true;
        } else if (result.data !== undefined) {
          state.fetchFailed = false;
          state.data = result.data;
        }
        render();
      });
  }

  render();
  fetchState();
  setInterval(function () { if (inFlight === 0) fetchState(); }, POLL_MS);
})();
