/*
 * Applies the saved colour scheme before first paint (#2436).
 *
 * Loaded with a plain <script src> in <head>, before the stylesheet, so a
 * person who chose Dark never sees a light flash. The choice lives only in
 * this browser (localStorage key "sync-theme": "light" or "dark"; absent
 * means follow the device). Every storage access is guarded because
 * storage can be blocked.
 */
(function () {
  var root = document.documentElement;
  root.classList.add("js");
  try {
    var saved = window.localStorage.getItem("sync-theme");
    if (saved === "light" || saved === "dark") {
      root.setAttribute("data-theme", saved);
    }
  } catch (e) {
    /* Storage blocked: follow the device. */
  }
})();
