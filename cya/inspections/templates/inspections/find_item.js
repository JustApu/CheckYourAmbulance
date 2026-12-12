(function () {
  "use strict";
  // Find an item on a vehicle (SPEC 15.4.0 §4.9, issue #203). Without this script the form is
  // an ordinary search; with it the results follow the typing, and the sentence in the status
  // region is replaced so a screen reader announces the change politely (LOC-7). Results are
  // built with text nodes only: nothing from the server is parsed as markup.
  var config = JSON.parse(document.getElementById("cya-config").textContent);
  var form = document.getElementById("find-item-form");
  var input = document.getElementById("find-item-query");
  var status = document.getElementById("find-item-status");
  var list = document.getElementById("find-item-results");
  // On a session's page (LOC-6) each result is a button: choosing it asks the checklist to move
  // to that row ("cya:find-item-choose"). On the vehicle's page a result is information only.
  var choose = form.getAttribute("data-choose") === "checklist";
  var MIN = 2, WAIT = 300;
  var timer = null, latest = 0;
  function appendParts(parent, parts) {
    (parts || []).forEach(function (p) {
      if (p.marked) {
        var mark = document.createElement("mark");
        mark.textContent = p.text;
        parent.appendChild(mark);
      } else {
        parent.appendChild(document.createTextNode(p.text));
      }
    });
  }
  function render(results) {
    while (list.firstChild) list.removeChild(list.firstChild);
    results.forEach(function (r) {
      var li = document.createElement("li");
      li.className = "find-item-result";
      var holder = li;
      if (choose) {
        holder = document.createElement("button");
        holder.type = "button";
        holder.className = "find-item-choose";
        // The hint says what choosing does ("choose a result to go to it").
        holder.setAttribute("aria-describedby", "find-item-hint");
        holder.addEventListener("click", function () {
          document.dispatchEvent(new CustomEvent("cya:find-item-choose", {detail: r.target || {}}));
        });
        li.appendChild(holder);
      }
      var path = document.createElement("span");
      path.className = "find-item-path";
      appendParts(path, r.place);
      if (r.kit) {
        path.appendChild(document.createTextNode(" › "));
        appendParts(path, r.kit);
        if (r.instance) path.appendChild(document.createTextNode(" (" + r.instance + ")"));
      }
      path.appendChild(document.createTextNode(" › "));
      var item = document.createElement("strong");
      appendParts(item, r.item);
      path.appendChild(item);
      holder.appendChild(path);
      if (r.alias) {
        holder.appendChild(document.createTextNode(" "));
        var alias = document.createElement("span");
        alias.className = "muted find-item-alias";
        alias.appendChild(document.createTextNode("(also called "));
        appendParts(alias, r.alias);
        alias.appendChild(document.createTextNode(")"));
        holder.appendChild(alias);
      }
      list.appendChild(li);
    });
  }
  var repeat = null;
  function announce(text, again) {
    // Any sentence still waiting to be set again is older than this one: drop it.
    if (repeat) { clearTimeout(repeat); repeat = null; }
    if (status.textContent !== text) { status.textContent = text; return; }
    if (!again) return;
    // The same sentence again (a retry that failed again): clear it, then set it after a pause so
    // the polite region changes and is announced once more (LOC-7).
    status.textContent = "";
    repeat = setTimeout(function () { repeat = null; status.textContent = text; }, 150);
  }
  function search() {
    var text = input.value;
    var trimmed = text.trim();
    var ticket = ++latest;
    if (!trimmed) { render([]); announce(""); return; }
    if (trimmed.length < MIN) {
      render([]); announce("Type at least " + MIN + " characters to find an item."); return;
    }
    var url = config.find_url + "?" + new URLSearchParams({q: text, format: "json"}).toString();
    fetch(url, {credentials: "same-origin", cache: "no-store", headers: {"Accept": "application/json"}})
      .then(function (r) {
        if (r.status === 401) return {signedOut: true};
        return r.json().then(function (b) { return {ok: r.ok, body: b}; });
      })
      .then(function (a) {
        if (ticket !== latest) return;  // a newer search has started
        if (a.signedOut) {
          render([]);
          announce("You are signed out. Reload the page and sign in to search.", true);
          return;
        }
        if (!a.ok || a.body.status !== "OK") throw new Error("unavailable");
        render(a.body.results);
        announce(a.body.summary);
      })
      .catch(function () {
        if (ticket !== latest) return;
        // No earlier results stay under a search that failed.
        render([]);
        announce("The search is not available right now. Try again.", true);
      });
  }
  input.addEventListener("input", function () {
    // The text changed: any answer still on its way is for older text, so it is dropped at once,
    // not only when the next search starts after the pause.
    latest++;
    if (timer) clearTimeout(timer);
    timer = setTimeout(search, WAIT);
  });
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (timer) clearTimeout(timer);
    search();
  });
})();
