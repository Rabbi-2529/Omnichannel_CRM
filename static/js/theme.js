/*
 * Look and feel: mode (system / light / dark), accent color, sidebar style, corners.
 *
 * - Changes apply at once and are saved for the user (a short pause after the last change).
 * - The user's other open tabs and devices change too, over the WebSocket ("ui.theme").
 * - When an admin sets the company default ("ui.company_theme"), every colleague's open page
 *   changes at once, except for the choices someone made for themselves.
 * - Logged-out pages (login, password reset) remember the last look in this browser.
 *
 * window.crmTheme.set("color", "teal")   window.crmTheme.reset()   Alpine: $store.theme
 */
(function () {
  "use strict";

  var KEYS = ["mode", "color", "sidebar", "radius"];
  var configEl = document.getElementById("crm-theme");
  var cfg = configEl ? JSON.parse(configEl.textContent) : null;
  var origin = Math.random().toString(36).slice(2, 12); // lets this tab ignore the echo of its own saves
  var root = document.documentElement;
  var saveTimer = null;

  function pageDefaults() {
    return {
      mode: root.getAttribute("data-theme-mode") || "auto",
      color: root.getAttribute("data-theme-color") || "blue",
      sidebar: root.getAttribute("data-sidebar") || "dark",
      radius: root.getAttribute("data-bs-theme-radius") || "1",
    };
  }

  function readStored() {
    try {
      return JSON.parse(localStorage.getItem("crm-theme")) || {};
    } catch (err) {
      return {};
    }
  }

  var state = {
    user: cfg ? cfg.user || {} : readStored(),
    company: cfg ? cfg.company || {} : {},
    defaults: cfg ? cfg.defaults : pageDefaults(),
    canSetCompany: !!(cfg && cfg.companyUrl),
    status: "", // "", "saving", "saved", "error"
    companyStatus: "",
    get effective() {
      var result = {};
      for (var i = 0; i < KEYS.length; i++) {
        var key = KEYS[i];
        result[key] = this.user[key] || this.company[key] || this.defaults[key];
      }
      return result;
    },
    get isDark() {
      var mode = this.effective.mode;
      return mode === "dark" || (mode === "auto" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    },
    get customColor() {
      return /^#[0-9a-f]{6}$/i.test(this.effective.color) ? this.effective.color : "";
    },
    get hasOwnChoices() {
      return Object.keys(this.user).length > 0;
    },
  };

  function apply() {
    var t = state.effective;
    window.crmApplyTheme(t);
    document.querySelectorAll(".navbar-vertical").forEach(function (aside) {
      if (t.sidebar === "light") aside.removeAttribute("data-bs-theme");
      else aside.setAttribute("data-bs-theme", "dark");
    });
    try {
      localStorage.setItem("crm-theme", JSON.stringify(t));
    } catch (err) {
      /* private mode: fine */
    }
    window.dispatchEvent(new CustomEvent("crm:theme", { detail: t }));
  }

  function post(url, body) {
    var csrf = document.querySelector('meta[name="csrf-token"]');
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf ? csrf.content : "" },
      body: JSON.stringify(Object.assign({ origin: origin }, body)),
    }).then(function (response) {
      if (!response.ok) throw new Error("HTTP " + response.status);
      return response.json();
    });
  }

  function save() {
    state.status = "saving";
    return post(cfg.saveUrl, state.user)
      .then(function () {
        state.status = "saved";
      })
      .catch(function () {
        state.status = "error";
      });
  }

  function scheduleSave(delay) {
    if (!cfg) return; // logged out: this browser only
    state.status = "saving";
    clearTimeout(saveTimer);
    saveTimer = setTimeout(save, delay === undefined ? 450 : delay);
  }

  function set(key, value) {
    if (KEYS.indexOf(key) === -1) return;
    var next = Object.assign({}, state.user);
    if (value) next[key] = String(value).toLowerCase();
    else delete next[key];
    state.user = next;
    apply();
    scheduleSave();
  }

  function reset() {
    state.user = {};
    apply();
    scheduleSave(0);
  }

  function saveForCompany() {
    if (!state.canSetCompany) return Promise.resolve();
    state.companyStatus = "saving";
    return post(cfg.companyUrl, state.effective)
      .then(function (result) {
        state.company = result.appearance || {};
        state.user = {}; // my look is now the company's look: follow it from here on
        state.companyStatus = "saved";
        apply();
        return save();
      })
      .catch(function () {
        state.companyStatus = "error";
      });
  }

  window.crmTheme = {
    set: set,
    reset: reset,
    saveForCompany: saveForCompany,
    toggleDark: function () {
      set("mode", state.isDark ? "light" : "dark");
    },
    get state() {
      return state;
    },
  };

  // Alpine makes the state reactive for the appearance panel ($store.theme).
  document.addEventListener("alpine:init", function () {
    window.Alpine.store("theme", state);
    state = window.Alpine.store("theme");
  });

  // Follow the operating system while the mode is "System".
  var media = window.matchMedia("(prefers-color-scheme: dark)");
  var onSystemChange = function () {
    if (state.effective.mode === "auto") apply();
  };
  if (media.addEventListener) media.addEventListener("change", onSystemChange);
  else if (media.addListener) media.addListener(onSystemChange);

  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-theme-toggle]")) window.crmTheme.toggleDark();
  });

  // Live: my other tabs, and the company default set by an admin.
  var rt = window.crmRealtime;
  if (rt) {
    rt.on("ui.theme", function (data) {
      if (data.origin === origin) return;
      state.user = data.appearance || {};
      apply();
    });
    rt.on("ui.company_theme", function (data) {
      state.company = data.appearance || {};
      apply();
    });
  }

  if (!cfg) apply(); // logged-out pages: keep the remembered look
})();
