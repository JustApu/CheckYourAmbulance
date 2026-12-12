/* Offline checks for the administrator configuration page's API requests. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.resolve(__dirname, "../templates/deficiencies/configuration.js"), "utf8");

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
    categories: [{category_id: "cat-1", label: "Equipment", supply_related: false, active: true, revision: 1}],
    category_history: [{category_id: "cat-1", label: "Equipment", supply_related: false, active: true,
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
  return {nodes, calls, history};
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
  create.querySelector = (selector) => selector.includes("supply_related")
    ? {checked: true}
    : (selector.includes("active") ? {checked: true} : null);
  await create.listeners.submit({preventDefault() {}, currentTarget: create});
  const saved = JSON.parse(page.calls[1].options.body);
  assert.equal(page.calls[1].url, "/api/v1/deficiency-configuration/categories");
  assert.deepEqual([saved.label, saved.supply_related, saved.active], ["Synthetic category", true, true]);
  assert.match(saved.operation_id, /^[0-9a-f-]{36}$/);
  assert.equal(page.calls[1].options.headers["X-CSRFToken"], "synthetic-csrf");
  await new Promise((resolve) => setImmediate(resolve));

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
  await reorder.listeners.submit({preventDefault() {}, currentTarget: reorder});
  assert.equal(page.calls[5].options.body, unconfirmed); // retry preserves payload and operation id
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(page.nodes["configuration-history-truncated"].hidden, false);
  console.log("deficiency configuration page harness passed");
})().catch((error) => { console.error(error); process.exitCode = 1; });
