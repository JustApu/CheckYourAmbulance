/* Shared command transport and retry state for subject-specific crew pages. */
(function () {
  "use strict";

  function clonePayload(payload) {
    return JSON.parse(JSON.stringify(payload));
  }

  function postCommand(url, payload, csrf) {
    return fetch(url, {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: {"Content-Type": "application/json", "X-CSRFToken": csrf},
      body: JSON.stringify(payload)
    }).then(function (response) {
      return response.json().then(function (body) { return {response: response, body: body}; },
        function () { return {response: response, body: null}; });
    }).then(function (answer) {
      var response = answer.response, body = answer.body;
      if (body && body.status === "COMMITTED" && response.ok) { return {kind: "committed", body: body}; }
      if (body && body.status === "CONFLICT" && response.status === 409) { return {kind: "conflict", body: body}; }
      if (body && body.status === "REJECTED" && response.status < 500) { return {kind: "rejected", code: body.code, body: body}; }
      if (body && body.status === "REJECTED" && body.code !== "RETRY_LATER" && response.status !== 503) {
        return {kind: "rejected", code: body.code, body: body};
      }
      return {kind: "unconfirmed"};
    }, function () { return {kind: "unconfirmed"}; });
  }

  function createSaveFlow(post) {
    if (typeof post !== "function") { throw new TypeError("post must be a function"); }
    function send(entry, url, payload) {
      if (!entry || typeof entry !== "object" || typeof url !== "string") {
        return Promise.reject(new TypeError("a save entry and URL are required"));
      }
      if (entry.inFlight) { return entry.inFlight; }
      if (!entry.payload) { entry.payload = clonePayload(payload); }
      entry.status = "pending";
      var request = post(url, entry.payload).then(function (answer) {
        if (answer.kind === "unconfirmed") {
          entry.status = "unconfirmed";
          entry.text = "The server did not answer. This may or may not have been recorded. Retry sends the same request.";
        }
        return answer;
      }).then(function (answer) {
        entry.inFlight = null;
        return answer;
      }, function (error) {
        entry.inFlight = null;
        entry.status = "unconfirmed";
        entry.text = "The server did not answer. This may or may not have been recorded. Retry sends the same request.";
        return {kind: "unconfirmed", error: error};
      });
      entry.inFlight = request;
      return request;
    }
    function retry(entry, url) {
      if (!entry || !entry.payload) { return Promise.reject(new TypeError("there is no saved request to retry")); }
      return send(entry, url, entry.payload);
    }
    return Object.freeze({send: send, retry: retry});
  }

  if (window.cyaShell) {
    window.cyaShell.postCommand = postCommand;
    window.cyaShell.createSaveFlow = createSaveFlow;
  }
})();
