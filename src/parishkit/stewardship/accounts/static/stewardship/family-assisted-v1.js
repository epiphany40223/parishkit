/*
 * The Family form in a session Open form started (#4352): Staff's part of the
 * page, which family.html loads only there, so a Family's form gets no heavier.
 *
 * It writes the time of the Family's earlier response, in the notice at the
 * top, in this browser's zone (date-format-v1.js), as the form's own times
 * are, before family-v1.js has the notice read out. After an accepted Submit,
 * which family-v1.js announces, it hides that paragraph: a newer response
 * counts now. The Family's name stays: it is part of the page, so it is
 * always about the form this page opened.
 *
 * It also answers the Admin pages of this browser, which ask before another
 * Open form ends this one (open-form-ask-v1.js, #4353), when the form has
 * answers not submitted. A form that opens says so to the others, since it
 * may have ended the session of one in a hidden tab, which sends no presence
 * beat and so would go on answering for nothing. Only the words "unsent",
 * "opened" and "sent" pass, never an answer or a name.
 */
(() => {
  "use strict";
  const notice = document.querySelector("[data-assisted]");
  if (!notice) return;
  if (window.ParishDates) window.ParishDates.localize(notice);
  const tabs = "BroadcastChannel" in window ? new BroadcastChannel("parish-open-form") : null;
  // family-v1.js refuses to leave the page exactly while leaving would lose
  // something, so its own listener is asked, with an event of the same name
  // that leaves nothing and shows no question.
  const unsent = () => !window.dispatchEvent(new Event("beforeunload", {cancelable: true}));
  const csrf = document.querySelector('input[name="csrfmiddlewaretoken"]');
  const LIMIT_MS = 30 * 1000;
  async function check() {
    // One presence beat although hidden, which renews nothing. Only a refusal
    // means that this form is over (the other tab may have loaded this same
    // session's form again): it then ends as after any refused beat.
    const stop = new AbortController(), sent = Date.now();
    const timer = setTimeout(() => {
      console.warn("Stewardship: ended the check after another form opened: no whole answer, " +
        `limit ${LIMIT_MS} ms, elapsed ${Date.now() - sent} ms.`);
      stop.abort();
    }, LIMIT_MS);
    try {
      const response = await fetch("/family/presence", {
        method: "POST", credentials: "same-origin", cache: "no-store", signal: stop.signal,
        headers: {"X-CSRFToken": csrf.value, "Content-Type": "application/x-www-form-urlencoded"},
        body: new URLSearchParams({section:
          document.querySelector("[data-family-session]")?.dataset.presenceSection || "welcome"})
      });
      if (response.status !== 403) return;
      const detail = await response.json().catch(() => null);
      document.dispatchEvent(new CustomEvent("stewardship:family-refused", {detail}));
    } catch {
      // Not known: the form stays, and the next beat in view finds out.
    } finally {
      clearTimeout(timer);
    }
  }
  tabs?.addEventListener("message", ({data}) => {
    if (data === "ask" && unsent()) tabs.postMessage("unsent");
    else if (data === "opened" && csrf && unsent()) check();
  });
  tabs?.postMessage("opened");
  document.addEventListener("stewardship:family-finished", () => {
    tabs?.postMessage("sent");
    const earlier = document.getElementById("family-assisted-earlier");
    if (!earlier) return;
    earlier.hidden = true;
    // What is left is information, as for a Family that had not answered.
    notice.classList.replace("notice-warning", "notice-info");
    const icon = notice.querySelector("use");
    icon.setAttribute("href", icon.getAttribute("href").replace("#i-warning", "#i-info"));
  });
})();
