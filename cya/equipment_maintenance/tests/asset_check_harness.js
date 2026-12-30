/* Offline live-update and reconnect regressions for the equipment checking page. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const root = path.resolve(__dirname, "../../..");
const script = path.join(root, "cya/equipment_maintenance/templates/equipment_maintenance/asset_check.js");

function page({userId = "user-1", initial = {}, editing = false, formsPresent = editing, elements = {}} = {}) {
  const sockets = [], timers = [], stored = new Map(Object.entries(initial));
  const live = {dataset: {url: "/ws/v1/assets/synthetic/live/", userId, timeZone: "America/New_York"}, textContent: ""};
  const refreshListeners = {};
  const refreshButton = {hidden: true, addEventListener(type, callback) { refreshListeners[type] = callback; }};
  const field = {name: "summary", type: "text", value: "", defaultValue: "", checked: false, defaultChecked: false, disabled: false};
  const nextField = {name: "explanation", type: "text", value: "", defaultValue: "", checked: false, defaultChecked: false, disabled: false};
  const selectField = {
    name: "outcome", type: "select-one", tagName: "SELECT", disabled: false, selectedIndex: 0,
    options: [
      {selected: true, defaultSelected: false},
      {selected: false, defaultSelected: false},
    ],
  };
  const form = {
    dataset: {},
    __cyaSaveEntry: null,
    addEventListener() {},
    querySelector() { return null; },
    querySelectorAll(selector) { return selector === "input, select, textarea" ? [field, nextField, selectField] : []; },
  };
  field.form = form;
  nextField.form = form;
  let activeElement = editing ? field : null;
  const forms = formsPresent ? [form] : [];
  let reloads = 0;
  const window = {
    location: {
      protocol: "https:", host: "example.invalid", href: "https://example.invalid/check/",
      reload() { reloads += 1; },
      assign() { throw new Error("unexpected navigation"); },
    },
    cyaShell: {createSaveFlow() { return {send() {}, retry() {}}; }},
    addEventListener() {},
    setTimeout(callback) { timers.push(callback); return timers.length; },
  };
  class FakeWebSocket {
    constructor(url) { this.url = url; sockets.push(this); }
  }
  window.WebSocket = FakeWebSocket;
  const context = {
    window,
    WebSocket: FakeWebSocket,
    document: {
      hidden: false,
      getElementById(id) { return id === "equipment-check-live" ? live : id === "equipment-check-refresh" ? refreshButton : elements[id] || null; },
      get activeElement() { return activeElement; },
      querySelector() { return null; },
      querySelectorAll(selector) { return selector === "form[method=post]" ? forms : []; },
      addEventListener(type, callback) { refreshListeners["document:" + type] = callback; },
      createElement() { throw new Error("unexpected element creation"); },
    },
    sessionStorage: {
      get length() { return stored.size; },
      key(index) { return Array.from(stored.keys())[index] || null; },
      getItem(key) { return stored.get(key) || null; },
      setItem(key, value) { stored.set(key, value); },
      removeItem(key) { stored.delete(key); },
    },
    URL,
    Array,
    Uint8Array,
    setTimeout: window.setTimeout,
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(script, "utf8"), context);
  return {
    live, sockets, timers, stored, refreshButton, field, nextField, selectField, form,
    focusField() { activeElement = field; },
    focusNextField() {
      activeElement = null;
      if (refreshListeners["document:focusout"]) { refreshListeners["document:focusout"](); }
      activeElement = nextField;
      this.runTimer();
    },
    blurField() {
      activeElement = null;
      if (refreshListeners["document:focusout"]) { refreshListeners["document:focusout"](); }
      this.runTimer();
    },
    changeField(value) { field.value = value; if (refreshListeners["document:input"]) refreshListeners["document:input"](); },
    chooseCorrection(index) {
      selectField.selectedIndex = index;
      selectField.options.forEach((option, optionIndex) => { option.selected = optionIndex === index; });
      if (refreshListeners["document:change"]) { refreshListeners["document:change"](); }
    },
    clickRefresh() { if (refreshListeners.click) refreshListeners.click(); },
    get reloads() { return reloads; },
    get activeElement() { return activeElement; },
    runTimer() { const callback = timers.shift(); assert.ok(callback); callback(); },
  };
}

function savedItem({settled = false} = {}) {
  const seen = [];
  const element = name => ({
    focus() { seen.push("focus " + name); },
    scrollIntoView() { seen.push("show " + name); },
    hasAttribute(attribute) { return settled && attribute === "data-settled"; },
  });
  page({
    initial: {"cya-equipment-check-focus": "item-1"},
    elements: {
      "item-1": {querySelector() { return element("item"); }},
      "verified-problem": element("problem"),
    },
  });
  return seen;
}
assert.deepEqual(savedItem(), ["focus item", "show item"], "after a save the page shows the saved item");
assert.deepEqual(savedItem({settled: true}), ["focus problem", "show problem"],
  "the check that settles a problem shows the news of the problem");

{
  const run = page({
    userId: "user-2",
    initial: {
      "cya-equipment-check-unconfirmed:user-1": JSON.stringify({old: {payload: {action: "record"}}}),
      "cya-equipment-check-drafts:user-1": JSON.stringify([{key: "old", fields: [{name: "summary", value: "private", checked: false}]}]),
    },
  });
  assert.equal(run.stored.size, 0, "another signed-in person's drafts and pending requests are discarded");
}

{
  const run = page();
  assert.equal(run.sockets.length, 1);
  assert.equal(run.sockets[0].url, "wss://example.invalid/ws/v1/assets/synthetic/live/");
  run.sockets[0].onclose({code: 1006});
  assert.equal(run.reloads, 0);
  run.runTimer();
  assert.equal(run.sockets.length, 2);
  run.sockets[1].onopen();
  assert.equal(run.reloads, 1, "a first successful connection after failed attempts reloads current server state");
}

{
  const run = page();
  run.sockets[0].onopen();
  assert.equal(run.reloads, 0, "the initial successful connection needs no redundant reload");
  run.sockets[0].onmessage({data: JSON.stringify({type: "asset.update", asset_id: "synthetic"})});
  assert.equal(run.reloads, 1, "an identifier-only asset hint re-reads server state");
  run.sockets[0].onclose({code: 1006});
  run.runTimer();
  run.sockets[1].onopen();
  assert.equal(run.reloads, 2, "reconnecting after a lost socket re-reads server state");
}

{
  const run = page({editing: true});
  run.sockets[0].onopen();
  run.sockets[0].onmessage({data: JSON.stringify({type: "asset.update", asset_id: "synthetic"})});
  assert.equal(run.reloads, 0, "a live hint does not reload while a field has focus");
  assert.equal(run.live.textContent, "Updated check information is waiting.");
  assert.equal(run.refreshButton.hidden, false);
  assert.equal(run.activeElement, run.field, "the person's focus stays in the field");
  run.focusNextField();
  assert.equal(run.reloads, 0, "tabbing between untouched fields does not reload after focusout");
  assert.equal(run.activeElement, run.nextField, "focus moves to the next field");
  run.changeField("unsaved problem details");
  run.blurField();
  assert.equal(run.reloads, 0, "a dirty form keeps the explicit refresh prompt");
  run.clickRefresh();
  assert.equal(run.reloads, 1, "the user can load updated information after reviewing the unsaved entry");
}

{
  const run = page();
  run.sockets[0].onopen();
  run.sockets[0].onmessage({data: JSON.stringify({type: "asset.update", asset_id: "synthetic"})});
  assert.equal(run.reloads, 1, "an idle page reloads automatically after a live hint");
}

{
  const run = page({formsPresent: true});
  run.sockets[0].onopen();
  run.sockets[0].onmessage({data: JSON.stringify({type: "asset.update", asset_id: "synthetic"})});
  assert.equal(run.reloads, 1, "a select with an implicit first-option default does not block an idle refresh");
}

{
  const run = page({formsPresent: true});
  run.chooseCorrection(1);
  run.sockets[0].onopen();
  run.sockets[0].onmessage({data: JSON.stringify({type: "asset.update", asset_id: "synthetic"})});
  assert.equal(run.reloads, 0, "a selected correction is preserved while an update waits");
  assert.equal(run.refreshButton.hidden, false);
  run.chooseCorrection(0);
  assert.equal(run.reloads, 1, "returning the select to its implicit default lets the waiting update load");
}

console.log("Equipment check live-update regressions passed: initial connection, idle updates, editing updates and reconnect reconciliation.");

async function formActionRegression() {
  const posted = [];
  const line = {textContent: "", setAttribute() {}, focus() {}, appendChild() {}};
  const fields = [
    {name: "action", value: "record", type: "hidden", disabled: false},
    {name: "operation_id", value: "operation-1", type: "hidden", disabled: false},
    {name: "session_id", value: "session-1", type: "hidden", disabled: false},
    {name: "item_id", value: "item-1", type: "hidden", disabled: false},
    {name: "csrfmiddlewaretoken", value: "synthetic-csrf", type: "hidden", disabled: false},
    {name: "outcome", value: "PASSED", type: "submit", disabled: false},
  ];
  const listeners = {};
  const form = {
    action: fields[0],
    dataset: {},
    getAttribute(name) { return name === "action" ? "/assets/check/" : null; },
    querySelector(selector) {
      if (selector === "[data-save-message]") { return line; }
      const match = selector.match(/^\[name="?([^\]"]+)/);
      return match ? fields.find(field => field.name === match[1]) || null : null;
    },
    querySelectorAll() { return fields; },
    addEventListener(name, callback) { listeners[name] = callback; },
    closest() { return null; },
  };
  const stored = new Map();
  const window = {
    location: {protocol: "https:", host: "example.invalid", href: "https://example.invalid/check/", reload() {}, assign() {}},
    crypto: {randomUUID() { return "retry-operation"; }},
    cyaShell: {},
    addEventListener() {}, setTimeout() {},
  };
  const document = {
    hidden: false,
    getElementById() { return null; },
    querySelector() { return null; },
    querySelectorAll(selector) { return selector === "form[method=post]" ? [form] : []; },
    addEventListener() {},
    createElement() { return {dataset: {}, setAttribute() {}, appendChild() {}, addEventListener() {}}; },
    createTextNode() { return {}; },
  };
  class BrowserFormData {
    constructor(_form, submitter) { this.values = fields.filter(field => field.type !== "submit" || field === submitter); }
    forEach(callback) { this.values.forEach(field => callback(field.value, field.name)); }
  }
  const context = {
    window, document, FormData: BrowserFormData, URL,
    fetch(url, options) {
      posted.push({url, payload: JSON.parse(options.body)});
      return Promise.resolve({
        ok: false,
        status: 409,
        json: () => Promise.resolve({
          status: "CONFLICT",
          newest: {
            check_id: "check-2", outcome: "PASSED", station_recorded_at: "2026-12-29 14:00",
            actor: {display_name: "Synthetic crew"},
          },
        }),
      });
    },
    sessionStorage: {
      get length() { return stored.size; },
      key(index) { return Array.from(stored.keys())[index] || null; },
      getItem(key) { return stored.get(key) || null; },
      setItem(key, value) { stored.set(key, value); },
      removeItem(key) { stored.delete(key); },
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(root, "cya/shell/templates/shell/command_flow.js"), "utf8"), context);
  vm.runInContext(fs.readFileSync(script, "utf8"), context);
  listeners.submit({preventDefault() {}, submitter: fields[4]});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(posted.length, 1);
  assert.equal(posted[0].url, "/assets/check/", "a form field named action must not replace the form's URL");
  assert.equal("csrfmiddlewaretoken" in posted[0].payload, false, "the retry payload does not retain a CSRF token");
  assert.ok(line.textContent.includes("2026-12-29 14:00"), "conflict time uses the server's station-zone format");
}

formActionRegression().then(() => console.log("Equipment check form action regression passed."), error => {
  console.error(error);
  process.exitCode = 1;
});

async function draftPreservationRegression() {
  const stored = new Map(), forms = [], listeners = [];
  let assigned = "";
  const liveState = {dataset: {userId: "user-1"}, textContent: ""};
  const csrf = {name: "csrfmiddlewaretoken", value: "synthetic-csrf", type: "hidden", disabled: false};
  function makeForm(itemId, summary, action) {
    const fields = [
      {name: "action", value: "record", type: "hidden", disabled: false},
      {name: "operation_id", value: "operation-" + itemId, type: "hidden", disabled: false},
      {name: "session_id", value: "session-1", type: "hidden", disabled: false},
      {name: "item_id", value: itemId, type: "hidden", disabled: false},
      {name: "csrfmiddlewaretoken", value: csrf.value, type: "hidden", disabled: false},
      {name: "summary", value: summary, defaultValue: "", type: "text", disabled: false},
    ];
    const submitter = {name: "outcome", value: "PASSED", type: "submit", disabled: false};
    const line = {textContent: "", setAttribute() {}, focus() {}, appendChild() {}};
    const formListeners = {};
    const form = {
      dataset: {},
      getAttribute(name) { return name === "action" ? action : null; },
      querySelector(selector) {
        if (selector === "[data-save-message]") { return line; }
        const match = selector.match(/^\[name="?([^\]"]+)/);
        return match ? fields.find(field => field.name === match[1]) || null : null;
      },
      querySelectorAll(selector) {
        if (selector === "input, select, textarea") { return fields; }
        if (selector === "input, select, textarea, button[type=submit]") { return fields.concat([submitter]); }
        if (selector === "button[type=submit]") { return [submitter]; }
        return [];
      },
      addEventListener(name, callback) { formListeners[name] = callback; },
      closest() { return {id: "item-" + itemId}; },
      submitter,
      fields,
      formListeners,
      line,
    };
    forms.push(form);
    return form;
  }
  const savedForm = makeForm("item-1", "value being submitted", "/assets/check/");
  const otherForm = makeForm("item-2", "unsaved item two", "/assets/check/");
  const window = {
    location: {
      protocol: "https:", host: "example.invalid", href: "https://example.invalid/check/",
      reload() {}, assign(url) { assigned = url; },
    },
    crypto: {randomUUID() { return "retry-operation"; }},
    cyaShell: {},
    addEventListener() {}, setTimeout() {},
  };
  const document = {
    hidden: false,
    getElementById(id) { return id === "equipment-check-live" ? liveState : null; },
    querySelector(selector) { return selector === "[name=csrfmiddlewaretoken]" ? csrf : null; },
    querySelectorAll(selector) { return selector === "form[method=post]" ? forms : []; },
    addEventListener() {},
  };
  class BrowserFormData {
    constructor(form, submitter) { this.values = form.fields.concat([submitter]); }
    forEach(callback) { this.values.forEach(field => callback(field.value, field.name)); }
  }
  const context = {
    window, document, FormData: BrowserFormData, URL,
    fetch() {
      return Promise.resolve({ok: true, status: 201, json: () => Promise.resolve({status: "COMMITTED", result: {}})});
    },
    sessionStorage: {
      get length() { return stored.size; },
      key(index) { return Array.from(stored.keys())[index] || null; },
      getItem(key) { return stored.get(key) || null; },
      setItem(key, value) { stored.set(key, value); },
      removeItem(key) { stored.delete(key); },
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(root, "cya/shell/templates/shell/command_flow.js"), "utf8"), context);
  vm.runInContext(fs.readFileSync(script, "utf8"), context);
  savedForm.formListeners.submit({preventDefault() {}, submitter: savedForm.submitter});
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(assigned, "a committed check navigates to the refreshed page");
  const drafts = JSON.parse(stored.get("cya-equipment-check-drafts:user-1"));
  assert.equal(drafts.length, 1, "the committed form is excluded from draft preservation");
  assert.equal(drafts[0].key, "record|session-1|item-2|", "another item's form keeps its own draft key");
  assert.equal(drafts[0].fields[0].value, "unsaved item two", "another item's unsaved text survives the save");
}

draftPreservationRegression().then(() => console.log("Equipment check draft preservation regression passed."), error => {
  console.error(error);
  process.exitCode = 1;
});

async function refusalRegression() {
  const attributes = {};
  let focused = false;
  const line = {
    textContent: "",
    setAttribute(name, value) { attributes[name] = value; },
    focus() { focused = true; },
    appendChild() {},
  };
  const details = {open: false};
  const fields = [
    {name: "action", value: "record", type: "hidden", disabled: false},
    {name: "operation_id", value: "operation-2", type: "hidden", disabled: false},
    {name: "outcome", value: "FAILED", type: "submit", disabled: false},
  ];
  const listeners = {};
  const form = {
    action: fields[0], dataset: {},
    getAttribute(name) { return name === "action" ? "/assets/check/" : null; },
    querySelector(selector) {
      if (selector === "[data-save-message]") { return line; }
      if (selector === "details") { return details; }
      const match = selector.match(/^\[name="?([^\]"]+)/);
      return match ? fields.find(field => field.name === match[1]) || null : null;
    },
    querySelectorAll() { return fields; },
    addEventListener(name, callback) { listeners[name] = callback; },
    closest() { return null; },
  };
  class BrowserFormData {
    constructor(_form, submitter) { this.values = fields.filter(field => field.type !== "submit" || field === submitter); }
    forEach(callback) { this.values.forEach(field => callback(field.value, field.name)); }
  }
  const window = {
    location: {protocol: "https:", host: "example.invalid", href: "https://example.invalid/check/", reload() {}, assign() {}},
    crypto: {randomUUID() { return "retry-operation"; }},
    cyaShell: {}, addEventListener() {}, setTimeout() {},
  };
  const document = {
    hidden: false,
    getElementById() { return null; },
    querySelector() { return null; },
    querySelectorAll(selector) { return selector === "form[method=post]" ? [form] : []; },
    addEventListener() {},
    createElement() { return {dataset: {}, setAttribute() {}, appendChild() {}, addEventListener() {}}; },
    createTextNode() { return {}; },
  };
  const context = {
    window, document, FormData: BrowserFormData, URL,
    fetch() {
      return Promise.resolve({
        ok: false, status: 404,
        json: () => Promise.resolve({
          status: "REJECTED", code: "NOT_FOUND", path: "deficiency.existing_id",
          message: "That problem is no longer available. Choose another one or report a new problem.",
        }),
      });
    },
    sessionStorage: {get length() { return 0; }, key() { return null; }, getItem() { return null; }, setItem() {}, removeItem() {}},
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(root, "cya/shell/templates/shell/command_flow.js"), "utf8"), context);
  vm.runInContext(fs.readFileSync(script, "utf8"), context);
  listeners.submit({preventDefault() {}, submitter: fields[2]});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(details.open, true, "a problem-field refusal opens the problem details");
  assert.ok(line.textContent.includes("That problem is no longer available"), "the server explanation reaches the form");
  assert.ok(line.textContent.includes("Your entries are still here"), "the form confirms values remain available");
  assert.equal(attributes.role, "alert");
  assert.equal(attributes.tabindex, "-1");
  assert.equal(focused, true, "a refused save moves keyboard focus to its message");
}

refusalRegression().then(() => console.log("Equipment check refusal regression passed."), error => {
  console.error(error);
  process.exitCode = 1;
});

async function unconfirmedRetryRegression() {
  const stored = new Map(), posted = [], timers = [], documentListeners = {}, buttons = [];
  let reloads = 0;
  const live = {dataset: {url: "/ws/v1/assets/synthetic/live/", userId: "user-1", timeZone: "America/New_York"}, textContent: ""};
  const fields = [
    {name: "action", value: "record", type: "hidden", disabled: false},
    {name: "operation_id", value: "same-operation", type: "hidden", disabled: false},
    {name: "session_id", value: "session-1", type: "hidden", disabled: false},
    {name: "item_id", value: "item-1", type: "hidden", disabled: false},
    {name: "quantity", value: "2", type: "text", disabled: false},
  ];
  const line = {textContent: "", setAttribute() {}, focus() {}, appendChild() {}};
  const listeners = {};
  const form = {
    action: fields[0], dataset: {},
    getAttribute(name) { return name === "action" ? null : null; },
    querySelector(selector) {
      if (selector === "[data-save-message]") { return line; }
      const match = selector.match(/^\[name="?([^\]"]+)/);
      return match ? fields.find(field => field.name === match[1]) || null : null;
    },
    querySelectorAll() { return fields; },
    addEventListener(name, callback) { listeners[name] = callback; },
    closest() { return null; },
  };
  class BrowserFormData {
    constructor(_form) { this.values = fields.filter(field => field.type !== "submit"); }
    forEach(callback) { this.values.forEach(field => callback(field.value, field.name)); }
  }
  let attempt = 0;
  class FakeWebSocket {
    constructor() {}
  }
  const window = {
    location: {protocol: "https:", host: "example.invalid", href: "https://example.invalid/check/?session=session-1", reload() { reloads += 1; }, assign() {}},
    cyaShell: {}, WebSocket: FakeWebSocket,
    addEventListener() {}, setTimeout(callback) { timers.push(callback); },
  };
  const document = {
    hidden: false,
    getElementById(id) { return id === "equipment-check-live" ? live : null; },
    querySelector() { return null; },
    querySelectorAll(selector) { return selector === "form[method=post]" ? [form] : []; },
    addEventListener(name, callback) { documentListeners[name] = callback; },
    createElement() {
      const button = {addEventListener(_name, callback) { this.handler = callback; }};
      buttons.push(button);
      return button;
    },
    createTextNode() { return {}; },
  };
  const context = {
    window, document, FormData: BrowserFormData, URL, WebSocket: FakeWebSocket,
    fetch(url, options) {
      posted.push({url, payload: JSON.parse(options.body)});
      attempt += 1;
      if (attempt === 1) {
        return Promise.resolve({ok: false, status: 503, json: () => Promise.resolve({status: "REJECTED", code: "RETRY_LATER"})});
      }
      return Promise.resolve({ok: true, status: 200, json: () => Promise.resolve({status: "COMMITTED", result: {}})});
    },
    sessionStorage: {
      get length() { return stored.size; },
      key(index) { return Array.from(stored.keys())[index] || null; },
      getItem(key) { return stored.get(key) || null; },
      setItem(key, value) { stored.set(key, value); },
      removeItem(key) { stored.delete(key); },
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(root, "cya/shell/templates/shell/command_flow.js"), "utf8"), context);
  vm.runInContext(fs.readFileSync(script, "utf8"), context);
  listeners.submit({preventDefault() {}, submitter: null});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(posted.length, 1);
  assert.equal(posted[0].payload.operation_id, "same-operation");
  assert.ok(stored.has("cya-equipment-check-unconfirmed:user-1"), "the exact request survives a page reload");
  document.hidden = true;
  documentListeners.visibilitychange();
  document.hidden = false;
  documentListeners.visibilitychange();
  assert.equal(reloads, 0, "visibility reconciliation cannot discard an unconfirmed retry");
  assert.equal(buttons.length, 1);
  buttons[0].handler();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(posted.length, 2);
  assert.equal(posted[1].payload.operation_id, posted[0].payload.operation_id, "retry uses the same operation id");
}

unconfirmedRetryRegression().then(() => console.log("Equipment check unconfirmed retry regression passed."), error => {
  console.error(error);
  process.exitCode = 1;
});
