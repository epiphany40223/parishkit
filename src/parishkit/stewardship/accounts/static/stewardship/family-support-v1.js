/* Old-browser notice for the Family form (#384 L1), and the notice that the
   form's own script didn't run (#4199; at the end).

   The Family form needs a browser at the ParishKit browser floor (UI-B-001,
   #2660): Safari 16.4 (iOS 16.4), Chrome and Edge 111, Firefox 121. Below
   it, family-v1.js either fails to parse or throws at "Begin", so the Family
   sees a form that silently does nothing, or the stylesheets' phone layout
   partly never applies. This script only reveals the hidden,
   server-translated notice in family.html when a required feature is
   missing. It never touches the form.

   It must stay ES5 (var, function, no arrows, no template strings) so that
   the very browsers it warns about can parse and run it.

   The first three checks pin the floor itself, one engine each, with CSS
   features the stylesheets rely on (first versions from MDN):
   - range syntax in media queries, through matchMedia: a browser without
     it reads "(width >= 0px)" as "not all", which never matches. Safari
     16.4, Chrome 104, Firefox 63.
   - color-mix() with currentcolor, through CSS.supports: Safari 16.4,
     Chrome 111, Firefox 113. Safari has color-mix() itself from 16.2, but
     currentcolor inside it only from 16.4 (WebKit, "WebKit Features in
     Safari 16.4": "Safari 16.4 adds support for using currentColor with
     color-mix()"), so this probe matches the floor exactly. It must not
     name plain colours instead: the literal-colour guard refuses them.
   - :has(), through CSS.supports("selector(...)"): Safari 15.4, Chrome 105,
     Firefox 121.
   CSS.supports itself (and its selector() form) is far older than all three.

   Syntax such as optional chaining (?.), ?? and ||= cannot be tested by
   running it: a script that uses it fails to parse as a whole, and compiling
   a test string with new Function() or eval() is forbidden by the
   Content-Security-Policy (script-src 'self', no 'unsafe-eval'). Instead we
   check APIs that every engine shipped after that syntax: structuredClone,
   Object.hasOwn, Array.prototype.at and findLastIndex arrived in Safari 15.4,
   Chrome 92-98 and Firefox 90-104, all later than optional chaining (Safari
   13.1 / iOS 13.4, Chrome 80, Firefox 74) and logical assignment (Safari 14, Chrome 85,
   Firefox 79). A browser with all of these APIs therefore parses the syntax
   too, and this avoids a second request for a probe module. */
(function () {
  "use strict";
  try {
    var notice = document.getElementById("browser-unsupported");
    if (!notice) return;
    var element = window.Element && window.Element.prototype;
    var css = window.CSS && typeof window.CSS.supports === "function" && window.CSS;
    // Everything family-v1.js calls that an older supported-looking browser
    // might lack. crypto.randomUUID also needs a secure context; production
    // forces HTTPS (and 127.0.0.1 counts as secure in tests), so on a plain
    // HTTP host the notice is correct: Add member would fail there anyway.
    var required = [
      // The browser floor (UI-B-001), as the header comment explains.
      typeof window.matchMedia === "function" &&
        window.matchMedia("(width >= 0px)").matches,
      !!css && css.supports("color", "color-mix(in srgb, currentcolor, transparent)"),
      !!css && css.supports("selector(:has(a))"),
      typeof window.structuredClone === "function",
      typeof Object.hasOwn === "function",
      typeof Object.fromEntries === "function",
      typeof Array.prototype.at === "function",
      typeof Array.prototype.findLastIndex === "function",
      typeof String.prototype.replaceAll === "function",
      !!element && typeof element.replaceChildren === "function",
      !!window.crypto && typeof window.crypto.randomUUID === "function",
      typeof window.fetch === "function",
      typeof window.URL === "function",
      // The form asks its questions in a native <dialog> (#2648). Every
      // browser with the APIs above has it; named here so a later change
      // to that list cannot drop it unnoticed.
      typeof window.HTMLDialogElement === "function" &&
        "showModal" in window.HTMLDialogElement.prototype
    ];
    for (var i = 0; i < required.length; i++) {
      if (!required[i]) {
        notice.hidden = false;
        // A browser this old may not parse family-v1.js either, so nothing
        // else would reveal the page's fallback heading; show it here so the
        // notice page still has its one h1 (family-v1.js's frame() hides it
        // again if the form does draw).
        var title = document.getElementById("family-title");
        if (title) title.hidden = false;
        return;
      }
    }
  } catch (error) {
    // A feature check must never break the page; stay silent.
  }
})();

/* The form's script never arrived, or stopped before it could load the form
   (#4199): without it the page is empty, and nothing on it says why. The
   browser runs or gives up every deferred script before DOMContentLoaded, so
   while a slow phone is still loading nothing shows. The screen is a failed
   load's (family-v1.js, retry()), but its Try again loads the whole page. */
(function () {
  "use strict";
  document.addEventListener("DOMContentLoaded", function () {
    var byId = function (id) { return document.getElementById(id); };
    var notice = byId("family-not-loaded"), old = byId("browser-unsupported");
    if (!notice || byId("family-flow").hasAttribute("data-started")) return;
    // A browser too old for the script has its own notice, and trying again
    // would not help it.
    if (old && !old.hidden) return;
    var title = byId("family-title"), cancel = byId("family-cancel");
    // The heading's words, which also name the tab as family-v1.js does (#4229).
    var campaign = document.title;
    var say = function (words) {
      title.textContent = title.getAttribute(words);
      document.title = title.textContent + " \u00b7 " + campaign;
    };
    say("data-failed-text");
    title.hidden = notice.hidden = false;
    byId("family-entry").hidden = false;
    byId("family-start").addEventListener("click", function () { window.location.reload(); });
    cancel.className = "family-cancel-quiet";
    cancel.querySelector("button").className = "btn btn-quiet";
    title.focus();
    // The session's own script still ends it, with its screen: only that stays.
    document.addEventListener("stewardship:family-expired", function () {
      notice.hidden = cancel.hidden = byId("family-entry").hidden = true;
      say("data-ended-text");
      title.focus();
    });
  });
})();
