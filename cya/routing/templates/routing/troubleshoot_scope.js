// Troubleshooting form (#469): show only the fields the chosen scope needs. Without this script
// every field shows and the view reads only the chosen scope's. Hidden blocks are disabled, so
// their fields (vehicles, an email) are not sent with another scope.
(function () {
  "use strict";
  var radios = document.querySelectorAll('input[name="scope_kind"]');
  var blocks = document.querySelectorAll("[data-scopes]");
  if (!radios.length || !blocks.length) return;
  function show() {
    var chosen = "";
    radios.forEach(function (radio) {
      if (radio.checked) chosen = radio.value;
    });
    blocks.forEach(function (block) {
      var on = block.getAttribute("data-scopes").split(" ").indexOf(chosen) !== -1;
      block.hidden = !on;
      block.querySelectorAll("input, textarea, select").forEach(function (field) {
        field.disabled = !on;
        if (field.name === "email" || field.name === "vehicles") field.required = on;
      });
    });
  }
  radios.forEach(function (radio) {
    radio.addEventListener("change", show);
  });
  show();
})();
