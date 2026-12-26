/* Offline checks for the administrator configuration page (issues #11, #532, #538). */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const shared = fs.readFileSync(path.resolve(__dirname, "../../shell/templates/shell/reorder.js"), "utf8");
const source = shared + "\n" + fs.readFileSync(path.resolve(__dirname, "../templates/deficiencies/configuration.js"), "utf8");

const focused = {node: null};

class ClassList {
  constructor(owner) { this.owner = owner; }
  items() { return (this.owner.className || "").split(/\s+/).filter(Boolean); }
  contains(name) { return this.items().includes(name); }
  add(name) { if (!this.contains(name)) { this.owner.className = [...this.items(), name].join(" "); } }
  remove(name) { this.owner.className = this.items().filter((item) => item !== name).join(" "); }
  toggle(name, force) {
    const on = force === undefined ? !this.contains(name) : Boolean(force);
    if (on) { this.add(name); } else { this.remove(name); }
    return on;
  }
}

class Element {
  constructor(tagName = "div", id = "") {
    this.tagName = tagName.toUpperCase();
    this.nodeType = tagName === "#text" ? 3 : 1;
    this.id = id;
    this.className = "";
    this.classList = new ClassList(this);
    this.dataset = {};
    this.children = [];
    this.listeners = {};
    this.attributes = {};
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this.checked = false;
    this.name = "";
    this.type = "";
    this.ownText = "";
    this.parentNode = null;
  }
  get textContent() { return this.ownText + this.children.map((child) => child.textContent).join(""); }
  set textContent(value) { this.children.forEach((child) => { child.parentNode = null; }); this.children = []; this.ownText = String(value); }
  appendChild(child) {
    if (child.parentNode) { child.parentNode.removeChild(child); }
    this.children.push(child); child.parentNode = this; return child;
  }
  insertBefore(child, before) {
    if (child.parentNode) { child.parentNode.removeChild(child); }
    const index = this.children.indexOf(before);
    if (index < 0) { return this.appendChild(child); }
    this.children.splice(index, 0, child); child.parentNode = this; return child;
  }
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); child.parentNode = null; return child; }
  get firstChild() { return this.children[0] || null; }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  async dispatch(name, event = {}) {
    const full = {preventDefault() {}, currentTarget: this, target: this, ...event};
    for (const fn of this.listeners[name] || []) { await fn(full); }
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  focus() { focused.node = this; }
  reset() {
    this.resetCount = (this.resetCount || 0) + 1;
    this.descendants().forEach((node) => {
      if (node.type === "checkbox") { node.checked = Boolean(node.defaultChecked); } else if (node.name) { node.value = ""; }
    });
  }
  descendants() { return this.children.flatMap((child) => [child, ...child.descendants()]); }
  contains(node) { return node === this || this.descendants().includes(node); }
  matches(selector) {
    return selector.split(",").map((part) => part.trim()).some((part) => {
      const name = part.match(/^\[name="?([a-z_]+)"?\]$/);
      if (name) { return this.name === name[1]; }
      const typed = part.match(/^([a-z]+)\[type="?([a-z]+)"?\]$/);
      if (typed) { return this.tagName === typed[1].toUpperCase() && this.type === typed[2]; }
      return this.tagName === part.toUpperCase();
    });
  }
  querySelector(selector) { return this.descendants().find((node) => node.matches(selector)) || null; }
  querySelectorAll(selector) { return this.descendants().filter((node) => node.matches(selector)); }
}

// Names as a screen reader speaks them: a no-break space reads as a space.
function text(node) { return node.textContent.replace(/\u00a0/g, " "); }
function byKind(root, kind) { return [root, ...root.descendants()].find((node) => node.dataset.kind === kind); }
function buttonNamed(root, label) { return root.descendants().find((node) => node.tagName === "BUTTON" && text(node).startsWith(label)); }

function run(history) {
  const config = {
    history_url: "/api/v1/deficiency-configuration",
    categories_url: "/api/v1/deficiency-configuration/categories",
    severities_url: "/api/v1/deficiency-configuration/severities",
    reorder_url: "/api/v1/deficiency-configuration/severities/reorder",
  };
  const ids = ["configuration-status", "configuration-error", "configuration-history-truncated",
    "configuration-categories", "configuration-severities", "configuration-retired-severities",
    "configuration-retired-severities-section", "configuration-order-state"];
  const nodes = Object.fromEntries(ids.map((id) => [id, new Element("div", id)]));
  nodes["deficiency-configuration-config"] = {textContent: JSON.stringify(config)};
  const saveOrder = new Element("button", "configuration-save-order");
  saveOrder.type = "button";
  saveOrder.textContent = "Save order";
  nodes["configuration-save-order"] = saveOrder;
  const newRank = new Element("input", "new-severity-rank");
  newRank.name = "rank";
  nodes["new-severity-rank"] = newRank;
  function addForm(id, kind, fields, submitText) {
    const form = new Element("form", id);
    form.dataset.kind = kind;
    fields.forEach(([name, type, checked]) => {
      const input = name === "rank" ? newRank : new Element("input");
      input.name = name;
      input.type = type || "text";
      input.checked = Boolean(checked);
      input.defaultChecked = Boolean(checked);
      const label = new Element("label");
      label.className = "role-option" + (checked ? " is-assigned" : "");
      label.appendChild(input);
      form.appendChild(label);
    });
    const button = new Element("button");
    button.type = "submit";
    button.textContent = submitText;
    form.appendChild(button);
    nodes[id] = form;
    return form;
  }
  addForm("configuration-category-create", "category-create",
    [["label"], ["active", "checkbox", true], ["supply_related", "checkbox"], ["vehicle_related", "checkbox"]], "Add category");
  addForm("configuration-severity-create", "severity-create",
    [["code"], ["label"], ["description"], ["rank"], ["active", "checkbox", true]], "Add severity");
  const csrf = new Element("input"); csrf.value = "synthetic-csrf";
  const document = {
    getElementById(id) { return nodes[id]; },
    querySelector(selector) { return selector.includes("csrfmiddlewaretoken") ? csrf : null; },
    createElement(tag) { return new Element(tag); },
    createTextNode(value) { const node = new Element("#text"); node.ownText = value; return node; },
  };
  const queue = [{ok: true, body: history}];
  const calls = [];
  let operationNumber = 0;
  const context = {
    document,
    setTimeout,
    window: {crypto: {randomUUID: () => `123e4567-e89b-42d3-a456-${String(++operationNumber).padStart(12, "0")}`}},
    JSON,
    FormData: class {
      constructor(form) { this.form = form; }
      entries() {
        return this.form.descendants().filter((node) => node.name && node.type !== "checkbox" && !node.disabled)
          .map((node) => [node.name, node.value]);
      }
    },
    fetch: async (url, options = {}) => {
      calls.push({url, options});
      const next = queue.shift();
      assert.ok(next, "unexpected request to " + url);
      return {ok: next.ok, status: next.status || (next.ok ? 200 : 400), json: async () => next.body};
    },
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  return {nodes, calls, queue, history};
}

const revision = (values) => ({effective_at: "2026-12-12T12:00:00+00:00", effective_at_display: "2026-12-12 07:00:00",
  actor_display_name: "Synthetic Admin", actor_roles_at_time: ["ADMINISTRATOR"], operation_id: "operation-" + values.revision, ...values});
const level = (code, label, rank, active = true, rev = 1) => ({code, label, description: label + " criteria", rank, active, revision: rev});
const history = {
  history_truncated: false,
  categories: [{category_id: "cat-1", label: "Equipment", supply_related: false, vehicle_related: true, active: true, revision: 2}],
  category_history: [
    revision({category_id: "cat-1", label: "Equipment", supply_related: false, vehicle_related: false, active: true, revision: 1}),
    revision({category_id: "cat-1", label: "Equipment", supply_related: false, vehicle_related: true, active: true, revision: 2}),
  ],
  severities: [level("LOW", "Low", 1), level("MEDIUM", "Medium", 2), level("OLD", "Old", 2, false, 3), level("HIGH", "High", 3)],
  severity_history: [revision(level("LOW", "Low", 1)), revision(level("MEDIUM", "Medium", 2)),
    revision(level("HIGH", "High", 3)), revision(level("OLD", "Old", 2, false, 3))],
};
const settle = () => new Promise((resolve) => setImmediate(resolve));

(async () => {
  const page = run(history);
  const {nodes, calls, queue} = page;
  await settle();
  assert.equal(calls[0].url, "/api/v1/deficiency-configuration");
  assert.equal(nodes["configuration-status"].textContent, "Configuration loaded.");
  assert.equal(nodes["configuration-history-truncated"].hidden, true);

  // Categories: one row; the name is the edit field, no "(revision N)", flags are pills, and the
  // row's own History lists its revisions newest first with who, roles and operation.
  const categories = nodes["configuration-categories"];
  assert.equal(categories.children.length, 1);
  assert.doesNotMatch(text(categories.children[0].children[0]), /revision/i);
  const categoryForm = byKind(categories, "category-edit");
  assert.equal(categoryForm.querySelector('[name="label"]').value, "Equipment");
  const vehiclePill = categoryForm.querySelector('[name="vehicle_related"]');
  assert.equal(vehiclePill.checked, true);
  assert.ok(vehiclePill.parentNode.classList.contains("role-option"));
  assert.ok(vehiclePill.parentNode.classList.contains("is-assigned"));
  const supplyPill = categoryForm.querySelector('[name="supply_related"]');
  assert.equal(supplyPill.parentNode.classList.contains("is-assigned"), false);
  supplyPill.checked = true;
  await supplyPill.dispatch("change");
  assert.ok(supplyPill.parentNode.classList.contains("is-assigned"));
  supplyPill.checked = false;
  await supplyPill.dispatch("change");
  const categoryHistory = categories.children[0].children[1];
  assert.equal(categoryHistory.tagName, "DETAILS");
  assert.match(text(categoryHistory), /^History of Equipment/);
  const historyRows = categoryHistory.querySelector("tbody").children;
  assert.equal(historyRows.length, 2);
  assert.deepEqual(historyRows.map((row) => row.children[0].textContent), ["2", "1"]);
  assert.match(text(historyRows[0]), /Active, Vehicle-related.*Synthetic Admin.*ADMINISTRATOR.*operation-2/);
  assert.equal(text(buttonNamed(categoryForm, "Save")), "Save Equipment");

  // Severity levels: active levels least to most severe, retired levels apart, Move buttons at the
  // ends disabled, and the add form offers the next free rank.
  const severities = nodes["configuration-severities"];
  const order = () => severities.children.map((li) => li.dataset.code);
  assert.deepEqual(order(), ["LOW", "MEDIUM", "HIGH"]);
  assert.deepEqual(nodes["configuration-retired-severities"].children.map((li) => li.dataset.code), ["OLD"]);
  assert.equal(nodes["configuration-retired-severities-section"].hidden, false);
  assert.equal(buttonNamed(nodes["configuration-retired-severities"], "Move up"), undefined);
  const moves = (code) => severities.children.find((li) => li.dataset.code === code).moveButtons;
  assert.equal(moves("LOW").up.disabled, true);
  assert.equal(moves("HIGH").down.disabled, true);
  assert.equal(text(moves("MEDIUM").up), "Move up Medium");
  assert.equal(nodes["new-severity-rank"].value, "4");
  assert.equal(nodes["configuration-order-state"].hidden, true);

  // Issue #553: a visually hidden name part starts with a no-break space inside its span. NVDA read
  // "Move upMedium" with an ordinary space inside the span and with one as a separate text node.
  {
    const named = [...severities.descendants(), ...categoryForm.descendants(), ...nodes["configuration-categories"].descendants()]
      .filter((node) => node.tagName === "BUTTON" || node.tagName === "SUMMARY");
    const hiddenParts = named.flatMap((node) => node.children.filter((child) => child.className === "visually-hidden")
      .map((child) => [node, child]));
    assert.ok(hiddenParts.length >= 6, "expected hidden name parts on Save, Move and History");
    hiddenParts.forEach(([node, span]) => {
      assert.match(span.textContent, /^\u00a0\S/, "hidden part must start with one no-break space: " + node.textContent);
      assert.ok(!node.children.some((child) => child.tagName === "#TEXT" && /^\s*$/.test(child.textContent)),
        "no whitespace-only text node: " + node.textContent);
    });
  }

  // Issue #553: a press on the drag handle that never becomes a drag leaves the row not draggable.
  {
    const row = severities.children.find((li) => li.dataset.code === "MEDIUM");
    const handle = row.descendants().find((node) => node.className === "config-handle");
    await handle.dispatch("pointerdown");
    assert.equal(row.draggable, true);
    await handle.dispatch("pointerup");
    assert.equal(row.draggable, false);
    // Released elsewhere: the next press inside the row (not on the handle) resets it.
    await handle.dispatch("pointerdown");
    const label = row.querySelector('[name="label"]');
    await row.dispatch("pointerdown", {target: label});
    assert.equal(row.draggable, false);
    // A press on the handle itself does not undo itself, and a started drag is left to dragend.
    await handle.dispatch("pointerdown");
    await row.dispatch("pointerdown", {target: handle});
    assert.equal(row.draggable, true);
    await row.dispatch("dragstart");
    await handle.dispatch("pointerup");
    assert.equal(row.draggable, true);
    await row.dispatch("dragend");
    assert.equal(row.draggable, false);
    // A cancelled press with no drag (a touch scroll) ends drag mode once the task ends...
    await handle.dispatch("pointerdown");
    await handle.dispatch("pointercancel");
    assert.equal(row.draggable, true);
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(row.draggable, false);
    // ...but a cancel that starts a drag (dragstart in the same task) keeps the row draggable.
    await handle.dispatch("pointerdown");
    await handle.dispatch("pointercancel");
    await row.dispatch("dragstart");
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(row.draggable, true);
    await row.dispatch("dragend");
    assert.equal(row.draggable, false);
  }


  // Save order with nothing moved sends nothing.
  await nodes["configuration-save-order"].dispatch("click");
  assert.equal(calls.length, 1);
  assert.equal(nodes["configuration-status"].textContent, "The severity order has not changed.");

  // Move up announces the new position; at the top the pressed button is disabled, so focus moves
  // to Move down on the same level.
  await moves("MEDIUM").up.dispatch("click");
  assert.deepEqual(order(), ["MEDIUM", "LOW", "HIGH"]);
  assert.equal(nodes["configuration-status"].textContent, "Medium moved to position 1 of 3. Select Save order to keep it.");
  assert.equal(focused.node, moves("MEDIUM").down);
  assert.equal(nodes["configuration-order-state"].hidden, false);
  // Dragging HIGH onto MEDIUM places it there; moving it back down keeps focus on the button used.
  await severities.children[0].dispatch("drop", {dataTransfer: {getData: () => "HIGH"}});
  assert.deepEqual(order(), ["HIGH", "MEDIUM", "LOW"]);
  await moves("HIGH").down.dispatch("click");
  assert.deepEqual(order(), ["MEDIUM", "HIGH", "LOW"]);
  assert.equal(focused.node, moves("HIGH").down);
  await moves("HIGH").down.dispatch("click");
  assert.deepEqual(order(), ["MEDIUM", "LOW", "HIGH"]);
  assert.equal(focused.node, moves("HIGH").up);

  // An unconfirmed reorder keeps its payload for Retry same save; the confirmed retry hands the
  // existing active ranks out in the new order, in one request.
  queue.push({ok: false, status: 503, body: {code: "RETRY_LATER"}});
  await nodes["configuration-save-order"].dispatch("click");
  const reorderBody = calls[1].options.body;
  assert.equal(calls[1].url, "/api/v1/deficiency-configuration/severities/reorder");
  assert.deepEqual(JSON.parse(reorderBody).ranks, {MEDIUM: 1, LOW: 2, HIGH: 3});
  assert.equal(nodes["configuration-status"].textContent, "Save not confirmed.");
  assert.equal(nodes["configuration-save-order"].textContent, "Retry same save");
  // While that save is unconfirmed the order is frozen, so Retry cannot report a different order
  // as saved (Codex, #552 comment 7685385125): every Move button is disabled and a drop is refused.
  assert.ok(severities.children.every((li) => li.moveButtons.up.disabled && li.moveButtons.down.disabled));
  await severities.children[0].dispatch("drop", {dataTransfer: {getData: () => "HIGH"}});
  assert.deepEqual(order(), ["MEDIUM", "LOW", "HIGH"]);
  assert.equal(nodes["configuration-status"].textContent,
    "The severity order can't change until the unconfirmed save is retried.");
  const reordered = JSON.parse(JSON.stringify(history));
  reordered.severities = [level("MEDIUM", "Medium", 1, true, 2), level("LOW", "Low", 2, true, 2),
    level("OLD", "Old", 2, false, 3), level("HIGH", "High", 3)];
  reordered.history_truncated = true;
  queue.push({ok: true, body: {status: "COMMITTED"}}, {ok: true, body: reordered});
  focused.node = null;
  await nodes["configuration-save-order"].dispatch("click");
  await settle();
  assert.equal(calls[2].options.body, reorderBody);
  assert.equal(nodes["configuration-status"].textContent, "Saved the severity order.");
  assert.equal(nodes["configuration-save-order"].textContent, "Save order");
  assert.equal(focused.node, nodes["configuration-status"]);
  assert.equal(nodes["configuration-error"].hidden, true);
  assert.equal(nodes["configuration-history-truncated"].hidden, false);
  assert.deepEqual(order(), ["MEDIUM", "LOW", "HIGH"]);
  assert.equal(nodes["configuration-order-state"].hidden, true);
  assert.equal(moves("LOW").up.disabled, false); // unfrozen once confirmed

  // Adding a category sends the pills' values and clears the form back to its defaults.
  const create = nodes["configuration-category-create"];
  create.querySelector('[name="label"]').value = "Synthetic category";
  create.querySelector('[name="vehicle_related"]').checked = true;
  queue.push({ok: true, status: 201, body: {status: "COMMITTED"}}, {ok: true, body: reordered});
  await create.dispatch("submit");
  await settle();
  const added = JSON.parse(calls[4].options.body);
  assert.equal(calls[4].url, "/api/v1/deficiency-configuration/categories");
  assert.deepEqual([added.label, added.supply_related, added.vehicle_related, added.active],
    ["Synthetic category", false, true, true]);
  assert.equal(calls[4].options.headers["X-CSRFToken"], "synthetic-csrf");
  assert.equal(nodes["configuration-status"].textContent, "Added category Synthetic category.");
  assert.equal(create.resetCount, 1);
  assert.equal(create.querySelector('[name="vehicle_related"]').parentNode.classList.contains("is-assigned"), false);

  // Retiring a category from its row: one request despite a double activation, announced as
  // Retired; an unsaved severity order is reported as discarded when the lists are rebuilt.
  await moves("HIGH").up.dispatch("click");
  const row = byKind(nodes["configuration-categories"], "category-edit");
  row.querySelector('[name="active"]').checked = false;
  const retired = JSON.parse(JSON.stringify(reordered));
  retired.categories[0].active = false;
  queue.push({ok: true, status: 201, body: {status: "COMMITTED"}}, {ok: true, body: retired});
  const first = row.dispatch("submit");
  await row.dispatch("submit");
  await first;
  await settle();
  const rowPosts = calls.slice(6).filter((call) => call.options.method === "POST");
  assert.equal(rowPosts.length, 1);
  assert.deepEqual([JSON.parse(rowPosts[0].options.body).category_id, JSON.parse(rowPosts[0].options.body).active], ["cat-1", false]);
  assert.equal(nodes["configuration-status"].textContent,
    "Retired category Equipment. The unsaved severity order was discarded.");
  assert.match(text(nodes["configuration-categories"].children[0]), /Retired/);
  assert.deepEqual(order(), ["MEDIUM", "LOW", "HIGH"]);

  // A severity refusal is not announced as success.
  const severityForm = byKind(severities.children[0], "severity-edit");
  queue.push({ok: false, status: 409, body: {code: "CONFIGURATION_UNCHANGED"}});
  await severityForm.dispatch("submit");
  assert.equal(nodes["configuration-status"].textContent, "Configuration was not saved.");
  assert.match(nodes["configuration-error"].textContent, /CONFIGURATION_UNCHANGED/);
  assert.equal(queue.length, 0);
  // Saving one thing rebuilds every row; unsaved edits in the other rows are kept and announced,
  // and the saved row shows the server's values (Codex, #552 comment 7685410778).
  {
    const category = byKind(nodes["configuration-categories"], "category-edit");
    const supply = category.querySelector('[name="supply_related"]');
    supply.checked = true;
    await supply.dispatch("change");
    const low = byKind(severities.children.find((li) => li.dataset.code === "LOW"), "severity-edit");
    low.querySelector('[name="label"]').value = "Low (cosmetic)";
    const high = byKind(severities.children.find((li) => li.dataset.code === "HIGH"), "severity-edit");
    high.querySelector('[name="description"]').value = "Edited, then saved";
    queue.push({ok: true, status: 201, body: {status: "COMMITTED"}}, {ok: true, body: retired});
    await high.dispatch("submit");
    await settle();
    assert.equal(nodes["configuration-status"].textContent,
      "Saved severity HIGH (High). Unsaved changes in 2 other rows were kept; save those rows to apply them.");
    const rebuiltCategory = byKind(nodes["configuration-categories"], "category-edit");
    assert.notEqual(rebuiltCategory, category);
    assert.equal(rebuiltCategory.querySelector('[name="supply_related"]').checked, true);
    assert.ok(rebuiltCategory.querySelector('[name="supply_related"]').parentNode.classList.contains("is-assigned"));
    const rebuiltLow = byKind(severities.children.find((li) => li.dataset.code === "LOW"), "severity-edit");
    assert.equal(rebuiltLow.querySelector('[name="label"]').value, "Low (cosmetic)");
    const rebuiltHigh = byKind(severities.children.find((li) => li.dataset.code === "HIGH"), "severity-edit");
    assert.equal(rebuiltHigh.querySelector('[name="description"]').value, "High criteria"); // from the server
    // A row with nothing unsaved adds nothing to the announcement.
    queue.push({ok: true, status: 201, body: {status: "COMMITTED"}}, {ok: true, body: retired});
    await rebuiltCategory.dispatch("submit");
    await settle();
    assert.equal(nodes["configuration-status"].textContent,
      "Saved category Equipment. Unsaved changes in 1 other row were kept; save that row to apply them.");
  }
  // While one row's save is unconfirmed, other saves are refused without a request, so no rebuild
  // can replace that row and its retry; its Retry same save then sends the same body
  // (Codex, #552 comment 7685456777).
  {
    const waiting = byKind(nodes["configuration-categories"], "category-edit");
    queue.push({ok: false, status: 503, body: {code: "SERVICE_UNAVAILABLE"}});
    await waiting.dispatch("submit");
    const sent = calls[calls.length - 1].body;
    const before = calls.length;
    const other = byKind(severities.children.find((li) => li.dataset.code === "HIGH"), "severity-edit");
    await other.dispatch("submit");
    await nodes["configuration-save-order"].dispatch("click");
    assert.equal(calls.length, before);
    assert.equal(nodes["configuration-error"].textContent,
      "Another save is not confirmed yet. Select its Retry same save first, or reload the page.");
    assert.equal(byKind(nodes["configuration-categories"], "category-edit"), waiting);
    queue.push({ok: true, status: 201, body: {status: "COMMITTED"}}, {ok: true, body: retired});
    await waiting.dispatch("submit");
    await settle();
    assert.equal(calls[before].body, sent);
    // Once confirmed, other saves go through again.
    queue.push({ok: true, status: 201, body: {status: "COMMITTED"}}, {ok: true, body: retired});
    await byKind(severities.children.find((li) => li.dataset.code === "HIGH"), "severity-edit").dispatch("submit");
    await settle();
    assert.match(nodes["configuration-status"].textContent, /^Saved severity HIGH/);
  }
  // Saves are serialized: a second form submitted while the first is in flight sends nothing, so
  // two saves can never both end unconfirmed (Codex, #552 comment 7685538691).
  {
    const first = byKind(nodes["configuration-categories"], "category-edit");
    const second = byKind(severities.children.find((li) => li.dataset.code === "HIGH"), "severity-edit");
    const before = calls.length;
    queue.push({ok: false, status: 503, body: {code: "SERVICE_UNAVAILABLE"}});
    const pending = first.dispatch("submit");
    await second.dispatch("submit");
    assert.equal(nodes["configuration-status"].textContent, "Another save is in progress. Wait for it to finish, then save again.");
    await pending; await settle();
    assert.equal(calls.length, before + 1);
    // Only the first is unconfirmed, and its retry is allowed.
    queue.push({ok: true, status: 201, body: {status: "COMMITTED"}}, {ok: true, body: retired});
    await first.dispatch("submit"); await settle();
    assert.equal(calls.length, before + 3);
    assert.equal(calls[before + 1].body, calls[before].body);
  }
  // Issue #553: a retired level whose old rank an active level now uses can be restored at a free
  // rank. Only retired rows offer the rank; active rows keep their rank through Save order.
  {
    const fresh = run(history);
    const {nodes, calls, queue} = fresh;
    await settle();
    const severities = nodes["configuration-severities"];
    const order = () => severities.children.map((li) => li.dataset.code);
    const oldRow = nodes["configuration-retired-severities"].children[0];
    const rank = oldRow.querySelector('[name="rank"]');
    assert.ok(rank, "retired row offers a rank");
    assert.equal(rank.value, "2");
    assert.equal(rank.type, "number");
    const hint = oldRow.descendants().find((node) => node.id === rank.getAttribute("aria-describedby"));
    assert.equal(hint.textContent, "An active level uses rank 2. To restore this level, choose a free rank, such as 4.");
    assert.equal(severities.children.find((li) => li.dataset.code === "MEDIUM").querySelector('[name="rank"]'), null);
    const form = byKind(oldRow, "severity-edit");
    form.querySelector('[name="active"]').checked = true;
    const before = calls.length;
    queue.push({ok: false, status: 400, body: {code: "DUPLICATE_ACTIVE_RANK"}});
    await form.dispatch("submit"); await settle();
    assert.equal(JSON.parse(calls[before].options.body).rank, 2);
    assert.equal(nodes["configuration-error"].textContent,
      "That rank is already used by an active severity. Choose a rank no active level uses, then save again.");
    const restored = JSON.parse(JSON.stringify(history));
    restored.severities = restored.severities.map((item) => item.code === "OLD" ? {...item, active: true, rank: 4, revision: 4} : item);
    queue.push({ok: true, status: 201, body: {status: "COMMITTED"}}, {ok: true, body: restored});
    rank.value = "4";
    await form.dispatch("submit"); await settle();
    const sent = JSON.parse(calls[before + 1].options.body);
    assert.deepEqual([sent.code, sent.active, sent.rank], ["OLD", true, 4]);
    assert.deepEqual(order(), ["LOW", "MEDIUM", "HIGH", "OLD"]);
    assert.equal(nodes["configuration-retired-severities-section"].hidden, true);
  }
  console.log("deficiency configuration page harness passed");
})().catch((error) => { console.error(error); process.exitCode = 1; });
