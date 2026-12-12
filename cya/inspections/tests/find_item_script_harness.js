/* Offline find-an-item regressions (SPEC 15.4.0 §4.9 LOC-7, issue #203). No browser claim: a
   minimal DOM, timers and a deferred fetch are injected.
   Usage: node find_item_script_harness.js [path/to/find_item.js] */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const root = path.resolve(__dirname, "../../..");
const script = process.argv[2] || path.join(root, "cya/inspections/templates/inspections/find_item.js");
const FIND = "/inspection/vehicles/synthetic-vehicle/find-item/";
const tick = () => new Promise(resolve => setImmediate(resolve));

function node(tag) {
  return {
    tag, children: [], className: "", _text: "", _on: {}, attributes: {},
    setAttribute(name, value) { this.attributes[name] = String(value); },
    addEventListener(event, fn) { this._on[event] = fn; },
    get firstChild() { return this.children[0] || null; },
    appendChild(child) { this.children.push(child); return child; },
    removeChild(child) { this.children.splice(this.children.indexOf(child), 1); return child; },
    set textContent(value) { this._text = String(value); this.children = []; },
    get textContent() {
      return this.tag === "#text" ? this._text : this._text + this.children.map(c => c.textContent).join("");
    },
  };
}
function marks(element) {
  const found = [];
  (function walk(n) { if (n.tag === "mark") found.push(n.textContent); n.children.forEach(walk); })(element);
  return found;
}

function page({choose = false} = {}) {
  const requests = [], timers = [], chosen = [];
  const listeners = {};
  const target = name => ({addEventListener(event, fn) { listeners[name + ":" + event] = fn; }});
  const form = Object.assign(target("form"), {
    getAttribute(name) { return name === "data-choose" && choose ? "checklist" : null; },
  });
  const input = Object.assign(target("input"), {value: ""});
  const status = node("p"), list = node("ol");
  const document = {
    getElementById(id) {
      if (id === "cya-config") return {textContent: JSON.stringify({find_url: FIND})};
      if (id === "find-item-form") return form;
      if (id === "find-item-query") return input;
      if (id === "find-item-status") return status;
      if (id === "find-item-results") return list;
      throw new Error("unexpected element " + id);
    },
    createElement: node,
    createTextNode(text) { const t = node("#text"); t._text = String(text); return t; },
    dispatchEvent(event) { chosen.push(event); return true; },
  };
  class CustomEvent { constructor(type, init) { this.type = type; this.detail = init && init.detail; } }
  const context = {
    document, URLSearchParams, CustomEvent,
    setTimeout(fn) { timers.push(fn); return timers.length; },
    clearTimeout(id) { timers[id - 1] = null; },
    fetch(url, options) {
      const request = {url, options};
      requests.push(request);
      return new Promise((resolve, reject) => { request.resolve = resolve; request.reject = reject; });
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(script, "utf8"), context);
  return {
    input, status, list, requests, chosen,
    type(text) { input.value = text; listeners["input:input"](); },
    flush() { const pending = timers.splice(0); pending.forEach(fn => fn && fn()); },
    submit() { let prevented = false; listeners["form:submit"]({preventDefault() { prevented = true; }}); return prevented; },
  };
}
function answer(request, status, body) {
  request.resolve({ok: status < 400, status, json: async () => body});
}
const result = (item, extra = {}) => ({
  place: [{text: "Cab", marked: false}], kit: null, instance: null,
  item: [{text: item.slice(0, 2), marked: true}, {text: item.slice(2), marked: false}], alias: null, ...extra,
});

(async () => {
  {
    // The script builds results from text nodes only: nothing the server sends is parsed as markup.
    const source = fs.readFileSync(script, "utf8");
    assert.ok(!/innerHTML|outerHTML|insertAdjacentHTML|document\.write/.test(source));
  }
  {
    // Typing waits for a pause, then reads the JSON answer; the results and the polite summary follow.
    const run = page();
    run.type("o"); run.type("ox");
    assert.equal(run.requests.length, 0);
    run.flush();
    assert.equal(run.requests.length, 1);
    const url = new URL(run.requests[0].url, "https://example.invalid/");
    assert.equal(url.pathname, FIND);
    assert.equal(url.searchParams.get("q"), "ox");
    assert.equal(url.searchParams.get("format"), "json");
    answer(run.requests[0], 200, {status: "OK", summary: "1 item found on Medic 1.", results: [
      result("Oxygen mask", {kit: [{text: "Airway Kit", marked: false}], instance: "Airway 2",
        alias: [{text: "<img src=x onerror=alert(1)>", marked: true}]}),
    ]});
    await tick(); await tick();
    assert.equal(run.status.textContent, "1 item found on Medic 1.");
    assert.equal(run.list.children.length, 1);
    const li = run.list.children[0];
    assert.equal(li.textContent, "Cab › Airway Kit (Airway 2) › Oxygen mask (also called <img src=x onerror=alert(1)>)");
    assert.deepEqual(marks(li), ["Ox", "<img src=x onerror=alert(1)>"]);
  }
  {
    // An older answer that arrives after a newer search started is ignored.
    const run = page();
    run.type("ox"); run.flush();
    run.type("oxy"); run.flush();
    answer(run.requests[1], 200, {status: "OK", summary: "Newer.", results: [result("Oxygen mask")]});
    await tick(); await tick();
    answer(run.requests[0], 200, {status: "OK", summary: "Older.", results: []});
    await tick(); await tick();
    assert.equal(run.status.textContent, "Newer.");
    assert.equal(run.list.children.length, 1);
  }
  {
    // Typing again drops an answer still on its way, before the pause ends: clearing the box
    // while "oxygen" is in flight never repaints its results.
    const run = page();
    run.type("oxygen"); run.flush();
    assert.equal(run.requests.length, 1);
    run.type("");  // no pause yet: the timer for the empty box has not fired
    answer(run.requests[0], 200, {status: "OK", summary: "1 item found.", results: [result("Oxygen mask")]});
    await tick(); await tick();
    assert.equal(run.list.children.length, 0);
    assert.equal(run.status.textContent, "");
    run.flush();
    assert.equal(run.status.textContent, "");
    assert.equal(run.requests.length, 1);
  }
  {
    // Fewer than two characters reads nothing and says so; clearing the box clears the results.
    const run = page();
    run.type(" o "); run.flush();
    assert.equal(run.requests.length, 0);
    assert.equal(run.status.textContent, "Type at least 2 characters to find an item.");
    run.type(""); run.flush();
    assert.equal(run.status.textContent, "");
  }
  {
    // Submitting searches at once without leaving the page. A failure clears the earlier results
    // and is announced; the same failure again is announced again (cleared, then set).
    const failed = "The search is not available right now. Try again.";
    const run = page();
    run.input.value = "oxygen";
    assert.equal(run.submit(), true);
    assert.equal(run.requests.length, 1);
    answer(run.requests[0], 200, {status: "OK", summary: "1 item found.", results: [result("Oxygen mask")]});
    await tick(); await tick();
    assert.equal(run.list.children.length, 1);
    run.input.value = "defib"; run.submit();
    answer(run.requests[1], 503, {status: "UNAVAILABLE"});
    await tick(); await tick();
    assert.equal(run.status.textContent, failed);
    assert.equal(run.list.children.length, 0);
    run.input.value = "defib"; run.submit();
    run.requests[2].reject(new Error("offline"));
    await tick(); await tick();
    assert.equal(run.status.textContent, "");
    run.flush();
    assert.equal(run.status.textContent, failed);
    // A newer answer that arrives before a repeated failure is set again wins: the pending
    // repeat is dropped, so the failure sentence never covers the new results.
    run.input.value = "defib"; run.submit();
    run.requests[3].reject(new Error("offline"));
    await tick(); await tick();
    assert.equal(run.status.textContent, "");
    run.input.value = "oxygen"; run.submit();
    answer(run.requests[4], 200, {status: "OK", summary: "1 item found.", results: [result("Oxygen mask")]});
    await tick(); await tick();
    run.flush();
    assert.equal(run.status.textContent, "1 item found.");
    assert.equal(run.list.children.length, 1);
  }
  {
    // A signed-out answer (401) says to sign in again rather than to retry, and clears the list.
    const run = page();
    run.input.value = "oxygen"; run.submit();
    answer(run.requests[0], 200, {status: "OK", summary: "1 item found.", results: [result("Oxygen mask")]});
    await tick(); await tick();
    run.input.value = "oxygen m"; run.submit();
    answer(run.requests[1], 401, {});
    await tick(); await tick();
    assert.equal(run.status.textContent, "You are signed out. Reload the page and sign in to search.");
    assert.equal(run.list.children.length, 0);
  }
  {
    // LOC-6: on a session's page each result is a button whose text is the whole path, and
    // choosing it asks the checklist to move to that row. On the vehicle's page it is not.
    const target = {item_id: "i1", kit_id: null, item_requirement_id: "r1"};
    const run = page({choose: true});
    run.input.value = "oxygen"; run.submit();
    answer(run.requests[0], 200, {status: "OK", summary: "1 item found.", results: [result("Oxygen mask", {target})]});
    await tick(); await tick();
    const button = run.list.children[0].children[0];
    assert.equal(button.tag, "button");
    assert.equal(button.type, "button");
    assert.equal(button.attributes["aria-describedby"], "find-item-hint");
    assert.equal(button.textContent, "Cab › Oxygen mask");
    assert.deepEqual(marks(button), ["Ox"]);
    button._on.click();
    assert.equal(run.chosen.length, 1);
    assert.equal(run.chosen[0].type, "cya:find-item-choose");
    assert.deepEqual(run.chosen[0].detail, target);
    const plain = page();
    plain.input.value = "oxygen"; plain.submit();
    answer(plain.requests[0], 200, {status: "OK", summary: "1 item found.", results: [result("Oxygen mask", {target})]});
    await tick(); await tick();
    assert.equal(plain.list.children[0].children[0].tag, "span");
  }
  console.log("find_item_script_harness: ok");
})().catch(error => { console.error(error); process.exit(1); });
