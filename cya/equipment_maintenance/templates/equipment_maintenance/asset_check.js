/* Crew-facing equipment check form behavior. Domain fields remain in the page and server. */
(function () {
  "use strict";
  if (!window.cyaShell || typeof window.cyaShell.createSaveFlow !== "function") { return; }

  var flow = window.cyaShell.createSaveFlow(function (url, payload) {
    var csrf = document.querySelector("[name=csrfmiddlewaretoken]");
    return window.cyaShell.postCommand(url, payload, csrf ? csrf.value : "");
  });
  var liveState = document.getElementById("equipment-check-live");
  var refreshButton = document.getElementById("equipment-check-refresh");
  var savesInFlight = 0, refreshOwed = false, authReloadOwed = false;
  var userKey = liveState && liveState.dataset.userId || "signed-out";
  var pendingPrefix = "cya-equipment-check-unconfirmed:";
  var draftsPrefix = "cya-equipment-check-drafts:";
  var pendingStorageKey = pendingPrefix + userKey;
  var draftsStorageKey = draftsPrefix + userKey;

  function clearOtherUsersStorage() {
    try {
      var remove = [];
      for (var index = 0; index < sessionStorage.length; index += 1) {
        var key = sessionStorage.key(index);
        if ((key === "cya-equipment-check-unconfirmed" || key === "cya-equipment-check-drafts" ||
          (key && key.indexOf(pendingPrefix) === 0 && key !== pendingStorageKey) ||
          (key && key.indexOf(draftsPrefix) === 0 && key !== draftsStorageKey))) {
          remove.push(key);
        }
      }
      remove.forEach(function (key) { sessionStorage.removeItem(key); });
    } catch (error) { /* user-specific keys still prevent another user's request from being restored */ }
  }
  clearOtherUsersStorage();

  function pendingSaves() {
    try {
      var value = JSON.parse(sessionStorage.getItem(pendingStorageKey) || "{}");
      return value && typeof value === "object" && !Array.isArray(value) ? value : {};
    } catch (error) { return {}; }
  }

  function rememberPending(form, entry) {
    if (!entry || !entry.payload) { return; }
    var saved = pendingSaves();
    saved[formKey(form)] = {payload: entry.payload, url: entry.url || form.getAttribute("action") || window.location.href};
    try { sessionStorage.setItem(pendingStorageKey, JSON.stringify(saved)); } catch (error) { /* the visible Retry remains available */ }
  }

  function forgetPending(form) {
    var saved = pendingSaves();
    delete saved[formKey(form)];
    try {
      if (Object.keys(saved).length) { sessionStorage.setItem(pendingStorageKey, JSON.stringify(saved)); }
      else { sessionStorage.removeItem(pendingStorageKey); }
    } catch (error) { /* a completed page can still be refreshed */ }
  }

  function hasUnconfirmed() {
    return Array.from(document.querySelectorAll("form[method=post]")).some(function (form) {
      return form.__cyaSaveEntry && form.__cyaSaveEntry.status === "unconfirmed";
    });
  }

  function hasReviewPending() {
    return Array.from(document.querySelectorAll("form[method=post]")).some(function (form) {
      return form.dataset.reviewRequired === "true";
    });
  }

  function hasActiveEntry() {
    var active = document.activeElement;
    if (active && active.form && active.name && active.type !== "hidden") { return true; }
    return Array.from(document.querySelectorAll("form[method=post]")).some(function (form) {
      return draftFields(form).some(function (field) {
        if (field.type === "checkbox" || field.type === "radio") {
          return field.checked !== field.defaultChecked;
        }
        if (field.tagName === "SELECT") {
          // Without a marked default, the browser selects the first option.
          var marked = Array.from(field.options).findIndex(function (option) { return option.defaultSelected; });
          return field.selectedIndex !== Math.max(marked, 0);
        }
        return field.value !== field.defaultValue;
      });
    });
  }

  function showWaitingForUpdate() {
    if (liveState) { liveState.textContent = "Updated check information is waiting."; }
    if (refreshButton) { refreshButton.hidden = false; }
  }

  function maybeRefreshWhenEditingEnds() {
    if (refreshOwed && !hasActiveEntry() && !savesInFlight && !hasUnconfirmed() && !hasReviewPending()) {
      refreshPage();
    }
  }

  function formKey(form) {
    function value(name) {
      var field = form.querySelector('[name="' + name + '"]');
      return field ? field.value : "";
    }
    var key = ["action", "session_id", "item_id", "check_id"].map(value).join("|");
    var verified = value("verification_for_deficiency_id");
    return verified ? key + "|" + verified : key;
  }

  function draftFields(form) {
    var fields = [];
    form.querySelectorAll("input, select, textarea").forEach(function (field) {
      if (field.name && field.type !== "hidden" && !field.disabled) { fields.push(field); }
    });
    return fields;
  }

  function preserveDrafts(exceptForm) {
    var saved = [];
    document.querySelectorAll("form[method=post]").forEach(function (form) {
      if (form === exceptForm) { return; }
      var fields = draftFields(form).map(function (field) {
        return {name: field.name, value: field.value, checked: !!field.checked};
      });
      if (fields.length) { saved.push({key: formKey(form), fields: fields}); }
    });
    try { sessionStorage.setItem(draftsStorageKey, JSON.stringify(saved)); } catch (error) { /* a reload still reconciles server state */ }
  }

  function restoreDrafts() {
    var saved;
    try { saved = JSON.parse(sessionStorage.getItem(draftsStorageKey) || "[]"); }
    catch (error) { saved = []; }
    try { sessionStorage.removeItem(draftsStorageKey); } catch (error) { /* storage can be unavailable */ }
    if (!Array.isArray(saved) || !saved.length) { return; }
    saved.forEach(function (entry) {
      var form = Array.from(document.querySelectorAll("form[method=post]")).find(function (candidate) {
        return formKey(candidate) === entry.key;
      });
      if (!form || !Array.isArray(entry.fields)) { return; }
      entry.fields.forEach(function (value, index) {
        var field = draftFields(form)[index];
        if (!field || field.name !== value.name) { return; }
        if (field.type === "checkbox" || field.type === "radio") { field.checked = value.checked; }
        else { field.value = value.value; }
      });
    });
    if (liveState) { liveState.textContent = "Updated check information. Your unsaved entries were restored for review."; }
  }

  function restorePendingSaves() {
    var saved = pendingSaves();
    Object.keys(saved).forEach(function (key) {
      var record = saved[key];
      if (!record || !record.payload || typeof record.payload !== "object") { return; }
      var form = Array.from(document.querySelectorAll("form[method=post]")).find(function (candidate) {
        return formKey(candidate) === key;
      });
      if (!form) { return; }
      form.querySelectorAll("input, select, textarea").forEach(function (field) {
        if (field.name && field.name !== "csrfmiddlewaretoken" && Object.prototype.hasOwnProperty.call(record.payload, field.name)) {
          field.value = record.payload[field.name];
        }
      });
      var entry = {payload: record.payload, url: record.url, status: "unconfirmed", text: "The request may or may not have been recorded."};
      form.__cyaSaveEntry = entry;
      showRetry(form, entry);
    });
  }

  function refreshPage() {
    if (document.hidden || savesInFlight || hasUnconfirmed() || hasReviewPending()) {
      refreshOwed = true;
      if (liveState && (hasUnconfirmed() || hasReviewPending())) {
        liveState.textContent = hasUnconfirmed() ?
          "Updated check information is waiting. Retry the unconfirmed save before refreshing this page." :
          "Updated check information is waiting. Review the message on the form before refreshing this page.";
      }
      return;
    }
    if (hasActiveEntry()) {
      refreshOwed = true;
      showWaitingForUpdate();
      return;
    }
    if (refreshButton) { refreshButton.hidden = true; }
    preserveDrafts();
    refreshOwed = false;
    window.location.reload();
  }

  if (refreshButton) {
    refreshButton.addEventListener("click", function () {
      if (!refreshOwed || document.hidden || savesInFlight || hasUnconfirmed() || hasReviewPending()) { return; }
      if (liveState) { liveState.textContent = "Loading updated check information."; }
      refreshButton.hidden = true;
      preserveDrafts();
      refreshOwed = false;
      window.location.reload();
    });
  }

  document.addEventListener("focusout", function () {
    window.setTimeout(maybeRefreshWhenEditingEnds, 0);
  });
  document.addEventListener("input", maybeRefreshWhenEditingEnds);
  document.addEventListener("change", maybeRefreshWhenEditingEnds);

  function newOperationId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") { return window.crypto.randomUUID(); }
    var bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    return Array.from(bytes, function (value) { return value.toString(16).padStart(2, "0"); }).join("")
      .replace(/^(........)(....)(....)(....)(............)$/, "$1-$2-$3-$4-$5");
  }

  function messageNode(form) {
    var node = form.querySelector("[data-save-message]");
    if (!node) {
      node = document.createElement("p");
      node.dataset.saveMessage = "";
      node.setAttribute("role", "status");
      node.setAttribute("aria-live", "polite");
      form.appendChild(node);
    }
    return node;
  }

  function focusErrorMessage(node) {
    node.setAttribute("role", "alert");
    node.setAttribute("tabindex", "-1");
    node.focus();
  }

  function payloadFor(form, submitter) {
    var data = submitter ? new FormData(form, submitter) : new FormData(form);
    var payload = {};
    data.forEach(function (value, key) {
      if (typeof value === "string" && key !== "csrfmiddlewaretoken") { payload[key] = value; }
    });
    return payload;
  }

  function setPending(form, pending) {
    form.dataset.pending = pending ? "true" : "false";
    form.querySelectorAll("button[type=submit], input[type=submit]").forEach(function (button) {
      button.disabled = pending;
    });
  }

  function enableFields(form) {
    form.querySelectorAll("input, select, textarea").forEach(function (control) { control.disabled = false; });
  }

  function showRetry(form, entry) {
    var line = messageNode(form);
    line.textContent = "The server did not answer. This may or may not have been recorded. Retry sends the same request.";
    focusErrorMessage(line);
    var retry = document.createElement("button");
    retry.type = "button";
    retry.className = "button";
    retry.textContent = "Retry this save";
    retry.addEventListener("click", function () { send(form, entry, null, true); });
    line.appendChild(document.createTextNode(" "));
    line.appendChild(retry);
    form.querySelectorAll("input, select, textarea, button[type=submit]").forEach(function (control) { control.disabled = true; });
  }

  function send(form, entry, payload, retrying) {
    var line = messageNode(form);
    line.textContent = retrying ? "Retrying the same save…" : "Saving…";
    line.setAttribute("role", "status");
    setPending(form, true);
    savesInFlight += 1;
    var url = entry.url || form.getAttribute("action") || window.location.href;
    entry.url = url;
    var request = retrying ? flow.retry(entry, url) : flow.send(entry, url, payload);
    entry.status = "pending";
    rememberPending(form, entry);
    request.then(function (answer) {
      savesInFlight = Math.max(0, savesInFlight - 1);
      setPending(form, false);
      if (answer.kind === "committed") {
        forgetPending(form);
        line.textContent = "Saved. Refreshing the equipment check page.";
        if (window.cyaShell.toast) { window.cyaShell.toast("Equipment check saved."); }
        var item = form.closest("li[id^='item-']");
        if (item && ["record", "correct", "invalidate"].indexOf(entry.payload.action) >= 0) {
          try { sessionStorage.setItem("cya-equipment-check-focus", item.id); } catch (error) { /* focus is a convenience */ }
        }
        preserveDrafts(form);
        var target = new URL(window.location.href);
        if (["record", "correct", "invalidate"].indexOf(entry.payload.action) >= 0) {
          target.searchParams.set("saved", "1");
        } else {
          target.searchParams.delete("saved");
          target.searchParams.set("result", entry.payload.action);
        }
        if (["start", "reopen"].indexOf(entry.payload.action) >= 0 && answer.body.result.session_id) {
          target.searchParams.set("session", answer.body.result.session_id);
        }
        window.location.assign(target.toString());
        return;
      }
      if (answer.kind === "conflict") {
        forgetPending(form);
        enableFields(form);
        var newest = answer.body.newest || {};
        var acknowledgement = form.querySelector("[name=acknowledges_check_id]");
        if (acknowledgement && newest.check_id) { acknowledgement.value = newest.check_id; }
        var operation = form.querySelector("[name=operation_id]");
        if (operation) { operation.value = newOperationId(); }
        var actor = newest.actor && newest.actor.display_name || "Another crew member";
        var outcomeWords = {PASSED: "Passed", FAILED: "Failed", UNABLE_TO_INSPECT: "Unable to inspect"};
        var when = newest.station_recorded_at || "a later time";
        line.textContent = actor + " recorded " + (outcomeWords[newest.outcome] || "a check") +
          " at " + when + ". Nothing was saved from this attempt. Review the earlier result, then submit again if you still want to record yours.";
        focusErrorMessage(line);
        form.__cyaSaveEntry = null;
        form.dataset.reviewRequired = "true";
        if (authReloadOwed || refreshOwed) {
          line.appendChild(document.createTextNode(" Updated check information is available after you review this result."));
          authReloadOwed = false;
          refreshOwed = false;
        }
        return;
      }
      if (answer.kind === "unconfirmed") {
        entry.status = "unconfirmed";
        rememberPending(form, entry);
        showRetry(form, entry);
        return;
      }
      forgetPending(form);
      enableFields(form);
      var refusal = answer.body || {};
      var problemDetails = form.querySelector("details");
      if (problemDetails && (refusal.path && refusal.path.indexOf("deficiency.") === 0 ||
        refusal.code === "DEFICIENCY_REQUIRED")) {
        problemDetails.open = true;
      }
      var refusalWords = {
        FORBIDDEN: "You are no longer permitted to save this change.",
        EXPLANATION_REQUIRED: "Add a reason before saving Unable to inspect.",
        DEFICIENCY_REQUIRED: "Choose an existing problem or complete the new problem details.",
        INVALID_OBSERVATION: "Enter a valid count, measurement, or date for this item.",
        INVALID_OUTCOME: "Choose a result that matches the value recorded for this item.",
        MALFORMED_REQUEST: "The request could not be read. Review your entries and try again.",
        DEFICIENCY_NOT_ALLOWED: "Problem details can only be saved with Failed or Unable to inspect.",
        ASSET_RETIRED: "This asset is retired or written off, so no new check can be recorded.",
        CHECKLIST_CHANGED: "The checklist changed. Review the current checklist before trying again."
      };
      line.textContent = (refusal.message || refusalWords[refusal.code] ||
        "The change was not accepted. Review the values and try again.") + " Your entries are still here.";
      focusErrorMessage(line);
      form.__cyaSaveEntry = null;
      form.dataset.reviewRequired = "true";
      if (authReloadOwed || refreshOwed) {
        line.appendChild(document.createTextNode(" Updated check information is available after you review this result."));
        authReloadOwed = false;
        refreshOwed = false;
      }
    }, function () {
      savesInFlight = Math.max(0, savesInFlight - 1);
      setPending(form, false);
      entry.status = "unconfirmed";
      rememberPending(form, entry);
      showRetry(form, entry);
    });
  }

  document.querySelectorAll("form[method=post]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (form.dataset.pending === "true") { event.preventDefault(); return; }
      event.preventDefault();
      form.dataset.reviewRequired = "false";
      var payload = payloadFor(form, event.submitter);
      var entry = {payload: null, status: "idle"};
      form.__cyaSaveEntry = entry;
      send(form, entry, payload, false);
    });
  });

  var focusId = sessionStorage.getItem("cya-equipment-check-focus");
  if (focusId) {
    sessionStorage.removeItem("cya-equipment-check-focus");
    var item = document.getElementById(focusId);
    var settled = document.getElementById("verified-problem");
    // The check that settles a problem changes the whole page, so its news comes first.
    var target = settled && settled.hasAttribute("data-settled") ? settled : item && item.querySelector("h2");
    if (target) {
      target.tabIndex = -1;
      target.focus({preventScroll: true});
      target.scrollIntoView({block: "center"});
    }
  }

  restoreDrafts();
  restorePendingSaves();

  if (liveState && liveState.dataset.url && window.WebSocket) {
    var socket = null, backoff = 1000, stopped = false, reconnectNeeded = false;
    function connect() {
      if (stopped) { return; }
      var scheme = window.location.protocol === "https:" ? "wss://" : "ws://";
      try { socket = new WebSocket(scheme + window.location.host + liveState.dataset.url); }
      catch (error) {
        liveState.textContent = "Live updates could not connect. Reconnecting…";
        reconnectNeeded = true;
        window.setTimeout(connect, backoff);
        backoff = Math.min(backoff * 2, 30000);
        return;
      }
      socket.onopen = function () {
        liveState.textContent = "Live check updates connected.";
        if (reconnectNeeded) { reconnectNeeded = false; refreshPage(); }
        backoff = 1000;
      };
      socket.onmessage = function (event) {
        var message;
        try { message = JSON.parse(event.data); } catch (error) { message = null; }
        if (!message || message.type !== "connection.ready") { refreshPage(); }
      };
      socket.onclose = function (event) {
        socket = null;
        if (stopped) { return; }
        if (event.code === 4401 || event.code === 4403) {
          stopped = true;
          liveState.textContent = "Your sign-in or equipment-check access changed.";
          if (savesInFlight) { authReloadOwed = true; }
          else { refreshPage(); }
          return;
        }
        liveState.textContent = "Live updates paused. Reconnecting…";
        reconnectNeeded = true;
        window.setTimeout(connect, backoff);
        backoff = Math.min(backoff * 2, 30000);
      };
    }
    window.addEventListener("pagehide", function () { stopped = true; });
    var wasHidden = document.hidden;
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        wasHidden = true;
      } else if (wasHidden) {
        wasHidden = false;
        refreshPage();
      }
    });
    connect();
  }
})();
