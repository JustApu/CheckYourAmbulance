(function (root) {
  "use strict";

  // Native POST forms keep their ordinary browser submission and redirect. This adds a live
  // pending message and blocks a second submit while the first request is unresolved. On a long
  // request, retry is offered only when the form opts in and has an operation id, and it
  // resubmits the unchanged, inert form through the same native route.
  var TIMEOUT_MS = 15000;
  var states = [];

  function text(node) {
    if (!node) { return ""; }
    return (node.innerText || node.textContent || node.value || "").replace(/\s+/g, " ").trim();
  }

  function hasOperationId(form) {
    return !!(form.elements && form.elements.namedItem("operation_id"));
  }

  function pendingLabel(form, submitter) {
    var explicit = (submitter && submitter.getAttribute("data-pending-label")) ||
      form.getAttribute("data-pending-label");
    if (explicit) { return explicit; }
    var label = text(submitter) || form.getAttribute("aria-label") || "request";
    var match = label.match(/^([A-Za-z]+)(.*)$/);
    var verbs = {
      acknowledge: "Acknowledging", add: "Adding", adjust: "Adjusting", allow: "Allowing",
      apply: "Applying", approve: "Approving", archive: "Archiving", assign: "Assigning",
      attach: "Attaching", bind: "Binding", cancel: "Cancelling", carry: "Carrying",
      change: "Changing", check: "Checking", classify: "Classifying", clear: "Clearing",
      close: "Closing", confirm: "Confirming", convert: "Converting", copy: "Copying",
      correct: "Correcting", create: "Creating", decide: "Recording", deactivate: "Deactivating",
      delete: "Removing", detach: "Detaching", disable: "Disabling", discard: "Discarding",
      dispatch: "Dispatching", duplicate: "Duplicating", enable: "Enabling", end: "Ending",
      exempt: "Exempting", expand: "Expanding", export: "Exporting", extend: "Extending",
      finalize: "Finalizing", finish: "Finishing", import: "Importing", invalidate: "Invalidating",
      issue: "Issuing", link: "Linking", make: "Making", map: "Mapping", mark: "Marking",
      move: "Moving", open: "Opening", override: "Overriding", place: "Placing", post: "Posting",
      preview: "Previewing", publish: "Publishing", purge: "Purging", put: "Putting",
      reactivate: "Reactivating", receive: "Receiving", reconcile: "Reconciling", record: "Recording",
      release: "Releasing", remove: "Removing", reopen: "Reopening", replace: "Replacing",
      report: "Reporting", request: "Requesting", require: "Requiring", reset: "Resetting",
      resolve: "Resolving", resume: "Resuming", restore: "Restoring", retire: "Retiring", revoke: "Revoking",
      save: "Saving", send: "Sending", set: "Saving", sign: "Signing", start: "Starting",
      submit: "Submitting", suspend: "Suspending", transfer: "Transferring", undo: "Undoing",
      unbind: "Unbinding", update: "Updating", void: "Voiding", withdraw: "Withdrawing"
    };
    if (match && verbs[match[1].toLowerCase()]) {
      var detail = match[2].replace(/(?:…|\.{3})+$/, "");
      return verbs[match[1].toLowerCase()] + detail + "…";
    }
    return "Submitting: " + label + "…";
  }

  function focusIsLost(activeElement) {
    return !activeElement || activeElement === root.document.body || activeElement === root.document.documentElement;
  }

  function focusRecoveryControl(state) {
    if (!state.hadFocusAtSubmit || !focusIsLost(root.document.activeElement)) { return; }
    var recovery = state.retry.hidden ? state.reload : state.retry;
    if (recovery && typeof recovery.focus === "function") { recovery.focus(); }
  }

  function makeState(form) {
    if (form.__cyaFormFeedback) { return form.__cyaFormFeedback; }
    var status = root.document.createElement("p");
    status.className = "save-state save-state-pending";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    status.hidden = true;
    var icon = root.document.createElement("span");
    icon.className = "indicator-icon";
    icon.setAttribute("aria-hidden", "true");
    var message = root.document.createElement("span");
    message.className = "save-state-text";
    status.appendChild(icon);
    status.appendChild(message);
    form.parentNode.insertBefore(status, form.nextSibling);

    var retry = root.document.createElement("button");
    retry.type = "button";
    retry.className = "button";
    retry.textContent = "Retry same request";
    retry.hidden = true;
    status.parentNode.insertBefore(retry, status.nextSibling);
    var reload = root.document.createElement("button");
    reload.type = "button";
    reload.className = "button";
    reload.textContent = "Reload page";
    reload.hidden = true;
    status.parentNode.insertBefore(reload, retry.nextSibling);

    var state = {form: form, status: status, retry: retry, reload: reload, phase: "idle", timeout: null,
      submitter: null, label: "", hadFocusAtSubmit: false, retryRecoveryHadFocus: false};
    form.__cyaFormFeedback = state;
    states.push(state);
    retry.addEventListener("click", function () {
      if (state.phase !== "unconfirmed" || !form.hasAttribute("data-retry-safe") ||
          !hasOperationId(form)) { return; }
      state.retryRecoveryHadFocus = root.document.activeElement === retry ||
        root.document.activeElement === reload;
      clearTimeout(state.timeout);
      state.timeout = null;
      state.phase = "idle";
      retry.hidden = true;
      form.inert = false;
      try {
        if (typeof form.requestSubmit === "function") {
          if (state.submitter && state.submitter.form === form && !state.submitter.disabled) {
            form.requestSubmit(state.submitter);
          } else {
            form.requestSubmit();
          }
        } else {
          state.phase = "unconfirmed";
          form.inert = true;
          retry.hidden = true;
          root.cyaShell.setSaveState(status, "unconfirmed", "This browser cannot safely replay the request. Check the page before continuing.");
          state.retryRecoveryHadFocus = false;
        }
      } finally {
        if (state.phase === "idle") { state.retryRecoveryHadFocus = false; }
      }
    });
    reload.addEventListener("click", function () { root.location.reload(); });
    return state;
  }

  function start(state, submitter) {
    state.phase = "pending";
    state.submitter = submitter || null;
    state.label = pendingLabel(state.form, submitter);
    var activeElement = root.document.activeElement;
    state.hadFocusAtSubmit = !!(activeElement && (
      (state.form.contains && state.form.contains(activeElement)) ||
      activeElement === state.retry || activeElement === state.reload || state.retryRecoveryHadFocus));
    state.retryRecoveryHadFocus = false;
    state.form.inert = true;
    state.form.setAttribute("aria-busy", "true");
    state.retry.hidden = true;
    state.reload.hidden = true;
    state.status.hidden = false;
    root.cyaShell.setSaveState(state.status, "pending", state.label);
    clearTimeout(state.timeout);
    state.timeout = setTimeout(function () {
      if (state.phase !== "pending") { return; }
      markUnconfirmed(state, "No confirmation received.");
    }, Number(state.form.getAttribute("data-pending-timeout")) || TIMEOUT_MS);
  }

  function markUnconfirmed(state, reason) {
    state.phase = "unconfirmed";
    state.form.removeAttribute("aria-busy");
    state.status.hidden = false;
    if (state.form.hasAttribute("data-retry-safe") &&
        typeof state.form.requestSubmit === "function" &&
        hasOperationId(state.form)) {
      root.cyaShell.setSaveState(state.status, "unconfirmed",
        reason + " The request may have been recorded. Retry this unchanged request to safely check or replay it.");
      state.retry.hidden = false;
      state.reload.hidden = false;
    } else {
      root.cyaShell.setSaveState(state.status, "unconfirmed",
        reason + " The request may have been recorded. Check the current state before trying another action.");
      state.retry.hidden = true;
      state.reload.hidden = false;
    }
    focusRecoveryControl(state);
  }

  function onSubmit(event) {
    var form = event.target;
    if (!form || String(form.tagName).toLowerCase() !== "form" || event.defaultPrevented) { return; }
    var submitter = event.submitter || null;
    var method = (submitter && submitter.formMethod) || form.method || "get";
    var target = (submitter && submitter.formTarget) || form.target || "";
    if (String(method).toLowerCase() !== "post" || (target && target.toLowerCase() !== "_self")) { return; }
    var state = form.__cyaFormFeedback || makeState(form);
    if (state.phase !== "idle") {
      event.preventDefault();
      return;
    }
    start(state, submitter);
  }

  function reset() {
    states.forEach(function (state) {
      clearTimeout(state.timeout);
      state.timeout = null;
      state.phase = "idle";
      state.submitter = null;
      state.hadFocusAtSubmit = false;
      state.retryRecoveryHadFocus = false;
      state.form.inert = false;
      state.form.removeAttribute("aria-busy");
      state.status.hidden = true;
      state.retry.hidden = true;
      state.reload.hidden = true;
      root.cyaShell.setSaveState(state.status, "pending", "");
    });
  }

  function onPageShow(event) {
    if (!event || !event.persisted) { reset(); return; }
    states.forEach(function (state) {
      clearTimeout(state.timeout);
      state.timeout = null;
      if (state.phase === "pending") { markUnconfirmed(state, "Returned before confirmation."); }
    });
  }

  Array.prototype.forEach.call(root.document.querySelectorAll("form"), function (form) {
    if (String(form.method || "get").toLowerCase() === "post") { makeState(form); }
  });
  root.addEventListener("submit", onSubmit);
  // A native POST normally leaves this document. A back/forward-cache restore may leave its
  // result uncertain, so keep the same-operation recovery path instead of re-enabling the form.
  root.addEventListener("pageshow", onPageShow);
  root.addEventListener("pagehide", function () {
    states.forEach(function (state) { clearTimeout(state.timeout); state.timeout = null; });
  });
}(window));
