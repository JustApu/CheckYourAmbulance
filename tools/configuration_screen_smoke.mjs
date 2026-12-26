#!/usr/bin/env node
// Responsive smoke for the deficiency configuration screen (issue #538): rows with the name as the
// edit field, toggle pills, Move up / Move down with Save order, and a row save, at phone, tablet
// and desktop widths, against the unchanged configuration API.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => readFileSync(path.join(root, file), "utf8");
const css = read("cya/shell/templates/shell/shell.css");
const template = read("cya/deficiencies/templates/deficiencies/configuration.html");
const config = {
  history_url: "/api/v1/deficiency-configuration",
  categories_url: "/api/v1/deficiency-configuration/categories",
  severities_url: "/api/v1/deficiency-configuration/severities",
  reorder_url: "/api/v1/deficiency-configuration/severities/reorder",
};
const content = template
  .split("{% block content %}")[1].split("{% endblock %}")[0]
  .replace("{% url 'administration' %}", "/administration/")
  .replace("{% csrf_token %}", '<input type="hidden" name="csrfmiddlewaretoken" value="synthetic-csrf">')
  .replace('{{ config|json_script:"deficiency-configuration-config" }}',
    `<script id="deficiency-configuration-config" type="application/json">${JSON.stringify(config)}</script>`);
assert.ok(!/\{[%{#]/.test(content), "configuration template still has template tags the smoke does not fill");
const script = read("cya/shell/templates/shell/reorder.js")
  + "\n" + read("cya/deficiencies/templates/deficiencies/configuration.js");
// localhost is a secure context, which crypto.randomUUID() (operation ids) requires; every request
// is fulfilled by the routes below, so nothing listens on the port.
const origin = "http://localhost:47538";
const html = `<!doctype html><html lang="en"><head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Configuration smoke</title><style>${css}</style></head><body><main class="main-wide">
  ${content}
  </main><script>${script}</script></body></html>`;
const viewports = [
  { name: "phone-375", width: 375, height: 812 },
  { name: "tablet-portrait-768", width: 768, height: 1024 },
  { name: "desktop-1440", width: 1440, height: 900 },
];
const stamp = { effective_at: "2026-12-12T12:00:00+00:00", effective_at_display: "2026-12-12 07:00:00",
  actor_display_name: "Synthetic Admin", actor_roles_at_time: ["ADMINISTRATOR"] };

function state() {
  return {
    categories: [
      { category_id: "cat-1", label: "Equipment", supply_related: false, vehicle_related: false, active: true, revision: 1 },
      { category_id: "cat-2", label: "Vehicle", supply_related: false, vehicle_related: true, active: true, revision: 2 },
    ],
    severities: [
      { code: "LOW", label: "Low", description: "Cosmetic or minor.", rank: 1, active: true, revision: 1 },
      { code: "MEDIUM", label: "Medium", description: "A workaround exists.", rank: 2, active: true, revision: 1 },
      { code: "HIGH", label: "High", description: "Impairs equipment needed on a call.", rank: 3, active: true, revision: 1 },
    ],
  };
}

function history(current) {
  return {
    history_truncated: false,
    categories: current.categories,
    severities: current.severities,
    category_history: current.categories.map((item) => ({ ...item, ...stamp, operation_id: "op-" + item.category_id })),
    severity_history: current.severities.map((item) => ({ ...item, ...stamp, operation_id: "op-" + item.code })),
  };
}

const browser = await chromium.launch({ headless: true });
try {
  for (const viewport of viewports) {
    const page = await browser.newPage({ viewport });
    const current = state();
    const posts = [];
    await page.route(`${origin}/**`, async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      const json = (status, body) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
      if (url.pathname === "/administration/deficiency-configuration/") {
        return route.fulfill({ status: 200, contentType: "text/html", body: html });
      }
      if (url.pathname === config.history_url && request.method() === "GET") {
        return json(200, history(current));
      }
      if (request.method() === "POST") {
        const body = JSON.parse(request.postData() || "{}");
        posts.push({ path: url.pathname, csrf: request.headers()["x-csrftoken"], body });
        if (url.pathname === config.reorder_url) {
          current.severities.forEach((item) => { item.rank = body.ranks[item.code]; item.revision += 1; });
          current.severities.sort((a, b) => a.rank - b.rank);
        }
        if (url.pathname === config.categories_url) {
          const item = current.categories.find((row) => row.category_id === body.category_id);
          Object.assign(item, { label: body.label, supply_related: body.supply_related,
            vehicle_related: body.vehicle_related, active: body.active, revision: item.revision + 1 });
        }
        return json(201, { status: "COMMITTED" });
      }
      return route.fulfill({ status: 404, contentType: "application/json", body: '{"code":"NOT_FOUND"}' });
    });
    try {
      await page.goto(`${origin}/administration/deficiency-configuration/`);
      const status = page.locator("#configuration-status");
      await assert.doesNotReject(status.filter({ hasText: "Configuration loaded." }).waitFor(), `${viewport.name}: did not load`);
      const categories = page.locator("#configuration-categories > li");
      assert.equal(await categories.count(), 2);
      assert.doesNotMatch(await page.locator("#configuration-categories").innerText(), /revision/i);
      const names = await page.getByLabel("Category name").evaluateAll((inputs) => inputs.map((input) => input.value));
      assert.deepEqual(names, ["Equipment", "Vehicle"]);

      // A pill toggles its checkbox and its look together.
      const supply = categories.nth(0).locator('input[name="supply_related"]');
      await categories.nth(0).locator("label.role-option", { hasText: "Supply-related" }).click();
      assert.equal(await supply.isChecked(), true);
      assert.equal(await supply.evaluate((input) => input.parentElement.classList.contains("is-assigned")), true);

      // Issue #553: control names in Chrome's own accessibility tree. A coarse guard only: headless
      // Chrome reported "Move up Medium" here while NVDA on Windows Chrome still read "Move upMedium"
      // (separate space text node, c81009e). The owner NVDA check is the real test; the harness pins
      // the no-break space that passed it.
      const cdp = await page.context().newCDPSession(page);
      const { nodes: axNodes } = await cdp.send("Accessibility.getFullAXTree");
      const axNames = axNodes.filter((node) => ["button", "DisclosureTriangle"].includes(node.role?.value))
        // Whitespace runs collapse to one space, as a screen reader speaks them: headless Chrome
        // reports "Move up" + a space + the no-break space as "Move up  Medium" (Codex, #559).
        .map((node) => (node.name?.value || "").replace(/\s+/g, " ").trim());
      for (const expected of ["Move up Medium", "Move down Medium", "Save Equipment", "History of Equipment"]) {
        assert.ok(axNames.includes(expected), `${viewport.name}: no accessible name "${expected}" in ${JSON.stringify(axNames)}`);
      }
      assert.deepEqual(axNames.filter((name) => /[a-z][A-Z]|Historyof|Saveof/.test(name)), [], `${viewport.name}: run-together names`);
      await cdp.detach();

      // Issue #553: pressing the drag handle without dragging leaves the row usable: not draggable,
      // and its fields still take a text selection.
      const mediumRow = page.locator('#configuration-severities > li[data-code="MEDIUM"]');
      await mediumRow.locator(".config-handle").click();
      assert.equal(await mediumRow.evaluate((row) => row.draggable), false, `${viewport.name}: row left draggable`);
      const mediumLabel = mediumRow.getByLabel("Label for MEDIUM");
      await mediumLabel.selectText();
      assert.deepEqual(await mediumLabel.evaluate((input) => [input.selectionStart, input.selectionEnd]), [0, "Medium".length]);

      // Move Medium up with the button: announced, focus kept on the level, order not yet saved.
      const order = () => page.locator("#configuration-severities > li").evaluateAll((rows) => rows.map((row) => row.dataset.code));
      assert.deepEqual(await order(), ["LOW", "MEDIUM", "HIGH"]);
      assert.equal(await page.getByRole("button", { name: "Move up Low" }).isDisabled(), true);
      await page.getByRole("button", { name: "Move up Medium" }).click();
      assert.deepEqual(await order(), ["MEDIUM", "LOW", "HIGH"]);
      assert.equal(await status.textContent(), "Medium moved to position 1 of 3. Select Save order to keep it.");
      assert.equal(await page.evaluate(() => document.activeElement.textContent.replace(/\s+/g, " ").trim()), "Move down Medium");
      assert.equal(await page.locator("#configuration-order-state").isHidden(), false);
      // The same move by keyboard: Move down is focused, Enter moves Medium back down one place.
      await page.keyboard.press("Enter");
      assert.deepEqual(await order(), ["LOW", "MEDIUM", "HIGH"]);
      await page.getByRole("button", { name: "Move up Medium" }).click();

      await page.getByRole("button", { name: "Save order" }).click();
      await status.filter({ hasText: "Saved the severity order." }).waitFor();
      // The Supply-related pill toggled above is not saved yet: the rebuild keeps it and says so.
      assert.equal(await status.textContent(),
        "Saved the severity order. Unsaved changes in 1 other row were kept; save that row to apply them.");
      assert.equal(await page.locator("#configuration-categories > li").nth(0).locator('input[name="supply_related"]').isChecked(), true);
      assert.deepEqual(posts[0].body.ranks, { MEDIUM: 1, LOW: 2, HIGH: 3 });
      assert.equal(posts[0].csrf, "synthetic-csrf");
      assert.deepEqual(await order(), ["MEDIUM", "LOW", "HIGH"]);
      assert.equal(await page.evaluate(() => document.activeElement.id), "configuration-status");

      // Save one category row with its pill change.
      await page.locator("#configuration-categories > li").nth(0).getByRole("button", { name: "Save Equipment" }).click();
      await status.filter({ hasText: "Saved category Equipment." }).waitFor();
      assert.deepEqual([posts[1].body.category_id, posts[1].body.supply_related], ["cat-1", true]);

      // A row's History opens to its revisions.
      const history = page.locator("#configuration-categories > li").nth(1).locator("details.config-history");
      await history.locator("summary").click();
      await history.locator("tbody tr").first().waitFor();
      assert.match(await history.locator("tbody tr").first().innerText(), /Vehicle-related/);

      // Layout: no sideways page scroll; buttons and pills large enough to tap.
      const metrics = await page.evaluate(() => ({
        documentWidth: document.documentElement.scrollWidth,
        small: [...document.querySelectorAll("#configuration-categories .button, #configuration-severities .button, #configuration-save-order, .config-pills .role-option, .config-history summary")]
          .filter((node) => node.offsetParent !== null)
          .map((node) => [node.textContent.trim(), Math.round(node.getBoundingClientRect().height)])
          .filter(([, height]) => height < 44),
      }));
      assert.ok(metrics.documentWidth <= viewport.width, `${viewport.name}: page scrolls sideways (${metrics.documentWidth}px)`);
      assert.deepEqual(metrics.small, [], `${viewport.name}: targets under 44 px`);
      console.log(`${viewport.name}: configuration screen passed`);
    } finally {
      await page.close();
    }
  }
} finally {
  await browser.close();
}
