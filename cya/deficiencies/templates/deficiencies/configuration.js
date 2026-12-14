(() => {
  "use strict";

  // Issue #538: one row per category or severity level. The name is the edit field, the flags are
  // toggle pills, each row has its own History, and active severity levels are ordered with Move up /
  // Move down (or by dragging) and saved with one Save order. The API and its rules are unchanged.
  const config = JSON.parse(document.getElementById("deficiency-configuration-config").textContent);
  const csrf = document.querySelector("#configuration-csrf [name=csrfmiddlewaretoken]").value;
  const status = document.getElementById("configuration-status");
  const error = document.getElementById("configuration-error");
  const categoryList = document.getElementById("configuration-categories");
  const severityList = document.getElementById("configuration-severities");
  const retiredList = document.getElementById("configuration-retired-severities");
  const retiredSection = document.getElementById("configuration-retired-severities-section");
  const saveOrder = document.getElementById("configuration-save-order");
  const orderState = document.getElementById("configuration-order-state");
  const newRank = document.getElementById("new-severity-rank");
  const forms = [
    document.getElementById("configuration-category-create"),
    document.getElementById("configuration-severity-create"),
  ];

  // The active levels in their on-screen order, the order the server last confirmed, and the
  // server's active ranks (a reorder hands the same ranks out again in the new order).
  const order = {codes: [], saved: [], ranks: [], rows: {}, labels: {}};
  // Each row's form by key ("category:<id>" or "severity:<code>"), so a rebuild after one save can
  // keep what was typed but not yet saved in the other rows (Codex, #552 comment 7685410778).
  let rowForms = new Map();
  const EDITABLE = ["label", "description", "active", "supply_related", "vehicle_related", "rank"];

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

  // Issue #532: a stale refusal is cleared when a new operation starts.
  function hideError() {
    error.textContent = "";
    error.hidden = true;
  }

  // Issue #532 (NVDA finding B): after a save the lists are rebuilt, so focus moves to the result.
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

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) { node.className = className; }
    if (text !== undefined) { node.textContent = text; }
    return node;
  }

  function hiddenText(text) {
    return element("span", "visually-hidden", text);
  }

  // Adds a visually hidden part to a control's name, separated by a no-break space (U+00A0) inside
  // the span. Chrome builds the name from laid-out text and drops an ordinary space on either side
  // of the absolutely positioned span: NVDA read "Move upMedium" both with the space inside the span
  // and with it as a separate text node. A no-break space is never collapsed; NVDA read "Move up
  // Medium" (owner NVDA checks on the test host, issue #553).
  function appendHiddenName(parent, text) {
    parent.appendChild(hiddenText("\u00a0" + text));
  }

  function uniqueId(name) {
    return "configuration-" + name + "-" + Math.random().toString(36).slice(2);
  }

  // A field whose label is read by assistive technology; `visible` keeps the label on screen.
  function textField(labelText, name, value, options = {}) {
    const wrapper = element("p", options.className || "");
    const label = element("label", options.visible ? "" : "visually-hidden", labelText);
    const id = uniqueId(name);
    label.htmlFor = id;
    wrapper.appendChild(label);
    if (options.visible) { wrapper.appendChild(document.createElement("br")); }
    const input = document.createElement(options.multiline ? "textarea" : "input");
    input.id = id;
    input.name = name;
    input.value = value === undefined || value === null ? "" : String(value);
    input.required = true;
    if (options.maxlength) { input.maxLength = options.maxlength; }
    wrapper.appendChild(input);
    return wrapper;
  }

  // A checkbox shown as a toggle pill, as on the role administration page.
  function syncPill(input) {
    const label = input.parentNode;
    if (label && label.classList) { label.classList.toggle("is-assigned", Boolean(input.checked)); }
  }

  function pill(labelText, name, checked) {
    const label = element("label", "role-option" + (checked ? " is-assigned" : ""));
    const input = document.createElement("input");
    input.type = "checkbox";
    input.name = name;
    input.checked = Boolean(checked);
    input.addEventListener("change", () => syncPill(input));
    label.appendChild(input);
    label.appendChild(element("span", "", labelText));
    return label;
  }

  function pills(name, entries) {
    const fieldset = element("fieldset", "role-options config-pills");
    fieldset.appendChild(element("legend", "visually-hidden", "Settings for " + name));
    entries.forEach(([text, field, checked]) => fieldset.appendChild(pill(text, field, checked)));
    return fieldset;
  }

  function actionButton(text, hidden, type = "button") {
    const result = element("button", "button", "");
    result.type = type;
    result.appendChild(document.createTextNode(text));
    if (hidden) { appendHiddenName(result, hidden); }
    return result;
  }

  function fieldValues(form) {
    const values = {};
    EDITABLE.forEach((field) => {
      const control = form.querySelector('[name="' + field + '"]');
      if (control) { values[field] = control.type === "checkbox" ? Boolean(control.checked) : control.value; }
    });
    return values;
  }

  // What the admin changed in a row and has not saved: the fields whose value differs from the
  // value the row was built with, or null.
  function unsavedChanges(form) {
    const now = fieldValues(form);
    const changed = {};
    Object.keys(now).forEach((field) => {
      if (now[field] !== form.loadedValues[field]) { changed[field] = now[field]; }
    });
    return Object.keys(changed).length ? changed : null;
  }

  function rememberRow(key, form) {
    form.loadedValues = fieldValues(form);
    rowForms.set(key, form);
  }

  function rowForm(kind, endpoint, submitText, name) {
    const result = element("form", "admin-form configuration-row-form config-row-form");
    result.dataset.kind = kind;
    result.dataset.endpoint = endpoint;
    result.dataset.operationId = newOperationId();
    result.dataset.submitLabel = submitText;
    result.dataset.submitName = name;
    result.noValidate = false;
    result.addEventListener("submit", submit);
    return result;
  }

  function actions(form, name, extra = []) {
    const wrapper = element("p", "config-actions");
    extra.forEach((node) => wrapper.appendChild(node));
    wrapper.appendChild(actionButton(form.dataset.submitLabel, name, "submit"));
    form.appendChild(wrapper);
    return wrapper;
  }

  function settingsText(item, severity) {
    const parts = [item.active ? "Active" : "Retired"];
    if (!severity && item.supply_related) { parts.push("Supply-related"); }
    if (!severity && item.vehicle_related) { parts.push("Vehicle-related"); }
    return parts.join(", ");
  }

  // Each row's own revisions: what changed, who changed it, with which roles, when and under which
  // operation (DEF-8, DEF-9).
  function historyDisclosure(name, revisions, severity) {
    const details = element("details", "config-history");
    const summary = element("summary", "", "History");
    appendHiddenName(summary, "of " + name);
    details.appendChild(summary);
    const scroll = element("div", "table-scroll");
    scroll.setAttribute("role", "region");
    scroll.setAttribute("tabindex", "0");
    scroll.setAttribute("aria-label", "History of " + name);
    const table = element("table", "config-history-table");
    table.appendChild(element("caption", "visually-hidden", "Revisions of " + name + ", newest first"));
    const head = element("thead");
    const headRow = element("tr");
    const columns = ["Revision", severity ? "Label and criteria" : "Name", "Settings"];
    if (severity) { columns.push("Rank"); }
    columns.push("Effective", "Changed by", "Roles", "Operation");
    columns.forEach((text) => {
      const th = element("th", "", text);
      th.setAttribute("scope", "col");
      headRow.appendChild(th);
    });
    head.appendChild(headRow);
    table.appendChild(head);
    const body = element("tbody");
    revisions.slice().reverse().forEach((item) => {
      const tr = element("tr");
      const values = [
        item.revision,
        severity ? item.label + ": " + item.description : item.label,
        settingsText(item, severity),
      ];
      if (severity) { values.push(item.rank); }
      values.push(
        item.effective_at_display || item.effective_at,
        item.actor_display_name || item.actor_user_id || "Provisioning or migration",
        (item.actor_roles_at_time || []).join(", "),
        item.operation_id,
      );
      values.forEach((value) => {
        tr.appendChild(element("td", "", value === null || value === undefined || value === "" ? "—" : String(value)));
      });
      body.appendChild(tr);
    });
    table.appendChild(body);
    scroll.appendChild(table);
    details.appendChild(scroll);
    return details;
  }

  function categoryRow(item, revisions) {
    const li = element("li", "config-row" + (item.active ? "" : " is-retired"));
    const form = rowForm("category-edit", config.categories_url, "Save", item.label);
    form.dataset.categoryId = item.category_id;
    form.dataset.active = String(Boolean(item.active));
    const nameField = textField("Category name", "label", item.label, {maxlength: 200, className: "config-name"});
    if (!item.active) { nameField.appendChild(element("span", "config-state", " Retired")); }
    form.appendChild(nameField);
    form.appendChild(pills(item.label, [
      ["Active", "active", item.active],
      ["Supply-related", "supply_related", item.supply_related],
      ["Vehicle-related", "vehicle_related", item.vehicle_related],
    ]));
    actions(form, item.label);
    li.appendChild(form);
    li.appendChild(historyDisclosure(item.label, revisions, false));
    rememberRow("category:" + item.category_id, form);
    return li;
  }

  function severityRow(item, revisions) {
    const li = element("li", "config-row" + (item.active ? "" : " is-retired"));
    li.dataset.code = item.code;
    const name = item.code + " (" + item.label + ")";
    const form = rowForm("severity-edit", config.severities_url, "Save", name);
    form.dataset.code = item.code;
    form.dataset.rank = item.rank;
    form.dataset.active = String(Boolean(item.active));
    const code = element("p", "config-code");
    if (item.active) {
      const handle = element("span", "config-handle", "⠿");
      handle.setAttribute("aria-hidden", "true");
      handle.title = "Drag to reorder";
      handle.addEventListener("pointerdown", () => { li.draggable = true; });
      // A press on the handle that never becomes a drag must not leave the row draggable, or text
      // in its fields cannot be selected (issue #553). A started drag ends in dragend instead.
      const settle = () => { if (!li.classList.contains("is-dragging")) { li.draggable = false; } };
      handle.addEventListener("pointerup", settle);
      // A cancelled press (a touch scroll, or the browser taking over for a drag) settles once the
      // current task ends: a drag that is starting has set is-dragging by then and keeps the row.
      handle.addEventListener("pointercancel", () => { setTimeout(settle, 0); });
      li.addEventListener("pointerdown", (event) => { if (!handle.contains(event.target)) { settle(); } });
      code.appendChild(handle);
    }
    code.appendChild(element("strong", "", item.code));
    if (!item.active) { code.appendChild(element("span", "config-state", " Retired")); }
    form.appendChild(code);
    form.appendChild(textField("Label for " + item.code, "label", item.label, {maxlength: 40, className: "config-name"}));
    form.appendChild(textField("Criteria for " + item.code, "description", item.description,
      {maxlength: 300, multiline: true, className: "config-criteria"}));
    form.appendChild(pills(name, [["Active", "active", item.active]]));
    if (!item.active) { form.appendChild(restoreRankField(item)); }
    const extra = [];
    if (item.active) {
      const up = actionButton("Move up", item.label);
      const down = actionButton("Move down", item.label);
      up.dataset.move = "-1";
      down.dataset.move = "1";
      up.addEventListener("click", () => move(item.code, -1, up));
      down.addEventListener("click", () => move(item.code, 1, down));
      extra.push(up, down);
      li.moveButtons = {up, down};
      dragTarget(li, item.code);
    }
    actions(form, name, extra);
    li.appendChild(form);
    li.appendChild(historyDisclosure(name, revisions, true));
    rememberRow("severity:" + item.code, form);
    return li;
  }

  // A retired level keeps its old rank, which an active level may now use. Its row offers the rank
  // to restore it at, so an admin can pick a free one; the server still refuses a rank in use
  // (issue #553).
  function restoreRankField(item) {
    const wrapper = textField("Rank if restored", "rank", item.rank, {visible: true, className: "config-rank"});
    const input = wrapper.querySelector("input");
    input.type = "number";
    input.min = "1";
    input.step = "1";
    input.inputMode = "numeric";
    // Retired rows are built after the active order is known (renderCurrent).
    const hint = element("span", "config-hint", restoreRankHint(Number(item.rank)));
    hint.id = uniqueId("rank-hint");
    input.setAttribute("aria-describedby", hint.id);
    wrapper.appendChild(element("br"));
    wrapper.appendChild(hint);
    return wrapper;
  }

  function restoreRankHint(rank) {
    const used = order.ranks.slice().sort((a, b) => a - b);
    const free = Math.max(0, ...used) + 1;
    if (!used.includes(rank)) { return "Rank " + rank + " is free."; }
    return "An active level uses rank " + rank + ". To restore this level, choose a free rank, such as "
      + free + ".";
  }

  // Pointer users may drag a level by its handle; the Move buttons are the equivalent that works by
  // keyboard and screen reader (WCAG 2.5.7).
  function dragTarget(li, code) {
    li.addEventListener("dragstart", (event) => {
      if (event.dataTransfer) { event.dataTransfer.setData("text/plain", code); }
      li.classList.add("is-dragging");
    });
    li.addEventListener("dragend", () => {
      li.draggable = false;
      li.classList.remove("is-dragging");
    });
    li.addEventListener("dragover", (event) => { event.preventDefault(); });
    li.addEventListener("drop", (event) => {
      event.preventDefault();
      const from = event.dataTransfer ? event.dataTransfer.getData("text/plain") : "";
      if (!from || from === code || !order.rows[from]) { return; }
      placeAt(from, order.codes.indexOf(code));
    });
  }

  function orderChanged() {
    return order.codes.join("\n") !== order.saved.join("\n");
  }

  // While a Save order is unconfirmed its Retry must send exactly what is on screen, so the order
  // is frozen until that save is confirmed or refused (Codex, #552 comment 7685385125).
  function orderFrozen() {
    return Boolean(saveOrder.dataset.pendingBody);
  }

  function layoutOrder() {
    const frozen = orderFrozen();
    order.codes.forEach((code, index) => {
      const li = order.rows[code];
      severityList.appendChild(li);
      li.moveButtons.up.disabled = frozen || index === 0;
      li.moveButtons.down.disabled = frozen || index === order.codes.length - 1;
    });
    orderState.hidden = !orderChanged();
  }

  function placeAt(code, index) {
    if (orderFrozen()) {
      setStatus("The severity order can't change until the unconfirmed save is retried.");
      return false;
    }
    const from = order.codes.indexOf(code);
    if (from < 0 || index < 0 || index >= order.codes.length || from === index) { return false; }
    order.codes.splice(from, 1);
    order.codes.splice(index, 0, code);
    layoutOrder();
    hideError();
    setStatus(order.labels[code] + " moved to position " + (index + 1) + " of " + order.codes.length + "."
      + (orderChanged() ? " Select Save order to keep it." : " This is the saved order."));
    return true;
  }

  function move(code, delta, buttonUsed) {
    if (!placeAt(code, order.codes.indexOf(code) + delta)) { return; }
    // Keep focus on the level that moved; at the top or bottom the pressed button is disabled, so
    // focus moves to the other one.
    const buttons = order.rows[code].moveButtons;
    const target = buttonUsed.disabled ? (delta < 0 ? buttons.down : buttons.up) : buttonUsed;
    target.focus();
  }

  function renderCurrent(data) {
    rowForms = new Map();
    clear(categoryList);
    data.categories.forEach((item) => {
      const revisions = (data.category_history || []).filter((row) => row.category_id === item.category_id);
      categoryList.appendChild(categoryRow(item, revisions));
    });

    clear(severityList);
    clear(retiredList);
    order.codes = [];
    order.rows = {};
    order.labels = {};
    const historyFor = (code) => (data.severity_history || []).filter((row) => row.code === code);
    const active = data.severities.filter((item) => item.active).sort((a, b) => a.rank - b.rank);
    active.forEach((item) => {
      const li = severityRow(item, historyFor(item.code));
      order.codes.push(item.code);
      order.rows[item.code] = li;
      order.labels[item.code] = item.label;
    });
    order.saved = order.codes.slice();
    order.ranks = active.map((item) => item.rank);
    layoutOrder();
    const retired = data.severities.filter((item) => !item.active);
    retired.forEach((item) => retiredList.appendChild(severityRow(item, historyFor(item.code))));
    retiredSection.hidden = retired.length === 0;
    if (newRank && !newRank.value) {
      newRank.value = String(Math.max(0, ...data.severities.map((item) => Number(item.rank) || 0)) + 1);
    }
  }

  // After a save, `done` names what was saved; it replaces "Configuration loaded." so the result is
  // what the status region announces.
  // Unsaved edits in rows other than `saved` are re-applied to the rebuilt rows, which say so.
  function collectDrafts(saved) {
    const drafts = new Map();
    rowForms.forEach((form, key) => {
      if (form === saved) { return; }
      const changed = unsavedChanges(form);
      if (changed) { drafts.set(key, changed); }
    });
    return drafts;
  }

  function restoreDrafts(drafts) {
    let kept = 0;
    drafts.forEach((changed, key) => {
      const form = rowForms.get(key);
      if (!form) { return; }
      Object.keys(changed).forEach((field) => {
        const control = form.querySelector('[name="' + field + '"]');
        if (!control) { return; }
        if (control.type === "checkbox") {
          control.checked = changed[field];
          syncPill(control);
        } else {
          control.value = changed[field];
        }
      });
      kept += 1;
    });
    return kept;
  }

  async function load(done, saved) {
    hideError();
    if (!done) { setStatus("Loading configuration…"); }
    try {
      const response = await fetch(config.history_url, {
        credentials: "same-origin",
        cache: "no-store",
      });
      const body = await response.json();
      if (!response.ok) { throw new Error(body.code || "CONFIGURATION_UNAVAILABLE"); }
      const discarded = Boolean(done) && orderChanged();
      const drafts = collectDrafts(saved);
      renderCurrent(body);
      const kept = restoreDrafts(drafts);
      document.getElementById("configuration-history-truncated").hidden = !body.history_truncated;
      setStatus(done
        ? done + (discarded ? " The unsaved severity order was discarded." : "")
          + (kept === 1 ? " Unsaved changes in 1 other row were kept; save that row to apply them." : "")
          + (kept > 1 ? " Unsaved changes in " + kept + " other rows were kept; save those rows to apply them." : "")
        : "Configuration loaded.");
    } catch (failure) {
      showError("Configuration could not be loaded. Reload this page or contact an administrator. (" + failure.message + ")");
      setStatus(done ? done + " The page could not refresh; reload it to see the change." : "Configuration unavailable.");
    }
  }

  function payloadFor(editor) {
    if (editor.dataset.kind === "severity-reorder") {
      const ranks = {};
      order.codes.forEach((code, index) => { ranks[code] = order.ranks[index]; });
      return {url: config.reorder_url, body: {operation_id: editor.dataset.operationId, ranks}};
    }
    const fields = new FormData(editor);
    const values = Object.fromEntries(fields.entries());
    const active = editor.querySelector('[name="active"]');
    values.active = active ? active.checked : false;
    values.operation_id = editor.dataset.operationId;
    switch (editor.dataset.kind) {
      case "category-create":
      case "category-edit":
        if (editor.dataset.kind === "category-edit") { values.category_id = editor.dataset.categoryId; }
        values.supply_related = editor.querySelector('[name="supply_related"]').checked;
        values.vehicle_related = editor.querySelector('[name="vehicle_related"]').checked;
        return {url: config.categories_url, body: values};
      case "severity-create":
      case "severity-edit":
        values.rank = Number(values.rank || editor.dataset.rank);
        if (editor.dataset.kind === "severity-edit") { values.code = editor.dataset.code; }
        return {url: config.severities_url, body: values};
      default:
        throw new Error("UNKNOWN_FORM");
    }
  }

  function submitButtonOf(editor) {
    return editor.tagName === "BUTTON" ? editor : editor.querySelector('button[type="submit"]');
  }

  function setButtonText(editor, text) {
    const target = submitButtonOf(editor);
    if (!target) { return; }
    if (target.firstChild && target.firstChild.nodeType === 3) {
      target.firstChild.textContent = text;
    } else {
      target.textContent = text;
    }
  }

  // Saves whose outcome is not confirmed. While one is waiting, every other save is refused: a
  // confirmed save rebuilds the lists, which would replace the waiting row and its retry
  // (Codex, #552 comment 7685456777).
  const unconfirmed = new Set();
  // Saves are also serialized: while one is in flight no other may start, so two saves can never
  // both become unconfirmed and block each other's retry (Codex, #552 comment 7685538691).
  let inFlight = null;

  async function submit(event) {
    event.preventDefault();
    const editor = event.currentTarget;
    // Issue #532 (finding C): a second activation while a save is in flight sends nothing.
    if (editor.dataset.busy === "1") { return; }
    if (inFlight && inFlight !== editor) {
      setStatus("Another save is in progress. Wait for it to finish, then save again.");
      return;
    }
    if (Array.from(unconfirmed).some((other) => other !== editor)) {
      showError("Another save is not confirmed yet. Select its Retry same save first, or reload the page.");
      setStatus("Configuration was not saved.");
      return;
    }
    if (editor.dataset.kind === "severity-reorder" && !editor.dataset.pendingBody && !orderChanged()) {
      hideError();
      setStatus("The severity order has not changed.");
      return;
    }
    editor.dataset.busy = "1";
    inFlight = editor;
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
          showError("That rank is already used by an active severity. Choose a rank no active level uses, then save again.");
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
      if (editor.dataset.kind === "severity-reorder") { order.saved = order.codes.slice(); }
      // Issue #532 (finding C): an add form is cleared once the server confirms.
      if (editor.dataset.kind === "category-create" || editor.dataset.kind === "severity-create") {
        editor.reset();
        editor.querySelectorAll('input[type="checkbox"]').forEach(syncPill);
      }
      await load(done, editor);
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
      inFlight = null;
    }
  }

  function markUnconfirmed(editor, request) {
    editor.dataset.pendingBody = JSON.stringify(request.body);
    unconfirmed.add(editor);
    editor.querySelectorAll("input, select, textarea").forEach((control) => { control.disabled = true; });
    setButtonText(editor, "Retry same save");
    if (editor === saveOrder) { layoutOrder(); }
  }

  function clearPending(editor) {
    delete editor.dataset.pendingBody;
    unconfirmed.delete(editor);
    editor.querySelectorAll("input, select, textarea").forEach((control) => { control.disabled = false; });
    setButtonText(editor, editor.dataset.submitLabel || "Save");
    if (editor === saveOrder) { layoutOrder(); }
  }

  forms.forEach((editor) => {
    editor.dataset.endpoint = editor.dataset.kind === "category-create" ? config.categories_url : config.severities_url;
    editor.dataset.operationId = newOperationId();
    const submitButton = editor.querySelector('button[type="submit"]');
    if (submitButton) { editor.dataset.submitLabel = submitButton.textContent; }
    editor.querySelectorAll('input[type="checkbox"]').forEach((input) => {
      input.addEventListener("change", () => syncPill(input));
    });
    editor.addEventListener("submit", submit);
  });
  saveOrder.dataset.kind = "severity-reorder";
  saveOrder.dataset.endpoint = config.reorder_url;
  saveOrder.dataset.operationId = newOperationId();
  saveOrder.dataset.submitLabel = saveOrder.textContent;
  saveOrder.addEventListener("click", submit);
  load();
})();
