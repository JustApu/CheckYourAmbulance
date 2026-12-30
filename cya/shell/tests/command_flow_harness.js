"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const root = path.resolve(__dirname, "../../..");
const source = fs.readFileSync(path.join(root, "cya/shell/templates/shell/command_flow.js"), "utf8");
const requests = [];
const shell = {};
const context = {window: {cyaShell: shell}, fetch(url, options) {
  requests.push({url, options});
  return Promise.resolve({ok: true, status: 200, json: async () => ({status: "COMMITTED", result: {check_id: "check"}})});
}};
vm.createContext(context);
vm.runInContext(source, context);

async function main() {
  const payload = {operation_id: "operation", asset_id: "asset", outcome: "PASSED"};
  const answer = await shell.postCommand("/checks", payload, "csrf");
  assert.equal(answer.kind, "committed");
  assert.equal(requests[0].url, "/checks");
  assert.equal(requests[0].options.headers["X-CSRFToken"], "csrf");
  assert.deepEqual(JSON.parse(requests[0].options.body), payload);

  async function postAnswer(status, body, ok = status >= 200 && status < 300) {
    context.fetch = () => Promise.resolve({ok, status, json: async () => body});
    return shell.postCommand("/checks", payload, "csrf");
  }
  assert.equal((await postAnswer(409, {status: "CONFLICT", newest: {check_id: "newer"}}, false)).kind, "conflict");
  assert.equal((await postAnswer(422, {status: "REJECTED", code: "INVALID_VALUE"}, false)).kind, "rejected");
  assert.equal((await postAnswer(502, {status: "REJECTED", code: "AUDIT_UNAVAILABLE"}, false)).kind, "rejected");
  assert.equal((await postAnswer(503, {status: "REJECTED", code: "RETRY_LATER"}, false)).kind, "unconfirmed");
  context.fetch = () => Promise.resolve({ok: false, status: 502, json: async () => { throw new Error("not JSON"); }});
  assert.equal((await shell.postCommand("/checks", payload, "csrf")).kind, "unconfirmed");
  context.fetch = () => Promise.reject(new Error("connection dropped"));
  assert.equal((await shell.postCommand("/checks", payload, "csrf")).kind, "unconfirmed");

  const calls = [];
  let resolveFirst;
  const post = (_url, body) => {
    calls.push(JSON.parse(JSON.stringify(body)));
    if (calls.length === 1) return new Promise(resolve => { resolveFirst = resolve; });
    return Promise.resolve({kind: "committed", body: {status: "COMMITTED"}});
  };
  const flow = shell.createSaveFlow(post);
  const entry = {operationId: "operation"};
  const first = flow.send(entry, "/checks", payload);
  const duplicateTap = flow.send(entry, "/checks", {operation_id: "different"});
  assert.equal(first, duplicateTap, "a second tap shares the in-flight request");
  resolveFirst({kind: "unconfirmed"});
  const uncertain = await first;
  assert.equal(uncertain.kind, "unconfirmed");
  assert.equal(entry.status, "unconfirmed");
  const retry = await flow.retry(entry, "/checks");
  assert.equal(retry.kind, "committed");
  assert.deepEqual(calls[0], payload);
  assert.deepEqual(calls[1], payload, "retry keeps the same payload and operation id");
  console.log("Shared command-flow regressions passed: committed, conflict, rejected and unconfirmed answers, exact retry and single flight.");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
