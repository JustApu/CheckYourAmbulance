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
      li.appendChild(path);
      if (r.alias) {
        li.appendChild(document.createTextNode(" "));
        var alias = document.createElement("span");
        alias.className = "muted find-item-alias";
        alias.appendChild(document.createTextNode("(also called "));
        appendParts(alias, r.alias);
        alias.appendChild(document.createTextNode(")"));
        li.appendChild(alias);
      }
      list.appendChild(li);
    });
  }
  function announce(text) {
    if (status.textContent !== text) status.textContent = text;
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
        return r.json().then(function (b) { return {ok: r.ok, body: b}; });
      })
      .then(function (a) {
        if (ticket !== latest) return;  // a newer search has started
        if (!a.ok || a.body.status !== "OK") throw new Error("unavailable");
        render(a.body.results);
        announce(a.body.summary);
      })
      .catch(function () {
        if (ticket !== latest) return;
        announce("The search is not available right now. Try again.");
      });
  }
  input.addEventListener("input", function () {
    if (timer) clearTimeout(timer);
    timer = setTimeout(search, WAIT);
  });
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (timer) clearTimeout(timer);
    search();
  });
})();
