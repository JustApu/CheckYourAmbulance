// Arrange a vehicle's compartments or systems, then save the order as one change (issue #894).
// Each row carries its own hidden "order" input, so moving the rows is what the form submits.
(() => {
  "use strict";

  document.querySelectorAll("form[data-reorder-list]").forEach(form => {
    const list = document.getElementById(form.dataset.reorderList);
    const rows = Array.from(list.children);
    if (rows.length < 2) { return; }
    const byKey = new Map(rows.map(row => [row.dataset.slot, row]));
    const saved = rows.map(row => row.dataset.slot);
    let keys = saved.slice();
    let sending = false;
    const status = form.querySelector("[data-reorder-status]");
    const actions = form.querySelector("[data-reorder-actions]");

    function dirty() { return keys.some((key, index) => key !== saved[index]); }
    function refresh() { actions.hidden = !dirty(); }

    const reorder = window.CYAReorder.attach({
      list,
      order: () => keys,
      rowFor: key => byKey.get(key),
      frozen: () => sending,
      changed(key, from, target) {
        if (sending) { return false; }
        keys.splice(target, 0, keys.splice(from, 1)[0]);
        refresh();
        return true;
      },
      announce(key, target, count) {
        status.textContent = byKey.get(key).dataset.label + " moved to position " + (target + 1) +
          " of " + count + ". " + (dirty() ? "The new order is not saved yet." : "This is the saved order.");
      }
    });

    rows.forEach(row => {
      const controls = row.querySelector("[data-reorder-controls]");
      reorder.bind(row, row.dataset.slot, row.dataset.label,
        row.querySelector("[data-reorder-handle]"),
        {up: row.querySelector("[data-reorder-up]"), down: row.querySelector("[data-reorder-down]")});
      controls.hidden = false;
    });
    form.querySelector("[data-reorder-reset]").addEventListener("click", () => {
      keys = saved.slice();
      reorder.sync();
      refresh();
      status.textContent = "The saved order is shown again.";
      status.focus();
    });
    form.addEventListener("submit", () => { sending = true; });
    // The browser's back button can restore this page after a save was sent.
    window.addEventListener("pageshow", () => { sending = false; reorder.sync(); });
    form.hidden = false;
    reorder.sync();
  });
})();
