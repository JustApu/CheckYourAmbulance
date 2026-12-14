#!/usr/bin/env node
// Responsive smoke for the deficiency Photos panel (issue #344) on the #343 API contract: list,
// add one photo, view it, and remove it with a reason, at phone, tablet and desktop widths.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => readFileSync(path.join(root, file), "utf8");
const css = [
  "cya/shell/templates/shell/shell.css",
  "cya/inspections/templates/inspections/inspection.css",
].map(read).join("\n");
const warning = "Do not photograph patients, patient information or anything that identifies a person.";
const panel = read("cya/inspections/templates/inspections/photos_panel.html")
  .replace(/^\{#.*#\}\n/, "")
  .replace("{{ photo_warning }}", warning)
  .replace("{% csrf_token %}", '<input type="hidden" name="csrfmiddlewaretoken" value="synthetic-csrf">')
  .replace('{{ photo_config|json_script:"photos-config" }}',
    '<script id="photos-config" type="application/json">{"deficiency_id": "def-1", "closed": false}</script>');
assert.ok(!/\{[%{#]/.test(panel), "photos panel still has template tags the smoke does not fill");
const script = read("cya/inspections/templates/inspections/photos.js");
// localhost is a secure context, which crypto.randomUUID() (operation ids) requires; every
// request is fulfilled by the routes below, so nothing listens on the port.
const origin = "http://localhost:47344";
const html = `<!doctype html><html lang="en"><head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Photos smoke</title><style>${css}</style></head><body><main>
  ${panel}
  </main><script>${script}</script></body></html>`;
// A 1x1 PNG, served for every image request.
const png = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
  "base64",
);
const viewports = [
  { name: "phone-375", width: 375, height: 812 },
  { name: "tablet-portrait-768", width: 768, height: 1024 },
  { name: "desktop-1440", width: 1440, height: 900 },
];

function photo(n) {
  return {
    id: `photo-${n}`, added_at: "2026-12-12T14:05:00Z", added_at_display: "12 Dec 2026 09:05",
    added_by: { id: "u1", display_name: "Synthetic Crew" }, width: 1, height: 1, size_bytes: 68,
    state: "ACTIVE", removal: null, purge: null,
    image_url: `/api/v1/deficiencies/def-1/photos/photo-${n}/image`, can_remove: true, can_purge: false,
  };
}

const browser = await chromium.launch({ headless: true });
try {
  for (const viewport of viewports) {
    const page = await browser.newPage({ viewport });
    const active = [photo(1)];
    const removed = [];
    const posts = [];
    let next = 2;
    await page.route(`${origin}/**`, async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      const json = (status, body) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
      if (url.pathname === "/problems/def-1/") {
        return route.fulfill({ status: 200, contentType: "text/html", body: html });
      }
      if (url.pathname.endsWith("/image")) {
        return route.fulfill({ status: 200, contentType: "image/png", body: png });
      }
      if (url.pathname === "/api/v1/deficiencies/def-1/photos" && request.method() === "GET") {
        return json(200, {
          status: "OK",
          limits: { max_bytes: 20000000, max_photos: 10, remaining: 10 - active.length, accepted: ["JPEG", "PNG", "HEIC"], can_add: true },
          photos: active, removed, removed_total: removed.length, removed_has_more: false, removed_next_cursor: null,
          images_withheld: false,
        });
      }
      if (url.pathname === "/api/v1/deficiencies/def-1/photos" && request.method() === "POST") {
        posts.push({ path: url.pathname, csrf: request.headers()["x-csrftoken"] });
        active.push(photo(next++));
        return json(201, { status: "OK", photo_id: active[active.length - 1].id });
      }
      const removal = url.pathname.match(/^\/api\/v1\/deficiencies\/def-1\/photos\/([^/]+)\/removals$/);
      if (removal && request.method() === "POST") {
        const body = JSON.parse(request.postData() || "{}");
        posts.push({ path: url.pathname, csrf: request.headers()["x-csrftoken"], reason: body.reason });
        const index = active.findIndex((p) => p.id === decodeURIComponent(removal[1]));
        const [gone] = active.splice(index, 1);
        removed.unshift({ ...gone, state: "REMOVED", image_url: null, can_remove: false,
          removal: { at_display: "12 Dec 2026 10:00", by: { display_name: "Synthetic Crew" }, reason: body.reason } });
        return json(201, { status: "OK", result: "REMOVED" });
      }
      return route.fulfill({ status: 404, contentType: "application/json", body: '{"code":"NOT_FOUND"}' });
    });
    try {
      await page.goto(`${origin}/problems/def-1/`);
      const status = page.locator("#photos-status");
      await assert.doesNotReject(status.filter({ hasText: "1 photo." }).waitFor(), `${viewport.name}: list did not load`);
      assert.equal(await page.getByRole("heading", { name: "Photos" }).count(), 1);
      // PHO-5: limits and the warning come before the file input, which they describe.
      assert.equal(await page.getByLabel("Choose photos").getAttribute("aria-describedby"), "photos-limits photos-warning");
      assert.match(await page.locator("#photos-limits").textContent(), /up to 20 MB each/);
      await page.getByRole("img", { name: /Photo 1, added by Synthetic Crew/ }).waitFor();
      const loaded = await page.locator(".photo-image").first().evaluate((img) => img.complete && img.naturalWidth > 0);
      assert.ok(loaded, `${viewport.name}: photo image did not load`);

      // Add one photo.
      await page.getByLabel("Choose photos").setInputFiles({ name: "synthetic.png", mimeType: "image/png", buffer: png });
      await page.getByRole("button", { name: "Add photos" }).click();
      await page.getByRole("img", { name: /Photo 2, added by/ }).waitFor();
      assert.equal(await page.locator("#photos-list > li").count(), 2);
      assert.equal(posts[0].csrf, "synthetic-csrf");
      assert.equal(await page.getByLabel("Choose photos").inputValue(), "", `${viewport.name}: file choice not cleared`);

      // Remove it with a required reason.
      await page.getByRole("button", { name: "Remove photo 2" }).click();
      await page.getByRole("button", { name: "Remove photo", exact: true }).click();
      await page.locator(".photo-reason-result").filter({ hasText: "A reason is required." }).waitFor();
      assert.equal(posts.length, 1, `${viewport.name}: an empty reason was sent`);
      await page.getByLabel("Why remove photo 2?").fill("Blurred");
      await page.getByRole("button", { name: "Remove photo", exact: true }).click();
      await status.filter({ hasText: "Photo 2 removed." }).waitFor();
      assert.equal(posts[1].reason, "Blurred");
      assert.equal(await page.locator("#photos-list > li").count(), 1);
      assert.equal(await page.locator("#photos-removed-count").textContent(), "1");
      assert.equal(await page.locator("#photos-removed").isHidden(), false);
      assert.equal(await page.locator("#photos-removed-more").isHidden(), true);

      // Layout: no sideways scrolling; targets at least 48 px tall; images fit the column.
      const metrics = await page.evaluate(() => ({
        documentWidth: document.documentElement.scrollWidth,
        targets: [...document.querySelectorAll(".deficiency-photos .button, .photo-actions a, #photos-submit")]
          .filter((node) => node.offsetParent !== null)
          .map((node) => [node.textContent.trim(), node.getBoundingClientRect().height]),
        images: [...document.querySelectorAll(".photo-image")].map((img) => [
          img.getBoundingClientRect().right, img.closest("section").getBoundingClientRect().right]),
      }));
      assert.ok(metrics.documentWidth <= viewport.width, `${viewport.name}: page scrolls sideways (${metrics.documentWidth}px)`);
      assert.ok(metrics.targets.length >= 2, `${viewport.name}: expected visible photo controls`);
      for (const [label, height] of metrics.targets) {
        assert.ok(height >= 48, `${viewport.name}: "${label}" is ${height}px tall`);
      }
      for (const [imageRight, sectionRight] of metrics.images) {
        assert.ok(imageRight <= sectionRight + 0.5, `${viewport.name}: a photo overflows its panel`);
      }
    } finally {
      await page.close();
    }
  }
} finally {
  await browser.close();
}
console.log("photos panel browser smoke passed");
