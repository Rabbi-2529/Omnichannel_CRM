/*
 * The bell: live unread count in every tab, toast + short sound + desktop pop-up for new
 * notifications, and catch-up of anything missed while the socket was down.
 */
(function () {
  "use strict";

  var rt = window.crmRealtime;
  if (!rt) return;

  var lastId = rt.config.lastNotificationId || 0;
  var seen = {};
  var baseTitle = document.title;

  function setCount(count) {
    document.querySelectorAll("[data-unread-count]").forEach(function (el) {
      el.textContent = count > 99 ? "99+" : String(count);
      el.classList.toggle("d-none", !count);
    });
    document.title = count ? "(" + count + ") " + baseTitle : baseTitle;
  }

  function ToastClass() {
    var t = window.tabler;
    return (t && (t.Toast || (t.bootstrap && t.bootstrap.Toast))) || (window.bootstrap && window.bootstrap.Toast);
  }

  function showToast(n) {
    var template = document.getElementById("toast-template");
    var area = document.getElementById("toast-area");
    if (!template || !area) return;
    var node = template.content.firstElementChild.cloneNode(true);
    node.querySelector("[data-toast-title]").textContent = n.title;
    node.querySelector("[data-toast-body]").textContent = n.body || "";
    area.appendChild(node);
    var Toast = ToastClass();
    if (Toast) {
      node.addEventListener("hidden.bs.toast", function () { node.remove(); });
      new Toast(node).show();
    } else {
      node.classList.add("show");
      setTimeout(function () { node.remove(); }, 6000);
    }
  }

  var audioCtx = null;
  function beep() {
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      audioCtx = audioCtx || new Ctx();
      var osc = audioCtx.createOscillator();
      var gain = audioCtx.createGain();
      var now = audioCtx.currentTime;
      osc.type = "sine";
      osc.frequency.setValueAtTime(880, now);
      osc.frequency.setValueAtTime(1175, now + 0.12);
      gain.gain.setValueAtTime(0.0001, now);
      gain.gain.exponentialRampToValueAtTime(0.12, now + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.35);
      osc.connect(gain);
      gain.connect(audioCtx.destination);
      osc.start(now);
      osc.stop(now + 0.4);
    } catch (err) { /* sound is optional */ }
  }

  function desktopPopup(n) {
    if (!("Notification" in window) || Notification.permission !== "granted" || !document.hidden) return;
    try {
      var popup = new Notification(n.title, { body: n.body || "", tag: "crm-notification-" + n.id });
      popup.onclick = function () { window.focus(); popup.close(); };
    } catch (err) { /* some browsers allow pop-ups only from a service worker */ }
  }

  function handleNew(n, quiet) {
    if (!n || !n.id || seen[n.id]) return;
    seen[n.id] = true;
    if (n.id > lastId) lastId = n.id;
    if (typeof n.unread_count === "number") setCount(n.unread_count);
    if (quiet) return;
    showToast(n);
    // My profile → Notifications: each can be switched off (live, without a reload).
    if (rt.config.sound !== false) beep();
    if (rt.config.desktop !== false) desktopPopup(n);
  }

  rt.on("notification.new", function (data) { handleNew(data, false); });
  rt.on("notification.read", function (data) { setCount(data.unread_count || 0); });
  rt.on("account.notification_prefs", function (data) {
    if (typeof data.sound === "boolean") rt.config.sound = data.sound;
    if (typeof data.desktop === "boolean") rt.config.desktop = data.desktop;
  });

  // ---------- Inbox: beep + pop-up for new customer messages, live menu badge on every page ----------
  var inboxAlerted = {};
  rt.on("inbox.alert", function (d) {
    if (!d || !d.conversation) return;
    // Already looking at that conversation: no need to ring.
    var open = document.querySelector('#inbox-main[data-conversation="' + d.conversation + '"]');
    if (open && !document.hidden) return;
    var key = d.conversation + ":" + (d.preview || "");
    if (inboxAlerted[key] && Date.now() - inboxAlerted[key] < 3000) return;
    inboxAlerted[key] = Date.now();
    var n = { id: "inbox-" + d.conversation, title: d.name || "", body: d.preview || "" };
    if (!document.getElementById("inbox")) showToast(n);
    if (rt.config.sound !== false) beep();
    if (rt.config.desktop !== false && "Notification" in window && Notification.permission === "granted" && document.hidden) {
      try {
        var popup = new Notification(n.title, { body: n.body, tag: "crm-inbox-" + d.conversation });
        popup.onclick = function () {
          window.focus();
          var badge = document.querySelector("[data-inbox-badge]");
          var base = badge ? badge.closest("a").getAttribute("href") : "/app/inbox/";
          location.href = base + d.conversation + "/";
          popup.close();
        };
      } catch (err) { /* ignore */ }
    }
  });

  var badgeTimer = null;
  function refreshInboxBadge() {
    if (document.getElementById("inbox")) return; // the inbox page keeps its own counts
    var badge = document.querySelector("[data-inbox-badge][data-url]");
    if (!badge) return;
    clearTimeout(badgeTimer);
    badgeTimer = setTimeout(function () {
      fetch(badge.getAttribute("data-url"), { credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (counts) {
          if (!counts) return;
          document.querySelectorAll("[data-inbox-badge]").forEach(function (el) {
            el.textContent = counts.badge > 99 ? "99+" : String(counts.badge);
            el.classList.toggle("d-none", !counts.badge);
          });
        })
        .catch(function () {});
    }, 800);
  }
  rt.on("inbox.message", refreshInboxBadge);
  rt.on("inbox.conversation", refreshInboxBadge);

  // After every (re)connect: ask for what this tab missed.
  rt.on("open", function () { rt.send({ type: "sync", notifications_after: lastId }); });
  rt.on("sync", function (data) {
    var items = data.notifications || [];
    items.forEach(function (n, index) {
      // Many missed at once: pop up only the newest three.
      handleNew(n, index < items.length - 3);
    });
    if (typeof data.unread_count === "number") setCount(data.unread_count);
  });

  // Browsers allow the desktop pop-up question only after a click: ask when the bell is opened.
  document.addEventListener("click", function (event) {
    if (!event.target.closest(".notif-bell")) return;
    if ("Notification" in window && Notification.permission === "default") {
      try { Notification.requestPermission(); } catch (err) { /* ignore */ }
    }
  });

  var first = document.querySelector("[data-unread-count]");
  if (first) setCount(parseInt(first.textContent, 10) || 0);
})();
