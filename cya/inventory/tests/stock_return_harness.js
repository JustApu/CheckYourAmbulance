/* Offline checks for leaving the stock page and coming back (issue #796): a stub DOM and storage. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.resolve(__dirname, "../templates/inventory/stock_return.js"), "utf8");
const KEY = "inventory-stock-return";

function storage(broken) {
  const values = {};
  const fail = () => { throw new Error("storage is off"); };
  return broken ? {getItem: fail, setItem: fail, removeItem: fail} : {
    values,
    getItem: key => (key in values ? values[key] : null),
    setItem(key, value) { values[key] = String(value); },
    removeItem(key) { delete values[key]; },
  };
}

function detail(id, open, item) {
  const node = {id, open, focused: 0};
  const summary = {focus() { node.focused += 1; }};
  node.querySelector = () => summary;
  node.isItem = item;
  return node;
}

function load(session, {search = "", details = null, back = false}) {
  const listeners = {};
  const link = {href: "", getAttribute: () => "/inventory/stock/"};
  const banner = back ? {hidden: true, querySelector: () => link} : null;
  const stock = details && {
    querySelectorAll: () => details,
    addEventListener(name, fn) { listeners[name] = fn; },
  };
  const scrolled = [];
  const window = {sessionStorage: session, location: {search}, scrollY: 640, scrollTo: (x, y) => scrolled.push(y)};
  const document = {
    querySelector: selector => (selector === "[data-stock-page]" ? stock : banner),
    getElementById: id => (details || []).find(node => node.id === id) || null,
  };
  vm.runInNewContext(source, {window, document, JSON, Array, Number});
  return {link, banner, listeners, scrolled};
}

function follow(page, item) {
  const action = {closest: () => item};
  page.listeners.click({target: {closest: selector => (selector === "a[data-stock-action]" ? action : null)}});
}

{
  // The place is kept from the stock page, over the form, and back.
  const session = storage();
  const first = load(session, {search: "?q=glove&page=2", details: [detail("section-a", true), detail("section-b", false), detail("stock-1", true), detail("stock-2", false)]});
  follow(first, {id: "stock-1"});

  const form = load(session, {back: true});
  assert.equal(form.banner.hidden, false);
  assert.equal(form.link.href, "/inventory/stock/?q=glove&page=2");
  assert.ok(session.values[KEY], "kept for the next page of the same form");
  // A refused save shows the form again, and a saved one opens the record: both lead back too.
  for (const shown of ["the form with an error", "the saved record"]) {
    const page = load(session, {back: true});
    assert.equal(page.banner.hidden, false, shown);
    assert.equal(page.link.href, "/inventory/stock/?q=glove&page=2", shown);
  }

  const details = [detail("section-a", true), detail("section-b", true), detail("stock-1", false), detail("stock-2", false)];
  const again = load(session, {search: "?q=glove&page=2", details});
  assert.deepEqual(details.map(node => node.open), [true, false, true, false]);
  assert.equal(details[2].focused, 1, "focus returns to the item");
  assert.deepEqual(again.scrolled, [640]);
  assert.equal(session.values[KEY], undefined, "used once");
}
{
  // Another filter is another place: nothing is opened or scrolled, and the note is dropped.
  const session = storage();
  follow(load(session, {search: "?q=glove", details: [detail("stock-1", true)]}), {id: "stock-1"});
  const details = [detail("stock-1", false)];
  const page = load(session, {search: "", details});
  assert.equal(details[0].open, false);
  assert.deepEqual(page.scrolled, []);
  assert.equal(session.values[KEY], undefined);
}
{
  // A page opened any other way offers no way back; other links on the stock page note nothing.
  const session = storage();
  assert.equal(load(session, {back: true}).banner.hidden, true);
  const page = load(session, {details: [detail("stock-1", true)]});
  page.listeners.click({target: {closest: () => null}});
  assert.equal(session.values[KEY], undefined);
}
{
  // Only a query is taken from storage, so the link cannot be pointed elsewhere.
  for (const value of ['{"query": "https://example.invalid/", "open": []}', '{"query": "//example.invalid", "open": []}', '{"open": []}', "null", "{broken"]) {
    const session = storage();
    session.values[KEY] = value;
    assert.equal(load(session, {back: true}).banner.hidden, true, value);
  }
}
{
  // An item that is gone, and storage that is turned off, break nothing.
  const session = storage();
  follow(load(session, {details: [detail("stock-1", true)]}), {id: "stock-1"});
  load(session, {details: []});
  const off = storage(true);
  follow(load(off, {details: [detail("stock-1", true)]}), null);
  assert.equal(load(off, {back: true}).banner.hidden, true);
}
console.log("stock return harness: place kept, restored once, and never elsewhere");
