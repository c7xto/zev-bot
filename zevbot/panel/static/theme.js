"use strict";
// Applies the saved light / dark choice before the page paints (no flash). Nothing else.
(function () {
  try {
    var t = localStorage.getItem("zevbotpanel_theme");
    if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
    if (localStorage.getItem("zevbotpanel_motion") === "off") document.documentElement.setAttribute("data-motion", "off");
  } catch (e) { /* storage blocked: follow the system theme */ }
})();
