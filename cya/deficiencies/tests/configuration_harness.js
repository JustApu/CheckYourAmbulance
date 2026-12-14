/* Offline checks for the administrator configuration page's API requests. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.resolve(__dirname, "../templates/deficiencies/configuration.js"), "utf8");

const focused = {node: null};

class Element {
  constructor(tagName = "div", id = "") {
    this.tagName = tagName;
    this.id = id;
    this.dataset = {};
    this.children = [];
    this.listeners = {};
    this.hidden = false;
    this.value = "";
    this.checked = false;
    this.name = "";
    this.textContent = "";
  }
  appendChild(child) { this.children.push(child); child.parentNode = this; return child; }
  insertBefore(child, before) {
    const index = this.children.indexOf(before);
    if (index < 0) { return this.appendChild(child); }
    this.children.splice(index, 0, child); child.parentNode = this; return child;
  }
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); return child; }
  get firstChild() { return this.children[0] || null; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  setAttribute(name, value) { this[name] = String(value); }
  focus() { focused.node = this; }
  reset() { this.resetCount = (this.resetCount || 0) + 1; this.fields = {}; }
  querySelector(selector) {
    const match = selector.match(/\[name="?([a-z_]+)"?\]/);
    if (match) { return this.fields?.[match[1]] || this.findByName(match[1]); }
    return null;
  }
  querySelectorAll(selector) {
    if (selector !== "[data-rank-code]") { return []; }
    return this.descendants().filter((node) => node.dataset.rankCode);
  }
  findByName(name) {
    if (this.name === name) { return this; }
    for (const child of this.children) { const found = child.findByName?.(name); if (found) { return found; } }
    return null;
  }
  descendants() { return this.children.flatMap((child) => [child, ...(child.descendants?.() || [])]); }
}

function run() {
  const config = {
    history_url: "/api/v1/deficiency-configuration",
    categories_url: "/api/v1/deficiency-configuration/categories",
    severities_url: "/api/v1/deficiency-configuration/severities",
    reorder_url: "/api/v1/deficiency-configuration/severities/reorder",
  };
  const ids = ["configuration-status", "configuration-error", "configuration-categories",
    "configuration-severities", "configuration-category-history", "configuration-severity-history",
    "configuration-history-truncated",
    "configuration-ranks", "configuration-category-create", "configuration-severity-create",
    "configuration-severity-reorder"];
  const nodes = Object.fromEntries(ids.map((id) => [id, new Element("div", id)]));
  for (const id of ["configuration-categories", "configuration-severities",
    "configuration-category-history", "configuration-severity-history"]) {
    nodes[id] = new Element("table", id);
    nodes[id].appendChild(new Element("tbody"));
  }
  nodes["deficiency-configuration-config"] = {textContent: JSON.stringify(config)};
  for (const [id, kind] of [["configuration-category-create", "category-create"],
    ["configuration-severity-create", "severity-create"], ["configuration-severity-reorder", "severity-reorder"]]) {
    nodes[id].dataset.kind = kind;
  }
  const csrf = new Element("input"); csrf.value = "synthetic-csrf";
  const document = {
    getElementById(id) { return nodes[id]; },
    querySelector(selector) {
      if (selector.includes("csrfmiddlewaretoken")) { return csrf; }
      const match = selector.match(/^#([a-z-]+) tbody$/);
      return match ? nodes[match[1]].children[0] : null;
    },
    createElement(tag) { return new Element(tag); },
    createTextNode(text) { const node = new Element("#text"); node.textContent = text; return node; },
    querySelectorAll() { return []; },
  };
  const history = {
    history_truncated: false,
    categories: [{category_id: "cat-1", label: "Equipment", supply_related: false, vehicle_related: false, active: true, revision: 1}],
    category_history: [{category_id: "cat-1", label: "Equipment", supply_related: false, vehicle_related: false, active: true,
      revision: 1, effective_at: "2026-12-12T12:00:00+00:00", actor_display_name: "Synthetic Admin",
      actor_roles_at_time: ["ADMINISTRATOR"], operation_id: "operation-1"}],
    severities: [{code: "HIGH", label: "High", description: "Impairs a call", rank: 3, active: true, revision: 1}],
    severity_history: [{code: "HIGH", label: "High", description: "Impairs a call", rank: 3, active: true,
      revision: 1, effective_at: "2026-12-12T12:00:00+00:00", actor_display_name: "Synthetic Admin",
      actor_roles_at_time: ["ADMINISTRATOR"], operation_id: "operation-2"}],
  };
  const queue = [
    {ok: true, body: history},
    {ok: true, body: {status: "OK"}},
    {ok: true, body: history},
    {ok: false, status: 400, body: {code: "INVALID_RANKS"}},
    {ok: false, status: 503, body: {code: "RETRY_LATER"}},
    {ok: true, body: {status: "COMMITTED"}},
    {ok: true, body: history},
  ];
  const calls = [];
  let operationNumber = 0;
  const context = {
    document,
    window: {crypto: {randomUUID: () => `123e4567-e89b-42d3-a456-${String(++operationNumber).padStart(12, "0")}`}},
    JSON,
    FormData: class { constructor(form) { this.form = form; } entries() { return Object.entries(this.form.fields || {}); } },
    fetch: async (url, options = {}) => {
      calls.push({url, options});
      const next = queue.shift();
      return {ok: next.ok, status: next.status || (next.ok ? 200 : 400), json: async () => next.body};
    },
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  return {nodes, calls, history, queue};
}

(async () => {
  const page = run();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(page.calls[0].url, "/api/v1/deficiency-configuration");
  assert.equal(page.nodes["configuration-categories"].children[0].children.length, 1);
  assert.equal(page.nodes["configuration-status"].textContent, "Configuration loaded.");
  assert.equal(page.nodes["configuration-history-truncated"].hidden, true);

  const create = page.nodes["configuration-category-create"];
  create.fields = {label: "Synthetic category"};
  create.querySelector = (selector) => selector.includes("supply_related") || selector.includes("vehicle_related")
    ? {checked: true}
    : (selector.includes("active") ? {checked: true} : null);
  await create.listeners.submit({preventDefault() {}, currentTarget: create});
  const saved = JSON.parse(page.calls[1].options.body);
  assert.equal(page.calls[1].url, "/api/v1/deficiency-configuration/categories");
  assert.deepEqual(
    [saved.label, saved.supply_related, saved.vehicle_related, saved.active],
    ["Synthetic category", true, true, true],
  );
  assert.match(saved.operation_id, /^[0-9a-f-]{36}$/);
  assert.equal(page.calls[1].options.headers["X-CSRFToken"], "synthetic-csrf");
  await new Promise((resolve) => setImmediate(resolve));
  // Issue #532: the result is announced by what it did, the add form is cleared and focus lands on
  // the status rather than <body>; the stale alert from an earlier refusal is cleared.
  assert.equal(page.nodes["configuration-status"].textContent, "Added category Synthetic category.");
  assert.equal(create.resetCount, 1);
  assert.equal(focused.node, page.nodes["configuration-status"]);
  assert.equal(page.nodes["configuration-status"].tabindex, "-1");
  assert.equal(page.nodes["configuration-error"].textContent, "");
  assert.equal(page.nodes["configuration-error"].hidden, true);
  assert.equal(create.dataset.busy, undefined);

  const reorder = page.nodes["configuration-severity-reorder"];
  reorder.querySelectorAll = () => [{dataset: {rankCode: "LOW"}, querySelector: () => ({value: "2"})},
    {dataset: {rankCode: "HIGH"}, querySelector: () => ({value: "1"})}];
  const previousOperation = reorder.dataset.operationId;
  await reorder.listeners.submit({preventDefault() {}, currentTarget: reorder});
  const reordered = JSON.parse(page.calls[3].options.body);
  assert.equal(page.calls[3].url, "/api/v1/deficiency-configuration/severities/reorder");
  assert.deepEqual(JSON.parse(JSON.stringify(reordered.ranks)), {LOW: 2, HIGH: 1});
  assert.notEqual(reorder.dataset.operationId, previousOperation); // known refusal releases this id for correction
  assert.match(page.nodes["configuration-error"].textContent, /INVALID_RANKS/);

  await reorder.listeners.submit({preventDefault() {}, currentTarget: reorder});
  const unconfirmed = page.calls[4].options.body;
  assert.equal(page.nodes["configuration-status"].textContent, "Save not confirmed.");
  assert.match(page.nodes["configuration-error"].textContent, /Retry this same save/);
  page.history.history_truncated = true;
  focused.node = null;
  await reorder.listeners.submit({preventDefault() {}, currentTarget: reorder});
  assert.equal(page.calls[5].options.body, unconfirmed); // retry preserves payload and operation id
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(page.nodes["configuration-history-truncated"].hidden, false);
  assert.equal(page.nodes["configuration-status"].textContent, "Saved the severity order.");
  assert.equal(page.nodes["configuration-error"].textContent, ""); // the unconfirmed alert is gone
  assert.equal(focused.node, page.nodes["configuration-status"]);
  assert.equal(reorder.resetCount, undefined); // only add forms are cleared

  // A row edit that retires a category: announced as "Retired", focus on the status, and a second
  // activation during the save sends nothing.
  const row = page.nodes["configuration-categories"].children[0].children[0];
  const rowForm = row.children[4].children[0];
  assert.equal(rowForm.dataset.active, "true");
  rowForm.fields = {label: "Equipment"};
  rowForm.querySelector = (selector) => selector.includes("supply_related") || selector.includes("vehicle_related") ? {checked: false}
    : (selector.includes("active") ? {checked: false} : null);
  rowForm.querySelectorAll = () => [];
  const retiredHistory = JSON.parse(JSON.stringify(page.history));
  retiredHistory.categories[0].active = false;
  retiredHistory.categories[0].revision = 2;
  page.queue.push({ok: true, status: 201, body: {status: "COMMITTED"}}, {ok: true, body: retiredHistory});
  focused.node = null;
  const first = rowForm.listeners.submit({preventDefault() {}, currentTarget: rowForm});
  await rowForm.listeners.submit({preventDefault() {}, currentTarget: rowForm}); // double activation
  await first;
  await new Promise((resolve) => setImmediate(resolve));
  const rowCalls = page.calls.slice(7);
  assert.equal(rowCalls.filter((c) => c.options.method === "POST").length, 1);
  const retired = JSON.parse(rowCalls[0].options.body);
  assert.deepEqual([retired.category_id, retired.active], ["cat-1", false]);
  assert.equal(page.nodes["configuration-status"].textContent, "Retired category Equipment.");
  assert.equal(focused.node, page.nodes["configuration-status"]);

  // A refusal is not announced as success and keeps the failure in the alert.
  const severityRow = page.nodes["configuration-severities"].children[0].children[0];
  const severityForm = severityRow.children[4].children[0];
  severityForm.fields = {label: "High", description: "Impairs a call"};
  severityForm.querySelector = (selector) => (selector.includes("active") ? {checked: true} : null);
  severityForm.querySelectorAll = () => [];
  page.queue.push({ok: false, status: 409, body: {code: "CONFIGURATION_UNCHANGED"}});
  await severityForm.listeners.submit({preventDefault() {}, currentTarget: severityForm});
  assert.equal(page.nodes["configuration-status"].textContent, "Configuration was not saved.");
  assert.doesNotMatch(page.nodes["configuration-status"].textContent, /^Saved/);
  console.log("deficiency configuration page harness passed");
})().catch((error) => { console.error(error); process.exitCode = 1; });
