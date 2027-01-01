(function () {
  "use strict";
  // Camera scanning (SPEC CAT-9, issue #583). Without this script, or in a browser without a
  // barcode detector or a camera, the page is an ordinary form: a keyboard-style scanner or
  // typing fills it. With it, "Use the camera" reads one code and submits it like a typed one.
  var form = document.getElementById("scan-form");
  var input = document.getElementById("scan-code");
  var button = document.getElementById("scan-camera");
  var panel = document.getElementById("scan-camera-panel");
  var video = document.getElementById("scan-video");
  var status = document.getElementById("scan-camera-status");
  var result = document.getElementById("scan-result");
  if (!form || !input) return;
  if (result) {
    // After a lookup, the result is announced and the field is ready for the next scan.
    result.focus();
    input.value = "";
  }
  var WANTED = ["code_128", "ean_13", "ean_8", "upc_a", "upc_e", "qr_code", "data_matrix", "code_39", "itf"];
  var supported = typeof window.BarcodeDetector === "function" && navigator.mediaDevices &&
    typeof navigator.mediaDevices.getUserMedia === "function";
  if (!button || !supported) return;
  button.hidden = false;
  var stream = null, timer = null, detector = null;

  function stop(message) {
    if (timer) window.clearTimeout(timer);
    timer = null;
    if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
    stream = null;
    video.srcObject = null;
    panel.hidden = true;
    button.textContent = "Use the camera";
    button.setAttribute("aria-expanded", "false");
    if (message !== undefined) status.textContent = message;
  }

  function look() {
    timer = window.setTimeout(function () {
      if (!stream) return;
      detector.detect(video).then(function (codes) {
        if (!stream) return;
        if (codes.length && codes[0].rawValue) {
          input.value = codes[0].rawValue;
          stop("Code read. Looking it up.");
          if (typeof form.requestSubmit === "function") form.requestSubmit();
          else {
            var submitter = form.querySelector('button[type="submit"], input[type="submit"]');
            if (submitter) submitter.click();
          }
        } else {
          look();
        }
      }, look);
    }, 250);
  }

  button.addEventListener("click", function () {
    if (stream) { stop("Camera stopped."); input.focus(); return; }
    status.textContent = "Starting the camera.";
    window.BarcodeDetector.getSupportedFormats().then(function (formats) {
      var usable = formats.filter(function (format) { return WANTED.indexOf(format) >= 0; });
      if (!usable.length) throw new Error("no formats");
      detector = new window.BarcodeDetector({ formats: usable });
      return navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
    }).then(function (media) {
      stream = media;
      video.srcObject = media;
      panel.hidden = false;
      button.textContent = "Stop the camera";
      button.setAttribute("aria-expanded", "true");
      status.textContent = "Point the camera at a barcode or QR code.";
      return video.play();
    }).then(look).catch(function () {
      stop("The camera could not be used. Type the code or use a scanner instead.");
      input.focus();
    });
  });
})();
