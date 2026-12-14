/*
 * Select2 and DataTables for every panel page.
 *
 * Select2:    every <select class="form-select"> (opt out with data-no-select2).
 *             data-placeholder="…" sets the placeholder; a select with an empty first option and
 *             no "required" gets a clear (×) button.
 *             Select2 changes are also sent as normal "change" events, so Alpine (@change),
 *             forms and other scripts see them.
 *             data-ajax-url="/lookup/" searches the server as you type (for long lists such as
 *             contacts); the view answers {results: [{id, text}], pagination: {more}}.
 *
 * DataTables: <table data-datatable> ...
 *   data-source="/url/"        rows come from the server (apps/core/datatables.py); without it the
 *                              table's own rows are used (small lists).
 *   data-order='[[2,"desc"]]'  first sort; <th data-orderable="false"> for columns that do not sort.
 *   data-page-length="25"
 *   data-filters="#form-id"    the form's fields are sent with every request (filters); changing
 *                              one reloads the table and is kept in the address bar.
 *   data-search="#input-id"    an input of the page that searches the table (instead of the
 *                              built-in search box).
 *   data-rt-reload="type ..."  real-time events that reload the current page of the table.
 *   rows with data-href open that address on click; a button with data-dt-details shows the
 *   row's data-details HTML under it.
 *
 * Calendar:   every <input type="date">, type="datetime-local" and type="time" gets the themed
 *             flatpickr calendar (colors, radius and dark mode follow the user's appearance).
 *             The form still sends the same value (2026-12-31, 2026-12-31T14:30, 14:30); people see
 *             "31 Dec 2026". min/max attributes are kept. Opt out with data-no-picker.
 *             Fields added later (Alpine rows, live regions, HTMX) get it too.
 */
(function () {
  "use strict";

  var cfgEl = document.getElementById("crm-ui-i18n");
  var cfg = cfgEl ? JSON.parse(cfgEl.textContent) : { language: "en", datatables: {} };
  var $ = window.jQuery;

  // ---------- Select2 ----------
  var SELECT2_SELECTOR = "select.form-select:not([data-no-select2]):not(.dt-input)";

  function initSelect2(root) {
    if (!$ || !$.fn.select2) return;
    $(root).find(SELECT2_SELECTOR).addBack(SELECT2_SELECTOR).each(function () {
      var el = this;
      if (el.classList.contains("select2-hidden-accessible")) return;
      var first = el.options.length ? el.options[0] : null;
      var hasEmpty = !!(first && first.value === "");
      var parent = el.closest(".modal, .offcanvas");
      var ajaxUrl = el.dataset.ajaxUrl;
      $(el).select2({
        theme: "bootstrap-5",
        width: el.style.width ? "style" : "100%",
        language: cfg.language,
        dir: document.documentElement.dir || "ltr",
        placeholder: el.dataset.placeholder || (hasEmpty ? first.text : undefined),
        allowClear: hasEmpty && !el.required && !el.multiple,
        minimumResultsForSearch: el.multiple ? 0 : 8,
        dropdownParent: parent ? $(parent) : $(document.body),
        selectionCssClass: el.classList.contains("form-select-sm") ? "select2--small" : "",
        dropdownCssClass: el.classList.contains("form-select-sm") ? "select2--small" : "",
        ajax: ajaxUrl ? {
          url: ajaxUrl,
          delay: 250,
          cache: true,
          data: function (params) { return { q: params.term || "", page: params.page || 1 }; },
        } : undefined,
        minimumInputLength: 0,
      });
      // Select2 changes the value through jQuery; send a real change event too.
      $(el).on("select2:select select2:unselect select2:clear", function () {
        setTimeout(function () { el.dispatchEvent(new Event("change", { bubbles: true })); }, 0);
      });
      if (el.classList.contains("is-invalid")) {
        $(el).next(".select2-container").find(".select2-selection").addClass("is-invalid");
      }
    });
  }

  function destroySelect2(root) {
    if (!$ || !$.fn.select2) return;
    $(root).find("select.select2-hidden-accessible").each(function () {
      try { $(this).select2("destroy"); } catch (err) { /* already gone */ }
    });
  }

  // Keyboard focus jumps into the search box when a dropdown opens.
  if ($) {
    $(document).on("select2:open", function () {
      var search = document.querySelector(".select2-container--open .select2-search__field");
      if (search) search.focus();
    });
  }

  // ---------- DataTables ----------
  var tables = [];

  function jsonAttr(el, name, fallback) {
    var raw = el.getAttribute(name);
    if (!raw) return fallback;
    try { return JSON.parse(raw); } catch (err) { return fallback; }
  }

  // The fields of a filter form, without the CSRF token and fields marked data-no-filter.
  function formParams(form) {
    var params = {};
    if (!form) return params;
    new FormData(form).forEach(function (value, key) {
      if (key === "csrfmiddlewaretoken") return;
      var field = form.elements[key];
      if (field && field.dataset && field.dataset.noFilter !== undefined) return;
      if (typeof value === "string" && value !== "") params[key] = value;
    });
    return params;
  }

  function syncAddressBar(form) {
    if (!form || !window.history.replaceState) return;
    var url = new URL(location.href);
    Array.prototype.forEach.call(form.elements, function (field) {
      if (!field.name || field.type === "submit" || field.name === "csrfmiddlewaretoken") return;
      if (field.dataset.noFilter !== undefined) return;
      if (field.value) url.searchParams.set(field.name, field.value);
      else url.searchParams.delete(field.name);
    });
    history.replaceState(history.state, "", url);
  }

  function initDataTables(root) {
    if (!window.DataTable) return;
    var found = root.matches && root.matches("table[data-datatable]") ? [root] : [];
    found = found.concat(Array.prototype.slice.call(root.querySelectorAll("table[data-datatable]")));
    found.forEach(function (table) {
      if (table.dataset.dtReady) return;
      table.dataset.dtReady = "1";
      var heads = Array.prototype.slice.call(table.querySelectorAll("thead th"));
      var source = table.dataset.source;
      var filters = table.dataset.filters ? document.querySelector(table.dataset.filters) : null;
      var searchInput = table.dataset.search ? document.querySelector(table.dataset.search) : null;

      var options = {
        language: Object.assign({}, cfg.datatables, table.dataset.empty ? { emptyTable: table.dataset.empty, zeroRecords: table.dataset.empty } : {}),
        pageLength: parseInt(table.dataset.pageLength || "25", 10),
        lengthMenu: [10, 25, 50, 100],
        order: jsonAttr(table, "data-order", []),
        autoWidth: false,
        responsive: table.dataset.responsive !== "false",
        processing: !!source,
        columnDefs: [],
        layout: {
          topStart: null,
          topEnd: searchInput ? null : (table.dataset.noSearch !== undefined ? null : "search"),
          bottomStart: ["pageLength", "info"],
          bottomEnd: "paging",
        },
        createdRow: function (row, data) {
          if (row.dataset.href) row.classList.add("row-link");
        },
      };
      heads.forEach(function (th, index) {
        var def = { targets: index };
        if (th.dataset.orderable === "false") def.orderable = false;
        if (th.dataset.searchable === "false") def.searchable = false;
        if (th.dataset.priority) def.responsivePriority = parseInt(th.dataset.priority, 10);
        if (th.dataset.className) def.className = th.dataset.className;
        options.columnDefs.push(def);
      });
      if (source) {
        options.serverSide = true;
        // Cells come as HTML from the server: no number guessing (a "+880…" mobile is text).
        options.columns = heads.map(function (th, index) { return { data: String(index), type: th.dataset.type || "html" }; });
        options.ajax = {
          url: source,
          data: function (data) { return Object.assign(data, formParams(filters)); },
        };
      }
      if (searchInput) options.search = { search: searchInput.value || "" };
      if (!source) {
        // A short list on a page: no paging, page size or search box when everything fits.
        var rowCount = table.tBodies[0] ? table.tBodies[0].rows.length : 0;
        if (rowCount <= options.pageLength) {
          options.paging = false;
          options.info = false;
          options.layout.bottomStart = null;
          options.layout.bottomEnd = null;
        }
        if (rowCount <= 10) options.layout.topEnd = null;
      }

      var dt = new window.DataTable(table, options);
      tables.push({ table: table, dt: dt, source: source });

      if (searchInput) {
        var timer = null;
        searchInput.addEventListener("input", function () {
          clearTimeout(timer);
          timer = setTimeout(function () {
            dt.search(searchInput.value).draw();
            if (filters && filters.contains(searchInput)) syncAddressBar(filters);
          }, 300);
        });
      }
      if (filters) {
        var reload = function () {
          syncAddressBar(filters);
          if (source) dt.ajax.reload();
        };
        filters.addEventListener("change", function (event) {
          if (event.target !== searchInput) reload();
        });
        filters.addEventListener("submit", function (event) { event.preventDefault(); reload(); });
        filters.addEventListener("click", function (event) {
          var pick = event.target.closest("[data-filter-value]");
          if (!pick) return;
          event.preventDefault();
          var field = filters.elements[pick.dataset.filterName];
          if (field) field.value = pick.dataset.filterValue;
          filters.querySelectorAll('[data-filter-name="' + pick.dataset.filterName + '"]').forEach(function (el) {
            el.classList.toggle("active", el === pick);
          });
          reload();
        });
      }
    });
  }

  function destroyDataTables(root) {
    tables = tables.filter(function (entry) {
      if (root.contains(entry.table)) {
        try { entry.dt.destroy(); } catch (err) { /* already gone */ }
        return false;
      }
      return true;
    });
  }

  // Click a row with data-href to open it; a [data-dt-details] button opens the row's details.
  document.addEventListener("click", function (event) {
    var details = event.target.closest("[data-dt-details]");
    if (details) {
      var tr = details.closest("tr");
      var entry = tables.filter(function (e) { return e.table.contains(tr); })[0];
      if (entry) {
        var row = entry.dt.row(tr);
        if (row.child.isShown()) row.child.hide();
        else row.child(tr.dataset.details || "", "dt-details-row").show();
        details.setAttribute("aria-expanded", row.child.isShown() ? "true" : "false");
      }
      return;
    }
    var link = event.target.closest("tr[data-href]");
    if (!link || event.target.closest("a, button, input, select, label, form, .dtr-control")) return;
    if (event.ctrlKey || event.metaKey) window.open(link.dataset.href, "_blank");
    else window.location.href = link.dataset.href;
  });

  // ---------- Real time ----------
  var reloadTimers = new WeakMap();

  function reloadTable(entry) {
    if (!entry.source) return;
    if (document.hidden) { entry.pending = true; return; }
    clearTimeout(reloadTimers.get(entry.table));
    reloadTimers.set(entry.table, setTimeout(function () { entry.dt.ajax.reload(null, false); }, 250));
  }

  window.addEventListener("rt:event", function (event) {
    tables.forEach(function (entry) {
      var types = (entry.table.dataset.rtReload || "").split(/\s+/);
      if (types.indexOf(event.detail.type) !== -1) reloadTable(entry);
    });
  });
  window.addEventListener("rt:reconnected", function () { tables.forEach(reloadTable); });
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) return;
    tables.forEach(function (entry) {
      if (entry.pending) { entry.pending = false; reloadTable(entry); }
    });
  });

  // ---------- Calendar (flatpickr) ----------
  var PICKER_SELECTOR = 'input[type="date"]:not([data-no-picker]), input[type="datetime-local"]:not([data-no-picker]), input[type="time"]:not([data-no-picker])';
  var pickerText = cfg.datepicker || { today: "Today", now: "Now", clear: "Clear" };

  function pickerOptions(el) {
    var kind = el.type;
    var inOverlay = !!el.closest(".modal, .offcanvas, .dropdown-menu");
    var options = {
      allowInput: true,
      disableMobile: true, // the same calendar on phones, not the browser's own
      static: inOverlay, // inside a modal the calendar must stay inside it (focus stays there)
      altInput: true,
      altInputClass: el.className + " dp-input dp-" + kind,
      locale: cfg.language === "bn" && window.flatpickr.l10ns.bn ? "bn" : "default",
      minDate: el.min || null,
      maxDate: el.max || null,
      monthSelectorType: "static",
      onReady: addPickerFooter,
      onOpen: keepCalendarInView,
    };
    if (kind === "date") {
      options.dateFormat = "Y-m-d";
      options.altFormat = "j M Y";
    } else if (kind === "datetime-local") {
      options.enableTime = true;
      options.dateFormat = "Y-m-d\\TH:i";
      options.altFormat = "j M Y, h:i K";
      options.minuteIncrement = 5;
    } else {
      options.enableTime = true;
      options.noCalendar = true;
      options.dateFormat = "H:i";
      options.altFormat = "h:i K";
      options.time_24hr = false;
      options.minuteIncrement = 5;
      options.onReady = null;
    }
    return options;
  }

  // A calendar fixed under its field (in a menu or a dialog) cannot flip sides by itself: near the
  // right edge of the screen, move it left so all of it stays visible.
  function keepCalendarInView(selected, value, fp) {
    if (!fp.config.static) return;
    var cal = fp.calendarContainer;
    cal.style.left = "";
    var box = cal.getBoundingClientRect();
    var overflow = box.right - (document.documentElement.clientWidth - 8);
    if (overflow > 0) cal.style.left = -Math.min(overflow, Math.max(box.left - 8, 0)) + "px";
  }

  // "Today" / "Now" and "Clear" under the calendar.
  function addPickerFooter(selected, value, fp) {
    if (fp.calendarContainer.querySelector(".dp-footer")) return;
    var footer = document.createElement("div");
    footer.className = "dp-footer";
    var today = document.createElement("button");
    today.type = "button";
    today.className = "dp-btn dp-btn-primary";
    today.textContent = fp.config.enableTime ? pickerText.now : pickerText.today;
    today.addEventListener("click", function () { fp.setDate(new Date(), true); if (!fp.config.enableTime) fp.close(); });
    var clear = document.createElement("button");
    clear.type = "button";
    clear.className = "dp-btn";
    clear.textContent = pickerText.clear;
    clear.addEventListener("click", function () { fp.clear(); fp.close(); });
    footer.appendChild(clear);
    footer.appendChild(today);
    fp.calendarContainer.appendChild(footer);
  }

  function initDatePickers(root) {
    if (!window.flatpickr || !root || !root.querySelectorAll) return;
    var found = Array.prototype.slice.call(root.querySelectorAll(PICKER_SELECTOR));
    if (root.matches && root.matches(PICKER_SELECTOR)) found.push(root);
    found.forEach(function (el) {
      if (el._flatpickr || el.closest("template")) return;
      el.dataset.pickerType = el.type;
      var fp = window.flatpickr(el, pickerOptions(el));
      var alt = fp.altInput;
      if (alt) {
        alt.id = el.id ? el.id + "-display" : "";
        if (el.getAttribute("aria-label")) alt.setAttribute("aria-label", el.getAttribute("aria-label"));
        if (el.title) alt.title = el.title;
        if (el.id) { // the field's <label for> now points at what people type in
          var label = document.querySelector('label[for="' + el.id + '"]');
          if (label) label.htmlFor = alt.id;
        }
      }
      // A value set by a script (Alpine x-model, "copy filters") shows in the calendar too.
      el.addEventListener("crm:value", function () { fp.setDate(el.value || null, false); });
    });
  }

  function destroyDatePickers(root) {
    if (!root || !root.querySelectorAll) return;
    var found = Array.prototype.slice.call(root.querySelectorAll("[data-picker-type]"));
    if (root.matches && root.matches("[data-picker-type]")) found.push(root);
    found.forEach(function (el) {
      if (!el._flatpickr) return;
      el._flatpickr.destroy(); // also removes its calendar from <body>
      el.type = el.dataset.pickerType; // back to date / time, so it can get a calendar again
    });
  }

  // Rows added or removed by Alpine (x-for) or other scripts after the page loaded.
  if (window.MutationObserver) {
    new MutationObserver(function (records) {
      records.forEach(function (record) {
        record.addedNodes.forEach(function (node) {
          if (node.nodeType === 1 && !node.closest(".flatpickr-calendar")) {
            setTimeout(function () { if (node.isConnected) initDatePickers(node); }, 0);
          }
        });
        record.removedNodes.forEach(function (node) {
          if (node.nodeType === 1 && node.querySelector && (node.matches("[data-picker-type]") || node.querySelector("[data-picker-type]"))) {
            setTimeout(function () { if (!node.isConnected) destroyDatePickers(node); }, 0);
          }
        });
      });
    }).observe(document.documentElement, { childList: true, subtree: true });
  }

  // ---------- Content that arrives later ----------
  function init(root) {
    initSelect2(root);
    initDataTables(root);
    initDatePickers(root);
  }

  // Live regions (app.js) and HTMX swaps.
  document.addEventListener("crm:before-swap", function (event) {
    destroyDataTables(event.detail.root);
    destroySelect2(event.detail.root);
    destroyDatePickers(event.detail.root);
  });
  document.addEventListener("crm:content", function (event) { init(event.detail.root); });
  document.addEventListener("htmx:beforeSwap", function (event) {
    if (event.detail.target) {
      destroyDataTables(event.detail.target);
      destroySelect2(event.detail.target);
      destroyDatePickers(event.detail.target);
    }
  });
  document.addEventListener("htmx:load", function (event) { init(event.detail.elt); });

  // Tables inside tabs or collapsed parts get their column widths once they are shown.
  document.addEventListener("shown.bs.tab", function () {
    tables.forEach(function (entry) { entry.dt.columns.adjust(); });
  });

  window.crmUI = {
    init: init,
    tables: function () { return tables.slice(); },
    formParams: formParams,
    reload: function (table) {
      tables.forEach(function (entry) { if (entry.table === table && entry.source) entry.dt.ajax.reload(null, false); });
    },
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { init(document.body); });
  else init(document.body);
})();
