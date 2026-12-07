"use strict";

// Staff open a Family's form from the Admin directory with the Family code in
// the URL fragment (/#code=…). A fragment never reaches the server or its
// logs. Prefill the code field, then drop the fragment so the code does not
// linger in the address bar, history or a shared link. Nothing submits itself:
// the person at the keyboard still presses Continue.
//
// The form also ignores a repeat submit (a double click, Enter pressed
// twice). The shared Admin script used to do this for every form; the Family
// pages load none of it (#2633), and two POSTs would count two wrong codes
// against the sign-in rate limits.
(() => {
  const form = document.querySelector("form");
  if (form) {
    form.addEventListener("submit", (event) => {
      if (form.getAttribute("aria-busy") === "true") event.preventDefault();
      else form.setAttribute("aria-busy", "true");
    });
    // A page restored by the Back button is not still submitting.
    addEventListener("pageshow", () => form.removeAttribute("aria-busy"));
  }
  const field = document.getElementById("family-code");
  const code = new URLSearchParams(location.hash.slice(1)).get("code");
  if (!field || !code) return;
  field.value = code;
  history.replaceState(null, "", location.pathname + location.search);
})();
