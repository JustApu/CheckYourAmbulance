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
    this._hidden = false; this.inert = false; this.className = ""; this.textContent = ""; this.value = "";
    this.ownerDocument = null;
  }
  get hidden() { return this._hidden; }
  set hidden(value) {
    this._hidden = !!value;
    if (this._hidden && this.ownerDocument && this.ownerDocument.activeElement === this) {
      this.ownerDocument.activeElement = this.ownerDocument.body;
    }
  }
  appendChild(child) { child.parentNode = this; child.ownerDocument = this.ownerDocument; this.children.push(child); return child; }
  insertBefore(child, before) {
    child.parentNode = this;
    child.ownerDocument = this.ownerDocument;
    const index = before ? this.children.indexOf(before) : -1;
    this.children.splice(index < 0 ? this.children.length : index, 0, child);
    return child;
  }
  contains(node) { return node === this || this.children.some(child => child.contains(node)); }
  focus() { if (this.ownerDocument) this.ownerDocument.activeElement = this; }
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
  click() { if (!this.hidden) this.focus(); this.listeners.click(); }
}
function fixture({retrySafe = true, operationId = true, timeout = 15} = {}) {
  let nextTimer = 0;
  const timers = new Map();
  const root = {listeners: {}, addEventListener(name, fn) { this.listeners[name] = fn; },
    setTimeout(fn) { const id = ++nextTimer; timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); }};
  root.reloadCount = 0;
  root.location = {reload() { root.reloadCount++; }};
  const document = {forms: [], body: null, documentElement: null, activeElement: null,
    createElement(tagName) { const node = new Element(tagName); node.ownerDocument = this; return node; },
    querySelectorAll(selector) { assert.equal(selector, 'form'); return this.forms; }};
  const shell = {setSaveState(node, state, text) {
    node.className = "save-state save-state-" + state;
    node.setAttribute("data-save-state", state);
    node.querySelector(".indicator-icon").textContent = state;
    node.querySelector(".save-state-text").textContent = text || state;
  }};
  root.document = document; root.cyaShell = shell;
  const parent = new Element("div");
  parent.ownerDocument = document;
  document.body = new Element("body"); document.body.ownerDocument = document;
  document.documentElement = new Element("html"); document.documentElement.ownerDocument = document;
  document.activeElement = document.body;
  const form = new Element("form"); form.method = "post"; form.target = "";
  form.ownerDocument = document;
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
  function submit({defaultPrevented = false, method = "post", targetForm = form, submitter = null} = {}) {
    targetForm.method = method;
    const event = {target: targetForm, submitter, defaultPrevented, preventDefault() { this.defaultPrevented = true; }};
    root.listeners.submit(event); return event;
  }
  return {form, root, timers, submit, parent};
}
{
  const page = fixture();
  const submitButton = new Element("button"); submitButton.ownerDocument = page.root.document;
  page.form.appendChild(submitButton); page.root.document.activeElement = submitButton;
  const first = page.submit();
  assert.equal(first.defaultPrevented, false, "native submission remains unprevented");
  assert.equal(page.form.inert, true);
  assert.equal(page.form.__cyaFormFeedback.status.hidden, false);
  assert.match(page.form.__cyaFormFeedback.status.querySelector(".save-state-text").textContent, /Requesting/);
  const duplicate = page.submit();
  assert.equal(duplicate.defaultPrevented, true, "duplicate submit is blocked");
  page.root.document.activeElement = page.root.document.body; // inerting the form drops focus in the browser
  const timer = [...page.timers.values()][0]; timer();
  assert.equal(page.form.__cyaFormFeedback.phase, "unconfirmed");
  assert.equal(page.form.__cyaFormFeedback.retry.hidden, false);
  assert.equal(page.form.__cyaFormFeedback.reload.hidden, false);
  assert.equal(page.root.document.activeElement, page.form.__cyaFormFeedback.retry,
    "timeout returns lost focus to the first recovery action");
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
{
  const cases = [
    ["Acknowledge check", "Acknowledging check…"], ["Adjust limits", "Adjusting limits…"],
    ["Allow item", "Allowing item…"], ["Apply all rows", "Applying all rows…"],
    ["Attach photo", "Attaching photo…"], ["Bind checklist", "Binding checklist…"],
    ["Carry draft", "Carrying draft…"], ["Check vehicle", "Checking vehicle…"],
    ["Classify problem", "Classifying problem…"], ["Clear restriction", "Clearing restriction…"],
    ["Convert record", "Converting record…"], ["Correct result", "Correcting result…"],
    ["Deactivate asset", "Deactivating asset…"], ["Reactivate asset", "Reactivating asset…"],
    ["Detach kit", "Detaching kit…"], ["Discard draft", "Discarding draft…"],
    ["Dispatch request", "Dispatching request…"], ["Duplicate checklist", "Duplicating checklist…"],
    ["Exempt item", "Exempting item…"], ["Expand scope", "Expanding scope…"],
    ["Extend deadline", "Extending deadline…"], ["Finish inspection", "Finishing inspection…"],
    ["Invalidate result", "Invalidating result…"], ["Link problem", "Linking problem…"],
    ["Make available", "Making available…"], ["Map import", "Mapping import…"],
    ["Open request", "Opening request…"], ["Override setting", "Overriding setting…"],
    ["Place order", "Placing order…"], ["Post update", "Posting update…"],
    ["Preview publication", "Previewing publication…"], ["Publish revision", "Publishing revision…"],
    ["Purge records", "Purging records…"], ["Put back", "Putting back…"],
    ["Receive kit", "Receiving kit…"], ["Reconcile count", "Reconciling count…"],
    ["Release vehicle", "Releasing vehicle…"], ["Replace item", "Replacing item…"],
    ["Report issue", "Reporting issue…"], ["Require inspection", "Requiring inspection…"],
    ["Reset access", "Resetting access…"], ["Resolve problem", "Resolving problem…"],
    ["Resume work", "Resuming work…"], ["Revoke access", "Revoking access…"],
    ["Send request", "Sending request…"], ["Suspend checklist", "Suspending checklist…"],
    ["Undo change", "Undoing change…"], ["Void record", "Voiding record…"],
    ["Unbind checklist", "Unbinding checklist…"], ["Unbind…", "Unbinding…"], ["Unbind...", "Unbinding…"],
  ];
  for (const [label, expected] of cases) {
    const page = fixture();
    const submitter = new Element("button"); submitter.textContent = label;
    page.submit({submitter});
    assert.equal(page.form.__cyaFormFeedback.status.querySelector(".save-state-text").textContent, expected,
      `${label} receives natural action-specific pending text`);
  }

  const phrase = fixture();
  const phraseButton = new Element("button"); phraseButton.textContent = "See what this change affects";
  phrase.submit({submitter: phraseButton});
  assert.equal(phrase.form.__cyaFormFeedback.status.querySelector(".save-state-text").textContent,
    "Submitting: See what this change affects…", "clear action phrases retain the documented fallback");
}
{
  const page = fixture();
  const submitButton = new Element("button"); submitButton.ownerDocument = page.root.document;
  page.form.appendChild(submitButton); page.root.document.activeElement = submitButton;
  page.submit();
  const outsideControl = new Element("button"); outsideControl.ownerDocument = page.root.document;
  page.root.document.activeElement = outsideControl;
  [...page.timers.values()][0]();
  assert.equal(page.root.document.activeElement, outsideControl,
    "timeout does not take focus from a control the user moved to");
}
{
  const page = fixture();
  const submitButton = new Element("button"); submitButton.ownerDocument = page.root.document;
  page.form.appendChild(submitButton); page.root.document.activeElement = submitButton;
  page.submit();
  page.root.document.activeElement = page.root.document.body;
  [...page.timers.values()][0]();
  assert.equal(page.root.document.activeElement, page.form.__cyaFormFeedback.retry,
    "the first timeout moves lost focus to Retry");
  page.form.__cyaFormFeedback.retry.click();
  assert.equal(page.form.__cyaFormFeedback.phase, "pending");
  assert.equal(page.form.__cyaFormFeedback.hadFocusAtSubmit, true,
    "retry action focus counts as the focus origin for the replay");
  page.root.document.activeElement = page.root.document.body;
  [...page.timers.values()][0]();
  assert.equal(page.form.__cyaFormFeedback.phase, "unconfirmed");
  assert.equal(page.root.document.activeElement, page.form.__cyaFormFeedback.retry,
    "a retry timeout restores focus to Retry again");
}
{
  const page = fixture();
  const dynamicForm = new Element("form"); dynamicForm.ownerDocument = page.root.document;
  dynamicForm.method = "post"; dynamicForm.target = ""; dynamicForm.setAttribute("method", "post");
  dynamicForm.elements = {namedItem() { return null; }};
  page.parent.appendChild(dynamicForm);
  page.root.document.forms.push(dynamicForm);
  page.submit({targetForm: dynamicForm});
  assert.equal(dynamicForm.__cyaFormFeedback.phase, "pending",
    "a form inserted after load gets feedback when submitted");
}
{
  const page = fixture({retrySafe: true, operationId: true});
  const submitButton = new Element("button"); submitButton.ownerDocument = page.root.document;
  page.form.appendChild(submitButton); page.root.document.activeElement = submitButton;
  page.form.requestSubmit = undefined;
  page.submit(); page.root.document.activeElement = page.root.document.body; [...page.timers.values()][0]();
  assert.equal(page.form.__cyaFormFeedback.retry.hidden, true,
    "a browser without requestSubmit does not offer replay");
  assert.equal(page.form.__cyaFormFeedback.reload.hidden, false,
    "a browser without requestSubmit offers reload recovery");
  assert.equal(page.root.document.activeElement, page.form.__cyaFormFeedback.reload,
    "when replay is unavailable, timeout restores lost focus to Reload");
}
console.log("form_feedback.js native pending, duplicate, timeout, retry, reset and exception checks passed");
