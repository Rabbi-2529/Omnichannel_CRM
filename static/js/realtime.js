/*
 * Real-time connection: one WebSocket per browser tab (/ws/app/).
 *
 * - Reconnects by itself (1 s, 2 s, 4 s ... up to 30 s, with jitter), and at once when the
 *   network comes back or the tab becomes visible again.
 * - Heartbeat: a ping every 25 s; no pong within 10 s = the socket is dead, reconnect.
 * - After every (re)connect the "open" event fires; each module sends a "sync" there to get
 *   whatever it missed while disconnected, so no event is lost.
 *
 * Other scripts:   window.crmRealtime.on("notification.new", function (data) { ... })
 * or DOM events:   window.addEventListener("rt:notification.new", function (e) { e.detail ... })
 */
(function () {
  "use strict";

  var configEl = document.getElementById("crm-realtime");
  if (!configEl || !("WebSocket" in window)) return;
  var cfg = JSON.parse(configEl.textContent);

  var ws = null;
  var attempts = 0;
  var everOpened = false;
  var stopped = false;
  var heartbeatTimer = null;
  var pongTimer = null;
  var reconnectTimer = null;
  var pingSentAt = 0;
  var heartbeatSeconds = cfg.heartbeat || 25;
  var handlers = {};
  var state = "connecting";
  var leavingAt = 0;
  window.addEventListener("beforeunload", function () { leavingAt = performance.now(); });

  function emit(type, data) {
    (handlers[type] || []).forEach(function (fn) {
      try { fn(data); } catch (err) { console.error("[realtime] handler for " + type + " failed", err); }
    });
    window.dispatchEvent(new CustomEvent("rt:" + type, { detail: data }));
    window.dispatchEvent(new CustomEvent("rt:event", { detail: { type: type, data: data } }));
  }

  function labelOf(el, name) {
    return el.getAttribute("data-label-" + name) || name;
  }

  function setState(next) {
    state = next;
    document.querySelectorAll("[data-rt-status]").forEach(function (el) {
      el.setAttribute("data-state", next);
      el.title = labelOf(el, next);
    });
    document.querySelectorAll("[data-rt-state-text]").forEach(function (el) {
      el.textContent = labelOf(el, next);
      el.setAttribute("data-state", next);
    });
    emit("state", { state: next });
  }

  function socketUrl() {
    return (location.protocol === "https:" ? "wss://" : "ws://") + location.host + cfg.path;
  }

  function send(message) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(message));
      return true;
    }
    return false;
  }

  function ping() {
    if (!send({ type: "ping" })) return;
    pingSentAt = performance.now();
    clearTimeout(pongTimer);
    pongTimer = setTimeout(function () {
      if (ws) ws.close(4000, "no pong");
    }, 10000);
  }

  function startHeartbeat() {
    stopHeartbeat();
    heartbeatTimer = setInterval(ping, heartbeatSeconds * 1000);
  }

  function stopHeartbeat() {
    clearInterval(heartbeatTimer);
    clearTimeout(pongTimer);
  }

  function scheduleReconnect() {
    attempts += 1;
    var base = Math.min(30000, 1000 * Math.pow(2, Math.min(attempts - 1, 5)));
    var delay = base / 2 + Math.random() * (base / 2);
    clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(connect, delay);
  }

  function connect() {
    clearTimeout(reconnectTimer);
    if (stopped) return;
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    setState(everOpened ? "reconnecting" : "connecting");

    var socket;
    try {
      socket = new WebSocket(socketUrl());
    } catch (err) {
      scheduleReconnect();
      return;
    }
    ws = socket;

    socket.onopen = function () {
      attempts = 0;
      setState("online");
      startHeartbeat();
      ping();
      if (everOpened) emit("reconnected", {});
      everOpened = true;
      emit("open", {});
    };

    socket.onmessage = function (event) {
      var message;
      try { message = JSON.parse(event.data); } catch (err) { return; }
      if (message.type === "pong") {
        clearTimeout(pongTimer);
        var ms = Math.round(performance.now() - pingSentAt);
        document.querySelectorAll("[data-rt-latency]").forEach(function (el) { el.textContent = ms + " ms"; });
        emit("latency", { ms: ms });
        return;
      }
      if (message.type === "force_logout") {
        // This tab is already loading another page (e.g. a form that changed the session was just
        // sent): let that page load; it checks the session itself.
        if (leavingAt && performance.now() - leavingAt < 5000) return;
        stopped = true;
        stopHeartbeat();
        window.location.href = cfg.loginUrl;
        return;
      }
      if (message.type === "hello" && message.data && message.data.heartbeat) {
        heartbeatSeconds = message.data.heartbeat;
        startHeartbeat();
      }
      emit(message.type, message.data || {});
    };

    socket.onclose = function () {
      if (ws === socket) ws = null;
      stopHeartbeat();
      if (stopped) return;
      setState("reconnecting");
      scheduleReconnect();
    };
  }

  function reconnectNow() {
    if (!ws && !stopped) {
      attempts = 0;
      connect();
    }
  }

  window.addEventListener("online", reconnectNow);
  window.addEventListener("pageshow", function (event) { if (event.persisted) reconnectNow(); });
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) return;
    if (!ws) reconnectNow();
    else ping();
  });

  window.crmRealtime = {
    config: cfg,
    on: function (type, fn) { (handlers[type] = handlers[type] || []).push(fn); },
    send: send,
    get state() { return state; },
  };

  // Start after every deferred script has registered its handlers.
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", connect);
  else connect();
})();
