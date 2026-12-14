/*
 * Report charts (Phase 9).
 *
 * Line charts are drawn from the JSON next to them:
 *   <div class="viz-line" data-viz-line="chart-data-x" aria-label="…"></div>
 *   <script id="chart-data-x" type="application/json">
 *     {"kind": "line", "value_kind": "int", "labels": ["2026-12-01", …],
 *      "series": [{"name": "New", "values": [3, 5, …]}, …]}
 *   </script>
 * Pointer or arrow keys: a crosshair finds the day; the tooltip lists every series of that day.
 * Bars are plain HTML (templates/reports/partials/chart.html); [data-viz-tip] rows get a tooltip.
 * Colors come from CSS (.viz-s1 …), so light and dark mode follow the page. Every chart also has
 * a "Show as table" view with the same numbers. Names are put in with textContent, never as HTML.
 */
(function () {
  "use strict";

  var NS = "http://www.w3.org/2000/svg";
  var textEl = document.getElementById("viz-i18n");
  var T = textEl ? JSON.parse(textEl.textContent) : {};
  var lang = T.language || document.documentElement.lang || "en";
  var dateLocale = (lang.indexOf("bn") === 0 ? "bn-BD" : "en-GB") + "-u-nu-latn"; // same digits as the page
  var numbers = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });
  var shortDay = new Intl.DateTimeFormat(dateLocale, { day: "numeric", month: "short", timeZone: "UTC" });
  var longDay = new Intl.DateTimeFormat(dateLocale, {
    weekday: "short", day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
  });
  var shortMonth = new Intl.DateTimeFormat(dateLocale, { month: "short", year: "2-digit", timeZone: "UTC" });
  var longMonth = new Intl.DateTimeFormat(dateLocale, { month: "long", year: "numeric", timeZone: "UTC" });

  function day(iso) {
    var p = iso.split("-");
    return new Date(Date.UTC(+p[0], +p[1] - 1, +p[2]));
  }

  function duration(seconds) {
    var s = Math.round(seconds);
    if (s < 60) return s + " " + (T.s || "sec");
    var m = Math.round(s / 60);
    if (m < 60) return m + " " + (T.min || "min");
    var h = s / 3600;
    if (h < 48) return Math.round(h * 10) / 10 + " " + (T.h || "h");
    return Math.round(h / 24) + " " + (T.d || "days");
  }

  function format(value, kind) {
    if (value === null || value === undefined) return "–";
    if (kind === "duration") return duration(value);
    if (kind === "money") return (T.currency || "") + numbers.format(Math.round(value));
    if (kind === "pct") return Math.round(value) + "%";
    if (kind === "rating") return Number(value).toFixed(2);
    return numbers.format(value);
  }

  function compact(value, kind, top) {
    if (kind === "duration") return duration(value);
    if (top < 10000) return numbers.format(value);
    if (Math.abs(value) >= 1e6) return numbers.format(value / 1e6) + "M";
    return numbers.format(value / 1e3) + "K";
  }

  // Round steps for the y axis: 0, 5, 10, 15 … (whole numbers for counts)
  function scale(max, whole) {
    if (!(max > 0)) max = whole ? 4 : 1;
    var raw = max / 4;
    var power = Math.pow(10, Math.floor(Math.log10(raw)));
    var f = raw / power;
    var step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * power;
    if (whole) step = Math.max(1, Math.ceil(step));
    var top = step * Math.ceil(max / step);
    var ticks = [];
    for (var v = 0; v <= top + step / 2; v += step) ticks.push(v);
    return { top: top, ticks: ticks };
  }

  function make(name, attrs, parent) {
    var el = document.createElementNS(NS, name);
    Object.keys(attrs || {}).forEach(function (k) { el.setAttribute(k, attrs[k]); });
    if (parent) parent.appendChild(el);
    return el;
  }

  function label(parent, x, y, text, cls, anchor) {
    var t = make("text", { x: x, y: y, class: cls, "text-anchor": anchor || "middle" }, parent);
    t.textContent = text;
    return t;
  }

  // ---------- Line chart ----------
  function drawLine(el) {
    var source = document.getElementById(el.getAttribute("data-viz-line"));
    if (!source) return;
    var data = JSON.parse(source.textContent);
    var width = el.clientWidth;
    if (!width) return; // hidden (table view): drawn again when shown
    if (el._vizWidth === width) return;
    el._vizWidth = width;

    var labels = data.labels;
    var series = data.series;
    var monthly = data.unit === "month";
    var axisDate = monthly ? shortMonth : shortDay;
    var tipDate = monthly ? longMonth : longDay;
    var kind = data.value_kind;
    var n = labels.length;
    var max = 0;
    series.forEach(function (s) { s.values.forEach(function (v) { if (v > max) max = v; }); });
    var sc = scale(max, kind === "int");

    var height = 240;
    var padTop = 12;
    var padBottom = 26;
    var probe = compact(sc.top, kind, sc.top);
    var padLeft = Math.max(28, probe.length * 6.5 + 12);
    var endWidth = 0; // room for the value at the end of a line
    series.forEach(function (s) { endWidth = Math.max(endWidth, format(s.values[n - 1], kind).length); });
    var padRight = Math.max(24, endWidth * 7 + 14);
    var plotW = Math.max(40, width - padLeft - padRight);
    var plotH = height - padTop - padBottom;
    function x(i) { return padLeft + (n === 1 ? plotW / 2 : (i * plotW) / (n - 1)); }
    function y(v) { return padTop + plotH - ((v || 0) / sc.top) * plotH; }

    el.textContent = "";
    var svg = make("svg", {
      width: width, height: height, viewBox: "0 0 " + width + " " + height, class: "viz-svg",
      tabindex: "0", role: "img", "aria-label": el.getAttribute("aria-label") || "",
    }, el);

    sc.ticks.forEach(function (t) {
      make("line", { x1: padLeft, x2: padLeft + plotW, y1: y(t), y2: y(t), class: t === 0 ? "viz-axis" : "viz-grid" }, svg);
      label(svg, padLeft - 8, y(t) + 4, compact(t, kind, sc.top), "viz-tick", "end");
    });

    var room = Math.max(1, Math.floor(plotW / 72));
    var every = Math.max(1, Math.ceil(n / room));
    for (var i = 0; i < n; i += every) {
      var anchor = n === 1 ? "middle" : i === 0 ? "start" : "middle";
      label(svg, x(i), height - 6, axisDate.format(day(labels[i])), "viz-tick", anchor);
    }

    var ends = [];
    series.forEach(function (s, k) {
      var cls = "viz-s" + (k + 1);
      var d = s.values.map(function (v, idx) { return (idx ? "L" : "M") + x(idx).toFixed(1) + " " + y(v).toFixed(1); }).join(" ");
      if (series.length === 1 && n > 1) {
        make("path", { d: d + " L" + x(n - 1).toFixed(1) + " " + y(0) + " L" + x(0).toFixed(1) + " " + y(0) + " Z", class: "viz-area " + cls }, svg);
      }
      make("path", { d: d, class: "viz-path " + cls }, svg);
      var last = s.values[n - 1];
      make("circle", { cx: x(n - 1), cy: y(last), r: 4, class: "viz-dot " + cls }, svg);
      ends.push({ y: y(last), text: format(last, kind) });
    });
    // Values at the line ends, only when they do not touch each other (else legend + tooltip)
    var sorted = ends.slice().sort(function (a, b) { return a.y - b.y; });
    var apart = sorted.every(function (e, idx) { return idx === 0 || e.y - sorted[idx - 1].y >= 14; });
    if (apart) ends.forEach(function (e) { label(svg, x(n - 1) + 8, e.y + 4, e.text, "viz-end", "start"); });

    // Crosshair and tooltip
    var cross = make("g", { visibility: "hidden" }, svg);
    var crossLine = make("line", { y1: padTop, y2: padTop + plotH, class: "viz-cross" }, cross);
    var crossDots = series.map(function (s, k) { return make("circle", { r: 4, class: "viz-dot viz-s" + (k + 1) }, cross); });
    var hit = make("rect", { x: padLeft - 6, y: padTop, width: plotW + 12, height: plotH, class: "viz-hit" }, svg);
    var tip = document.createElement("div");
    tip.className = "viz-tooltip";
    tip.hidden = true;
    tip.setAttribute("aria-live", "polite");
    el.appendChild(tip);
    var current = n - 1;

    function show(idx) {
      current = Math.max(0, Math.min(n - 1, idx));
      var cx = x(current);
      crossLine.setAttribute("x1", cx);
      crossLine.setAttribute("x2", cx);
      series.forEach(function (s, k) {
        crossDots[k].setAttribute("cx", cx);
        crossDots[k].setAttribute("cy", y(s.values[current]));
      });
      cross.setAttribute("visibility", "visible");
      tip.textContent = "";
      var title = document.createElement("div");
      title.className = "viz-tip-title";
      title.textContent = tipDate.format(day(labels[current]));
      tip.appendChild(title);
      series.forEach(function (s, k) {
        var row = document.createElement("div");
        row.className = "viz-tip-row";
        var key = document.createElement("span");
        key.className = "viz-key viz-key-line viz-s" + (k + 1);
        var value = document.createElement("strong");
        value.textContent = format(s.values[current], kind);
        var name = document.createElement("span");
        name.textContent = s.name;
        row.appendChild(key);
        row.appendChild(value);
        row.appendChild(name);
        tip.appendChild(row);
      });
      tip.hidden = false;
      var left = cx + 14;
      if (left + tip.offsetWidth > width) left = cx - 14 - tip.offsetWidth;
      tip.style.left = Math.max(0, left) + "px";
      tip.style.top = padTop + "px";
    }

    function hide() {
      cross.setAttribute("visibility", "hidden");
      tip.hidden = true;
    }

    hit.addEventListener("pointermove", function (event) {
      var box = svg.getBoundingClientRect();
      var px = event.clientX - box.left;
      show(n === 1 ? 0 : Math.round(((px - padLeft) / plotW) * (n - 1)));
    });
    hit.addEventListener("pointerleave", hide);
    svg.addEventListener("focus", function () { show(current); });
    svg.addEventListener("blur", hide);
    svg.addEventListener("keydown", function (event) {
      var moves = { ArrowLeft: -1, ArrowRight: 1, Home: -n, End: n };
      if (event.key === "Escape") { hide(); return; }
      if (!(event.key in moves)) return;
      event.preventDefault();
      show(current + moves[event.key]);
    });
  }

  // ---------- Bar tooltips ----------
  var barTip = null;
  function showBarTip(row) {
    if (!barTip) {
      barTip = document.createElement("div");
      barTip.className = "viz-tooltip";
      barTip.style.position = "fixed";
      document.body.appendChild(barTip);
    }
    barTip.textContent = "";
    var title = document.createElement("div");
    title.className = "viz-tip-title";
    title.textContent = row.getAttribute("data-viz-tip");
    var value = document.createElement("div");
    value.className = "viz-tip-row";
    var strong = document.createElement("strong");
    strong.textContent = row.getAttribute("data-viz-tip-value");
    value.appendChild(strong);
    barTip.appendChild(title);
    barTip.appendChild(value);
    barTip.hidden = false;
    var bar = row.querySelector(".viz-bar") || row;
    var box = bar.getBoundingClientRect();
    var left = Math.min(box.right + 10, window.innerWidth - barTip.offsetWidth - 8);
    barTip.style.left = Math.max(8, left) + "px";
    barTip.style.top = Math.max(8, box.top - barTip.offsetHeight - 6) + "px";
  }
  function hideBarTip() { if (barTip) barTip.hidden = true; }

  document.addEventListener("pointerover", function (event) {
    var row = event.target.closest && event.target.closest("[data-viz-tip]");
    if (row) showBarTip(row);
  });
  document.addEventListener("pointerout", function (event) {
    var row = event.target.closest && event.target.closest("[data-viz-tip]");
    if (row && !row.contains(event.relatedTarget)) hideBarTip();
  });
  document.addEventListener("focusin", function (event) {
    var row = event.target.closest && event.target.closest("[data-viz-tip]");
    if (row) showBarTip(row); else hideBarTip();
  });
  window.addEventListener("scroll", hideBarTip, { passive: true });

  // ---------- Filters ----------
  // A chosen channel, team, agent or period shows the report at once ("Dates I choose" waits for
  // the dates and the Show button). The old report stays on screen, dimmed, until the new one comes.
  function initFilters(root) {
    (root.querySelectorAll ? root.querySelectorAll("form[data-viz-filters]") : []).forEach(function (form) {
      if (form._vizReady) return;
      form._vizReady = true;
      form.addEventListener("change", function (event) {
        var field = event.target;
        if (!field || field.tagName !== "SELECT") return;
        if (field.name === "period" && field.value === "custom") return;
        if (form.requestSubmit) form.requestSubmit(); else form.submit();
      });
      form.addEventListener("submit", function () {
        // Fields of "Dates I choose" are not sent for the other periods
        var period = form.querySelector('[name="period"]');
        if (period && period.value !== "custom") {
          form.querySelectorAll('[name="start"], [name="end"]').forEach(function (f) { f.disabled = true; });
        }
        var body = document.querySelector("[data-viz-body]");
        if (body) body.classList.add("is-loading");
      });
    });
  }
  window.addEventListener("pageshow", function () {
    var body = document.querySelector("[data-viz-body]");
    if (body) body.classList.remove("is-loading");
    document.querySelectorAll('form[data-viz-filters] [name="start"], form[data-viz-filters] [name="end"]').forEach(function (f) { f.disabled = false; });
  });

  // ---------- Start ----------
  var observer = window.ResizeObserver ? new ResizeObserver(function (entries) {
    entries.forEach(function (entry) { drawLine(entry.target); });
  }) : null;

  function init(root) {
    root = root || document;
    (root.querySelectorAll ? root.querySelectorAll("[data-viz-line]") : []).forEach(function (el) {
      drawLine(el);
      if (observer && !el._vizObserved) { observer.observe(el); el._vizObserved = true; }
    });
    initFilters(root);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { init(); });
  else init();
  document.addEventListener("crm:content", function (event) { init(event.detail && event.detail.root); });
})();
