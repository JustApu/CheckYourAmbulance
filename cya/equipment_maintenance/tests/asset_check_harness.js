/* Offline live-update and reconnect regressions for the equipment checking page. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const root = path.resolve(__dirname, "../../..");
const script = path.join(root, "cya/equipment_maintenance/templates/equipment_maintenance/asset_check.js");

function page() {
  const sockets = [], timers = [], stored = new Map();
  const live = {dataset: {url: "/ws/v1/assets/synthetic/live/"}, textContent: ""};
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
      getElementById(id) { return id === "equipment-check-live" ? live : null; },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      addEventListener() {},
      createElement() { throw new Error("unexpected element creation"); },
    },
    sessionStorage: {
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
    live, sockets, timers,
    get reloads() { return reloads; },
    runTimer() { const callback = timers.shift(); assert.ok(callback); callback(); },
  };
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

console.log("Equipment check live-update regressions passed: initial connection, hints and reconnect reconciliation.");
