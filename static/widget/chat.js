/*
 * The website chat, inside the iframe. Talks to the CRM over one WebSocket (/ws/widget/<key>/);
 * files go by HTTP upload. The visitor is known by a random token kept in this frame's localStorage.
 * The page around it (loader.js) is told the size to give the iframe, and tells us the page address.
 */
(function () {
  "use strict";

  var cfg = JSON.parse(document.getElementById("chat-config").textContent);
  var T = cfg.t;
  var STORE = "crmchat." + cfg.key;
  var $ = function (id) { return document.getElementById(id); };
  var parentOrigin = "*"; // set from the first message of the page around us

  var state = {
    ws: null,
    ready: false,          // welcome received
    token: load("token"),
    open: sessionLoad("open") === "1",
    unread: 0,
    online: false,
    needsPrechat: false,
    status: null,          // conversation status
    page: null,
    queue: [],             // messages waiting for the socket
    attempts: 0,
    known: {},             // message id -> element
    pending: {},           // client_id -> element
    typingTimer: null,
    typingSent: 0,
    pendingFirst: null,    // pre-chat: the first message, sent once the details are saved
  };

  function load(name) { try { return localStorage.getItem(STORE + "." + name) || ""; } catch (e) { return ""; } }
  function save(name, value) { try { localStorage.setItem(STORE + "." + name, value); } catch (e) { /* storage blocked */ } }
  function sessionLoad(name) { try { return sessionStorage.getItem(STORE + "." + name) || ""; } catch (e) { return ""; } }
  function sessionSave(name, value) { try { sessionStorage.setItem(STORE + "." + name, value); } catch (e) { /* ignore */ } }
  function fmt(text, values) { return String(text).replace(/%\((\w+)\)s/g, function (m, k) { return values[k] !== undefined ? values[k] : m; }); }

  // ------------------------------------------------------------------ page around us
  function toParent(message) {
    message.crmChat = 1;
    if (window.parent !== window) window.parent.postMessage(message, parentOrigin);
  }

  window.addEventListener("message", function (event) {
    if (event.source !== window.parent) return;
    var d = event.data || {};
    if (!d.crmChat) return;
    parentOrigin = event.origin;
    if (d.type === "page" && d.page) {
      var first = !state.page;
      state.page = d.page;
      if (!first) send({ type: "page", url: d.page.url, title: d.page.title });
      else if (!state.ws) connect();
    } else if (d.type === "layout") {
      document.body.classList.toggle("full", !!d.full);
    } else if (d.type === "toggle") {
      setOpen(!!d.open);
    }
  });

  function reportSize() {
    if (state.open) return;
    var box = $("launcher-area").getBoundingClientRect();
    toParent({ type: "size", width: box.width + 24, height: box.height + 24 });
  }

  // ------------------------------------------------------------------ socket
  function connect() {
    if (state.ws) return;
    var url = (location.protocol === "https:" ? "wss://" : "ws://") + location.host + cfg.socket;
    var ws;
    try { ws = new WebSocket(url); } catch (e) { retry(); return; }
    state.ws = ws;
    ws.onopen = function () {
      state.attempts = 0;
      var page = state.page || { url: "", title: "", referrer: "" };
      ws.send(JSON.stringify({ type: "hello", token: state.token, page: page, language: navigator.language || "" }));
    };
    ws.onmessage = function (event) {
      var msg;
      try { msg = JSON.parse(event.data); } catch (e) { return; }
      handle(msg.type, msg.data || {});
    };
    ws.onclose = function (event) {
      state.ws = null;
      state.ready = false;
      setStatus();
      if (event.code === 4404 || event.code === 4410) { toParent({ type: "hide" }); return; }
      retry(event.code === 4429 ? 60000 : 0);
    };
  }

  var retryTimer = null;
  function retry(minimum) {
    clearTimeout(retryTimer);
    state.attempts += 1;
    var wait = Math.max(minimum || 0, Math.min(30000, 1000 * Math.pow(1.8, state.attempts)) * (0.8 + Math.random() * 0.4));
    retryTimer = setTimeout(connect, wait);
  }

  function send(message) {
    if (state.ws && state.ws.readyState === 1 && state.ready) {
      state.ws.send(JSON.stringify(message));
      return true;
    }
    return false;
  }

  setInterval(function () { send({ type: "ping" }); }, 25000);
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && !state.ws) { state.attempts = 0; connect(); }
    if (!document.hidden && state.open) markRead();
  });
  window.addEventListener("online", function () { if (!state.ws) { state.attempts = 0; connect(); } });

  // ------------------------------------------------------------------ server -> visitor
  function handle(type, data) {
    if (type === "welcome") {
      state.ready = true;
      if (data.token) { state.token = data.token; save("token", data.token); }
      state.needsPrechat = !!(data.visitor && data.visitor.needs_prechat);
      state.online = !!data.online;
      state.status = data.conversation ? data.conversation.status : null;
      $("messages").innerHTML = "";
      state.known = {};
      (data.messages || []).forEach(function (m) { addMessage(m, true); });
      // Anything typed while offline goes now (the server ignores repeats).
      Object.keys(state.pending).forEach(function (clientId) {
        var el = state.pending[clientId];
        if (el.__text) send({ type: "message", text: el.__text, client_id: clientId });
      });
      state.queue.splice(0).forEach(send);
      fillPrechat(data.visitor || {});
      render();
      if (state.open) markRead();
      else send({ type: "seen", status: "delivered" });
    } else if (type === "message") {
      var isNew = !state.known[data.id];
      addMessage(data, false);
      if (isNew && data.direction === "out") {
        hideTyping();
        if (state.open && !document.hidden) markRead();
        else {
          send({ type: "seen", status: "delivered" });
          state.unread += 1;
          showPeek(data);
          beep();
        }
        render();
      }
    } else if (type === "typing") {
      if (data.stopped) hideTyping();
      else showTyping(data.name);
    } else if (type === "conversation") {
      state.status = data.status;
      render();
    } else if (type === "online") {
      state.online = !!data.online;
      render();
    } else if (type === "prechat_saved") {
      var errors = data.errors || {};
      var names = Object.keys(errors);
      $("prechat-submit").disabled = false;
      if (names.length) {
        names.forEach(function (name) {
          var field = document.querySelector('#prechat [name="' + name + '"]');
          if (field) field.closest(".field").classList.add("invalid");
        });
        $("prechat-error").textContent = names.map(function (n) { return errors[n]; }).join(" ");
        return;
      }
      state.needsPrechat = false;
      if (state.pendingFirst) { sendText(state.pendingFirst); state.pendingFirst = null; }
      document.querySelector("#prechat textarea[name=message]").value = "";
      render();
    } else if (type === "error") {
      if (data.code === "prechat_required") { state.needsPrechat = true; render(); }
    }
  }

  // ------------------------------------------------------------------ drawing
  function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; });
  }

  function linkify(text) {
    return escapeHtml(text).replace(/\bhttps?:\/\/[^\s<]+[^\s<.,;:!?)"'\]]/g, function (url) {
      return '<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + url + "</a>";
    });
  }

  function timeText(iso) {
    var d = iso ? new Date(iso) : new Date();
    return d.toLocaleTimeString(cfg.language || undefined, { hour: "2-digit", minute: "2-digit" });
  }

  function bubbleHtml(m) {
    var html = "";
    (m.attachments || []).forEach(function (a) {
      var url = escapeHtml(a.url);
      if (/^image\//.test(a.mime)) html += '<a href="' + url + '" target="_blank" rel="noopener"><img src="' + url + '" alt="' + escapeHtml(a.name) + '"></a>';
      else if (/^audio\//.test(a.mime)) html += '<audio controls preload="none" src="' + url + '"></audio>';
      else if (/^video\//.test(a.mime)) html += '<video controls preload="metadata" src="' + url + '"></video>';
      else html += '<a class="file-link" href="' + url + '" target="_blank" rel="noopener">📎 ' + escapeHtml(a.name) + "</a>";
    });
    if (m.body) html += (html ? "<br>" : "") + linkify(m.body);
    return html;
  }

  function addMessage(m, quiet) {
    var el = state.known[m.id];
    var pending = m.client_id && state.pending[m.client_id];
    if (!el && pending) { el = pending; delete state.pending[m.client_id]; }
    var fresh = !el;
    if (!el) el = document.createElement("div");
    el.className = "msg " + (m.direction === "in" ? "msg-out" : "msg-in");
    var meta = timeText(m.created_at);
    if (m.direction === "in" && m.status === "read") meta += " · " + T.seen;
    el.innerHTML = (m.direction === "out" && m.sender ? '<div class="sender">' + escapeHtml(m.sender) + "</div>" : "") +
      '<div class="bubble">' + bubbleHtml(m) + '</div><div class="meta">' + escapeHtml(meta) + "</div>";
    el.__text = null;
    state.known[m.id] = el;
    if (fresh) $("messages").appendChild(el);
    if (!quiet || fresh) scrollDown();
  }

  function newClientId() { return "w" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8); }

  function pendingBubble(text, clientId, label) {
    var el = document.createElement("div");
    el.className = "msg msg-out pending";
    el.innerHTML = '<div class="bubble">' + (label ? escapeHtml(label) : linkify(text)) + '</div><div class="meta">' + escapeHtml(T.sending) + "</div>";
    el.__text = text;
    el.__client = clientId;
    state.pending[clientId] = el;
    $("messages").appendChild(el);
    scrollDown();
    return el;
  }

  function failBubble(el, why) {
    el.classList.remove("pending");
    el.classList.add("failed");
    el.querySelector(".meta").textContent = why || T.failed;
  }

  function scrollDown() { var body = $("body"); body.scrollTop = body.scrollHeight; }

  function setStatus() {
    var box = $("status");
    var text = $("status-text");
    if (!state.ready) { box.className = "head-status"; text.textContent = T.connecting; return; }
    box.className = "head-status" + (state.online ? " online" : "");
    text.textContent = state.online ? T.online : (cfg.offline || "");
  }

  function render() {
    setStatus();
    var hasMessages = $("messages").children.length > 0;
    $("greeting").hidden = !cfg.greeting;
    $("greeting").textContent = cfg.greeting || "";
    var showPrechat = state.ready && state.needsPrechat && cfg.prechatEnabled;
    $("prechat").hidden = !showPrechat;
    $("composer").hidden = showPrechat;
    $("closed-note").hidden = state.status !== "resolved" || !hasMessages;
    $("closed-note").textContent = T.closed;
    var badge = $("badge");
    badge.hidden = !state.unread || state.open;
    badge.textContent = state.unread > 9 ? "9+" : String(state.unread);
    requestAnimationFrame(reportSize);
  }

  // Typing (agent -> visitor)
  function showTyping(name) {
    $("typing-text").textContent = fmt(T.typing, { name: name || "" });
    $("typing").hidden = false;
    scrollDown();
    clearTimeout(state.typingTimer);
    state.typingTimer = setTimeout(hideTyping, 7000);
  }
  function hideTyping() { $("typing").hidden = true; clearTimeout(state.typingTimer); }

  function showPeek(m) {
    if (state.open) return;
    var peek = $("peek");
    peek.innerHTML = (m.sender ? "<strong>" + escapeHtml(m.sender) + "</strong>" : "") + escapeHtml(m.body || T.newMessage);
    peek.hidden = false;
    requestAnimationFrame(reportSize);
  }

  var audio = null;
  function beep() {
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      audio = audio || new Ctx();
      var osc = audio.createOscillator();
      var gain = audio.createGain();
      var now = audio.currentTime;
      osc.frequency.setValueAtTime(880, now);
      gain.gain.setValueAtTime(0.0001, now);
      gain.gain.exponentialRampToValueAtTime(0.08, now + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.3);
      osc.connect(gain);
      gain.connect(audio.destination);
      osc.start(now);
      osc.stop(now + 0.32);
    } catch (e) { /* sound is optional */ }
  }

  // ------------------------------------------------------------------ open / close
  function setOpen(open) {
    state.open = open;
    sessionSave("open", open ? "1" : "");
    document.body.classList.toggle("is-open", open);
    $("panel").hidden = !open;
    $("launcher").setAttribute("aria-expanded", open ? "true" : "false");
    $("launcher").setAttribute("aria-label", open ? T.close : T.open);
    $("peek").hidden = true;
    toParent({ type: "open", open: open });
    if (open) {
      state.unread = 0;
      markRead();
      scrollDown();
      setTimeout(function () {
        var target = state.needsPrechat && cfg.prechatEnabled ? document.querySelector("#prechat input, #prechat textarea") : $("text");
        if (target && window.matchMedia("(min-width: 520px)").matches) target.focus();
      }, 50);
    }
    render();
  }

  function markRead() { if (state.open && !document.hidden) send({ type: "seen", status: "read" }); }

  $("launcher").addEventListener("click", function () { setOpen(!state.open); });
  $("peek").addEventListener("click", function () { setOpen(true); });
  $("close").addEventListener("click", function () { setOpen(false); });
  document.addEventListener("keydown", function (event) { if (event.key === "Escape" && state.open) setOpen(false); });

  // ------------------------------------------------------------------ sending
  function sendText(text) {
    var clientId = newClientId();
    var el = pendingBubble(text, clientId);
    var message = { type: "message", text: text, client_id: clientId };
    if (!send(message)) {
      // Sent when the socket is back (welcome re-sends every pending bubble).
      if (!state.ws) connect();
    }
    setTimeout(function () { if (state.pending[clientId] === el) failBubble(el); }, 20000);
  }

  function uploadFile(file) {
    $("composer-error").textContent = "";
    if (file.size > cfg.maxMb * 1024 * 1024) { $("composer-error").textContent = T.tooBig; return; }
    var clientId = newClientId();
    var el = pendingBubble("", clientId, "📎 " + file.name);
    var form = new FormData();
    form.append("file", file, file.name);
    form.append("client_id", clientId);
    fetch(cfg.upload, { method: "POST", body: form, headers: { "X-Widget-Token": state.token } })
      .then(function (r) { return r.json().then(function (json) { return { ok: r.ok, json: json }; }); })
      .then(function (res) {
        if (!res.ok) {
          var why = res.json.error === "too_big" ? T.tooBig : res.json.error === "file_type" ? T.fileType : T.failed;
          failBubble(el, why);
          el.__text = null;
          if (res.json.error === "prechat_required") { state.needsPrechat = true; render(); }
          return;
        }
        if (res.json.message) addMessage(res.json.message, false);
      })
      .catch(function () { failBubble(el); el.__text = null; });
  }

  var text = $("text");
  function autosize() { text.style.height = "auto"; text.style.height = Math.min(text.scrollHeight, 120) + "px"; }
  text.placeholder = T.placeholder;
  $("send").setAttribute("aria-label", T.send);
  $("attach-label").setAttribute("title", T.attach);
  $("attach-label").setAttribute("aria-label", T.attach);

  $("composer").addEventListener("submit", function (event) {
    event.preventDefault();
    var value = text.value.trim();
    if (!value) return;
    if (state.needsPrechat && cfg.prechatEnabled) { state.pendingFirst = value; render(); return; }
    text.value = "";
    autosize();
    stopTyping();
    sendText(value);
  });
  text.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      $("composer").requestSubmit ? $("composer").requestSubmit() : $("composer").dispatchEvent(new Event("submit", { cancelable: true }));
    }
  });
  text.addEventListener("input", function () {
    autosize();
    if (!text.value.trim()) { stopTyping(); return; }
    var now = Date.now();
    if (now - state.typingSent > 3000) { send({ type: "typing", stopped: false }); state.typingSent = now; }
    clearTimeout(text.__idle);
    text.__idle = setTimeout(stopTyping, 4000);
  });
  function stopTyping() {
    if (state.typingSent) send({ type: "typing", stopped: true });
    state.typingSent = 0;
    clearTimeout(text.__idle);
  }
  $("file").addEventListener("change", function () {
    Array.prototype.forEach.call(this.files, uploadFile);
    this.value = "";
  });
  $("messages").addEventListener("click", function (event) {
    var failed = event.target.closest(".msg.failed");
    if (!failed || !failed.__text) return;
    var value = failed.__text;
    delete state.pending[failed.__client];
    failed.remove();
    sendText(value);
  });

  // ------------------------------------------------------------------ pre-chat form
  function fillPrechat(visitor) {
    var box = $("prechat-fields");
    if (box.dataset.ready) return;
    box.dataset.ready = "1";
    document.querySelector("#prechat .prechat-intro").textContent = T.prechatIntro;
    document.querySelector('#prechat [data-label="message"]').textContent = T.message;
    $("prechat-submit").textContent = T.start;
    var types = { name: "text", email: "email", mobile: "tel" };
    ["name", "email", "mobile"].forEach(function (key) {
      var rule = cfg.prechat[key];
      if (rule === "off") return;
      var label = document.createElement("label");
      label.className = "field";
      label.innerHTML = "<span>" + escapeHtml(T[key]) + (rule === "optional" ? " <small>(" + escapeHtml(T.optional) + ")</small>" : "") + "</span>";
      var input = document.createElement("input");
      input.type = types[key];
      input.name = key;
      input.required = rule === "required";
      input.autocomplete = key === "mobile" ? "tel" : key;
      input.value = visitor[key] || "";
      label.appendChild(input);
      box.appendChild(label);
    });
  }

  $("prechat").addEventListener("submit", function (event) {
    event.preventDefault();
    var form = event.target;
    var ok = true;
    form.querySelectorAll(".field").forEach(function (f) { f.classList.remove("invalid"); });
    form.querySelectorAll("input, textarea").forEach(function (input) {
      if (input.required && !input.value.trim()) { input.closest(".field").classList.add("invalid"); ok = false; }
    });
    if (!ok) { $("prechat-error").textContent = T.required; return; }
    $("prechat-error").textContent = "";
    state.pendingFirst = form.elements.message.value.trim();
    $("prechat-submit").disabled = true;
    var details = { type: "prechat" };
    ["name", "email", "mobile"].forEach(function (key) { if (form.elements[key]) details[key] = form.elements[key].value.trim(); });
    if (!send(details)) { $("prechat-submit").disabled = false; $("prechat-error").textContent = T.connecting; }
  });

  // ------------------------------------------------------------------ start
  document.body.classList.toggle("is-open", state.open);
  $("panel").hidden = !state.open;
  $("launcher").setAttribute("aria-label", state.open ? T.close : T.open);
  render();
  toParent({ type: "ready" });
  if (state.open) toParent({ type: "open", open: true });
  // Opened directly (not inside a website): connect without waiting for the page address.
  if (window.parent === window) connect();
  else setTimeout(function () { if (!state.ws) connect(); }, 1200);
  window.addEventListener("resize", function () { requestAnimationFrame(reportSize); });
})();
