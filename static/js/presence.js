/*
 * Who is online: rows with data-presence-user="<user id>" show a live green / yellow / grey dot.
 * The server sends a full snapshot on every (re)connect, then changes as they happen.
 */
(function () {
  "use strict";

  var rt = window.crmRealtime;
  if (!rt) return;

  var online = new Set();
  var availability = {};
  var COLORS = { online: "bg-green", away: "bg-yellow", offline: "bg-secondary" };

  document.querySelectorAll("[data-presence-user]").forEach(function (row) {
    availability[row.getAttribute("data-presence-user")] = row.getAttribute("data-availability") || "online";
  });

  function shownState(userId) {
    if (!online.has(userId)) return "offline";
    var value = availability[userId] || "online";
    return value === "offline" ? "offline" : value;
  }

  function render() {
    var connected = 0;
    document.querySelectorAll("[data-presence-user]").forEach(function (row) {
      var userId = Number(row.getAttribute("data-presence-user"));
      var shown = shownState(userId);
      if (online.has(userId)) connected += 1;
      var dot = row.querySelector(".presence-dot");
      if (dot) dot.className = "badge presence-dot " + COLORS[shown];
      var label = row.querySelector(".presence-label");
      if (label) label.textContent = label.getAttribute("data-label-" + shown) || shown;
      row.setAttribute("data-presence-state", shown);
    });
    document.querySelectorAll("[data-online-count]").forEach(function (el) { el.textContent = connected; });
  }

  function renderSelf(value) {
    document.querySelectorAll("[data-self-availability]").forEach(function (el) {
      el.setAttribute("data-self-availability", value);
    });
  }

  rt.on("presence.snapshot", function (data) {
    online = new Set(data.online || []);
    render();
  });
  rt.on("presence.changed", function (data) {
    if (data.online) online.add(data.user_id);
    else online.delete(data.user_id);
    if (data.availability) availability[data.user_id] = data.availability;
    render();
  });
  rt.on("presence.availability", function (data) {
    availability[data.user_id] = data.availability;
    if (data.user_id === rt.config.userId) renderSelf(data.availability);
    render();
  });

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-set-availability]");
    if (button) renderSelf(button.getAttribute("data-set-availability"));
  });

  render();
})();
