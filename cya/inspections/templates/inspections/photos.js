(() => {
  "use strict";
  // Issue #344: the deficiency page's Photos panel, on the #343 photo API (contract revision 5,
  // #343 comment 7657388844). A photo is shown as saved only after the server's 201 (PHO-5); a
  // reply that never came or a 5xx is "not confirmed" and offers a retry with the same operation
  // id, so a retry cannot add the photo twice. A 4xx is a definite refusal; the next try is new.
  const configNode = document.getElementById("photos-config");
  if (!configNode) { return; }
  const config = JSON.parse(configNode.textContent);
  // Constant API path; the id fills exactly one percent-encoded segment (the issue 27 rule).
  const DEFICIENCY_PATH = "/api/v1/deficiencies/";
  function segment(id) {
    const encoded = typeof id === "string" ? encodeURIComponent(id) : "";
    if (encoded === "" || encoded === "." || encoded === "..") { throw new Error("INVALID_LINK"); }
    return encoded;
  }
  // An asset's problem has its photos under its own page (issue #836).
  const base = config.photos_url || DEFICIENCY_PATH + segment(config.deficiency_id) + "/photos";
  const $ = (id) => document.getElementById(id);
  const status = $("photos-status");
  const error = $("photos-error");
  const withheld = $("photos-withheld");
  const unavailable = $("photos-unavailable");
  const addArea = $("photos-add");
  const limitsText = $("photos-limits");
  const form = $("photos-form");
  const fileInput = $("photos-file");
  const uploads = $("photos-uploads");
  const list = $("photos-list");
  const removed = $("photos-removed");
  const removedCount = $("photos-removed-count");
  const removedList = $("photos-removed-list");
  const removedMore = $("photos-removed-more");
  const removedMoreStatus = $("photos-removed-more-status");
  const csrfInput = form ? form.querySelector("[name=csrfmiddlewaretoken]") : null;
  const csrf = csrfInput ? csrfInput.value : "";
  let limits = null;
  // True while a batch is uploading: a second Add (a double press, Enter twice) is ignored, so it
  // cannot start another batch with new operation ids for the same chosen files.
  let adding = false;
  let batches = 0;
  // Removed records come 50 a page, newest first (removed_next_cursor). Older pages load on request.
  let removedCursor = null;
  let removedShown = 0;

  const MESSAGES = {
    PHOTO_TOO_LARGE: "This file is larger than the limit.",
    PHOTO_TYPE_NOT_ACCEPTED: "This isn't a JPEG, PNG or HEIC photo, or it's animated.",
    PHOTO_TOO_MANY_PIXELS: "This photo has too many pixels. Take it at a lower resolution.",
    PHOTO_REFUSED_BY_SCAN: "This photo couldn't be accepted.",
    PHOTO_UNREADABLE: "This photo couldn't be read. Try taking it again.",
    PHOTO_LIMIT_REACHED: "This problem already has the most photos allowed. Remove one to add another.",
    DEFICIENCY_CLOSED: "This problem was closed, so photos can't be added.",
    PHOTO_ALREADY_REMOVED: "This photo was already removed.",
    PHOTO_NOT_REMOVED: "Remove the photo before purging its image.",
    PHOTO_ALREADY_PURGED: "This photo's image was already purged.",
    REASON_REQUIRED: "A reason is required.",
    FORBIDDEN: "You are not permitted to do this.",
    NOT_FOUND: "This photo or problem is no longer available. Reload the page.",
    AUTHENTICATION_REQUIRED: "Your sign-in has ended. Reload the page to sign in again.",
    CSRF_REJECTED: "Reload the page to renew its security token.",
    OPERATION_REUSED: "This request changed. Reload the page and try again.",
    READ_ONLY: "Changes are not available right now.",
  };
  // Refusals are worded for people; the code stays out of the spoken text (#527 note 2).
  function message(code) { return MESSAGES[code] || "This wasn't accepted. Reload the page and try again."; }
  function newOperationId() {
    if (!window.crypto || !window.crypto.randomUUID) { throw new Error("A secure browser is required to add photos."); }
    return window.crypto.randomUUID();
  }
  function clear(node) { while (node.firstChild) { node.removeChild(node.firstChild); } }
  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) { node.textContent = text; }
    if (className) { node.className = className; }
    return node;
  }
  function person(value) {
    if (!value) { return "someone"; }
    return typeof value === "string" ? value : (value.display_name || "someone");
  }
  function megabytes(bytes) { return Math.floor(bytes / 1000000) + " MB"; }
  function showError(text) { error.textContent = text; error.hidden = false; }
  function hideError() { error.textContent = ""; error.hidden = true; }
  function focusOn(node) { if (node && typeof node.focus === "function") { node.setAttribute("tabindex", "-1"); node.focus(); } }

  function describe(photo, number) {
    return "Photo " + number + ", added by " + person(photo.added_by) + ", " + (photo.added_at_display || photo.added_at);
  }

  function activeItem(photo, number, imagesWithheld) {
    const item = el("li", null, "photo");
    item.dataset.photo = photo.id;
    const name = describe(photo, number);
    if (photo.image_url && !imagesWithheld) {
      const link = el("a", null, "photo-link");
      link.href = photo.image_url;
      const image = el("img", null, "photo-image");
      image.src = photo.image_url;
      image.alt = name;
      image.loading = "lazy";
      image.decoding = "async";
      image.addEventListener("error", () => {
        const note = el("p", "This photo can't be loaded right now. Reload the page to try again.");
        if (image.parentNode) { image.parentNode.replaceChild(note, image); }
      });
      link.appendChild(image);
      item.appendChild(link);
      const caption = el("p", name, "photo-caption");
      item.appendChild(caption);
      const actions = el("p", null, "photo-actions");
      const download = el("a", "Download photo " + number);
      download.href = photo.image_url + (photo.image_url.indexOf("?") === -1 ? "?" : "&") + "download=1";
      actions.appendChild(download);
      item.appendChild(actions);
    } else {
      item.appendChild(el("p", name, "photo-caption"));
    }
    if (photo.can_remove) {
      item.appendChild(reasonAction({
        photo, number, opener: "Remove photo " + number, submitLabel: "Remove photo",
        legend: "Why remove photo " + number + "?", path: "/removals", done: "Photo " + number + " removed.",
      }));
    }
    return item;
  }

  function removedItem(photo, number) {
    const item = el("li", null, "photo photo-removed");
    item.dataset.photo = photo.id;
    item.appendChild(el("p", "Photo added by " + person(photo.added_by) + ", " + (photo.added_at_display || photo.added_at)));
    if (photo.removal) {
      item.appendChild(el("p", "Removed by " + person(photo.removal.by) + ", " + (photo.removal.at_display || photo.removal.at) +
        (photo.removal.reason ? ": " + photo.removal.reason : "")));
    }
    if (photo.purge) {
      const recorded = photo.purge.state !== "PENDING";
      item.appendChild(el("p", (recorded ? "Image purged by " : "Image purge pending, requested by ") + person(photo.purge.by) +
        ", " + (photo.purge.at_display || photo.purge.at) + (photo.purge.reason ? ": " + photo.purge.reason : "")));
    } else if (photo.can_purge) {
      item.appendChild(reasonAction({
        photo, number, opener: "Purge image of removed photo " + number, submitLabel: "Purge image",
        legend: "Why purge this image? It can't be undone.", path: "/purges", done: "Image purge requested. It shows as pending until it is recorded.",
      }));
    }
    return item;
  }

  // A remove or purge: a button opens a small form with a required reason. The same operation id
  // is kept until the server answers definitely, so a retry after no reply cannot act twice.
  function reasonAction(spec) {
    const wrapper = el("div", null, "photo-reason-action");
    const opener = el("button", spec.opener, "button");
    opener.type = "button";
    const editor = el("form", null, "photo-reason-form");
    editor.hidden = true;
    editor.noValidate = true;
    const id = "photo-reason-" + spec.path.slice(1) + "-" + spec.number;
    const label = el("label", spec.legend);
    label.htmlFor = id;
    const reason = el("textarea");
    reason.id = id;
    reason.name = "reason";
    reason.required = true;
    reason.maxLength = 300;
    const result = el("p", null, "photo-reason-result");
    result.setAttribute("role", "status");
    const submit = el("button", spec.submitLabel, "button");
    submit.type = "submit";
    const cancel = el("button", "Cancel", "button");
    cancel.type = "button";
    editor.appendChild(label);
    editor.appendChild(reason);
    editor.appendChild(submit);
    editor.appendChild(cancel);
    editor.appendChild(result);
    wrapper.appendChild(opener);
    wrapper.appendChild(editor);
    let operationId = null;
    let pending = null;
    opener.addEventListener("click", () => { editor.hidden = false; opener.hidden = true; reason.focus(); });
    cancel.addEventListener("click", () => {
      if (pending) { return; }
      editor.hidden = true; opener.hidden = false; opener.focus();
    });
    editor.addEventListener("submit", async (event) => {
      event.preventDefault();
      const body = pending || {operation_id: operationId || (operationId = newOperationId()), reason: reason.value.trim()};
      if (!body.reason) { result.textContent = message("REASON_REQUIRED"); reason.setAttribute("aria-invalid", "true"); reason.focus(); return; }
      reason.removeAttribute("aria-invalid");
      result.textContent = "Saving…";
      let response = null;
      try {
        response = await fetch(base + "/" + segment(spec.photo.id) + spec.path, {
          method: "POST", credentials: "same-origin", cache: "no-store",
          headers: {"Content-Type": "application/json", "X-CSRFToken": csrf},
          body: JSON.stringify(body),
        });
      } catch (failure) { response = null; }
      const reply = response ? await response.json().catch(() => ({})) : {};
      if (!response || response.status >= 500) {
        pending = body;
        reason.disabled = true;
        submit.textContent = "Retry";
        result.textContent = "Not confirmed: we didn't get an answer. Retry sends the same request, so it can't happen twice.";
        submit.focus();
        return;
      }
      if (!response.ok) {
        pending = null; operationId = null; reason.disabled = false; submit.textContent = spec.submitLabel;
        result.textContent = message(reply.code);
        reason.focus();
        return;
      }
      await load(spec.done);
      focusOn(status);
    });
    return wrapper;
  }

  function render(body) {
    limits = body.limits || null;
    const imagesWithheld = Boolean(body.images_withheld);
    withheld.hidden = !imagesWithheld;
    clear(list);
    (body.photos || []).forEach((photo, index) => list.appendChild(activeItem(photo, index + 1, imagesWithheld)));
    clear(removedList);
    const gone = body.removed || [];
    gone.forEach((photo, index) => removedList.appendChild(removedItem(photo, index + 1)));
    removedShown = gone.length;
    const removedTotal = typeof body.removed_total === "number" ? body.removed_total : gone.length;
    removedCount.textContent = String(removedTotal);
    removed.hidden = removedTotal === 0;
    setRemovedCursor(body);
    if (removedMoreStatus) { removedMoreStatus.textContent = ""; }
    const canAdd = Boolean(limits && limits.can_add) && !imagesWithheld;
    addArea.hidden = !canAdd;
    if (limits) {
      limitsText.textContent = (limits.accepted || ["JPEG", "PNG", "HEIC"]).join(", ").replace(/, ([^,]*)$/, " or $1") +
        " photos, up to " + megabytes(limits.max_bytes) + " each. A problem can have " + limits.max_photos +
        " photos; " + limits.remaining + " more can be added.";
    }
    if (canAdd) {
      unavailable.hidden = true;
    } else if (imagesWithheld) {
      unavailable.hidden = true;
    } else {
      unavailable.textContent = config.closed ? "This problem is closed, so photos can't be added."
        : (limits && limits.remaining === 0 ? "This problem has the most photos allowed. Remove one to add another."
          : "You can't add photos to this problem.");
      unavailable.hidden = false;
    }
  }

  function setRemovedCursor(body) {
    removedCursor = body.removed_has_more && body.removed_next_cursor != null ? body.removed_next_cursor : null;
    if (removedMore) { removedMore.hidden = removedCursor === null; }
  }

  async function loadOlderRemoved() {
    if (removedCursor === null) { return; }
    removedMore.disabled = true;
    try {
      const url = base + "?removed_before=" + encodeURIComponent(String(removedCursor));
      const response = await fetch(url, {credentials: "same-origin", cache: "no-store"});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) { throw new Error(body.code || "UNAVAILABLE"); }
      const older = body.removed || [];
      const first = removedShown + 1;
      older.forEach((photo, index) => removedList.appendChild(removedItem(photo, removedShown + index + 1)));
      removedShown += older.length;
      setRemovedCursor(body);
      removedMoreStatus.textContent = older.length === 0 ? "No older removed photos."
        : "Showing removed photos " + first + " to " + removedShown + ".";
      // The button hides after the last page; keep focus in the panel rather than lose it.
      if (removedMore.hidden) { removedMoreStatus.focus(); }
    } catch (failure) {
      removedMoreStatus.textContent = "Older removed photos couldn't be loaded. Try again.";
    } finally {
      removedMore.disabled = false;
    }
  }
  if (removedMore) { removedMore.addEventListener("click", loadOlderRemoved); }

  function countText(body) {
    const count = (body.photos || []).length;
    if (count === 0) { return "No photos."; }
    return count === 1 ? "1 photo." : count + " photos.";
  }

  async function load(prefix) {
    try {
      const response = await fetch(base, {credentials: "same-origin", cache: "no-store"});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) { throw new Error(body.code || "UNAVAILABLE"); }
      render(body);
      status.textContent = (prefix ? prefix + " " : "") + countText(body);
      return body;
    } catch (failure) {
      status.textContent = (prefix ? prefix + " " : "") + "Photos couldn't be loaded. Reload the page to try again.";
      return null;
    }
  }

  // One upload: XMLHttpRequest, because fetch reports no upload progress.
  function send(file, operationId, row) {
    return new Promise((resolve) => {
      const request = new XMLHttpRequest();
      request.open("POST", base);
      request.setRequestHeader("X-CSRFToken", csrf);
      request.withCredentials = true;
      let lastTenth = -1;
      request.upload.addEventListener("progress", (event) => {
        if (!event.lengthComputable) { return; }
        const percent = Math.floor((event.loaded / event.total) * 100);
        row.progress.value = percent;
        const tenth = Math.floor(percent / 10);
        if (tenth !== lastTenth) { lastTenth = tenth; row.text.textContent = row.name + ": uploading, " + percent + "%"; }
      });
      request.upload.addEventListener("load", () => { row.text.textContent = row.name + ": checking the photo…"; });
      request.addEventListener("load", () => {
        let reply = {};
        try { reply = JSON.parse(request.responseText || "{}"); } catch (failure) { reply = {}; }
        resolve({status: request.status, reply});
      });
      request.addEventListener("error", () => resolve({status: 0, reply: {}}));
      request.addEventListener("abort", () => resolve({status: 0, reply: {}}));
      request.addEventListener("timeout", () => resolve({status: 0, reply: {}}));
      const data = new FormData();
      data.append("operation_id", operationId);
      data.append("photo", file);
      request.send(data);
    });
  }

  function uploadRow(file, number, total, batch) {
    const item = el("li", null, "photo-upload");
    const name = "Photo " + number + " of " + total + (batch ? ", batch " + batch : "");
    const text = el("p", name + ": waiting");
    text.setAttribute("role", "status");
    const progress = el("progress");
    progress.max = 100;
    progress.value = 0;
    progress.setAttribute("aria-label", name + " upload progress");
    item.appendChild(text);
    item.appendChild(progress);
    uploads.appendChild(item);
    return {item, text, progress, name, file, operationId: null};
  }

  // Returns true when the server confirmed (201), false on a definite refusal, null when not
  // confirmed (the row then keeps its operation id and offers Retry).
  async function attempt(row) {
    row.operationId = row.operationId || newOperationId();
    row.text.textContent = row.name + ": uploading";
    const result = await send(row.file, row.operationId, row);
    if (result.status === 201) {
      delete row.item.dataset.unresolved;
      row.text.textContent = row.name + ": added.";
      row.progress.hidden = true;
      return true;
    }
    if (result.status === 0 || result.status >= 500) {
      const scan = result.reply.code === "SCAN_UNAVAILABLE";
      row.text.textContent = row.name + (scan
        ? ": not added. Photos can't be checked right now. Try again in a few minutes."
        : ": not confirmed. We didn't get an answer, so it may or may not have been added. Retry sends the same photo again, so it can't be added twice.");
      row.progress.hidden = true;
      // An unconfirmed row survives later batches: its Retry holds the only copy of the operation
      // id that makes a replay safe (Codex, #533 review 6323797997).
      row.item.dataset.unresolved = "1";
      const retry = el("button", "Retry " + row.name.toLowerCase(), "button");
      retry.type = "button";
      retry.addEventListener("click", async () => {
        row.item.removeChild(retry);
        row.progress.hidden = false;
        const confirmed = await attempt(row);
        if (confirmed) { await load(row.name + " added."); focusOn(status); }
        else if (confirmed === false) { focusOn(row.text); }
      });
      row.item.appendChild(retry);
      return null;
    }
    delete row.item.dataset.unresolved;
    row.text.textContent = row.name + ": not added. " + message(result.reply.code);
    row.progress.hidden = true;
    row.operationId = null;
    return false;
  }

  async function addChosen(event) {
    event.preventDefault();
    if (adding) { return; }
    hideError();
    const files = Array.prototype.slice.call(fileInput.files || []);
    if (files.length === 0) {
      showError("Choose at least one photo first.");
      fileInput.setAttribute("aria-invalid", "true");
      fileInput.focus();
      return;
    }
    fileInput.removeAttribute("aria-invalid");
    adding = true;
    const submitButton = $("photos-submit");
    if (submitButton) { submitButton.disabled = true; }
    try {
      await addBatch(files);
    } finally {
      adding = false;
      if (submitButton) { submitButton.disabled = false; }
    }
  }

  async function addBatch(files) {
    // Rows with a known outcome are cleared; a row still waiting on Retry is kept (see attempt).
    Array.prototype.slice.call(uploads.children).forEach((child) => {
      if (child.dataset.unresolved !== "1") { uploads.removeChild(child); }
    });
    // While earlier rows wait on Retry, new rows carry their batch number, so two rows (and their
    // Retry buttons) never share a name (Codex, #533 comment 7685439392). Only rows of the latest
    // batch started with nothing kept go without one, so the names stay unique.
    batches += 1;
    const batch = uploads.children.length ? batches : 0;
    let added = 0, refused = 0, unconfirmed = 0;
    for (let index = 0; index < files.length; index += 1) {
      const row = uploadRow(files[index], index + 1, files.length, batch);
      if (limits && files[index].size > limits.max_bytes) {
        row.text.textContent = row.name + ": not added. " + message("PHOTO_TOO_LARGE") + " The limit is " + megabytes(limits.max_bytes) + ".";
        row.progress.hidden = true;
        refused += 1;
        continue;
      }
      const outcome = await attempt(row);
      if (outcome === true) { added += 1; } else if (outcome === false) { refused += 1; } else { unconfirmed += 1; }
    }
    // The choice is cleared once every file has an outcome, so pressing Add again cannot send the
    // same photos twice (the #527 finding C on the configuration page).
    fileInput.value = "";
    const parts = [];
    if (added) { parts.push(added === 1 ? "1 photo added." : added + " photos added."); }
    if (refused) { parts.push(refused === 1 ? "1 photo not added." : refused + " photos not added."); }
    if (unconfirmed) { parts.push(unconfirmed === 1 ? "1 photo not confirmed; use its Retry button." : unconfirmed + " photos not confirmed; use their Retry buttons."); }
    await load(parts.join(" "));
    // Focus lands on the result, never on <body> (issue #235 A2; #527 finding B).
    focusOn(status);
  }

  if (form) { form.addEventListener("submit", addChosen); }
  load();
})();
