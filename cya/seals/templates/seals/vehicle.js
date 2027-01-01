(function () {
  "use strict";
  var config = JSON.parse(document.getElementById("seal-config").textContent);
  var list = document.getElementById("seal-subjects"), message = document.getElementById("seal-message");
  var subjectsCache = [], loadSequence = 0;
  // Paper entry (SPEC 8.5.0 LATE-7; issue #9 B6c): the seal actions are in seals/actions.js.
  var paper = config.paper_entry || null, paperOffered = !!(paper && paper.has_records);
  var paperOpen = !!(paper && paper.state === "OPEN");
  var seals = window.CyaSeals.create({
    config: config, csrf: document.querySelector("#seal-csrf [name=csrfmiddlewaretoken]").value,
    work: document.getElementById("seal-work"), formArea: document.getElementById("seal-form"), message: message,
    heading: document.getElementById("seal-work-heading"), errorBox: document.getElementById("seal-error"),
    cancel: document.getElementById("seal-cancel"), subjects: function () { return subjectsCache; },
    acknowledged: paperRecorded,
    done: function () { show(paper ? "Saved from the sheet." : "Recorded."); load(); }
  });
  var element = seals.element, button = seals.button, show = seals.show, withSignIn = seals.withSignIn;

  // After the first acknowledged record of the batch, offer once to print a fresh outage sheet
  // and kit reference (LATE-4, LATE-8). The offer is not a dialog and takes no focus.
  function paperRecorded() {
    if (!paper || paperOffered) { return; }
    paperOffered = true;
    var offer = document.getElementById("paper-print-offer"), status = document.getElementById("paper-print-status");
    if (offer) { offer.hidden = false; }
    if (status) { status.textContent = "First record saved. You can print a fresh outage sheet and kit reference for the rig."; }
  }
  // What the sheet can say about a seal. The list shows each seal as it stands now; the server
  // judges each record at the sheet's time and refuses one it cannot place (LATE-7). An audit
  // request is never copied from paper.
  function paperActions(box, subject) {
    if (!paperOpen) { return; }
    box.appendChild(button("Seal intact on the sheet", function () { seals.verify(subject); }));
    if (subject.state !== "OPEN") {
      box.appendChild(button("Seal broken on the sheet", function () { seals.breakSeal(subject); }));
      box.appendChild(element("p", "If the sheet shows this seal broken and resealed, save the break first, then the reseal."));
    } else {
      box.appendChild(button("Resealed on the sheet", function () { seals.inspect(subject); }));
    }
  }
  function load() {
    var sequence = ++loadSequence;
    fetch(config.subjects_url, {credentials: "same-origin", cache: "no-store"}).then(function (response) {
      if (!response.ok) { throw new Error("unavailable"); } return response.json();
    }).then(function (data) {
      if (sequence !== loadSequence) { return; }
      subjectsCache = data.subjects;
      list.replaceChildren();
      if (!data.subjects.length) { list.appendChild(element("p", "No kits or cabinets on this vehicle are sealed. An administrator chooses which ones are sealed.")); }
      data.subjects.forEach(function (subject) {
        var box = element("article"), h = element("h3", subject.label), info = element("p");
        info.textContent = (subject.kind === "kit" ? "Kit" : "Cabinet") + " · " + seals.stateText(subject);
        box.appendChild(h); box.appendChild(info);
        if (paper) { list.appendChild(box); paperActions(box, subject); return; }
        seals.actions(subject).forEach(function (action) { box.appendChild(button(action.label, action.run)); });
        seals.notes(subject).forEach(function (note) { box.appendChild(element("p", note)); });
        if (config.can_request_audit && subject.state === "OPEN" && !subject.audit_pending) {
          box.appendChild(element("p", "This open seal needs a full inspection before resealing."));
        }
        list.appendChild(box);
      });
    }).catch(function () {
      if (sequence !== loadSequence) { return; }
      // Never leave the loading placeholders in place of an answer (issue #194).
      if (list.querySelector(".skeleton")) { list.replaceChildren(); }
      show("Seal status is unavailable. Refresh and try again.");
    });
  }
  if (paper) {
    var performers = document.getElementById("paper-performers"), dismiss = document.getElementById("paper-print-dismiss");
    if (performers) { performers.textContent = (paper.performers || []).join(", "); }
    if (dismiss) {
      dismiss.addEventListener("click", function () {
        document.getElementById("paper-print-offer").hidden = true;
        // The dismissed button is gone: focus returns to the banner, not the top of the page.
        var bannerHeading = document.getElementById("paper-banner-heading");
        if (bannerHeading) { bannerHeading.focus({preventScroll: true}); }
      });
    }
  }
  var socketBackoff = 1000, socketStopped = false, refreshTimer;
  function scheduleRefresh() {
    clearTimeout(refreshTimer); refreshTimer = setTimeout(load, 250);
  }
  function connect() {
    if (socketStopped) { return; }
    var scheme = location.protocol === "https:" ? "wss://" : "ws://";
    var socket = new WebSocket(scheme + location.host + config.socket_url);
    socket.onopen = function () {
      socketBackoff = 1000;
      if (message.textContent === "Live updates are unavailable; reconnecting.") { show(""); }
      scheduleRefresh();
    };
    socket.onmessage = scheduleRefresh;
    socket.onclose = function (event) {
      if (event.code === 4401 || event.code === 4403) {
        socketStopped = true;
        // The message line is role="status", updated in place, so this is announced as it stands.
        withSignIn(message, "Live updates stopped: your sign-in or access changed."); return;
      }
      if (!seals.isPending()) { show("Live updates are unavailable; reconnecting."); }
      setTimeout(connect, socketBackoff); socketBackoff = Math.min(socketBackoff * 2, 30000);
    };
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { scheduleRefresh(); } });
  load();
  connect();
}());