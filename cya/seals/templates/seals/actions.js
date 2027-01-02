(function (root) {
  "use strict";
  // The seal actions of the seal page and of the inspection screen (SPEC 10.1, 10.2; issue #882):
  // verify, break, request an audit, and the full inspection and reseal. One behavior, two pages.
  // The page supplies its elements, its seal list and what to do once an action is recorded; the
  // server decides every action again. Nothing certified earlier is ever prefilled (SEAL-6).
  function create(o) {
    var observation = root.CyaObservation, config = o.config, csrf = o.csrf, work = o.work, formArea = o.formArea;
    var message = o.message, heading = o.heading, errorBox = o.errorBox || null, invalidInputs = [];
    var pending = null, current = null, opened = 0;
    // Paper entry (SPEC 8.5.0 LATE-7; issue #9 B6c): each verification, break or reseal copied
    // from the outage sheet names the batch and is judged at its performance time. There is no
    // audit request, no live inspection start and no nested kit verification in this mode.
    var paper = config.paper_entry || null;
    // A cabinet or kit that never had a seal event is sealed for the first time, not resealed.
    function inspectLabel(subject) { return o.firstSeal && !subject.tip_id ? "Inspect and seal" : "Inspect and reseal"; }
    var MESSAGES = {
      SEAL_CHANGED: "The seal changed. Refresh and try again.",
      FORBIDDEN: "You are not permitted to perform this action.",
      AUDIT_REQUIRES_SEAL: "The open seal already needs a full inspection before resealing.",
      AUTHENTICATION_REQUIRED: "Not saved. Your sign-in has ended."  // followed by Sign in again
    };
    var PAPER_MESSAGES = {
      SEAL_NOT_INTACT_AT_PERFORMANCE: "There was no intact seal on this at the sheet's time, so it cannot be copied as intact. Check the sheet and the order of its seal records.",
      SEAL_LATER_EVIDENCE: "The app already has a later seal record for this, so this record from the sheet cannot be placed before it. Keep it on paper.",
      PAPER_ITEM_UNIDENTIFIABLE: "An item in this reseal section cannot be matched to the checklist or kit versions printed on the sheet, so the reseal is not saved. The seal stays open until a live full inspection and reseal.",
      KIT_MOVED_SINCE_PAPER: "This kit was not on this vehicle at the sheet's time, or has moved since, so it cannot be copied from the sheet.",
      PAPER_BATCH_INVALIDATED: "This paper entry was invalidated. Start a new paper entry from the vehicle page.",
      PAPER_BATCH_MISMATCH: "This paper entry is for another vehicle. Reload the page.",
      PAPER_VERSION_MISMATCH: "This count is not on the checklist version printed on the sheet. Reload the page.",
      PRINTED_KIT_VERSION_MISSING: "No kit version was named for this kit, so its contents cannot be copied. Start a new paper entry naming the kit reference used.",
      ITEM_NOT_IN_CHECKLIST: "This count is not on the checklist version printed on the sheet.",
      CHECKLIST_UNAVAILABLE: "The printed checklist cannot be read right now. Try again later.",
      NOT_FOUND: "This paper entry or seal is no longer available. Reload the page.",
      OPERATION_REUSED: "This request changed after it was sent. Enter it again.",
      INVALID_SEAL_REQUEST: "The record was not saved. Check the seal and what you copied from the sheet, then try again."
    };

    function element(tag, text) {
      var node = document.createElement(tag);
      if (text !== undefined) { node.textContent = text; }
      return node;
    }
    function show(text) { message.textContent = text; }
    // "Sign in again" as an action (issue #317): sign-in returns to this page (?next=, issue #52).
    // The person follows it when ready; the page never requests /auth/login/ by itself.
    function signInLink() {
      var link = element("a", "Sign in again");
      link.className = "sign-in-again";
      link.href = "/auth/login/?next=" + encodeURIComponent(location.pathname + (location.search || ""));
      return link;
    }
    function withSignIn(node, text) { node.textContent = text + " "; node.appendChild(signInLink()); }
    // A refusal or a missing entry: announced in the alert summary, with the inputs to fix marked.
    function clearErrors() {
      invalidInputs.forEach(function (input) { input.removeAttribute("aria-invalid"); });
      invalidInputs = [];
      if (errorBox) { errorBox.textContent = ""; errorBox.hidden = true; }
    }
    function fail(text, inputs, signIn) {
      clearErrors();
      (inputs || []).forEach(function (input) { input.setAttribute("aria-invalid", "true"); invalidInputs.push(input); });
      if (!errorBox) { if (signIn) { withSignIn(message, text); } else { show(text); } return; }
      show("");
      if (signIn) { withSignIn(errorBox, text); } else { errorBox.textContent = text; }
      errorBox.hidden = false;
    }
    function refusal(code, action) {
      if (code === "INVALID_SEAL_REQUEST" && action === "reseal") {
        return paper ?
          "The reseal was not recorded. Check every count, measurement, expiration and attestation against the paper section. An item already expired at the time written on the sheet cannot be included in the new seal." :
          "The inspection and seal were not recorded. Check every fresh count, measurement, expiration, problem report and attestation. An item already expired at inspection time must be replaced before resealing.";
      }
      if (paper && PAPER_MESSAGES[code]) { return PAPER_MESSAGES[code]; }
      if (MESSAGES[code]) { return MESSAGES[code]; }
      return paper ? "The record was not saved (" + code + "). Check the seal and what you copied from the sheet, then try again." :
        "The action was not recorded. Check the seal and the information entered, then try again.";
    }
    function uuid4() {
      var b = new Uint8Array(16); crypto.getRandomValues(b);
      b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
      var h = Array.prototype.map.call(b, function (x) { return ("0" + x.toString(16)).slice(-2); }).join("");
      return [h.slice(0, 8), h.slice(8, 12), h.slice(12, 16), h.slice(16, 20), h.slice(20)].join("-");
    }
    function button(text, action) {
      var b = element("button", text); b.type = "button"; b.className = "button";
      b.addEventListener("click", action); return b;
    }
    function field(parent, text, type, required) {
      var label = element("label", text + " "), input = element("input");
      input.type = type; input.required = !!required; label.appendChild(input); parent.appendChild(label);
      return input;
    }
    function select(parent, labelText, choices) {
      var label = element("label", labelText + " "), input = element("select");
      choices.forEach(function (choice) {
        var option = element("option", choice.label); option.value = choice.value; input.appendChild(option);
      });
      label.appendChild(input); parent.appendChild(label); return input;
    }
    function subjectFields(subject) {
      var body = {vehicle_id: config.vehicle_id, expected_tip_id: subject.tip_id};
      body[subject.kind === "kit" ? "kit_id" : "slot_id"] = subject.id;
      if (paper) { body.paper_entry_batch_id = paper.batch_id; }
      return body;
    }
    // A paper check (a reseal's kit count or presence) names the batch and the printed version;
    // it never names a live inspection start (LATE-7).
    function checkFields(fields, checklistVersionId, startId) {
      var payload = Object.assign({vehicle_id: config.vehicle_id}, fields);
      if (paper) {
        payload.checklist_version_id = paper.checklist_version_id; payload.paper_entry_batch_id = paper.batch_id;
        return payload;
      }
      payload.checklist_version_id = checklistVersionId;
      if (!checklistVersionId && startId) { payload.inspection_start_operation_id = startId; }
      return payload;
    }
    // REC-4: the exact request and operation id are kept until the server gives a definite answer.
    function send(action, body, onSuccess, onConflict) {
      if (pending) { fail("A previous request is unconfirmed. Retry it before making another change."); return; }
      clearErrors();
      body.operation_id = uuid4(); pending = {action: action, subject: current, body: body, onSuccess: onSuccess, onConflict: onConflict}; transmit();
    }
    function transmit() {
      if (!pending) { return; }
      var request = pending;
      fetch(request.action === "check" ? config.checks_url : config.command_url.replace("ACTION", request.action), {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {"Content-Type": "application/json", "X-CSRFToken": csrf},
        body: JSON.stringify(request.body)
      }).then(function (response) {
        return response.json().then(function (body) { return {status: response.status, body: body}; });
      }).then(function (answer) {
        if (answer.body.status === "COMMITTED") {
          pending = null; clearErrors(); removeRetry(); if (o.acknowledged) { o.acknowledged(); }
          if (request.onSuccess) { request.onSuccess(answer.body.result); return; }
          work.hidden = true; o.done(request.action, request.subject); return;
        }
        if (answer.body.status === "CONFLICT" && answer.status === 409) {
          pending = null; removeRetry();
          if (request.onConflict) { request.onConflict(answer.body); }
          else { fail("Someone else recorded a newer check. Refresh before continuing."); }
          return;
        }
        if (answer.body.status === "REJECTED" && answer.status < 500) {
          pending = null; removeRetry();
          var refused = refusal(answer.body.code, request.action);
          fail(refused, [], answer.body.code === "AUTHENTICATION_REQUIRED");
          // The error summary is only unhidden, not focused, so it is not reliably announced
          // (issue #317): a refusal from the server is said once through the shell's alert region.
          // Without the summary the refusal is in the role="status" message line, announced as is.
          if (errorBox && window.cyaShell && window.cyaShell.alert) { window.cyaShell.alert(refused); }
          return;
        }
        throw new Error("unconfirmed");
      }).catch(function () {
        show("Unconfirmed: the server did not confirm the action. Retry the same request before continuing.");
        if (!retryButton) { retryButton = button("Retry unconfirmed action", transmit); }
        if (retryButton.parentNode !== formArea) { formArea.appendChild(retryButton); }
        work.hidden = false;
      });
    }
    var retryButton = null;
    function removeRetry() {
      if (retryButton && retryButton.parentNode) { retryButton.parentNode.removeChild(retryButton); }
      retryButton = null;
    }
    function open(subject, title) {
      if (pending) { fail("Retry the unconfirmed action first."); return false; }
      formArea.replaceChildren(); retryButton = null; current = subject; opened += 1; heading.textContent = title + ": " + subject.label; work.hidden = false;
      heading.focus(); show(""); clearErrors(); return true;
    }
    function verify(subject) {
      if (!open(subject, paper ? "Seal intact on the sheet" : "Verify seal")) { return; }
      var form = element("form");
      var marking = field(form, paper ? "Crew ID written on the seal, as on the sheet" : "Crew ID written on seal", "text", true);
      var intact = field(form, paper ? "The sheet records this seal as intact" : "I checked that the seal is intact", "checkbox", true);
      var submit = element("button", paper ? "Save seal intact from the sheet" : "Record seal verification");
      submit.type = "submit"; submit.className = "button primary";
      form.appendChild(submit); formArea.appendChild(form);
      form.addEventListener("submit", function (event) {
        event.preventDefault(); if (!form.reportValidity()) { return; }
        if (!marking.value.trim()) { fail("Enter the crew ID written on the seal.", [marking]); return; }
        send("verify", Object.assign(subjectFields(subject), {marking: marking.value, attested: intact.checked}));
      });
    }
    function breakSeal(subject) {
      if (!open(subject, paper ? "Seal broken on the sheet" : "Break seal")) { return; }
      var form = element("form");
      var reason = field(form, paper ? "Reason for breaking, as written on the sheet" : "Reason for breaking", "text", true);
      reason.maxLength = 4000;
      var submit = element("button", paper ? "Save seal broken from the sheet" : "Record break");
      submit.type = "submit"; submit.className = "button primary";
      form.appendChild(submit); formArea.appendChild(form);
      form.addEventListener("submit", function (event) {
        event.preventDefault(); if (!form.reportValidity()) { return; }
        if (!reason.value.trim()) { fail("Enter the reason for breaking the seal.", [reason]); return; }
        send("break", Object.assign(subjectFields(subject), {reason: reason.value}));
      });
    }
    function audit(subject) {
      if (!open(subject, "Request full audit")) { return; }
      formArea.appendChild(element("p", "The seal cannot substitute for checks until the audit is completed."));
      formArea.appendChild(button("Request audit", function () { send("audit", subjectFields(subject)); }));
    }
    function deficiencyFields(parent) {
      var details = element("details"), summary = element("summary", "Problem report (required for failed evidence)");
      details.appendChild(summary); parent.appendChild(details);
      var categories = [{value: "", label: "Choose a category"}].concat(config.report_options.categories.map(function (c) {
        return {value: c.id, label: c.label};
      }));
      var severities = [{value: "", label: "Choose a severity"}].concat(config.report_options.severities.map(function (s) {
        return {value: s.code, label: s.label + ": " + s.description};
      }));
      return {details: details, category: select(details, "Category", categories), severity: select(details, "Severity", severities),
        summary: field(details, "Summary", "text", false), description: field(details, "Description", "text", false)};
    }
    function countOutcomeText(value, target, saved, noun) {
      if (value === "") { return "Enter a fresh " + noun + ". The expected result is based on whether it matches target " + target + "."; }
      var count = Number(value);
      if (!Number.isSafeInteger(count) || count < 0) { return "Enter a nonnegative whole-number " + noun + "."; }
      if (count === target) {
        return (saved ? "Expected result from this " + noun + ": Passed. " : "Count matches target " + target + ". Count-based result: Passed. ") +
          (saved ? "This evidence is not recorded until you use the count-recording action below." : "This item evidence is not recorded until you record the inspection and seal.");
      }
      return noun.charAt(0).toUpperCase() + noun.slice(1) + " " + count + " does not match target " + target +
        ". Expected result: Failed. A problem report is required before this evidence can be recorded.";
    }
    function scopeUrl(subject) {
      var url = config.scope_url.replace("KIND", encodeURIComponent(subject.kind)).replace("SUBJECT", encodeURIComponent(subject.id));
      // A paper reseal's scope is read as it stood at the sheet's time (LATE-7).
      return paper ? url + "?paper_entry_batch_id=" + encodeURIComponent(paper.batch_id) : url;
    }
    function missing(d) {
      return [d.category, d.severity, d.summary, d.description].filter(function (input) { return !input.value.trim(); });
    }
    function inspect(subject) {
      if (!open(subject, paper ? "Resealed on the sheet" : inspectLabel(subject))) { return; }
      // Cancelled or replaced while its contents were loading: a late answer must not fill another form.
      var mine = opened;
      function left() { return mine !== opened || work.hidden; }
      function scope(startId) {
        if (left()) { return; }
        fetch(scopeUrl(subject), {credentials: "same-origin", cache: "no-store"}).then(function (response) {
          if (paper && response.status === 404) { throw new Error("absent"); }
          if (!response.ok) { throw new Error("scope unavailable"); } return response.json();
        }).then(function (data) { if (!left()) { inspectionForm(subject, data, startId); } }).catch(function (error) {
          if (left()) { return; }
          fail(error.message === "absent" ?
            "This was not sealable at the sheet's time, or this paper entry is no longer available, so a reseal cannot be copied." :
            paper ? "The contents at the sheet's time are unavailable. Refresh and try again." :
            "The current contents are unavailable. Refresh and try again.");
        });
      }
      // Paper entry has no live inspection start: the reseal is taken as performed at the sheet's time.
      if (paper) { scope(null); return; }
      send("start", subjectFields(subject), function (started) { scope(started.start_operation_id); });
    }
    function inspectionForm(subject, data, startId) {
      var form = element("form"), fields = [], nested = {}, counts = {}, presenceChecks = {};
      var nestedSubjects = subject.kind === "slot" && !paper ? o.subjects().filter(function (kit) {
        return kit.kind === "kit" && kit.slot_id === subject.id && kit.state === "SEALED";
      }) : [];
      var progress = element("p"); progress.setAttribute("role", "status"); progress.setAttribute("aria-live", "polite");
      function updateProgress() {
        var separateTotal = data.kit_lines.length + data.kit_presence.length;
        var separateRecorded = Object.keys(counts).length + Object.keys(presenceChecks).length;
        progress.textContent = separateTotal ? "Separate kit checks recorded: " + separateRecorded + " of " + separateTotal + ". " :
          "No separate kit count or presence checks are needed. ";
        if (nestedSubjects.length) {
          progress.textContent += "Nested kit seals verified: " + Object.keys(nested).length + " of " + nestedSubjects.length + ". ";
        }
        progress.textContent += "Item observations and the new seal are not recorded until the final action succeeds.";
      }
      updateProgress(); form.appendChild(progress);
      form.appendChild(element("p", paper ?
        "Use fresh evidence from this paper reseal section. Item observations and the new seal are recorded together only when you save the reseal. Required kit counts and presence checks are recorded separately below." :
        "Enter fresh evidence for every listed item. Earlier checks are not reused. Item observations and the new seal are recorded together only when you record the inspection and seal. Required kit counts and presence checks are recorded separately below."));
      data.kit_lines.forEach(function (line) {
        var group = element("fieldset"), legend = element("legend", "Count kits: " + line.label);
        group.appendChild(legend); form.appendChild(group);
        var count = field(group, (paper ? "Kit count from the sheet" : "Fresh observed kit count") + " (target " + line.required_count + ")", "number", false);
        count.min = "0"; count.step = "1";
        var deficiency = deficiencyFields(group), status = element("p"); group.appendChild(status);
        status.setAttribute("role", "status"); status.setAttribute("aria-live", "polite");
        function updateCount() {
          status.textContent = countOutcomeText(count.value, line.required_count, true, "kit count");
          if (count.value !== "" && Number.isSafeInteger(Number(count.value)) && Number(count.value) >= 0 &&
              Number(count.value) !== line.required_count) {
            deficiency.details.open = true;
          }
        }
        count.addEventListener("input", updateCount); count.addEventListener("change", updateCount); updateCount();
        var record = button(paper ? "Save kit count from the sheet" : "Record kit count", function () {
          if (count.value === "" || !Number.isSafeInteger(Number(count.value)) || Number(count.value) < 0) {
            fail("Enter a fresh, nonnegative whole kit count.", [count]); return;
          }
          var quantity = Number(count.value), payload = checkFields({item_id: line.item_id,
            kit_requirement_id: line.line_id, purpose: "ROUTINE", quantity: quantity}, line.checklist_version_id, startId);
          if (quantity !== line.required_count) {
            deficiency.details.open = true;
            if (!deficiency.category.value || !deficiency.severity.value || !deficiency.summary.value.trim() ||
                !deficiency.description.value.trim()) { fail("Complete the problem details for the kit count.", missing(deficiency)); return; }
            payload.deficiency = {create: {category_id: deficiency.category.value, severity: deficiency.severity.value,
              summary: deficiency.summary.value, description: deficiency.description.value}};
          }
          function committed(result) {
            counts[line.line_id] = result.check_id; count.disabled = true; record.disabled = true;
            status.textContent = "Kit count recorded.";
            updateProgress();
          }
          function conflict(result) {
            var newest = result.newest_check;
            if (!newest || !newest.check_id) { show("A newer check exists. Refresh before continuing."); return; }
            status.textContent = "Another crew member recorded a newer check. You may also record your count.";
            group.appendChild(button("Record my count too", function () {
              payload.acknowledges_check_id = newest.check_id; send("check", payload, committed, conflict);
            }));
          }
          send("check", payload, committed, conflict);
        });
        group.appendChild(record);
      });
      data.kit_presence.forEach(function (kit) {
        var group = element("fieldset"), legend = element("legend", "Confirm kit present: " + kit.kit_label);
        group.appendChild(legend); form.appendChild(group);
        var count = field(group, (paper ? "Presence count from the sheet" : "Fresh observed presence count") + " (target 1)", "number", false);
        count.min = "0"; count.max = "1"; count.step = "1";
        var deficiency = deficiencyFields(group), status = element("p"); group.appendChild(status);
        status.setAttribute("role", "status"); status.setAttribute("aria-live", "polite");
        function updatePresence() {
          status.textContent = count.value !== "" && count.value !== "0" && count.value !== "1" ?
            "Enter 1 if the assigned kit is present, or 0 if it is missing." :
            countOutcomeText(count.value, 1, true, "presence count");
          if (count.value === "0") {
            deficiency.details.open = true;
          }
        }
        count.addEventListener("input", updatePresence); count.addEventListener("change", updatePresence); updatePresence();
        var record = button(paper ? "Save presence from the sheet" : "Record presence", function () {
          if (count.value !== "0" && count.value !== "1") {
            fail("Enter 1 if the assigned kit is present, or 0 if it is missing.", [count]); return;
          }
          var quantity = Number(count.value), payload = checkFields({item_id: kit.item_id, kit_id: kit.kit_id,
            kit_presence: true, purpose: "ROUTINE", quantity: quantity}, kit.checklist_version_id, null);
          if (quantity !== 1) {
            deficiency.details.open = true;
            if (!deficiency.category.value || !deficiency.severity.value || !deficiency.summary.value.trim() ||
                !deficiency.description.value.trim()) { fail("Complete the problem details for the missing kit.", missing(deficiency)); return; }
            payload.deficiency = {create: {category_id: deficiency.category.value, severity: deficiency.severity.value,
              summary: deficiency.summary.value, description: deficiency.description.value}};
          }
          function committed(result) {
            presenceChecks[kit.kit_id] = result.check_id; count.disabled = true; record.disabled = true;
            status.textContent = "Kit presence recorded.";
            updateProgress();
          }
          function conflict(result) {
            var newest = result.newest_check;
            if (!newest || !newest.check_id) { show("A newer check exists. Refresh before continuing."); return; }
            status.textContent = "Another crew member recorded a newer check. You may also record your count.";
            group.appendChild(button("Record my count too", function () {
              payload.acknowledges_check_id = newest.check_id; send("check", payload, committed, conflict);
            }));
          }
          send("check", payload, committed, conflict);
        });
        group.appendChild(record);
      });
      // A paper cabinet reseal inspects every covered kit's items; it takes no nested verification.
      if (nestedSubjects.length) {
        nestedSubjects.forEach(function (kit) {
          var group = element("fieldset"), label = element("legend", "Verify nested kit: " + kit.label);
          group.appendChild(label);
          var marking = field(group, "Crew ID written on the kit seal", "text", false);
          var intact = field(group, "I checked that this kit seal is intact", "checkbox", false);
          var status = element("p"); group.appendChild(status);
          var verifyButton = button("Verify this kit seal", function () {
            if (!marking.value.trim() || !intact.checked) {
              fail("Enter the kit seal ID and attest that it is intact.", [marking, intact].filter(function (input) {
                return input === marking ? !marking.value.trim() : !intact.checked;
              })); return;
            }
            send("verify", Object.assign(subjectFields(kit), {marking: marking.value, attested: true}), function (result) {
              nested[kit.id] = {id: result.substitution_id, expiration: kit.expiration};
              fields.forEach(function (row) {
                if (row.item.kit_id !== kit.id) { return; }
                row.group.hidden = true;
                [row.count, row.measurement, row.expiration, row.outcome].forEach(function (input) {
                  if (input) { input.disabled = true; input.required = false; }
                });
              });
              marking.disabled = true; intact.disabled = true; verifyButton.disabled = true;
              status.textContent = "Kit seal verified."; updateExpiration();
              updateProgress();
            });
          });
          group.appendChild(verifyButton); form.appendChild(group);
        });
      }
      data.items.forEach(function (item) {
        var group = element("fieldset"), legend = element("legend", item.label + (item.kit_label ? " — " + item.kit_label : ""));
        group.appendChild(legend); var row = {item: item, group: group};
        if (item.kind === "QUANTITY") {
          row.count = field(group, (paper ? "Count observed on the sheet" : "Fresh observed count") + " (target " + item.expected_quantity + ")", "number", true);
          row.count.min = "0"; row.count.step = "1";
        }
        if (item.kind === "MEASUREMENT") {
          var rules = item.measurement_rules || {};
          var measurementLabel = (paper ? "Measurement from the sheet (" : "Fresh measurement (") + item.unit + ")";
          row.measurement = rules.choices ?
            select(group, measurementLabel, [{value: "", label: "Choose a value"}].concat(rules.choices)) :
            field(group, measurementLabel, "text", true);
          row.measurement.required = true;
          row.limited = observation.hasLimits(item.measurement_rules);
          var limits = observation.rulesText(item.measurement_rules, item.unit);
          if (limits) { group.appendChild(element("p", limits)); }
        }
        if (item.expiration_tracked) {
          row.expiration = field(group, paper ? "Expiration date from the sheet" : "Fresh expiration date", "date", true);
          group.appendChild(element("p", "An item already expired at the time of inspection cannot be accepted into a new seal and must be replaced."));
        }
        row.outcome = select(group, item.kind === "QUANTITY" ? "Count outcome" :
          item.kind === "MEASUREMENT" ? "Measurement result" : "Condition result",
          item.kind === "QUANTITY" ?
            [{value: "", label: "Determine result from count"}, {value: "FAILED", label: "Failed for another reason"}] : row.limited ?
            [{value: "", label: "Determine result from measurement"}, {value: "FAILED", label: "Failed for another reason"}] :
            [{value: "", label: item.kind === "MEASUREMENT" ? "Choose measurement result" : "Choose condition result"},
              {value: "PASSED", label: "Passed"}, {value: "FAILED", label: "Failed"}]);
        if (item.kind !== "QUANTITY" && !row.limited) { row.outcome.required = true; }
        row.outcomeHint = element("p"); row.outcomeHint.setAttribute("role", "status"); row.outcomeHint.setAttribute("aria-live", "polite");
        group.appendChild(row.outcomeHint);
        row.deficiency = deficiencyFields(group);
        function updateOutcome() {
          if (row.outcome.value === "FAILED") {
            row.outcomeHint.textContent = row.count || row.limited ?
              "Failed for another reason. Complete the problem report before recording this inspection." :
              "Failed is your explicit " + (row.measurement ? "measurement result" : "condition decision") +
              ". Complete the problem report before recording this inspection.";
            row.deficiency.details.open = true;
          } else if (row.count) {
            row.outcomeHint.textContent = countOutcomeText(row.count.value, Number(item.expected_quantity), false, "count");
            if (row.count.value !== "" && Number.isSafeInteger(Number(row.count.value)) && Number(row.count.value) >= 0 &&
                Number(row.count.value) !== Number(item.expected_quantity)) {
              row.deficiency.details.open = true;
            }
            if (row.expiration) { row.outcomeHint.textContent += " A fresh expiration is also required; an expired item still fails and cannot be included in the new seal."; }
          } else if (row.limited) {
            var typed = row.measurement.value.trim();
            if (!typed) { row.outcomeHint.textContent = "Enter a fresh measurement. Its listed limits determine the expected result."; }
            else if (!observation.isNumber(typed)) { row.outcomeHint.textContent = "Enter the measurement as a number."; }
            else if (!observation.accepts(item.measurement_rules, typed)) { row.outcomeHint.textContent = "This measurement is not on the item's allowed steps. Correct it before recording."; }
            else if (!observation.within(item.measurement_rules, typed)) {
              row.outcomeHint.textContent = "Expected result from this measurement: Failed. Complete the problem report before recording this inspection.";
              row.deficiency.details.open = true;
            } else {
              row.outcomeHint.textContent = "Expected measurement result: Passed. This item evidence is not recorded until you record the inspection and seal.";
              if (row.expiration) { row.outcomeHint.textContent += " A fresh expiration is also required; an expired item still fails and cannot be included in the new seal."; }
            }
          } else if (row.measurement) {
            row.outcomeHint.textContent = row.outcome.value === "PASSED" ?
              "Passed is your explicit measurement result. It is not recorded until you record the inspection and seal." :
              "Choose Passed or Failed for this measurement after checking the item. A failed result needs a problem report.";
            if (row.expiration) { row.outcomeHint.textContent += " The fresh expiration is checked separately; an expired item still fails and cannot be included in the new seal."; }
          } else if (row.outcome.value === "PASSED") {
            row.outcomeHint.textContent = "Passed is your explicit condition decision. It is not recorded until you record the inspection and seal.";
            if (row.expiration) { row.outcomeHint.textContent += " The fresh expiration is checked separately; an expired item still fails and cannot be included in the new seal."; }
          } else {
            row.outcomeHint.textContent = "Choose Passed or Failed after checking the item's condition. A failed result needs a problem report.";
          }
        }
        [row.count, row.measurement, row.outcome].forEach(function (input) {
          if (input) { input.addEventListener("input", updateOutcome); input.addEventListener("change", updateOutcome); }
        });
        updateOutcome(); fields.push(row); form.appendChild(group);
      });
      var expiry = element("p");
      var marking = field(form, paper ? "Crew ID written on the new seal, as on the sheet" : "Crew ID to write on seal", "text", true);
      function updateExpiration() {
        var dates = fields.filter(function (row) { return row.expiration && !row.group.hidden; });
        var values = dates.map(function (row) { return row.expiration.value; }).filter(Boolean);
        var nestedDates = Object.keys(nested).map(function (id) { return nested[id].expiration; }).filter(Boolean);
        values = values.concat(nestedDates).sort();
        if (paper) {
          expiry.textContent = dates.length === 0 ? "The new seal should say no expiration." :
            dates.some(function (row) { return !row.expiration.value; }) ? "Enter every expiration date from the sheet to work out the seal date." :
            "The earliest expiration from the sheet is " + values[0] + ". Check that the sheet shows this date written on the new seal.";
          return;
        }
        expiry.textContent = dates.length === 0 && nestedDates.length === 0 ? "Write no expiration on the seal." :
          dates.some(function (row) { return !row.expiration.value; }) ? "Enter every tracked expiration to calculate the seal date." :
          "Write this earliest expiration on the seal: " + values[0] + ".";
      }
      fields.forEach(function (row) { if (row.expiration) { row.expiration.addEventListener("change", updateExpiration); } });
      updateExpiration(); form.appendChild(expiry);
      var fresh = field(form, paper ? "The sheet records every listed item as inspected" : "I inspected every listed item", "checkbox", true);
      var written = field(form, paper ? "The sheet records the crew ID and the expiration, or no expiration, written on the new seal" :
        "I wrote the crew ID and the displayed expiration or no expiration", "checkbox", true);
      var submit = element("button", paper ? "Save reseal from the sheet" : "Record inspection and reseal");
      submit.type = "submit"; submit.className = "button primary";
      form.appendChild(submit); formArea.appendChild(form);
      form.addEventListener("submit", function (event) {
        event.preventDefault(); if (!form.reportValidity()) { return; }
        var unusable = fields.filter(function (row) {
          if (row.group.hidden || !row.measurement) { return false; }
          var typed = row.measurement.value.trim();
          return !observation.isNumber(typed) || !observation.accepts(row.item.measurement_rules, typed);
        });
        if (unusable.length) {
          fail("Enter each measurement as a number, on the item's steps.", unusable.map(function (row) { return row.measurement; })); return;
        }
        var invalid = false, incomplete = [];
        var observations = fields.filter(function (row) { return !row.group.hidden; }).map(function (row) {
          var count = row.count ? Number(row.count.value) : null;
          var failed = row.outcome.value === "FAILED" || (row.count && count !== row.item.expected_quantity) ||
            (row.limited && !observation.within(row.item.measurement_rules, row.measurement.value.trim()));
          var value = {item_id: row.item.item_id, kit_id: row.item.kit_id, outcome: row.outcome.value || null,
            count: count, expiration: row.expiration ? row.expiration.value : null,
            measurement: row.measurement ? {value: row.measurement.value.trim(), unit: row.item.unit} : null};
          if (failed) {
            var d = row.deficiency;
            d.details.open = true;
            if (!d.category.value || !d.severity.value || !d.summary.value.trim() || !d.description.value.trim()) {
              invalid = true; incomplete = incomplete.concat(missing(d));
            }
            value.deficiency = {create: {category_id: d.category.value, severity: d.severity.value,
              summary: d.summary.value, description: d.description.value}};
          }
          return value;
        });
        if (invalid) { fail("Complete the problem details for each failed item.", incomplete); return; }
        if (data.kit_lines.some(function (line) { return !counts[line.line_id]; })) {
          fail(paper ? "Save the sheet's count for every kit line before saving the reseal." :
            "Record a fresh count for every kit line before resealing."); return;
        }
        if (data.kit_presence.some(function (kit) { return !presenceChecks[kit.kit_id]; })) {
          fail(paper ? "Save the sheet's presence count for every assigned physical kit before saving the reseal." :
            "Record a fresh presence check for every assigned physical kit before resealing."); return;
        }
        var body = Object.assign(subjectFields(subject), {marking: marking.value,
          inspected_attestation: fresh.checked, written_attestation: written.checked, observations: observations,
          kit_count_checks: data.kit_lines.map(function (line) { return {line_id: line.line_id, check_id: counts[line.line_id]}; }),
          kit_presence_checks: data.kit_presence.map(function (kit) { return {kit_id: kit.kit_id, check_id: presenceChecks[kit.kit_id]}; })});
        // A paper reseal has no live inspection start and no nested seal verification (LATE-7).
        if (!paper) {
          body.start_operation_id = startId;
          body.nested_substitution_ids = Object.keys(nested).map(function (id) { return nested[id].id; });
        }
        send("reseal", body);
      });
    }
    // The seal's state in words, with what is written on it and why it needs an audit.
    function stateText(subject) {
      return subject.state.replace("_", " ").toLowerCase() +
        (subject.no_expiration ? " · no expiration" : subject.expiration ? " · expires " + subject.expiration : "") +
        (subject.audit_source === "PROGRAM" ? " · selected by an audit program" : subject.audit_source === "MANUAL" ? " · requested manually" : "");
    }
    // What a person may do with a seal now. Hiding a control is a convenience only (SPEC 3.2).
    function actions(subject) {
      var found = [];
      if (subject.state === "SEALED") { found.push({name: "verify", label: "Verify seal", run: function () { verify(subject); }}); }
      if (subject.state !== "OPEN") { found.push({name: "break", label: "Break seal", run: function () { breakSeal(subject); }}); }
      if (subject.state === "OPEN") { found.push({name: "inspect", label: inspectLabel(subject), run: function () { inspect(subject); }}); }
      if (config.can_request_audit && !subject.audit_pending && subject.state !== "OPEN" && subject.state !== "RESEAL_REQUIRED") {
        found.push({name: "audit", label: "Request audit", run: function () { audit(subject); }});
      }
      return found;
    }
    function notes(subject) {
      return subject.state === "RESEAL_REQUIRED" ?
        ["This seal was applied before the current sealed designation. Break it, then fully inspect and reseal."] : [];
    }
    if (o.cancel) {
      o.cancel.addEventListener("click", function () {
        if (pending) { fail("Retry the unconfirmed action before continuing."); return; }
        work.hidden = true; clearErrors();
        if (o.cancelled) { o.cancelled(current); }
      });
    }
    // A newer seal list: an open form whose seal has changed cannot be saved any more.
    function refreshed(subjects) {
      if (work.hidden || pending || !current) { return; }
      var now = subjects.filter(function (s) { return s.kind === current.kind && s.id === current.id; })[0];
      if (!now || now.tip_id !== current.tip_id) {
        fail("This seal changed while the form was open, so this form can no longer be saved. Cancel it, then start again from the seal's current state.");
      }
    }
    function busy() { fail("Finish or cancel this form before opening another."); heading.focus(); }
    return {refreshed: refreshed, busy: busy, verify: verify, breakSeal: breakSeal, inspect: inspect, actions: actions, notes: notes,
      stateText: stateText, button: button, element: element, show: show, withSignIn: withSignIn,
      isPending: function () { return !!pending; }};
  }
  root.CyaSeals = {create: create};
}(window));
