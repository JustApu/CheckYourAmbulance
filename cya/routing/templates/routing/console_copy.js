// Copy buttons for the console's TXT record values (#438). Shown only where the clipboard works.
(function () {
  "use strict";
  if (!navigator.clipboard || !window.isSecureContext) return;
  var status = document.getElementById("copy-status");
  document.querySelectorAll("button.copy-button[data-copy]").forEach(function (button) {
    button.hidden = false;
    button.addEventListener("click", function () {
      var source = document.getElementById(button.getAttribute("data-copy"));
      if (!source) return;
      navigator.clipboard.writeText(source.textContent.trim()).then(function () {
        if (status) status.textContent = "Copied " + source.textContent.trim();
      }, function () {
        if (status) status.textContent = "Could not copy. Select the text and copy it instead.";
      });
    });
  });
})();
