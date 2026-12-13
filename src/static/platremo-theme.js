/* PlatRemo theme controller — the ONE place that decides light/dark.
   Loaded synchronously in <head> on every page so there is no flash.
   Preference ("light" | "dark" | "system") is chosen in Settings → Appearance. */
(function () {
  "use strict";
  var KEY = "platremo-theme-pref";   // what the user chose
  var LEGACY = "platremo-theme";     // resolved value, kept for older page scripts
  var mq = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function read() {
    try {
      var v = localStorage.getItem(KEY);
      return v === "light" || v === "dark" || v === "system" ? v : "system";
    } catch (e) { return "system"; }
  }
  function resolve(pref) {
    if (pref === "system") return mq && mq.matches ? "dark" : "light";
    return pref;
  }
  function apply() {
    var mode = resolve(read());
    var dark = mode === "dark";
    var root = document.documentElement;
    root.classList.toggle("dark", dark);
    root.setAttribute("data-theme", mode);
    root.style.colorScheme = mode;
    if (document.body) document.body.classList.toggle("dark", dark);
    try { localStorage.setItem(LEGACY, mode); } catch (e) {}
  }
  function set(pref) {
    if (pref !== "light" && pref !== "dark" && pref !== "system") return;
    try { localStorage.setItem(KEY, pref); } catch (e) {}
    apply();
    window.dispatchEvent(new CustomEvent("platremo:theme", { detail: { pref: pref, mode: resolve(pref) } }));
  }

  window.PlatRemoTheme = { get: read, set: set, resolved: function () { return resolve(read()); } };

  apply();
  if (mq) {
    var onChange = function () { if (read() === "system") apply(); };
    if (mq.addEventListener) mq.addEventListener("change", onChange); else if (mq.addListener) mq.addListener(onChange);
  }
  window.addEventListener("storage", function (e) { if (e.key === KEY) apply(); });
  document.addEventListener("DOMContentLoaded", apply);
  window.addEventListener("pageshow", apply);
})();
