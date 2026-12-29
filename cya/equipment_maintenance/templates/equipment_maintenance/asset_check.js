/* Crew-facing equipment check form behavior. Domain fields remain in the page and server. */
(function () {
  "use strict";
  if (!window.cyaShell || typeof window.cyaShell.createSaveFlow !== "function") { return; }

  var flow = window.cyaShell.createSaveFlow(function (url, payload) {
    var csrf = document.querySelector("[name=csrfmiddlewaretoken]");
    return window.cyaShell.postCommand(url, payload, csrf ? csrf.value : "");
  });
  var liveState = document.getElementById("equipment-check-live");
  var savesInFlight = 0, refreshOwed = false, authReloadOwed = false;

  function formKey(form) {
    return ["action", "session_id", "item_id", "check_id"].map(function (name) {
      var field = form.querySelector('[name="' + name + '"]');
      return field ? field.value : "";
    }).join("|");
  }

  function draftFields(form) {
    var fields = [];
    form.querySelectorAll("input, select, textarea").forEach(function (field) {
      if (field.name && field.type !== "hidden" && !field.disabled) { fields.push(field); }
    });
    return fields;
  }

  function preserveDrafts() {
    var saved = [];
    document.querySelectorAll("form[method=post]").forEach(function (form) {
      var fields = draftFields(form).map(function (field) {
        return {name: field.name, value: field.value, checked: !!field.checked};
      });
      if (fields.length) { saved.push({key: formKey(form), fields: fields}); }
    });
    try { sessionStorage.setItem("cya-equipment-check-drafts", JSON.stringify(saved)); } catch (error) { /* a reload still reconciles server state */ }
  }

  function restoreDrafts() {
    var saved;
    try { saved = JSON.parse(sessionStorage.getItem("cya-equipment-check-drafts") || "[]"); }
    catch (error) { saved = []; }
    try { sessionStorage.removeItem("cya-equipment-check-drafts"); } catch (error) { /* storage can be unavailable */ }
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

  function refreshPage() {
    if (document.hidden || savesInFlight) { refreshOwed = true; return; }
    preserveDrafts();
    window.location.reload();
  }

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

  function payloadFor(form, submitter) {
    var data = submitter ? new FormData(form, submitter) : new FormData(form);
    var payload = {};
    data.forEach(function (value, key) { if (typeof value === "string") { payload[key] = value; } });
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
    line.setAttribute("role", "alert");
    var retry = document.createElement("button");
    retry.type = "button";
    retry.className = "button";
    retry.textContent = "Retry this save";
    retry.addEventListener("click", function () { send(form, entry, null, true); });
    line.appendChild(document.createTextNode(" "));
    line.appendChild(retry);
    form.querySelectorAll("input, select, textarea").forEach(function (control) { control.disabled = true; });
  }

  function send(form, entry, payload, retrying) {
    var line = messageNode(form);
    line.textContent = retrying ? "Retrying the same save…" : "Saving…";
    line.setAttribute("role", "status");
    setPending(form, true);
    savesInFlight += 1;
    var request = retrying ? flow.retry(entry, form.action || window.location.href) :
      flow.send(entry, form.action || window.location.href, payload);
    request.then(function (answer) {
      savesInFlight = Math.max(0, savesInFlight - 1);
      setPending(form, false);
      if (answer.kind === "committed") {
        line.textContent = "Saved. Refreshing the equipment check page.";
        if (window.cyaShell.toast) { window.cyaShell.toast("Equipment check saved."); }
        var item = form.closest("li[id^='item-']");
        if (item && ["record", "correct", "invalidate"].indexOf(entry.payload.action) >= 0) {
          sessionStorage.setItem("cya-equipment-check-focus", item.id);
        }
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
        enableFields(form);
        var newest = answer.body.newest || {};
        var acknowledgement = form.querySelector("[name=acknowledges_check_id]");
        if (acknowledgement && newest.check_id) { acknowledgement.value = newest.check_id; }
        var operation = form.querySelector("[name=operation_id]");
        if (operation) { operation.value = newOperationId(); }
        var actor = newest.actor && newest.actor.display_name || "Another crew member";
        line.textContent = actor + " recorded " + String(newest.outcome || "a check").toLowerCase().replace(/_/g, " ") +
          " at " + (newest.server_recorded_at || "a later time") + ". Nothing was saved from this attempt. Review the earlier result, then submit again if you still want to record yours.";
        line.setAttribute("role", "alert");
        form.__cyaSaveEntry = null;
        if (authReloadOwed || refreshOwed) {
          authReloadOwed = false;
          refreshOwed = false;
          refreshPage();
        }
        return;
      }
      if (answer.kind === "unconfirmed") {
        showRetry(form, entry);
        return;
      }
      enableFields(form);
      line.textContent = answer.code === "FORBIDDEN" ?
        "You are no longer permitted to save this change. Reload the page." :
        "The change was not accepted. Review the values and reload before trying again.";
      line.setAttribute("role", "alert");
      form.__cyaSaveEntry = null;
      if (authReloadOwed || (refreshOwed && answer.kind === "conflict")) {
        authReloadOwed = false;
        refreshOwed = false;
        refreshPage();
      } else if (refreshOwed && answer.kind !== "unconfirmed") {
        refreshOwed = false;
        refreshPage();
      }
    });
  }

  document.querySelectorAll("form[method=post]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (form.dataset.pending === "true") { event.preventDefault(); return; }
      event.preventDefault();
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
    var target = item && item.querySelector("h2");
    if (target) { target.tabIndex = -1; target.focus({preventScroll: true}); }
  }

  restoreDrafts();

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
          liveState.textContent = "Your sign-in or equipment-check access changed. Reloading this page.";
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
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) {
        if (refreshOwed) { refreshOwed = false; refreshPage(); }
        else { refreshPage(); }
      }
    });
    connect();
  }
})();
