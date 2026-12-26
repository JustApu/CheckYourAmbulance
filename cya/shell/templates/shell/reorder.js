// Shared reorder controls for pages that keep their own state and persistence.
window.CYAReorder = (() => {
  "use strict";

  function attach(options) {
    const {list, order, rowFor, frozen, changed, announce} = options;

    function sync() {
      const keys = order();
      keys.forEach((key, index) => {
        const row = rowFor(key);
        list.appendChild(row);
        row.reorderUp.disabled = frozen() || index === 0;
        row.reorderDown.disabled = frozen() || index === keys.length - 1;
      });
    }

    function move(key, target, focusButton) {
      const keys = order();
      const from = keys.indexOf(key);
      if (from < 0 || target < 0 || target >= keys.length || target === from) {
        return false;
      }
      if (!changed(key, from, target)) { return false; }
      sync();
      if (announce) { announce(key, target, keys.length); }
      if (focusButton) {
        const row = rowFor(key);
        (focusButton.disabled ? (target < from ? row.reorderDown : row.reorderUp) : focusButton).focus();
      }
      return true;
    }

    function bind(row, key, label, handle, controls = {}) {
      const up = controls.up || document.createElement("button");
      up.type = "button";
      if (!controls.up) {
        up.className = "button reorder-move";
        up.textContent = "Move up";
        up.setAttribute("aria-label", "Move up " + label);
      }
      up.addEventListener("click", () => move(key, order().indexOf(key) - 1, up));
      const down = controls.down || document.createElement("button");
      down.type = "button";
      if (!controls.down) {
        down.className = "button reorder-move";
        down.textContent = "Move down";
        down.setAttribute("aria-label", "Move down " + label);
      }
      down.addEventListener("click", () => move(key, order().indexOf(key) + 1, down));
      row.reorderUp = up;
      row.reorderDown = down;
      row.moveButtons = {up, down};
      if (!controls.up) { row.appendChild(up); }
      if (!controls.down) { row.appendChild(down); }

      if (!handle) { return; }
      handle.setAttribute("draggable", "false");
      handle.addEventListener("pointerdown", () => { row.draggable = true; });
      const settle = () => { if (!row.classList.contains("is-dragging")) { row.draggable = false; } };
      handle.addEventListener("pointerup", settle);
      handle.addEventListener("pointercancel", () => setTimeout(settle, 0));
      row.addEventListener("pointerdown", event => { if (!handle.contains(event.target)) { settle(); } });
      row.addEventListener("dragstart", event => {
        if (event.dataTransfer) { event.dataTransfer.setData("text/plain", key); }
        row.classList.add("is-dragging");
      });
      row.addEventListener("dragend", () => {
        row.draggable = false;
        row.classList.remove("is-dragging");
      });
      row.addEventListener("dragover", event => event.preventDefault());
      row.addEventListener("drop", event => {
        event.preventDefault();
        const from = event.dataTransfer ? event.dataTransfer.getData("text/plain") : "";
        if (!from || from === key) { return; }
        move(from, order().indexOf(key));
      });
    }

    return {bind, sync};
  }

  return {attach};
})();
