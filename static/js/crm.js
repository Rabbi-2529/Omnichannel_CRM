/*
 * CRM pages: row selection with a bulk bar, export and saved views with the current filters,
 * live import progress and the done tick on task rows.
 *
 *   <table data-datatable data-selectable>   rows with <input class="dt-select" value="id">,
 *                                             a header <input class="dt-select-all">
 *   <form class="bulk-bar" data-table="#t" data-filters="#f">   filled with the chosen ids (or
 *                                             "all that match" + the filters) and posted
 *   <a data-export data-filters="#f">        the link gets the filters as its query string
 *   <form data-copy-filters="#f">             the filters are copied in as hidden fields
 *   #import-progress[data-import-id]          updated by the "crm.import.progress" event
 */
(function () {
  "use strict";

  var selections = new WeakMap(); // table -> Set of chosen ids (kept across pages)

  function filterParams(selector) {
    var form = selector ? document.querySelector(selector) : null;
    if (!form) return new URLSearchParams();
    var params = window.crmUI ? window.crmUI.formParams(form) : {};
    return new URLSearchParams(params);
  }

  function chosen(table) {
    if (!selections.has(table)) selections.set(table, new Set());
    return selections.get(table);
  }

  function entryFor(table) {
    return (window.crmUI ? window.crmUI.tables() : []).filter(function (e) { return e.table === table; })[0];
  }

  function bulkFormFor(table) {
    return document.querySelector('form.bulk-bar[data-table="#' + table.id + '"]');
  }

  function refreshBar(table) {
    var form = bulkFormFor(table);
    if (!form) return;
    var set = chosen(table);
    var all = form.dataset.allMatching === "1";
    var entry = entryFor(table);
    var total = entry ? entry.dt.page.info().recordsDisplay : 0;
    form.hidden = !all && set.size === 0;
    form.querySelector("[data-bulk-count]").textContent = all ? total : set.size;
    var allButton = form.querySelector("[data-bulk-all]");
    if (allButton) {
      var pageBoxes = table.querySelectorAll("tbody .dt-select");
      var pageAllChecked = pageBoxes.length > 0 && Array.prototype.every.call(pageBoxes, function (b) { return b.checked; });
      allButton.hidden = all || !pageAllChecked || total <= set.size;
      var totalEl = allButton.querySelector("[data-bulk-total]");
      if (totalEl) totalEl.textContent = "(" + total + ")";
    }
    var head = table.querySelector(".dt-select-all");
    if (head) {
      var boxes = table.querySelectorAll("tbody .dt-select");
      var checked = table.querySelectorAll("tbody .dt-select:checked").length;
      head.checked = boxes.length > 0 && checked === boxes.length;
      head.indeterminate = checked > 0 && checked < boxes.length;
    }
  }

  function clearSelection(table) {
    chosen(table).clear();
    var form = bulkFormFor(table);
    if (form) form.dataset.allMatching = "";
    table.querySelectorAll(".dt-select, .dt-select-all").forEach(function (b) { b.checked = false; b.indeterminate = false; });
    table.querySelectorAll("tr.dt-selected").forEach(function (tr) { tr.classList.remove("dt-selected"); });
    refreshBar(table);
  }

  document.addEventListener("change", function (event) {
    var box = event.target;
    var table = box.closest && box.closest("table[data-selectable]");
    if (!table) return;
    var set = chosen(table);
    var form = bulkFormFor(table);
    if (box.classList.contains("dt-select-all")) {
      table.querySelectorAll("tbody .dt-select").forEach(function (b) {
        b.checked = box.checked;
        b.closest("tr").classList.toggle("dt-selected", box.checked);
        if (box.checked) set.add(b.value); else set.delete(b.value);
      });
      if (!box.checked && form) form.dataset.allMatching = "";
    } else if (box.classList.contains("dt-select")) {
      box.closest("tr").classList.toggle("dt-selected", box.checked);
      if (box.checked) set.add(box.value); else { set.delete(box.value); if (form) form.dataset.allMatching = ""; }
    } else {
      return;
    }
    refreshBar(table);
  });

  // After every draw (paging, sorting, live reload): tick the rows that are still chosen.
  document.addEventListener("draw.dt", function (event) {
    var table = event.target;
    if (!table.matches || !table.matches("table[data-selectable]")) return;
    var set = chosen(table);
    var form = bulkFormFor(table);
    var all = form && form.dataset.allMatching === "1";
    table.querySelectorAll("tbody .dt-select").forEach(function (b) {
      b.checked = all || set.has(b.value);
      if (b.checked) set.add(b.value);
      b.closest("tr").classList.toggle("dt-selected", b.checked);
    });
    refreshBar(table);
  });
  // DataTables sends its events through jQuery; pass draw on as a DOM event.
  if (window.jQuery) {
    window.jQuery(document).on("draw.dt", function (event) {
      if (event.target && event.target.matches && event.target.matches("table[data-selectable]")) {
        event.target.dispatchEvent(new CustomEvent("draw.dt", { bubbles: true }));
      }
    });
  }

  // A filter change starts a new selection.
  document.addEventListener("change", function (event) {
    var form = event.target.form;
    if (!form || !form.id) return;
    document.querySelectorAll('table[data-selectable][data-filters="#' + form.id + '"]').forEach(clearSelection);
  });

  document.addEventListener("click", function (event) {
    var allButton = event.target.closest("[data-bulk-all]");
    if (allButton) {
      var bar = allButton.closest("form.bulk-bar");
      bar.dataset.allMatching = "1";
      refreshBar(document.querySelector(bar.dataset.table));
      return;
    }
    var action = event.target.closest("[data-bulk-action]");
    if (!action) return;
    var form = action.closest("form.bulk-bar");
    if (!form) return;
    event.preventDefault();
    if (action.dataset.confirm && !window.confirm(action.dataset.confirm)) return;
    var table = document.querySelector(form.dataset.table);
    var name = action.dataset.bulkAction;
    form.elements.action.value = name;
    if (name === "owner") form.elements.owner.value = action.dataset.bulkValue || "";
    if (name === "stage") form.elements.stage.value = action.dataset.bulkValue || "";
    var all = form.dataset.allMatching === "1";
    form.elements.select_all.value = all ? "1" : "";
    form.elements.ids.value = all ? "" : Array.from(chosen(table)).join(",");
    form.elements.filters.value = all ? filterParams(form.dataset.filters).toString() : "";
    form.elements.next.value = location.pathname + location.search;
    form.submit();
  });

  // Export links follow the filters on screen.
  document.addEventListener("click", function (event) {
    var link = event.target.closest("a[data-export]");
    if (!link) return;
    var url = new URL(link.href, location.href);
    filterParams(link.dataset.filters).forEach(function (value, key) { url.searchParams.set(key, value); });
    link.href = url.toString();
  });

  // "Save the current filters": copy them into the form as hidden fields.
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.dataset || !form.dataset.copyFilters) return;
    var target = form.querySelector("[data-copy-target]") || form;
    target.innerHTML = "";
    filterParams(form.dataset.copyFilters).forEach(function (value, key) {
      if (key === "segment") return;
      var input = document.createElement("input");
      input.type = "hidden";
      input.name = key;
      input.value = value;
      target.appendChild(input);
    });
  }, true);

  // ---------- Import progress (pushed by the worker, no polling) ----------
  function setText(card, name, value) {
    card.querySelectorAll('[data-import-field="' + name + '"]').forEach(function (el) { el.textContent = value; });
  }

  window.addEventListener("rt:crm.import.progress", function (event) {
    var data = event.detail && (event.detail.data || event.detail);
    var card = document.getElementById("import-progress");
    if (!card || !data || data.id !== card.dataset.importId) return;
    ["processed", "total", "created", "updated", "skipped", "failed", "percent", "status_label"].forEach(function (name) {
      if (data[name] !== undefined) setText(card, name, data[name]);
    });
    var bar = card.querySelector("[data-import-bar]");
    if (bar && data.percent !== undefined) {
      bar.style.width = data.percent + "%";
      bar.setAttribute("aria-valuenow", data.percent);
    }
  });

  // ---------- Task rows: tick done without leaving the list ----------
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.matches || !form.matches("form[data-task-toggle]")) return;
    event.preventDefault();
    var button = form.querySelector("button");
    if (button) button.disabled = true;
    fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
    }).then(function (response) {
      if (!response.ok) throw new Error(response.status);
      var table = form.closest("table");
      if (table && window.crmUI) window.crmUI.reload(table);
    }).catch(function () {
      if (button) button.disabled = false;
      form.submit();
    });
  });
})();
