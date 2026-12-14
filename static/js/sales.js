/*
 * Deals board: drag a card to another column to move the deal. Dropping on a "lost" column asks
 * why. Every card also has a "Move to" menu (keyboard and touch screens). The board itself is a
 * live region (deals.changed), so moves by other people appear by themselves.
 */
(function () {
  "use strict";
  var csrf = (document.querySelector("meta[name=csrf-token]") || {}).content || "";
  var dragged = null;
  var pendingLost = null;

  function post(url, data) {
    var body = new URLSearchParams(data);
    return fetch(url, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrf, "X-Requested-With": "XMLHttpRequest" },
    }).then(function (response) {
      return response.json().then(function (json) {
        if (!response.ok || !json.ok) throw new Error(json.error || "error");
        return json;
      });
    });
  }

  function column(el) { return el && el.closest ? el.closest("[data-stage]") : null; }

  function moveCard(card, col, reason) {
    var from = card.parentNode;
    var body = col.querySelector(".kanban-cards");
    var empty = body.querySelector(".kanban-empty");
    if (empty) empty.remove();
    body.insertBefore(card, body.firstChild);
    card.classList.add("kanban-moving");
    var data = { stage: col.getAttribute("data-stage") };
    if (reason !== undefined) data.lost_reason = reason;
    post(card.getAttribute("data-move-url"), data)
      .catch(function (error) {
        from.insertBefore(card, from.firstChild); // put it back
        window.alert(error.message && error.message !== "error" ? error.message : (document.getElementById("deal-board").getAttribute("data-error") || "Error"));
      })
      .finally(function () { card.classList.remove("kanban-moving"); });
  }

  function askLost(card, col) {
    var modal = document.getElementById("lost-modal");
    if (!modal || !window.bootstrap) return moveCard(card, col, "");
    pendingLost = { card: card, col: col };
    var input = modal.querySelector("input[name=lost_reason]");
    input.value = "";
    window.bootstrap.Modal.getOrCreateInstance(modal).show();
    setTimeout(function () { input.focus(); }, 200);
  }

  function drop(card, col) {
    if (!card || !col || column(card) === col) return;
    if (col.getAttribute("data-kind") === "lost") askLost(card, col);
    else moveCard(card, col);
  }

  document.addEventListener("dragstart", function (event) {
    var card = event.target.closest && event.target.closest(".kanban-card[draggable=true]");
    if (!card) return;
    dragged = card;
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", card.id);
    setTimeout(function () { card.classList.add("kanban-dragging"); }, 0);
    document.body.classList.add("kanban-drag-on");
  });

  document.addEventListener("dragend", function () {
    if (dragged) dragged.classList.remove("kanban-dragging");
    dragged = null;
    document.body.classList.remove("kanban-drag-on");
    document.querySelectorAll(".kanban-col.drop-here").forEach(function (el) { el.classList.remove("drop-here"); });
  });

  document.addEventListener("dragover", function (event) {
    var col = dragged && column(event.target);
    if (!col) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    document.querySelectorAll(".kanban-col.drop-here").forEach(function (el) { if (el !== col) el.classList.remove("drop-here"); });
    col.classList.add("drop-here");
  });

  document.addEventListener("drop", function (event) {
    var col = dragged && column(event.target);
    if (!col) return;
    event.preventDefault();
    col.classList.remove("drop-here");
    drop(dragged, col);
  });

  // "Move to" menu of a card
  document.addEventListener("click", function (event) {
    var item = event.target.closest("[data-move-to]");
    if (!item) return;
    event.preventDefault();
    var card = item.closest(".kanban-card");
    var col = document.querySelector('.kanban-col[data-stage="' + item.getAttribute("data-move-to") + '"]');
    drop(card, col);
  });

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (form.id !== "lost-form" || !pendingLost) return;
    event.preventDefault();
    var reason = form.querySelector("input[name=lost_reason]").value;
    var modal = document.getElementById("lost-modal");
    window.bootstrap.Modal.getOrCreateInstance(modal).hide();
    moveCard(pendingLost.card, pendingLost.col, reason);
    pendingLost = null;
  });
})();
