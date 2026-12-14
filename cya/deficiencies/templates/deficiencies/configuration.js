(() => {
  "use strict";

  const config = JSON.parse(document.getElementById("deficiency-configuration-config").textContent);
  const csrf = document.querySelector("#configuration-csrf [name=csrfmiddlewaretoken]").value;
  const status = document.getElementById("configuration-status");
  const error = document.getElementById("configuration-error");
  const categoryRows = document.querySelector("#configuration-categories tbody");
  const severityRows = document.querySelector("#configuration-severities tbody");
  const categoryHistory = document.querySelector("#configuration-category-history tbody");
  const severityHistory = document.querySelector("#configuration-severity-history tbody");
  const ranks = document.getElementById("configuration-ranks");
  const forms = [
    document.getElementById("configuration-category-create"),
    document.getElementById("configuration-severity-create"),
    document.getElementById("configuration-severity-reorder"),
  ];

  function newOperationId() {
    if (!window.crypto || !window.crypto.randomUUID) {
      throw new Error("A secure browser is required to save configuration.");
    }
    return window.crypto.randomUUID();
  }

  function setStatus(message) {
    status.textContent = message;
  }

  function showError(message) {
    error.textContent = message;
    error.hidden = false;
  }

  // Issue #532: a stale refusal is cleared when a new operation starts, so the alert region never
  // holds text from an earlier save.
  function hideError() {
    error.textContent = "";
    error.hidden = true;
  }

  // Issue #532 (NVDA finding B): after a successful save the tables are rebuilt, so focus moves to
  // the result in the status region, never to <body>.
  function focusStatus() {
    status.setAttribute("tabindex", "-1");
    status.focus();
  }

  // Issue #532 (NVDA finding A): a successful save is announced by what it did.
  function successText(editor, body) {
    const was = editor.dataset.active;
    const changed = (noun, name) => {
      if (was === "true" && body.active === false) { return "Retired " + noun + " " + name + "."; }
      if (was === "false" && body.active === true) { return "Restored " + noun + " " + name + "."; }
      return "Saved " + noun + " " + name + ".";
    };
    switch (editor.dataset.kind) {
      case "category-create": return "Added category " + body.label + ".";
      case "category-edit": return changed("category", body.label);
      case "severity-create": return "Added severity " + body.code + " (" + body.label + ").";
      case "severity-edit": return changed("severity", body.code + " (" + body.label + ")");
      case "severity-reorder": return "Saved the severity order.";
      default: return "Saved.";
    }
  }

  function clear(node) {
    while (node.firstChild) { node.removeChild(node.firstChild); }
  }

  function cell(row, value) {
    const td = document.createElement("td");
    td.textContent = value === null || value === undefined || value === "" ? "—" : String(value);
    row.appendChild(td);
    return td;
  }

  function textField(labelText, name, value, options = {}) {
    const wrapper = document.createElement("p");
    const label = document.createElement("label");
    const id = "configuration-" + name + "-" + Math.random().toString(36).slice(2);
    label.htmlFor = id;
    label.textContent = labelText;
    wrapper.appendChild(label);
    wrapper.appendChild(document.createElement("br"));
    const input = options.multiline ? document.createElement("textarea") : document.createElement("input");
    input.id = id;
    input.name = name;
    input.value = value === undefined || value === null ? "" : String(value);
    input.required = true;
    if (options.maxlength) { input.maxLength = options.maxlength; }
    if (options.pattern) { input.pattern = options.pattern; }
    if (options.number) {
      input.type = "number";
      input.min = "1";
      input.max = "65535";
      input.step = "1";
    }
    wrapper.appendChild(input);
    return wrapper;
  }

  function checkbox(labelText, name, checked) {
    const wrapper = document.createElement("p");
    const label = document.createElement("label");
    label.className = "check";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.name = name;
    input.checked = Boolean(checked);
    label.appendChild(input);
    label.appendChild(document.createTextNode(" " + labelText));
    wrapper.appendChild(label);
    return wrapper;
  }

  function button(label) {
    const result = document.createElement("button");
    result.className = "button";
    result.type = "submit";
    result.textContent = label;
    return result;
  }

  function form(kind, endpoint, label) {
    const result = document.createElement("form");
    result.className = "admin-form configuration-row-form";
    result.dataset.kind = kind;
    result.dataset.endpoint = endpoint;
    result.dataset.operationId = newOperationId();
    result.dataset.submitLabel = label;
    result.appendChild(button(label));
    result.addEventListener("submit", submit);
    return result;
  }

  function categoryForm(item) {
    const editor = form("category-edit", config.categories_url, "Save category");
    editor.dataset.categoryId = item.category_id;
    editor.dataset.active = String(Boolean(item.active));
    editor.insertBefore(textField("Label", "label", item.label, {maxlength: 200}), editor.firstChild);
    editor.insertBefore(checkbox("Supply-related", "supply_related", item.supply_related), editor.lastChild);
    editor.insertBefore(checkbox("Vehicle-related", "vehicle_related", item.vehicle_related), editor.lastChild);
    editor.insertBefore(checkbox("Active", "active", item.active), editor.lastChild);
    return editor;
  }

  function severityForm(item) {
    const editor = form("severity-edit", config.severities_url, "Save severity");
    editor.dataset.code = item.code;
    editor.dataset.rank = item.rank;
    editor.dataset.active = String(Boolean(item.active));
    const code = document.createElement("p");
    code.textContent = item.code;
    editor.insertBefore(code, editor.firstChild);
    editor.insertBefore(textField("Label", "label", item.label, {maxlength: 40}), editor.lastChild);
    editor.insertBefore(textField("Criteria", "description", item.description, {maxlength: 300, multiline: true}), editor.lastChild);
    editor.insertBefore(checkbox("Active", "active", item.active), editor.lastChild);
    return editor;
  }

  function renderCurrent(data) {
    clear(categoryRows);
    data.categories.forEach((item) => {
      const tr = document.createElement("tr");
      cell(tr, item.label + " (revision " + item.revision + ")");
      cell(tr, item.supply_related ? "Yes" : "No");
      cell(tr, item.vehicle_related ? "Yes" : "No");
      cell(tr, item.active ? "Active" : "Retired");
      const td = document.createElement("td");
      td.appendChild(categoryForm(item));
      tr.appendChild(td);
      categoryRows.appendChild(tr);
    });

    clear(severityRows);
    data.severities.forEach((item) => {
      const tr = document.createElement("tr");
      cell(tr, item.code + " (revision " + item.revision + ")");
      cell(tr, item.label + ": " + item.description);
      cell(tr, item.rank);
      cell(tr, item.active ? "Active" : "Retired");
      const td = document.createElement("td");
      td.appendChild(severityForm(item));
      tr.appendChild(td);
      severityRows.appendChild(tr);
    });

    clear(ranks);
    data.severities.filter((item) => item.active).forEach((item) => {
      const field = textField(item.label + " rank", "rank", item.rank, {number: true});
      field.dataset.rankCode = item.code;
      ranks.appendChild(field);
    });
  }

  function renderHistory(body, key, target, severity) {
    clear(target);
    body[key].forEach((item) => {
      const tr = document.createElement("tr");
      cell(tr, severity ? item.code + " — " + item.label : item.label);
      cell(tr, item.revision);
      if (severity) { cell(tr, item.rank); }
      cell(tr, item.active ? "Active" : "Retired");
      cell(tr, item.effective_at_display || item.effective_at);
      cell(tr, item.actor_display_name || item.actor_user_id || "Provisioning or migration");
      cell(tr, (item.actor_roles_at_time || []).join(", "));
      cell(tr, item.operation_id);
      target.appendChild(tr);
    });
  }

  // After a save, `done` names what was saved; it replaces "Configuration loaded." so the result is
  // what the status region announces.
  async function load(done) {
    hideError();
    if (!done) { setStatus("Loading configuration…"); }
    try {
      const response = await fetch(config.history_url, {
        credentials: "same-origin",
        cache: "no-store",
      });
      const body = await response.json();
      if (!response.ok) { throw new Error(body.code || "CONFIGURATION_UNAVAILABLE"); }
      renderCurrent(body);
      renderHistory(body, "category_history", categoryHistory, false);
      renderHistory(body, "severity_history", severityHistory, true);
      document.getElementById("configuration-history-truncated").hidden = !body.history_truncated;
      setStatus(done || "Configuration loaded.");
    } catch (failure) {
      showError("Configuration could not be loaded. Reload this page or contact an administrator. (" + failure.message + ")");
      setStatus(done ? done + " The page could not refresh; reload it to see the change." : "Configuration unavailable.");
    }
  }

  function payloadFor(editor) {
    const fields = new FormData(editor);
    const values = Object.fromEntries(fields.entries());
    const active = editor.querySelector('[name="active"]');
    values.active = active ? active.checked : false;
    values.operation_id = editor.dataset.operationId;
    switch (editor.dataset.kind) {
      case "category-create":
        values.supply_related = editor.querySelector('[name="supply_related"]').checked;
        values.vehicle_related = editor.querySelector('[name="vehicle_related"]').checked;
        return {url: config.categories_url, body: values};
      case "category-edit":
        values.category_id = editor.dataset.categoryId;
        values.supply_related = editor.querySelector('[name="supply_related"]').checked;
        values.vehicle_related = editor.querySelector('[name="vehicle_related"]').checked;
        return {url: config.categories_url, body: values};
      case "severity-create":
      case "severity-edit":
        values.rank = Number(values.rank || editor.dataset.rank);
        if (editor.dataset.kind === "severity-edit") { values.code = editor.dataset.code; }
        return {url: config.severities_url, body: values};
      case "severity-reorder": {
        const reordered = {};
        editor.querySelectorAll("[data-rank-code]").forEach((field) => {
          const input = field.querySelector('[name="rank"]');
          reordered[field.dataset.rankCode] = Number(input.value);
        });
        return {url: config.reorder_url, body: {operation_id: editor.dataset.operationId, ranks: reordered}};
      }
      default:
        throw new Error("UNKNOWN_FORM");
    }
  }

  async function submit(event) {
    event.preventDefault();
    const editor = event.currentTarget;
    // Issue #532 (finding C): a second activation while a save is in flight sends nothing.
    if (editor.dataset.busy === "1") { return; }
    editor.dataset.busy = "1";
    let request = null;
    let confirmed = false;
    hideError();
    setStatus("Saving configuration…");
    try {
      request = editor.dataset.pendingBody
        ? {url: editor.dataset.endpoint, body: JSON.parse(editor.dataset.pendingBody)}
        : payloadFor(editor);
      const response = await fetch(request.url, {
        method: "POST",
        credentials: "same-origin",
        headers: {"Content-Type": "application/json", "X-CSRFToken": csrf},
        body: JSON.stringify(request.body),
      });
      const body = await response.json();
      if (!response.ok) {
        if (response.status >= 500) {
          markUnconfirmed(editor, request);
          showError("The save outcome is not confirmed. Retry this same save, or reload the page before editing. (" + (body.code || "SAVE_UNCONFIRMED") + ")");
          setStatus("Save not confirmed.");
          return;
        }
        clearPending(editor);
        editor.dataset.operationId = newOperationId();
        if (body.code === "DUPLICATE_ACTIVE_RANK" && editor.dataset.kind.startsWith("severity-")) {
          showError("That rank is already used by an active severity. Reorder active levels to free the rank, then save again.");
        } else {
          showError("Nothing was changed. Check the values and try again. (" + (body.code || "SAVE_REFUSED") + ")");
        }
        setStatus("Configuration was not saved.");
        return;
      }
      // From here the server has confirmed the save: nothing below may mark it unconfirmed.
      confirmed = true;
      clearPending(editor);
      editor.dataset.operationId = newOperationId();
      const done = successText(editor, request.body);
      // Issue #532 (finding C): an add form is cleared once the server confirms, so pressing its
      // button again cannot send the same values; its required fields then stop an empty submit.
      if (editor.dataset.kind === "category-create" || editor.dataset.kind === "severity-create") {
        editor.reset();
      }
      await load(done);
      focusStatus();
    } catch (failure) {
      if (confirmed) {
        showError("Saved, but the page could not refresh. Reload it to see the change. (" + failure.message + ")");
      } else if (request) {
        markUnconfirmed(editor, request);
        showError("The save outcome is not confirmed. Retry this same save, or reload the page before editing. (" + failure.message + ")");
        setStatus("Save not confirmed.");
      } else {
        showError("The save could not be prepared. Check the form and try again. (" + failure.message + ")");
        setStatus("Configuration was not saved.");
      }
    } finally {
      delete editor.dataset.busy;
    }
  }

  function markUnconfirmed(editor, request) {
    editor.dataset.pendingBody = JSON.stringify(request.body);
    editor.querySelectorAll("input, select, textarea").forEach((control) => { control.disabled = true; });
    const submitButton = editor.querySelector('button[type="submit"]');
    if (submitButton) { submitButton.textContent = "Retry same save"; }
  }

  function clearPending(editor) {
    delete editor.dataset.pendingBody;
    editor.querySelectorAll("input, select, textarea").forEach((control) => { control.disabled = false; });
    const submitButton = editor.querySelector('button[type="submit"]');
    if (submitButton) { submitButton.textContent = editor.dataset.submitLabel || "Save"; }
  }

  forms.forEach((editor) => {
    editor.dataset.endpoint = editor.dataset.kind === "category-create"
      ? config.categories_url
      : (editor.dataset.kind === "severity-create" ? config.severities_url : config.reorder_url);
    editor.dataset.operationId = newOperationId();
    const submitButton = editor.querySelector('button[type="submit"]');
    if (submitButton) { editor.dataset.submitLabel = submitButton.textContent; }
    editor.addEventListener("submit", submit);
  });
  load();
})();
