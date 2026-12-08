/* Offline regressions for the troubleshooting form's scope fields, routing/troubleshoot_scope.js
   (issue #469). No browser claim: a minimal DOM is injected. Screen-reader output is checked by
   hand. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const root = path.resolve(__dirname, "../../..");
const source = fs.readFileSync(
  path.join(root, "cya/routing/templates/routing/troubleshoot_scope.js"), "utf8");

class Field {
  constructor(name) { this.name = name; this.disabled = false; this.required = false; }
}

class Block {
  constructor(scopes, fields) { this.scopes = scopes; this.fields = fields; this.hidden = false; }
  getAttribute(name) { assert.equal(name, "data-scopes"); return this.scopes; }
  querySelectorAll(selector) { assert.equal(selector, "input, textarea, select"); return this.fields; }
}

class Radio {
  constructor(value, checked) { this.value = value; this.checked = checked; this.listeners = {}; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
}

function page(chosen, {withBlocks = true} = {}) {
  const radios = ["CONFIGURATION", "VEHICLES", "USER", "VIEW_AS"].map(
    value => new Radio(value, value === chosen));
  const vehicles = new Field("vehicles");
  const email = new Field("email");
  const blocks = withBlocks ? [
    new Block("VEHICLES", [vehicles]),
    new Block("USER VIEW_AS", [email]),
    new Block("VIEW_AS", []),
  ] : [];
  const document = {
    querySelectorAll(selector) {
      if (selector === 'input[name="scope_kind"]') return radios;
      assert.equal(selector, "[data-scopes]");
      return blocks;
    },
  };
  vm.runInNewContext(source, {document});
  const choose = value => {
    radios.forEach(radio => { radio.checked = radio.value === value; });
    radios.find(radio => radio.value === value).listeners.change();
  };
  return {blocks, vehicles, email, choose};
}

const shown = p => p.blocks.map(block => !block.hidden);

// Each scope shows only its own blocks; the others are hidden and their fields disabled.
{
  const p = page("CONFIGURATION");
  assert.deepEqual(shown(p), [false, false, false]);
  assert.equal(p.vehicles.disabled, true);
  assert.equal(p.email.disabled, true);

  p.choose("VEHICLES");
  assert.deepEqual(shown(p), [true, false, false]);
  assert.equal(p.vehicles.disabled, false);
  assert.equal(p.vehicles.required, true);
  assert.equal(p.email.disabled, true);
  assert.equal(p.email.required, false);

  p.choose("USER");
  assert.deepEqual(shown(p), [false, true, false]);
  assert.equal(p.email.disabled, false);
  assert.equal(p.email.required, true);
  assert.equal(p.vehicles.disabled, true);

  p.choose("VIEW_AS");
  assert.deepEqual(shown(p), [false, true, true]);
  assert.equal(p.email.required, true);
}

// A page re-rendered after a refusal starts from the scope it was sent with.
assert.deepEqual(shown(page("VIEW_AS")), [false, true, true]);

// A page with no scope blocks (an open access is shown instead) does nothing.
page("CONFIGURATION", {withBlocks: false});

console.log("troubleshoot scope script scenarios passed");
