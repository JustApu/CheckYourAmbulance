/* Offline client regressions. No browser claim: a minimal DOM and deferred fetch are injected. */
"use strict";
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const root = path.resolve(__dirname, "../../..");
function focusName(node) { return !node ? "body" : node.id || (node.dataset && node.dataset.action) || node.type || "element"; }
class Element {
  constructor(id = "", type = "") {
    this.id = id; this.type = type; this.value = ""; this.defaultValue = "";
    this.tagName = type === "text" || type === "radio" || type === "hidden" ? "INPUT" : type.toUpperCase();
    this.children = []; this.listeners = {}; this.dataset = {}; this.fields = {}; this.queries = {};
    this.hidden = false; this.inert = false; this.disabled = false; this.checked = false; this._text = "";
    this.tabIndex = type === "dialog" ? -1 : 0;
    this.parentNode = null; this._document = null;
  }
  set textContent(text) {
    if (this._document && this._document.activeElement && this._document.activeElement !== this && this.contains(this._document.activeElement)) {
      this._document.focusHistory.push({from: focusName(this._document.activeElement), to: "body"});
      this._document.activeElement = null;
    }
    for (const child of this.children) child.parentNode = null;
    this._text = text; this.children = [];
  }
  get textContent() { return this._text || this.children.map(e => e.textContent).join(""); }
  setAttribute(name, value) {
    this[name] = value;
    if (name === "inert") this.inert = true;
    if (name === "hidden") this.hidden = true;
    if (name === "tabindex") this.tabIndex = Number(value);
  }
  getAttribute(name) { return this[name] === undefined ? null : String(this[name]); }
  removeAttribute(name) {
    if (name === "open") this.open = false;
    else if (name === "inert") { this.inert = false; delete this[name]; }
    else if (name === "hidden") { this.hidden = false; delete this[name]; }
    else delete this[name];
  }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  cloneNode(deep) {
    const copy = new Element(this.id, this.type);
    copy.value = this.value; copy.defaultValue = this.defaultValue; copy.className = this.className;
    copy.disabled = this.disabled; copy.checked = this.checked; copy._text = this._text;
    copy.dataset = {...this.dataset};
    for (const name of ["aria-label", "aria-hidden", "aria-disabled", "role"]) {
      if (this[name] !== undefined) copy[name] = this[name];
    }
    if (deep) for (const child of this.children) copy.appendChild(child.cloneNode(true));
    return copy;
  }
  fire(name, properties = {}) {
    if (name === "click" && this.type === "button" && this._document && !this.disabled) this.focus();
    if (this.listeners[name]) {
      const event = Object.assign({defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}}, properties);
      this.listeners[name](event);
      return event;
    }
    return null;
  }
  appendChild(node) { node.parentNode = this; node._document = this._document; this.children.push(node); return node; }
  insertBefore(node, reference) {
    const index = this.children.indexOf(reference);
    if (index < 0) { return this.appendChild(node); }
    node.parentNode = this; node._document = this._document;
    this.children.splice(index, 0, node); return node;
  }
  replaceChildren() { while (this.children.length) this.removeChild(this.children[0]); }
  reportValidity() { return true; }
  removeChild(node) {
    this.children.splice(this.children.indexOf(node), 1);
    if (this._document.activeElement && node.contains(this._document.activeElement)) {
      this._document.focusHistory.push({from: focusName(this._document.activeElement), to: "body"});
      this._document.activeElement = null;
    }
    node.parentNode = null;
    if (this.id === "items" && this._document.defaultView.simulateListJump) { this._document.defaultView.scrollY = 0; }
  }
  get firstChild() { return this.children[0]; }
  get selectedOptions() { return this.children.filter(node => node.selected); }
  contains(node) { for (let current = node; current; current = current.parentNode) { if (current === this) return true; } return false; }
  show() { this.open = true; }
  close() {
    this.open = false;
  }
  focus(options) {
    this.focusOptions = options;
    let blocked = false;
    for (let parent = this; parent; parent = parent.parentNode) if (parent.inert) blocked = true;
    if (!this.disabled && !blocked && this._document && this._document.contains(this) && this._document.activeElement !== this) {
      this._document.focusHistory.push({from: focusName(this._document.activeElement), to: focusName(this)});
      this._document.activeElement = this;
    }
  }
  getBoundingClientRect() {
    if (this.type !== "li" || !this.parentNode || this.parentNode.id !== "items") return {top: 0, bottom: 0};
    const top = this.parentNode.children.indexOf(this) * 100 - this._document.defaultView.scrollY;
    return {top, bottom: top + 100};
  }
  reset() { for (const field of Object.values(this.fields)) { field.value = field.defaultValue; field.checked = false; } }
  querySelector(selector) {
    const match = selector.match(/^\[name="([^"]+)"\](:checked)?$/);
    if (match) { const field = this.fields[match[1]]; return field && (!match[2] || field.checked) ? field : null; }
    return this.queries[selector] ||= new Element();
  }
  querySelectorAll(selector) {
    if (selector === "input, select, textarea, button") return [...Object.values(this.fields), this.querySelector('button[type="submit"]')];
    if (selector === '[name="system_ids"]:checked') return this.systems || [];
    if (selector === '[name="items"]:checked') return (this.items || []).filter(node => node.checked);
    if (selector === "a[href], button, input, select, textarea, [tabindex]") {
      const controls = [];
      const visit = node => {
        for (const child of node.children) {
          if (["A", "BUTTON", "INPUT", "SELECT", "TEXTAREA"].includes(child.tagName) || child.getAttribute("tabindex") !== null) controls.push(child);
          visit(child);
        }
      };
      visit(this);
      return controls;
    }
    return [];
  }
}
function field(form, name, value = "", type = "text") {
  const node = new Element(name, type); node.value = value; node.defaultValue = value;
  form.fields[name] = node; form.appendChild(node); return node;
}
function environment(config, forms = []) {
  const elements = {}, requests = [], sockets = [], timers = [], frames = [];
  const body = new Element("body", "body");
  const shellRoots = [new Element("skip-link", "a"), new Element("site-header", "header"), new Element("app-nav", "nav"),
    new Element("connection-banner", "div"), new Element("main", "main")];
  shellRoots.forEach(node => body.appendChild(node));
  const window = {scrollY: 0, innerHeight: 200, simulateListJump: false,
    requestAnimationFrame(fn) { frames.push(fn); return frames.length; },
    CyaTimezones: {
      toUtc(text) { return new Date(text + "Z").toISOString(); },
      localDate(text) { return new Date(text).toISOString().slice(0, 10); },
      formatUtc(text) { const date = new Date(text); return isNaN(date) ? "" : date.toISOString(); },
    },
    cyaShell: {toasts: [], alerts: [], clearedAlerts: [], toast(text, options) { this.toasts.push({text, announce: !(options && options.announce === false)}); },
      alert(text) { this.alerts.push(text); }, clearAlert(text) { this.clearedAlerts.push(text); }},
    localStorage: {getItem(key) { return key.endsWith(":user:session") ? JSON.stringify(config.saved_navigation || {version: 1, mode: "FLAT"}) : null; }, setItem() {}},
    scrollBy(_x, y) { this.scrollY += y; }};
  const document = {
    defaultView: window,
    body,
    activeElement: null,
    focusHistory: [],
    getElementById(id) {
      if (((config.state && config.state !== "OPEN") || config.verification_for_deficiency_id) && /^(odometer-form|odo-)/.test(id)) return null;
      if (!elements[id]) {
        const dialogRoot = id === "conflict-dialog" || id === "outcome-dialog";
        const dialogChild = /^(conflict-(title|text|cancel|proceed)|outcome-(title|form|reason-label|existing|matches|create-fields|error|cancel))$/.test(id);
        elements[id] = new Element(id, dialogRoot ? "dialog" : dialogChild && /-(cancel|proceed)$/.test(id) ? "button" : dialogChild && id === "outcome-form" ? "form" : "");
        elements[id]._document = document;
        if (id === "outcome-form") {
          field(elements[id], "outcome_explanation", "", "textarea");
          field(elements[id], "category_id", "", "select");
          field(elements[id], "summary"); field(elements[id], "description");
          field(elements[id], "severity", "HIGH", "radio");
          const submit = new Element("outcome-submit", "button"); submit.type = "submit"; elements[id].appendChild(submit);
          elements[id].queries['button[type="submit"]'] = submit;
        }
        const parent = dialogRoot ? body : dialogChild ?
          (id.startsWith("conflict-") ? document.getElementById("conflict-dialog") :
            id === "outcome-title" || id === "outcome-form" ? document.getElementById("outcome-dialog") : document.getElementById("outcome-form")) : shellRoots[4];
        if (parent && parent !== elements[id] && !parent.children.includes(elements[id])) parent.appendChild(elements[id]);
      }
      elements[id]._document = document; return elements[id];
    },
    contains(node) {
      return body.contains(node);
    },
    querySelector() { return {value: "synthetic-csrf"}; },
    querySelectorAll(selector) { return selector === ".workflow-write" ? forms : []; },
    createElement(tag) { const node = new Element("", tag); node._document = document; return node; },
    createTextNode(text) { const node = new Element(); node._document = document; node.textContent = text; return node; },
    addEventListener() {},
  };
  body._document = document; shellRoots.forEach(node => { node._document = document; });
  const context = {
    document, window, crypto: crypto.webcrypto, Uint8Array,
    location: {protocol: "https:", host: "example.invalid", pathname: "/inspection/sessions/session/", search: ""},
    setTimeout(fn) { timers.push(fn); return timers.length; }, clearTimeout() {},
    WebSocket: class { constructor() { sockets.push(this); } },
    fetch(url, options = {}) {
      const request = {url, options, body: options.body ? JSON.parse(options.body) : null};
      requests.push(request);
      return new Promise((resolve, reject) => { request.resolve = resolve; request.reject = reject; });
    },
  };
  vm.createContext(context);
  return {context, document, window, elements, requests, sockets, timers, frames, focusHistory: document.focusHistory,
    get: id => document.getElementById(id), posts: () => requests.filter(r => r.body),
    run(file, transform = source => source) { vm.runInContext(transform(fs.readFileSync(path.join(root, file), "utf8")), context); },
  };
}
const tick = () => new Promise(resolve => setImmediate(resolve));
function flushFrames(run) {
  for (let frame = 0; frame < 40 && run.frames.length; frame++) {
    const pending = run.frames.splice(0);
    for (const callback of pending) callback();
  }
}
function flushOneFrame(run) {
  const pending = run.frames.splice(0);
  for (const callback of pending) callback();
}
function assertFocusTreeRestored(run, target, message) {
  const root = run.document.body.children.find(child => child.contains(target));
  assert(root, message + ": target has a body-level ancestor");
  assert.equal(root.inert, false, message + ": the target's page region is available");
  for (const sibling of run.document.body.children) {
    if (sibling.tagName !== "SCRIPT") assert.equal(sibling.inert, false, message + ": page region " + (sibling.id || sibling.type) + " is restored");
  }
}
function response(request, status, body) { request.resolve({ok: status < 400, status, json: async () => body}); }
function checklist(state = "OPEN", extra = {}) {
  const config = {state, view: "NORMAL", needs_attention_only: false, user_id: "user", session_id: "session", vehicle_id: "vehicle", checklist_version_id: "version", time_zone: "UTC",
    urls: {checks: "/checks", checklist: "/checklist", suggestions: "/suggestions", deficiency_detail: "/problems/DEFICIENCY/", socket: "/live", odometer: "/odometer"}};
  Object.assign(config, extra);
  const run = environment(config); run.get("cya-config").textContent = JSON.stringify(config);
  if (config.test_wide) run.window.matchMedia = () => ({matches: true, addEventListener() {}});
  run.run("cya/shell/templates/shell/command_flow.js");
  run.run("cya/shell/templates/shell/dialogs.js"); run.window.CyaDialogs.strict = true;
  run.run("cya/inspections/templates/inspections/observation.js");
  if (config.seals) {
    for (const id of ["seal-work", "seal-error", "seal-unavailable", "area-seal"]) run.get(id).hidden = true;
    run.run("cya/seals/templates/seals/actions.js");
  }
  run.run("cya/inspections/templates/inspections/checklist.js", source => source.replace("  // ---- start ",
    "  globalThis.testUI={startCheck,retryCheck,openOutcome,askConflict,stateText,controls,reload,render,setLayout,loadSeals,selectGroup(key,group){layoutMode=\"COMPARTMENTS\";selectedGroupKey=key;groupProgressRows=[group];render();},setRows(value){rows=value;loadedOnce=true;},setGroups(value){groupProgressRows=value;},groups(){return groupProgressRows;},nextUnchecked,goToFound,drafts,getEntry(row){return entries[key(row)];},odo,submitOdometer};\n  // ---- start "));
  // Verification regressions exercise item actions, including the no-session retry path.
  if (config.verification_for_deficiency_id) run.get("layout-flat").fire("click");
  return run;
}
const row = {item_id: "item", item_label: "Portable suction unit", kit_id: "kit-a", kit_label: "Airway response kit A", compartment_id: "compartment-a", compartment_label: "Driver-side exterior compartment", instructions: "Confirm the unit powers on and the tubing is present.", kind: "PRESENCE", checklist_version_id: "version", latest_check_id: "basis-a", latest_check_outcome: "PASSED", latest_check_at: "2026-06-01T00:00:00Z", deficiencies: [], allowed_outcomes: ["PASSED", "FAILED", "UNABLE_TO_INSPECT"]};
function findAction(node, action) {
  if (node.dataset && node.dataset.action === action) return node;
  for (const child of node.children) { const found = findAction(child, action); if (found) return found; }
  return null;
}
function findClass(node, name) {
  if (String(node.className || "").split(" ").includes(name)) return node;
  for (const child of node.children) { const found = findClass(child, name); if (found) return found; }
  return null;
}
const isPrimary = button => String(button.className).split(" ").includes("primary");
const marked = node => outcomeButtons(node).filter(button => String(button.className).split(" ").includes("outcome-recorded")).map(button => button.dataset.action);
function outcomeButtons(node) {
  const box = findClass(node, "item-controls");
  return box ? box.children.filter(child => child.type === "button" && ["pass", "failed", "unable_to_inspect", "record"].includes(child.dataset.action)) : [];
}
function newReport(run) {
  const form = run.get("outcome-form");
  for (const [name, value] of Object.entries({category_id: "category", summary: "Synthetic failure", description: "Synthetic description."})) form.fields[name].value = value;
  form.fields.severity.checked = true;
}
function generic(kind) {
  const form = new Element(); form.dataset.kind = kind; form.dataset.url = "/write";
  const button = form.querySelector('button[type="submit"]'); button.type = "submit"; button.textContent = "Save";
  field(form, "csrfmiddlewaretoken", "synthetic-csrf", "hidden");
  const config = {vehicle_id: "vehicle", suggestions_url: "/suggestions"};
  const run = environment(config, [form]); run.get("workflow-config").textContent = JSON.stringify(config);
  run.run("cya/inspections/templates/inspections/workflows.js");
  return {...run, form, button};
}
// Issue #882: seal state and actions in a cabinet's area and a kit's group.
const sealConfig = {subjects_url: "/seals", scope_url: "/scope/KIND/SUBJECT", command_url: "/seal/ACTION",
  report_options: {categories: [], severities: []}, can_request_audit: false};
const sealGroup = {key: "compartment:compartment-a", label: "Driver-side exterior compartment", total: 1, checked: 0,
  due: 1, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0};
const cabinetSeal = {kind: "slot", id: "slot-a", label: "Driver-side exterior compartment", state: "OPEN", tip_id: null,
  expiration: null, no_expiration: false, audit_pending: false, audit_source: null, slot_id: null,
  compartment_ids: ["newest-revision", "compartment-a"]};
const kitSeal = {...cabinetSeal, kind: "kit", id: "kit-a", label: "Airway response kit A", state: "SEALED", tip_id: "kit-tip",
  expiration: "2027-03-31", slot_id: "slot-a", compartment_ids: undefined};
const settle = async () => { for (let i = 0; i < 6; i++) await tick(); };
function findId(node, id) {
  if (node.id === id) return node;
  for (const child of node.children) { const found = findId(child, id); if (found) return found; }
  return null;
}
function findInput(node, type) {
  if (node.type === type && node.tagName !== "BUTTON") return node;
  for (const child of node.children) { const found = findInput(child, type); if (found) return found; }
  return null;
}
async function sealed(subjects, extra = {}, rowChanges = {}) {
  const run = checklist("OPEN", {seals: {...sealConfig, ...extra}});
  run.context.testUI.setRows([{...row, ...rowChanges}]);
  run.context.testUI.render();
  run.context.testUI.selectGroup(sealGroup.key, sealGroup);
  run.reply = async list => {
    run.context.testUI.loadSeals();
    response(run.requests.filter(r => r.url === "/seals").at(-1), 200, {subjects: list}); await settle();
  };
  await run.reply(subjects);
  return run;
}
async function sealTests() {
  {
    // The state is in the heading and the area, apart from the items; nothing is shown as Passed.
    const run = await sealed([cabinetSeal, kitSeal]), area = run.get("area-seal"), items = run.get("items");
    assert.equal(area.hidden, false);
    assert.match(area.textContent, /Seal: Open, no seal on it/, "a cabinet is found by an older revision of its row");
    assert.ok(findId(area, "seal-slot-slot-a-inspect"), "a never sealed cabinet offers its first inspection");
    assert.equal(findId(area, "seal-slot-slot-a-inspect").textContent, "Inspect and seal");
    assert.equal(findId(area, "seal-slot-slot-a-verify"), null);
    const heading = items.children[0];
    assert.match(findClass(heading, "kit-group-seal").textContent, /^Seal: Sealed · expires 2027-03-31$/);
    const verify = findId(items, "seal-kit-kit-a-verify");
    assert.equal(verify.getAttribute("aria-label"), "Verify seal: Airway response kit A");
    assert.equal(findId(heading, "seal-kit-kit-a-verify"), null, "actions are outside the disclosure button");
    assert.equal(findId(items, "seal-kit-kit-a-audit"), null, "only a supervisor is offered an audit");
    // Closing the group keeps the state and hides the actions; a live refresh keeps focus.
    findId(items, "toggle-kit:kit-a").fire("click");
    assert.match(items.children[0].textContent, /Seal: Sealed/);
    assert.equal(items.children[1].hidden, true);
    findId(items, "toggle-kit:kit-a").fire("click");
    findId(items, "seal-kit-kit-a-verify").focus();
    await run.reply([cabinetSeal, kitSeal]);
    assert.equal(run.document.activeElement.id, "seal-kit-kit-a-verify", "a live refresh keeps focus on the action");
    findId(area, "seal-slot-slot-a-inspect").focus();
    const before = run.document.activeElement;
    await run.reply([cabinetSeal, kitSeal]);
    assert.equal(run.document.activeElement, before, "an unchanged cabinet seal is not rebuilt");
  }
  {
    // Verify: the exact request is retried, then the whole list and the seals are read again.
    const run = await sealed([kitSeal]), items = run.get("items");
    findId(items, "seal-kit-kit-a-verify").fire("click");
    assert.equal(run.get("seal-work").hidden, false);
    assert.equal(run.document.activeElement, run.get("seal-work-heading"));
    const form = run.get("seal-form").children[0];
    findInput(form, "text").value = "crew-id"; findInput(form, "checkbox").checked = true;
    form.fire("submit");
    const sent = run.posts().at(-1);
    assert.equal(sent.url, "/seal/verify");
    assert.deepEqual([sent.body.kit_id, sent.body.expected_tip_id, sent.body.marking], ["kit-a", "kit-tip", "crew-id"]);
    sent.reject(new Error("offline")); await settle();
    assert.match(run.get("seal-message").textContent, /Unconfirmed/);
    run.get("seal-cancel").fire("click");
    assert.equal(run.get("seal-work").hidden, false, "an unconfirmed action cannot be cancelled away");
    run.get("seal-form").children.at(-1).fire("click");
    assert.deepEqual(run.posts().at(-1).body, sent.body, "a retry keeps the operation id");
    response(run.posts().at(-1), 200, {status: "COMMITTED", result: {}}); await settle();
    assert.equal(run.get("seal-work").hidden, true);
    assert.equal(run.get("seal-message").textContent, "Seal verified.");
    assert.equal(run.document.activeElement.id, "toggle-kit:kit-a", "focus returns to the kit's own heading");
    assert.equal(run.context.testUI.getEntry(row), undefined, "a verification records no check of any item");
    const reads = run.requests.length; run.timers.at(-1)();
    assert.deepEqual(run.requests.slice(reads).map(r => r.url.split("?")[0]).sort(), ["/checklist", "/seals"]);
  }
  {
    // An unfinished form is never replaced, and a seal changed by someone else is said at once.
    const run = await sealed([cabinetSeal, {...kitSeal, state: "OPEN"}]), items = run.get("items");
    assert.equal(findId(items, "seal-kit-kit-a-inspect").textContent, "Inspect and reseal");
    findId(items, "seal-kit-kit-a-inspect").fire("click");
    assert.equal(run.posts().at(-1).url, "/seal/start");
    response(run.posts().at(-1), 200, {status: "COMMITTED", result: {start_operation_id: "start"}}); await settle();
    assert.equal(run.requests.at(-1).url, "/scope/kit/kit-a");
    response(run.requests.at(-1), 200, {kit_lines: [], kit_presence: [], items: [{item_id: "item", kit_id: "kit-a",
      label: "Synthetic mask", kit_label: "Airway response kit A", kind: "QUANTITY", expected_quantity: 2,
      expiration_tracked: true, unit: null, measurement_rules: null}]}); await settle();
    const count = findInput(run.get("seal-form"), "number");
    assert.equal(count.value, "", "nothing recorded earlier is prefilled (SEAL-6)");
    count.value = "2";
    findId(run.get("area-seal"), "seal-slot-slot-a-inspect").fire("click");
    assert.match(run.get("seal-error").textContent, /Finish or cancel this form/);
    assert.equal(findInput(run.get("seal-form"), "number"), count, "typed values survive");
    await run.reply([cabinetSeal, {...kitSeal, state: "OPEN"}]);
    assert.doesNotMatch(run.get("seal-error").textContent, /changed while/);
    await run.reply([cabinetSeal, {...kitSeal, tip_id: "newer"}]);
    assert.match(run.get("seal-error").textContent, /changed while the form was open/);
    run.get("seal-cancel").fire("click");
    assert.equal(run.get("seal-work").hidden, true);
  }
  for (const late of ["contents", "failure"]) {
    // Cancelled while its contents load: the late answer never reaches the form opened next.
    const run = await sealed([cabinetSeal, kitSeal]), items = run.get("items");
    findId(run.get("area-seal"), "seal-slot-slot-a-inspect").fire("click");
    response(run.posts().at(-1), 200, {status: "COMMITTED", result: {start_operation_id: "start"}}); await settle();
    const scope = run.requests.at(-1);
    assert.equal(scope.url, "/scope/slot/slot-a");
    run.get("seal-cancel").fire("click");
    findId(items, "seal-kit-kit-a-verify").fire("click");
    if (late === "contents") response(scope, 200, {kit_lines: [], kit_presence: [], items: []});
    else response(scope, 503, {});
    await settle();
    assert.equal(run.get("seal-form").children.length, 1, "only the verification form is shown");
    assert.equal(run.get("seal-error").hidden, true, "a cancelled form's failure is not shown on the next one");
  }
  {
    // Why a seal does not count is said where it is shown.
    for (const [change, pattern, present, absent] of [
      [{state: "EXPIRED"}, /expired seal does not count/, "break", "verify"],
      [{state: "AUDIT_PENDING", audit_pending: true, audit_source: "PROGRAM"}, /audit program selected this seal/, "break", "verify"],
      [{state: "AUDIT_PENDING", audit_pending: true, audit_source: "MANUAL"}, /supervisor requested an audit/, "break", "audit"],
      [{state: "RESEAL_REQUIRED"}, /before the current sealed designation/, "break", "verify"],
      [{state: "OPEN", audit_pending: true}, /A full audit is pending/, "inspect", "break"],
    ]) {
      const run = await sealed([{...kitSeal, ...change}], {can_request_audit: true}), items = run.get("items");
      assert.match(items.children[1].textContent, pattern);
      assert.ok(findId(items, "seal-kit-kit-a-" + present), change.state);
      assert.equal(findId(items, "seal-kit-kit-a-" + absent), null, change.state);
    }
    const problem = await sealed([kitSeal, {...cabinetSeal, state: "SEALED", tip_id: "tip"}], {can_request_audit: true},
      {deficiencies: [{id: "d", status: "REPORTED", severity_label: "High", summary: "Synthetic problem"}]});
    assert.match(problem.get("area-seal").textContent, /An open problem inside keeps this seal from counting/);
    assert.match(problem.get("items").children[1].textContent, /An open problem inside/);
    assert.match(problem.get("items").children[1].textContent, /inside Driver-side exterior compartment, which has its own seal/);
    assert.ok(findId(problem.get("items"), "seal-kit-kit-a-audit"), "a supervisor is offered an audit");
  }
  {
    // An unread state is said, never shown as open; an ended session shows states without actions.
    const run = checklist("OPEN", {seals: sealConfig});
    run.context.testUI.setRows([row]); run.context.testUI.render(); run.context.testUI.selectGroup(sealGroup.key, sealGroup);
    run.context.testUI.loadSeals(); response(run.requests.at(-1), 503, {}); await settle();
    assert.equal(run.get("seal-unavailable").hidden, false);
    assert.equal(run.get("area-seal").hidden, true);
    await (async () => { run.context.testUI.loadSeals(); response(run.requests.at(-1), 200, {subjects: []}); await settle(); })();
    assert.equal(run.get("seal-unavailable").hidden, true);
    const ended = checklist("COMPLETED", {seals: sealConfig});
    ended.context.testUI.setRows([row]); ended.context.testUI.render(); ended.context.testUI.selectGroup(sealGroup.key, sealGroup);
    ended.context.testUI.loadSeals(); response(ended.requests.at(-1), 200, {subjects: [kitSeal]}); await settle();
    assert.match(ended.get("items").textContent, /Seal: Sealed/);
    assert.equal(findId(ended.get("items"), "seal-kit-kit-a-verify"), null);
  }
}
(async () => {
  await sealTests();
  {
    const run = checklist();
    run.context.testUI.setRows([row]); run.context.testUI.render();
    findAction(run.elements.items.children[0], "failed").fire("click");
    response(run.requests[0], 200, {status: "OK", suggestions: []}); await tick();
    assert.equal(run.document.activeElement, run.get("outcome-form").fields.outcome_explanation, "the outcome dialog initially focuses its first control");
    assert.equal(run.get("outcome-dialog").getAttribute("aria-modal"), "true", "the open dialog is announced as modal");
    assert(run.document.body.children.filter(child => child !== run.get("outcome-dialog") && child.tagName !== "SCRIPT").every(child => child.inert),
      "the open outcome dialog makes all page siblings inert");
    const firstTab = run.get("outcome-dialog").fire("keydown", {key: "Tab", shiftKey: true});
    assert.equal(firstTab.defaultPrevented, true, "Shift+Tab wraps within the dialog");
    assert.equal(run.document.activeElement, run.get("outcome-cancel"), "Shift+Tab from the first field wraps to the last control");
    run.context.testUI.setRows([]); run.context.testUI.render();
    assert.equal(run.document.activeElement, run.get("outcome-cancel"), "a live update keeps focus in the dialog when the item disappears");
    run.get("outcome-cancel").fire("click");
    assert.equal(run.get("outcome-dialog").open, true, "Cancel keeps the dialog present through the synchronous focus return");
    assert.equal(run.document.activeElement, run.get("session-message"), "Cancel returns focus before the dialog closes");
    assert.equal(run.get("outcome-dialog").getAttribute("aria-modal"), null, "the dialog stops claiming modality before focus returns");
    assertFocusTreeRestored(run, run.get("session-message"), "Cancel focus return");
    flushOneFrame(run);
    assert.equal(run.get("outcome-dialog").open, true, "Cancel keeps the dialog in the accessibility tree during the settling delay");
    assert(String(run.get("outcome-dialog").className).includes("cya-dialog-closing"), "Cancel hides the dialog visually without removing it from the accessibility tree");
    assertFocusTreeRestored(run, run.get("session-message"), "focus retention during close delay");
    flushFrames(run);
    assert.equal(run.get("outcome-dialog").open, false, "Cancel closes the dialog after the screen-reader settling delay");
    assert.equal(run.document.activeElement, run.get("session-message"), "Cancel focuses the visible explanation if the item disappeared");
    assert(run.document.body.children.filter(child => child !== run.get("outcome-dialog") && child.tagName !== "SCRIPT").every(child => !child.inert),
      "closing the outcome dialog restores page sibling inertness");
    run.document.activeElement = null;
    run.context.testUI.setRows([row]); run.context.testUI.render();
    assert.equal(run.document.activeElement, null, "a later live render does not reuse the cancelled focus intent");
  }
  {
    // LOC-6 (issue #203): a result chosen in the session's item search moves to its row and
    // focuses it; a kit item is told apart by its kit, a loose item by its item requirement.
    const run = checklist(), status = run.get("find-item-status");
    const loose = {...row, item_id: "loose", item_label: "Synthetic loose", kit_id: null, kit_label: null, item_requirement_id: "req-1"};
    const elsewhere = {...loose, item_requirement_id: "req-2", compartment_id: "compartment-b", compartment_label: "Rear cabinet"};
    run.context.testUI.goToFound({item_id: "item", kit_id: "kit-a", item_requirement_id: null});
    assert.equal(status.textContent, "The checklist has not loaded yet. Try again in a moment.",
      "a choice before the checklist loads says so");
    run.context.testUI.setRows([row, loose, elsewhere]); run.context.testUI.render();
    run.context.testUI.goToFound({item_id: "item", kit_id: "kit-a", item_requirement_id: null});
    assert.equal(run.document.activeElement && run.document.activeElement.dataset.itemKey, "item|kit-a",
      "choosing a kit item's result focuses that item's row");
    assert.equal(status.textContent, "", "a successful move leaves no message");
    run.context.testUI.goToFound({item_id: "loose", kit_id: null, item_requirement_id: "req-2"});
    assert.equal(run.document.activeElement && run.document.activeElement.dataset.itemKey, "loose||rreq-2",
      "a loose item kept in two places moves to the place chosen, in its own area");
    run.context.testUI.goToFound({item_id: "absent", kit_id: null, item_requirement_id: null});
    assert.equal(status.textContent, "That item is not on this inspection's checklist.",
      "an item the session's checklist does not have is explained");
    // The same choice again is announced again: the sentence is cleared, then set after a pause.
    const waiting = run.timers.length;
    run.context.testUI.goToFound({item_id: "absent", kit_id: null, item_requirement_id: null});
    assert.equal(status.textContent, "", "a repeated message is cleared first");
    run.timers.slice(waiting).forEach(fn => fn());
    assert.equal(status.textContent, "That item is not on this inspection's checklist.", "and then set again");
    // A loose item's row without an item requirement (an older line row) still matches.
    const older = {...row, item_id: "older", item_label: "Synthetic older", kit_id: null, kit_label: null, item_requirement_id: null};
    run.context.testUI.setRows([row, older]); run.context.testUI.render();
    run.context.testUI.goToFound({item_id: "older", kit_id: null, item_requirement_id: "req-9"});
    assert.equal(run.document.activeElement && run.document.activeElement.dataset.itemKey, "older|",
      "a loose item falls back to its row without an item requirement");
    // The session's checklist is pinned to when it opened; the search reads the layout now. A
    // result moves only to a row at the same place (the same compartment or system revision).
    run.context.testUI.setRows([row, loose, elsewhere]); run.context.testUI.render();
    run.context.testUI.goToFound({item_id: "loose", kit_id: null, item_requirement_id: "req-2", place_id: "compartment-b", place: "Rear cabinet"});
    assert.equal(run.document.activeElement && run.document.activeElement.dataset.itemKey, "loose||rreq-2",
      "a result at the row's own place moves there");
    assert.equal(status.textContent, "", "a move to the same place leaves no message");
    const before = run.document.activeElement;
    // A loose item moved after the session opened: its requirement keeps its identity (CHK-11),
    // but the session's row is at the old place, so it is not focused and the person is told.
    run.context.testUI.goToFound({item_id: "loose", kit_id: null, item_requirement_id: "req-1", place_id: "compartment-c", place: "Front cabinet"});
    assert.equal(run.document.activeElement, before, "the old place is not focused for a moved loose item");
    assert.equal(status.textContent,
      "This inspection's checklist lists that item in Driver-side exterior compartment, as the vehicle was when the inspection started. The vehicle's layout now has it in Front cabinet.",
      "a moved loose item names where this checklist lists it and where it is now");
    // A kit instance moved after the session opened: the same, for its contents.
    run.context.testUI.goToFound({item_id: "item", kit_id: "kit-a", item_requirement_id: null, place_id: "compartment-z", place: "Rear cabinet"});
    assert.equal(run.document.activeElement, before, "the old place is not focused for a moved kit");
    assert.equal(status.textContent,
      "This inspection's checklist lists that item in Driver-side exterior compartment, as the vehicle was when the inspection started. The vehicle's layout now has it in Rear cabinet.",
      "a moved kit's item names where this checklist lists it and where it is now");
    // A place renamed, reordered or retired since the session opened has a new revision id, but
    // it is the same place: the result lists every revision of it, and the pinned row is focused.
    run.context.testUI.goToFound({item_id: "loose", kit_id: null, item_requirement_id: "req-1", place_id: "compartment-a2", place_ids: ["compartment-a", "compartment-a2"], place: "Driver side compartment"});
    assert.equal(run.document.activeElement && run.document.activeElement.dataset.itemKey, "loose||rreq-1",
      "a place revised (not moved) since the session opened still moves to the pinned row");
    assert.equal(status.textContent, "", "a revised place is not reported as a move");
    // Not placed matches Not placed (no place id on either side).
    const unplaced = {...loose, item_id: "unplaced", item_label: "Synthetic unplaced", item_requirement_id: "req-3", compartment_id: null, compartment_label: null, not_placed: true};
    run.context.testUI.setRows([row, unplaced]); run.context.testUI.render();
    run.context.testUI.goToFound({item_id: "unplaced", kit_id: null, item_requirement_id: "req-3", place_id: null, place: "Not placed"});
    assert.equal(run.document.activeElement && run.document.activeElement.dataset.itemKey, "unplaced||rreq-3",
      "a Not placed result moves to the Not placed row");
    const filtered = checklist("OPEN", {needs_attention_only: true});
    filtered.context.testUI.setRows([row]); filtered.context.testUI.render();
    filtered.context.testUI.goToFound({item_id: "loose", kit_id: null, item_requirement_id: "req-1"});
    assert.equal(filtered.get("find-item-status").textContent,
      "That item is not shown. ‘Needs attention only’ may be hiding it, or it may not be on this inspection's checklist. Turn that filter off to check.",
      "with the attention filter on, a missing row names both possible reasons");
  }
  {
    const run = checklist(), other = {...row, item_id: "other-item", item_label: "Synthetic other"};
    run.context.testUI.setRows([row, other]); run.context.testUI.render();
    const invokingRow = run.elements.items.children.find(child => child.dataset.itemKey === "item|kit-a");
    findAction(invokingRow, "failed").fire("click");
    response(run.requests[0], 200, {status: "OK", suggestions: []}); await tick();
    run.context.testUI.setRows([row, {...other, item_label: "Updated synthetic other"}]); run.context.testUI.render();
    assert.equal(run.elements.items.children.find(child => child.dataset.itemKey === "item|kit-a"), invokingRow,
      "a live render keeps the existing item's dialog invoker attached");
    assert(run.elements.items.children.some(child => child.textContent.includes("Updated synthetic other")),
      "a live render still refreshes other checklist items while the dialog is open");
    run.get("outcome-cancel").fire("click");
    flushFrames(run);
    assert.equal(run.elements.items.children.find(child => child.dataset.itemKey === "item|kit-a"), invokingRow,
      "closing the dialog keeps the focused invoker row attached while reconciling it");
  }
  {
    const run = checklist();
    run.context.testUI.setRows([row]); run.context.testUI.render();
    findAction(run.elements.items.children[0], "failed").fire("click");
    response(run.requests[0], 200, {status: "OK", suggestions: []}); await tick();
    run.context.testUI.setRows([]); run.context.testUI.render();
    const escape = run.get("outcome-dialog").fire("keydown", {key: "Escape"});
    assert.equal(escape.defaultPrevented, true, "Escape is handled by the dialog's managed close path");
    flushFrames(run);
    assert.equal(run.get("outcome-dialog").open, false, "Escape closes the outcome dialog through its cancel handler");
    assert.equal(run.document.activeElement, run.get("session-message"), "Escape focuses the visible explanation if the item disappeared");
    run.document.activeElement = null;
    run.context.testUI.setRows([row]); run.context.testUI.render();
    assert.equal(run.document.activeElement, null, "a later live render does not reuse Escape's cancelled focus intent");
  }
  {
    const run = checklist();
    run.context.testUI.setRows([row]); run.context.testUI.render();
    findAction(run.elements.items.children[0], "failed").fire("click");
    response(run.requests[0], 200, {status: "OK", suggestions: []}); await tick();
    run.context.testUI.setRows([]); run.context.testUI.render();
    newReport(run);
    run.get("outcome-form").fire("submit"); flushFrames(run);
    assert.equal(run.get("outcome-dialog").open, false, "submitting for a removed item closes the stale dialog");
    assert.equal(run.get("session-message").textContent, "This item is no longer on the checklist. Refresh and try again.",
      "the reason is announced outside the closed dialog");
    assert.equal(run.posts().length, 0, "a removed item does not submit a check");
    assert.equal(run.document.activeElement, run.get("session-message"), "focus moves to the visible explanation after the item is removed");
  }
  {
    const run = checklist(), rows = Array.from({length: 8}, (_, index) => ({...row, item_id: "item-" + index, item_label: "Synthetic item " + index, obligation_state: "DUE"}));
    run.context.testUI.setRows(rows); run.context.testUI.render();
    run.window.scrollY = 500; run.window.simulateListJump = true;
    const target = run.elements.items.children[5], pass = findAction(target, "pass"); pass.focus();
    const refreshedRows = rows.map((value, index) => index === 5 ? {...value, latest_check_id: "visible-pass-check"} : value);
    run.context.testUI.setRows(refreshedRows); run.context.testUI.render();
    run.document.activeElement.fire("click");
    assert.equal(run.posts()[0].body.basis_check_id, "visible-pass-check",
      "Pass uses the latest check on the focused item after its in-place refresh");
    assert.equal(run.window.scrollY, 500, "pending render keeps the active checklist item in place");
    assert.equal(run.document.activeElement.dataset.action, "pass", "pending save keeps focus on the same named action");
    assert.equal(run.document.activeElement.getAttribute("aria-disabled"), null, "pending state does not announce the focused action as unavailable");
    run.document.activeElement.fire("click");
    assert.equal(run.posts().length, 1, "activating a pending Pass action does not send a duplicate save");
    const focusedPass = run.document.activeElement;
    const focusChangesBeforePassAck = run.focusHistory.length;
    response(run.posts()[0], 201, {status: "COMMITTED", result: {check_id: "pass-check", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
    assert.equal(run.window.scrollY, 500, "acknowledged render keeps the active checklist item in place");
    assert.equal(run.frames.length, 0, "an acknowledged save needs no deferred focus move");
    assert.equal(run.document.activeElement, focusedPass, "acknowledged render keeps the same focused action node attached");
    assert.ok(run.document.activeElement.getAttribute("aria-label").includes("recorded result: Pass"),
      "the focused Pass action's updated name includes the result: " + run.document.activeElement.getAttribute("aria-label"));
    assert.equal(run.focusHistory.length, focusChangesBeforePassAck, "Pass acknowledgement does not move focus");
    assert.deepEqual(run.window.cyaShell.toasts.at(-1), {text: "Saved: Pass for Synthetic item 5 (Airway response kit A).", announce: true});
    run.context.testUI.setRows(rows.slice()); run.context.testUI.render();
    assert.equal(run.document.activeElement.dataset.action, "pass", "the follow-up live row refresh keeps the focused action connected");
    const fail = findAction(run.elements.items.children[6], "failed"); fail.fire("click");
    response(run.requests[1], 200, {status: "OK", suggestions: []}); await tick();
    run.context.testUI.setRows(rows.map((value, index) => index === 6 ? {...value, latest_check_id: "colleague-check"} : value)); run.context.testUI.render();
    assert.equal(run.document.activeElement, run.get("outcome-form").fields.outcome_explanation, "a live rerender keeps focus inside the open deficiency dialog");
    newReport(run); run.get("outcome-form").fire("submit");
    assert.equal(run.posts().length, 2, "Fail sends immediately without waiting for the dialog close animation");
    assert.equal(run.posts()[1].body.basis_check_id, rows[6].latest_check_id,
      "Fail uses the check shown when its outcome dialog opened, despite a newer background row");
    assert.equal(run.get("outcome-dialog").open, true, "Fail keeps the dialog present through the focus return");
    assert.equal(run.document.activeElement.dataset.action, "failed", "Fail returns focus before the dialog closes");
    assertFocusTreeRestored(run, run.document.activeElement, "Fail focus return");
    flushOneFrame(run);
    assert.equal(run.get("outcome-dialog").open, true, "Fail keeps the dialog in the tree while focus settles");
    assertFocusTreeRestored(run, run.document.activeElement, "Fail focus retention during close delay");
    flushFrames(run);
    assert.equal(run.get("outcome-dialog").open, false, "Fail closes after the screen-reader settling delay");
    const failed = run.posts()[1]; assert.equal(failed.body.outcome, "FAILED"); assert.equal(failed.body.deficiency.create.summary, "Synthetic failure");
    assert.equal(run.window.scrollY, 500, "deficiency submission keeps the failed item in place");
    assert.equal(run.document.activeElement.dataset.action, "failed", "dialog submission keeps focus on the named Fail action while saving");
    assert.equal(run.focusHistory.at(-1).to, "failed",
      "the outcome dialog returns focus directly to its original Fail action");
    run.document.activeElement.fire("click");
    assert.equal(run.posts().length, 2, "activating a pending Fail action does not send a duplicate save");
    const focusedFail = run.document.activeElement;
    const focusChangesBeforeFailAck = run.focusHistory.length;
    response(failed, 201, {status: "COMMITTED", result: {check_id: "fail-check", outcome: "FAILED", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
    assert.equal(run.window.scrollY, 500, "failed check acknowledgement keeps the item in place");
    assert.equal(run.frames.length, 0, "an acknowledged Fail needs no deferred focus move");
    assert.equal(run.document.activeElement, focusedFail, "failed check acknowledgement keeps the same focused action node attached");
    assert.ok(run.document.activeElement.getAttribute("aria-label").includes("recorded result: Fail"), "the focused Fail action's updated name includes the result");
    assert.equal(run.focusHistory.length, focusChangesBeforeFailAck, "Fail acknowledgement does not move focus");
    assert.deepEqual(run.window.cyaShell.toasts.at(-1), {text: "Saved: Fail for Synthetic item 6 (Airway response kit A).", announce: true});
    assert.ok(run.focusHistory.every(change => change.to && !["body", "items", "li"].includes(change.to)),
      "Pass and Fail never park focus on the list, a row, or the document");
    run.context.testUI.setRows(rows.slice()); run.context.testUI.render();
    assert.equal(run.document.activeElement.dataset.action, "failed", "the follow-up live row refresh keeps the Fail action focused");
    run.context.testUI.setRows(rows.slice(0, 5)); run.context.testUI.render();
    assert.equal(run.document.activeElement, run.get("session-message"), "if a live update removes the active row, focus moves to the status message");
    assert.equal(run.elements.items.children[4].getBoundingClientRect().top, 100, "removed active row keeps the nearest visible row in place");
  }
  {
    const run = checklist(), item = () => run.elements.items.children[0];
    run.context.testUI.setRows([{...row, obligation_state: "DUE", due_at: "2026-06-01T06:00:00Z"}]); run.context.testUI.render();
    findAction(item(), "unable_to_inspect").fire("click");
    response(run.requests[0], 200, {status: "OK", suggestions: []}); await tick();
    newReport(run);
    run.get("outcome-form").fields.outcome_explanation.value = "Synthetic access restriction.";
    run.get("outcome-form").fire("submit");
    assert.equal(run.posts().length, 1, "Unable sends immediately without waiting for the dialog close animation");
    assert.equal(run.get("outcome-dialog").open, true, "Unable keeps the dialog present through the focus return");
    assert.equal(run.document.activeElement.dataset.action, "unable_to_inspect", "Unable returns focus before the dialog closes");
    assertFocusTreeRestored(run, run.document.activeElement, "Unable focus return");
    flushOneFrame(run);
    assert.equal(run.get("outcome-dialog").open, true, "Unable keeps the dialog in the tree while focus settles");
    assertFocusTreeRestored(run, run.document.activeElement, "Unable focus retention during close delay");
    flushFrames(run);
    assert.equal(run.get("outcome-dialog").open, false, "Unable closes after the screen-reader settling delay");
    const unable = run.posts()[0]; assert.equal(unable.body.outcome, "UNABLE_TO_INSPECT");
    assert.equal(run.document.activeElement.dataset.action, "unable_to_inspect", "Unable submission keeps its named action focused while saving");
    assert.equal(run.focusHistory.at(-1).to, "unable_to_inspect",
      "the outcome dialog returns focus directly to its original Unable action");
    run.document.activeElement.fire("click");
    assert.equal(run.posts().length, 1, "activating a pending Unable action does not send a duplicate save");
    const focusedUnable = run.document.activeElement;
    const focusChangesBeforeUnableAck = run.focusHistory.length;
    response(unable, 201, {status: "COMMITTED", result: {check_id: "unable-check", outcome: "UNABLE_TO_INSPECT", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
    assert.equal(run.document.activeElement, focusedUnable, "Unable acknowledgement keeps the same focused action node attached");
    assert.ok(run.document.activeElement.getAttribute("aria-label").includes("recorded result: Unable to inspect"),
      "the focused Unable action's updated name includes the result: " + run.document.activeElement.getAttribute("aria-label"));
    assert.equal(run.focusHistory.length, focusChangesBeforeUnableAck, "Unable acknowledgement does not move focus");
    assert.deepEqual(run.window.cyaShell.toasts.at(-1), {text: "Saved: Unable to inspect for Portable suction unit (Airway response kit A).", announce: true});
    run.context.testUI.setRows([{...row, due_at: "2026-06-01T06:00:00Z", latest_check_id: "unable-check", latest_check_outcome: "UNABLE_TO_INSPECT",
      latest_check_at: "2026-06-01T00:00:00Z", obligation_state: "DUE"}]);
    run.context.testUI.render();
    assert.equal(run.document.activeElement, focusedUnable, "a live row update keeps focus on the Unable action");
    assert.ok(run.document.activeElement.getAttribute("aria-label").includes("recorded result: Unable to inspect"),
      "the Unable name remains current once the live row reports the saved check");
    assert.ok(run.focusHistory.every(change => change.to && !["body", "items", "li"].includes(change.to)),
      "Unable never parks focus on the list, a row, or the document");
  }
  {
    // Issue #140 (owner decision): the button matching the current window's recorded result is
    // marked with a check mark and named as recorded; issue 87: a saved Fail is never shown as Pass.
    const run = checklist(), open = {...row, obligation_state: "DUE", due_at: "2026-06-01T06:00:00Z"}, item = () => run.elements.items.children[0];
    run.context.testUI.setRows([open]); run.context.testUI.render();
    assert.deepEqual(marked(item()), [], "nothing is marked while the window has no result");
    findAction(item(), "failed").fire("click");
    response(run.requests[0], 200, {status: "OK", suggestions: []}); await tick();
    newReport(run); run.get("outcome-form").fire("submit"); flushFrames(run);
    const posted = run.posts()[0];
    assert.equal(posted.body.outcome, "FAILED"); assert.equal(posted.body.deficiency.create.summary, "Synthetic failure");
    assert.equal(findClass(item(), "save-state").textContent, "⌛Saving…", "pending is said in words, not as a result");
    assert(!findClass(item(), "save-state").className.includes("visually-hidden"), "Saving… stays visible");
    response(posted, 201, {status: "COMMITTED", result: {check_id: "mine", outcome: "FAILED", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
    let saved = findClass(item(), "save-state");
    assert(saved.className.includes("save-state-saved")); assert(saved.textContent.startsWith("✓Saved: Fail."), saved.textContent);
    assert(saved.className.includes("visually-hidden"), "the Saved line is readable but not shown; the button shows the result");
    // Issue #194: the shell's toast announces the save once; the rebuilt line is not a second live region.
    assert.equal(saved.getAttribute("role"), null);
    assert.deepEqual(run.window.cyaShell.toasts, [{text: "Saved: Fail for Portable suction unit (Airway response kit A).", announce: true}]);
    assert(findAction(item(), "failed").children[0].className.includes("outcome-mark-new"), "the fresh check mark pops once");
    assert.deepEqual(marked(item()), ["failed"], "the acknowledged Fail is marked on its button");
    const fail = findAction(item(), "failed");
    assert.equal(fail.textContent, "✓ Fail"); assert.equal(fail.children[0].getAttribute("aria-hidden"), "true");
    assert.equal(fail.getAttribute("aria-label"), "Record Fail for Portable suction unit (Airway response kit A) (recorded result: Fail)");
    assert.equal(fail.dataset.recorded, "FAILED");
    let pass = findAction(item(), "pass");
    assert.equal(pass.textContent, "Pass"); assert.equal(pass.disabled, false, "Pass stays available as a distinct next action");
    assert.equal(fail.disabled, false, "a marked result stays an action");
    run.context.testUI.setRows([{...open, obligation_state: "SATISFIED", obligation_outcome: "FAILED", obligation_completed_at: "2026-06-01T00:00:00Z", latest_check_id: "mine", latest_check_outcome: "FAILED", latest_check_at: "2026-06-01T00:00:00Z"}]);
    run.context.testUI.render();
    const pill = findClass(item(), "window-status");
    assert(pill, "the current window state keeps its own compact indicator"); assert.equal(pill.textContent, "Failed");
    assert.equal(pill.getAttribute("aria-label"), "Current-window state: Failed");
    assert.deepEqual(marked(item()), ["failed"], "after reload the server's recorded Fail stays marked");
    run.context.testUI.setRows([{...open, obligation_state: "DUE", latest_check_id: "other", latest_check_outcome: "PASSED", latest_check_at: "2026-06-01T00:05:00Z"}]);
    run.context.testUI.render();
    assert.deepEqual(marked(item()), [], "a newer check by someone else, in a window still due, marks nothing");
    run.context.testUI.setRows([{...open, obligation_state: "DUE", due_at: "2026-06-02T06:00:00Z", latest_check_id: "mine", latest_check_outcome: "FAILED"}]);
    run.context.testUI.render();
    assert.deepEqual(marked(item()), [], "a new window does not mark the previous window's Fail");
  }
  {
    // Review of PR #93: after an earlier Pass satisfied the window, the newest check (Fail) is the one marked.
    const run = checklist(), item = () => run.elements.items.children.find(child => child.dataset.itemKey);
    const passed = {...row, obligation_state: "SATISFIED", obligation_outcome: "PASSED", obligation_completed_at: "2026-06-01T00:00:00Z", due_at: "2026-06-01T06:00:00Z"};
    run.context.testUI.setRows([passed]); run.context.testUI.render();
    assert.deepEqual(marked(item()), ["pass"], "a window satisfied by Pass marks Pass");
    findAction(item(), "failed").fire("click");
    response(run.requests[0], 200, {status: "OK", suggestions: []}); await tick();
    newReport(run); run.get("outcome-form").fire("submit"); flushFrames(run);
    response(run.posts()[0], 201, {status: "COMMITTED", result: {check_id: "mine", outcome: "FAILED", server_recorded_at: "2026-06-01T05:40:00Z"}}); await tick();
    assert(findClass(item(), "save-state").textContent.startsWith("✓Saved: Fail."));
    assert.deepEqual(marked(item()), ["failed"], "immediately after the acknowledged Fail, Fail (not Pass) is marked");
    run.context.testUI.setRows([{...passed, latest_check_id: "mine", latest_check_outcome: "FAILED", latest_check_at: "2026-06-01T05:40:00Z"}]); run.context.testUI.render();
    assert.deepEqual(marked(item()), ["failed"], "after refresh (still satisfied by the earlier Pass), the newest Fail is marked");
    const fresh = checklist(), freshItem = () => fresh.elements.items.children[0];
    fresh.context.testUI.setRows([{...passed, latest_check_id: "theirs", latest_check_outcome: "FAILED", latest_check_at: "2026-06-01T05:00:00Z"}]); fresh.context.testUI.render();
    assert.deepEqual(marked(freshItem()), ["failed"], "another viewer of the same server state sees the same mark");
    fresh.context.testUI.setRows([{...passed, latest_check_id: "later", latest_check_outcome: "PASSED", latest_check_at: "2026-06-01T05:10:00Z"}]); fresh.context.testUI.render();
    assert.deepEqual(marked(freshItem()), ["pass"], "a newer Pass is marked");
    for (const [state, outcome] of [["SATISFIED", "SUPERVISOR_COMPLETED"], ["SUSPENDED", "FAILED"], ["EXEMPT", "PASSED"], ["WAIVED", "PASSED"]]) {
      fresh.context.testUI.setRows([{...passed, obligation_state: state, obligation_outcome: outcome, latest_check_outcome: outcome}]); fresh.context.testUI.render();
      assert.deepEqual(marked(freshItem()), [], `${state}/${outcome} marks no button`);
    }
    fresh.context.testUI.setRows([{...passed, latest_check_id: "x", latest_check_outcome: "UNABLE_TO_INSPECT", latest_check_at: "2026-06-01T05:20:00Z"}]); fresh.context.testUI.render();
    assert.deepEqual(marked(freshItem()), ["unable_to_inspect"], "a recorded Unable to inspect is marked");
    // Review of PR #141: the satisfying outcome and the newest check are separate fields.
    fresh.context.testUI.setRows([{...passed, obligation_outcome: "SUPERVISOR_COMPLETED", obligation_completed_at: "2026-06-01T05:30:00Z",
      latest_check_id: "unable", latest_check_outcome: "UNABLE_TO_INSPECT", latest_check_at: "2026-06-01T05:00:00Z"}]); fresh.context.testUI.render();
    assert.deepEqual(marked(freshItem()), [], "a supervisor completion after an Unable check marks nothing");
    fresh.context.testUI.setRows([{...passed, obligation_outcome: "PASSED", obligation_completed_at: "2026-06-01T05:00:00Z",
      latest_check_id: "older", latest_check_outcome: "FAILED", latest_check_at: "2026-05-31T05:00:00Z"}]); fresh.context.testUI.render();
    assert.deepEqual(marked(freshItem()), ["pass"], "a newest check older than the satisfaction (an earlier window) is not shown; the satisfying Pass is");
    fresh.context.testUI.setRows([{...passed, obligation_outcome: "FAILED", obligation_completed_at: "2026-06-01T05:00:00Z",
      latest_check_id: "older", latest_check_outcome: "PASSED", latest_check_at: null}]); fresh.context.testUI.render();
    assert.deepEqual(marked(freshItem()), ["failed"], "without the newest check's time, the satisfying outcome is shown");
    fresh.context.testUI.setRows([{...passed, obligation_outcome: "NOT_APPLICABLE", obligation_completed_at: "2026-06-01T05:00:00Z",
      latest_check_id: "na", latest_check_outcome: "NOT_APPLICABLE", latest_check_at: "2026-06-01T05:00:00Z"}]); fresh.context.testUI.render();
    assert.deepEqual(marked(freshItem()), [], "Not applicable has no outcome button, so nothing is marked");
  }
  {
    // Issue #235 B3: a row with no current window marks nothing, even right after this person's tap.
    for (const state of [null, "UPCOMING"]) {
      const run = checklist(), item = () => run.elements.items.children[0];
      run.context.testUI.setRows([{...row, obligation_state: state, latest_check_id: null, latest_check_outcome: null}]); run.context.testUI.render();
      findAction(item(), "pass").fire("click");
      response(run.posts()[0], 201, {status: "COMMITTED", result: {check_id: "mine", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
      assert(findClass(item(), "save-state").textContent.startsWith("✓Saved: Pass."), `${state}: the save is still reported`);
      assert.deepEqual(marked(item()), [], `${state}: no window, so no recorded mark`);
    }
  }
  {
    // Issue #235 B1: the item list is not a live region; the toast is the one announcement.
    const session = fs.readFileSync(path.join(root, "cya/inspections/templates/inspections/session.html"), "utf8");
    assert.match(session, /<ol id="items" class="items"><\/ol>/);
  }
  {
    // Issue #235 B2: resuming a saved compartment position focuses the saved item.
    const saved = {version: 1, mode: "COMPARTMENTS", groupKey: "compartment:compartment-a", anchorKey: "item|kit-a"};
    const run = checklist("OPEN", {saved_navigation: saved});
    const group = {key: "compartment:compartment-a", label: "Driver-side exterior compartment", total: 1, checked: 0, due: 1, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0};
    run.context.testUI.setRows([{...row, obligation_state: "DUE"}]); run.context.testUI.setGroups([group]); run.context.testUI.render();
    assert.equal(run.document.activeElement && run.document.activeElement.dataset.itemKey, "item|kit-a", "the restored item has focus");
    run.context.testUI.render();
    assert.equal(run.document.activeElement.dataset.itemKey, "item|kit-a", "a later render does not move focus again");
  }
  {
    // Issue #235 B2: with no saved item, the restored area's heading takes focus.
    const saved = {version: 1, mode: "COMPARTMENTS", groupKey: "compartment:compartment-a", anchorKey: null};
    const run = checklist("OPEN", {saved_navigation: saved});
    const group = {key: "compartment:compartment-a", label: "Driver-side exterior compartment", total: 1, checked: 0, due: 1, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0};
    run.context.testUI.setRows([{...row, obligation_state: "DUE"}]); run.context.testUI.setGroups([group]); run.context.testUI.render();
    assert.equal(run.document.activeElement, run.get("area-heading"), "the restored area heading has focus");
  }
  {
    // The server's outcome is shown, not the tap's guess: a count that does not match is a saved Fail.
    const run = checklist(), item = () => run.elements.items.children[0];
    const count = {...row, kind: "QUANTITY", expected_quantity: 6, obligation_state: "DUE"};
    run.context.testUI.setRows([count]); run.context.testUI.render();
    run.context.testUI.startCheck(count, 3);
    assert.equal(run.posts()[0].body.quantity, 3); assert(!("outcome" in run.posts()[0].body), "a count is sent without an outcome");
    response(run.posts()[0], 201, {status: "COMMITTED", result: {check_id: "mine", outcome: "FAILED", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
    assert(findClass(item(), "save-state").textContent.startsWith("✓Saved: Fail."));
    assert.deepEqual(marked(item()), ["failed"], "a count the server derived as Fail marks Fail, not Record count");
  }
  {
    // A saved Pass is marked on Pass; another person's later Fail wins on reload.
    const run = checklist(), open = {...row, obligation_state: "DUE"}, item = () => run.elements.items.children[0];
    run.context.testUI.setRows([open]); run.context.testUI.render();
    findAction(item(), "pass").fire("click");
    response(run.posts()[0], 201, {status: "COMMITTED", result: {check_id: "mine", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
    assert(findClass(item(), "save-state").textContent.startsWith("✓Saved: Pass."));
    assert.deepEqual(marked(item()), ["pass"], "the acknowledged Pass is marked on Pass");
    assert.equal(findAction(item(), "pass").textContent, "✓ Pass");
    // Review of PR #141: a row that has meanwhile become one of these states marks nothing,
    // even before the reloaded row carries this person's check.
    for (const [state, outcome] of [["SATISFIED", "SUPERVISOR_COMPLETED"], ["SUSPENDED", null], ["EXEMPT", null], ["WAIVED", null]]) {
      run.context.testUI.setRows([{...open, obligation_state: state, obligation_outcome: outcome, latest_check_id: "older", latest_check_at: "2026-05-31T23:00:00Z"}]);
      run.context.testUI.render();
      assert.deepEqual(marked(item()), [], `${state}/${outcome} marks nothing despite the unreloaded saved tap`);
    }
    run.context.testUI.setRows([open]); run.context.testUI.render();
    assert.deepEqual(marked(item()), ["pass"], "back to a due row, the unreloaded saved tap is marked again");
    run.context.testUI.setRows([{...open, obligation_state: "SATISFIED", obligation_outcome: "FAILED", obligation_completed_at: "2026-06-01T00:01:00Z", latest_check_id: "theirs", latest_check_outcome: "FAILED", latest_check_at: "2026-06-01T00:01:00Z"}]);
    run.context.testUI.render();
    assert.deepEqual(marked(item()), ["failed"], "the server's newer recorded Fail outranks this page's earlier saved Pass");
  }
  {
    // A display-zone failure must not make the checklist unusable, and it never shows UTC (TIME-6).
    const run = checklist(), item = () => run.elements.items.children[0], warnings = [];
    run.window.console = {error: (message) => warnings.push(message)};
    run.window.CyaTimezones.formatUtc = () => { throw new Error("synthetic timezone failure"); };
    run.context.testUI.setRows([row]); run.context.testUI.render(); run.context.testUI.render();
    assert.equal(run.elements.items.children.length, 1);
    assert(findClass(item(), "last-check").textContent.includes("(time can't be shown; reload the page)"), findClass(item(), "last-check").textContent);
    assert(!findClass(item(), "last-check").textContent.includes("UTC"), findClass(item(), "last-check").textContent);
    assert.deepEqual(warnings, ["Agency time zone display is unavailable; times are not shown."]);
    const missingHelper = checklist();
    delete missingHelper.window.CyaTimezones;
    missingHelper.context.testUI.setRows([row]); missingHelper.context.testUI.render();
    assert.equal(missingHelper.elements.items.children.length, 1, "missing shared formatter hid the checklist row");
  }
  {
    // Out-of-date browser rules (TIME-6, #482): no time, no reload advice, and no second warning
    // here; the shared script warns once itself.
    const run = checklist(), item = () => run.elements.items.children[0], errors = [];
    run.window.console = {error: (message) => errors.push(message)};
    run.window.CyaTimezones.formatUtc = () => {
      const error = new Error("synthetic rules out of step"); error.outOfStep = true; throw error;
    };
    run.context.testUI.setRows([row]); run.context.testUI.render();
    const text = findClass(item(), "last-check").textContent;
    assert(text.includes("(time can't be shown in this browser)"), text);
    assert(!text.includes("reload"), text);
    assert.deepEqual(errors, []);
  }
  {
    // Issue 104: window status, latest recorded result and deficiency lifecycle remain separate.
    const run = checklist(), item = () => run.elements.items.children[0];
    const dueFail = {...row, obligation_state: "DUE", obligation_outcome: null, item_attention: "ATTENTION",
      latest_check_id: "failed-check", latest_check_outcome: "FAILED", latest_check_by: "Synthetic EMT",
      latest_check_at: "2026-06-01T00:00:00Z", deficiencies: [{id: "def-open", severity_label: "High", status: "OPEN", summary: "Synthetic brake issue"}]};
    run.context.testUI.setRows([dueFail]); run.context.testUI.render();
    assert.equal(findClass(item(), "window-status").textContent, "Due");
    assert(findClass(item(), "last-check").textContent.includes("Latest recorded check: Fail by Synthetic EMT"));
    assert(findClass(item(), "known-deficiency").textContent.includes("Problem status: Open. Severity: High."));
    assert.equal(findClass(item(), "pill-needs-attention"), null, "the open deficiency supplies the attention cue without a duplicate badge");
    run.context.testUI.setRows([{...dueFail, deficiencies: []}]); run.context.testUI.render();
    // Issue 194: "Needs attention" is the amber chip; red pill-attention is kept for failed and overdue counts.
    assert.equal(findClass(item(), "pill-needs-attention").textContent, "⚠ Needs attention");
    assert.equal(findClass(item(), "pill-attention"), null, "needs attention is not drawn with the red failed/overdue chip");
    run.context.testUI.setRows([dueFail]); run.context.testUI.render();
    assert.deepEqual(marked(item()), [], "a Fail from a window that is due again marks no button");

    const passedWithOpenDeficiency = {...dueFail, obligation_state: "SATISFIED", obligation_outcome: "PASSED",
      obligation_completed_at: "2026-06-01T00:00:00Z", latest_check_id: "passed-check", latest_check_outcome: "PASSED"};
    run.context.testUI.setRows([passedWithOpenDeficiency]); run.context.testUI.render();
    assert.equal(findClass(item(), "window-status").textContent, "Passed");
    assert(findClass(item(), "last-check").textContent.includes("Latest recorded check: Pass"));
    assert(findClass(item(), "known-deficiency").textContent.includes("Problem status: Open"), "a passing check does not hide an open deficiency");
    assert.deepEqual(marked(item()), ["pass"], "a Pass that satisfied the window is marked, alongside the open deficiency");

    const newWindow = {...row, obligation_state: "DUE", obligation_outcome: null,
      latest_check_id: "prior-check", latest_check_outcome: "PASSED", deficiencies: []};
    run.context.testUI.setRows([newWindow]); run.context.testUI.render();
    assert.equal(findClass(item(), "window-status").textContent, "Due");
    assert(findClass(item(), "last-check").textContent.includes("Latest recorded check: Pass"));
    assert.deepEqual(marked(item()), [], "a prior-window Pass does not mark the new window");

    const unable = {...newWindow, obligation_state: "SATISFIED", obligation_outcome: "FAILED", obligation_completed_at: "2026-05-31T23:00:00Z", latest_check_outcome: "UNABLE_TO_INSPECT"};
    run.context.testUI.setRows([unable]); run.context.testUI.render();
    assert(findClass(item(), "last-check").textContent.includes("Latest recorded check: Unable to inspect"));
    assert.deepEqual(marked(item()), ["unable_to_inspect"], "the newest check, Unable to inspect, is the one marked");
    assert(outcomeButtons(item()).every(button => !isPrimary(button)), "a marked result never uses the primary-action style");

    run.context.testUI.setRows([{...row, obligation_state: null, obligation_outcome: null, latest_check_id: null, deficiencies: []}]); run.context.testUI.render();
    assert.equal(findClass(item(), "window-status").textContent, "No check is currently required");
  }
  {
    const run = checklist(), item = () => run.elements.items.children.find(child => child.dataset.itemKey);
    const title = () => findClass(item(), "item-head").children.find(child => child.type === "h3");
    run.context.testUI.setRows([row]); run.context.testUI.render();
    run.context.testUI.setLayout("COMPARTMENTS");
    run.context.testUI.selectGroup("compartment:compartment-a", {key: "compartment:compartment-a", label: row.compartment_label});
    assert.equal(findClass(item(), "item-location"), null, "compartment context is shown once in the group heading");
    assert(!title().textContent.includes("Airway response kit A"), "kit identity is not repeated on each item card");
    assert(findClass(item(), "instructions").textContent.includes("powers on"), "configured check criteria remain visible");
    run.context.testUI.setLayout("FLAT");
    assert.equal(findClass(item(), "item-location").textContent, "Driver-side exterior compartment", "flat view keeps item location context");
    assert(title().textContent.includes("Airway response kit A"), "flat view keeps kit instance identity");
  }
  for (const outcome of ["unconfirmed", "rejected"]) {
    // Not-saved and unconfirmed Fail attempts stay distinct from a saved Fail, in words and icon.
    const run = checklist(), item = () => run.elements.items.children[0];
    run.context.testUI.setRows([{...row, obligation_state: "DUE"}]); run.context.testUI.render();
    findAction(item(), "failed").fire("click");
    response(run.requests[0], 200, {status: "OK", suggestions: []}); await tick();
    newReport(run); run.get("outcome-form").fire("submit"); flushFrames(run);
    if (outcome === "unconfirmed") run.posts()[0].reject(new Error("synthetic lost response"));
    else response(run.posts()[0], 400, {status: "REJECTED", code: "INVALID_OUTCOME"});
    await tick();
    const state = findClass(item(), "save-state");
    assert(state.className.includes(outcome === "unconfirmed" ? "save-state-unconfirmed" : "save-state-failed"));
    assert(state.textContent.startsWith(outcome === "unconfirmed" ? "?Unconfirmed" : "✕Not saved"), state.textContent);
    assert(!state.textContent.includes("Saved"), "an unsaved Fail is never called saved");
    // Issue #317: the rebuilt indicator is not announced, so the outcome is said once as an alert.
    assert.deepEqual(run.window.cyaShell.alerts, [outcome === "unconfirmed" ?
      "Unconfirmed: Fail for Portable suction unit (Airway response kit A) may or may not have been recorded. Use its Retry button, not a new tap." :
      "Not saved: Fail for Portable suction unit (Airway response kit A). That result is not allowed for this item."]);
    assert.equal(run.window.cyaShell.toasts.length, 0, "an unsaved Fail is never toasted as saved");
  }
  {
    // Issue #881 review: an unconfirmed save stays reachable after another crew member's Pass
    // removes the row from Needs attention only.
    const run = checklist("OPEN", {needs_attention_only: true});
    const due = {...row, obligation_state: "DUE", item_attention: "CLEAR", needs_action: true};
    run.context.testUI.setRows([due]); run.context.testUI.render();
    findAction(run.elements.items.children[0], "pass").fire("click");
    run.context.testUI.setRows([{...due, obligation_state: "SATISFIED", needs_action: false,
      obligation_outcome: "PASSED", latest_check_id: "other-crew-pass"}]);
    run.context.testUI.render();
    assert.equal(run.elements.items.children.length, 1, "a pending save stays visible after another Pass satisfies the window");
    run.posts()[0].reject(new Error("synthetic lost response")); await tick();
    const item = run.elements.items.children.find(child => child.dataset.itemKey === "item|kit-a");
    assert(item, "the unconfirmed row remains visible after leaving the attention filter");
    assert(findAction(item, "retry"), "the unconfirmed row keeps its Retry button visible");
    assert.equal(findClass(item, "save-state").textContent.startsWith("?Unconfirmed"), true);
    assert.match(run.window.cyaShell.alerts.at(-1), /Use its Retry button/,
      "the alert only promises Retry while Retry is present");
  }
  {
    // Issue #881 review: a failed save keeps its Retry action visible when its group is closed.
    const run = checklist("OPEN");
    const due = {...row, obligation_state: "DUE", item_attention: "CLEAR", needs_action: true};
    const group = {key: "compartment:compartment-a", label: row.compartment_label, total: 1,
      checked: 0, due: 1, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0,
      exceptions: 0, open_deficiencies: 0};
    run.context.testUI.setRows([due]); run.context.testUI.setGroups([group]);
    run.context.testUI.setLayout("COMPARTMENTS"); run.context.testUI.selectGroup(group.key, group);
    findAction(run.elements.items.children.find(child => child.dataset.itemKey), "pass").fire("click");
    const heading = run.elements.items.children.find(child => child.dataset.groupHeaderKey === "kit:kit-a");
    const toggle = heading.children[0].children[0];
    toggle.fire("click");
    response(run.posts()[0], 400, {status: "REJECTED", code: "INVALID_OUTCOME"}); await tick();
    const failed = run.elements.items.children.find(child => child.dataset.itemKey === "item|kit-a");
    const collapsedHeading = run.elements.items.children.find(child => child.dataset.groupHeaderKey === "kit:kit-a");
    assert.equal(collapsedHeading.children[0].children[0].getAttribute("aria-expanded"), "false", "the group remains collapsed");
    assert(failed && !failed.hidden, "the failed item remains visible in its collapsed group");
    assert(findAction(failed, "retry"), "the failed save's Retry button remains visible");
    assert.match(run.window.cyaShell.alerts.at(-1), /^Not saved:/);
  }
  {
    // Issue #881 review: a saved row that leaves the attention filter gets a visible status message.
    const run = checklist("OPEN", {needs_attention_only: true});
    const due = {...row, obligation_state: "DUE", item_attention: "CLEAR", needs_action: true};
    run.context.testUI.setRows([due]); run.context.testUI.render();
    findAction(run.elements.items.children[0], "pass").fire("click");
    run.context.testUI.setRows([{...due, obligation_state: "SATISFIED", needs_action: false,
      obligation_outcome: "PASSED", latest_check_id: "saved-pass"}]);
    run.context.testUI.render();
    assert.equal(run.elements.items.children.length, 1, "a pending save stays until its outcome is known");
    response(run.posts()[0], 201, {status: "COMMITTED", result: {
      check_id: "saved-pass", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:00Z"
    }}); await tick();
    assert.equal(run.elements.items.children.length, 0, "a saved row leaves Needs attention only");
    assert.match(run.get("session-message").textContent, /was saved/,
      "the successful outcome is said after its row leaves the list");
  }
  {
    // Issue #881 review: a successful Retry can leave the attention filter after staying visible
    // throughout the retry request.
    const run = checklist("OPEN", {needs_attention_only: true});
    const due = {...row, obligation_state: "DUE", item_attention: "CLEAR", needs_action: true};
    run.context.testUI.setRows([due]); run.context.testUI.render();
    findAction(run.elements.items.children[0], "pass").fire("click");
    response(run.posts()[0], 400, {status: "REJECTED", code: "INVALID_OUTCOME"}); await tick();
    let item = run.elements.items.children.find(child => child.dataset.itemKey === "item|kit-a");
    assert(findAction(item, "retry"), "the failed save can be retried before the server refresh");
    findAction(item, "retry").fire("click");
    run.context.testUI.setRows([{...due, obligation_state: "SATISFIED", needs_action: false,
      obligation_outcome: "PASSED", latest_check_id: "retry-pass"}]);
    run.context.testUI.render();
    item = run.elements.items.children.find(child => child.dataset.itemKey === "item|kit-a");
    assert(item && !item.hidden, "the pending Retry stays visible after the server row leaves the filter");
    response(run.posts()[1], 201, {status: "COMMITTED", result: {
      check_id: "retry-pass", outcome: "PASSED", server_recorded_at: "2026-06-01T00:01:00Z"
    }}); await tick();
    assert.equal(run.elements.items.children.length, 0, "a successful Retry hides its now-satisfied row");
    assert.match(run.get("session-message").textContent, /was saved/,
      "the Retry outcome is announced after the row leaves the list");
  }
  {
    // Issue #881 review: an unsaved answer is still announced after returning to the area overview.
    const run = checklist("OPEN");
    const due = {...row, obligation_state: "DUE", item_attention: "CLEAR", needs_action: true};
    const group = {key: "compartment:compartment-a", label: row.compartment_label, total: 1,
      checked: 0, due: 1, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0,
      exceptions: 0, open_deficiencies: 0};
    run.context.testUI.setRows([due]); run.context.testUI.selectGroup(group.key, group);
    findAction(run.elements.items.children.find(child => child.dataset.itemKey), "pass").fire("click");
    run.context.testUI.setLayout("COMPARTMENTS");
    response(run.posts()[0], 400, {status: "REJECTED", code: "INVALID_OUTCOME"}); await tick();
    const alert = run.window.cyaShell.alerts.at(-1);
    assert.match(alert, /^Not saved:/, "a refused answer is announced while its area is closed");
    assert.match(alert, /Open Driver-side exterior compartment to retry it\./,
      "the alert tells the crew which area to open");
    assert.doesNotMatch(alert, /Needs attention only/,
      "the alert does not suggest a filter change when that filter is off");
    assert.match(run.get("session-message").textContent, /Open Driver-side exterior compartment to return to this item\./,
      "focus guidance sends the crew to the listed row's area");
  }
  {
    // Issue #881 review: a lost answer is announced after opening another area.
    const run = checklist("OPEN");
    const due = {...row, obligation_state: "DUE", item_attention: "CLEAR", needs_action: true};
    const first = {key: "compartment:compartment-a", label: row.compartment_label, total: 1,
      checked: 0, due: 1, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0,
      exceptions: 0, open_deficiencies: 0};
    const second = {...first, key: "compartment:compartment-b", label: "Rear cabinet"};
    run.context.testUI.setRows([due]); run.context.testUI.selectGroup(first.key, first);
    findAction(run.elements.items.children.find(child => child.dataset.itemKey), "pass").fire("click");
    run.context.testUI.selectGroup(second.key, second);
    run.posts()[0].reject(new Error("synthetic lost response")); await tick();
    const alert = run.window.cyaShell.alerts.at(-1);
    assert.match(alert, /^Unconfirmed:/, "a lost answer is announced while another area is open");
    assert.match(alert, /Open Driver-side exterior compartment to retry it\./,
      "the alert directs the crew back to the item's area");
    assert.doesNotMatch(alert, /Needs attention only/,
      "the alert does not suggest a filter change when that filter is off");
  }
  {
    // Issue #881 review: a lost answer is announced after returning to the overview.
    const run = checklist("OPEN");
    const due = {...row, obligation_state: "DUE", item_attention: "CLEAR", needs_action: true};
    const group = {key: "compartment:compartment-a", label: row.compartment_label, total: 1,
      checked: 0, due: 1, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0,
      exceptions: 0, open_deficiencies: 0};
    run.context.testUI.setRows([due]); run.context.testUI.selectGroup(group.key, group);
    findAction(run.elements.items.children.find(child => child.dataset.itemKey), "pass").fire("click");
    run.context.testUI.setLayout("COMPARTMENTS");
    run.posts()[0].reject(new Error("synthetic lost response")); await tick();
    const alert = run.window.cyaShell.alerts.at(-1);
    assert.match(alert, /^Unconfirmed:/, "a lost answer is announced at the overview");
    assert.match(alert, /Open Driver-side exterior compartment to retry it\./);
    assert.doesNotMatch(alert, /Needs attention only/);
  }
  {
    // Issue #881 review: a refused answer is announced after opening another area.
    const run = checklist("OPEN");
    const due = {...row, obligation_state: "DUE", item_attention: "CLEAR", needs_action: true};
    const first = {key: "compartment:compartment-a", label: row.compartment_label, total: 1,
      checked: 0, due: 1, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0,
      exceptions: 0, open_deficiencies: 0};
    const second = {...first, key: "compartment:compartment-b", label: "Rear cabinet"};
    run.context.testUI.setRows([due]); run.context.testUI.selectGroup(first.key, first);
    findAction(run.elements.items.children.find(child => child.dataset.itemKey), "pass").fire("click");
    run.context.testUI.selectGroup(second.key, second);
    response(run.posts()[0], 400, {status: "REJECTED", code: "INVALID_OUTCOME"}); await tick();
    const alert = run.window.cyaShell.alerts.at(-1);
    assert.match(alert, /^Not saved:/, "a refused answer is announced while another area is open");
    assert.match(alert, /Open Driver-side exterior compartment to retry it\./);
    assert.doesNotMatch(alert, /Needs attention only/);
  }
  {
    // Issue #881 review: a saved answer after navigating away receives a success message only.
    const run = checklist("OPEN");
    const due = {...row, obligation_state: "DUE", item_attention: "CLEAR", needs_action: true};
    const first = {key: "compartment:compartment-a", label: row.compartment_label, total: 1,
      checked: 0, due: 1, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0,
      exceptions: 0, open_deficiencies: 0};
    const second = {...first, key: "compartment:compartment-b", label: "Rear cabinet"};
    run.context.testUI.setRows([due]); run.context.testUI.selectGroup(first.key, first);
    findAction(run.elements.items.children.find(child => child.dataset.itemKey), "pass").fire("click");
    run.context.testUI.selectGroup(second.key, second);
    response(run.posts()[0], 201, {status: "COMMITTED", result: {
      check_id: "saved-pass", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:00Z"
    }}); await tick();
    const message = run.get("session-message").textContent;
    assert.match(message, /was saved/, "the saved answer is announced after navigating away");
    assert.doesNotMatch(message, /not saved|unconfirmed|no longer on the checklist|Needs attention only/i,
      "a successful answer has no failure or recovery text");
  }
  {
    // Issue #317: a save refused because the sign-in ended is the signed-out state. It is said once,
    // and the banner and the item both offer Sign in again, returning to this page.
    const run = checklist(), item = () => run.elements.items.children[0];
    run.context.testUI.setRows([{...row, obligation_state: "DUE"}]); run.context.testUI.render();
    findAction(item(), "pass").fire("click");
    response(run.posts()[0], 401, {status: "REJECTED", code: "AUTHENTICATION_REQUIRED"}); await tick();
    assert.equal(run.get("live-banner").hidden, false);
    const links = node => { const found = []; const visit = n => n.children.forEach(c => { if (c.className === "sign-in-again") found.push(c); visit(c); }); visit(node); return found; };
    const [bannerLink] = links(run.get("live-detail"));
    assert.equal(bannerLink.textContent, "Sign in again");
    assert.equal(bannerLink.href, "/auth/login/?next=%2Finspection%2Fsessions%2Fsession%2F");
    const [rowLink] = links(findClass(item(), "save-state"));
    assert.equal(rowLink.href, bannerLink.href, "the refused item offers the same action");
    assert.equal(findClass(item(), "save-state-text").textContent, "Not saved. Your sign-in has ended.");
    assert.equal(run.window.cyaShell.alerts.length, 2);
    assert(run.window.cyaShell.alerts[0].startsWith("Signed out. You are signed out, so updates have stopped."));
    assert.equal(run.window.cyaShell.alerts[1], "Not saved: Pass for Portable suction unit (Airway response kit A). Your sign-in has ended.");
    assert(!run.requests.some(r => String(r.url).startsWith("/auth/")), "the page never requests sign-in by itself");
  }
  {
    // Issue #317: lost live updates are said once, not on every reconnect; an ended sign-in on the
    // socket says so and offers Sign in again.
    const run = checklist();
    run.get("live-banner").hidden = true;  // as session.html renders it
    run.sockets[0].onclose({code: 1006}); run.sockets[0].onclose({code: 1006});
    assert.equal(run.window.cyaShell.alerts.filter(text => text.startsWith("Live updates lost.")).length, 1);
    run.sockets[0].onclose({code: 4401});
    assert(run.window.cyaShell.alerts.at(-1).startsWith("Live updates stopped. Your sign-in has ended"));
    const detail = run.get("live-detail");
    assert(detail.children.some(c => c.className === "sign-in-again"), "the ended socket offers Sign in again");
  }
  for (const state of ["CLOSED", "INCOMPLETE"]) {
    const run = checklist(state); assert.equal(run.sockets.length, 1); assert(run.timers.length);
  }
  {
    const run = checklist(); run.context.testUI.setRows([row]); run.context.testUI.openOutcome(row, "FAILED");
    assert.equal(run.posts().length, 0); assert.equal(run.get("outcome-existing").value, "");
    response(run.requests[0], 200, {status: "OK", suggestions: [{deficiency_id: "existing", summary: "<script>Synthetic</script>", status: "OPEN"}]}); await tick();
    assert.equal(run.get("outcome-existing").value, ""); // a match never selects itself
    assert(run.get("outcome-existing").children[1].textContent.includes("<script>")); // remains text, never markup
    newReport(run); run.get("outcome-form").fire("submit");
    flushFrames(run);
    const failed = run.posts()[0]; assert.equal(failed.body.outcome, "FAILED"); assert.equal(failed.body.kit_id, "kit-a");
    assert.equal(failed.body.deficiency.create.severity, "HIGH");
    failed.reject(new Error("synthetic lost response")); await tick();
    run.context.testUI.retryCheck({...row, checklist_version_id: "different", unit: "changed"});
    assert.equal(run.posts()[1].options.body, failed.options.body); // exact frozen retry despite changed row
    response(run.posts()[1], 409, {status: "CONFLICT", newest_check: {check_id: "basis-b", outcome: "PASSED", actor: {display_name: "Synthetic Crew"}}}); await tick();
    run.context.testUI.setRows([]); run.get("conflict-proceed").fire("click"); flushFrames(run);
    const proceed = run.posts()[2]; assert.equal(proceed.body.acknowledges_check_id, "basis-b"); assert.equal(proceed.body.basis_check_id, "basis-b");
    assert.notEqual(proceed.body.operation_id, failed.body.operation_id); assert.deepEqual(proceed.body.deficiency, failed.body.deficiency);
    response(proceed, 201, {status: "COMMITTED", result: {server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
    assert(run.get("session-message").textContent.includes("was saved"));
  }
  {
    const run = checklist(); const other = {...row, item_id: "other-item"};
    run.context.testUI.startCheck(row, null, "FAILED", {create: {summary: "Synthetic first failure"}});
    run.context.testUI.startCheck(other, null, "PASSED");
    response(run.posts()[0], 409, {status: "CONFLICT", newest_check: {check_id: "warning-a", outcome: "PASSED"}});
    response(run.posts()[1], 409, {status: "CONFLICT", newest_check: {check_id: "warning-b", outcome: "PASSED"}}); await tick();
    assert.equal(run.get("conflict-dialog").newest, "warning-a");
    run.get("conflict-proceed").fire("click");
    flushFrames(run);
    assert.equal(run.posts()[2].body.acknowledges_check_id, "warning-a");
    assert.equal(run.posts()[2].body.deficiency.create.summary, "Synthetic first failure");
    assert.equal(run.get("conflict-dialog").newest, "warning-b");
    run.get("conflict-dialog").fire("cancel"); flushFrames(run); assert.equal(!!run.get("conflict-dialog").open, false);
  }
  {
    const run = checklist();
    run.context.testUI.setRows([row]); run.context.testUI.render();
    const unable = findAction(run.elements.items.children[0], "unable_to_inspect");
    unable.fire("click");
    response(run.requests[0], 200, {status: "OK", suggestions: []}); await tick();
    newReport(run); run.get("outcome-form").fields.outcome_explanation.value = "Synthetic access restriction.";
    run.get("outcome-form").fire("submit"); flushFrames(run);
    const firstSave = run.posts()[0];
    response(firstSave, 409, {status: "CONFLICT", newest_check: {check_id: "conflict-basis", outcome: "PASSED"}}); await tick();
    assert.equal(run.get("conflict-dialog").invoker, unable, "the duplicate-record dialog remembers the original Unable action");
    assert.equal(run.document.activeElement, run.get("conflict-cancel"), "the conflict dialog focuses its first control while open");
    assert.equal(run.get("conflict-dialog").getAttribute("aria-modal"), "true");
    assert(run.document.body.children.filter(child => child !== run.get("conflict-dialog") && child.tagName !== "SCRIPT").every(child => child.inert),
      "the conflict dialog makes all page siblings inert");
    const wrap = run.get("conflict-dialog").fire("keydown", {key: "Tab", shiftKey: true});
    assert.equal(wrap.defaultPrevented, true, "Shift+Tab wraps inside the conflict dialog");
    assert.equal(run.document.activeElement, run.get("conflict-proceed"), "the conflict dialog traps focus at its first control");
    run.get("conflict-proceed").focus();
    run.get("conflict-proceed").fire("click");
    assert.equal(run.posts().length, 2, "Record mine too sends immediately without waiting for the dialog close animation");
    assert.equal(run.get("conflict-dialog").open, true, "Record mine too keeps the dialog present through the focus return");
    assert.equal(run.document.activeElement, unable, "Record mine too restores focus before the dialog closes");
    flushFrames(run);
    assert.equal(run.document.activeElement, unable, "Record mine too restores focus to the same Unable action");
    assert.equal(run.document.contains(unable), true, "the original Unable action remains attached through conflict confirmation");
    assert.deepEqual(run.focusHistory.at(-1), {from: "conflict-proceed", to: "unable_to_inspect"},
      "closing the duplicate-record dialog returns directly to the original action");
    assert.ok(run.focusHistory.every(change => change.to && !["body", "items", "li", "home-link", "banner"].includes(change.to)),
      "the duplicate-record path never parks focus on the document, list, row, banner, or home link");
    const retry = run.posts()[1];
    assert.equal(retry.body.outcome, "UNABLE_TO_INSPECT");
    assert.equal(retry.body.acknowledges_check_id, "conflict-basis");
    response(retry, 201, {status: "COMMITTED", result: {check_id: "unable-check", outcome: "UNABLE_TO_INSPECT", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
    assert.equal(run.document.activeElement, unable, "the acknowledged duplicate-path save keeps the same action focused");
    assert.deepEqual(run.window.cyaShell.toasts.at(-1), {text: "Saved: Unable to inspect for Portable suction unit (Airway response kit A).", announce: true});
    assert.equal(run.window.cyaShell.toasts.filter(toast => toast.text.startsWith("Saved:")).length, 1,
      "the duplicate-record path announces one Saved toast");
  }
  {
    // Issue #112: a Retry that conflicts and is recorded too clears its stale Unconfirmed alert
    // and returns focus to the matching check action after the Retry control disappears.
    const run = checklist(), item = () => run.elements.items.children.find(child => child.dataset.itemKey);
    run.context.testUI.setRows([{...row, obligation_state: "DUE"}]); run.context.testUI.render();
    findAction(item(), "pass").fire("click");
    run.posts()[0].reject(new Error("synthetic lost response")); await tick();
    const staleAlert = run.window.cyaShell.alerts.at(-1);
    const retry = findAction(item(), "retry"); retry.focus(); retry.fire("click");
    assert(run.window.cyaShell.clearedAlerts.includes(staleAlert), "Retry removes the old Unconfirmed alert from the shell region");
    assert.equal(run.document.activeElement.dataset.action, "pass", "pending Retry focus moves to the stable matching action");
    response(run.posts()[1], 409, {status: "CONFLICT", newest_check: {check_id: "retry-basis", outcome: "PASSED", actor: {user_id: "other", display_name: "Synthetic Other"}}}); await tick();
    const pass = findAction(item(), "pass");
    assert.equal(run.get("conflict-dialog").invoker, pass, "the retry conflict remembers the stable action, not the removed Retry button");
    run.get("conflict-proceed").fire("click");
    response(run.posts()[2], 201, {status: "COMMITTED", result: {check_id: "retry-saved", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
    flushFrames(run);
    assert.equal(run.document.activeElement, pass, "Record mine too returns focus to the stable Pass action after Retry");
    assert(run.window.cyaShell.clearedAlerts.includes(staleAlert), "the stale alert stays cleared after the retry is recorded");
  }
  {
    // Issue #112: a slow close must not allow a second Record mine too request, duplicate rows,
    // or leave the temporary missing-item focus message after the row returns.
    const run = checklist();
    run.context.testUI.setRows([row]); run.context.testUI.render();
    findAction(run.elements.items.children[0], "pass").fire("click");
    response(run.posts()[0], 409, {status: "CONFLICT", newest_check: {check_id: "single-flight-basis", outcome: "PASSED"}}); await tick();
    assert.equal(run.get("conflict-dialog").open, true);

    // Simulate a repeated identical row in the refresh delivered while its modal is open.
    run.context.testUI.setRows([row, {...row}]); run.context.testUI.render();
    assert.equal(run.elements.items.children.filter(child => child.dataset.itemKey === "item|kit-a").length, 1,
      "a conflict modal keeps only one rendered row for a logical item key");

    // If a refresh temporarily removes the item, the dialog falls back to the status region.
    run.context.testUI.setRows([]); run.context.testUI.render();
    run.get("conflict-proceed").fire("click");
    const saved = run.posts()[1];
    assert.equal(run.get("conflict-proceed").textContent, "Recording…");
    run.get("conflict-proceed").fire("click");
    assert.equal(run.posts().length, 2, "a second activation while the first request is pending does not duplicate the write");
    assert.equal(run.get("session-message").textContent, "This item is no longer on the checklist. Refresh and try again.");

    run.context.testUI.setRows([{...row, obligation_state: "DUE"}]); run.context.testUI.render();
    assert.equal(run.get("session-message").textContent, "", "the temporary missing-item message clears when the item returns");
    response(saved, 201, {status: "COMMITTED", result: {check_id: "single-flight-saved", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
    flushFrames(run);
    assert.equal(run.posts().length, 2, "the conflict confirmation made exactly one post");
    assert.equal(run.get("conflict-dialog").open, false);
  }
  {
    const run = checklist(); run.context.testUI.openOutcome(row, "UNABLE_TO_INSPECT"); newReport(run);
    run.get("outcome-form").fire("submit"); assert.equal(run.posts().length, 0); assert(run.get("outcome-error").textContent.includes("reason"));
    run.get("outcome-form").fields.outcome_explanation.value = "Synthetic access restriction.";
    run.get("outcome-existing").value = "existing"; run.get("outcome-form").fire("submit"); flushFrames(run);
    const body = run.posts()[0].body; assert.equal(body.outcome, "UNABLE_TO_INSPECT"); assert.equal(body.explanation, "Synthetic access restriction.");
    assert.deepEqual(body.deficiency, {existing_id: "existing"}); assert(!("quantity" in body)); assert(!("measurement" in body));
  }
  {
    const run = checklist(); const quantity = {...row, kind: "QUANTITY", expected_quantity: 6};
    run.context.testUI.drafts["item|kit-a"] = "2"; run.context.testUI.openOutcome(quantity, "FAILED"); newReport(run); run.get("outcome-form").fire("submit"); flushFrames(run);
    assert.equal(run.posts()[0].body.quantity, 2);
    assert.equal(run.context.testUI.stateText({...row, obligation_state: "SATISFIED", obligation_outcome: "FAILED"}), "Failed");
    assert.equal(run.context.testUI.stateText({...row, obligation_state: "SATISFIED", obligation_outcome: "SUPERVISOR_COMPLETED"}), "Supervisor completed: unable to inspect");
  }
  {
    const run = generic("completion"); field(run.form, "explanation", "Synthetic supervisor explanation."); run.form.dataset.check = "unable";
    run.form.fire("submit"); assert.equal(run.posts().length, 1); assert.equal(run.posts()[0].body.check_id, "unable");
    run.form.fire("submit"); assert.equal(run.posts().length, 1); assert(run.button.disabled);
    run.posts()[0].reject(new Error("synthetic lost response")); await tick();
    assert.equal(run.button.textContent, "Retry same request"); assert(run.form.fields.explanation.disabled); assert(!run.button.disabled);
    run.form.fields.explanation.value = "Changed DOM value must not change an unconfirmed request"; run.form.fire("submit");
    assert.equal(run.posts()[0].options.body, run.posts()[1].options.body);
    response(run.posts()[1], 201, {status: "COMMITTED", result: {}}); await tick(); assert(run.form.querySelector(".workflow-result").textContent.startsWith("Saved"));
    run.form.fire("submit"); assert.equal(run.posts().length, 2);
  }
  {
    const run = generic("explanation"); field(run.form, "explanation", ""); run.form.fire("submit"); assert.equal(run.posts().length, 0);
    run.form.fields.explanation.value = "Synthetic administrator reason."; run.form.fire("submit");
    response(run.posts()[0], 403, {status: "REJECTED", code: "FORBIDDEN"}); await tick();
    assert(run.form.querySelector(".workflow-result").textContent.includes("not permitted")); assert(!run.button.disabled);
    assert.equal(run.form.querySelector(".workflow-result").children.length, 0, "only an ended sign-in offers Sign in again");
  }
  {
    // Issue #317: a write refused because the sign-in ended offers Sign in again, returning to this
    // page, instead of telling the person to. The result takes focus with the link already in it,
    // so it is announced as it stands; the page never requests sign-in by itself.
    const run = generic("explanation"); field(run.form, "explanation", "Synthetic administrator reason.");
    const message = run.form.querySelector(".workflow-result"), linkWhenFocused = [];
    message.focus = () => { linkWhenFocused.push(message.children.length); };
    run.form.fire("submit");
    response(run.posts()[0], 401, {status: "REJECTED", code: "AUTHENTICATION_REQUIRED"}); await tick();
    assert.equal(message.textContent, "Not saved. Your sign-in has ended. ");
    assert.doesNotMatch(message.textContent, /sign in again/i);
    assert.equal(message.children.length, 1);
    assert.equal(message.children[0].className, "sign-in-again");
    assert.equal(message.children[0].textContent, "Sign in again");
    assert.equal(message.children[0].href, "/auth/login/?next=%2Finspection%2Fsessions%2Fsession%2F");
    assert.deepEqual(linkWhenFocused, [1], "focused once, with the link already in it");
    assert(!run.button.disabled);
    assert(!run.requests.some(r => String(r.url).startsWith("/auth/")), "the page never requests sign-in by itself");
  }
  {
    const form = new Element(); form.dataset.kind = "report"; form.dataset.url = "/reports";
    for (const [name, value] of Object.entries({csrfmiddlewaretoken: "csrf", target: "item:item", category_id: "category", severity: "HIGH", summary: "Synthetic summary", description: "Synthetic description"})) field(form, name, value);
    form.fields.severity.checked = true; field(form, "related_deficiency_ids");
    form.querySelector('button[type="submit"]').type = "submit";
    const run = environment({}, [form]); run.get("workflow-config").textContent = JSON.stringify({vehicle_id: "vehicle", suggestions_url: "/suggestions"});
    run.run("cya/inspections/templates/inspections/workflows.js");
    response(run.requests[0], 200, {status: "OK", suggestions: [{deficiency_id: "related", summary: "Synthetic existing", status: "OPEN"}]}); await tick();
    assert.equal(form.fields.related_deficiency_ids.selectedOptions.length, 0);
    form.fields.related_deficiency_ids.children[0].selected = true; form.fire("submit");
    assert.deepEqual(run.posts()[0].body.target, {item_id: "item"}); assert.deepEqual(run.posts()[0].body.related_deficiency_ids, ["related"]);
  }
  {
    const form = new Element(); form.dataset.kind = "report"; form.dataset.url = "/reports";
    for (const [name, value] of Object.entries({csrfmiddlewaretoken: "csrf", target: "kit:physical-kit", category_id: "category", severity: "HIGH", summary: "Synthetic summary", description: "Synthetic description"})) field(form, name, value);
    form.fields.severity.checked = true; field(form, "related_deficiency_ids");
    form.querySelector('button[type="submit"]').type = "submit";
    const run = environment({}, [form]); run.get("workflow-config").textContent = JSON.stringify({vehicle_id: "vehicle", suggestions_url: "/suggestions"});
    run.run("cya/inspections/templates/inspections/workflows.js");
    response(run.requests[0], 200, {status: "OK", suggestions: []}); await tick();
    form.fire("submit"); assert.deepEqual(run.posts()[0].body.target, {kit_id: "physical-kit"});
  }
  {
    const run = generic("repair"); run.form.dataset.expectedEvent = "last-event"; run.form.fire("submit");
    assert.equal(run.posts()[0].body.expected_event_id, "last-event");
  }
  {
    const run = generic("repair"); run.form.dataset.expectedEvent = "last-event"; run.form.fire("submit");
    response(run.posts()[0], 422, {status: "REJECTED", code: "INVALID_TRANSITION"}); await tick();
    const message = run.form.querySelector(".workflow-result").textContent;
    assert(message.includes("status")); assert(!message.includes("scope"));
  }
  {
    const run = generic("repair"); run.form.dataset.expectedEvent = "last-event"; run.form.fire("submit");
    response(run.posts()[0], 422, {status: "REJECTED", code: "EMPTY_SCOPE"}); await tick();
    // Issue 20: the repair form has its own wording; the report form keeps the shared text.
    const text = run.form.querySelector(".workflow-result").textContent;
    assert(text.includes("no current checklist items left to verify"), text);
    assert(text.includes("Ask a supervisor or administrator to close it"), text);
    assert(!text.includes("Refresh the report"), text);
  }
  {
    // Issue 21: on a page that offers the empty-scope close, the repair refusal points to it.
    const run = generic("repair"); run.form.dataset.expectedEvent = "last-event"; run.form.dataset.canCloseEmpty = "1";
    run.form.fire("submit");
    response(run.posts()[0], 422, {status: "REJECTED", code: "EMPTY_SCOPE"}); await tick();
    const text = run.form.querySelector(".workflow-result").textContent;
    assert(text.includes("Close when there are no items to check"), text);
    assert(!text.includes("Ask a supervisor"), text);
  }
  {
    // Issue #235 A2: a refused or unconfirmed action moves focus to its result, not to <body>.
    for (const outcome of ["refused", "lost"]) {
      const run = generic("start-work"); run.form.dataset.expectedEvent = "event-seen";
      const message = run.form.querySelector(".workflow-result"); let focused = 0;
      message.focus = () => { focused += 1; };
      run.form.fire("submit");
      if (outcome === "refused") { response(run.posts()[0], 409, {status: "REJECTED", code: "DEFICIENCY_CHANGED"}); }
      else { run.posts()[0].reject(new Error("synthetic lost response")); }
      await tick();
      assert.equal(focused, 1, `${outcome}: the result is focused`);
      assert.equal(message.getAttribute("tabindex"), "-1");
    }
  }
  {
    // Issue #235 A1: on the problem page a save reloads it, naming the action, so the status,
    // next action and expected event come from the server.
    const form = new Element(); form.dataset.kind = "start-work"; form.dataset.url = "/write";
    const button = form.querySelector('button[type="submit"]'); button.type = "submit"; button.textContent = "Start work";
    field(form, "csrfmiddlewaretoken", "synthetic-csrf", "hidden");
    const config = {page_url: "/problems/synthetic/", reload_after_save: true};
    const run = environment(config, [form]); run.get("workflow-config").textContent = JSON.stringify(config);
    const assigned = []; run.window.location = {assign(url) { assigned.push(url); }};
    run.run("cya/inspections/templates/inspections/workflows.js");
    form.fire("submit");
    response(run.posts()[0], 201, {status: "COMMITTED", result: {}}); await tick();
    assert.deepEqual(assigned, ["/problems/synthetic/?saved=start-work"]);
    assert.equal(form.querySelector(".workflow-result").textContent, "Saved. Updating the page…");
    assert.equal(run.window.cyaShell.toasts.length, 0, "the reloaded page announces the save");
    form.fire("submit"); assert.equal(run.posts().length, 1, "no second submit while the page reloads");
  }
  {
    // Issue #235 A1: after the reload the saved notice takes focus and the marker leaves the URL.
    const notice = new Element("saved-notice"); let focused = 0; notice.focus = () => { focused += 1; };
    const config = {page_url: "/problems/synthetic/", reload_after_save: true};
    const run = environment(config, []); run.get("workflow-config").textContent = JSON.stringify(config);
    run.document.querySelector = selector => (selector === "[data-focus-on-load]" ? notice : {value: "synthetic-csrf"});
    const replaced = []; run.window.history = {replaceState(_state, _title, url) { replaced.push(url); }};
    run.run("cya/inspections/templates/inspections/workflows.js");
    assert.equal(focused, 1);
    assert.deepEqual(replaced, ["/problems/synthetic/"]);
  }
  {
    // Issue 21: the empty-scope close needs an explanation, sends the page's event, and a lost
    // response is retried with the identical request and operation id.
    const run = generic("empty-scope-close"); run.form.dataset.expectedEvent = "event-seen";
    field(run.form, "explanation", "");
    run.form.fire("submit"); assert.equal(run.posts().length, 0);
    assert(run.form.querySelector(".workflow-result").textContent.includes("explanation is required"));
    run.form.fields.explanation.value = "Synthetic: the item was retired.";
    run.form.fire("submit");
    const first = run.posts()[0].body;
    assert.deepEqual(Object.keys(first).sort(), ["expected_event_id", "explanation", "operation_id"]);
    assert.equal(first.expected_event_id, "event-seen");
    assert.equal(first.explanation, "Synthetic: the item was retired.");
    run.posts()[0].reject(new Error("synthetic lost response")); await tick();
    assert(run.form.querySelector(".workflow-result").textContent.startsWith("Unconfirmed"));
    run.form.fire("submit");
    assert.deepEqual(run.posts()[1].body, first);
    response(run.posts()[1], 201, {status: "COMMITTED", result: {}}); await tick();
    assert(run.form.querySelector(".workflow-result").textContent.startsWith("Saved"));
  }
  for (const [code, expected] of [
    ["SCOPE_AVAILABLE", "Current verification items exist; record the repair instead."],
    ["DEFICIENCY_CHANGED", "This problem changed. Refresh history"],
    ["INVALID_TRANSITION", "This problem's status changed. Refresh its history."],
  ]) {
    const run = generic("empty-scope-close"); run.form.dataset.expectedEvent = "event-seen";
    field(run.form, "explanation", "Synthetic explanation.");
    run.form.fire("submit");
    response(run.posts()[0], code === "DEFICIENCY_CHANGED" ? 409 : 422, {status: "REJECTED", code}); await tick();
    const text = run.form.querySelector(".workflow-result").textContent;
    assert(text.includes(expected), code + ": " + text);
  }
  {
    // Any other form keeps the shared EMPTY_SCOPE text.
    const run = generic("note"); run.form.dataset.expectedEvent = "last-event"; field(run.form, "note", "Synthetic note");
    run.form.fire("submit");
    response(run.posts()[0], 422, {status: "REJECTED", code: "EMPTY_SCOPE"}); await tick();
    const text = run.form.querySelector(".workflow-result").textContent;
    assert(text.includes("Refresh the report or contact a supervisor"), text);
  }
  for (const [kind, fields, expected] of [
    ["extension", {reason: "Synthetic delay", proposed_deadline: "2026-07-01T15:45"}, {reason: "Synthetic delay", proposed_deadline: "2026-07-01T15:45:00.000Z"}],
    ["note", {note: "Synthetic note"}, {note: "Synthetic note"}],
    ["dependency", {explanation: "Synthetic vendor", follow_up_at: "2026-07-02T12:00"}, {explanation: "Synthetic vendor", follow_up_at: "2026-07-02T12:00:00.000Z"}],
    ["dependency-exit", {return_to: "IN_PROGRESS"}, {return_to: "IN_PROGRESS"}],
  ]) {
    const run = generic(kind); run.form.dataset.expectedEvent = "event-seen";
    for (const [name, value] of Object.entries(fields)) field(run.form, name, value);
    run.form.fire("submit");
    assert(run.form.querySelector(".workflow-result").textContent.includes("Pending"));
    const sent = run.posts()[0];
    assert.equal(sent.body.expected_event_id, "event-seen");
    for (const [name, value] of Object.entries(expected)) assert.equal(sent.body[name], value);
    run.form.fire("submit"); assert.equal(run.posts().length, 1);
    sent.reject(new Error("Synthetic lost response")); await tick();
    assert(run.form.querySelector(".workflow-result").textContent.includes("Unconfirmed"));
    for (const input of Object.values(run.form.fields)) { assert(input.disabled); input.value = "Changed DOM"; }
    run.form.fire("submit"); assert.equal(run.posts()[1].options.body, sent.options.body);
    response(run.posts()[1], 409, {status: "REJECTED", code: "DEFICIENCY_CHANGED"}); await tick();
    assert(run.form.querySelector(".workflow-result").textContent.includes("Refresh history"));
  }
  for (const kind of ["extension", "note", "dependency"]) {
    const run = generic(kind); run.form.fire("submit"); assert.equal(run.posts().length, 0);
  }
  {
    const run = generic("dependency-exit"); run.form.dataset.expectedEvent = "event";
    run.form.fire("submit"); assert(!("return_to" in run.posts()[0].body));
  }
  {
    const run = generic("extension"); field(run.form, "reason", "Synthetic delay"); field(run.form, "proposed_deadline", "invalid");
    run.form.fire("submit"); assert.equal(run.posts().length, 0);
  }
  {
    // A session reads its pinned version's rows by session (SPEC CHK-4, issue #256 Part D), not
    // by filtering the current rows by version; a verification page has no session.
    const run = checklist("OPEN");
    run.context.testUI.reload();
    const reads = run.requests.filter(r => String(r.url).startsWith("/checklist?"));
    assert(reads.length > 0);
    for (const read of reads) {
      assert(String(read.url).includes("&session_id=session"), read.url);
      assert(!String(read.url).includes("checklist_version_id"), read.url);
    }
    const verification = checklist("OPEN", {verification_for_deficiency_id: "deficiency", session_id: undefined});
    verification.context.testUI.reload();
    for (const read of verification.requests.filter(r => String(r.url).startsWith("/checklist?"))) {
      assert(!String(read.url).includes("session_id"), read.url);
    }
  }
  {
    const run = checklist("OPEN", {verification_for_deficiency_id: "deficiency", session_id: undefined});
    run.context.testUI.setRows([row]); run.context.testUI.startCheck(row, null, "PASSED");
    const first = run.posts()[0];
    assert.equal(first.body.purpose, "VERIFICATION"); assert.equal(first.body.verification_for_deficiency_id, "deficiency");
    assert.equal(first.body.kit_id, "kit-a"); assert(!("session_id" in first.body));
    first.reject(new Error("Synthetic lost acknowledgement")); await tick();
    run.context.testUI.reload();
    response(run.requests.at(-1), 200, {status: "OK", items: [], group_progress: [], vehicle_status: {status: "IN_SERVICE"}, verification_status: "Closed — Verified", remaining_scope_rows: 0}); await tick();
    assert(run.get("items").textContent.includes("Retry")); // retained even after automatic closure
    run.context.testUI.retryCheck({...row, checklist_version_id: "new-version"});
    assert.equal(run.posts()[1].options.body, first.options.body);
    response(run.posts()[1], 409, {status: "CONFLICT", newest_check: {check_id: "new-basis", outcome: "PASSED"}}); await tick();
    run.context.testUI.setRows([]); run.get("conflict-proceed").fire("click"); flushFrames(run);
    const proceed = run.posts()[2];
    assert.notEqual(proceed.body.operation_id, first.body.operation_id);
    assert.equal(proceed.body.purpose, "VERIFICATION"); assert.equal(proceed.body.verification_for_deficiency_id, "deficiency");
    assert.equal(proceed.body.acknowledges_check_id, "new-basis"); assert.equal(proceed.body.basis_check_id, "new-basis");
    response(proceed, 201, {status: "COMMITTED", result: {verification: {status: "CLOSED_VERIFIED", counts_toward_scope: true, remaining_scope_rows: 0}}}); await tick();
    assert(run.get("session-message").textContent.includes("saved"));
  }
  for (const [kind, observation] of [["PRESENCE", undefined], ["QUANTITY", 2], ["MEASUREMENT", "12.5"]]) {
    const run = checklist("OPEN", {verification_for_deficiency_id: "deficiency", session_id: undefined});
    const observedRow = {...row, kind, unit: "psi"};
    run.context.testUI.openOutcome(observedRow, "FAILED", observation);
    const body = run.posts()[0].body;
    assert.equal(body.outcome, "FAILED"); assert.equal(body.verification_for_deficiency_id, "deficiency");
    assert(!("deficiency" in body)); assert.equal(run.requests.length, 1); // no suggestions or new-report modal
    if (kind === "QUANTITY") assert.equal(body.quantity, 2);
    if (kind === "MEASUREMENT") assert.equal(body.measurement.value, "12.5");
    const controls = run.context.testUI.controls(observedRow, new Element("row"));
    assert(!controls.textContent.includes("Unable to inspect"));
    response(run.posts()[0], 201, {status: "COMMITTED", result: {verification: {status: "IN_PROGRESS", remaining_scope_rows: 1}}}); await tick();
    assert(run.get("session-message").textContent.includes("back in progress"));
  }
  for (const [verification, expected] of [
    [{status: "PENDING_VERIFICATION", counts_toward_scope: true, remaining_scope_rows: 2}, "2 verification items still need a check"],
    [{status: "PENDING_VERIFICATION", counts_toward_scope: false}, "did not verify the repair"],
    [{status: "PENDING_VERIFICATION", closure_withheld: true, remaining_scope_rows: 0}, "did not close automatically"],
  ]) {
    const run = checklist("OPEN", {verification_for_deficiency_id: "deficiency"});
    run.context.testUI.setRows([row]); run.context.testUI.startCheck(row, null, "PASSED");
    response(run.posts()[0], 201, {status: "COMMITTED", result: {verification}}); await tick();
    assert(run.get("session-message").textContent.includes(expected));
  }
  {
    const run = checklist("OPEN", {verification_for_deficiency_id: "deficiency"});
    const controls = run.context.testUI.controls({...row, kind: "VEHICLE_READING"}, new Element("row"));
    assert(controls.textContent.includes("remains outstanding"));
    assert(!controls.textContent.includes("odometer form above"));
  }
  // Issue #16 supervisor and administrator forms: the payload each kind sends, and local refusals.
  function supervisorForm(kind, values) {
    const run = generic(kind); run.form.dataset.expectedEvent = "event-seen";
    for (const [name, value] of Object.entries(values)) field(run.form, name, value);
    return run;
  }
  {
    const run = supervisorForm("assign", {assignee_id: ""}); run.form.fire("submit"); assert.equal(run.posts().length, 0);
    run.form.fields.assignee_id.value = "person"; run.form.fire("submit");
    assert.deepEqual({...run.posts()[0].body, operation_id: "x"}, {operation_id: "x", expected_event_id: "event-seen", assignee_id: "person"});
  }
  {
    const run = supervisorForm("deadline", {deadline: "2026-06-03T10:00"}); run.form.fire("submit");
    assert.equal(run.posts()[0].body.deadline, "2026-06-03T10:00:00.000Z");
    const start = generic("start-work"); start.form.dataset.expectedEvent = "event-seen"; start.form.fire("submit");
    assert.deepEqual(Object.keys(start.posts()[0].body).sort(), ["expected_event_id", "operation_id"]);
  }
  {
    const decide = values => supervisorForm("extension-decision", {request_event_id: "request", explanation: "Synthetic decision.", deadline: "", ...values});
    let run = decide({decision: "APPROVED"}); run.form.fire("submit");
    assert.equal(run.posts()[0].body.request_event_id, "request"); assert(!("deadline" in run.posts()[0].body));
    run = decide({decision: "APPROVED", deadline: "2026-06-09T08:00"}); run.form.fire("submit"); assert.equal(run.posts().length, 0);
    run = decide({decision: "DIFFERENT_DATE", deadline: "2026-06-09T08:00"}); run.form.fire("submit");
    assert.equal(run.posts()[0].body.deadline, "2026-06-09T08:00:00.000Z");
    run = decide({decision: "DENIED", explanation: " "}); run.form.fire("submit"); assert.equal(run.posts().length, 0);
    run = decide({decision: ""}); run.form.fire("submit"); assert.equal(run.posts().length, 0);
  }
  for (const [days, sent] of [["2", 2], ["0", null], ["1.5", null], ["", null]]) {
    const run = supervisorForm("acknowledge", {explanation: "Synthetic review.", action_plan: "Synthetic plan.", period_days: days});
    run.form.fire("submit");
    if (sent === null) { assert.equal(run.posts().length, 0); } else { assert.equal(run.posts()[0].body.period_days, sent); assert.equal(run.posts()[0].body.action_plan, "Synthetic plan."); }
  }
  {
    const run = supervisorForm("regrade", {explanation: "Synthetic re-grade."}); run.form.fire("submit"); assert.equal(run.posts().length, 0);
    field(run.form, "severity", "LOW", "radio").checked = true; run.form.fire("submit");
    assert.equal(run.posts()[0].body.severity, "LOW");
  }
  {
    const run = supervisorForm("suspend", {explanation: ""}); run.form.fire("submit"); assert.equal(run.posts().length, 0);
    run.form.items = ["item-1:", "item-2:kit-9", "item-3:"].map((value, index) => { const box = new Element("", "checkbox"); box.value = value; box.checked = index < 2; return box; });
    run.form.fire("submit");
    const body = run.posts()[0].body;
    assert.deepEqual(body.items, [{item_id: "item-1"}, {item_id: "item-2", kit_instance_id: "kit-9"}]); assert(!("explanation" in body));
    response(run.posts()[0], 409, {status: "REJECTED", code: "ITEM_NOT_IN_SCOPE"}); await tick();
    assert(run.form.querySelector(".workflow-result").textContent.includes("An item you chose is not part of this problem. Refresh this page."));
  }
  {
    // SUS-5: one suspension per form; the explanation is optional and sent only when given.
    const run = supervisorForm("end-suspension", {explanation: ""}); run.form.dataset.suspension = "suspension-7";
    run.form.fire("submit");
    assert.deepEqual({...run.posts()[0].body, operation_id: "x"}, {operation_id: "x", expected_event_id: "event-seen", suspension_id: "suspension-7"});
    response(run.posts()[0], 422, {status: "REJECTED", code: "SUSPENSION_ALREADY_ENDED"}); await tick();
    assert(run.form.querySelector(".workflow-result").textContent.includes("already ended"));
    const explained = supervisorForm("end-suspension", {explanation: " Synthetic reason. "}); explained.form.dataset.suspension = "suspension-8";
    explained.form.fire("submit");
    assert.equal(explained.posts()[0].body.explanation, "Synthetic reason.");
  }
  {
    const run = supervisorForm("add-verification", {explanation: "Synthetic added.", deadline: ""});
    run.form.items = [Object.assign(new Element("", "checkbox"), {value: "item-1:", checked: true})];
    run.form.fire("submit"); assert.equal(run.posts().length, 0); // the deadline is required
    run.form.fields.deadline.value = "2026-06-10T00:00"; run.form.fire("submit");
    assert.equal(run.posts()[0].body.deadline, "2026-06-10T00:00:00.000Z");
  }
  for (const kind of ["admin-close", "admin-reopen", "expand"]) {
    const run = supervisorForm(kind, {explanation: ""});
    run.form.items = [Object.assign(new Element("", "checkbox"), {value: "item-1:", checked: true})];
    run.form.fire("submit"); assert.equal(run.posts().length, 0);
    run.form.fields.explanation.value = "Synthetic explanation."; run.form.fire("submit");
    assert.equal(run.posts()[0].body.expected_event_id, "event-seen");
    response(run.posts()[0], 403, {status: "REJECTED", code: "FORBIDDEN"}); await tick();
    assert(run.form.querySelector(".workflow-result").textContent.includes("not permitted"));
  }
  {
    const run = checklist();
    run.get("odo-value").value = "65000";
    run.get("odo-unit").value = "mi";
    run.get("odo-hours").value = "845.5";
    ["odo-value", "odo-unit", "odo-hours"].forEach(id => run.get(id).fire("input"));
    assert.equal(run.posts().length, 0, "typing a complete reading does not create a history record automatically");
    run.get("odometer-form").fire("submit");
    assert.equal(run.posts().length, 1, "one explicit Record action sends one reading");
    assert.deepEqual({...run.posts()[0].body, operation_id: "x"}, {
      operation_id: "x", vehicle_id: "vehicle", value: "65000", unit: "mi", confirm_anomaly: false, engine_hours: "845.5",
    });
    response(run.posts()[0], 201, {status: "COMMITTED", result: {server_recorded_at: "2026-06-01T16:00:00Z"}}); await tick();
    assert(run.get("odometer-state").querySelector(".save-state-text").textContent.includes("Recorded"), "the server acknowledgement is shown after recording");
    assert.deepEqual(run.window.cyaShell.toasts, [{text: "Readings saved.", announce: false}], "the readings line already announces; the toast is visual");
  }
  {
    // Issue 37: a 401 from the verification re-read means signed out. Stop reloading, keep the
    // Retry note, and never request /auth/login/ from the page.
    const run = checklist("OPEN", {verification_for_deficiency_id: "deficiency", session_id: undefined});
    run.context.testUI.reload();
    const read = run.requests.at(-1);
    response(read, 401, {status: "REJECTED", code: "AUTHENTICATION_REQUIRED"}); await tick(); await tick();
    assert(run.get("live-detail").textContent.includes("signed out"));
    assert.equal(run.get("live-banner").hidden, false);
    assert.equal(run.window.cyaShell.alerts.filter(text => text.startsWith("Signed out.")).length, 1, "signed out is said once");
    const count = run.requests.length;
    run.context.testUI.reload();
    run.sockets[0].onmessage({data: "{}"});
    run.timers.forEach(fn => fn());
    assert.equal(run.requests.length, count);
    assert.equal(run.requests.some(r => String(r.url).startsWith("/auth/")), false);
  }
  {
    // Issue #194: the checklist bar shows progress, moves to the next unchecked item and wraps.
    const run = checklist(), items = () => run.elements.items.children.filter(child => child.dataset.itemKey);
    const make = (id, state) => ({...row, item_id: id, item_label: "Item " + id, kit_id: null, kit_label: null, obligation_state: state, latest_check_id: null});
    const group = {key: "compartment:compartment-a", label: "Driver-side exterior compartment", total: 4, checked: 1, due: 1, due_soon: 0, overdue: 1, not_due: 1, no_obligation: 0, exceptions: 0, open_deficiencies: 0};
    run.context.testUI.setRows([make("a", "SATISFIED"), make("b", "DUE"), make("c", "UPCOMING"), make("d", "OVERDUE")]);
    run.context.testUI.setGroups([group]); run.context.testUI.render();
    run.get("next-unchecked").type = "button"; // a pointer press moves focus to the button itself
    assert.equal(run.get("checklist-bar").hidden, false, "the bar appears once progress is loaded");
    assert.equal(run.get("checklist-progress-text").textContent, "1 of 3 checked · 2 still due");
    assert.equal(run.get("checklist-progress").value, 1); assert.equal(run.get("checklist-progress").max, 3);
    const label = () => findClass(run.document.activeElement, "item-head").children.find(child => child.type === "h3").textContent;
    run.get("next-unchecked").fire("click");
    assert.equal(label(), "Item b", "Next skips checked and not-due items");
    assert(run.document.activeElement.className.includes("item-target"), "the item Next moved to is highlighted");
    run.get("next-unchecked").fire("click");
    assert.equal(label(), "Item d", "Next continues after the focused item");
    run.get("next-unchecked").fire("click");
    assert.equal(label(), "Item b", "Next wraps to the start");
    findAction(items()[1], "pass").fire("click");
    assert(!items()[1].className.includes("item-target"), "recording a check ends the highlight");
    run.get("jump-sections").fire("click");
    assert.equal(run.get("jump-panel").hidden, false); assert.equal(run.get("jump-sections").getAttribute("aria-expanded"), "true");
    const jump = run.get("jump-list").children[0].children[0];
    assert.equal(jump.textContent, "Driver-side exterior compartment2 still due");
    jump.fire("click");
    assert.equal(run.get("jump-panel").hidden, true, "choosing a section closes the panel");
    assert.equal(run.document.activeElement, items()[0], "a section jump moves to its first item");
    run.context.testUI.setRows(["a", "b", "c", "d"].map(id => make(id, "SATISFIED")));
    run.context.testUI.setGroups([{...group, checked: 4, due: 0, overdue: 0, not_due: 0}]); run.context.testUI.render();
    assert.equal(run.get("checklist-progress-text").textContent, "4 of 4 checked · all done");
    run.get("next-unchecked").fire("click");
    assert.equal(run.get("checklist-bar-status").textContent, "Every due item is checked.");
    assert.equal(run.get("checklist-progress").hidden, false, "a finished window still shows its full bar");
    // Issue #235 C2: with nothing due and nothing checked, no full bar implies finished work.
    run.context.testUI.setGroups([{...group, checked: 0, due: 0, overdue: 0, not_due: 4}]); run.context.testUI.render();
    assert.equal(run.get("checklist-progress-text").textContent, "Nothing is due right now.");
    assert.equal(run.get("checklist-progress").hidden, true);
    assert.equal(run.get("checklist-progress").value, 0);
  }
  {
    // Needs Attention Only can hide due items; the bar says so instead of claiming all are done.
    const run = checklist("OPEN", {needs_attention_only: true});
    run.context.testUI.setRows([{...row, obligation_state: "SATISFIED"}]);
    run.context.testUI.setGroups([{key: "vehicle", label: "Vehicle-wide checks", total: 3, checked: 1, due: 2, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0}]);
    run.context.testUI.render(); run.get("next-unchecked").fire("click");
    assert(run.get("checklist-bar-status").textContent.includes("Turn off ‘Needs attention only’"));
  }
  {
    // Verification has no bar: its controls are never wired.
    const run = checklist("OPEN", {verification_for_deficiency_id: "deficiency", session_id: undefined});
    assert.equal(run.get("next-unchecked").listeners.click, undefined);
    assert.equal(run.get("jump-sections").listeners.click, undefined);
  }
  for (const outcome of ["ok", "failed", "signed-out"]) {
    // Issue #194: one placeholder block, outside both layouts, stands in until the first answer
    // and never outlives it, including a first-load 401 that returns before the error handler.
    const run = checklist(), skeleton = run.get("checklist-skeleton");
    run.get("checklist-loading").textContent = "Loading the checklist…";
    assert.equal(skeleton.hidden, false);
    run.context.testUI.reload();
    const read = run.requests.at(-1);
    if (outcome === "ok") { response(read, 200, {status: "OK", items: [], group_progress: [], vehicle_status: {status: "IN_SERVICE"}}); }
    else if (outcome === "failed") { response(read, 503, {status: "REJECTED", code: "RETRY_LATER"}); }
    else { response(read, 401, {status: "REJECTED", code: "AUTHENTICATION_REQUIRED"}); }
    await tick(); await tick();
    assert.equal(skeleton.hidden, true, `${outcome}: the placeholders are removed`);
    if (outcome === "ok") {
      assert.equal(run.get("checklist-loading").textContent, "");
    } else if (outcome === "failed") {
      assert.equal(run.get("checklist-loading").textContent, "The checklist could not be loaded.");
      assert(run.get("screen-notice").textContent.includes("could not be loaded yet"), "a failed first load says so instead of showing placeholders");
      assert.equal(run.get("screen-notice").hidden, false);
    } else {
      assert.equal(run.get("checklist-loading").textContent, "The checklist could not be loaded because you are signed out.");
      assert.equal(run.get("live-banner").hidden, false, "the signed-out banner still shows");
    }
  }
  for (const wide of [true, false]) {
    // Issue #194 split view: at 64rem and wider an open area keeps the area list beside its items.
    const run = checklist("OPEN", wide ? {test_wide: true} : {});
    const rear = {...row, item_id: "rear-item", item_label: "Rear item", kit_id: null, kit_label: null, compartment_id: "compartment-b", compartment_label: "Rear"};
    const cab = {...row, kit_id: null, kit_label: null};
    const group = (key, label, due) => ({key, label, total: 1, checked: 0, due, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0});
    run.context.testUI.setRows([cab, rear]);
    run.context.testUI.setGroups([group("compartment:compartment-a", "Driver-side exterior compartment", 1), group("compartment:compartment-b", "Rear", 0)]);
    run.context.testUI.render(); // the saved navigation (All items) is applied on the first render
    run.context.testUI.setLayout("COMPARTMENTS");
    assert.equal(run.get("area-overview").hidden, false, "the overview lists the areas");
    assert.equal(run.get("checklist-body").className, "checklist-body");
    // Issue #235 C2: a short line on the card, the rest behind Details beside it.
    {
      const first = run.get("area-cards").children[0];
      assert.equal(findClass(first, "area-card-summary").textContent, "0 of 1 checked · 1 due · 0 overdue · 0 open problems");
      assert.equal(findClass(first, "area-card-breakdown").textContent, "0 due soon · 0 not due · 0 not required · 0 exceptions");
      const toggle = findClass(first, "area-card-details").children[0];
      assert.equal(toggle.textContent, "Details\u00a0for Driver-side exterior compartment");
      // Issue #560: the hidden part starts with a no-break space, never an ordinary one.
      assert.match(toggle.children[1].textContent, /^\u00a0\S/);
      findClass(first, "area-card-details").open = true;
      run.context.testUI.render();
      assert.equal(findClass(run.get("area-cards").children[0], "area-card-details").open, true, "an open Details stays open on re-render");
    }
    findClass(run.get("area-cards").children[1], "area-card").fire("click");
    const keys = run.elements.items.children.filter(child => child.dataset.itemKey).map(child => child.dataset.itemKey);
    assert.deepEqual(keys, ["rear-item|"], "the open area shows only its items");
    if (wide) {
      assert.equal(run.get("checklist-body").className, "checklist-body checklist-split");
      assert.equal(run.get("area-overview").hidden, false, "split view keeps the area list beside the items");
      const cards = run.get("area-cards").children;
      assert.equal(findClass(cards[1], "area-card").getAttribute("aria-current"), "true", "the open area is marked");
      assert.equal(findClass(cards[0], "area-card").getAttribute("aria-current"), null);
      assert.equal(findClass(cards[0], "area-card-short").textContent, "1 still due");
      assert.equal(findClass(cards[1], "area-card-short").textContent, "Nothing due");
    } else {
      assert.equal(run.get("checklist-body").className, "checklist-body");
      assert.equal(run.get("area-overview").hidden, true, "narrow screens open the area on its own");
    }
  }
  {
    // Issue #881: each physical kit instance has an independent disclosure. Loose rows have
    // their own bounded group, collapsed headers retain actionable status, and refresh/navigation
    // do not silently reopen content.
    const run = checklist();
    const kitA = {...row, item_id: "kit-presence-a", kit_id: "kit-a", kit_label: "Airway Kit", kit_presence: true,
      obligation_state: "DUE", deficiencies: [{id: "problem-a", status: "OPEN", severity_label: "High", summary: "Synthetic"}]};
    const kitAContent = {...row, item_id: "kit-content-a", kit_id: "kit-a", kit_label: "Airway Kit", obligation_state: "OVERDUE", deficiencies: []};
    const kitB = {...row, item_id: "kit-b", kit_id: "kit-b", kit_label: "Airway Kit", obligation_state: "CURRENT", deficiencies: []};
    const loose = {...row, item_id: "loose", kit_id: null, kit_label: null, obligation_state: "SATISFIED", deficiencies: []};
    const area = {key: "compartment:compartment-a", label: "Driver-side exterior compartment", total: 4,
      checked: 1, due: 1, due_soon: 1, overdue: 1, not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 1};
    run.context.testUI.setRows([kitA, kitAContent, kitB, loose]);
    run.context.testUI.render(); // apply the persisted All items navigation before selecting an area
    run.context.testUI.selectGroup(area.key, area);
    const heading = key => run.elements.items.children.find(child => child.dataset.groupHeaderKey === key);
    const items = key => run.elements.items.children.filter(child => child.dataset.kitGroupKey === key);
    const toggle = key => heading(key).children[0].children[0];
    assert.equal(run.elements.items.children.filter(child => child.className.includes("kit-group-heading")).length, 3,
      "two same-definition physical kits and the loose items each have their own header");
    assert.equal(heading("kit:kit-a").children[0].tagName, "H4", "kit disclosure remains reachable by heading navigation");
    assert.equal(toggle("kit:kit-a").getAttribute("aria-expanded"), "true");
    assert.equal(toggle("kit:kit-a").getAttribute("aria-describedby"), "kit-group-summary-0");
    assert.match(heading("kit:kit-a").textContent, /2 items · 0 checked · 1 due · 0 due soon · 1 overdue · 1 open problem/,
      "the collapsed summary carries item progress, due, overdue and problem indicators");
    toggle("kit:kit-a").fire("click");
    assert.equal(toggle("kit:kit-a").getAttribute("aria-expanded"), "false");
    assert(items("kit:kit-a").every(item => item.hidden), "collapsing one kit hides all of that instance's presence/content rows");
    assert(items("kit:kit-b").every(item => !item.hidden), "another instance stays expanded");
    assert.equal(run.document.activeElement, toggle("kit:kit-a"), "the disclosure keeps keyboard focus after its live rerender");
    run.context.testUI.setRows([kitA, kitAContent, kitB, loose].map(value => ({...value})));
    run.context.testUI.render();
    assert(items("kit:kit-a").every(item => item.hidden), "a live update keeps the instance collapsed");
    run.get("collapse-all-groups").fire("click");
    assert(["kit:kit-a", "kit:kit-b", "loose:compartment:compartment-a"].every(key => items(key).every(item => item.hidden)),
      "Collapse all closes every visible kit and loose-item group");
    run.context.testUI.goToFound({item_id: "kit-content-a", kit_id: "kit-a", item_requirement_id: null});
    assert(items("kit:kit-a").every(item => !item.hidden), "find-item navigation opens the matching physical kit");
    run.get("collapse-all-groups").fire("click");
    run.get("expand-all-groups").fire("click");
    assert(["kit:kit-a", "kit:kit-b", "loose:compartment:compartment-a"].every(key => items(key).every(item => !item.hidden)),
      "Expand all restores every visible group");
  }
  {
    // Issue #881: Priority sorts attention-needed compartments ahead of the configured Normal
    // order and is sent to the server in compartment mode too.
    const run = checklist("OPEN", {view: "PRIORITY"});
    const normal = {...row, item_id: "normal", kit_id: null, kit_label: null, compartment_id: "normal-area",
      compartment_label: "Cab 2", item_attention: "CLEAR", needs_action: false};
    const priority = {...row, item_id: "priority", kit_id: null, kit_label: null, compartment_id: "priority-area",
      compartment_label: "Cab 10", item_attention: "ATTENTION", needs_action: true};
    const group = (key, label) => ({key, label, total: 1, checked: 0, due: 1, due_soon: 0, overdue: 0,
      not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0});
    run.context.testUI.setRows([priority, normal]);
    run.context.testUI.setGroups([group("compartment:normal-area", "Cab 2"), group("compartment:priority-area", "Cab 10")]);
    run.context.testUI.render();
    run.context.testUI.setLayout("COMPARTMENTS");
    assert.equal(findClass(run.get("area-cards").children[0], "area-card-title").textContent, "Cab 10",
      "an attention-needed compartment leads the configured compartment order in Priority");
    assert.equal(findClass(run.get("area-cards").children[1], "area-card-title").textContent, "Cab 2",
      "non-attention compartments retain configured order after priority compartments");
    run.context.testUI.reload();
    assert.match(run.requests.at(-1).url, /view=NORMAL&needs_attention_only=false/, "display preferences are applied client-side while the server returns the complete configured-order list");
  }
  {
    // Issue #881: Needs attention only removes nonactionable area cards while retaining whole-
    // checklist progress, and gives a useful empty state for an already selected empty area.
    const run = checklist("OPEN", {needs_attention_only: true});
    const attention = {...row, item_id: "attention", kit_id: null, kit_label: null,
      compartment_id: "attention-area", compartment_label: "Cab", obligation_state: "DUE", needs_action: true};
    const group = (key, label, due) => ({key, label, total: 1, checked: 0, due, due_soon: 0, overdue: 0,
      not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0});
    const groups = [group("compartment:attention-area", "Cab", 1), group("compartment:suspended-area", "Rear", 0)];
    run.context.testUI.setRows([attention]); run.context.testUI.setGroups(groups); run.context.testUI.render();
    run.context.testUI.setLayout("COMPARTMENTS");
    assert.equal(run.get("area-cards").children.length, 1, "the nonactionable area is filtered from the overview");
    assert.equal(run.get("checklist-progress-text").textContent, "0 of 1 checked · 1 still due",
      "global progress continues to count the same due work while the nonactionable group is hidden");
    assert.equal(run.context.testUI.groups().length, 2, "the full unfiltered group counts remain available");
    run.context.testUI.selectGroup("compartment:suspended-area", groups[1]);
    assert.equal(run.get("screen-notice").hidden, false);
    assert.equal(run.get("screen-notice").textContent, "Nothing in this area needs attention.",
      "an empty selected area has an explicit filter-specific state");
  }
  {
    // A complete, current checklist whose rows are all nonactionable is a valid empty attention
    // view, not a stale-version warning, in flat mode and compartment overview.
    for (const layout of ["FLAT", "COMPARTMENTS"]) {
      const run = checklist("OPEN", {needs_attention_only: true});
      const satisfied = {...row, item_id: "satisfied", kit_id: null, kit_label: null,
        item_attention: "CLEAR", needs_action: false, obligation_state: "SATISFIED"};
      const group = {key: "compartment:cab", label: "Cab", total: 1, checked: 1, due: 0, due_soon: 0,
        overdue: 0, not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0};
      run.context.testUI.setRows([satisfied]); run.context.testUI.setGroups([group]);
      run.context.testUI.setLayout(layout);
      assert.equal(run.get("screen-notice").textContent, "Nothing needs attention right now.",
        "all current rows filtered out show the attention empty state in " + layout);
      assert.equal(run.get("screen-notice").hidden, false, "the empty attention state remains visible in " + layout);
      if (layout === "COMPARTMENTS") {
        assert.equal(run.get("area-cards").children.length, 0, "nonactionable areas are hidden from compartment overview");
      } else {
        assert.equal(run.elements.items.hidden, false, "the flat checklist region remains available in " + layout);
      }
    }
    const stale = checklist("OPEN", {needs_attention_only: true});
    stale.context.testUI.setRows([{...row, checklist_version_id: "previous-version", item_attention: "CLEAR", needs_action: false}]);
    stale.context.testUI.render();
    assert.equal(stale.get("screen-notice").textContent,
      "This vehicle's checklist changed after the session started. Start a new session to use the current one.",
      "a filter that hides all rows from an older version still reports the stale checklist");
  }
  {
    // Issue #881: view and filter controls apply from the complete configured-order rows while
    // every ordinary refresh returns that same complete set from the server.
    const run = checklist();
    const normal = {...row, item_id: "normal", kit_id: null, kit_label: null, item_attention: "CLEAR", needs_action: false};
    const priority = {...row, item_id: "priority", kit_id: null, kit_label: null, item_attention: "ATTENTION", needs_action: true};
    const suspended = {...row, item_id: "suspended", kit_id: null, kit_label: null,
      item_attention: "ATTENTION", needs_action: false, check_suspended: true};
    run.context.testUI.setRows([normal, priority, suspended]); run.context.testUI.render();
    run.get("view-priority").fire("click");
    assert.deepEqual(run.elements.items.children.map(item => item.dataset.itemKey), ["priority|", "suspended|", "normal|"],
      "Priority updates the visible list before waiting for the server refresh");
    run.get("only-attention").checked = true; run.get("only-attention").fire("change");
    assert.deepEqual(run.elements.items.children.map(item => item.dataset.itemKey), ["priority|"],
      "the local attention filter excludes suspended checks while the response is pending");

    const filtered = checklist("OPEN", {needs_attention_only: true});
    filtered.context.testUI.setRows([priority]); filtered.context.testUI.render();
    filtered.context.testUI.reload();
    filtered.get("only-attention").checked = false; filtered.get("only-attention").fire("change");
    assert.equal(filtered.elements.items.hidden, false, "turning the filter off preserves the visible rows while refreshing");
    assert.equal(filtered.elements.items.children[0].dataset.itemKey, "priority|", "the current rows and any retry action remain reachable while a refresh is pending");
  }
  {
    // Same-label physical kits retain their configured kit_id order number when filtering hides
    // the first kit or Priority changes which kit appears first.
    const run = checklist();
    const firstKit = {...row, item_id: "same-label-first", kit_id: "kit-a", kit_label: "Medical kit",
      compartment_id: "cab", item_attention: "CLEAR", needs_action: false};
    const secondKit = {...row, item_id: "same-label-second", kit_id: "kit-b", kit_label: "Medical kit",
      compartment_id: "cab", item_attention: "ATTENTION", needs_action: true};
    const group = {key: "compartment:cab", label: "Cab", total: 2, checked: 0, due: 1, due_soon: 0,
      overdue: 0, not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0};
    run.context.testUI.setRows([firstKit, secondKit]); run.context.testUI.setGroups([group]);
    run.context.testUI.setLayout("COMPARTMENTS"); run.context.testUI.selectGroup(group.key, group);
    run.get("only-attention").checked = true; run.get("only-attention").fire("change");
    let titles = run.elements.items.children.filter(node => node.dataset.groupHeaderKey).map(node => findClass(node, "kit-group-title").textContent);
    assert.deepEqual(titles, ["Kit instance: Medical kit (2)"], "the second kit keeps its number when the first is filtered out");
    run.get("only-attention").checked = false; run.get("only-attention").fire("change");
    titles = run.elements.items.children.filter(node => node.dataset.groupHeaderKey).map(node => findClass(node, "kit-group-title").textContent);
    assert.deepEqual(titles, ["Kit instance: Medical kit (1)", "Kit instance: Medical kit (2)"], "restoring all rows preserves the same physical kit numbers");
    run.get("view-priority").fire("click");
    titles = run.elements.items.children.filter(node => node.dataset.groupHeaderKey).map(node => findClass(node, "kit-group-title").textContent);
    assert.deepEqual(titles, ["Kit instance: Medical kit (2)", "Kit instance: Medical kit (1)"], "Priority reorders kits without renaming them");
  }
  {
    // Issue #881: exercise the full layout × order × filter matrix with actionable, ordinary,
    // and suspended rows so neither layout drops the same configured-order or filter semantics.
    for (const layout of ["FLAT", "COMPARTMENTS"]) {
      for (const view of ["NORMAL", "PRIORITY"]) {
        for (const needsAttention of [false, true]) {
          const run = checklist("OPEN", {view});
          const ordinary = {...row, item_id: "ordinary", kit_id: null, kit_label: null,
            compartment_id: "ordinary", compartment_label: "Cab 2", item_attention: "CLEAR", needs_action: false};
          const due = {...row, item_id: "due", kit_id: null, kit_label: null,
            compartment_id: "due", compartment_label: "Cab 10", item_attention: "CLEAR", needs_action: true};
          const attention = {...row, item_id: "attention", kit_id: null, kit_label: null,
            compartment_id: "attention", compartment_label: "Cab 3", item_attention: "ATTENTION", needs_action: false};
          const suspended = {...row, item_id: "suspended", kit_id: null, kit_label: null,
            compartment_id: "suspended", compartment_label: "Cab 4", item_attention: "ATTENTION", needs_action: false, check_suspended: true};
          const rows = [ordinary, due, attention, suspended];
          const groups = rows.map(value => ({key: "compartment:" + value.compartment_id, label: value.compartment_label,
            total: 1, checked: 0, due: value.needs_action ? 1 : 0, due_soon: 0, overdue: 0,
            not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0}));
          run.context.testUI.setRows(rows); run.context.testUI.setGroups(groups); run.context.testUI.render();
          run.context.testUI.setLayout(layout);
          if (needsAttention) {
            run.get("only-attention").checked = true; run.get("only-attention").fire("change");
          }
          if (layout === "COMPARTMENTS") {
            run.context.testUI.selectGroup("compartment:ordinary", groups[0]);
          }
          const expected = needsAttention
            ? (view === "PRIORITY" ? ["attention", "due"] : ["due", "attention"])
            : (view === "PRIORITY" ? ["attention", "suspended", "due", "ordinary"] : ["ordinary", "due", "attention", "suspended"]);
          assert.deepEqual(run.elements.items.children.filter(item => item.dataset.itemKey).map(item => item.dataset.itemKey),
            layout === "FLAT" ? expected.map(id => id + "|") : (needsAttention ? [] : ["ordinary|"]),
            "row order and filtering stay consistent in " + layout + "/" + view);
          const visibleCards = run.get("area-cards").children.map(card => findClass(card, "area-card-title").textContent);
          const expectedCards = layout === "FLAT" ? [] : needsAttention
            ? (view === "PRIORITY" ? ["Cab 3", "Cab 10"] : ["Cab 10", "Cab 3"])
            : (view === "PRIORITY" ? ["Cab 3", "Cab 4", "Cab 10", "Cab 2"] : ["Cab 2", "Cab 10", "Cab 3", "Cab 4"]);
          assert.deepEqual(visibleCards, expectedCards, "area ordering and attention filtering agree in " + layout + "/" + view);
        }
      }
    }
  }
  {
    // Issue #278 A: a save costs its saver one checklist read, not two, whichever arrives first,
    // the save's answer or its own push. Other people's hints are still read, never lost.
    const scenario = () => {
      const run = checklist(), clock = [];
      run.context.setTimeout = (fn, ms) => { clock.push({fn, ms: ms || 0, live: true}); return clock.length; };
      run.context.clearTimeout = id => { if (clock[id - 1]) clock[id - 1].live = false; };
      run.context.testUI.setRows([row]); run.context.testUI.render();
      const isRead = r => !r.body && String(r.url).startsWith("/checklist");
      const answered = new Set();
      const reads = () => run.requests.filter(isRead).length;
      // Run due timers (up to `upTo` ms) and answer each new read, until nothing is left to do.
      const settle = async (upTo = Infinity) => {
        for (let busy = true; busy;) {
          busy = false;
          for (const timer of clock) {
            if (timer.live && timer.ms <= upTo) { timer.live = false; timer.fn(); busy = true; }
          }
          for (const read of run.requests.filter(isRead)) {
            if (!answered.has(read)) {
              answered.add(read); busy = true;
              response(read, 200, {status: "OK", items: [row], group_progress: [], vehicle_status: {status: "IN_SERVICE"}});
            }
          }
          await tick(); await tick();
        }
      };
      const push = (message) => run.sockets[0].onmessage({data: JSON.stringify(message)});
      const save = () => { findAction(run.elements.items.children[0], "pass").fire("click"); return run.posts().at(-1); };
      const commit = (post, checkId) => response(post, 201, {status: "COMMITTED", result: {check_id: checkId, outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:00Z"}});
      return {run, settle, reads, push, save, commit};
    };
    {
      const t = scenario();
      const post = t.save();
      t.push({type: "vehicle.update", event_id: "mine-1", kind: "check.recorded"});   // push first
      t.commit(post, "mine-1"); await tick();
      await t.settle();
      assert.equal(t.reads(), 1, "own push before the answer: one read");
    }
    {
      const t = scenario();
      const post = t.save();
      t.commit(post, "mine-2"); await tick();
      await t.settle();
      t.push({type: "vehicle.update", event_id: "mine-2", kind: "check.recorded"});   // answer first
      await t.settle();
      assert.equal(t.reads(), 1, "own push after the answer: one read");
      t.push({type: "vehicle.update", event_id: "other-1", kind: "check.recorded"});
      await t.settle(250);
      assert.equal(t.reads(), 2, "another person's hint is read 250 ms later");
      t.push({type: "vehicle.update", event_id: "mine-2", kind: "check.recorded"});
      await t.settle();
      assert.equal(t.reads(), 3, "an own event is skipped once only; a repeat is treated as a hint");
    }
    {
      const t = scenario();
      const post = t.save();
      t.push({type: "vehicle.update", event_id: "other-2", kind: "check.recorded"});
      await t.settle(250);
      assert.equal(t.reads(), 0, "a hint during an unanswered save waits for that save's read");
      t.commit(post, "mine-3"); await tick();
      await t.settle();
      assert.equal(t.reads(), 1, "the committed save's read covers the hint that arrived before it");
    }
    {
      const t = scenario();
      const post = t.save();
      t.push({type: "vehicle.update", event_id: "other-3", kind: "deficiency.changed"});
      response(post, 400, {status: "REJECTED", code: "VALIDATION_FAILED"}); await tick();
      await t.settle(250);
      assert.equal(t.reads(), 1, "a refused save leaves no read of its own, so the waiting hint is read");
    }
    {
      const t = scenario();
      t.save();   // never answered
      t.push({type: "vehicle.update", event_id: "other-4", kind: "check.recorded"});
      await t.settle(250);
      assert.equal(t.reads(), 0);
      await t.settle(1999);
      assert.equal(t.reads(), 0);
      await t.settle(2000);
      assert.equal(t.reads(), 1, "a hint is read within 2 s (SPEC §17.3) even if a save's answer never comes");
    }
    {
      const t = scenario();
      t.push({type: "connection.ready", vehicle_id: "vehicle"});
      await t.settle();
      assert.equal(t.reads(), 0, "connection.ready is not a change; onopen already re-reads");
      t.run.sockets[0].onmessage({data: "not json"});
      await t.settle();
      assert.equal(t.reads(), 1, "an unreadable frame is still treated as a hint");
    }
    {
      // Only the newest 50 own check ids are kept; an older own push costs one read, nothing worse.
      const t = scenario();
      for (let n = 0; n < 51; n += 1) {
        const post = t.save();
        t.commit(post, "own-" + n); await tick();
        await t.settle();
      }
      const before = t.reads();
      t.push({type: "vehicle.update", event_id: "own-50", kind: "check.recorded"});
      await t.settle();
      assert.equal(t.reads(), before, "a recent own push is still skipped");
      t.push({type: "vehicle.update", event_id: "own-0", kind: "check.recorded"});
      await t.settle();
      assert.equal(t.reads(), before + 1, "a forgotten own push is read like any hint");
    }
  }
  {
    // Issue #278 B: a hint naming its item re-reads only that item's rows and patches them, with
    // group progress recounted as the server counts it; anything else re-reads the whole list.
    const make = (id, compartment, state, extra = {}) => ({...row, item_id: id, item_label: "Item " + id, kit_id: null, kit_label: null,
      compartment_id: compartment, compartment_label: "Compartment " + compartment, obligation_state: state, deficiencies: [], ...extra});
    const base = [make("a", "c1", "DUE"), make("b", "c1", "SATISFIED"), make("c", "c2", "OVERDUE"),
      make("d", "c2", "DUE", {kit_presence: true, kit_id: "kit-d"})];
    const serverGroups = list => {
      // Hand-written from cya/attention/checklist.py _group_progress, for these fixtures.
      const out = [];
      for (const r of list) {
        let g = out.find(x => x.key === "compartment:" + r.compartment_id);
        if (!g) { g = {key: "compartment:" + r.compartment_id, label: r.compartment_label, total: 0, checked: 0, due: 0, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0, ids: new Set()}; out.push(g); }
        g.total += 1;
        g[{SATISFIED: "checked", DUE: "due", CURRENT: "due_soon", OVERDUE: "overdue", UPCOMING: "not_due"}[r.obligation_state]] += 1;
        for (const d of r.deficiencies) g.ids.add(d.id);
      }
      return out.map(({ids, ...g}) => ({...g, open_deficiencies: ids.size}));
    };
    const scenario = async (extra = {}, initialGroups) => {
      const run = checklist("OPEN", extra), clock = [];
      run.context.setTimeout = (fn, ms) => { clock.push({fn, ms: ms || 0, live: true}); return clock.length; };
      run.context.clearTimeout = id => { if (clock[id - 1]) clock[id - 1].live = false; };
      const isRead = r => !r.body && String(r.url).startsWith("/checklist");
      const reads = () => run.requests.filter(isRead);
      const fire = async (upTo = Infinity) => {
        for (const timer of clock) if (timer.live && timer.ms <= upTo) { timer.live = false; timer.fn(); }
        await tick(); await tick();
      };
      const itemsOf = read => { const m = String(read.url).match(/item_ids=([^&]*)/); return m ? decodeURIComponent(m[1]).split(",") : null; };
      const answer = async (read, items, groups) => {
        response(read, 200, {status: "OK", items, group_progress: groups === undefined ? serverGroups(items) : groups, vehicle_status: {status: "IN_SERVICE"}});
        await tick(); await tick();
      };
      run.context.testUI.reload();
      await answer(reads()[0], base, initialGroups);
      const push = message => run.sockets[0].onmessage({data: JSON.stringify(message)});
      return {run, reads, fire, itemsOf, answer, push, groups: () => JSON.parse(JSON.stringify(run.context.testUI.groups()))};
    };
    {
      const t = await scenario();
      assert.deepEqual(t.groups(), serverGroups(base));
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});
      await t.fire(250);
      assert.equal(t.reads().length, 2);
      assert.deepEqual(t.itemsOf(t.reads()[1]), ["a"], "an item hint reads only that item");
      assert(String(t.reads()[1].url).includes("session_id=session"), "the item read keeps the session's own rows");
      const fresh = make("a", "c1", "SATISFIED", {deficiencies: [{id: "def-1", status: "OPEN", summary: "s", severity_code: "HIGH", severity_label: "High", reported_at: "2026-06-01T00:00:00Z"}]});
      await t.answer(t.reads()[1], [fresh], null);
      const expected = [fresh, ...base.slice(1)];
      assert.deepEqual(t.groups(), serverGroups(expected), "group progress is recounted exactly as the server counts it");
      assert.equal(t.run.elements.items.children.length > 0, true);
      await t.fire();
      assert.equal(t.reads().length, 2, "a patched item needs no further read");
    }
    {
      const byPosition = serverGroups(base).reverse();
      const t = await scenario({}, byPosition);
      assert.deepEqual(t.groups().map(group => group.key), byPosition.map(group => group.key));
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});
      await t.fire(250);
      await t.answer(t.reads()[1], [make("a", "c1", "SATISFIED")], null);
      assert.deepEqual(
        t.groups().map(group => group.key),
        byPosition.map(group => group.key),
        "a partial item read recounts group progress without replacing server position order"
      );
    }
    {
      const byPosition = serverGroups(base).reverse();
      const t = await scenario({view: "PRIORITY"}, byPosition);
      t.run.context.testUI.setLayout("COMPARTMENTS");
      assert.deepEqual(
        t.run.get("area-cards").children.map(card => findClass(card, "area-card-title").textContent),
        byPosition.map(group => group.label),
        "Priority keeps position order within the same attention rank"
      );
    }
    {
      const t = await scenario();
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});
      t.push({type: "vehicle.update", event_id: "e2", kind: "check.recorded", item_id: "c"});
      await t.fire(250);
      assert.deepEqual(t.itemsOf(t.reads()[1]).sort(), ["a", "c"], "hints within the debounce share one read");
      await t.answer(t.reads()[1], [make("a", "c1", "SATISFIED"), make("c", "c2", "SATISFIED"), make("c", "c2", "DUE", {kit_id: "new-kit"})], null);
      await t.fire();
      assert.equal(t.reads().length, 3, "a row the page does not hold means the whole list is read");
      assert.equal(t.itemsOf(t.reads()[2]), null);
    }
    for (const message of [
      {type: "vehicle.update", event_id: "e1", kind: "check.recorded"},
      {type: "vehicle.update", event_id: "e1", kind: "deficiency.changed", item_id: "a"},
      {type: "vehicle.update", event_id: "e1", kind: "status.changed"},
    ]) {
      const t = await scenario();
      t.push({type: "vehicle.update", event_id: "e0", kind: "check.recorded", item_id: "a"});
      t.push(message);
      await t.fire(250);
      assert.equal(t.reads().length, 2);
      assert.equal(t.itemsOf(t.reads()[1]), null, "a hint that names no item, or another kind, reads the whole list: " + JSON.stringify(message));
    }
    {
      const t = await scenario();
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});
      await t.fire(250);
      response(t.reads()[1], 503, {status: "REJECTED", code: "RETRY_LATER"}); await tick(); await tick();
      assert.equal(t.run.get("stale").hidden, false);
      t.push({type: "vehicle.update", event_id: "e2", kind: "check.recorded", item_id: "b"});
      await t.fire(250);
      assert.deepEqual(t.itemsOf(t.reads()[2]).sort(), ["a", "b"], "a failed item read stays owed");
    }
    {
      const t = await scenario({needs_attention_only: true});
      assert.match(t.reads()[0].url, /view=NORMAL&needs_attention_only=false/, "a saved attention preference still loads complete configured-order rows");
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});
      await t.fire(250);
      assert.deepEqual(t.itemsOf(t.reads()[1]), ["a"], "client-side filtering keeps the complete row set available for a partial item read");
    }
    {
      const t = await scenario();
      t.run.context.testUI.setRows(base); t.run.context.testUI.render();
      const tap = id => findAction(t.run.elements.items.children.find(n => n.dataset.itemKey && n.dataset.itemKey.startsWith(id + "|")), "pass").fire("click");
      tap("b");
      response(t.run.posts().at(-1), 201, {status: "COMMITTED", result: {check_id: "mine-b", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
      await t.fire(0);
      assert.deepEqual(t.itemsOf(t.reads()[1]), ["b"], "the saver re-reads only the saved item");
      await t.answer(t.reads()[1], [make("b", "c1", "SATISFIED")], null);
      tap("d");
      response(t.run.posts().at(-1), 201, {status: "COMMITTED", result: {check_id: "mine-d", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:00Z"}}); await tick();
      await t.fire(0);
      assert.equal(t.itemsOf(t.reads()[2]), null, "a kit presence save re-reads the whole list");
    }
    {
      const t = await scenario();
      t.run.sockets[0].onopen();
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});
      await t.fire();
      assert.equal(t.itemsOf(t.reads()[1]), null, "a reconnect's reconciliation is always the whole list");
    }
    // SPEC 8.3.0 §17.3: rows pushed for this session replace the re-read where a one-row read
    // would be made, and only when read later than the rows shown.
    const rowsScenario = async (extra = {}) => {
      const t = await scenario(extra);
      t.run.sockets[0].onopen(); await t.fire();   // connected: the reconciling read stamps the rows
      response(t.reads().at(-1), 200, {status: "OK", items: base, group_progress: serverGroups(base), vehicle_status: {status: "IN_SERVICE"}, as_of: "2026-06-01T00:00:10Z"});
      await tick(); await tick();
      t.rows = (eventId, item, asOf, extraFields = {}) => t.push({type: "checklist.rows", event_id: eventId, session_id: "session", item_id: item.item_id, as_of: asOf, items: [item], ...extraFields});
      return t;
    };
    {
      const t = await rowsScenario();
      const before = t.reads().length;
      const fresh = make("a", "c1", "SATISFIED");
      t.rows("e1", fresh, "2026-06-01T00:00:20Z");
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});
      await t.fire();
      assert.equal(t.reads().length, before, "pushed rows replace another crew member's re-read");
      assert.deepEqual(t.groups(), serverGroups([fresh, ...base.slice(1)]), "the pushed row is shown and counted");
    }
    {
      const t = await rowsScenario();
      const before = t.reads().length;
      t.rows("e1", make("a", "c1", "SATISFIED"), "2026-06-01T00:00:05Z");   // read before the rows shown
      assert.deepEqual(t.groups(), serverGroups(base), "older rows never replace newer ones");
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});
      await t.fire(250);
      assert.equal(t.reads().length, before + 1, "rows not applied cover nothing: the hint reads");
      assert.deepEqual(t.itemsOf(t.reads().at(-1)), ["a"]);
    }
    {
      // Codex review (#296): read instants within one millisecond tie under Date.parse, so they
      // are not applied, and the hint still reads.
      const t = await rowsScenario();
      const before = t.reads().length;
      t.rows("e1", make("a", "c1", "SATISFIED"), "2026-06-01T00:00:10.000400Z");
      assert.deepEqual(t.groups(), serverGroups(base), "a tied read is not applied");
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});
      await t.fire(250);
      assert.equal(t.reads().length, before + 1, "and the hint reads");
    }
    {
      const t = await rowsScenario();
      t.rows("e1", make("a", "c1", "SATISFIED"), "2026-06-01T00:00:20Z", {session_id: "another"});
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});
      await t.fire(250);
      assert.deepEqual(t.itemsOf(t.reads().at(-1)), ["a"], "rows for another session are ignored: the hint reads");
    }
    {
      const t = await rowsScenario({needs_attention_only: true});
      const before = t.reads().length;
      t.rows("e1", make("a", "c1", "SATISFIED"), "2026-06-01T00:00:20Z");
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});
      await t.fire(250);
      assert.equal(t.reads().length, before, "a client-filtered list applies pushed rows without a redundant read");
      assert.deepEqual(t.groups(), serverGroups([make("a", "c1", "SATISFIED"), ...base.slice(1)]), "pushed rows update complete group progress under a client-side filter");
    }
    {
      const t = await rowsScenario();
      t.run.context.testUI.setRows(base); t.run.context.testUI.render();
      const tap = id => findAction(t.run.elements.items.children.find(n => n.dataset.itemKey && n.dataset.itemKey.startsWith(id + "|")), "pass").fire("click");
      const before = t.reads().length;
      tap("b");
      t.rows("mine-b", make("b", "c1", "SATISFIED"), "2026-06-01T00:00:20Z");   // the rows come with the answer
      response(t.run.posts().at(-1), 201, {status: "COMMITTED", result: {check_id: "mine-b", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:19Z"}}); await tick();
      t.push({type: "vehicle.update", event_id: "mine-b", kind: "check.recorded", item_id: "b"});
      await t.fire();
      assert.equal(t.reads().length, before, "the saver shows its own pushed rows and makes no read");
      tap("b");
      response(t.run.posts().at(-1), 201, {status: "COMMITTED", result: {check_id: "mine-b2", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:29Z"}}); await tick();
      await t.fire(0);
      assert.equal(t.reads().length, before, "the saver waits briefly for its rows");
      await t.fire(1000);
      assert.deepEqual(t.itemsOf(t.reads().at(-1)), ["b"], "without them it reads the item, as before");
      response(t.reads().at(-1), 200, {status: "OK", items: [make("b", "c1", "SATISFIED")], group_progress: null, vehicle_status: {status: "IN_SERVICE"}, as_of: "2026-06-01T00:00:30Z"});
      await tick(); await tick();
      const reads = t.reads().length;
      tap("b");
      response(t.run.posts().at(-1), 201, {status: "COMMITTED", result: {check_id: "mine-b3", outcome: "PASSED", server_recorded_at: "2026-06-01T00:00:01Z"}}); await tick();
      t.rows("mine-b3", make("b", "c1", "SATISFIED"), "2026-06-01T00:00:01Z");   // older than the rows shown
      await t.fire(0);
      assert.equal(t.reads().length, reads + 1, "own rows not applied: the saver reads at once");
    }
    {
      const t = await rowsScenario();
      t.push({type: "vehicle.update", event_id: "e1", kind: "check.recorded", item_id: "a"});   // no rows: a read
      await t.fire(250);
      const inFlight = t.reads().at(-1);
      const pushed = make("a", "c1", "SATISFIED");
      t.rows("e2", pushed, "2026-06-01T00:00:30Z");   // pushed while that read is in flight
      response(inFlight, 200, {status: "OK", items: [make("a", "c1", "OVERDUE")], group_progress: null, vehicle_status: {status: "IN_SERVICE"}, as_of: "2026-06-01T00:00:25Z"});
      await tick(); await tick();
      assert.deepEqual(t.groups(), serverGroups([pushed, ...base.slice(1)]), "a read that started earlier never shows older rows");
    }
  }
  {
    // Issue #9 B6 (SPEC 8.0.0 REC-5, LATE-4 to LATE-8): paper mode. Each tap saves one check
    // naming the batch and never a session; the screen reads the sheet's printed version.
    const paperConfig = {session_id: undefined, paper_entry: {batch_id: "batch", performed_at: "2026-06-02T10:15:00Z",
      performed_label: "2026-06-02 06:15", performers: ["Synthetic A", "Synthetic <b>B</b>"], has_records: false}};
    const run = checklist("OPEN", paperConfig), item = () => run.elements.items.children[0];
    run.get("paper-print-offer").hidden = true; run.context.testUI.setLayout("FLAT");
    assert.equal(run.get("paper-performers").textContent, "Synthetic A, Synthetic <b>B</b>", "performers are text, never markup");
    run.context.testUI.reload();
    const read = run.requests.at(-1);
    assert.equal(read.url, "/checklist?view=NORMAL&needs_attention_only=false&paper_entry_batch_id=batch");
    const open = {...row, obligation_state: "DUE", latest_check_id: null, latest_check_outcome: null, paper_entry_check: null};
    run.context.testUI.setRows([open]); run.context.testUI.render();
    assert.equal(findClass(item(), "window-status"), null, "paper mode shows no current-window state");
    assert.deepEqual(marked(item()), [], "nothing copied yet, nothing marked");
    findAction(item(), "pass").fire("click");
    const sent = run.posts()[0];
    assert.equal(sent.body.paper_entry_batch_id, "batch");
    assert.equal("session_id" in sent.body, false, "a paper check names no session");
    assert.equal(sent.body.purpose, "ROUTINE"); assert.equal(sent.body.checklist_version_id, "version");
    assert.equal(run.get("paper-print-offer").hidden, true, "no offer before an acknowledged record");
    response(sent, 201, {status: "COMMITTED", result: {check_id: "paper-1", outcome: "PASSED", server_recorded_at: "2026-06-03T12:00:00Z",
      paper_entry: {batch_id: "batch", performed_at: "2026-06-02T10:15:00Z"}}}); await tick();
    assert.equal(findClass(item(), "save-state").textContent,
      "✓Saved: Pass. Saved as performed 2026-06-02T10:15:00.000Z; entered 2026-06-03T12:00:00.000Z");
    assert.deepEqual(marked(item()), ["pass"], "the copied result is marked on its button");
    assert.equal(run.get("paper-print-offer").hidden, false, "the first acknowledged record offers a fresh print");
    const announced = run.get("paper-print-status").textContent;
    assert.ok(announced.includes("print a fresh outage sheet"), announced);
    assert.notEqual(run.document.activeElement, run.get("paper-print-offer"), "the offer takes no focus");
    run.get("paper-print-status").textContent = "";
    run.get("paper-print-dismiss").fire("click");
    assert.equal(run.get("paper-print-offer").hidden, true);
    assert.equal(run.document.activeElement, run.get("paper-banner-heading"), "Dismiss returns focus to the banner");
    run.context.testUI.setRows([{...open, latest_check_id: "x"}]); run.context.testUI.render();
    findAction(item(), "failed").fire("click");
    response(run.requests.at(-1), 200, {status: "OK", suggestions: []}); await tick();
    newReport(run); run.get("outcome-form").fire("submit"); flushFrames(run);
    response(run.posts().at(-1), 201, {status: "COMMITTED", result: {check_id: "paper-2", outcome: "FAILED", server_recorded_at: "2026-06-03T12:01:00Z",
      paper_entry: {batch_id: "batch", performed_at: "2026-06-02T10:15:00Z"}}}); await tick();
    assert.equal(run.get("paper-print-offer").hidden, true, "the offer is made once per batch");
    assert.equal(run.get("paper-print-status").textContent, "", "and announced once");
    // After a reload the server's copied check is shown, whatever the window state.
    const fresh = checklist("OPEN", paperConfig), freshItem = () => fresh.elements.items.children[0];
    fresh.context.testUI.setLayout("FLAT");
    fresh.context.testUI.setRows([{...open, obligation_state: "SATISFIED", obligation_outcome: "PASSED", latest_check_id: "live", latest_check_outcome: "PASSED",
      paper_entry_check: {check_id: "paper-2", outcome: "FAILED"}}]); fresh.context.testUI.render();
    assert.deepEqual(marked(freshItem()), ["failed"], "the sheet's copied Fail is marked, not the window's Pass");
    assert.equal(findClass(freshItem(), "paper-copied").textContent, "✓ Copied from this sheet: Fail");
    assert.equal(findClass(freshItem(), "paper-copied").children[0].getAttribute("aria-hidden"), "true");
    fresh.context.testUI.setRows([{...open, obligation_state: "SATISFIED", obligation_outcome: "PASSED", latest_check_id: "live", latest_check_outcome: "PASSED"}]);
    fresh.context.testUI.render();
    assert.deepEqual(marked(freshItem()), [], "a window satisfied by another check marks nothing on the sheet");
    assert.equal(findClass(freshItem(), "paper-copied"), null);
    // A refused record says why in plain words; an invalidated batch reloads the screen.
    fresh.context.testUI.startCheck(open, null);
    const before = fresh.requests.length;
    response(fresh.posts().at(-1), 409, {status: "REJECTED", code: "PAPER_BATCH_INVALIDATED"}); await tick();
    assert.equal(fresh.context.testUI.getEntry(open).text, "This paper entry was invalidated. Start a new paper entry from the vehicle page.");
    assert.ok(fresh.timers.length > 0 && fresh.requests.length === before, "a reload is scheduled");
    fresh.context.testUI.startCheck(open, null);
    response(fresh.posts().at(-1), 422, {status: "REJECTED", code: "KIT_MOVED_SINCE_PAPER"}); await tick();
    assert.ok(fresh.context.testUI.getEntry(open).text.includes("left the vehicle"));
  }
  {
    // Paper mode: an earlier record of the batch means no second offer; area cards count what
    // was copied; the readings form names the batch; a conflict names the paper time.
    const paperConfig = {session_id: undefined, paper_entry: {batch_id: "batch", performed_at: "2026-06-02T10:15:00Z",
      performed_label: "2026-06-02 06:15", performers: ["Synthetic A"], has_records: true}};
    const run = checklist("OPEN", paperConfig);
    run.get("paper-print-offer").hidden = true;
    const group = {key: "compartment:compartment-a", label: "Driver-side exterior compartment", total: 2, checked: 0, due: 2, due_soon: 0, overdue: 0, not_due: 0, no_obligation: 0, exceptions: 0, open_deficiencies: 0};
    run.context.testUI.setRows([{...row, paper_entry_check: {check_id: "c", outcome: "PASSED"}}, {...row, item_id: "item-2", paper_entry_check: null}]);
    run.context.testUI.setGroups([group]); run.context.testUI.setLayout("COMPARTMENTS");
    const card = run.get("area-cards").children[0];
    assert.equal(findClass(card, "area-card-summary").textContent, "1 of 2 copied from this sheet");
    assert.equal(findClass(card, "area-card-details"), null, "the window breakdown is left out");
    run.get("odo-value").value = "65000"; run.get("odo-unit").value = "mi";
    run.get("odometer-form").fire("submit");
    assert.deepEqual({...run.posts()[0].body, operation_id: "x"}, {operation_id: "x", vehicle_id: "vehicle", value: "65000", unit: "mi",
      confirm_anomaly: false, paper_entry_batch_id: "batch"});
    response(run.posts()[0], 201, {status: "COMMITTED", result: {server_recorded_at: "2026-06-03T12:00:00Z", paper_entry: {batch_id: "batch", performed_at: "2026-06-02T10:15:00Z"}}}); await tick();
    assert.ok(run.get("odometer-state").querySelector(".save-state-text").textContent.startsWith("Saved as performed 2026-06-02T10:15:00.000Z"));
    assert.equal(run.get("paper-print-offer").hidden, true, "a batch that already had records is not offered a print again");
    run.context.testUI.askConflict(row, {payload: {}}, {check_id: "n", outcome: "PASSED", actor: {display_name: "Synthetic Other"},
      server_recorded_at: "2026-06-03T11:00:00Z", performed_at: "2026-06-02T10:30:00Z"});
    assert.ok(run.get("conflict-text").textContent.includes("(copied from paper; performed 2026-06-02T10:30:00.000Z)"));
  }
  {
    // SPEC 8.0.0 LATE-5: a paper check stays marked Paper entry, with performers and who
    // entered it, in Normal mode too; a live check's line is unchanged.
    const run = checklist(), item = () => run.elements.items.children[0];
    run.context.testUI.setRows([{...row, latest_check_by: "Synthetic Entry", latest_check_paper: {performers: ["Synthetic A", "Synthetic B"],
      entered_by: "Synthetic Entry", entered_at: "2026-06-03T12:00:00Z"}}]); run.context.testUI.render();
    const line = findClass(item(), "last-check");
    assert.equal(line.textContent, "Latest recorded check: Pass at 2026-06-01T00:00:00.000Z Paper entry performed by Synthetic A, Synthetic B; entered by Synthetic Entry at 2026-06-03T12:00:00.000Z");
    assert.equal(findClass(line, "pill-paper").textContent, "Paper entry");
    run.context.testUI.setRows([{...row, latest_check_by: "Synthetic EMT", latest_check_paper: null}]); run.context.testUI.render();
    assert.equal(findClass(item(), "last-check").textContent, "Latest recorded check: Pass by Synthetic EMT at 2026-06-01T00:00:00.000Z");
    assert.ok(findClass(item(), "window-status"), "Normal mode keeps the window state");
    run.context.testUI.reload();
    assert.ok(!run.requests.at(-1).url.includes("paper_entry_batch_id"), "a session read names no batch");
  }
  {
    // Issue #9 B6b, SPEC 8.0.0 INV-8: a paper entry is invalidated with an explanation, posted
    // to the constant path with the batch id as one encoded segment; REC-4 keeps the request.
    const paperForm = data => {
      const run = generic("paper-batch"); delete run.form.dataset.url; Object.assign(run.form.dataset, data);
      field(run.form, "explanation", "");
      return {...run, summary: run.form.querySelector(".workflow-errors")};
    };
    const run = paperForm({batch: "batch/1"});
    run.form.fire("submit");
    assert.equal(run.posts().length, 0, "no explanation, no request");
    assert.equal(run.summary.textContent, "An explanation is required.");
    assert.equal(run.summary.hidden, false);
    assert.equal(run.form.fields.explanation.getAttribute("aria-invalid"), "true");
    run.form.fields.explanation.value = "Synthetic: the time on the entry is wrong.";
    run.form.fire("submit");
    assert.equal(run.summary.hidden, true, "a new attempt clears the summary");
    assert.equal(run.form.fields.explanation.getAttribute("aria-invalid"), null);
    const first = run.posts()[0];
    assert.equal(first.url, "/api/v1/paper-entry-batches/batch%2F1/invalidations");
    assert.deepEqual(Object.keys(first.body).sort(), ["explanation", "operation_id"]);
    assert.equal(first.body.explanation, "Synthetic: the time on the entry is wrong.");
    first.reject(new Error("synthetic lost response")); await tick();
    assert(run.form.querySelector(".workflow-result").textContent.startsWith("Unconfirmed"));
    assert.equal(run.form.fields.explanation.disabled, true, "the kept request cannot be edited");
    run.form.fire("submit");
    assert.equal(run.posts()[1].url, first.url);
    assert.deepEqual(run.posts()[1].body, first.body, "the retry is identical");
    response(run.posts()[1], 503, {status: "REJECTED", code: "RETRY_LATER"}); await tick();
    run.form.fire("submit");
    assert.deepEqual(run.posts()[2].body, first.body, "a 503 is not a definite answer");
    response(run.posts()[2], 409, {status: "REJECTED", code: "BATCH_INVALIDATED", field_errors: []}); await tick();
    assert.equal(run.summary.textContent, "Not saved. This paper entry was already invalidated. Refresh history.");
    assert.equal(run.form.querySelector(".workflow-result").textContent, "");
    run.form.fire("submit");
    assert.notEqual(run.posts()[3].body.operation_id, first.body.operation_id, "after a definite refusal, a new request");
    response(run.posts()[3], 201, {status: "COMMITTED", result: {}}); await tick();
    assert(run.form.querySelector(".workflow-result").textContent.startsWith("Saved"));
    for (const [code, expected] of [
      ["SELF_INVALIDATION_FORBIDDEN", "You entered this paper entry, so you cannot invalidate it. Ask another supervisor or administrator."],
      ["FORBIDDEN", "Only a supervisor or administrator other than the person who entered it can invalidate a paper entry."],
      ["NOT_FOUND", "This paper entry is no longer available. Refresh history."],
      ["PAPER_BATCH_INVALIDATED", "This paper entry was invalidated. Refresh history."],
      ["OPERATION_REUSED", "This operation has different content. Refresh before making another decision."],
    ]) {
      const refused = paperForm({batch: "batch-1"});
      refused.form.fields.explanation.value = "Synthetic reason."; refused.form.fire("submit");
      response(refused.posts()[0], 403, {status: "REJECTED", code}); await tick();
      assert.equal(refused.summary.textContent, "Not saved. " + expected, code);
    }
    {
      const refused = paperForm({batch: "batch-1"});
      refused.form.fields.explanation.value = "Synthetic reason."; refused.form.fire("submit");
      response(refused.posts()[0], 422, {status: "REJECTED", code: "EXPLANATION_REQUIRED", field_errors: [{path: "explanation", code: "EXPLANATION_REQUIRED"}]}); await tick();
      assert.equal(refused.summary.textContent, "Not saved. An explanation is required.");
      assert.equal(refused.form.fields.explanation.getAttribute("aria-invalid"), "true");
    }
    {
      // Issue #317: the error summary offers Sign in again when the sign-in has ended.
      const refused = paperForm({batch: "batch-1"}), linkWhenFocused = [];
      refused.summary.focus = () => { linkWhenFocused.push(refused.summary.children.length); };
      refused.form.fields.explanation.value = "Synthetic reason."; refused.form.fire("submit");
      response(refused.posts()[0], 401, {status: "REJECTED", code: "AUTHENTICATION_REQUIRED"}); await tick();
      assert.equal(refused.summary.textContent, "Not saved. Your sign-in has ended. ");
      assert.equal(refused.summary.children[0].className, "sign-in-again");
      assert.equal(refused.summary.children[0].href, "/auth/login/?next=%2Finspection%2Fsessions%2Fsession%2F");
      assert.deepEqual(linkWhenFocused, [1], "the summary is focused once, with the link already in it");
    }
    for (const unsafe of ["", ".", ".."]) {
      const refused = paperForm({batch: unsafe});
      refused.form.fields.explanation.value = "Synthetic reason."; refused.form.fire("submit");
      assert.equal(refused.posts().length, 0, `no request for the batch id ${JSON.stringify(unsafe)}`);
      assert.equal(refused.summary.textContent, "This record's link is not valid. Refresh history.");
    }
  }
  {
    // A check mistakenly saved in Normal mode names its replacement paper entry (INV-8).
    const paperForm = data => {
      const run = generic("mistaken-normal"); delete run.form.dataset.url; Object.assign(run.form.dataset, data);
      field(run.form, "replacement_paper_entry_batch_id", ""); field(run.form, "explanation", "");
      return {...run, summary: run.form.querySelector(".workflow-errors")};
    };
    const run = paperForm({check: "check-1"});
    run.form.fields.explanation.value = "Synthetic: copied from the outage sheet.";
    run.form.fire("submit");
    assert.equal(run.posts().length, 0);
    assert.equal(run.summary.textContent, "Choose the paper entry that replaces this check.");
    assert.equal(run.form.fields.replacement_paper_entry_batch_id.getAttribute("aria-invalid"), "true");
    run.form.fields.replacement_paper_entry_batch_id.value = "batch-1";
    run.form.fire("submit");
    const first = run.posts()[0];
    assert.equal(first.url, "/api/v1/checks/check-1/invalidations");
    assert.deepEqual(first.body, {operation_id: first.body.operation_id, replacement_paper_entry_batch_id: "batch-1",
      explanation: "Synthetic: copied from the outage sheet."});
    first.reject(new Error("synthetic lost response")); await tick();
    run.form.fire("submit");
    assert.equal(run.posts()[1].url, first.url);
    assert.deepEqual(run.posts()[1].body, first.body, "REC-4: the same request and operation id");
    response(run.posts()[1], 422, {status: "REJECTED", code: "REPLACEMENT_CHECK_MISSING",
      field_errors: [{path: "replacement_paper_entry_batch_id", code: "REPLACEMENT_CHECK_MISSING"}]}); await tick();
    assert.equal(run.summary.textContent, "Not saved. The chosen paper entry has no saved paper check of this same item. Copy it through Paper entry first, or choose another.");
    assert.equal(run.form.fields.replacement_paper_entry_batch_id.getAttribute("aria-invalid"), "true");
    assert.equal(run.form.fields.replacement_paper_entry_batch_id.disabled, false, "a refused choice can be changed");
    run.form.fields.replacement_paper_entry_batch_id.value = "batch-2"; run.form.fire("submit");
    assert.notEqual(run.posts()[2].body.operation_id, first.body.operation_id);
    assert.equal(run.posts()[2].body.replacement_paper_entry_batch_id, "batch-2");
    for (const [code, expected, marked] of [
      ["SELF_INVALIDATION_FORBIDDEN", "You recorded this check, so you cannot invalidate it. Ask another supervisor or administrator.", false],
      ["FORBIDDEN", "Only a supervisor or administrator other than the person who recorded this check can do this.", false],
      ["PAPER_CHECK_NOT_NORMAL", "This check was entered in Paper entry mode. If its time or people are wrong, invalidate its paper entry instead.", false],
      ["REPLACEMENT_NOT_APPLICABLE", "Only a routine check can be replaced by a paper entry.", false],
      ["REPLACEMENT_BATCH_MISMATCH", "The chosen paper entry is for another vehicle. Choose a paper entry of this vehicle.", true],
      ["REPLACEMENT_BATCH_INVALIDATED", "The chosen paper entry was invalidated. Choose another, or copy the sheet again through Paper entry.", true],
      ["REPLACEMENT_PERFORMED_LATER", "The chosen paper entry was performed after this check was saved. Choose the sheet this check was copied from.", true],
      ["REPLACEMENT_CHECK_MISSING", "The chosen paper entry has no saved paper check of this same item. Copy it through Paper entry first, or choose another.", true],
      ["PAPER_BATCH_INVALIDATED", "The chosen paper entry was invalidated. Choose another, or copy the sheet again through Paper entry.", false],
      ["NOT_FOUND", "This check or the chosen paper entry is no longer available. Refresh history.", false],
      ["CHAIN_INVALIDATED", "This chain was invalidated. Record a fresh check instead.", false],
      ["EXPLANATION_REQUIRED", "An explanation is required.", false],
    ]) {
      const refused = paperForm({check: "check-1"});
      refused.form.fields.replacement_paper_entry_batch_id.value = "batch-1";
      refused.form.fields.explanation.value = "Synthetic reason."; refused.form.fire("submit");
      response(refused.posts()[0], 422, {status: "REJECTED", code, field_errors: []}); await tick();
      assert.equal(refused.summary.textContent, "Not saved. " + expected, code);
      assert.equal(refused.form.fields.replacement_paper_entry_batch_id.getAttribute("aria-invalid"), marked ? "true" : null, code);
    }
    const unsafe = paperForm({check: ".."});
    unsafe.form.fields.replacement_paper_entry_batch_id.value = "batch-1";
    unsafe.form.fields.explanation.value = "Synthetic reason."; unsafe.form.fire("submit");
    assert.equal(unsafe.posts().length, 0, "a '..' check id never posts");
  }
  {
    // Issue #880: the shared reading of dates and values (EXD-2, MSL-1, MSL-2).
    const o = checklist().window.CyaObservation, read = text => { const f = o.readDate(text); return f && f.date; };
    for (const [typed, date] of [["02/2028", "2028-02-29"], ["2/2027", "2027-02-28"], ["032027", "2027-03-31"], ["2027-03", "2027-03-31"],
      ["03/15/2027", "2027-03-15"], ["03152027", "2027-03-15"], ["2027-03-15", "2027-03-15"]]) assert.equal(read(typed), date, typed);
    for (const typed of ["", "03/27", "13/2027", "02/30/2027", "00/2027", "soon", "2027", "03/15/27"]) assert.equal(read(typed), null, typed);
    assert(/2027-03-31 \(last day of the month\)/.test(o.dateHint("03/2027")));
    const bounds = {lowest: {value: "0.5", inclusive: false}, highest: {value: "2200", inclusive: true}};
    for (const [value, ok] of [["0.5", false], ["0.50", false], ["0.5000000001", true], ["2200.0", true], ["2200.0000000001", false], ["-1", false]]) assert.equal(o.within(bounds, value), ok, value);
    assert.equal(o.accepts({step: "0.1"}, "0.3"), true, "steps are exact, not floating point");
    assert.equal(o.accepts({step: "50"}, "525"), false);
    assert.equal(o.accepts({choices: [{label: "1/2", value: "0.5"}]}, "0.50"), true);
    assert.equal(o.limitsText(bounds, "tanks"), "More than 0.5 and at most 2200 tanks");
  }
  {
    // Issue #880: a tracked item sends its date; the date on file is shown and only confirmed by its own button.
    const show = (extra, config) => {
      const run = checklist("OPEN", config), item = {...row, obligation_state: "DUE", expiration_tracked: true,
        date_in_use: {expires_on: "2199-03-31", expired: false, read_at: "2026-05-01T00:00:00Z", read_by: ["Sam Example"], source: "check"}, ...extra};
      if (config) run.get("layout-flat").fire("click");
      run.context.testUI.setRows([item]); run.context.testUI.render();
      const find = action => findAction(run.elements.items, action);
      const type = (action, value, event = "input") => { const node = find(action); node.value = value; node.fire(event); };
      return {run, item, find, type, error: () => run.context.testUI.getEntry(item).text};
    };
    {
      const t = show({});
      assert(/on file: 2199-03-31, read .* by Sam Example/.test(t.run.elements.items.textContent), "date in use, when and by whom");
      assert.equal(t.find("expiration").value, "", "the date on file is never filled in");
      t.find("pass").fire("click");
      assert.equal(t.run.posts().length, 0); assert(/Enter the earliest expiration date/.test(t.error()));
      t.type("expiration", "03/2198");
      assert(/2198-03-31 \(last day of the month\)/.test(t.run.elements.items.textContent), "the full date shows before saving");
      t.find("pass").fire("click");
      assert.equal(t.run.posts()[0].body.expiration_date, "2198-03-31"); assert.equal(t.run.posts()[0].body.outcome, "PASSED");
      assert.equal("no_date_reason" in t.run.posts()[0].body, false);
    }
    {
      const t = show({}); t.find("same-date").fire("click");
      assert.equal(t.run.posts().length, 0, "confirming records nothing by itself");
      t.find("pass").fire("click"); assert.equal(t.run.posts()[0].body.expiration_date, "2199-03-31");
    }
    {
      const t = show({kind: "QUANTITY", expected_quantity: 2, allowed_outcomes: ["PASSED", "UNABLE_TO_INSPECT"]});
      t.type("observation", "2"); t.type("expiration", "01/2020"); t.find("record").fire("click");
      assert.equal(t.run.posts().length, 0); assert.equal(t.run.get("outcome-dialog").open, true, "an expired date asks for its problem");
      assert(/expired on 2020-01-31/.test(t.run.get("outcome-why").textContent));
      const form = t.run.get("outcome-form"); t.run.get("outcome-existing").value = "problem"; form.fire("submit");
      const sent = t.run.posts()[0].body;
      assert.deepEqual([sent.outcome, sent.quantity, sent.expiration_date], ["FAILED", 2, "2020-01-31"]);
    }
    {
      const t = show({kind: "QUANTITY", expected_quantity: 0}); t.type("observation", "0"); t.find("record").fire("click");
      assert.equal(t.run.posts()[0].body.no_date_reason, "NO_UNITS", "no unit, no date asked");
    }
    {
      const t = show({}); t.type("no-date", "UNREADABLE", "change"); t.find("failed").fire("click");
      t.run.get("outcome-existing").value = "problem"; t.run.get("outcome-form").fire("submit");
      assert.equal(t.run.posts()[0].body.no_date_reason, "UNREADABLE");
    }
    {
      const t = show({}); t.type("no-date", "UNREADABLE", "change"); t.type("expiration", "03/2198"); t.find("failed").fire("click");
      assert.equal(t.run.posts().length, 0); assert(/not both/.test(t.error()));
    }
    {
      const t = show({}); t.find("unable_to_inspect").fire("click");
      t.run.get("outcome-form").fields.outcome_explanation.value = "Synthetic reason."; t.run.get("outcome-existing").value = "problem";
      t.run.get("outcome-form").fire("submit");
      assert.equal("expiration_date" in t.run.posts()[0].body || "no_date_reason" in t.run.posts()[0].body, false, "Unable has no date");
    }
    {
      const paper = {batch_id: "batch", performed_at: "2020-01-31T10:00:00Z", performers: [], has_records: false};
      const t = show({}, {paper_entry: paper, session_id: null});
      assert.equal(t.find("same-date"), null, "paper entry never confirms the date on file");
      t.type("expiration", "01/2020"); t.find("pass").fire("click");
      assert.equal(t.run.posts()[0].body.outcome, "PASSED", "paper is judged by the day the work was done");
    }
    {
      const fuel = {kind: "MEASUREMENT", unit: "tanks", expiration_tracked: false, date_in_use: null,
        measurement_rules: {lowest: {value: "0.5", inclusive: false}, choices: [{label: "1/2", value: "0.5"}, {label: "5/8", value: "0.625"}]}};
      const t = show(fuel);
      assert.equal(t.find("record").textContent, "Record value"); assert.equal(t.find("expiration"), null);
      t.type("observation", "0.625", "change"); t.find("record").fire("click");
      assert.deepEqual({...t.run.posts()[0].body.measurement}, {value: "0.625", unit: "tanks"});
      const low = show(fuel); low.type("observation", "0.5", "change"); low.find("record").fire("click");
      assert.equal(low.run.posts().length, 0); assert(/more than 0.5 tanks/.test(low.run.get("outcome-why").textContent));
      const stepped = show({...fuel, measurement_rules: {step: "50"}}); stepped.type("observation", "525"); stepped.find("record").fire("click");
      assert.equal(stepped.run.posts().length, 0); assert(/steps of 50/.test(stepped.error()), "off-step is refused, never rounded");
    }
  }
  console.log("Offline workflow script regressions passed: issue #880 dates and measurements, issue #881 independent kit groups and persistence, layout/order/filter combinations, compartment Priority ordering, attention-only behavior, plus paper history, retries, conflicts and permissions.");
})().catch(error => { console.error(error); process.exitCode = 1; });
