/* Offline checks for arranging a vehicle's compartments and systems (issue #894). */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class Node {
  constructor(dataset = {}) {
    this.children = [];
    this.parentNode = null;
    this.dataset = dataset;
    this.attributes = {};
    this.listeners = {};
    this.parts = {};
    this.textContent = "";
    this.hidden = false;
    this.disabled = false;
    const classes = new Set();
    this.classList = {
      add: name => classes.add(name), remove: name => classes.delete(name),
      contains: name => classes.has(name),
    };
  }
  appendChild(child) {
    if (child.parentNode) { child.parentNode.children.splice(child.parentNode.children.indexOf(child), 1); }
    this.children.push(child); child.parentNode = this; return child;
  }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  contains(node) { return node === this; }
  focus() { focused = this; }
  querySelector(selector) { return this.parts[selector]; }
  dispatch(name, event = {}) {
    for (const fn of this.listeners[name] || []) { fn({preventDefault() {}, target: this, ...event}); }
  }
}
let focused = null;

function makeList(prefix, names) {
  const list = new Node();
  for (const name of names) {
    const row = new Node({slot: prefix + name, label: name});
    for (const part of ["controls", "handle", "up", "down"]) { row.parts[`[data-reorder-${part}]`] = new Node(); }
    row.parts["[data-reorder-controls]"].hidden = true;
    list.appendChild(row);
  }
  const form = new Node({reorderList: prefix});
  for (const part of ["status", "actions", "reset"]) { form.parts[`[data-reorder-${part}]`] = new Node(); }
  form.parts["[data-reorder-actions]"].hidden = true;
  form.hidden = true;
  return {list, form, rows: list.children.slice()};
}
const c = makeList("c-", ["One", "Two", "Three"]);
const s = makeList("s-", ["Lights", "Radio"]);
const single = makeList("x-", ["Only"]);
const lists = {"c-": c.list, "s-": s.list, "x-": single.list};
const window = new Node();
const document = {
  getElementById: id => lists[id],
  querySelectorAll: () => [c.form, s.form, single.form],
};
const root = path.resolve(__dirname, "../..");
const source = ["shell/templates/shell/reorder.js", "kits/templates/kits/positions.js"]
  .map(name => fs.readFileSync(path.join(root, name), "utf8")).join("\n");
vm.runInNewContext(source, {window, document, setTimeout});

const names = () => c.list.children.map(row => row.dataset.label);
const status = c.form.parts["[data-reorder-status]"];
const actions = c.form.parts["[data-reorder-actions]"];
const button = (row, part) => row.parts[`[data-reorder-${part}]`];
const [one, two, three] = c.rows;

assert.equal(c.form.hidden, false);
assert.equal(button(one, "controls").hidden, false, "controls appear once the script runs");
assert.equal(button(single.rows[0], "controls").hidden, true, "one row has nothing to arrange");
assert.equal(single.form.hidden, true);
assert.equal(actions.hidden, true, "nothing to save at first");
assert.equal(button(one, "up").disabled, true);
assert.equal(button(three, "down").disabled, true);

button(two, "up").dispatch("click");
assert.deepEqual(names(), ["Two", "One", "Three"]);
assert.equal(actions.hidden, false);
assert.match(status.textContent, /Two moved to position 1 of 3\. The new order is not saved yet\./);
assert.equal(focused, button(two, "down"), "focus stays on the moved row");

button(two, "down").dispatch("click");
assert.equal(actions.hidden, true, "back to the saved order");

const drag = (key, target) =>
  target.dispatch("drop", {dataTransfer: {getData: () => key}});
drag("c-Three", one);
assert.deepEqual(names(), ["Three", "One", "Two"]);
drag("s-Lights", one);
assert.deepEqual(names(), ["Three", "One", "Two"], "a system is not dropped among compartments");
assert.deepEqual(s.list.children.map(row => row.dataset.label), ["Lights", "Radio"]);

c.form.parts["[data-reorder-reset]"].dispatch("click");
assert.deepEqual(names(), ["One", "Two", "Three"]);
assert.equal(actions.hidden, true);
assert.equal(focused, status, "the reset button is gone, so focus goes to what happened");

c.form.dispatch("submit");
button(two, "up").dispatch("click");
assert.deepEqual(names(), ["One", "Two", "Three"], "the order does not change while it is saved");
window.dispatch("pageshow");
button(two, "up").dispatch("click");
assert.deepEqual(names(), ["Two", "One", "Three"]);
console.log("positions script harness passed");
