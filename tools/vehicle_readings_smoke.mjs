#!/usr/bin/env node
// Responsive smoke for compact vehicle readings, with the vehicle's established distance unit and
// with the unit menu shown before its first reading (issue #872). Paper entry shares the form but keeps
// its three columns on phones, where the unit menu still cuts its save label.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { captureBrowserEvidence } from "./capture_browser_evidence.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const css = [
  "cya/shell/templates/shell/shell.css",
  "cya/inspections/templates/inspections/inspection.css",
].map((file) => readFileSync(path.join(root, file), "utf8")).join("\n");
const viewports = [
  { name: "phone-320", width: 320, height: 720 },
  { name: "phone-375", width: 375, height: 812 },
  { name: "large-phone-600", width: 600, height: 900 },
  { name: "tablet-portrait-768", width: 768, height: 1024 },
  { name: "tablet-landscape-1024", width: 1024, height: 768 },
  { name: "desktop-1440", width: 1440, height: 900 },
];
const establishedUnit = `<input id="odo-unit" type="hidden" value="km">`;
const unitMenu = `<label class="vehicle-reading-field" for="odo-unit">
        <span>Distance unit</span>
        <select id="odo-unit"><option value="mi">miles</option><option value="km">kilometres</option></select>
      </label>`;
// The unit menu adds a second row on phones; its limit allows for a label that wraps in wider fonts.
const forms = [
  { name: "", unit: establishedUnit, mileage: "Mileage (kilometres)", menus: 0, value: "km", maxCardHeight: 210, phoneColumns: 3 },
  { name: "unit-menu-", unit: unitMenu, mileage: "Mileage", menus: 1, value: "mi", maxCardHeight: 300, phoneColumns: 2 },
  { name: "paper-unit-menu-", paper: true, unit: unitMenu, mileage: "Mileage", menus: 1, value: "mi", maxCardHeight: 300, phoneColumns: 3 },
];
const pageHtml = (form) => `<!doctype html><html lang="en"><head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <style>${css}</style></head><body><main>
  <section aria-labelledby="odo-heading" class="panel vehicle-readings${form.paper ? "" : " session-readings"}">
    <h2 id="odo-heading">Vehicle readings</h2>
    <form id="odometer-form" novalidate><div class="vehicle-readings-fields">
      <label class="vehicle-reading-field" for="odo-value">
        <span>Mileage${form.menus ? "" : ' <span class="muted">(kilometres)</span>'}</span>
        <input id="odo-value" class="number-input" type="text" inputmode="decimal" autocomplete="off" required>
      </label>
      ${form.unit}
      <label class="vehicle-reading-field" for="odo-hours">
        <span>Engine hours (optional)</span>
        <input id="odo-hours" class="number-input" type="text" inputmode="decimal" autocomplete="off">
      </label>
      <button type="submit" class="button primary">Record readings</button>
    </div></form>
    <p class="muted readings-save-note">Audited history: select Record after entering complete values.</p>
  </section></main></body></html>`;

const browser = await chromium.launch({ headless: true });
try {
  for (const [form, viewport] of forms.flatMap((form) => viewports.map((viewport) => [form, viewport]))) {
    const label = `${form.name}${viewport.name}`;
    const page = await browser.newPage({ viewport });
    try {
      await page.setContent(pageHtml(form), { waitUntil: "load" });
      assert.equal(await page.getByRole("heading", { name: "Vehicle readings" }).count(), 1);
      assert.equal(await page.getByLabel(form.mileage, { exact: true }).getAttribute("inputmode"), "decimal");
      assert.equal(await page.getByLabel("Engine hours (optional)").getAttribute("inputmode"), "decimal");
      assert.equal(await page.locator("#odo-unit").inputValue(), form.value);
      assert.equal(await page.locator("select").count(), form.menus, `${label}: unexpected distance unit menu`);
      const noteFontSize = await page.locator(".readings-save-note").evaluate(
        (element) => parseFloat(getComputedStyle(element).fontSize),
      );
      assert.ok(noteFontSize >= 16, `${label}: vehicle-reading save instruction is smaller than body text (${noteFontSize}px)`);
      const metrics = await page.evaluate(() => ({
        documentWidth: document.documentElement.scrollWidth,
        cardHeight: document.querySelector(".vehicle-readings").getBoundingClientRect().height,
        saveHeight: document.querySelector("#odometer-form button").getBoundingClientRect().height,
        saveRight: document.querySelector("#odometer-form button").getBoundingClientRect().right,
        formRight: document.querySelector("#odometer-form").getBoundingClientRect().right,
        columns: getComputedStyle(document.querySelector(".vehicle-readings-fields")).gridTemplateColumns.split(" ").length,
        saveLabelCut: (() => {
          const button = document.querySelector("#odometer-form button");
          return button.scrollWidth - button.clientWidth;
        })(),
        lowestField: Math.min(...[...document.querySelectorAll("#odometer-form :is(input:not([type=hidden]), select)")]
          .map((field) => field.getBoundingClientRect().height)),
      }));
      assert.ok(metrics.documentWidth <= viewport.width, `${label}: horizontal overflow ${JSON.stringify(metrics)}`);
      assert.ok(metrics.cardHeight <= form.maxCardHeight, `${label}: readings card is not compact ${JSON.stringify(metrics)}`);
      assert.ok(metrics.saveHeight >= 48, `${label}: save target is too small ${JSON.stringify(metrics)}`);
      assert.ok(metrics.lowestField >= 48, `${label}: field target is too small ${JSON.stringify(metrics)}`);
      if (viewport.width <= 480) {
        assert.equal(metrics.columns, form.phoneColumns, `${label}: unexpected phone columns ${JSON.stringify(metrics)}`);
      }
      if (!form.paper) assert.ok(metrics.saveLabelCut <= 0, `${label}: save label is cut off ${JSON.stringify(metrics)}`);
      assert.ok(metrics.saveRight <= metrics.formRight + 0.5, `${label}: save button leaves the form ${JSON.stringify(metrics)}`);
      await captureBrowserEvidence(page, `vehicle-readings-${label}.png`);
      console.log(`${label}: compact readings layout passed`);
    } finally {
      await page.close();
    }
  }
} finally {
  await browser.close();
}
