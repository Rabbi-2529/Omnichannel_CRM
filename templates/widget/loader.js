/* Website chat loader. Puts the chat (an iframe from the CRM) in a corner of the page. */
(function () {
  "use strict";
  if (window.__crmChat) return;
  var cfg = {{ config|safe }};
  var frame = document.createElement("iframe");
  var isOpen = false;
  var closedSize = { w: 96, h: 96 };
  var s = frame.style;
  frame.title = cfg.label;
  frame.src = cfg.frame;
  frame.setAttribute("allowtransparency", "true");
  s.position = "fixed";
  s.bottom = "0";
  s[cfg.position === "left" ? "left" : "right"] = "0";
  s.border = "0";
  s.margin = "0";
  s.padding = "0";
  s.zIndex = "2147483000";
  s.background = "transparent";
  s.colorScheme = "light"; // must match the frame page, or browsers paint the frame white
  s.maxWidth = "100%";
  s.maxHeight = "100%";
  s.width = closedSize.w + "px";
  s.height = closedSize.h + "px";
  s.display = "block";

  function post(message) {
    if (!frame.contentWindow) return;
    message.crmChat = 1;
    frame.contentWindow.postMessage(message, cfg.origin);
  }
  function mobile() { return window.innerWidth < 520; }
  function layout() {
    if (isOpen) {
      if (mobile()) { s.width = "100%"; s.height = "100%"; }
      else { s.width = "400px"; s.height = Math.min(720, window.innerHeight - 8) + "px"; }
    } else {
      s.width = closedSize.w + "px";
      s.height = closedSize.h + "px";
    }
    post({ type: "layout", full: isOpen && mobile() });
  }
  function page() { return { url: location.href, title: document.title, referrer: document.referrer }; }

  window.addEventListener("message", function (event) {
    if (event.source !== frame.contentWindow || event.origin !== cfg.origin) return;
    var d = event.data || {};
    if (!d.crmChat) return;
    if (d.type === "ready") { post({ type: "page", page: page() }); layout(); }
    else if (d.type === "size") { closedSize = { w: Math.ceil(d.width), h: Math.ceil(d.height) }; if (!isOpen) layout(); }
    else if (d.type === "open") { isOpen = !!d.open; layout(); }
    else if (d.type === "hide") { s.display = "none"; }
  });
  window.addEventListener("resize", function () { if (isOpen) layout(); });

  // Pages that change without a reload (single-page apps): tell the chat where the visitor is.
  var last = location.href;
  var timer = null;
  function changed() {
    clearTimeout(timer);
    timer = setTimeout(function () {
      if (location.href === last) return;
      last = location.href;
      post({ type: "page", page: page() });
    }, 400);
  }
  ["pushState", "replaceState"].forEach(function (name) {
    var original = history[name];
    history[name] = function () { var result = original.apply(this, arguments); changed(); return result; };
  });
  window.addEventListener("popstate", changed);
  window.addEventListener("hashchange", changed);

  window.__crmChat = {
    open: function () { post({ type: "toggle", open: true }); },
    close: function () { post({ type: "toggle", open: false }); },
  };
  function mount() { document.body.appendChild(frame); }
  if (document.body) mount();
  else document.addEventListener("DOMContentLoaded", mount);
})();
