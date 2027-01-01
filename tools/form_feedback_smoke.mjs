#!/usr/bin/env node
// Native form feedback smoke for issue #884. Exercises the production shell handler in Chromium.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const feedback = readFileSync(path.join(root, "cya/shell/templates/shell/form_feedback.js"), "utf8");
const origin = "http://form-feedback.test";
const pageMarkup = (extra = "", timeout = 15000) => `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Form feedback smoke</title></head><body>
  <main><h1>Checklist assignment</h1><form method="post" action="${origin}/submit" data-pending-label="Assigning checklist…" data-pending-timeout="${timeout}" data-retry-safe>
  <input type="hidden" name="operation_id" value="op-synthetic-1"><label>Checklist <input name="template" required></label>
  <button type="submit">Assign</button></form>${extra}</main>
  <script>window.cyaShell = {setSaveState(node, state, text) { node.className = "save-state save-state-" + state; node.setAttribute("data-save-state", state); node.querySelector(".indicator-icon").textContent = state; node.querySelector(".save-state-text").textContent = text || state; }};</script>
  <script>${feedback}</script></body></html>`;
const confirmed = "<!doctype html><html lang=\"en\"><head><title>Confirmed</title></head><body><h1>Server confirmed assignment</h1></body></html>";
const browser = await chromium.launch({ headless: true });
try {
  {
    const page = await browser.newPage();
    let posts = 0;
    await page.route(`${origin}/**`, async (route) => {
      if (route.request().method() === "POST") posts++;
      return route.fulfill({ status: 200, contentType: "text/html", body: pageMarkup() });
    });
    await page.goto(origin, { waitUntil: "load" });
    await page.getByRole("button", { name: "Assign" }).click();
    assert.equal(posts, 0, "native required-field validation prevents a request");
    assert.equal(await page.locator(".save-state").isVisible(), false,
      "validation denial does not announce a pending action");
    await page.close();
  }

  {
    const page = await browser.newPage();
    const bodies = [];
    await page.route(`${origin}/**`, async (route) => {
      if (route.request().method() === "POST") {
        bodies.push(route.request().postData());
        await new Promise((resolve) => setTimeout(resolve, 80));
        return route.fulfill({ status: 200, contentType: "text/html", body: confirmed });
      }
      return route.fulfill({ status: 200, contentType: "text/html", body: pageMarkup() });
    });
    await page.goto(origin, { waitUntil: "load" });
    await page.locator('input[name="template"]').fill("version-a");
    const duplicatePrevented = await page.locator("form").evaluate((form) => {
      form.querySelector("button").click();
      if (document.querySelector(".save-state").dataset.saveState !== "pending") { throw new Error("not pending"); }
      const event = new SubmitEvent("submit", { bubbles: true, cancelable: true, submitter: form.querySelector("button") });
      form.dispatchEvent(event);
      return event.defaultPrevented;
    });
    assert.equal(duplicatePrevented, true, "a second activation is prevented while the request is pending");
    await page.getByRole("heading", { name: "Server confirmed assignment" }).waitFor();
    assert.equal(bodies.length, 1, "only one native POST reaches the server");
    assert.match(bodies[0], /template=version-a/);
    await page.close();
  }

  {
    const page = await browser.newPage();
    const bodies = [];
    let releaseFirst;
    let releaseRetry;
    let firstRequestSeen;
    let retryRequestSeen;
    const firstSeen = new Promise((resolve) => { firstRequestSeen = resolve; });
    const retrySeen = new Promise((resolve) => { retryRequestSeen = resolve; });
    const firstGate = new Promise((resolve) => { releaseFirst = resolve; });
    const retryGate = new Promise((resolve) => { releaseRetry = resolve; });
    await page.route(`${origin}/**`, async (route) => {
      if (route.request().method() === "POST") {
        bodies.push(route.request().postData());
        if (bodies.length === 1) {
          firstRequestSeen();
          await firstGate;
          await route.fulfill({ status: 200, contentType: "text/html", body: confirmed }).catch(() => undefined);
          return;
        }
        if (bodies.length === 2) {
          retryRequestSeen();
          await retryGate;
        }
        return route.fulfill({ status: 200, contentType: "text/html", body: confirmed });
      }
      return route.fulfill({ status: 200, contentType: "text/html", body: pageMarkup("", 30) });
    });
    await page.goto(origin, { waitUntil: "load" });
    await page.locator('input[name="template"]').fill("version-a");
    const retryShown = await page.evaluate(async () => {
      const submitter = document.querySelector("form button");
      submitter.focus();
      submitter.click();
      const status = document.querySelector(".save-state");
      for (let n = 0; n < 200 && status.dataset.saveState !== "unconfirmed"; n++) { await new Promise((r) => setTimeout(r, 10)); }
      const retry = [...document.querySelectorAll("button")].find((b) => b.textContent === "Retry same request");
      const shown = status.dataset.saveState === "unconfirmed" && !retry.hidden;
      const focusRestored = document.activeElement === retry;
      setTimeout(() => retry.click(), 0);
      return { shown, focusRestored };
    });
    assert.equal(retryShown.shown, true);
    assert.equal(retryShown.focusRestored, true, "timeout restores focus to Retry when inerting lost submitted-form focus");
    await firstSeen;
    await retrySeen;
    const retrySubmission = await page.evaluate(() => ({
      phase: document.querySelector("form").__cyaFormFeedback.phase,
      hadFocusAtSubmit: document.querySelector("form").__cyaFormFeedback.hadFocusAtSubmit,
      activeElement: document.activeElement?.textContent || document.activeElement?.tagName,
    }));
    assert.equal(retrySubmission.hadFocusAtSubmit, true,
      `the replay carries recovery-button focus into submit: ${JSON.stringify(retrySubmission)}`);
    try {
      await page.waitForFunction(() => document.querySelector(".save-state")?.dataset.saveState === "unconfirmed" &&
        document.activeElement?.textContent === "Retry same request", { timeout: 3000 });
    } catch (error) {
      const retryState = await page.evaluate(() => ({
        phase: document.querySelector("form").__cyaFormFeedback.phase,
        hadFocusAtSubmit: document.querySelector("form").__cyaFormFeedback.hadFocusAtSubmit,
        state: document.querySelector(".save-state")?.dataset.saveState,
        activeElement: document.activeElement?.textContent || document.activeElement?.tagName,
        retryHidden: [...document.querySelectorAll("button")].find((button) => button.textContent === "Retry same request")?.hidden,
      }));
      throw new Error(`second timeout did not restore Retry focus: ${JSON.stringify(retryState)}`, { cause: error });
    }
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Retry same request",
      "a retry that also times out returns focus to Retry again");
    releaseRetry();
    await page.getByRole("heading", { name: "Server confirmed assignment" }).waitFor();
    assert.equal(bodies.length, 2, "retry sends one replay after the original request is unconfirmed");
    assert.equal(bodies[1], bodies[0], "retry preserves the exact operation ID and form values");
    releaseFirst();
    await page.close();
  }

  {
    const page = await browser.newPage();
    const markup = pageMarkup('<button id="outside-action" type="button">Outside action</button>', 120);
    await page.route(`${origin}/**`, async (route) =>
      route.fulfill({ status: 200, contentType: "text/html", body: markup }));
    await page.goto(origin, { waitUntil: "load" });
    await page.locator('input[name="template"]').fill("version-a");
    await page.evaluate(() => {
      // Let the shared listener enter pending state, then cancel only the native navigation so
      // the synthetic unresolved request remains on this document for the timeout check.
      window.addEventListener("submit", (event) => event.preventDefault(), { once: true });
      const button = document.querySelector("form button");
      button.focus();
      button.click();
      document.querySelector("#outside-action").focus();
    });
    await page.waitForFunction(() => document.querySelector(".save-state")?.dataset.saveState === "unconfirmed");
    assert.equal(await page.evaluate(() => document.activeElement.id), "outside-action",
      "timeout does not take focus from a control the user moved to");
    await page.close();
  }

  {
    const page = await browser.newPage();
    await page.route(`${origin}/**`, async (route) => route.fulfill({
      status: 200, contentType: "text/html", body: pageMarkup("", 30)
    }));
    await page.goto(origin, { waitUntil: "load" });
    const dynamic = await page.evaluate(() => {
      const host = document.querySelector("main");
      host.insertAdjacentHTML("beforeend", '<form id="late-form" method="post"><button type="submit">Late submit</button></form>');
      const form = document.querySelector("#late-form");
      form.querySelector("button").click();
      return { phase: form.__cyaFormFeedback.phase, status: form.nextElementSibling?.dataset.saveState };
    });
    assert.equal(dynamic.phase, "pending", "a form inserted after load gets pending feedback on submission");
    assert.equal(dynamic.status, "pending");
    await page.close();
  }

  {
    const page = await browser.newPage();
    await page.route(`${origin}/**`, async (route) =>
      route.fulfill({ status: 200, contentType: "text/html", body: pageMarkup("", 120) }));
    await page.goto(origin, { waitUntil: "load" });
    await page.locator('input[name="template"]').fill("version-a");
    await page.evaluate(() => {
      // Simulate a browser without requestSubmit while leaving the feedback listener active.
      window.addEventListener("submit", (event) => event.preventDefault(), { once: true });
      const form = document.querySelector("form");
      form.requestSubmit = undefined;
      const button = form.querySelector("button");
      button.focus();
      button.click();
    });
    await page.waitForFunction(() => document.querySelector(".save-state")?.dataset.saveState === "unconfirmed");
    assert.equal(await page.locator('button').evaluateAll((buttons) =>
      buttons.some((button) => button.textContent === "Retry same request" && !button.hidden)), false,
      "a browser without requestSubmit does not offer replay");
    assert.equal(await page.getByRole("button", { name: "Reload page" }).count(), 1,
      "a browser without requestSubmit offers reload recovery");
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Reload page",
      "when replay is unavailable, timeout restores lost focus to Reload");
    await page.close();
  }

  {
    const page = await browser.newPage();
    let asyncPosts = 0;
    const asyncForm = `<form id="async-form" method="post" action="${origin}/async">
      <button type="submit">Async save</button></form><p id="async-status" role="status"></p>
      <script>document.getElementById("async-form").addEventListener("submit", (event) => {
        event.preventDefault(); document.getElementById("async-status").textContent = "Saving asynchronously";
      });</script>`;
    await page.route(`${origin}/**`, async (route) => {
      if (route.request().method() === "POST") { asyncPosts++; }
      return route.fulfill({ status: 200, contentType: "text/html", body: pageMarkup(asyncForm) });
    });
    await page.goto(origin, { waitUntil: "load" });
    await page.getByRole("button", { name: "Async save" }).click();
    assert.equal(await page.locator("#async-status").textContent(), "Saving asynchronously");
    const asyncState = await page.locator("#async-form").evaluate((form) => form.__cyaFormFeedback.phase);
    assert.equal(asyncState, "idle", "an async form that prevents submit retains its own feedback flow");
    assert.equal(asyncPosts, 0, "async-owned submit does not fall through to a native POST");
    await page.close();
  }
} finally {
  await browser.close();
}
console.log("form feedback browser smoke passed: validation denial, native success, duplicate submit, safe retry, recovery focus, dynamic forms, no-requestSubmit recovery and async exception");
