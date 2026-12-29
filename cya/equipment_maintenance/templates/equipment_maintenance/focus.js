// After a posted form the result gets the focus, so the reload does not leave it at the top.
(function () {
  "use strict";
  const result = document.querySelector("[data-focus-on-load]");
  if (result) { result.focus(); }
}());
