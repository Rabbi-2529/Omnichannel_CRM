/*
 * The inbox page (templates/inbox/inbox.html). Everything is live over the WebSocket; nothing polls.
 *
 *   list    : reloads (debounced) on inbox.conversation / inbox.message; filters and folders;
 *             "typing…" in the row while someone types.
 *   thread  : inbox.message → fetch only the new items (?after=<last message>); inbox.status → redraw
 *             those bubbles (?ids=); older messages on demand (?before=).
 *   header and side panel are live regions (app.js) refreshed on inbox.conversation.
 *   composer: reply / internal note, Enter to send, optimistic bubble, files (pick, paste, drop),
 *             emoji, "/" saved replies, "@" mentions in notes, SMS part counter, WhatsApp
 *             template-only mode outside the 24-hour window, drafts per conversation, typing signal.
 */
(function () {
  "use strict";

  var shell = document.getElementById("inbox");
  if (!shell) return;
  var rt = window.crmRealtime;
  var data = JSON.parse((document.getElementById("inbox-data") || {}).textContent || "{}");
  var T = data.i18n || {};
  var me = data.me || {};
  var csrf = (document.querySelector("meta[name=csrf-token]") || {}).content || "";

  // A back/forward step reloads the page: the inbox keeps live state that a snapshot cannot hold.
  if (window.htmx) {
    window.htmx.config.historyCacheSize = 0;
    window.htmx.config.refreshOnHistoryMiss = true;
  }

  function fmt(text, values) {
    return String(text || "").replace(/%\((\w+)\)s/g, function (m, key) { return values[key] !== undefined ? values[key] : m; });
  }

  function escapeHtml(text) {
    var div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
  }

  function post(url, form) {
    return fetch(url, {
      method: "POST",
      body: form,
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrf, "X-Requested-With": "XMLHttpRequest" },
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (json) {
        if (!response.ok) throw new Error(json.error || T.failed);
        return json;
      });
    });
  }

  function getJson(url) {
    return fetch(url, { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } }).then(function (r) {
      if (!r.ok || r.redirected) throw new Error("status " + r.status);
      return r.json();
    });
  }

  function flashError(text) {
    var area = document.getElementById("toast-area");
    var template = document.getElementById("toast-template");
    if (!area || !template) { window.alert(text); return; }
    var node = template.content.firstElementChild.cloneNode(true);
    node.classList.add("toast-danger");
    node.querySelector("[data-toast-title]").textContent = text;
    node.querySelector("[data-toast-body]").textContent = "";
    area.appendChild(node);
    var Toast = (window.tabler && (window.tabler.Toast || (window.tabler.bootstrap && window.tabler.bootstrap.Toast))) || (window.bootstrap && window.bootstrap.Toast);
    if (Toast) { node.addEventListener("hidden.bs.toast", function () { node.remove(); }); new Toast(node).show(); }
    else { node.classList.add("show"); setTimeout(function () { node.remove(); }, 6000); }
  }

  function main() { return document.getElementById("inbox-main"); }
  function currentId() { var m = main(); return m ? m.getAttribute("data-conversation") || "" : ""; }

  // ------------------------------------------------------------------ list
  var filters = document.getElementById("inbox-filters");
  var listTimer = null;
  var countsTimer = null;

  function listParams(page) {
    var params = new URLSearchParams();
    new FormData(filters).forEach(function (value, key) { if (value) params.append(key, value); });
    if (page) params.set("page", page);
    params.set("active", currentId());
    return params;
  }

  function reloadList(opts) {
    opts = opts || {};
    var list = document.getElementById("inbox-list");
    if (!list) return;
    var box = list.querySelector(".inbox-items");
    var scroll = box ? box.scrollTop : 0;
    fetch(shell.getAttribute("data-list-url") + "?" + listParams().toString(), { credentials: "same-origin" })
      .then(function (r) { if (!r.ok || r.redirected) throw new Error(); return r.text(); })
      .then(function (html) {
        var fresh = new DOMParser().parseFromString(html, "text/html").getElementById("inbox-list");
        var now = document.getElementById("inbox-list");
        if (!fresh || !now) return;
        now.replaceWith(fresh);
        if (window.htmx) window.htmx.process(fresh);
        var freshBox = fresh.querySelector(".inbox-items");
        if (freshBox && !opts.top) freshBox.scrollTop = scroll;
        restoreTyping();
      })
      .catch(function () { /* the next event tries again */ });
    if (opts.url !== false) {
      var params = listParams();
      params.delete("active");
      ["folder", "status"].forEach(function (key) {
        if ((key === "folder" && params.get(key) === "mine") || (key === "status" && params.get(key) === "open")) params.delete(key);
      });
      var query = params.toString();
      history.replaceState(history.state, "", location.pathname + (query ? "?" + query : ""));
    }
  }

  function scheduleList(delay) {
    clearTimeout(listTimer);
    listTimer = setTimeout(function () {
      if (document.hidden) { listStale = true; return; }
      reloadList({ url: false });
    }, delay === undefined ? 300 : delay);
  }
  var listStale = false;

  function scheduleCounts() {
    clearTimeout(countsTimer);
    countsTimer = setTimeout(function () {
      getJson(shell.getAttribute("data-counts-url")).then(function (counts) {
        document.querySelectorAll("[data-inbox-badge]").forEach(function (el) {
          el.textContent = counts.badge > 99 ? "99+" : String(counts.badge);
          el.classList.toggle("d-none", !counts.badge);
        });
      }).catch(function () {});
    }, 500);
  }

  if (filters) {
    var searchTimer = null;
    filters.addEventListener("input", function (event) {
      if (event.target.name !== "q") return;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(function () { reloadList({ top: true }); }, 300);
    });
    filters.addEventListener("change", function (event) {
      if (event.target.name === "unread") event.target.closest("label").classList.toggle("active", event.target.checked);
      if (event.target.name !== "q") reloadList({ top: true });
    });
  }

  document.addEventListener("click", function (event) {
    var folder = event.target.closest("[data-folder]");
    if (folder && shell.contains(folder)) {
      event.preventDefault();
      filters.elements.folder.value = folder.getAttribute("data-folder");
      reloadList({ top: true });
      return;
    }
    var more = event.target.closest("[data-list-more]");
    if (more) {
      more.disabled = true;
      fetch(shell.getAttribute("data-list-url") + "?" + listParams(more.getAttribute("data-list-more")).toString(), { credentials: "same-origin" })
        .then(function (r) { return r.text(); })
        .then(function (html) {
          var fresh = new DOMParser().parseFromString(html, "text/html");
          var box = document.querySelector("#inbox-list .inbox-items");
          more.remove();
          fresh.querySelectorAll(".inbox-items > *").forEach(function (node) {
            var id = node.getAttribute("data-conversation");
            if (id && box.querySelector('[data-conversation="' + id + '"]')) return;
            box.appendChild(node);
          });
          if (window.htmx) window.htmx.process(box);
        });
    }
  });

  function markActive() {
    var id = currentId();
    document.querySelectorAll("#inbox-list .inbox-item").forEach(function (el) {
      var active = el.getAttribute("data-conversation") === id;
      el.classList.toggle("active", active);
      if (active) {
        el.classList.remove("is-unread");
        var badge = el.querySelector(".inbox-unread");
        if (badge) badge.remove();
      }
    });
    shell.classList.toggle("has-conversation", !!id);
  }

  // Someone typing, shown in the list row and above the composer.
  var typingState = {};   // conversation id -> {name, note, visitor, timer}

  function restoreTyping() {
    Object.keys(typingState).forEach(function (id) { showRowTyping(id, true); });
  }

  function showRowTyping(id, on) {
    var row = document.querySelector('#inbox-list [data-conversation="' + id + '"]');
    if (!row) return;
    var typing = row.querySelector("[data-typing]");
    var preview = row.querySelector("[data-preview]");
    if (typing) typing.hidden = !on;
    if (preview) preview.hidden = on;
  }

  function showThreadTyping() {
    var box = document.getElementById("thread-typing");
    if (!box) return;
    var state = typingState[currentId()];
    if (!state) { box.hidden = true; return; }
    box.querySelector("[data-typing-text]").textContent = fmt(state.note ? T.noting : T.typing, { name: state.name });
    box.classList.toggle("is-note", !!state.note);
    var wasHidden = box.hidden;
    box.hidden = false;
    if (wasHidden && nearBottom()) scrollToBottom();
  }

  function onTyping(d) {
    if (!d || !d.conversation) return;
    if (!d.visitor && String(d.user_id) === String(me.id)) return;
    var id = d.conversation;
    var state = typingState[id];
    if (state) clearTimeout(state.timer);
    if (d.stopped) {
      delete typingState[id];
    } else {
      typingState[id] = {
        name: d.name || "",
        note: !!d.note,
        visitor: !!d.visitor,
        timer: setTimeout(function () { delete typingState[id]; showRowTyping(id, false); if (id === currentId()) showThreadTyping(); }, 7000),
      };
    }
    showRowTyping(id, !!typingState[id]);
    if (id === currentId()) showThreadTyping();
  }

  // ------------------------------------------------------------------ thread
  function thread() { return document.getElementById("inbox-thread"); }
  function items() { return document.getElementById("thread-items"); }

  function nearBottom() {
    var t = thread();
    return !t || t.scrollHeight - t.scrollTop - t.clientHeight < 140;
  }

  function scrollToBottom() {
    var t = thread();
    if (t) t.scrollTop = t.scrollHeight;
    var pill = document.getElementById("thread-new");
    if (pill) pill.hidden = true;
  }

  function lastMessageId() {
    var all = items() ? items().querySelectorAll("[data-message]") : [];
    return all.length ? all[all.length - 1].getAttribute("data-message") : "";
  }

  function firstMessageId() {
    var first = items() ? items().querySelector("[data-message]") : null;
    return first ? first.getAttribute("data-message") : "";
  }

  function dedupeDays() {
    var seen = {};
    items().querySelectorAll(".thread-day").forEach(function (el) {
      var day = el.getAttribute("data-day");
      if (seen[day]) el.remove();
      else seen[day] = true;
    });
  }

  function parseChunk(html) {
    var tpl = document.createElement("template");
    tpl.innerHTML = html;
    return tpl.content;
  }

  // Put fetched bubbles in place: replace ones already shown (and my optimistic copy), skip known events.
  function placeNodes(fragment, where) {
    var box = items();
    var added = false;
    var nodes = Array.prototype.slice.call(fragment.children);
    var anchor = where === "top" ? box.firstElementChild : null;
    nodes.forEach(function (node) {
      var messageId = node.getAttribute("data-message");
      var eventId = node.getAttribute("data-event");
      var clientId = node.getAttribute("data-client");
      if (messageId) {
        var existing = document.getElementById("msg-" + messageId);
        if (existing) { existing.replaceWith(node); return; }
        if (clientId) {
          var pending = box.querySelector('.msg.is-pending[data-client="' + clientId + '"]');
          if (pending) { pending.replaceWith(node); return; }
        }
      } else if (eventId && box.querySelector('[data-event="' + eventId + '"]')) {
        return;
      }
      if (where === "top") box.insertBefore(node, anchor);
      else {
        // New items go above my bubbles that are still on their way.
        var firstPending = box.querySelector(".msg.is-pending");
        box.insertBefore(node, firstPending);
      }
      added = true;
    });
    dedupeDays();
    prepareFrames(box);
    return added;
  }

  var fetchingNew = false;
  var fetchAgain = false;
  var readPending = false;

  function fetchNew() {
    var m = main();
    if (!m || !items()) return;
    if (fetchingNew) { fetchAgain = true; return; }
    fetchingNew = true;
    var visible = !document.hidden;
    var url = m.getAttribute("data-messages-url") + "?after=" + encodeURIComponent(lastMessageId()) + (visible ? "&read=1" : "");
    var stick = nearBottom();
    var id = currentId();
    getJson(url).then(function (json) {
      if (id !== currentId()) return;
      if (!visible) readPending = true;
      var added = placeNodes(parseChunk(json.html), "bottom");
      if (!added) return;
      if (stick) scrollToBottom();
      else { var pill = document.getElementById("thread-new"); if (pill) pill.hidden = false; }
    }).catch(function () {}).then(function () {
      fetchingNew = false;
      if (fetchAgain) { fetchAgain = false; fetchNew(); }
    });
  }

  var redrawIds = {};
  var redrawTimer = null;
  function redrawMessage(id) {
    redrawIds[id] = true;
    clearTimeout(redrawTimer);
    redrawTimer = setTimeout(function () {
      var ids = Object.keys(redrawIds);
      redrawIds = {};
      var m = main();
      if (!m || !ids.length) return;
      getJson(m.getAttribute("data-messages-url") + "?ids=" + ids.join(",")).then(function (json) {
        var fragment = parseChunk(json.html);
        fragment.querySelectorAll(".thread-day").forEach(function (el) { el.remove(); });
        Array.prototype.slice.call(fragment.children).forEach(function (node) {
          var existing = document.getElementById(node.id);
          if (existing) existing.replaceWith(node);
        });
        prepareFrames(items());
      }).catch(function () {});
    }, 150);
  }

  function loadOlder(button) {
    var m = main();
    var before = firstMessageId();
    if (!m || !before) return;
    button.disabled = true;
    var t = thread();
    var fromBottom = t.scrollHeight - t.scrollTop;
    getJson(m.getAttribute("data-messages-url") + "?before=" + encodeURIComponent(before)).then(function (json) {
      placeNodes(parseChunk(json.html), "top");
      t.scrollTop = t.scrollHeight - fromBottom;
      if (!json.more) button.parentElement.remove();
      else button.disabled = false;
    }).catch(function () { button.disabled = false; });
  }

  // Full emails open in a sandboxed frame only when asked for.
  function prepareFrames(root) {
    (root || document).querySelectorAll("details.msg-email").forEach(function (details) {
      if (details.dataset.ready) return;
      details.dataset.ready = "1";
      details.addEventListener("toggle", function () {
        var frame = details.querySelector("iframe");
        if (details.open && frame && !frame.src) {
          frame.src = frame.getAttribute("data-src");
          frame.addEventListener("load", function () {
            try { frame.style.height = Math.min(900, frame.contentDocument.body.scrollHeight + 24) + "px"; } catch (err) { frame.style.height = "480px"; }
          });
        }
      });
    });
  }

  // ------------------------------------------------------------------ header actions
  function actionDone(json, el) {
    if (el && el.hasAttribute("data-leave")) {
      location.href = shell.getAttribute("data-inbox-url");
    }
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-inbox-post]");
    if (button && shell.contains(button)) {
      event.preventDefault();
      var form = new FormData();
      if (button.dataset.field) form.append(button.dataset.field, button.dataset.value || "");
      if (button.dataset.until) form.append("until", button.dataset.until);
      button.disabled = true;
      post(button.getAttribute("data-inbox-post"), form)
        .then(function (json) { actionDone(json, button); })
        .catch(function (err) { flashError(err.message); })
        .then(function () { button.disabled = false; });
      var menu = button.closest(".dropdown-menu");
      if (menu && window.bootstrap) {
        var toggle = menu.parentElement.querySelector("[data-bs-toggle=dropdown]");
        var Dropdown = (window.tabler && window.tabler.bootstrap && window.tabler.bootstrap.Dropdown) || window.bootstrap.Dropdown;
        if (toggle && Dropdown) Dropdown.getOrCreateInstance(toggle).hide();
      }
      return;
    }
    var custom = event.target.closest("[data-snooze-custom]");
    if (custom) {
      var input = custom.parentElement.querySelector("[data-snooze-at]");
      if (!input || !input.value) { if (input) input.focus(); return; }
      var f = new FormData();
      f.append("status", "snoozed");
      f.append("until", input.value);
      post(custom.getAttribute("data-snooze-custom"), f).catch(function (err) { flashError(err.message); });
      return;
    }
    var retry = event.target.closest("[data-retry]");
    if (retry) {
      var m = main();
      retry.disabled = true;
      var url = m.getAttribute("data-retry-url").replace("00000000-0000-0000-0000-000000000000", retry.getAttribute("data-retry"));
      post(url, new FormData()).catch(function (err) { flashError(err.message); retry.disabled = false; });
      return;
    }
    if (event.target.closest("[data-load-older]")) { loadOlder(event.target.closest("[data-load-older]")); return; }
    if (event.target.closest("#thread-new")) { scrollToBottom(); return; }
    if (event.target.closest("[data-toggle-side]")) {
      shell.classList.toggle("side-hidden");
      try { localStorage.setItem("inbox.sideHidden", shell.classList.contains("side-hidden") ? "1" : ""); } catch (err) { /* private mode */ }
    }
  });

  document.addEventListener("change", function (event) {
    var select = event.target.closest("select[data-inbox-action]");
    if (!select || !shell.contains(select)) return;
    var form = new FormData();
    Array.prototype.forEach.call(select.selectedOptions, function (option) { form.append(select.name, option.value); });
    if (!select.selectedOptions.length) form.append(select.name, "");
    post(select.getAttribute("data-inbox-action"), form).catch(function (err) { flashError(err.message); });
  });

  try { if (localStorage.getItem("inbox.sideHidden")) shell.classList.add("side-hidden"); } catch (err) { /* ignore */ }

  // ------------------------------------------------------------------ composer
  var EMOJI = "😀 😃 😄 😁 😆 😅 😂 🙂 😉 😊 😇 🥰 😍 😘 😋 😎 🤗 🤔 🤝 👍 👎 👏 🙏 💪 👋 🙌 👌 ✌️ 🤞 ❤️ 💙 💚 💛 🧡 💜 🔥 ⭐ ✨ 🎉 🎁 ✅ ❌ ⚠️ ❓ ❗ 💡 📞 📧 📦 🚚 🛒 💳 🕒 📅 📍 🏠 🙁 😢 😭 😡 😴 🤒 🙄 😬 😮 🥳 🤩 💯 🆗 ➡️ ⬅️ 🔔 📝 📎".split(" ");

  var composerState = { files: [], mentions: {}, popup: null, popupIndex: 0, typingSent: 0, typingTimer: null };

  function composer() { return document.getElementById("composer"); }
  function input() { var c = composer(); return c ? c.querySelector("[data-composer-input]") : null; }
  function mode() { var c = composer(); return c ? c.getAttribute("data-mode") : "reply"; }

  function draftKey() { return "inbox.draft." + currentId() + "." + mode(); }

  function autosize() {
    var el = input();
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 220) + "px";
  }

  function setMode(value) {
    var c = composer();
    if (!c) return;
    saveDraft();
    c.setAttribute("data-mode", value);
    c.classList.toggle("is-note", value === "note");
    c.querySelectorAll("[data-mode-tab]").forEach(function (tab) { tab.classList.toggle("active", tab.getAttribute("data-mode-tab") === value); });
    var el = input();
    el.placeholder = el.getAttribute("data-placeholder-" + value) || el.placeholder;
    c.querySelector("[data-send-label-reply]").hidden = value === "note";
    c.querySelector("[data-send-label-note]").hidden = value !== "note";
    var templateOnly = c.hasAttribute("data-template-only") && value === "reply";
    var panel = c.querySelector("[data-template-panel]");
    if (panel) panel.hidden = !templateOnly;
    c.querySelector("[data-text-panel]").classList.toggle("is-hidden", templateOnly);
    var attach = c.querySelector("[data-attach-button]");
    if (attach) attach.hidden = value === "note";
    var hint = c.querySelector("[data-hint-reply]");
    if (hint) hint.hidden = value === "note";
    closePopup();
    restoreDraft();
    updateCounter();
    if (!templateOnly) el.focus();
  }

  function saveDraft() {
    var el = input();
    if (!el || !currentId()) return;
    try {
      if (el.value.trim()) sessionStorage.setItem(draftKey(), el.value);
      else sessionStorage.removeItem(draftKey());
    } catch (err) { /* storage full or off */ }
  }

  function restoreDraft() {
    var el = input();
    if (!el) return;
    var saved = "";
    try { saved = sessionStorage.getItem(draftKey()) || ""; } catch (err) { /* ignore */ }
    el.value = saved;
    autosize();
  }

  function initComposer() {
    var c = composer();
    if (!c || c.dataset.ready) return;
    c.dataset.ready = "1";
    composerState.files = [];
    composerState.mentions = {};
    var emoji = c.querySelector("[data-emoji]");
    if (emoji) {
      emoji.innerHTML = EMOJI.map(function (e) { return '<button type="button" class="composer-emoji-btn" data-emoji-pick>' + e + "</button>"; }).join("");
    }
    setMode(c.getAttribute("data-mode") || "reply");
    renderFiles();
    scheduleWindowEnd();
  }

  // When the reply window closes while the page is open, draw the composer again (template-only).
  var windowTimer = null;
  function scheduleWindowEnd() {
    clearTimeout(windowTimer);
    var c = composer();
    var ends = c && c.getAttribute("data-window-ends");
    if (!ends) return;
    var wait = new Date(ends).getTime() - Date.now();
    if (wait > 0 && wait < 2147483000) windowTimer = setTimeout(reloadComposer, wait + 1000);
  }

  function reloadComposer() {
    var m = main();
    var c = composer();
    if (!m || !c) return;
    saveDraft();
    fetch(m.getAttribute("data-composer-url"), { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error(); return r.text(); })
      .then(function (html) {
        var fresh = new DOMParser().parseFromString(html, "text/html").getElementById("composer");
        var now = composer();
        if (!fresh || !now) return;
        var keepMode = now.getAttribute("data-mode");
        document.dispatchEvent(new CustomEvent("crm:before-swap", { detail: { root: now } }));
        now.replaceWith(fresh);
        if (fresh.querySelector('[data-mode-tab="' + keepMode + '"]')) fresh.setAttribute("data-mode", keepMode);
        document.dispatchEvent(new CustomEvent("crm:content", { detail: { root: fresh } }));
        initComposer();
      }).catch(function () {});
  }

  function insertAtCaret(text) {
    var el = input();
    if (!el) return;
    var start = el.selectionStart || 0;
    var end = el.selectionEnd || 0;
    el.value = el.value.slice(0, start) + text + el.value.slice(end);
    el.selectionStart = el.selectionEnd = start + text.length;
    el.focus();
    autosize();
    updateCounter();
    saveDraft();
  }

  // ---- files
  function addFiles(list) {
    var c = composer();
    if (!c || c.getAttribute("data-files") !== "1" || mode() === "note") return;
    var maxMb = Math.min(parseFloat(c.getAttribute("data-max-mb")) || 16, data.maxUploadMb || 16);
    Array.prototype.forEach.call(list, function (file) {
      if (composerState.files.length >= 10) { showError(T.tooMany); return; }
      if (file.size > maxMb * 1024 * 1024) { showError(fmt(T.tooBig, { name: file.name, mb: maxMb })); return; }
      composerState.files.push(file);
    });
    renderFiles();
  }

  function renderFiles() {
    var c = composer();
    if (!c) return;
    var box = c.querySelector("[data-attachments]");
    box.innerHTML = "";
    composerState.files.forEach(function (file, index) {
      var chip = document.createElement("span");
      chip.className = "composer-file";
      if (/^image\//.test(file.type)) {
        var img = document.createElement("img");
        img.src = URL.createObjectURL(file);
        img.onload = function () { URL.revokeObjectURL(img.src); };
        chip.appendChild(img);
      } else {
        chip.insertAdjacentHTML("beforeend", '<i class="ti ti-file"></i>');
      }
      var name = document.createElement("span");
      name.className = "text-truncate";
      name.textContent = file.name;
      chip.appendChild(name);
      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "btn-close btn-close-sm";
      remove.setAttribute("aria-label", T.remove || "Remove");
      remove.addEventListener("click", function () { composerState.files.splice(index, 1); renderFiles(); });
      chip.appendChild(remove);
      box.appendChild(chip);
    });
    box.hidden = !composerState.files.length;
  }

  function showError(text) {
    var c = composer();
    var el = c && c.querySelector("[data-composer-error]");
    if (!el) return;
    el.textContent = text || "";
    clearTimeout(showError.timer);
    if (text) showError.timer = setTimeout(function () { el.textContent = ""; }, 8000);
  }

  // ---- SMS counter (same rules as sms_server: anything past ASCII = Unicode)
  function updateCounter() {
    var c = composer();
    var el = c && c.querySelector("[data-sms-counter]");
    if (!el) return;
    if (mode() === "note") { el.textContent = ""; return; }
    var text = input().value;
    var length = Array.from(text).length;
    var unicode = /[^\x00-\x7F]/.test(text);
    var parts = !length ? 0 : unicode ? (length <= 70 ? 1 : Math.ceil(length / 67)) : (length <= 160 ? 1 : Math.ceil(length / 153));
    var out = fmt(T.smsParts, { length: length, parts: parts });
    if (unicode) out += " · " + T.smsUnicode;
    var rate = parseFloat(c.getAttribute("data-sms-rate"));
    if (rate && parts) out += " · " + fmt(T.smsCost, { cost: (rate * parts).toFixed(2) });
    el.textContent = out;
    el.classList.toggle("text-orange", parts > 1);
  }

  // ---- "/" saved replies and "@" mentions
  function caretContext() {
    var el = input();
    var before = el.value.slice(0, el.selectionStart || 0);
    var slash = /(^|\s)\/([\w-]{0,30})$/.exec(before);
    if (slash && mode() === "reply") return { kind: "canned", query: slash[2].toLowerCase(), start: before.length - slash[2].length - 1 };
    var at = /(^|\s)@([^\s@]{0,30})$/.exec(before);
    if (at && mode() === "note") return { kind: "people", query: at[2].toLowerCase(), start: before.length - at[2].length - 1 };
    return null;
  }

  function openPopup() {
    var ctx = caretContext();
    var c = composer();
    var box = c && c.querySelector("[data-popup]");
    if (!box) return;
    if (!ctx) { closePopup(); return; }
    var options;
    if (ctx.kind === "canned") {
      options = (data.canned || []).filter(function (item) {
        return !ctx.query || item.shortcut.toLowerCase().indexOf(ctx.query) !== -1 || item.title.toLowerCase().indexOf(ctx.query) !== -1;
      }).slice(0, 8).map(function (item) {
        return { label: "/" + item.shortcut, detail: item.title + " — " + item.body.slice(0, 80), value: item };
      });
    } else {
      options = (data.people || []).filter(function (p) {
        return String(p.id) !== String(me.id) && (!ctx.query || p.name.toLowerCase().indexOf(ctx.query) !== -1);
      }).slice(0, 8).map(function (p) { return { label: "@" + p.name, detail: "", value: p }; });
    }
    composerState.popup = { ctx: ctx, options: options };
    composerState.popupIndex = 0;
    if (!options.length) {
      box.innerHTML = '<div class="composer-popup-empty">' + escapeHtml(ctx.kind === "canned" ? T.noCanned : T.noPeople) + "</div>";
    } else {
      box.innerHTML = options.map(function (o, i) {
        return '<button type="button" role="option" class="composer-popup-item' + (i === 0 ? " active" : "") + '" data-popup-index="' + i + '">' +
          "<strong>" + escapeHtml(o.label) + "</strong>" + (o.detail ? '<span class="text-secondary">' + escapeHtml(o.detail) + "</span>" : "") + "</button>";
      }).join("");
    }
    box.hidden = false;
  }

  function closePopup() {
    composerState.popup = null;
    var c = composer();
    var box = c && c.querySelector("[data-popup]");
    if (box) box.hidden = true;
  }

  function movePopup(step) {
    var popup = composerState.popup;
    if (!popup || !popup.options.length) return;
    composerState.popupIndex = (composerState.popupIndex + step + popup.options.length) % popup.options.length;
    composer().querySelectorAll(".composer-popup-item").forEach(function (el, i) { el.classList.toggle("active", i === composerState.popupIndex); });
  }

  function choosePopup(index) {
    var popup = composerState.popup;
    if (!popup || !popup.options[index]) return;
    var option = popup.options[index];
    var el = input();
    var caret = el.selectionStart || 0;
    var text;
    if (popup.ctx.kind === "canned") {
      var contactName = (main() && main().getAttribute("data-title")) || "";
      text = option.value.body
        .replace(/\{name\}/g, contactName)
        .replace(/\{first_name\}/g, contactName.split(" ")[0] || "")
        .replace(/\{agent\}/g, me.first || me.name || "");
    } else {
      text = "@" + option.value.name + " ";
      composerState.mentions[option.value.id] = option.value.name;
    }
    el.value = el.value.slice(0, popup.ctx.start) + text + el.value.slice(caret);
    el.selectionStart = el.selectionEnd = popup.ctx.start + text.length;
    closePopup();
    autosize();
    updateCounter();
    saveDraft();
    el.focus();
  }

  // ---- typing signal to colleagues (and the website visitor for replies)
  function sendTyping(stopped) {
    var id = currentId();
    if (!rt || !id) return;
    var now = Date.now();
    clearTimeout(composerState.typingTimer);
    if (stopped) {
      if (composerState.typingSent) rt.send({ type: "inbox.typing", conversation: id, note: mode() === "note", stopped: true });
      composerState.typingSent = 0;
      return;
    }
    if (now - composerState.typingSent > 3000) {
      rt.send({ type: "inbox.typing", conversation: id, note: mode() === "note", stopped: false });
      composerState.typingSent = now;
    }
    composerState.typingTimer = setTimeout(function () { sendTyping(true); }, 4000);
  }

  // ---- templates (outside the reply window)
  function updateTemplate() {
    var c = composer();
    var select = c && c.querySelector("[data-template-select]");
    if (!select) return;
    var option = select.selectedOptions[0];
    var box = c.querySelector("[data-template-variables]");
    var preview = c.querySelector("[data-template-preview]");
    var count = option && option.value ? parseInt(option.getAttribute("data-variables"), 10) || 0 : 0;
    var existing = box.querySelectorAll("input").length;
    if (existing !== count) {
      box.innerHTML = "";
      for (var i = 1; i <= count; i++) {
        var field = document.createElement("input");
        field.name = "variables";
        field.className = "form-control form-control-sm mb-1";
        field.placeholder = "{{" + i + "}}";
        field.required = true;
        box.appendChild(field);
      }
    }
    if (!option || !option.value) { preview.textContent = preview.getAttribute("data-empty") || preview.textContent; return; }
    var values = Array.prototype.map.call(box.querySelectorAll("input"), function (f) { return f.value; });
    preview.textContent = option.getAttribute("data-body").replace(/\{\{\s*(\d+)\s*\}\}/g, function (m, n) { return values[n - 1] || m; });
  }

  // ---- sending
  function newClientId() {
    return "c" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  }

  function optimisticBubble(text, clientId, note, fileCount) {
    var node = document.createElement("div");
    node.className = "msg msg-out is-pending" + (note ? " msg-note" : "");
    node.setAttribute("data-client", clientId);
    var files = fileCount ? '<div class="msg-file is-loading"><i class="ti ti-paperclip"></i><span>' + fileCount + " ×</span></div>" : "";
    node.innerHTML = '<div class="msg-bubble">' + files + (text ? '<div class="msg-text">' + escapeHtml(text).replace(/\n/g, "<br>") + "</div>" : "") +
      '<div class="msg-meta"><span class="msg-status status-queued"><i class="ti ti-clock"></i></span></div></div>';
    items().appendChild(node);
    scrollToBottom();
    return node;
  }

  function submit() {
    var c = composer();
    if (!c || c.dataset.busy) return;
    var note = mode() === "note";
    var templateOnly = !note && c.hasAttribute("data-template-only");
    var el = input();
    var body = el.value.trim();
    var form = new FormData();
    var clientId = newClientId();
    var preview = body;
    if (templateOnly) {
      var select = c.querySelector("[data-template-select]");
      if (!select || !select.value) { showError(select ? (select.getAttribute("data-placeholder") || "") : ""); return; }
      form.append("template", select.value);
      var missing = false;
      c.querySelectorAll("[data-template-variables] input").forEach(function (f) { if (!f.value.trim()) missing = true; form.append("variables", f.value.trim()); });
      if (missing) { c.querySelector("[data-template-variables] input:invalid, [data-template-variables] input").focus(); return; }
      preview = c.querySelector("[data-template-preview]").textContent;
    } else {
      if (!body && (note || !composerState.files.length)) { el.focus(); return; }
      form.append("body", body);
    }
    form.append("client_id", clientId);
    if (note) {
      Object.keys(composerState.mentions).forEach(function (id) {
        if (body.indexOf("@" + composerState.mentions[id]) !== -1) form.append("mentions", id);
      });
    } else {
      composerState.files.forEach(function (file) { form.append("files", file, file.name); });
    }
    var bubble = optimisticBubble(preview, clientId, note, note ? 0 : composerState.files.length);
    var sentFiles = composerState.files.slice();
    c.dataset.busy = "1";
    c.querySelector("[data-send-button]").disabled = true;
    // Clear at once: the next message can be typed while this one goes.
    el.value = "";
    autosize();
    composerState.files = [];
    composerState.mentions = {};
    renderFiles();
    updateCounter();
    try { sessionStorage.removeItem(draftKey()); } catch (err) { /* ignore */ }
    sendTyping(true);
    showError("");
    post(c.getAttribute(note ? "data-note-url" : "data-send-url"), form).then(function (json) {
      var existing = document.getElementById("msg-" + json.id);
      if (existing) { bubble.remove(); return; }
      var fragment = parseChunk(json.html);
      fragment.querySelectorAll(".thread-day").forEach(function (d) {
        if (items().querySelector('.thread-day[data-day="' + d.getAttribute("data-day") + '"]')) d.remove();
      });
      var nodes = Array.prototype.slice.call(fragment.children);
      bubble.replaceWith.apply(bubble, nodes);
      prepareFrames(items());
      if (templateOnly) reloadComposer();
    }).catch(function (err) {
      bubble.remove();
      if (!el.value) { el.value = body; autosize(); }
      if (!composerState.files.length) { composerState.files = sentFiles; renderFiles(); }
      showError(err.message || T.failed);
    }).then(function () {
      var now = composer();
      if (now) { delete now.dataset.busy; now.querySelector("[data-send-button]").disabled = false; }
      updateCounter();
    });
  }

  document.addEventListener("submit", function (event) {
    if (event.target.id !== "composer") return;
    event.preventDefault();
    submit();
  });

  document.addEventListener("click", function (event) {
    var tab = event.target.closest("[data-mode-tab]");
    if (tab && composer() && composer().contains(tab)) { setMode(tab.getAttribute("data-mode-tab")); return; }
    var emoji = event.target.closest("[data-emoji-pick]");
    if (emoji) { insertAtCaret(emoji.textContent); return; }
    if (event.target.closest("[data-canned-button]")) {
      if (mode() !== "reply") setMode("reply");
      var el = input();
      var before = el.value.slice(0, el.selectionStart || 0);
      insertAtCaret(before && !/\s$/.test(before) ? " /" : "/");
      openPopup();
      return;
    }
    var option = event.target.closest("[data-popup-index]");
    if (option) { choosePopup(parseInt(option.getAttribute("data-popup-index"), 10)); return; }
    if (composerState.popup && !event.target.closest("[data-popup]") && event.target !== input()) closePopup();
  });

  document.addEventListener("input", function (event) {
    if (event.target.matches && event.target.matches("[data-composer-input]")) {
      autosize();
      updateCounter();
      openPopup();
      saveDraft();
      if (event.target.value.trim()) sendTyping(false);
      else sendTyping(true);
      return;
    }
    if (event.target.closest && event.target.closest("[data-template-variables]")) updateTemplate();
  });

  document.addEventListener("change", function (event) {
    if (event.target.matches && event.target.matches("[data-file-input]")) {
      addFiles(event.target.files);
      event.target.value = "";
      return;
    }
    if (event.target.matches && event.target.matches("[data-template-select]")) updateTemplate();
  });

  document.addEventListener("keydown", function (event) {
    if (!event.target.matches || !event.target.matches("[data-composer-input]")) return;
    var popup = composerState.popup;
    if (popup && popup.options.length) {
      if (event.key === "ArrowDown") { event.preventDefault(); movePopup(1); return; }
      if (event.key === "ArrowUp") { event.preventDefault(); movePopup(-1); return; }
      if (event.key === "Enter" || event.key === "Tab") { event.preventDefault(); choosePopup(composerState.popupIndex); return; }
    }
    if (event.key === "Escape" && popup) { closePopup(); return; }
    if (event.key !== "Enter" || event.isComposing) return;
    var email = composer().getAttribute("data-channel") === "email" && mode() === "reply";
    if (event.ctrlKey || event.metaKey || (!email && !event.shiftKey)) {
      event.preventDefault();
      submit();
    }
  });

  document.addEventListener("blur", function (event) {
    if (event.target.matches && event.target.matches("[data-composer-input]")) sendTyping(true);
  }, true);

  document.addEventListener("paste", function (event) {
    if (!event.target.matches || !event.target.matches("[data-composer-input]")) return;
    var files = event.clipboardData && event.clipboardData.files;
    if (files && files.length) { event.preventDefault(); addFiles(files); }
  });

  ["dragover", "drop"].forEach(function (type) {
    document.addEventListener(type, function (event) {
      var c = composer();
      if (!c || !event.target.closest || !event.target.closest(".inbox-conversation")) return;
      if (!event.dataTransfer || Array.prototype.indexOf.call(event.dataTransfer.types || [], "Files") === -1) return;
      event.preventDefault();
      if (type === "drop") addFiles(event.dataTransfer.files);
    });
  });

  // ------------------------------------------------------------------ opening a conversation
  function conversationOpened() {
    markActive();
    initComposer();
    prepareFrames(document);
    scrollToBottom();
    showThreadTyping();
    var m = main();
    var title = m && m.getAttribute("data-title");
    document.title = (title ? title + " · " : "") + (document.title.split(" · ").slice(-2).join(" · "));
    var t = thread();
    if (t) {
      t.addEventListener("scroll", function () {
        if (nearBottom()) { var pill = document.getElementById("thread-new"); if (pill) pill.hidden = true; }
      }, { passive: true });
    }
    if (input() && window.matchMedia("(min-width: 992px)").matches) input().focus();
  }

  document.addEventListener("htmx:beforeRequest", function (event) {
    if (event.detail.target && event.detail.target.id === "inbox-main") {
      saveDraft();
      sendTyping(true);
    }
  });
  document.addEventListener("htmx:afterSwap", function (event) {
    if (event.detail.target && event.detail.target.id === "inbox-main" || (event.detail.elt && event.detail.elt.id === "inbox-main")) {
      conversationOpened();
      scheduleCounts();
    }
  });

  // ------------------------------------------------------------------ live events
  if (rt) {
    rt.on("inbox.message", function (d) {
      scheduleList();
      scheduleCounts();
      if (d.conversation !== currentId()) return;
      if (d.direction === "in") {
        delete typingState[d.conversation];
        showThreadTyping();
        showRowTyping(d.conversation, false);
        var c = composer();
        if (c && c.hasAttribute("data-template-only")) reloadComposer();
      }
      fetchNew();
    });
    rt.on("inbox.status", function (d) {
      if (d.conversation === currentId() && document.getElementById("msg-" + d.message)) redrawMessage(d.message);
    });
    rt.on("inbox.removed", function (d) {
      var node = d.conversation === currentId() && document.getElementById("msg-" + d.message);
      if (node) node.remove();
    });
    rt.on("inbox.conversation", function (d) {
      scheduleList();
      scheduleCounts();
      if (d.id === currentId() && d.what !== "read") fetchNew();
    });
    rt.on("inbox.typing", onTyping);
    rt.on("inbox.canned", function () { /* saved replies changed: the next page load has them */ });
    rt.on("open", function () {
      // After a reconnect, catch up on whatever happened while the socket was down.
      if (rt.reconnected) { scheduleList(0); scheduleCounts(); fetchNew(); }
      rt.reconnected = true;
    });
  }

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { sendTyping(true); return; }
    if (listStale) { listStale = false; reloadList({ url: false }); }
    if (readPending && currentId()) { readPending = false; fetchNew(); }
  });

  // Ask for desktop pop-ups on the first click in the inbox (browsers only allow it after a click).
  shell.addEventListener("click", function ask() {
    shell.removeEventListener("click", ask);
    if ("Notification" in window && Notification.permission === "default") {
      try { Notification.requestPermission(); } catch (err) { /* ignore */ }
    }
  });

  if (currentId()) conversationOpened();
  else markActive();
})();
