/* Offline regressions for the shared agency-time script, shell/timezone.js: a browser whose
   time-zone rules are out of step with the server's converts no time (TIME-6, issue #482).
   The page's server offsets are written by hand here; shell/zone_rules.py makes the real ones. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const root = path.resolve(__dirname, "../../..");
const source = fs.readFileSync(path.join(root, "cya/shell/templates/shell/timezone.js"), "utf8");

const at = (text) => Date.parse(text);
const ZONE = "America/New_York";
// New York under the rules every current browser has: EST, then EDT from 2026-03-08 07:00Z.
const IN_STEP = [
  [at("2026-01-15T00:00:00Z"), -18000],
  [at("2026-03-08T06:59:59Z"), -18000],
  [at("2026-03-08T07:00:00Z"), -14400],
  [at("2026-07-15T00:00:00Z"), -14400],
];

function load(rules) {
  const warnings = [];
  const document = {
    getElementById(id) {
      return id === "cya-zone-rules" && rules !== undefined ? {textContent: rules} : null;
    },
  };
  const window = {document, console: {warn: (message) => warnings.push(message)}};
  window.window = window;
  const context = vm.createContext({window, document, Date, Intl, Map, Set, Math, JSON, Number, Error, Array, Object});
  vm.runInContext(source, context);
  return {zones: window.CyaTimezones, warnings};
}
const json = (zone, offsets) => JSON.stringify({zone, offsets});

function expectOutOfStep(zones, label) {
  assert.throws(() => zones.formatUtc("2026-06-01T16:00:00Z", ZONE), (error) => error.outOfStep === true &&
    /time can't be shown/.test(error.message), `${label}: a time was shown`);
  assert.throws(() => zones.toUtc("2026-06-01T12:00", ZONE), (error) => error.outOfStep === true &&
    error.message === "This browser's time-zone rules are out of date. Update the browser or use another device.",
  `${label}: an entered time was accepted`);
}

{
  // No rules on the page (no agency user): conversion is unchanged.
  const {zones, warnings} = load(undefined);
  assert.equal(zones.formatUtc("2026-06-01T16:00:00Z", ZONE), "2026-06-01 12:00");
  assert.equal(zones.toUtc("2026-06-01T12:00", ZONE), "2026-06-01T16:00:00.000Z");
  assert.deepEqual(warnings, []);
}
{
  // Rules that agree: conversion is unchanged and nothing is logged.
  const {zones, warnings} = load(json(ZONE, IN_STEP));
  assert.equal(zones.rulesInStep(ZONE), true);
  assert.equal(zones.formatUtc("2026-06-01T16:00:00Z", ZONE), "2026-06-01 12:00");
  assert.equal(zones.toUtc("2026-03-08T02:30", ZONE), "2026-03-08T07:00:00.000Z");
  assert.deepEqual(warnings, []);
}
{
  // The server's rules have ended daylight saving time; the browser's still observe it.
  const abolished = IN_STEP.map(([instant]) => [instant, -18000]);
  const {zones, warnings} = load(json(ZONE, abolished));
  assert.equal(zones.rulesInStep(ZONE), false);
  expectOutOfStep(zones, "abolished DST");
  expectOutOfStep(zones, "abolished DST, again");
  assert.equal(warnings.length, 1, "the warning is logged once");
  assert.match(warnings[0], /America\/New_York differ from the server's/);
}
{
  // The server's rules move the spring change a week later: the last second before it is checked.
  const moved = [[at("2026-03-15T06:59:59Z"), -18000], [at("2026-03-15T07:00:00Z"), -14400]];
  expectOutOfStep(load(json(ZONE, moved)).zones, "change moved a week");
}
{
  // ...or a week earlier: the first second after it is checked.
  const moved = [[at("2026-03-01T06:59:59Z"), -18000], [at("2026-03-01T07:00:00Z"), -14400]];
  expectOutOfStep(load(json(ZONE, moved)).zones, "change moved a week earlier");
}
{
  // Rules for another zone are not compared, and unreadable rules block nothing.
  const other = load(json("Europe/London", [[at("2026-07-15T00:00:00Z"), 0]]));
  assert.equal(other.zones.formatUtc("2026-06-01T16:00:00Z", ZONE), "2026-06-01 12:00");
  const broken = load("{not json");
  assert.equal(broken.zones.formatUtc("2026-06-01T16:00:00Z", ZONE), "2026-06-01 12:00");
  assert.deepEqual([...other.warnings, ...broken.warnings], []);
}
{
  // An unknown zone keeps its own message rather than blaming the browser's rules.
  const {zones} = load(json("Invalid/Zone", [[0, 0]]));
  assert.throws(() => zones.toUtc("2026-06-01T12:00", "Invalid/Zone"), /agency time zone is unavailable/);
  assert.throws(() => zones.formatUtc("2026-06-01T16:00:00Z", "Invalid/Zone"), /agency time zone is unavailable/);
}
console.log("timezone script harness: browser rules out-of-step checks passed");
