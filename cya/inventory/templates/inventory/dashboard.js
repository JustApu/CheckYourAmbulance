(() => {
  "use strict";
  const list = document.getElementById("dashboard-widget-list");
  if (!list || !window.CYAReorder) { return; }

  const status = document.getElementById("dashboard-reorder-status");
  const restore = document.getElementById("dashboard-restore-defaults");
  const rows = Array.from(list.children);
  const byKey = Object.fromEntries(rows.map(row => [row.dataset.widgetKey, row]));
  let keys = rows.map(row => row.dataset.widgetKey);

  function positions() {
    keys.forEach((key, index) => {
      byKey[key].querySelector("input[type=number]").value = String(index + 1);
    });
  }

  const reorder = window.CYAReorder.attach({
    list,
    order: () => keys,
    rowFor: key => byKey[key],
    frozen: () => false,
    changed: (key, from, target) => {
      keys.splice(from, 1);
      keys.splice(target, 0, key);
      positions();
      status.textContent = `${byKey[key].querySelector(".dashboard-widget-name").textContent} moved to position ${target + 1} of ${keys.length}.`;
      return true;
    },
  });

  rows.forEach(row => {
    const label = row.querySelector(".dashboard-widget-name").textContent;
    const handle = document.createElement("span");
    handle.className = "config-handle";
    handle.textContent = "⠿";
    handle.setAttribute("aria-hidden", "true");
    handle.title = "Drag to reorder";
    row.insertBefore(handle, row.firstChild);
    reorder.bind(row, row.dataset.widgetKey, label, handle);
    row.querySelectorAll(".dashboard-position-fallback").forEach(input => { input.hidden = true; });
  });
  reorder.sync();
  restore.hidden = false;

  restore.addEventListener("click", () => {
    keys.sort((left, right) => Number(byKey[left].dataset.defaultPosition) - Number(byKey[right].dataset.defaultPosition));
    keys.forEach(key => {
      const checkbox = byKey[key].querySelector('input[type="checkbox"]');
      checkbox.checked = false;
    });
    positions();
    reorder.sync();
    status.textContent = "Permission-based dashboard defaults restored. Select Save dashboard layout to keep them.";
  });
})();
