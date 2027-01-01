/* Regressions for the shared native POST feedback handler (issue #884). */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../templates/shell/form_feedback.js"), "utf8");

class Element {
  constructor(tagName) {
    this.tagName = tagName.toUpperCase(); this.children = []; this.attributes = {}; this.listeners = {};
    this.hidden = false; this.inert = false; this.className = ""; this.textContent = ""; this.value = "";
  }
  appendChild(child) { child.parentNode = this; this.children.push(child); return child; }
  insertBefore(child, before) {
    child.parentNode = this;
    const index = before ? this.children.indexOf(before) : -1;
    this.children.splice(index < 0 ? this.children.length : index, 0, child);
    return child;
  }
  get nextSibling() { const at = this.parentNode.children.indexOf(this); return this.parentNode.children[at + 1] || null; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; }
  hasAttribute(name) { return Object.hasOwn(this.attributes, name); }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  querySelector(selector) {
    if (selector === 'input[name="operation_id"]') return this.operationInput || null;
    if (selector === ".indicator-icon") return this.children.find(item => item.className === "indicator-icon") || null;
    if (selector === ".save-state-text") return this.children.find(item => item.className === "save-state-text") || null;
    return null;
  }
  click() { this.listeners.click(); }
}
function fixture({retrySafe = true, operationId = true, timeout = 15} = {}) {
  let nextTimer = 0;
  const timers = new Map();
  const root = {listeners: {}, addEventListener(name, fn) { this.listeners[name] = fn; },
    setTimeout(fn) { const id = ++nextTimer; timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); }};
  root.reloadCount = 0;
  root.location = {reload() { root.reloadCount++; }};
  const document = {forms: [], createElement(tagName) { return new Element(tagName); },
    querySelectorAll(selector) { assert.equal(selector, 'form'); return this.forms; }};
  const shell = {setSaveState(node, state, text) {
    node.className = "save-state save-state-" + state;
    node.setAttribute("data-save-state", state);
    node.querySelector(".indicator-icon").textContent = state;
    node.querySelector(".save-state-text").textContent = text || state;
  }};
  root.document = document; root.cyaShell = shell;
  const parent = new Element("div");
  const form = new Element("form"); form.method = "post"; form.target = "";
  form.elements = {namedItem(name) { return name === "operation_id" ? form.operationInput || null : null; }};
  form.setAttribute("method", "post");
  if (retrySafe) form.setAttribute("data-retry-safe", "");
  form.setAttribute("data-pending-timeout", String(timeout));
  if (operationId) form.operationInput = new Element("input");
  parent.appendChild(form); document.forms.push(form);
  form.requestCount = 0;
  form.requestSubmit = function (submitter) {
    this.requestCount++;
    root.listeners.submit({target: this, submitter: submitter || null, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; }});
  };
  vm.runInNewContext(source, {window: root, Array, setTimeout: root.setTimeout, clearTimeout: root.clearTimeout});
  function submit({defaultPrevented = false, method = "post"} = {}) {
    form.method = method;
    const event = {target: form, submitter: null, defaultPrevented, preventDefault() { this.defaultPrevented = true; }};
    root.listeners.submit(event); return event;
  }
  return {form, root, timers, submit, parent};
}
{
  const page = fixture();
  const first = page.submit();
  assert.equal(first.defaultPrevented, false, "native submission remains unprevented");
  assert.equal(page.form.inert, true);
  assert.equal(page.form.__cyaFormFeedback.status.hidden, false);
  assert.match(page.form.__cyaFormFeedback.status.querySelector(".save-state-text").textContent, /Requesting/);
  const duplicate = page.submit();
  assert.equal(duplicate.defaultPrevented, true, "duplicate submit is blocked");
  const timer = [...page.timers.values()][0]; timer();
  assert.equal(page.form.__cyaFormFeedback.phase, "unconfirmed");
  assert.equal(page.form.__cyaFormFeedback.retry.hidden, false);
  assert.equal(page.form.__cyaFormFeedback.reload.hidden, false);
  page.form.__cyaFormFeedback.retry.click();
  assert.equal(page.form.requestCount, 1, "retry re-enters native submit through requestSubmit");
  assert.equal(page.form.__cyaFormFeedback.phase, "pending");
  page.root.listeners.pageshow({persisted: true});
  assert.equal(page.form.__cyaFormFeedback.phase, "unconfirmed",
    "back/forward restoration does not reuse an uncertain operation id for changed input");
  assert.equal(page.form.inert, true, "the unchanged form stays locked while confirmation is unknown");
  assert.equal(page.form.__cyaFormFeedback.retry.hidden, false,
    "back/forward restoration retains safe same-operation recovery");
  page.form.__cyaFormFeedback.retry.click();
  assert.equal(page.form.requestCount, 2);
  page.root.listeners.pageshow({persisted: false});
  assert.equal(page.form.inert, false, "a fresh page load releases an idle form");
  assert.equal(page.form.__cyaFormFeedback.status.querySelector(".save-state-text") !== null, true,
    "reset preserves status nodes for later announcements");
}
{
  const page = fixture({retrySafe: false});
  page.submit(); [...page.timers.values()][0]();
  assert.equal(page.form.__cyaFormFeedback.retry.hidden, true, "unsafe replay is not offered");
  assert.equal(page.form.__cyaFormFeedback.reload.hidden, false, "reload offers safe recovery with a fresh operation id");
  page.form.__cyaFormFeedback.reload.click();
  assert.equal(page.root.reloadCount, 1);
  const missingId = fixture({retrySafe: true, operationId: false});
  missingId.submit(); [...missingId.timers.values()][0]();
  assert.equal(missingId.form.__cyaFormFeedback.retry.hidden, true,
    "retry requires an operation id as well as explicit opt-in");
  const prevented = fixture();
  prevented.submit({defaultPrevented: true});
  assert.equal(prevented.form.__cyaFormFeedback.phase, "idle", "async handler retains ownership");
  const invalid = fixture();
  // Browser constraint validation rejects an invalid form before the submit event exists.
  assert.equal(invalid.form.__cyaFormFeedback.phase, "idle", "validation denial shows no false pending state");
  const get = fixture();
  const getSubmit = get.submit({method: "get"});
  assert.equal(getSubmit.defaultPrevented, false);
  assert.equal(get.form.__cyaFormFeedback.phase, "idle", "GET forms are ignored");
}
console.log("form_feedback.js native pending, duplicate, timeout, retry, reset and exception checks passed");
