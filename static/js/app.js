(function () {
  "use strict";

  // HTMX requests carry the CSRF token (the cookie is HttpOnly, so it comes from the meta tag).
  var csrf = document.querySelector('meta[name="csrf-token"]');
  document.body.addEventListener("htmx:configRequest", function (event) {
    if (csrf) event.detail.headers["X-CSRFToken"] = csrf.content;
  });

  /*
   * Live regions: <div id="x" data-rt-refresh="root.companies.changed other.event"> is reloaded from
   * the server when one of those real-time events arrives (and after a reconnect, in case an event
   * was missed). Only that part of the page changes; nothing polls.
   * data-rt-match="<id>" limits it to events about that row: the event's data.id (or one of
   * data.ids) must be that value; events without an id still refresh it.
   * data-rt-src="/url/" loads the region from that address instead of the whole page (the answer
   * must contain the element with the same id). data-rt-quiet: no flash after the update.
   */
  var timers = {};
  var pendingWhileHidden = {};

  function matches(el, data) {
    var wanted = el.getAttribute("data-rt-match");
    if (!wanted || !data) return true;
    if (data.id !== undefined && data.id !== null) return String(data.id) === wanted;
    if (Array.isArray(data.ids)) return data.ids.map(String).indexOf(wanted) !== -1;
    return true;
  }

  function regionsFor(type, data) {
    return Array.prototype.filter.call(document.querySelectorAll("[data-rt-refresh][id]"), function (el) {
      if (type === "*") return true;
      return el.getAttribute("data-rt-refresh").split(/\s+/).indexOf(type) !== -1 && matches(el, data);
    });
  }

  function refresh(id) {
    if (document.hidden) {
      pendingWhileHidden[id] = true;
      return;
    }
    var current = document.getElementById(id);
    if (!current) return;
    current.setAttribute("aria-busy", "true");
    var src = current.getAttribute("data-rt-src") || location.href;
    var quiet = current.hasAttribute("data-rt-quiet");
    fetch(src, { headers: { "X-Live-Refresh": "1" }, credentials: "same-origin" })
      .then(function (response) {
        if (!response.ok || response.redirected) throw new Error("status " + response.status);
        return response.text();
      })
      .then(function (html) {
        var fresh = new DOMParser().parseFromString(html, "text/html").getElementById(id);
        var now = document.getElementById(id);
        if (!fresh || !now) return;
        var opened = Array.prototype.map.call(now.querySelectorAll(".collapse.show[id]"), function (el) {
          return el.id;
        });
        document.dispatchEvent(new CustomEvent("crm:before-swap", { detail: { root: now } }));
        now.replaceWith(fresh);
        document.dispatchEvent(new CustomEvent("crm:content", { detail: { root: fresh } }));
        opened.forEach(function (openId) {
          var el = document.getElementById(openId);
          if (el) el.classList.add("show");
        });
        if (window.htmx) window.htmx.process(fresh);
        if (quiet) return;
        fresh.classList.add("rt-flash");
        setTimeout(function () { fresh.classList.remove("rt-flash"); }, 900);
      })
      .catch(function () {
        var el = document.getElementById(id);
        if (el) el.removeAttribute("aria-busy");
      });
  }

  function schedule(id) {
    clearTimeout(timers[id]);
    timers[id] = setTimeout(function () { refresh(id); }, 250);
  }

  window.addEventListener("rt:event", function (event) {
    regionsFor(event.detail.type, event.detail.data).forEach(function (el) { schedule(el.id); });
  });
  window.addEventListener("rt:reconnected", function () {
    regionsFor("*").forEach(function (el) { schedule(el.id); });
  });
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) return;
    Object.keys(pendingWhileHidden).forEach(function (id) {
      delete pendingWhileHidden[id];
      schedule(id);
    });
  });
})();

// <button data-confirm="Question?"> asks before its form is sent.
document.addEventListener("click", function (event) {
  var button = event.target.closest("[data-confirm]");
  if (button && !window.confirm(button.getAttribute("data-confirm"))) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }
}, true);

// <select data-autosubmit> (or a checkbox) sends its form when it changes: requestSubmit(), so the
// form's own submit handlers (HTMX) run; data-autosubmit="plain" uses form.submit(). Inline
// onchange="…" is not allowed by the Content-Security-Policy.
document.addEventListener("change", function (event) {
  var field = event.target.closest ? event.target.closest("[data-autosubmit]") : null;
  if (!field || !field.form) return;
  if (field.getAttribute("data-autosubmit") === "plain") field.form.submit();
  else field.form.requestSubmit();
});

// <form data-no-submit>: never sent (its fields are read by scripts, e.g. the inbox filters).
document.addEventListener("submit", function (event) {
  if (event.target.matches && event.target.matches("form[data-no-submit]")) event.preventDefault();
}, true);

// <button data-copy="#element-id" data-copied="Copied"> copies that element's text (or value).
document.addEventListener("click", function (event) {
  var button = event.target.closest("[data-copy]");
  if (!button) return;
  var source = document.querySelector(button.getAttribute("data-copy"));
  if (!source || !navigator.clipboard) return;
  var text = "value" in source && source.tagName !== "BUTTON" ? source.value : source.textContent;
  navigator.clipboard.writeText(text.trim()).then(function () {
    var label = button.querySelector("[data-copy-label]");
    if (!label) return;
    var before = label.textContent;
    label.textContent = button.getAttribute("data-copied") || before;
    setTimeout(function () { label.textContent = before; }, 1600);
  });
});
