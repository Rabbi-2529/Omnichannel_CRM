// The printable report (no WeasyPrint on this server): open the print window once the page is drawn.
window.addEventListener("load", function () {
  setTimeout(function () { window.print(); }, 300);
});
// The page's own Print button (no inline onclick: the Content-Security-Policy forbids it).
document.addEventListener("click", function (event) {
  if (event.target.closest("[data-print]")) window.print();
});
