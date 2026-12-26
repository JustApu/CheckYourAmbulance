/* Offline reorder and reset checks for the Inventory dashboard (issue #794). */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

(async () => {

class Node {
  constructor(tag = "div", text = "") {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.parentNode = null;
    this.dataset = {};
    this.attributes = {};
    this.listeners = {};
    this.className = "";
    this.textContent = text;
    this.value = "";
    this.checked = false;
    this.hidden = false;
    this.disabled = false;
  }
  appendChild(child) {
    if (child.parentNode) { child.parentNode.removeChild(child); }
    this.children.push(child); child.parentNode = this; return child;
  }
  insertBefore(child, before) {
    if (child.parentNode) { child.parentNode.removeChild(child); }
    const index = this.children.indexOf(before);
    this.children.splice(index < 0 ? this.children.length : index, 0, child);
    child.parentNode = this; return child;
  }
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); child.parentNode = null; }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  contains(node) { return node === this || this.children.some(child => child.contains(node)); }
  focus() { globalThis.focused = this; }
  querySelector(selector) {
    const all = this.querySelectorAll(selector);
    return all[0] || null;
  }
  querySelectorAll(selector) {
    const found = [];
    const match = node => selector.startsWith(".")
      ? node.className === selector.slice(1)
      : selector === "input[type=number]" ? node.tagName === "INPUT" && node.type === "number"
      : selector === 'input[type="checkbox"]' ? node.tagName === "INPUT" && node.type === "checkbox"
      : false;
    const walk = node => node.children.forEach(child => { if (match(child)) { found.push(child); } walk(child); });
    walk(this); return found;
  }
  async dispatch(name, event = {}) {
    const value = {preventDefault() {}, target: this, ...event};
    for (const fn of this.listeners[name] || []) { await fn(value); }
  }
  get firstChild() { return this.children[0] || null; }
}

const rows = [];
for (const [key, label, position, defaultPosition, hidden] of [
  ["expiry", "Expiring stock", 1, 2, true],
  ["stock_levels", "Stock levels", 2, 1, false],
]) {
  const row = new Node("li");
  row.dataset = {widgetKey: key, savedPosition: String(position), defaultPosition: String(defaultPosition)};
  const name = new Node("span", label); name.className = "dashboard-widget-name"; row.appendChild(name);
  const numberLabel = new Node("label"); numberLabel.className = "dashboard-position-fallback"; row.appendChild(numberLabel);
  const number = new Node("input"); number.type = "number"; number.value = String(position); numberLabel.appendChild(number);
  const checkbox = new Node("input"); checkbox.type = "checkbox"; checkbox.checked = hidden;
  const hideLabel = new Node("label"); hideLabel.appendChild(checkbox); row.appendChild(hideLabel);
  rows.push(row);
}
const list = new Node("ol"); rows.forEach(row => list.appendChild(row));
const status = new Node("p");
const restore = new Node("button"); restore.hidden = true;
const form = new Node("form");
const document = {
  getElementById(id) {
    return {"dashboard-widget-list": list, "dashboard-reorder-status": status, "dashboard-restore-defaults": restore}[id] || null;
  },
  createElement(tag) { return new Node(tag); },
};
const window = {};
const root = path.resolve(__dirname, "../..");
const shared = fs.readFileSync(path.join(root, "shell/templates/shell/reorder.js"), "utf8");
const script = fs.readFileSync(path.join(root, "inventory/templates/inventory/dashboard.js"), "utf8");
vm.runInNewContext(shared + "\n" + script, {window, document, setTimeout});
assert.equal(restore.hidden, false);
const first = list.children[0];
const moveDown = first.reorderDown;
await moveDown.dispatch("click");
assert.deepEqual(list.children.map(row => row.dataset.widgetKey), ["stock_levels", "expiry"]);
assert.equal(rows[0].querySelector('input[type="checkbox"]').checked, true, "moving leaves hidden state alone");
assert.equal(rows[0].querySelector("input[type=number]").value, "2");
assert.match(status.textContent, /moved to position 2 of 2/);
await restore.dispatch("click");
assert.deepEqual(list.children.map(row => row.dataset.widgetKey), ["stock_levels", "expiry"]);
assert.equal(rows[0].querySelector('input[type="checkbox"]').checked, false);
assert.equal(rows[1].querySelector('input[type="checkbox"]').checked, false);
assert.equal(list.children[1].querySelector("input[type=number]").value, "2");
console.log("dashboard reorder harness passed");
})().catch(error => { console.error(error); process.exitCode = 1; });


