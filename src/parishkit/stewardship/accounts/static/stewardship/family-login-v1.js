"use strict";

// Staff open a Family's form from the Admin directory with the Family code in
// the URL fragment (/#code=…). A fragment never reaches the server or its
// logs. Prefill the code field, then drop the fragment so the code does not
// linger in the address bar, history or a shared link. Nothing submits itself:
// the person at the keyboard still presses Continue.
//
// Each form also ignores a repeat submit (a double click, Enter pressed
// twice). The shared Admin script used to do this for every form; the Family
// pages load none of it (#2633), and two POSTs would count two wrong codes
// against the sign-in rate limits.
(() => {
  // Every form: after an unfinished sign-out, "Sign out" stands above the code.
  document.querySelectorAll("form").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (form.getAttribute("aria-busy") === "true") event.preventDefault();
      else form.setAttribute("aria-busy", "true");
    });
    // A page restored by the Back button is not still submitting.
    addEventListener("pageshow", () => form.removeAttribute("aria-busy"));
  });
  const field = document.getElementById("family-code");
  // A code pasted from an email or a document can bring blanks, dashes and
  // unseen characters that look right but that the field's pattern refuses
  // (#4048): each becomes a plain space or hyphen, which the server drops. So
  // do the period and the quotation marks a letter prints around it (#4474). A
  // field without any is never rewritten. One character stands for one, so
  // the caret goes back to its place. "change", which comes before the
  // browser checks the field, catches what an input method composed.
  const tidy = (event) => {
    if (event.isComposing) return;
    const plain = field.value.replace(/[\s.,;:"'\u2018-\u201f\u200b-\u200f\u2060]/g, " ")
      .replace(/[\u00ad\u2010-\u2015\u2212]/g, "-");
    if (plain === field.value) return;
    const {selectionStart, selectionEnd} = field;
    field.value = plain;
    if (document.activeElement === field) field.setSelectionRange(selectionStart, selectionEnd);
  };
  ["input", "change"].forEach((type) => field?.addEventListener(type, tidy));
  const code = new URLSearchParams(location.hash.slice(1)).get("code");
  if (!field || !code) return;
  field.value = code;
  history.replaceState(null, "", location.pathname + location.search);
})();
