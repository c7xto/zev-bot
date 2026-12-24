"use strict";
// Login / first-run screens: show-hide password and a small strength meter. No data leaves the page.
(function () {
  document.querySelectorAll(".pw").forEach(function (box) {
    var input = box.querySelector("input"), eye = box.querySelector(".eye");
    if (!input || !eye) return;
    eye.addEventListener("click", function () {
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      eye.setAttribute("aria-label", show ? "Hide password" : "Show password");
      eye.textContent = show ? "Hide" : "Show";
    });
  });
  var pw = document.querySelector("input[name=password][autocomplete=new-password]");
  var bar = document.querySelector(".meter i");
  var note = document.getElementById("pwnote");
  var again = document.querySelector("input[name=confirm]");
  function score(v) {
    var s = 0;
    if (v.length >= 10) s++;
    if (v.length >= 14) s++;
    if (/[a-z]/.test(v) && /[A-Z]/.test(v)) s++;
    if (/\d/.test(v)) s++;
    if (/[^A-Za-z0-9]/.test(v)) s++;
    return s;
  }
  function paint() {
    if (!pw || !bar) return;
    var v = pw.value, s = score(v);
    bar.style.width = Math.min(100, s * 22 + (v ? 8 : 0)) + "%";
    bar.className = s >= 4 ? "m3" : s >= 3 ? "m2" : "";
    if (note) note.textContent = !v ? "" : v.length < 10 ? "Keep going: at least 10 characters."
      : s >= 4 ? "Strong." : s >= 3 ? "Good. A symbol or more length makes it stronger." : "Okay. Mix letters, numbers and a symbol.";
    if (again) again.setCustomValidity(again.value && again.value !== v ? "The two passwords differ." : "");
  }
  if (pw) {
    pw.addEventListener("input", paint);
    if (again) again.addEventListener("input", paint);
  }
})();
