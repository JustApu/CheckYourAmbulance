/* Offline checks for the deficiency Photos panel (issue #344) against the #343 contract. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.resolve(__dirname, "../templates/inspections/photos.js"), "utf8");

class Element {
  constructor(tagName = "div", id = "", doc = null) {
    this.tagName = tagName.toUpperCase();
    this.id = id;
    this.dataset = {};
    this.children = [];
    this.listeners = {};
    this.attributes = {};
    this.hidden = false;
    this.value = "";
    this.parentNode = null;
    this._text = "";
    this._doc = doc;
  }
  set textContent(text) { this.children.forEach((c) => { c.parentNode = null; }); this.children = []; this._text = String(text); }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  appendChild(child) {
    if (child.parentNode) { child.parentNode.removeChild(child); }
    this.children.push(child); child.parentNode = this; return child;
  }
  removeChild(child) {
    const index = this.children.indexOf(child);
    if (index < 0) { throw new Error("not a child"); }
    this.children.splice(index, 1); child.parentNode = null;
    if (this._doc && this._doc.activeElement && (child === this._doc.activeElement || child.contains(this._doc.activeElement))) {
      this._doc.activeElement = null; // focus lost to <body>
    }
    return child;
  }
  replaceChild(next, old) { const i = this.children.indexOf(old); this.children[i] = next; next.parentNode = this; old.parentNode = null; return old; }
  get firstChild() { return this.children[0] || null; }
  contains(node) { return node === this || this.children.some((c) => c.contains(node)); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(name, fn) { (this.listeners[name] = this.listeners[name] || []).push(fn); }
  async fire(name, extra = {}) {
    const event = Object.assign({preventDefault() {}, currentTarget: this}, extra);
    for (const fn of this.listeners[name] || []) { await fn(event); }
  }
  focus() { this._doc.activeElement = this; }
  querySelector(selector) {
    const match = selector.match(/\[name=([a-z_]+)\]/);
    return match ? this.all().find((n) => n.name === match[1]) || null : null;
  }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  find(predicate) { return this.all().find(predicate) || null; }
  findAll(predicate) { return this.all().filter(predicate); }
}

const tick = () => new Promise((resolve) => setImmediate(resolve));
async function settle() { for (let i = 0; i < 20; i += 1) { await tick(); } }

function page({deficiencyId = "def-1", closed = false} = {}) {
  const doc = {activeElement: null};
  const ids = ["photos-title", "photos-status", "photos-error", "photos-withheld", "photos-unavailable",
    "photos-add", "photos-limits", "photos-form", "photos-file", "photos-uploads", "photos-list",
    "photos-removed", "photos-removed-count", "photos-removed-list", "photos-removed-more",
    "photos-removed-more-status", "photos-submit"];
  const nodes = Object.fromEntries(ids.map((id) => [id, new Element("div", id, doc)]));
  nodes["photos-add"].hidden = true;
  nodes["photos-removed"].hidden = true;
  nodes["photos-removed-more"].hidden = true;
  const csrf = new Element("input", "", doc); csrf.name = "csrfmiddlewaretoken"; csrf.value = "synthetic-csrf";
  nodes["photos-form"].appendChild(csrf);
  nodes["photos-file"].files = [];
  nodes["photos-config"] = {textContent: JSON.stringify({deficiency_id: deficiencyId, closed})};
  doc.getElementById = (id) => nodes[id] || null;
  doc.createElement = (tag) => new Element(tag, "", doc);
  const fetches = [];
  const fetchQueue = [];
  const xhrs = [];
  const xhrQueue = [];
  let operationNumber = 0;
  class XMLHttpRequest {
    constructor() { this.upload = new Element("upload", "", doc); this.listeners = {}; this.headers = {}; }
    open(method, url) { this.method = method; this.url = url; }
    setRequestHeader(name, value) { this.headers[name] = value; }
    addEventListener(name, fn) { this.listeners[name] = fn; }
    send(data) {
      this.data = data; xhrs.push(this);
      const next = xhrQueue.shift();
      setImmediate(async () => {
        if (next.progress) {
          for (const [loaded, total] of next.progress) { await this.upload.fire("progress", {lengthComputable: true, loaded, total}); }
        }
        if (next.status === 0) { this.listeners.error(); return; }
        await this.upload.fire("load");
        this.status = next.status; this.responseText = JSON.stringify(next.body || {});
        this.listeners.load();
      });
    }
  }
  const context = {
    document: doc,
    window: {crypto: {randomUUID: () => `123e4567-e89b-42d3-a456-${String(++operationNumber).padStart(12, "0")}`}},
    JSON, Math, Promise, Array, encodeURIComponent, setImmediate,
    XMLHttpRequest,
    FormData: class { constructor() { this.parts = []; } append(name, value) { this.parts.push([name, value]); } },
    fetch: async (url, options = {}) => {
      fetches.push({url, options});
      const next = fetchQueue.shift();
      if (!next) { throw new Error("unexpected fetch " + url); }
      if (next.network) { throw new TypeError("Failed to fetch"); }
      return {ok: next.status >= 200 && next.status < 300, status: next.status, json: async () => next.body};
    },
  };
  return {doc, nodes, fetches, fetchQueue, xhrs, xhrQueue, context};
}

function start(p) { vm.createContext(p.context); vm.runInContext(source, p.context); }

const limits = (extra = {}) => ({max_bytes: 20000000, max_photos: 10, remaining: 8, accepted: ["JPEG", "PNG", "HEIC"], can_add: true, ...extra});
const photo = (n, extra = {}) => ({
  id: "photo-" + n, added_at: "2026-12-12T14:05:00Z", added_at_display: "12 Dec 2026 09:05",
  added_by: {id: "u1", display_name: "Synthetic Crew"}, width: 2048, height: 1536, size_bytes: 400000,
  state: "ACTIVE", removal: null, purge: null,
  image_url: "/api/v1/deficiencies/def-1/photos/photo-" + n + "/image", can_remove: false, can_purge: false, ...extra,
});
const listing = (photos, removed = [], extra = {}) => ({status: 200, body: {status: "OK", limits: limits(extra.limits), photos, removed, ...(extra.body || {})}});

(async () => {
  // 1. Load: the list, the limits shown before a file is chosen (PHO-5), removed records only.
  {
    const p = page();
    const gone = photo(3, {state: "REMOVED", image_url: null, can_purge: true,
      removal: {at_display: "12 Dec 2026 10:00", by: {display_name: "Synthetic Supervisor"}, reason: "Blurred"}});
    p.fetchQueue.push(listing([photo(1, {can_remove: true}), photo(2)], [gone]));
    start(p); await settle();
    assert.equal(p.fetches[0].url, "/api/v1/deficiencies/def-1/photos");
    assert.equal(p.fetches[0].options.cache, "no-store");
    assert.equal(p.nodes["photos-status"].textContent, "2 photos.");
    assert.equal(p.nodes["photos-add"].hidden, false);
    assert.equal(p.nodes["photos-limits"].textContent,
      "JPEG, PNG or HEIC photos, up to 20 MB each. A problem can have 10 photos; 8 more can be added.");
    const images = p.nodes["photos-list"].findAll((n) => n.tagName === "IMG");
    assert.deepEqual(images.map((i) => i.alt), [
      "Photo 1, added by Synthetic Crew, 12 Dec 2026 09:05", "Photo 2, added by Synthetic Crew, 12 Dec 2026 09:05"]);
    assert.equal(images[0].loading, "lazy");
    const downloads = p.nodes["photos-list"].findAll((n) => n.tagName === "A" && n.textContent.startsWith("Download"));
    assert.equal(downloads[0].href, "/api/v1/deficiencies/def-1/photos/photo-1/image?download=1");
    assert.equal(p.nodes["photos-list"].findAll((n) => n.textContent === "Remove photo 1" && n.tagName === "BUTTON").length, 1);
    assert.equal(p.nodes["photos-list"].findAll((n) => n.textContent === "Remove photo 2" && n.tagName === "BUTTON").length, 0);
    assert.equal(p.nodes["photos-removed"].hidden, false);
    assert.equal(p.nodes["photos-removed-count"].textContent, "1");
    const removedText = p.nodes["photos-removed-list"].textContent;
    assert.match(removedText, /Removed by Synthetic Supervisor, 12 Dec 2026 10:00: Blurred/);
    assert.equal(p.nodes["photos-removed-list"].findAll((n) => n.tagName === "IMG" || n.tagName === "A").length, 0);
    assert.ok(p.nodes["photos-removed-list"].find((n) => n.textContent === "Purge image of removed photo 1"));
  }

  // 2. Upload: progress, saved only on 201, a lost reply kept as "not confirmed" with a retry that
  //    sends the same operation id and file; the choice is cleared; focus lands on the result.
  {
    const p = page();
    p.fetchQueue.push(listing([]));
    start(p); await settle();
    const a = {name: "a.jpg", size: 1000}, b = {name: "b.heic", size: 2000};
    p.nodes["photos-file"].files = [a, b];
    p.nodes["photos-file"].value = "C:\\fakepath\\a.jpg";
    p.xhrQueue.push({status: 201, body: {status: "COMMITTED", photo: photo(1)}, progress: [[50, 100], [100, 100]]});
    p.xhrQueue.push({status: 0});
    p.fetchQueue.push(listing([photo(1)]));
    await p.nodes["photos-form"].fire("submit"); await settle();
    assert.equal(p.xhrs.length, 2);
    assert.equal(p.xhrs[0].method, "POST");
    assert.equal(p.xhrs[0].url, "/api/v1/deficiencies/def-1/photos");
    assert.equal(p.xhrs[0].headers["X-CSRFToken"], "synthetic-csrf");
    assert.equal(p.xhrs[0].data.parts[0][0], "operation_id");
    assert.deepEqual(p.xhrs[0].data.parts[1], ["photo", a]);
    const rows = p.nodes["photos-uploads"].children;
    assert.equal(rows[0].children[0].textContent, "Photo 1 of 2: added.");
    assert.match(rows[1].children[0].textContent, /^Photo 2 of 2: not confirmed\. .*can't be added twice\.$/);
    assert.equal(p.nodes["photos-file"].value, "");
    assert.equal(p.nodes["photos-status"].textContent, "1 photo added. 1 photo not confirmed; use its Retry button. 1 photo.");
    assert.equal(p.doc.activeElement, p.nodes["photos-status"]);
    const firstId = p.xhrs[1].data.parts[0][1];
    const retry = rows[1].find((n) => n.tagName === "BUTTON");
    assert.equal(retry.textContent, "Retry photo 2 of 2");
    p.xhrQueue.push({status: 201, body: {status: "COMMITTED", photo: photo(2)}});
    p.fetchQueue.push(listing([photo(1), photo(2)]));
    await retry.fire("click"); await settle();
    assert.equal(p.xhrs[2].data.parts[0][1], firstId); // same operation id: the replay can't add twice
    assert.deepEqual(p.xhrs[2].data.parts[1], ["photo", b]);
    assert.equal(p.nodes["photos-status"].textContent, "Photo 2 of 2 added. 2 photos.");
    assert.equal(p.doc.activeElement, p.nodes["photos-status"]);
  }

  // 3. Refusals: an oversized file is not sent; a 4xx is definite, worded without its code; a
  //    scanner outage is retryable; nothing chosen is an error on the field.
  {
    const p = page();
    p.fetchQueue.push(listing([]));
    start(p); await settle();
    await p.nodes["photos-form"].fire("submit"); await settle();
    assert.equal(p.nodes["photos-error"].hidden, false);
    assert.equal(p.nodes["photos-error"].textContent, "Choose at least one photo first.");
    assert.equal(p.nodes["photos-file"].getAttribute("aria-invalid"), "true");
    assert.equal(p.doc.activeElement, p.nodes["photos-file"]);
    p.nodes["photos-file"].files = [{name: "big.jpg", size: 25000000}, {name: "doc.pdf", size: 10}, {name: "c.jpg", size: 10}];
    p.xhrQueue.push({status: 415, body: {code: "PHOTO_TYPE_NOT_ACCEPTED"}});
    p.xhrQueue.push({status: 503, body: {code: "SCAN_UNAVAILABLE"}});
    p.fetchQueue.push(listing([]));
    await p.nodes["photos-form"].fire("submit"); await settle();
    assert.equal(p.xhrs.length, 2); // the oversized file never left the browser
    const rows = p.nodes["photos-uploads"].children;
    assert.equal(rows[0].children[0].textContent, "Photo 1 of 3: not added. This file is larger than the limit. The limit is 20 MB.");
    assert.equal(rows[1].children[0].textContent, "Photo 2 of 3: not added. This isn't a JPEG, PNG or HEIC photo, or it's animated.");
    assert.doesNotMatch(rows[1].textContent, /PHOTO_TYPE_NOT_ACCEPTED/);
    assert.match(rows[2].children[0].textContent, /Photos can't be checked right now\. Try again in a few minutes\./);
    assert.ok(rows[2].find((n) => n.tagName === "BUTTON"));
    assert.equal(p.nodes["photos-error"].hidden, true);
    assert.equal(p.nodes["photos-status"].textContent, "2 photos not added. 1 photo not confirmed; use its Retry button. No photos.");
  }

  // 4. Remove: a reason is required; a lost reply keeps the same request for Retry; success
  //    reloads, says what happened and puts focus on that message.
  {
    const p = page();
    p.fetchQueue.push(listing([photo(1, {can_remove: true})]));
    start(p); await settle();
    const opener = p.nodes["photos-list"].find((n) => n.textContent === "Remove photo 1" && n.tagName === "BUTTON");
    const form = p.nodes["photos-list"].find((n) => n.tagName === "FORM");
    const reason = form.find((n) => n.tagName === "TEXTAREA");
    const result = form.find((n) => n.getAttribute("role") === "status");
    assert.equal(form.hidden, true);
    await opener.fire("click");
    assert.equal(form.hidden, false);
    assert.equal(p.doc.activeElement, reason);
    await form.fire("submit"); await settle();
    assert.equal(p.fetches.length, 1); // nothing sent without a reason
    assert.equal(result.textContent, "A reason is required.");
    assert.equal(reason.getAttribute("aria-invalid"), "true");
    reason.value = "Wrong vehicle";
    p.fetchQueue.push({status: 503, body: {code: "UNAVAILABLE"}});
    await form.fire("submit"); await settle();
    const sent = p.fetches[1];
    assert.equal(sent.url, "/api/v1/deficiencies/def-1/photos/photo-1/removals");
    assert.equal(sent.options.headers["X-CSRFToken"], "synthetic-csrf");
    assert.match(result.textContent, /^Not confirmed/);
    const submit = form.find((n) => n.tagName === "BUTTON" && n.type === "submit");
    assert.equal(submit.textContent, "Retry");
    assert.equal(reason.disabled, true);
    p.fetchQueue.push({status: 201, body: {status: "COMMITTED"}});
    p.fetchQueue.push(listing([], [photo(1, {state: "REMOVED", image_url: null,
      removal: {at_display: "12 Dec 2026 10:00", by: {display_name: "Synthetic Crew"}, reason: "Wrong vehicle"}})]));
    await form.fire("submit"); await settle();
    assert.equal(p.fetches[2].options.body, sent.options.body); // same operation id and reason
    assert.equal(p.nodes["photos-status"].textContent, "Photo 1 removed. No photos.");
    assert.equal(p.doc.activeElement, p.nodes["photos-status"]);
    assert.equal(p.nodes["photos-removed"].hidden, false);
  }

  // 5. Purge: 202 shows pending until recorded; a definite refusal releases the operation id.
  {
    const p = page();
    const gone = (extra) => photo(1, {state: "REMOVED", image_url: null, can_purge: true,
      removal: {at_display: "12 Dec 2026 10:00", by: "Synthetic Admin", reason: "Shows a patient"}, ...extra});
    p.fetchQueue.push(listing([], [gone()]));
    start(p); await settle();
    const form = p.nodes["photos-removed-list"].find((n) => n.tagName === "FORM");
    const reason = form.find((n) => n.tagName === "TEXTAREA");
    reason.value = "Patient visible";
    p.fetchQueue.push({status: 409, body: {code: "PHOTO_NOT_REMOVED"}});
    await form.fire("submit"); await settle();
    const firstBody = JSON.parse(p.fetches[1].options.body);
    assert.equal(p.fetches[1].url, "/api/v1/deficiencies/def-1/photos/photo-1/purges");
    assert.equal(form.find((n) => n.getAttribute("role") === "status").textContent, "Remove the photo before purging its image.");
    p.fetchQueue.push({status: 202, body: {status: "PURGE_PENDING"}});
    p.fetchQueue.push(listing([], [gone({can_purge: false, purge: {state: "PENDING", at_display: "12 Dec 2026 10:05", by: {display_name: "Synthetic Admin"}, reason: "Patient visible"}})]));
    await form.fire("submit"); await settle();
    assert.notEqual(JSON.parse(p.fetches[2].options.body).operation_id, firstBody.operation_id);
    assert.match(p.nodes["photos-status"].textContent, /^Image purge requested\. It shows as pending until it is recorded\./);
    assert.match(p.nodes["photos-removed-list"].textContent, /Image purge pending, requested by Synthetic Admin/);
  }

  // 6. Troubleshooting access (PHO-6): no image, link or form; only who added each photo and when.
  {
    const p = page();
    p.fetchQueue.push(listing([photo(1, {image_url: null, can_remove: false})], [], {body: {images_withheld: true}, limits: {can_add: false}}));
    start(p); await settle();
    assert.equal(p.nodes["photos-withheld"].hidden, false);
    assert.equal(p.nodes["photos-add"].hidden, true);
    assert.equal(p.nodes["photos-unavailable"].hidden, true);
    assert.equal(p.nodes["photos-list"].findAll((n) => ["IMG", "A", "FORM", "BUTTON"].includes(n.tagName)).length, 0);
    assert.equal(p.nodes["photos-list"].textContent, "Photo 1, added by Synthetic Crew, 12 Dec 2026 09:05");
  }

  // 7. A closed problem and a full one say why photos can't be added; a failed load says so.
  {
    const p = page({closed: true});
    p.fetchQueue.push(listing([photo(1)], [], {limits: {can_add: false}}));
    start(p); await settle();
    assert.equal(p.nodes["photos-add"].hidden, true);
    assert.equal(p.nodes["photos-unavailable"].textContent, "This problem is closed, so photos can't be added.");
    const full = page();
    full.fetchQueue.push(listing([], [], {limits: {can_add: false, remaining: 0}}));
    start(full); await settle();
    assert.equal(full.nodes["photos-unavailable"].textContent, "This problem has the most photos allowed. Remove one to add another.");
    const broken = page();
    broken.fetchQueue.push({status: 404, body: {code: "NOT_FOUND"}});
    start(broken); await settle();
    assert.equal(broken.nodes["photos-status"].textContent, "Photos couldn't be loaded. Reload the page to try again.");
    assert.equal(broken.nodes["photos-add"].hidden, true);
  }

  // 8. The id fills one encoded path segment; "." or ".." stops the panel before any request.
  {
    const p = page({deficiencyId: "a/b?c"});
    p.fetchQueue.push(listing([]));
    start(p); await settle();
    assert.equal(p.fetches[0].url, "/api/v1/deficiencies/a%2Fb%3Fc/photos");
    const bad = page({deficiencyId: ".."});
    assert.throws(() => start(bad), /INVALID_LINK/);
    assert.equal(bad.fetches.length, 0);
  }
  // 9. Removed records page 50 at a time: the count is the total, and older pages load on request.
  {
    const p = page();
    const gone = (n) => photo(n, {state: "REMOVED", image_url: null,
      removal: {at_display: "12 Dec 2026 10:00", by: {display_name: "Synthetic Supervisor"}, reason: "Blurred"}});
    p.fetchQueue.push(listing([], [gone(60), gone(59)],
      {body: {removed_total: 3, removed_has_more: true, removed_next_cursor: 59}}));
    start(p); await settle();
    assert.equal(p.nodes["photos-removed-count"].textContent, "3");
    assert.equal(p.nodes["photos-removed"].hidden, false);
    const more = p.nodes["photos-removed-more"];
    assert.equal(more.hidden, false);
    // A failed page keeps the button and says so.
    p.fetchQueue.push({network: true});
    more.focus(); await more.fire("click"); await settle();
    assert.equal(p.fetches[1].url, "/api/v1/deficiencies/def-1/photos?removed_before=59");
    assert.equal(p.nodes["photos-removed-more-status"].textContent, "Older removed photos couldn't be loaded. Try again.");
    assert.equal(more.hidden, false);
    assert.equal(p.nodes["photos-removed-list"].children.length, 2);
    // The last page appends, numbering on, hides the button and keeps focus in the panel.
    p.fetchQueue.push({status: 200, body: {status: "OK", limits: limits(), photos: [], removed: [gone(12)],
      removed_total: 3, removed_has_more: false, removed_next_cursor: null}});
    await more.fire("click"); await settle();
    assert.equal(p.fetches[2].url, "/api/v1/deficiencies/def-1/photos?removed_before=59");
    assert.equal(p.nodes["photos-removed-list"].children.length, 3);
    assert.equal(more.hidden, true);
    assert.equal(p.nodes["photos-removed-more-status"].textContent, "Showing removed photos 3 to 3.");
    assert.equal(p.doc.activeElement, p.nodes["photos-removed-more-status"]);
  }
  // 10. A second Add while a batch is uploading is ignored: one POST per chosen file, and the
  //     button is disabled until the batch ends (Codex, #533 comment 7683900778).
  {
    const p = page();
    p.fetchQueue.push(listing([]));
    start(p); await settle();
    p.nodes["photos-file"].files = [{name: "a.jpg", size: 1000}];
    p.nodes["photos-file"].value = "C:\\fakepath\\a.jpg";
    p.xhrQueue.push({status: 201, body: {status: "COMMITTED", photo: photo(1)}});
    p.fetchQueue.push(listing([photo(1)]));
    const form = p.nodes["photos-form"];
    const first = form.fire("submit");
    assert.equal(p.nodes["photos-submit"].disabled, true);
    const second = form.fire("submit");
    await Promise.all([first, second]); await settle();
    assert.equal(p.xhrs.length, 1);
    assert.equal(p.fetches.length, 2);
    assert.equal(p.nodes["photos-submit"].disabled, false);
    assert.equal(p.nodes["photos-status"].textContent, "1 photo added. 1 photo.");
  }
  // 11. A later batch keeps an earlier unconfirmed row: its Retry still sends the original operation
  //     id and file, so a reply lost after a commit cannot become a duplicate (Codex, #533 review
  //     6323797997). Rows with a known outcome are cleared as before.
  {
    const p = page();
    p.fetchQueue.push(listing([]));
    start(p); await settle();
    const a = {name: "a.jpg", size: 1000}, b = {name: "b.jpg", size: 1000}, c = {name: "c.jpg", size: 1000};
    p.nodes["photos-file"].files = [a, b];
    p.xhrQueue.push({status: 201, body: {status: "COMMITTED", photo: photo(1)}});
    p.xhrQueue.push({status: 0});
    p.fetchQueue.push(listing([photo(1)]));
    await p.nodes["photos-form"].fire("submit"); await settle();
    const lostId = p.xhrs[1].data.parts[0][1];
    p.nodes["photos-file"].files = [c];
    p.xhrQueue.push({status: 201, body: {status: "COMMITTED", photo: photo(3)}});
    p.fetchQueue.push(listing([photo(1), photo(3)]));
    await p.nodes["photos-form"].fire("submit"); await settle();
    const rows = p.nodes["photos-uploads"].children;
    assert.equal(rows.length, 2); // the added row from batch 1 is gone; the unconfirmed one stays
    assert.match(rows[0].children[0].textContent, /^Photo 2 of 2: not confirmed\./);
    assert.equal(rows[1].children[0].textContent, "Photo 1 of 1, batch 2: added.");
    const retry = rows[0].find((n) => n.tagName === "BUTTON");
    assert.equal(retry.textContent, "Retry photo 2 of 2");
    p.xhrQueue.push({status: 201, body: {status: "COMMITTED", photo: photo(2)}});
    p.fetchQueue.push(listing([photo(1), photo(2), photo(3)]));
    await retry.fire("click"); await settle();
    assert.equal(p.xhrs[3].data.parts[0][1], lostId);
    assert.deepEqual(p.xhrs[3].data.parts[1], ["photo", b]);
    // Once confirmed, the row is cleared by the next batch like any other.
    p.nodes["photos-file"].files = [{name: "d.jpg", size: 1000}];
    p.xhrQueue.push({status: 201, body: {status: "COMMITTED", photo: photo(4)}});
    p.fetchQueue.push(listing([photo(1), photo(2), photo(3), photo(4)]));
    await p.nodes["photos-form"].fire("submit"); await settle();
    assert.equal(p.nodes["photos-uploads"].children.length, 1);
    assert.equal(p.nodes["photos-uploads"].children[0].children[0].textContent, "Photo 1 of 1: added.");
  }

  // 12. Two batches that each leave their second photo unconfirmed: both rows and both Retry
  //     buttons have distinct names (Codex, #533 comment 7685439392).
  {
    const p = page();
    p.fetchQueue.push(listing([]));
    start(p); await settle();
    for (const names of [["a.jpg", "b.jpg"], ["c.jpg", "d.jpg"]]) {
      p.nodes["photos-file"].files = names.map((name) => ({name, size: 1000}));
      p.xhrQueue.push({status: 201, body: {status: "COMMITTED", photo: photo(1)}});
      p.xhrQueue.push({status: 0});
      p.fetchQueue.push(listing([photo(1)]));
      await p.nodes["photos-form"].fire("submit"); await settle();
    }
    const buttons = p.nodes["photos-uploads"].findAll((n) => n.tagName === "BUTTON").map((b) => b.textContent);
    assert.deepEqual(buttons, ["Retry photo 2 of 2", "Retry photo 2 of 2, batch 2"]);
    const texts = p.nodes["photos-uploads"].children.map((row) => row.children[0].textContent.split(":")[0]);
    assert.equal(new Set(texts).size, texts.length);
  }
  console.log("deficiency photos panel harness passed");
})().catch((error) => { console.error(error); process.exitCode = 1; });
