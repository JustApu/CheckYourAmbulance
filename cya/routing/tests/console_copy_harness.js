/* Offline regressions for the console's copy buttons, routing/console_copy.js (issue #438).
   No browser claim: a minimal DOM and clipboard are injected. Real clipboard permission prompts
   and screen-reader announcements are checked by hand. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const root = path.resolve(__dirname, "../../..");
const source = fs.readFileSync(
  path.join(root, "cya/routing/templates/routing/console_copy.js"), "utf8");

class Element {
  constructor(id, text = "") {
    this.id = id; this.textContent = text; this.hidden = true; this.attributes = {}; this.listeners = {};
  }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  click() { this.listeners.click(); }
}

function page({clipboard = "ok", secure = true, withStatus = true} = {}) {
  const value = new Element("txt-value", "\n  cya-verify=abc123\n  ");
  const status = withStatus ? new Element("copy-status") : null;
  const button = new Element("copy-1");
  button.attributes["data-copy"] = "txt-value";
  const orphan = new Element("copy-2");
  orphan.attributes["data-copy"] = "missing";
  const byId = {"txt-value": value, "copy-status": status};
  const written = [];
  const document = {
    getElementById(id) { return byId[id] || null; },
    querySelectorAll(selector) {
      assert.equal(selector, "button.copy-button[data-copy]");
      return [button, orphan];
    },
  };
  let navigatorObject = {};
  if (clipboard === "ok") {
    navigatorObject.clipboard = {writeText(text) { written.push(text); return Promise.resolve(); }};
  } else if (clipboard === "reject") {
    navigatorObject.clipboard = {writeText(text) { written.push(text); return Promise.reject(new Error("denied")); }};
  }
  const window = {isSecureContext: secure};
  vm.runInNewContext(source, {document, navigator: navigatorObject, window});
  return {button, orphan, status, written};
}

const settle = () => new Promise(resolve => setImmediate(resolve));

(async () => {
  // No clipboard, or not a secure context: the buttons stay hidden and nothing is bound.
  for (const options of [{clipboard: "none"}, {secure: false}]) {
    const p = page(options);
    assert.equal(p.button.hidden, true, JSON.stringify(options));
    assert.equal(p.button.listeners.click, undefined, JSON.stringify(options));
  }

  // With a working clipboard: shown, copies the trimmed text, and announces what was copied.
  {
    const p = page();
    assert.equal(p.button.hidden, false);
    p.button.click();
    await settle();
    assert.deepEqual(p.written, ["cya-verify=abc123"]);
    assert.equal(p.status.textContent, "Copied cya-verify=abc123");
  }

  // A refused write announces the fallback instead of a false success.
  {
    const p = page({clipboard: "reject"});
    p.button.click();
    await settle();
    assert.equal(p.status.textContent, "Could not copy. Select the text and copy it instead.");
  }

  // A button whose source is missing writes nothing; a page without a status line still copies.
  {
    const p = page();
    p.orphan.click();
    await settle();
    assert.deepEqual(p.written, []);
    const quiet = page({withStatus: false});
    quiet.button.click();
    await settle();
    assert.deepEqual(quiet.written, ["cya-verify=abc123"]);
  }

  console.log("console copy script scenarios passed: hidden without a clipboard or secure context, exact trimmed text, announced success, refused-write fallback, missing source, no status line.");
})().catch(error => { console.error(error); process.exit(1); });
