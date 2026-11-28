(function (root) {
  "use strict";
  // Focus-managed dialogs (issue #314), shared by every screen. Extracted from the inspection
  // checklist, whose behaviour NVDA testing accepted on 2026-11-28 (issue #283):
  //
  // - A dialog is a non-modal show() dialog with its own Tab trap and Escape handling. While it
  //   is open every other child of <body> is inert, so the page cannot be reached.
  // - On close the whole page is restored BEFORE focus returns to the invoking control, and the
  //   focused control's ancestors are never changed afterwards (that makes NVDA announce it twice
  //   and miscount its list).
  // - The dialog then stays in the accessibility tree, visually hidden, for SETTLE_FRAMES animation
  //   frames (about 500 ms) before close(), so NVDA's browse-mode caret follows focus to the
  //   control instead of landing on unrelated content (banner, navigation, another item).
  //   Hiding it with hidden, display:none, inert or aria-hidden during that time would undo this.
  // - A managed dialog must be a direct child of <body>: inerting the page would otherwise inert
  //   the dialog's own ancestor. A nested dialog throws in development (<html data-cya-debug>,
  //   set when DEBUG is on) and whenever CyaDialogs.strict is set, as the harnesses do. In
  //   production it is reported with console.error and the body child holding it is left usable.
  //
  // Usage: CyaDialogs.bind(dialog, onCancel) once; CyaDialogs.open(dialog) to show it;
  // CyaDialogs.close(dialog, target, afterClose) to return focus to target and close it. Send any
  // request before close(): afterClose runs only after the settling delay, and animation frames
  // pause in a hidden tab. Give the dialog class "focus-managed-dialog": shell.css styles it on
  // every screen, including the invisible settling state.
  var SETTLE_FRAMES = 30;
  var CLOSING = "cya-dialog-closing";
  var FOCUSABLE = "a[href], button, input, select, textarea, [tabindex]";
  var inertPageChildren = [], pendingClose = null;

  function developmentPage() {
    var html = document.documentElement;
    return !!(html && html.hasAttribute && html.hasAttribute("data-cya-debug"));
  }

  function withoutClosing(dialog) {
    return String(dialog.className || "").replace(/\s*cya-dialog-closing\b/g, "").trim();
  }
  function focusableIn(dialog) {
    var candidates = Array.prototype.slice.call(dialog.querySelectorAll(FOCUSABLE));
    return candidates.filter(function (node) {
      if (node.disabled || node.hidden || node.getAttribute("aria-hidden") === "true") { return false; }
      if (node.tabIndex < 0 || node.getAttribute("tabindex") === "-1") { return false; }
      for (var parent = node; parent && parent !== dialog; parent = parent.parentNode) {
        if (parent.hidden || parent.inert) { return false; }
      }
      return true;
    });
  }
  // The child of <body> that holds the dialog: the dialog itself when it is placed correctly.
  function bodyChildOf(dialog) {
    var node = dialog;
    while (node && node.parentNode && node.parentNode !== document.body) { node = node.parentNode; }
    if (node !== dialog) {
      var message = "CyaDialogs: dialog #" + (dialog.id || "?") + " must be a direct child of <body>.";
      if (api.strict) { throw new Error(message); }
      if (root.console && root.console.error) { root.console.error(message); }
    }
    return node && node.parentNode === document.body ? node : dialog;
  }
  // Finish a close still settling, before another dialog opens.
  function finishPendingClose() {
    var pending = pendingClose;
    if (!pending) { return; }
    pendingClose = null;
    pending.finish();
  }
  function bind(dialog, onCancel) {
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("tabindex", "-1");
    dialog.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        event.preventDefault();
        if (event.stopPropagation) { event.stopPropagation(); }
        onCancel();
        return;
      }
      if (event.key !== "Tab") { return; }
      var controls = focusableIn(dialog), current = document.activeElement;
      if (!controls.length) {
        event.preventDefault();
        dialog.focus({preventScroll: true});
        return;
      }
      var index = controls.indexOf(current);
      if (event.shiftKey && index <= 0) {
        event.preventDefault();
        controls[controls.length - 1].focus({preventScroll: true});
      } else if (!event.shiftKey && (index < 0 || index === controls.length - 1)) {
        event.preventDefault();
        controls[0].focus({preventScroll: true});
      }
    });
    dialog.addEventListener("cancel", function (event) { event.preventDefault(); onCancel(); });
  }
  function open(dialog) {
    finishPendingClose();
    var holder = bodyChildOf(dialog);
    dialog.closeScheduled = false;
    dialog.className = withoutClosing(dialog);
    dialog.hidden = false;
    dialog.setAttribute("aria-modal", "true");
    if (typeof dialog.show === "function") { dialog.show(); }
    else { dialog.setAttribute("open", ""); }
    var controls = focusableIn(dialog);
    (controls[0] || dialog).focus({preventScroll: true});
    inertPageChildren = [];
    Array.prototype.forEach.call(document.body.children, function (child) {
      if (child === dialog || child === holder || child.tagName === "SCRIPT") { return; }
      inertPageChildren.push({node: child, wasInert: child.inert});
      child.inert = true;
    });
  }
  function close(dialog, target, afterClose) {
    if (dialog.closeScheduled) { return; }
    dialog.closeScheduled = true;
    var restoreStates = inertPageChildren.slice();
    inertPageChildren = [];
    // Restore the complete page tree before moving focus (see above).
    restoreStates.forEach(function (entry) { entry.node.inert = entry.wasInert; });
    dialog.removeAttribute("aria-modal");
    if (target && document.contains(target)) { target.focus({preventScroll: true}); }
    function finish() {
      if (pendingClose && pendingClose.dialog === dialog) { pendingClose = null; }
      if (typeof dialog.close === "function") { dialog.close(); }
      else { dialog.removeAttribute("open"); }
      dialog.hidden = true;
      dialog.className = withoutClosing(dialog);
      dialog.closeScheduled = false;
      if (afterClose) { afterClose(); }
    }
    dialog.className = (withoutClosing(dialog) + " " + CLOSING).trim();
    var pending = {dialog: dialog, finish: finish};
    pendingClose = pending;
    var frames = SETTLE_FRAMES;
    function settle() {
      if (pendingClose !== pending) { return; }
      frames -= 1;
      if (frames <= 0) { finish(); }
      else if (typeof root.requestAnimationFrame === "function") { root.requestAnimationFrame(settle); }
      else { setTimeout(settle, 16); }
    }
    settle();
  }

  var api = {bind: bind, open: open, close: close, focusableIn: focusableIn,
    SETTLE_FRAMES: SETTLE_FRAMES, strict: developmentPage()};
  root.CyaDialogs = api;
})(window);
