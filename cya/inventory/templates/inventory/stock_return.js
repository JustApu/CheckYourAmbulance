(function () {
  "use strict";
  // Leaving the stock page for a transaction and coming back (issue #796). The stock page notes
  // its address, open items and scroll position in this tab when one of its actions is followed.
  // The pages those actions open then offer a way back, and the stock page opens as it was left,
  // with quantities read again from the server. Without this script every page still works.
  var KEY = "inventory-stock-return";
  var stock = document.querySelector("[data-stock-page]");
  var back = document.querySelector("[data-stock-return]");

  function read() {
    try {
      var saved = JSON.parse(window.sessionStorage.getItem(KEY));
      return saved && typeof saved.query === "string" && Array.isArray(saved.open) ? saved : null;
    } catch (error) {
      return null;
    }
  }

  var saved = read();
  if (back && saved && (saved.query === "" || saved.query.charAt(0) === "?")) {
    // Only the query is kept, so the link can lead nowhere but to the stock page.
    var link = back.querySelector("a");
    link.href = link.getAttribute("href") + saved.query;
    back.hidden = false;
  }
  if (!stock) return;

  function items() {
    return Array.prototype.slice.call(stock.querySelectorAll("details[id]"));
  }
  if (saved && saved.query === window.location.search) {
    items().forEach(function (item) {
      if (saved.open.indexOf(item.id) !== -1) item.open = true;
      if (saved.closed && saved.closed.indexOf(item.id) !== -1) item.open = false;
    });
    var last = saved.item && document.getElementById(saved.item);
    var summary = last && last.querySelector("summary");
    if (summary) summary.focus({ preventScroll: true });
    window.scrollTo(0, Number(saved.scroll) || 0);
  }
  try {
    window.sessionStorage.removeItem(KEY);
  } catch (error) { /* Storage may be turned off; there is then nothing to remove. */ }

  stock.addEventListener("click", function (event) {
    var action = event.target.closest && event.target.closest("a[data-stock-action]");
    if (!action) return;
    var item = action.closest("details[id].stock-item");
    var state = { query: window.location.search, open: [], closed: [], item: item ? item.id : "", scroll: window.scrollY };
    items().forEach(function (found) { (found.open ? state.open : state.closed).push(found.id); });
    try {
      window.sessionStorage.setItem(KEY, JSON.stringify(state));
    } catch (error) { /* The action still opens; there is only no way back to this place. */ }
  });
})();
