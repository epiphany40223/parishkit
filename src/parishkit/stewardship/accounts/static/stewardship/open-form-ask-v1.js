/*
 * Asks before Open form ends another form with answers not submitted (#4353).
 *
 * A browser has one Family session, so a second Open form ends the first. The
 * tabs of this browser are asked "ask"; a form with such answers replies
 * "unsent" (family-assisted-v1.js). Forms also say "sent" when submitted, and
 * "opened" to each other; nothing else ever passes between the tabs.
 *
 * They are asked before the click, not at it: when the page is shown or
 * focused, and when the pointer or the focus reaches an Open form button. A
 * click that finds no such form then opens the new tab itself, at once, as a
 * browser's pop-up blocker requires (Safari and Firefox); otherwise the
 * dialog's own button is that click. A tab that doesn't answer within WAIT
 * (closed, or put to sleep by the browser) counts as none.
 */
(() => {
  "use strict";
  const dialog = document.getElementById("open-form-ask");
  if (!dialog || !("BroadcastChannel" in window)) return;
  const WAIT = 300;
  const tabs = new BroadcastChannel("parish-open-form");
  let unsent = false, answered = false, timer = 0, chosen = null, opener = null;
  const ask = () => {
    // A wait that runs is not begun again: the click may come before the
    // last of several asks has run out, and would go by an old answer.
    if (timer) return;
    answered = false;
    tabs.postMessage("ask");
    // Until then the last answer stands.
    timer = setTimeout(() => { timer = 0; unsent = answered; }, WAIT);
  };
  tabs.addEventListener("message", ({data}) => {
    if (data === "unsent") unsent = answered = true;
    // A form was submitted: ask afresh whether another one is left.
    else if (data === "sent") {
      clearTimeout(timer);
      timer = 0;
      ask();
    }
  });
  ask();
  addEventListener("pageshow", ask);
  addEventListener("focus", ask);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) ask(); });
  ["pointerover", "pointerdown", "focusin"].forEach((type) => document.addEventListener(type, (event) => {
    if (event.target instanceof Element && event.target.closest("form[data-open-form] button")) ask();
  }));
  document.addEventListener("submit", (event) => {
    const form = event.target;
    // Without the shared dialog's script (ui-v1.js) the form opens unasked.
    if (event.defaultPrevented || !unsent || !window.ParishConfirm ||
        !form.matches("form[data-open-form]")) return;
    event.preventDefault();
    window.ParishConfirm.wire(dialog);
    chosen = form;
    opener = event.submitter || form.querySelector("button");
    dialog.showModal();
    // The safe choice takes focus first.
    dialog.querySelector("[data-confirm-cancel]").focus();
  });
  dialog.querySelector("[data-confirm-accept]").addEventListener("click", () => {
    dialog.close();
    // A row redrawn, filtered away or replaced while the question was open
    // leaves the clicked form out of the page, and a browser submits no such
    // form: put it back, hidden, so that the Family clicked is the one opened.
    if (!chosen.isConnected) {
      chosen.hidden = true;
      document.body.append(chosen);
    }
    // Straight to the new tab: submit() is not asked about again.
    chosen.submit();
  });
  dialog.addEventListener("close", () => opener?.focus());
})();
