/* Offline regressions for the shared focus-managed dialog helper, shell/dialogs.js (issue #314).
   No browser claim: a minimal DOM is injected. The NVDA behaviour itself is checked by hand
   (docs/application-shell.md); this harness pins the sequence that behaviour depends on. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const root = path.resolve(__dirname, "../../..");
const shellCss = fs.readFileSync(path.join(root, "cya/shell/templates/shell/shell.css"), "utf8");

// The dialog must paint above fixed navigation and transient toasts so phone actions stay
// visible, while the TEN-15 view-as banner remains above it.
function cssRule(selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = shellCss.match(new RegExp(escaped + "\\s*\\{([^}]*)\\}"));
  assert(match, `missing CSS rule for ${selector}`);
  return match[1];
}
function cssValue(rule, property) {
  const match = rule.match(new RegExp("(?:^|;)\\s*" + property + "\\s*:\\s*([^;]+)"));
  assert(match, `missing ${property} declaration`);
  return match[1].trim();
}
{
  const dialog = cssRule(".focus-managed-dialog[open]");
  const nav = cssRule(".js .has-app-nav .app-nav");
  const banner = cssRule(".view-as-banner");
  assert.equal(cssValue(dialog, "position"), "fixed");
  assert.match(dialog, /max-height:\s*calc\(100dvh\s*-\s*2rem\)/);
  assert.equal(cssValue(dialog, "overflow"), "auto");
  assert(Number(cssValue(dialog, "z-index")) > Number(cssValue(nav, "z-index")),
    "focus-managed dialogs must paint above fixed navigation");
  assert(Number(cssValue(dialog, "z-index")) > Number(cssValue(cssRule(".toast"), "z-index")),
    "focus-managed dialogs must paint above transient toasts");
  assert(Number(cssValue(dialog, "z-index")) < Number(cssValue(banner, "z-index")),
    "the TEN-15 view-as banner must remain above focus-managed dialogs");
}

class Node {
  constructor(tagName, id = "") {
    this.tagName = tagName.toUpperCase(); this.id = id; this.children = []; this.parentNode = null;
    this.attributes = {}; this.listeners = {}; this.hidden = false; this.inert = false;
    this.disabled = false; this.className = ""; this.open = false; this.document = null;
    this.tabIndex = ["BUTTON", "A", "INPUT", "SELECT", "TEXTAREA"].includes(this.tagName) ? 0 : -1;
  }
  appendChild(child) { child.parentNode = this; child.document = this.document; this.children.push(child); return child; }
  removeChild(child) { this.children = this.children.filter(node => node !== child); child.parentNode = null; }
  setAttribute(name, value) { this.attributes[name] = String(value); if (name === "tabindex") this.tabIndex = Number(value); if (name === "open") this.open = true; }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  removeAttribute(name) { delete this.attributes[name]; if (name === "open") this.open = false; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  focus() { this.document.activeElement = this; this.document.focusLog.push({id: this.id, at: this.document.snapshot()}); }
  show() { this.open = true; }
  close() { this.open = false; }
  contains(node) { for (let n = node; n; n = n.parentNode) if (n === this) return true; return false; }
  querySelectorAll(selector) {
    assert.equal(selector, "a[href], button, input, select, textarea, [tabindex]");
    const found = [];
    const visit = node => node.children.forEach(child => {
      if (["A", "BUTTON", "INPUT", "SELECT", "TEXTAREA"].includes(child.tagName) || child.getAttribute("tabindex") !== null) found.push(child);
      visit(child);
    });
    visit(this);
    return found;
  }
  key(key, shiftKey = false) {
    const event = {key, shiftKey, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}};
    this.listeners.keydown(event);
    return event;
  }
}

function page({nested = false, strict = true, debug = false} = {}) {
  const frames = [], errors = [];
  const document = {activeElement: null, focusLog: [], body: null,
    documentElement: {hasAttribute(name) { return debug && name === "data-cya-debug"; }},
    contains(node) { return this.body.contains(node); }};
  const body = new Node("body", "body"); body.document = document; document.body = body;
  const header = body.appendChild(new Node("header", "banner"));
  const nav = body.appendChild(new Node("nav", "nav"));
  const main = body.appendChild(new Node("main", "main"));
  const list = main.appendChild(new Node("ol", "items"));
  const invoker = list.appendChild(new Node("button", "invoker"));
  const other = list.appendChild(new Node("button", "other"));
  const dialog = (nested ? main : body).appendChild(new Node("dialog", "dialog"));
  dialog.className = "focus-managed-dialog";
  const first = dialog.appendChild(new Node("textarea", "first"));
  const last = dialog.appendChild(new Node("button", "last"));
  const script = body.appendChild(new Node("script", "script"));
  const window = {requestAnimationFrame(fn) { frames.push(fn); return frames.length; },
    console: {error(message) { errors.push(message); }}};
  document.snapshot = () => ({open: dialog.open, modal: dialog.getAttribute("aria-modal"),
    pageInert: [header, nav, main].some(node => node.inert), closing: /cya-dialog-closing/.test(dialog.className)});
  const context = {window, document, setTimeout(fn) { frames.push(fn); }};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(root, "cya/shell/templates/shell/dialogs.js"), "utf8"), context);
  if (strict !== null) window.CyaDialogs.strict = strict;
  return {CyaDialogs: window.CyaDialogs, document, frames, errors, header, nav, main, list, invoker, other, dialog, first, last, script,
    flush(count = Infinity) { let n = 0; while (frames.length && n < count) { frames.shift()(); n++; } return n; }};
}

// Open: show(), first control focused, every other body child inert, scripts untouched.
{
  const p = page(); let cancelled = 0;
  p.CyaDialogs.bind(p.dialog, () => { cancelled++; });
  p.invoker.focus();
  p.CyaDialogs.open(p.dialog);
  assert.equal(p.dialog.open, true);
  assert.equal(p.dialog.getAttribute("role"), "dialog");
  assert.equal(p.dialog.getAttribute("aria-modal"), "true");
  assert.equal(p.document.activeElement, p.first, "focus starts at the first control");
  assert.deepEqual([p.header.inert, p.nav.inert, p.main.inert, p.dialog.inert, p.script.inert], [true, true, true, false, false]);
  // Tab trap and Escape.
  p.last.focus();
  assert.equal(p.dialog.key("Tab").defaultPrevented, true); assert.equal(p.document.activeElement, p.first, "Tab wraps to the first control");
  assert.equal(p.dialog.key("Tab", true).defaultPrevented, true); assert.equal(p.document.activeElement, p.last, "Shift+Tab wraps to the last");
  assert.equal(p.dialog.key("Escape").defaultPrevented, true); assert.equal(cancelled, 1, "Escape cancels");
}

// Close: page restored before focus returns; dialog exposed, visually hidden, while settling.
{
  const p = page(); let after = 0;
  p.CyaDialogs.bind(p.dialog, () => {});
  p.CyaDialogs.open(p.dialog);
  p.CyaDialogs.close(p.dialog, p.invoker, () => { after++; });
  const returned = p.document.focusLog.at(-1);
  assert.equal(returned.id, "invoker", "focus returns to the invoking control");
  assert.deepEqual(returned.at, {open: true, modal: null, pageInert: false, closing: false},
    "at focus return the page is restored and the dialog is still open and no longer modal");
  assert.match(p.dialog.className, /cya-dialog-closing/, "then the dialog is hidden visually while it settles");
  assert.equal(p.dialog.hidden, false, "the settling dialog stays in the accessibility tree");
  assert.equal(p.flush(p.CyaDialogs.SETTLE_FRAMES - 2), p.CyaDialogs.SETTLE_FRAMES - 2);
  assert.equal(p.dialog.open, true, "the dialog is not closed before the settling delay ends");
  assert.equal(after, 0, "afterClose waits for the settling delay");
  p.flush();
  assert.deepEqual([p.dialog.open, p.dialog.hidden, p.dialog.className, after], [false, true, "focus-managed-dialog", 1]);
  assert.equal(p.document.activeElement, p.invoker, "focus stays on the invoker through the close");
  assert.equal(p.document.focusLog.filter(entry => entry.id === "invoker").length, 1, "the invoker is focused once");
}

// A second close while settling is ignored; opening again finishes the pending close first.
{
  const p = page(); let after = 0;
  p.CyaDialogs.bind(p.dialog, () => {});
  p.CyaDialogs.open(p.dialog);
  p.CyaDialogs.close(p.dialog, p.invoker, () => { after++; });
  p.CyaDialogs.close(p.dialog, p.other, () => { after += 10; });
  assert.equal(p.document.activeElement, p.invoker, "a repeated close does not move focus again");
  p.CyaDialogs.open(p.dialog);
  assert.equal(after, 1, "reopening runs the pending afterClose once");
  assert.equal(p.dialog.open, true); assert.equal(p.main.inert, true);
  assert.equal(/cya-dialog-closing/.test(p.dialog.className), false);
  p.flush();
  assert.equal(p.dialog.open, true, "the superseded settling timer does not close the reopened dialog");
}

// A stale or detached invoker: the page is still restored, focus is not sent to a removed node.
{
  const p = page(); let after = 0;
  p.CyaDialogs.bind(p.dialog, () => {});
  p.invoker.focus();
  p.CyaDialogs.open(p.dialog);
  p.list.removeChild(p.invoker);
  p.CyaDialogs.close(p.dialog, p.invoker, () => { after++; });
  assert.equal(p.main.inert, false, "the page is restored even when the invoker is gone");
  assert.notEqual(p.document.activeElement, p.invoker, "a detached invoker is not focused");
  p.CyaDialogs.close(p.dialog, null);
  p.flush();
  assert.equal(after, 1);
  // With no target at all, closing still restores the page and closes the dialog.
  p.CyaDialogs.open(p.dialog);
  p.CyaDialogs.close(p.dialog, null);
  p.flush();
  assert.deepEqual([p.dialog.open, p.main.inert], [false, false]);
}

// A nested dialog fails loudly; outside strict mode it is reported and its holder left usable.
{
  const strict = page({nested: true});
  strict.CyaDialogs.bind(strict.dialog, () => {});
  assert.throws(() => strict.CyaDialogs.open(strict.dialog), /must be a direct child of <body>/);
  const lenient = page({nested: true, strict: false});
  lenient.CyaDialogs.bind(lenient.dialog, () => {});
  lenient.CyaDialogs.open(lenient.dialog);
  assert.equal(lenient.errors.length, 1, "the misplacement is reported");
  assert.match(lenient.errors[0], /dialog #dialog must be a direct child of <body>/);
  assert.equal(lenient.main.inert, false, "the body child holding the dialog is not inerted");
  assert.deepEqual([lenient.header.inert, lenient.nav.inert], [true, true]);
  lenient.CyaDialogs.close(lenient.dialog, lenient.invoker);
  lenient.flush();
  assert.deepEqual([lenient.header.inert, lenient.nav.inert, lenient.dialog.open], [false, false, false]);
}

// Development pages (<html data-cya-debug>, DEBUG on) are strict by default; production pages are not.
{
  const development = page({nested: true, strict: null, debug: true});
  assert.equal(development.CyaDialogs.strict, true, "a development page fails loudly by default");
  development.CyaDialogs.bind(development.dialog, () => {});
  assert.throws(() => development.CyaDialogs.open(development.dialog), /must be a direct child of <body>/);
  const production = page({nested: true, strict: null, debug: false});
  assert.equal(production.CyaDialogs.strict, false, "a production page reports and carries on");
  production.CyaDialogs.bind(production.dialog, () => {});
  production.CyaDialogs.open(production.dialog);
  assert.equal(production.errors.length, 1);
}

// Inert state that a page set itself is restored as it was, not cleared.
{
  const p = page();
  p.nav.inert = true;
  p.CyaDialogs.bind(p.dialog, () => {});
  p.CyaDialogs.open(p.dialog);
  p.CyaDialogs.close(p.dialog, p.invoker);
  assert.deepEqual([p.header.inert, p.nav.inert, p.main.inert], [false, true, false]);
}

console.log("Shared dialog regressions passed: CSS viewport bounds and stacking, open and inerting, Tab trap and Escape, page restored before focus return, settling delay and single close, reopen during settling, stale and detached invokers, nested dialog placement, strict development pages, and prior inert state.");
