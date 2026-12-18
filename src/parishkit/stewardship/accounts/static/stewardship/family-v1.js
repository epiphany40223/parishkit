/* One tab-local response. No draft, storage, URL answers or background submits. */
(() => {
  "use strict";
  const root = document.getElementById("family-flow");
  if (!root) return;
  const session = document.querySelector("[data-family-session]");
  const message = document.getElementById("family-flow-message");
  const cancel = document.getElementById("family-cancel");
  const csrf = cancel.querySelector('[name="csrfmiddlewaretoken"]').value;
  // The page's own Cancel and sign out button, below the flow. While an
  // editing page shows, the button row carries Cancel in its middle slot
  // instead (cancelSlot), so this one is hidden then (#1933). Review shows
  // it as a quiet link at the end of its content (#3087).
  const cancelButton = cancel.querySelector("button");
  // The button row's home: main's last child, after the flow, so the row
  // stays along the bottom of the screen on every page (#2063,
  // stewardship-family-form.css).
  // A page from before that change has none; the row then joins the flow.
  const actions = document.getElementById("family-actions") || root;
  const testing = root.dataset.testing === "true";
  // The family's icon sprite (parishkit/icons.svg), named by family.html so
  // its static address is the server's.
  const ICONS = root.dataset.icons || "";
  // In a session Open form started the reader is Staff, not the Family.
  const assisted = Boolean(session.querySelector("[data-assisted]"));
  // The parish's phone, for a Submit that keeps failing (#3317), with
  // no-break spaces so it stays on one line. This runs as the page loads, so
  // it uses nothing an old browser may lack: a failure here would leave the
  // page empty, without Try again (#466).
  const parishPhone = (root.dataset.parishPhone || "").replace(/ /g, "\u00a0");
  function submitFailed(text) {
    // A Submit that did not go through: what happened, then whom to tell
    // when trying again does not help (UI-R-025: a warning).
    say(text + " " + (assisted ? "If it keeps happening, tell an Administrator." :
      "If it keeps happening, " + (parishPhone ?
        `call the parish office at ${parishPhone}.` : "contact the parish office.")), "warning");
    showMessage();
  }
  function showMessage() {
    // The message is at the top of the page and Submit at its foot, so it
    // takes focus, as a validation refusal's does (fieldErrors), and is
    // never left out of sight.
    message.focus({preventScroll: true});
    // Safari does not scroll to it on focus alone.
    message.scrollIntoView({block: "nearest"});
  }
  // The screen's h1 (family.html) while no page of the form is drawn
  // (#2648): every drawn screen brings its own h1 (frame() hides this one);
  // the session-ended, load-failure and maintenance screens show it, each
  // with its own words (data-*-text, #3086), so each screen has one.
  const screenTitle = document.getElementById("family-title");
  // The words of the form's standing notices (the Testing banner and Open
  // form's, #3115): the paragraphs family.html names in its "About this
  // form" region, which it draws only when one shows. The first heading
  // focusTop focuses is described by them (hearNotices); heardBy is that
  // heading until focus leaves it.
  const notices = [...document.querySelectorAll("#family-notices p[id]")].map((words) => words.id);
  let noticesHeard = !notices.length, heardBy = null;
  function showTitle(shown, kind = null) {
    // Show or hide the screen's h1; shown, it has ``kind``'s words (ended,
    // failed or maintenance) and focus, so the reader starts there.
    if (!screenTitle) return;
    screenTitle.hidden = !shown;
    if (!shown) return;
    const words = kind && screenTitle.dataset[kind + "Text"];
    if (words) screenTitle.textContent = words;
    focusTop(screenTitle);
  }
  let form = null, answers = null, initial = null, busy = false, finished = false;
  let accepted = false, submissionAttempted = false;
  let uncertainSubmission = false;
  // Per address: the country shown and both region controls' values, kept
  // outside the answer so a rebuilt form (Review, then Edit) shows the same
  // choice for a blank address and restores the hidden region (#1777).
  let addressDrafts = {};
  let requests = {}, initialRequests = {};
  // Ministry and pledge choices set aside while "cannot participate" or
  // "cannot contribute" is checked, restored when it is unchecked again.
  const setAside = new Map();
  const conflicts = new Map();
  // Per existing Member (#2668): each summary card's answer ("ok" for All
  // correct, "edit" for Change details), by the Member's id for the census
  // card and by id + "-ministry" for the Ministry card (#2998), and whether
  // More name fields is open, kept outside the markup so a rebuilt form
  // draws them the same. The answers are sent beside the form's own (#3319),
  // so a later visit starts with them; More name fields never is.
  const cardChoices = new Map(), moreOpen = new Map();
  // The cards whose answer is an earlier visit's, until they are drawn.
  const earlierChoices = new Set();
  // Per existing Member (#3051): a household answer chosen but not yet
  // confirmed, kept so a rebuilt form draws it the same, and the date of
  // death of an undone "Has passed away", kept so confirming it again
  // brings the date back. Never sent: only the confirming button makes a
  // request.
  const householdPending = new Map(), deathDates = new Map();
  // The languages, by the field's path, whose drop-down is on Another
  // language with nothing typed yet (#3258). The answer is then "", as it
  // is for Not provided, so a rebuilt form needs this to draw it the same and
  // Next still stops on it. Never sent.
  const languageTyping = new Set();
  // The Member whose household answer was just confirmed, so its redrawn
  // line is announced, and how long after the redraw (a live region drawn
  // already filled is silent).
  let householdSaid = null;
  const ANNOUNCE_DELAY = 150;
  // The cards drawn by the last edit(), by their cardChoices key ({choose,
  // paint, validate}), and each existing Member's household question's
  // repaint for a name typed below it (#3051), by member.id.
  const cards = new Map(), renames = new Map();
  // The editor is one form split into pages. `currentPage` names the visible
  // page across rebuilds; `pages` is rebuilt by every edit() call.
  let currentPage = null, pages = [];
  // Pages opened at least once this visit; the step bar shows them as done
  // and lets the Family move freely among them, but never ahead of them.
  const visited = new Set();
  // Said about a step-bar segment the Family has not reached yet (#330).
  const LOCKED_STEP = "Not available yet. Use Next to continue.";

  function pushPage(state, title) {
    // Record a page change for Back/Forward. Browsers throttle history calls
    // (WebKit allows 100 per 10 seconds) and throw beyond that; losing one
    // history entry must never stop the page from rendering.
    try { history.pushState(state, title); } catch { /* throttled: keep going */ }
  }
  function node(tag, text, parent, attributes = {}) {
    const element = document.createElement(tag);
    if (text !== null) element.textContent = text;
    Object.entries(attributes).forEach(([key, value]) => element.setAttribute(key, value));
    const look = familyLook(tag, text, attributes);
    if (look) element.classList.add(...look.split(" "));
    if (parent) parent.append(element);
    return element;
  }
  function familyLook(tag, text, attributes) {
    // The shared family component each control is drawn as (#2648), so the
    // family layer (parishkit.css) styles it and no rule here restyles an
    // element by its tag. A label with words names its field; one built
    // empty wraps its own checkbox or radio (a .check row). A button with a
    // look of its own (a step-bar segment, a toggletip) keeps only that.
    const own = attributes.class || "";
    if (tag === "label") return text === null ? "check" : "label";
    if (tag === "input") return ["checkbox", "radio", "hidden"].includes(attributes.type) ? "" : "input";
    if (tag === "select" || tag === "textarea") return tag;
    if (tag === "button" && (!own || own.split(" ").includes("button-secondary"))) return "btn";
    return "";
  }
  function icon(name, parent, extra = "") {
    // An icon from the family's sprite (#2648): decorative, since the words
    // beside it always carry the meaning (UI-R-022).
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", ("icon " + extra).trim());
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", ICONS + "#i-" + name);
    svg.append(use);
    if (parent) parent.append(svg);
    return svg;
  }
  function familyNotice(kind, text, parent, attributes = {}) {
    // A family notice (info, warning or success) with its icon, whose text
    // is exactly ``text`` (#2681). Returns the notice.
    const box = node("div", null, parent, {...attributes,
      class: ["notice", "notice-" + kind, attributes.class].filter(Boolean).join(" ")});
    icon(kind === "success" ? "ok" : kind, box);
    node("p", text, node("div", null, box, {class: "notice-body"}));
    return box;
  }
  // Said on the Financial page and on Review after a refresh changed the
  // Family's financial records or choices.
  const REFRESHED_FINANCIAL = "Financial records or choices changed. " +
    "Review the updated information before submitting again.";
  // A proposed Member's page and Review panel (#3089).
  const NEW_MEMBER = "New household member — the parish office will add this person after checking.";
  // The one word for a value nobody has given (#3090), and what stands in its
  // place where the parish's records have no such value to read.
  const MISSING = "Not provided", NOT_AVAILABLE = "Not available in parish records";
  const NO_MINISTRY = "Not in any ministry yet", JOIN = "Join a ministry";
  // Any unanswered conflict, beside the buttons (#3089).
  const KEEP = "Make a choice above first.";
  function say(text, kind = null) {
    // The flow's one message, as a family notice: its icon, then the words
    // (and, for refused fields, the list fieldErrors adds). Its text is
    // exactly the words, as before (#2648). Emptied by textContent, which
    // even a browser too old for the form has, so its Try again still shows.
    // A ``kind`` ("warning" for a failed load, #3086) gives the notice its
    // colour and icon (UI-R-022); else it is neutral, with the info icon.
    message.textContent = "";
    message.className = kind ? "notice notice-" + kind : "notice";
    if (text) {
      icon(kind || "info", message);
      node("p", text, node("div", null, message, {class: "notice-body"}));
    }
    message.hidden = !text;
  }
  let dialog = null;
  function ask({title, body = "", yes, no, danger = false, from = null}) {
    // A question before a change the Family may not mean (#2648): the
    // family's native <dialog>, in place of window.confirm, which the
    // Stewardship UI spec drops. Resolves true only for the yes button.
    // Escape, and the safe "no" button (focused first), answer no; focus
    // then returns to the control that asked (``from``: Safari does not
    // focus a clicked button, so the focused element may not be it). One
    // dialog serves every question, outside the form the flow rebuilds.
    if (!dialog) {
      dialog = node("dialog", null, document.body, {class: "dialog family-dialog",
        id: "family-dialog", "aria-labelledby": "family-dialog-title"});
      node("h2", "", node("div", null, dialog, {class: "dialog-header"}), {id: "family-dialog-title"});
      node("p", "", node("div", null, dialog, {class: "dialog-body"}), {id: "family-dialog-body"});
      const footer = node("div", null, dialog, {class: "dialog-footer"});
      node("button", "", footer, {type: "button", autofocus: "", "data-dialog-no": ""});
      node("button", "", footer, {type: "button", class: "btn", "data-dialog-yes": ""});
    }
    const returnTo = from || document.activeElement;
    dialog.querySelector("#family-dialog-title").textContent = title;
    const words = dialog.querySelector("#family-dialog-body");
    words.textContent = body;
    words.parentElement.hidden = !body;
    if (body) dialog.setAttribute("aria-describedby", words.id);
    else dialog.removeAttribute("aria-describedby");
    const keep = dialog.querySelector("[data-dialog-no]");
    keep.textContent = no;
    const confirm = dialog.querySelector("[data-dialog-yes]");
    confirm.textContent = yes;
    confirm.classList.toggle("btn-danger", danger);
    confirm.classList.toggle("btn-primary", !danger);
    return new Promise((resolve) => {
      // Settled as the answer is given (a button, or Escape's cancel), so the
      // caller acts at once; the close event only catches a dialog closed
      // some other way.
      const controller = new AbortController();
      const {signal} = controller;
      const answer = (value) => {
        controller.abort();
        if (dialog.open) dialog.close();
        if (returnTo?.isConnected) returnTo.focus({preventScroll: true});
        resolve(value);
      };
      confirm.addEventListener("click", () => answer(true), {signal});
      keep.addEventListener("click", () => answer(false), {signal});
      dialog.addEventListener("cancel", () => answer(false), {signal});
      dialog.addEventListener("close", () => answer(false), {signal});
      dialog.showModal();
    });
  }
  function block(slot, parent) {
    // Draw the parish's text for one slot; returns it, or null without any.
    if (!form.content[slot]) return null;
    const element = node("div", null, parent, {class: "content-block"});
    // Only the owning server's render_template output is HTML. Every answer,
    // label and error elsewhere in this file is assigned through textContent.
    element.innerHTML = form.content[slot];
    demoteHeadings(element);
    // A page link in parish text (online giving, a hosted file) opens in a
    // new tab: iOS Safari has no beforeunload warning, so following it in
    // this tab would silently discard the Family's unsubmitted answers
    // (#300). Email and phone links (any letter case) open another app, and
    // a link back to this form ({{ family_url }}) must not open a second
    // copy of it, so those stay as they are.
    const pages = "a[href]:not([href^='mailto:' i]):not([href^='tel:' i]):not([href^='#'])";
    element.querySelectorAll(pages).forEach((link) => {
      const target = new URL(link.href, window.location.href);
      if (target.origin === window.location.origin &&
          /^\/(family|access)(\/|$)/.test(target.pathname)) return;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
    });
    return element;
  }
  function opensWithHeading(element) {
    // Whether parish text (block) starts with a heading of its own. A
    // picture or an empty line above the heading doesn't count as words.
    const heading = [...element.querySelectorAll("h2, h3, h4, h5, h6")].find((found) => found.textContent.trim());
    if (!heading) return false;
    const before = document.createRange();
    before.setStart(element, 0);
    before.setEndBefore(heading);
    return !before.toString().trim();
  }
  function demoteHeadings(element) {
    // Parish-written content is drawn under the page's own h1 (#2648), so
    // its headings move down until the highest is an h2, keeping their
    // levels relative to each other (h6 is the floor). Only the drawn copy
    // changes: the stored content is the parish's, as written (#1063).
    const found = [...element.querySelectorAll("h1, h2, h3, h4, h5, h6")];
    if (!found.length) return;
    const shift = 2 - Math.min(...found.map((heading) => Number(heading.tagName[1])));
    if (shift <= 0) return;
    found.forEach((heading) => {
      const level = Math.min(6, Number(heading.tagName[1]) + shift);
      const lower = document.createElement("h" + level);
      [...heading.attributes].forEach((attribute) => lower.setAttribute(attribute.name, attribute.value));
      lower.append(...heading.childNodes);
      heading.replaceWith(lower);
    });
  }
  function calendarDate(value) {
    // A calendar date in the parish date format (date-format-v1.js), as
    // everywhere else on these pages; the raw ISO value only as a fallback.
    return window.ParishDates ? window.ParishDates.date(value) : value;
  }
  function tipLabel(text, id, tip, parent) {
    // A label with an "i" help button beside it: the shared ParishKit
    // toggletip (parishkit/toggletip.js and toggletip.css, #2610), whose
    // markup is its whole interface; its document-level listeners serve a
    // tip drawn at any time. The button sits beside the <label>, not inside
    // it: a label may contain only the one control it names. Its generic
    // name ("More information") is described by the label, so it never
    // becomes a second match for the label's words.
    const row = node("div", null, parent, {class: "tip-line label-row"});
    node("label", text, row, {for: id, id: id + "-label"});
    const button = node("button", null, row, {type: "button", class: "tip-toggle", "data-tip-toggle": "",
      "aria-expanded": "false", "aria-controls": id + "-tip", "aria-label": "More information",
      "aria-describedby": id + "-label"});
    icon("info", button);
    node("span", tip, row, {class: "tip-note", id: id + "-tip", hidden: ""});
    return row;
  }
  function errorLine(parent, id, messages = []) {
    // A field's error line (#2598): the shared look (error colour, weight and
    // a mark, so never colour alone) in a line that always keeps room for the
    // longest of ``messages`` the field can show, however they wrap, so an
    // error coming or going moves nothing. Returns the message element.
    const line = node("div", null, parent, {class: "field-error-line family-error-line"});
    reserveError(line, messages);
    return node("p", "", line, {id, class: "error family-error", hidden: ""});
  }
  function reserveError(line, messages) {
    // An invisible copy of each message sizes the line
    // (stewardship-family-form.css .field-error-size); hidden from assistive
    // technology.
    messages.forEach((text) => {
      line.prepend(node("span", text, null, {class: "field-error-size family-error", "aria-hidden": "true"}));
    });
  }
  function showError(error, text) {
    // Fill or clear one error line's message. A refusal from the server in
    // the same line stands in for the browser's words: the browser's are
    // emptied, not just covered, since a described-by element is read aloud
    // even while hidden (#2598).
    const shown = error.parentElement.querySelector(".family-server-error") ? "" : text;
    error.textContent = shown;
    error.hidden = !shown;
    markLine(error.parentElement);
  }
  function markLine(line) {
    // A Member field's one line holds its error or its status (#2668): while
    // an error shows, the status (Updated, not available, awaiting review)
    // gives way to it in the same reserved room, and comes back after.
    line?.classList.toggle("is-error", Boolean(line.querySelector(".family-error[id]:not([hidden]):not(:empty)")));
  }
  function errorLineOf(input) {
    // The reserved line the control's description names, or null.
    return (input.getAttribute("aria-describedby") || "").split(" ").filter(Boolean)
      .map((id) => document.getElementById(id)?.closest(".family-error-line")).find(Boolean) || null;
  }
  function phoneKey(value) {
    const match = /^(\+?[0-9][0-9 ().-]*|\([0-9][0-9 ().-]*)(?:\s*(?:ext\.?|x|#|;ext=)\s*([0-9]{1,12}))?$/i.exec(value);
    if (!match) return null;
    let digits = match[1].replace(/[^0-9]/g, ""), international = match[1].startsWith("+");
    if (!international && digits.length === 10) { digits = "1" + digits; international = true; }
    else if (!international && digits.length === 11 && digits.startsWith("1")) international = true;
    return digits.length && digits.length <= 15 ? [
      international ? "international" : "national", digits, match[2] || ""] : null;
  }
  // Phone display and comparison come from the shared site-wide helper
  // (phone-v1.js, loaded first by family.html).
  const Phone = window.StewardshipPhone;
  function canonical(value, name) {
    if (value === undefined) return "missing";
    if (value === null || typeof value === "boolean" || typeof value === "number") return JSON.stringify(value);
    if (typeof value === "object") {
      // An address compares without regard to case, as the server does, so
      // retyping one in other capitals is no change (#3257).
      const fold = "postal_code" in value && "line1" in value;
      return JSON.stringify(Object.keys(value).sort().map(
        (key) => [key, fold ? canonical(value[key], key).toLowerCase() : canonical(value[key], key)]));
    }
    const result = value.normalize("NFC").trim();
    if (name === "annual_pledge") return String(moneyCents(result) ?? result);
    if (name.endsWith("_phone")) return JSON.stringify(phoneKey(result) || ["opaque", result]);
    return name === "email" ? result.toLowerCase().split(/[,;]/).map(
      (address) => address.trim()).filter(Boolean).sort().join(",") : result;
  }
  function dirty() {
    if (!answers || !initial) return false;
    if ([...conflicts.entries()].some(([path, conflict]) => conflictApplies(path) && conflict.choice === undefined)) return true;
    return canonical(answers.family, "family") !== canonical(initial.family, "family") ||
      canonical(answers.additional_information, "additional") !==
      canonical(initial.additional_information, "additional") ||
      canonical(requests, "requests") !== canonical(initialRequests, "requests") ||
      canonical(answers.ministries, "ministries") !== canonical(initial.ministries, "ministries") ||
      canonical(answers.financial, "financial") !== canonical(initial.financial, "financial") ||
      answers.cannot_attend !== initial.cannot_attend ||
      canonical(answers.service, "service") !== canonical(initial.service, "service") ||
      canonical(answers.proposed_members, "proposed_members") !== canonical(initial.proposed_members, "proposed_members") ||
      Object.entries(answers.members).some(([id, fields]) =>
        Object.entries(fields).some(([name, value]) => canonical(value, name) !==
          canonical(initial.members[id][name], name)));
  }
  function clear() {
    // A question still open when the screen empties (the session ended, or
    // the page is leaving) closes; its close listener answers "no", and the
    // asking code stops at its guard, since the form is gone.
    if (dialog?.open) dialog.close();
    form = answers = initial = null;
    addressDrafts = {};
    requests = initialRequests = {};
    conflicts.clear();
    cardChoices.clear();
    earlierChoices.clear();
    moreOpen.clear();
    householdPending.clear();
    deathDates.clear();
    languageTyping.clear();
    cards.clear();
    renames.clear();
    // The expired screen empties the form without heading(); drop any height
    // an anchored edit() kept (#384 L5).
    root.style.minHeight = "";
    root.replaceChildren();
    actions.replaceChildren();
  }
  function expired() {
    // The session-ended screen (#3086): the form emptied, its focused h1,
    // and family.html's block, whose notice has the reason
    // family-session-v1.js showed and either the unsent line or, after an
    // uncertain submission, the check-it line.
    if (accepted) return;
    clear();
    finished = true;
    cancel.hidden = true;
    say("");
    const screen = document.getElementById("session-expired");
    screen.querySelector("[data-session-unsent]").hidden = submissionAttempted;
    screen.querySelector("[data-session-uncertain]").hidden = !submissionAttempted;
    screen.dataset.expired = "";
    screen.hidden = false;
    document.getElementById("session-warning").hidden = true;
    showTitle(true, "ended");
  }
  function refusedByServer() {
    // The server refused one of this tab's requests (403): the session has
    // ended, or another sign-in in this browser has taken its place (#3207).
    // family-session-v1.js marks why and announces the end (calling
    // expired() once); expired() then words the screen for this request.
    submissionAttempted = uncertainSubmission;
    document.dispatchEvent(new Event("stewardship:family-refused"));
    expired();
  }
  // Set when the server says an Administrator closed the portal for maintenance.
  let closedForMaintenance = false;
  async function send(path, body) {
    closedForMaintenance = false;
    const response = await fetch(path, {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: {"Content-Type": "application/json", "X-CSRFToken": csrf,
        "Accept": "application/json"}, body: JSON.stringify(body)
    });
    if (response.status === 403) {
      refusedByServer();
      return null;
    }
    if (response.status === 503 && response.headers.get("Content-Type")?.includes("application/json")) {
      // An Administrator closed the Family portal for maintenance. The server
      // refused the request before any view ran, so nothing was saved and a
      // submission is definitely not in doubt; the answers on the page stay.
      const body = await response.json().catch(() => ({}));
      if (body.maintenance) {
        closedForMaintenance = true;
        // Only an earlier, genuinely uncertain Submit may still be in doubt;
        // this refusal must not make a later expiry say "if you just submitted".
        submissionAttempted = uncertainSubmission;
        // Idle sessions end after 60 minutes and take unsubmitted answers
        // with them, so a Family with a form open is asked to stay active.
        const note = typeof body.message === "string" && body.message ? " " + body.message : "";
        say(form ?
          "This site is temporarily closed for maintenance. Nothing was lost: your " +
          "answers on this page are still here. Please keep this page open, click or " +
          "type on it now and then so your session stays active, and try again " +
          "later." + note :
          "This site is temporarily closed for maintenance. Please try again later." + note,
          form ? "warning" : null);
        return null;
      }
      // Any other 503 (e.g. temporarily_unavailable) is a definite refusal.
      // The body has already been read, so return it rather than reading it
      // again, which would throw and be mistaken for an uncertain Submit.
      return body;
    }
    if (!response.headers.get("Content-Type")?.includes("application/json")) {
      throw new Error("Unavailable response");
    }
    return await response.json();
  }
  function accept(next, preserve) {
    const previous = answers, before = initial, previousForm = form;
    const previousFinancial = form?.financial;
    const previousRequests = requests, beforeRequests = initialRequests;
    // A field the form no longer asks for, sent only for a tab loaded before
    // it was retired (#3274; responses/presentation.py), is never drawn or sent.
    if (next.household) next.household.fields = next.household.fields.filter((field) => !field.retired);
    form = next;
    // Financial choices still open survive a refresh (carryFinancial): this
    // tab's value is unchanged while one is open, but the refreshed records
    // now equal the previous form's, so the ordinary merge below would see
    // no competing change and keep this tab's value silently.
    const openFinancial = preserve ? [...conflicts].filter(([path, conflict]) => path.startsWith("financial.") &&
      path !== "financial.removed" && conflict.choice === undefined) : [];
    conflicts.clear();
    answers = {family: Object.fromEntries((next.household?.fields || []).map(
      (field) => [field.name, structuredClone(field.value)])),
      members: {}, proposed_members: {}, additional_information: next.additional_enabled ? next.additional_information : "",
      ministries: next.ministries ? {members: {}, proposed_members: {}} : {},
      cannot_attend: Boolean(next.cannot_attend), service: next.service ? {members: {}, proposed_members: {}} : {}};
    // Choices set aside by a limitation survive a refresh (for Members that
    // still exist); a fresh form starts with none.
    const keptAside = preserve ? new Map(setAside) : new Map();
    setAside.clear();
    if (next.financial) answers.financial = structuredClone(next.financial.answers);
    if (next.ministries) ["members", "proposed_members"].forEach((group) => {
      Object.entries(next.ministries[group]).forEach(([id, entry]) => {
        answers.ministries[group][id] = {join: [...entry.join], ...(group === "members" ? {leave: [...entry.leave]} : {})};
      });
    });
    if (next.service) ["members", "proposed_members"].forEach((group) => {
      Object.entries(next.service[group]).forEach(([id, entry]) => {
        answers.service[group][id] = {cannot_serve: entry.cannot_serve};
      });
    });
    requests = {};
    next.members.forEach((member) => {
      answers.members[member.id] = Object.fromEntries(member.fields.map(
        (field) => [field.name, field.value]));
      requests[member.id] = structuredClone(member.request || null);
    });
    next.proposed_members.forEach((member) => {
      answers.proposed_members[member.id] = Object.fromEntries(member.fields.map(
        (field) => [field.name, field.value]));
    });
    // A fresh form's limitations are part of its baseline, not an edit.
    if (!preserve) enforceLimitations(keptAside, false);
    initial = structuredClone(answers);
    initialRequests = structuredClone(requests);
    if (!preserve) {
      currentPage = "intro";
      // Drop any #fragment so a reload or restore never jumps down the page.
      history.replaceState({familyPage: "intro"}, "", location.pathname + location.search);
    }
    if (preserve && previous && before) {
      (next.household?.fields || []).forEach(({name}) => {
        if (canonical(previous.family[name], name) !== canonical(before.family[name], name)) {
          answers.family[name] = structuredClone(previous.family[name]);
          if (canonical(before.family[name], name) !== canonical(initial.family[name], name) &&
              canonical(previous.family[name], name) !== canonical(initial.family[name], name)) {
            conflicts.set("family." + name, {edited: previous.family[name], refreshed: initial.family[name]});
          }
        }
      });
      // Only actual edits survive. A removed person/field is never rendered or
      // resent; untouched fields adopt the newly admitted effective values.
      Object.entries(answers.members).forEach(([id, fields]) => {
        const ordinaryEdited = previous.members[id] && before.members[id] && Object.keys(fields).some(
          (name) => canonical(previous.members[id][name], name) !== canonical(before.members[id][name], name));
        if (next.household && id in previousRequests && (canonical(previousRequests[id], "request") !== canonical(beforeRequests[id], "request") ||
            (!previousRequests[id] && ordinaryEdited && canonical(beforeRequests[id], "request") !== canonical(initialRequests[id], "request")))) {
          requests[id] = structuredClone(previousRequests[id]);
          if (canonical(beforeRequests[id], "request") !== canonical(initialRequests[id], "request") &&
              canonical(requests[id], "request") !== canonical(initialRequests[id], "request")) {
            conflicts.set("members." + id + ".request", {edited: requests[id], refreshed: initialRequests[id]});
          }
        }
        Object.keys(fields).forEach((name) => {
          if (previous.members[id] && before.members[id] &&
              canonical(previous.members[id][name], name) !==
              canonical(before.members[id][name], name)) {
            fields[name] = previous.members[id][name];
            if (canonical(before.members[id][name], name) !== canonical(initial.members[id][name], name) &&
                canonical(fields[name], name) !== canonical(initial.members[id][name], name)) {
              conflicts.set("members." + id + "." + name,
                {edited: fields[name], refreshed: initial.members[id][name]});
            }
          }
        });
      });
      // A proposed Member is one manual structure request. Merge additions,
      // edits and removals as a unit without reviving a concurrent withdrawal.
      if (next.household) new Set([...Object.keys(previous.proposed_members), ...Object.keys(before.proposed_members)]).forEach((id) => {
        const edited = previous.proposed_members[id], old = before.proposed_members[id];
        const refreshed = initial.proposed_members[id];
        if (canonical(edited, "member") === canonical(old, "member")) return;
        if (edited === undefined) delete answers.proposed_members[id];
        else answers.proposed_members[id] = structuredClone(edited);
        if (canonical(old, "member") !== canonical(refreshed, "member") &&
            canonical(edited, "member") !== canonical(refreshed, "member")) {
          conflicts.set("proposed_members." + id, {edited, refreshed});
        }
      });
      preserveMinistries(previous, before);
      preserveService(previous, before);
      preserveFinancial(previous, before, previousFinancial);
      if (previous.cannot_attend !== before.cannot_attend) answers.cannot_attend = previous.cannot_attend;
      if (next.additional_enabled && canonical(previous.additional_information, "additional") !==
          canonical(before.additional_information, "additional")) {
        answers.additional_information = previous.additional_information;
        if (canonical(before.additional_information, "additional") !== canonical(next.additional_information, "additional") &&
            canonical(previous.additional_information, "additional") !== canonical(next.additional_information, "additional")) {
          conflicts.set("additional", {edited: previous.additional_information, refreshed: next.additional_information});
        }
      }
    }
    if (preserve) enforceLimitations(keptAside, true, before, previousFinancial);
    if (preserve) carryFinancial(openFinancial);
    // A fresh form starts with the card answers of the Family's earlier
    // response (#3319; the server leaves out an All correct whose facts
    // changed since) and More name fields at its default. After a refresh,
    // All correct stands only for a card whose facts did not change
    // meanwhile: it confirmed other ones. For the census card those are the
    // Member's parish values; for the Ministry card (#2998), the Member's
    // Ministries (cardRecord).
    if (!preserve) {
      cardChoices.clear(); moreOpen.clear(); householdPending.clear(); deathDates.clear(); languageTyping.clear();
      earlierChoices.clear();
      [["members", ""], ["ministries", "-ministry"]].forEach(([group, suffix]) => {
        Object.entries(next.card_answers?.[group] || {}).forEach(([id, choice]) => {
          cardChoices.set(id + suffix, choice);
          earlierChoices.add(id + suffix);
        });
      });
    } else cardChoices.forEach((choice, key) => {
      if (choice === "ok" && cardRecord(key, previousForm, before) !== cardRecord(key, form, initial)) cardChoices.delete(key);
    });
    edit();
    // A refreshed form opens on the first page that needs the Family's choice.
    const conflict = preserve ? unresolvedConflict(root) : null;
    if (conflict) showPage(pageOf(conflict));
  }
  function conflictChoice(path, input, parent, apply = null, blank = MISSING) {
    // ``blank`` is how an empty value reads: marital status's is its list's
    // "Unknown", as on the card and Review (#3090).
    const conflict = conflicts.get(path);
    if (!conflict) return;
    // An unresolved conflict holds the field; once chosen, the field's own
    // state stands (a chosen birth-date Unknown keeps the date greyed).
    if (conflict.choice === undefined) input.disabled = true;
    const group = node("fieldset", null, parent, {"data-conflict": path});
    node("legend", "Choose which value to keep before continuing", group);
    [["Use my edit", conflict.edited], ["Use updated records", conflict.refreshed]].forEach(([label, value], index) => {
      const wrapper = node("label", null, group);
      const radio = node("input", null, wrapper, {type: "radio", name: "resolve-" + path});
      radio.checked = conflict.choice === index;
      wrapper.append(document.createTextNode(" " + label + ": " + (value || blank)));
      radio.addEventListener("change", () => {
        input.disabled = false;
        if (apply) apply(value); else input.value = value;
        conflict.choice = index;
        input.dispatchEvent(new Event("input"));
        // Keep both values available while arrows/mouse change the selection.
        // Only the explicit Review action commits the choice and leaves here.
      });
    });
  }
  function focusTop(element) {
    // Show the whole page (the parish and campaign, the Family name and step,
    // the step bar) and still move keyboard/screen-reader focus to the new
    // heading: focusing alone would scroll the heading to the top and hide
    // everything above it. The first heading it focuses also says the
    // standing notices above it, once (hearNotices).
    window.scrollTo(0, 0);
    hearNotices(element);
    element?.focus({preventScroll: true});
  }
  function hearNotices(element) {
    // The notices sit above the form, and focus starts at each page's
    // heading below them, so a screen reader could miss them (#3115,
    // UI-A-001; the parishioner-portal spec, "Testing mode"). The page is
    // one document whose pages swap in place, so "on first load" is the
    // first heading focused after it loads (Welcome, or the screen's own
    // title when the form didn't load): it is described by the notices,
    // before any description of its own, so they are heard once with it.
    // The description goes when the next heading takes focus, so neither a
    // later page nor a return to this one repeats it; a window switch back
    // to the same heading still hears it, which helps. No live region is
    // added: the notices never change while the page is open (each keeps
    // its role="status", which says nothing on load), and a new one would
    // be silent on load in some screen readers and repeated in others.
    forgetNotices();
    if (noticesHeard || !element) return;
    noticesHeard = true;
    const own = (element.getAttribute("aria-describedby") || "").split(" ").filter(Boolean);
    element.setAttribute("aria-describedby", [...notices, ...own].join(" "));
    heardBy = element;
  }
  function forgetNotices() {
    // Take the notices out of the described heading's description, keeping
    // any of its own (Welcome's "last submitted" notice).
    if (!heardBy) return;
    const own = (heardBy.getAttribute("aria-describedby") || "").split(" ")
      .filter((id) => id && !notices.includes(id));
    if (own.length) heardBy.setAttribute("aria-describedby", own.join(" "));
    else heardBy.removeAttribute("aria-describedby");
    heardBy = null;
  }
  function frame(section) {
    // Every screen but the expired one (clear()) starts here, so a
    // height an anchored edit() kept for the form never carries over; edit()
    // re-applies it after this call (#384 L5).
    root.style.minHeight = "";
    root.replaceChildren();
    actions.replaceChildren();
    showTitle(false);
    quietCancel(false);
    session.dataset.presenceSection = section;
  }
  function heading(text, section) {
    // A screen with one subject (Review, Thank you): its h1, focused. The
    // editing pages each carry their own h1 (addPage) instead (#2648).
    frame(section);
    const title = node("h1", text, root, {tabindex: "-1", class: "fam-subject"});
    focusTop(title);
    return title;
  }
  function fieldErrors(errors) {
    edit();
    let first = null;
    say("Please correct the indicated fields, then review your response again.");
    const list = node("ul", null, message.querySelector(".notice-body"));
    Object.entries(errors).forEach(([path, text]) => {
      const match = /^(?:members|proposed_members)\.([0-9a-f-]+)\.([a-z_]+)$/.exec(path);
      const household = /^family\.([a-z_]+)(?:\.([a-z0-9_]+))?$/.exec(path);
      const financial = /^financial\.(annual_pledge|frequency|shares\.([0-9a-f-]+))$/.exec(path);
      const id = match ? "member-" + match[1] + "-" + match[2] :
        household ? "family-" + household[1] + (household[2] ? "-" + household[2] : "") :
        financial ? "financial-" + (financial[2] ? "shares-" + financial[2] : financial[1]) :
        path === "additional_information" ? "additional-information" : null;
      // A missing share method has no single field; point at the first choice.
      let input = id ? document.getElementById(id) :
        path === "financial.shares" ? root.querySelector('input[id^="financial-option-"]') : null;
      // A language the Family did not choose to type ("Which language?" is
      // off and hidden) is answered by its drop-down (#2668).
      if (input?.disabled && document.getElementById(input.id + "-choice")) {
        input = document.getElementById(input.id + "-choice");
      }
      // Otherwise, an error for one Member (members.<id>, proposed_members.<id>,
      // or that Member's ministries.* or service.* answers) belongs to their section.
      const owner = input ? null :
        /^(?:(?:ministries|service)\.)?(?:members|proposed_members)\.([0-9a-f-]+)(?:\.|$)/.exec(path);
      const section = owner ? document.getElementById("member-section-" + owner[1]) : null;
      const item = node("li", null, list);
      if (input) {
        first ||= input;
        // A refused field is shown, never left inside a closed disclosure or
        // a card's hidden details (#2668).
        reveal(input);
        input.setCustomValidity(text);
        input.setAttribute("aria-invalid", "true");
        const errorId = input.id + "-error";
        // A group (the household question's fieldset) is named by its
        // legend or, since #3051, the panel heading it is labelled by, and
        // its checked radio (else its first) takes focus.
        const group = input.matches("fieldset");
        const label = group ? input.querySelector(":scope > legend") ||
          document.getElementById(input.getAttribute("aria-labelledby") || "") :
          document.querySelector('label[for="' + input.id + '"]');
        const link = node("a", (shownText(label) || "Field") + ": " + text, item, {href: "#" + input.id});
        link.addEventListener("click", (event) => {
          // Look the field up again: an address region's id moves to the
          // control for the country now chosen (#1777).
          const target = document.getElementById(input.id) || input;
          event.preventDefault(); showPage(pageOf(target), {focus: false});
          reveal(group ? target.querySelector("input:checked") || target.querySelector("input") : target).focus();
        });
        // The server's words take the field's own error line, in place of
        // the browser's, or a new line under a field that has none. The line
        // keeps their room once they go, so typing moves nothing (#2598).
        let line = errorLineOf(input);
        if (!line) input.after(line = node("div", null, null, {class: "field-error-line family-error-line"}));
        reserveError(line, [text]);
        const error = node("p", text, null, {id: errorId, class: "error family-error family-server-error"});
        line.append(error);
        const own = line.querySelector(".family-error[id]:not(.family-server-error)");
        if (own) showError(own, "");
        markLine(line);
        input.setAttribute("aria-describedby", [input.getAttribute("aria-describedby"), errorId].filter(Boolean).join(" "));
        // Before the field's own checks of the same keystroke (capture), so
        // a message of theirs is not emptied for a refusal already gone.
        input.addEventListener("input", () => {
          input.setCustomValidity(""); error.remove(); markLine(line);
          input.setAttribute("aria-describedby", input.getAttribute("aria-describedby").split(" ").filter(
            (reference) => reference !== errorId).join(" "));
        }, {once: true, capture: true});
      } else if (section) {
        // A Member's whole-record, Ministry or "cannot participate" error has no single
        // field (#384 L2): name the Member and link to their section. No
        // custom validity is set on the section, which would keep the form
        // invalid until some field in it was typed in. A Ministry or
        // "cannot participate" refusal also shows the Ministry choices it
        // is about: the Ministry card's Change details (#2998).
        if (/^(?:ministries|service)\./.test(path)) cards.get(owner[1] + "-ministry")?.choose("edit");
        first ||= section;
        // The message also sits at the top of the section, which names it,
        // so focus on the section reads the error too. Its line keeps the
        // words' room once they go, so the correction moves nothing (#2598).
        // A section has one such line, sized by all its words.
        const errorId = section.id + "-error";
        let error = document.getElementById(errorId);
        let line = document.getElementById(errorId + "-line");
        if (!line) {
          line = node("div", null, null, {id: errorId + "-line", class: "field-error-line family-error-line"});
          section.insertBefore(line, section.firstChild.nextSibling);
        }
        error ||= node("p", "", line, {id: errorId, class: "error family-error"});
        showError(error, [error.textContent, text].filter(Boolean).join(" "));
        line.querySelectorAll(".field-error-size").forEach((size) => size.remove());
        reserveError(line, [error.textContent]);
        section.setAttribute("aria-describedby", [...new Set([...(section.getAttribute("aria-describedby") || "")
          .split(" ").filter(Boolean), errorId])].join(" "));
        // Any change in the section is the Family's correction: drop the line.
        const resolved = () => {
          error.remove();
          const rest = (section.getAttribute("aria-describedby") || "").split(" ").filter((id) => id && id !== errorId);
          if (rest.length) section.setAttribute("aria-describedby", rest.join(" "));
          else section.removeAttribute("aria-describedby");
        };
        ["input", "change"].forEach((type) => section.addEventListener(type, resolved, {once: true}));
        const link = node("a", sectionName(section) + ": " + text, item, {href: "#" + section.id});
        link.addEventListener("click", (event) => {
          event.preventDefault(); showPage(pageOf(section), {focus: false}); section.focus();
        });
      } else item.textContent = text;
    });
    if (first) showPage(pageOf(first), {focus: false});
    reveal(first);
    message.focus();
  }
  function familyTitle() {
    // The Family's surname is the clearest confirmation that the right
    // household is open; ParishSoft's mailing name may be one person's name.
    return form.family.lastName ? "The " + form.family.lastName + " Family" :
      form.family.mailingName || "Your Family";
  }
  function recordFacts(list, draw) {
    // The parish record's envelope number and any registration date (#3260,
    // #3306), first on Family information's card and on Review: facts with
    // no field. ``draw`` adds one fact to ``list``.
    draw(list, "Envelope number", String(form.family.envelopeNumber ?? MISSING));
    const registered = form.family.registration_date;
    if (registered) draw(list, "Registration date", calendarDate(registered));
  }
  function submittedBanner(parent) {
    // A returning Family learns when they last submitted and that submitting
    // again is fine: the most recent submission is the one the parish uses.
    // The time is this browser's (#2681: every date and time shows in the
    // browser's own time zone), from the instant the form carries; the
    // server's campaign-zone words stand in when it is missing or unreadable.
    if (!form.last_submitted_display) return null;
    const at = new Date(form.last_submitted_at || "");
    const when = window.ParishDates && !Number.isNaN(at.getTime()) ?
      window.ParishDates.instant(at) : form.last_submitted_display;
    return familyNotice("info", "You last submitted your renewal on " + when +
      ". You can review, change and submit again as many times as you like; " +
      "your most recent submission is the one we use.", parent,
    {class: "family-submitted", role: "status", id: "family-last-submitted"});
  }
  function paintTrack(activeKey) {
    // One segment per step, like the setup wizard's track. Each segment is a
    // real button (keyboard and tap), named by its step; the visible tooltip
    // repeats "Step N of M: title" on hover and keyboard focus.
    //
    // Every Family, first-time or returning, goes through every page with Next
    // before Review (#330). So a segment opens only up to the furthest page
    // reached, and "Review and submit" only once every page is visited. Later
    // segments stay focusable (so their tooltip still shows on focus) but are
    // aria-disabled and described as unavailable. Activating one only says so
    // beside the navigation buttons: a phone tap neither focuses nor hovers,
    // so without that note the tap would seem to do nothing. The next page
    // change clears it (showPage).
    const list = root.querySelector("[data-family-track]");
    if (!list) return;
    list.replaceChildren();
    const total = pages.length + 1;
    // A very large household (dozens of Members) would overflow a phone if
    // every segment kept its gap; dense bars draw segments edge to edge.
    list.classList.toggle("family-track-dense", total > 24);
    const steps = [...pages.map((page) => ({key: page.key, title: page.title})),
      {key: "review", title: "Review and submit"}];
    const reached = pages.findLastIndex((page) => visited.has(page.key));
    const everyPage = pages.every((page) => visited.has(page.key));
    steps.forEach((step, index) => {
      const item = node("li", null, list);
      const state = step.key === activeKey ? "current" : visited.has(step.key) ? "done" : "todo";
      const open = step.key === activeKey || (step.key === "review" ? everyPage : index <= reached);
      const attributes = {type: "button", class: "family-track-" + state +
        (index < total / 3 ? " family-tip-start" : index < 2 * total / 3 ? " family-tip-middle" : " family-tip-end"),
        "data-tip": "Step " + (index + 1) + " of " + total + ": " + step.title +
          (open ? "" : ". " + LOCKED_STEP)};
      if (!open) {
        attributes["aria-disabled"] = "true";
        attributes["aria-describedby"] = "family-track-locked";
      }
      // Editing pages are "links"; on the Review page they are "jumps" back
      // into editing, which rebuilds the form first.
      if (step.key === "review") attributes["data-step-review"] = "";
      else attributes[activeKey === "review" ? "data-step-jump" : "data-step-link"] = step.key;
      if (step.key === activeKey) attributes["aria-current"] = "step";
      const button = node("button", null, item, attributes);
      node("span", step.title, button, {class: "visually-hidden"});
      button.addEventListener("click", () => {
        if (busy || finished || step.key === activeKey) return;
        if (!open) return navNote(LOCKED_STEP);
        const editing = Boolean(root.querySelector("[data-page]"));
        if (step.key === "review") {
          // Review validates every page; it opens only when all are complete.
          actions.querySelector("[data-page-review]")?.click();
        } else if (editing) {
          showPage(step.key, {push: true});
        } else {
          currentPage = step.key;
          edit();
          pushPage({familyPage: currentPage}, "");
        }
      });
    });
  }
  function stepHeader(parent) {
    // One quiet context line, "The Bell Family · Step 3 of 9", then the bar
    // (#2648; phones have no hover). The Family's name confirms the right
    // household is open; the page's own subject is its h1, so the step's
    // title is said (the live line reads "Step 3 of 9: Francis Bell") but
    // not shown twice.
    const context = node("p", null, parent, {class: "fam-context"});
    node("strong", familyTitle(), context, {class: "family-name"});
    context.append(document.createTextNode(" · "));
    const step = node("span", "", context, {class: "family-step", "data-family-step": "",
      id: "family-step", "aria-live": "polite"});
    const nav = node("nav", null, parent, {class: "family-track", "aria-label": "Response steps"});
    node("ol", null, nav, {"data-family-track": ""});
    // Describes every not-yet-available segment to assistive technology; the
    // visible tooltip says the same thing.
    node("span", LOCKED_STEP, nav,
      {id: "family-track-locked", hidden: ""});
    return step;
  }
  // For a pasted tab or other control character, which retyping removes. One
  // short line on a phone, without the field's name: nearly every text field
  // keeps room for it, and it almost never shows (#2598).
  const PLAIN_TEXT = "Retype as plain text.";
  function fieldMessages(definition) {
    // What each check of this field says, naming the field (#2598). They only
    // word a refusal: validateField alone decides what is refused. A blank
    // birth date can also be marked unknown, below its field.
    const name = definition.label.toLowerCase(), date = definition.kind === "date";
    const choose = (definition.choices || []).length > 0;
    const one = (/^[aeiou]/.test(name) ? "an " : "a ") + name;
    const messages = {};
    if (definition.required) messages.missing = date ? "Enter " + one + ", or mark it unknown." :
      (choose ? "Choose " : "Enter ") + one + ".";
    if (date) {
      messages.invalid = "Enter a valid " + name + ".";
      messages.future = definition.label + " cannot be in the future.";
    } else messages.plain = choose ? "Choose " + one + "." : PLAIN_TEXT;
    if (definition.name === "email") {
      messages.addresses = "Enter valid email addresses separated by commas.";
      messages.fewer = "Enter fewer email addresses within the displayed length limit.";
    }
    if (definition.kind === "phone") {
      messages.phone = "Enter a complete " + name + " number; include + and country code outside the US.";
    }
    return messages;
  }
  function validateField(input, definition) {
    input.setCustomValidity("");
    const value = input.value.normalize("NFC").trim(), messages = fieldMessages(definition);
    // A half-typed or impossible date (February 31) reads as blank; the
    // browser refuses it, in our words.
    if (messages.invalid && input.validity.badInput) input.setCustomValidity(messages.invalid);
    else if (definition.required && !value) input.setCustomValidity(messages.missing);
    else if (/[\u0000-\u001f\u007f\u0085\u2028\u2029]/.test(value)) {
      input.setCustomValidity(messages.plain || messages.invalid);
    }
    if (definition.name === "email" && value) {
      const probe = document.createElement("input");
      probe.type = "email";
      if (value.split(/[,;]/).some((address) => {
        probe.value = address.trim();
        return !probe.value || !probe.checkValidity();
      })) input.setCustomValidity(messages.addresses);
      const normalized = [...new Set(value.split(/[,;]/).map((address) => address.trim().toLowerCase()))].sort().join(", ");
      if ([...normalized].length > definition.max_length) input.setCustomValidity(messages.fewer);
    }
    if (definition.kind === "date" && !input.readOnly && value && value > form.today) {
      input.setCustomValidity(messages.future);
    }
    if (definition.kind === "phone" && value && !Phone.same(value, definition.value)) {
      // Formatting alone never needs re-validation; a new number must be
      // complete (+ country code outside the US). The server stays authoritative.
      const key = phoneKey(value);
      if (!key || key[0] !== "international" || !/^[1-9][0-9]{1,14}$/.test(key[1])) {
        input.setCustomValidity(messages.phone);
      }
    }
    input.setAttribute("aria-invalid", String(!input.checkValidity()));
    const error = document.getElementById(input.id + "-inline-error");
    if (error) showError(error, input.checkValidity() ? "" : input.validationMessage);
    return input.checkValidity();
  }
  function sectionName(section) {
    // The name of the Member whose "member-section-<id>" this is.
    const id = section.id.slice("member-section-".length);
    const members = allMembers(), index = members.findIndex((member) => String(member.id) === id);
    return index < 0 ? "Household member" : memberName(members[index], index);
  }
  function memberName(member, index) {
    const values = memberValues(member);
    return [values.first_name, values.last_name].filter(Boolean).join(" ") || member.display_name ||
      "Household member " + (index + 1).toLocaleString("en-US");
  }
  function memberValues(member) {
    return (member.proposed ? answers.proposed_members : answers.members)[member.id];
  }
  function initialMember(member) {
    return (member.proposed ? initial.proposed_members : initial.members)[member.id] || {};
  }
  function allMembers() {
    return [...form.members, ...Object.keys(answers.proposed_members).sort().map((id) => ({
      ...(form.proposed_members.find((member) => member.id === id) || {
        id, relationship: "Proposed household member", fields: form.new_member_fields}), proposed: true
    }))];
  }
  // The household question (#3051): the heading of the Member's first panel
  // under Change details, so the panel never reads "Household" twice. The
  // card's Household fact uses the first answer's words exactly.
  const HOUSEHOLD_QUESTION = "Does this person still live in this household?";
  const HOUSEHOLD_ANSWERS = [["current", "Lives in this household"],
    ["moved_household", "Has moved out of this household"], ["deceased_status", "Has passed away"]];
  function householdWords(member, index, value, now) {
    // The household question's words for answer ``value`` while ``now`` is
    // the answer the form holds (#3051): ``line``, what choosing it will do;
    // ``button``, its confirming button's label; and ``stop``, what Next and
    // Review say while it waits for that button. The Member's name is the
    // one the form holds now, never as first drawn. "Including ministries"
    // names the Ministry card that goes, or comes back, with the rest when
    // the Member has one.
    const name = memberName(member, index);
    const ministries = form.ministries && Object.hasOwn(form.ministries.members, member.id) ?
      ", including ministries," : "";
    const back = value === "current";
    const line = back ? "The rest of " + name + "’s page" + ministries + " will come back and be sent." :
      "The parish office will review this" + (value === "moved_household" ? " move" : "") +
      " before updating its records. Nothing else for " + name + " on this page" + ministries + " will be sent.";
    const button = name + (back ? " still lives here" : value === "moved_household" ? " moved out" : " has passed away");
    const keep = HOUSEHOLD_ANSWERS.find(([answer]) => answer === now)[1];
    return {line, button, stop: "Choose “" + button + "” to confirm, or choose " + keep + "."};
  }
  function memberHouseholdPanel(member, index, parent, fields) {
    // A Member's household question (#2668), first under Change details
    // (#3051): three plain answers as radio buttons in a group whose id was
    // the old drop-down's, named by the panel's heading (the panel itself
    // is unnamed, so the question is read once). Every change of answer is
    // confirmed in place, not in a dialog: choosing an answer other than
    // the one the form holds only shows, in room after the radios, a line
    // saying what will happen and a primary button that confirms it (a
    // reviewed, reversible request, so not the danger style; UI-R-020).
    // Arrowing through the radios therefore changes nothing else, also
    // after moved out or died is confirmed. The button makes the request
    // the old dialog made, or drops it ("Lives in this household"), and
    // redraws the page. Choosing the held answer again, or the card's All
    // correct (the returned function), drops a waiting answer. A waiting
    // answer is kept across a rebuild (householdPending), and Next or
    // Review stops on it with its instruction in the line and focus on the
    // button, so it is never silently left out. Returns that drop function.
    const id = "member-" + member.id + "-confirmed";
    const panel = memberPanel(parent, member, "household", HOUSEHOLD_QUESTION, {named: false});
    const choice = node("fieldset", null, panel, {id, class: "household-choice",
      "aria-labelledby": "member-" + member.id + "-household-heading"});
    const request = requests[member.id];
    const now = request?.moved_household ? "moved_household" : request?.deceased_status ? "deceased_status" : "current";
    if (householdPending.get(member.id) === now) householdPending.delete(member.id);
    // Whether Next or Review stopped on the waiting answer: its line then
    // says what to do, until the answer changes.
    let stopped = false;
    const radios = {};
    HOUSEHOLD_ANSWERS.forEach(([value, label]) => {
      const radio = radios[value] = node("input", null, node("label", null, choice),
        {type: "radio", name: id, value, id: id + "-" + value, "data-group-check": "",
          "data-stop-focus": id + "-confirm"});
      radio.checked = value === (householdPending.get(member.id) || now);
      radio.after(" " + label);
      radio.addEventListener("change", () => {
        if (value === now) householdPending.delete(member.id);
        else householdPending.set(member.id, value);
        stopped = false;
        paint();
      });
    });
    // The reserved room (UI-R-011): invisible copies of every wording the
    // line can show, Next's instruction included, share one grid cell with
    // the shown line, so it coming, going or changing moves nothing after
    // it. Beside the card the copies include the button. On a moved out or
    // died Member's page they do not (#3051 review): only the death date
    // follows, which a button appearing after the radios may push down, so
    // the room leaves no blank gap there. The copies hold the name as the
    // page was drawn: following a name edit would move the Name panel below
    // them while it is edited (#2679). Only a name lengthened since then
    // can need one more line, which pushes down what follows the room,
    // never the radios above it.
    const room = node("div", null, panel, {class: "household-confirm"});
    HOUSEHOLD_ANSWERS.forEach(([value]) => {
      if (value === now && now === "current") return;
      const words = householdWords(member, index, value, now);
      const texts = value === now ? [[words.line]] : [[words.line], [words.stop, "error family-error"]];
      texts.forEach(([text, kind]) => {
        const copy = node("div", null, room, {class: "household-confirm-size", "aria-hidden": "true"});
        node("p", text, copy, kind ? {class: kind} : {});
        if (now === "current") node("button", words.button, copy, {type: "button", class: "btn", tabindex: "-1"});
      });
    });
    const shown = node("div", null, room);
    // One polite live region for the words, so arrowing onto an answer
    // says what it will do. The button follows it and is described by it.
    let note = node("p", "", shown, {id: id + "-note", role: "status"});
    const confirm = node("button", "", shown, {type: "button", class: "btn btn-primary",
      id: id + "-confirm", "aria-describedby": id + "-note", hidden: ""});
    confirm.addEventListener("click", () => {
      const value = householdPending.get(member.id);
      if (!value) return;
      householdPending.delete(member.id);
      // A date typed earlier comes back when Has passed away is confirmed again.
      if (request?.deceased_status) deathDates.set(member.id, request.death_date);
      requests[member.id] = value === "current" ? null : {[value]: true, confirmed: true,
        ...(value === "deceased_status" ? {death_date: deathDates.get(member.id) || ""} : {})};
      // The chosen answer stays in view and focused. The card and panels
      // above and below it go or come back, so near the page's top it can
      // move up (#3051). The redrawn line is announced (householdSaid).
      householdSaid = member.id;
      edit(radios[value].id, {anchor: radios[value].id});
    });
    function paint({quiet = false} = {}) {
      // The line for the waiting answer (with its button), else for the
      // confirmed one (no button), else none; while stopped, what to do.
      const pending = householdPending.get(member.id), value = pending || (now === "current" ? "" : now);
      const words = value ? householdWords(member, index, value, now) : null;
      const text = stopped ? words.stop : words?.line || "";
      if (note.textContent !== text && quiet) {
        // A quiet change swaps in a copy filled before it is inserted, which
        // a live region does not announce: the name typed below would
        // otherwise read the line at every keystroke.
        const fresh = note.cloneNode(false);
        fresh.textContent = text;
        note.replaceWith(fresh);
        note = fresh;
      } else if (note.textContent !== text) note.textContent = text;
      note.classList.toggle("error", stopped);
      note.classList.toggle("family-error", stopped);
      confirm.textContent = pending ? words.button : "";
      confirm.hidden = !pending;
      Object.values(radios).forEach((radio) => radio.setCustomValidity(""));
    }
    paint();
    if (householdSaid === member.id) {
      // Just confirmed: the line was drawn filled, which a live region does
      // not announce, so it is filled again a moment later (#3051 review).
      householdSaid = null;
      const text = note.textContent;
      note.textContent = "";
      setTimeout(() => { if (note.isConnected && !note.textContent) note.textContent = text; }, ANNOUNCE_DELAY);
    }
    // The name typed below (the page heading follows it, #2679) also goes
    // into a shown line and button (#3051 review). The field being typed
    // in stays where it is on screen: if that made the room taller, the
    // window scrolls by as much. With no line shown, nothing changes.
    renames.set(member.id, () => {
      const focused = document.activeElement, top = focused?.getBoundingClientRect().top;
      paint({quiet: true});
      if (top !== undefined) window.scrollBy(0, focused.getBoundingClientRect().top - top);
    });
    // Next and Review stop on an answer chosen but not confirmed.
    fields.push(() => {
      const pending = householdPending.get(member.id);
      if (!pending) return true;
      stopped = true;
      // Quiet: the button that takes focus is described by the line.
      paint({quiet: true});
      radios[pending].setCustomValidity(householdWords(member, index, pending, now).stop);
      return false;
    });
    // All correct on the card affirms the Household fact, so it drops a
    // waiting answer and the card stays true (#3051 review).
    const drop = () => {
      if (!householdPending.delete(member.id)) return;
      radios[now].checked = true;
      stopped = false;
      paint();
    };
    if (request?.deceased_status) {
      const deathId = "member-" + member.id + "-death_date";
      tipLabel("Date of death (optional)", deathId, "The parish office checks the date before it " +
        "changes its records.", panel);
      const input = node("input", null, panel, {id: deathId, type: "date", max: form.today,
        "aria-describedby": deathId + "-inline-error"});
      input.value = request.death_date;
      const definition = {name: "death_date", label: "Date of death", kind: "date", required: false};
      errorLine(panel, deathId + "-inline-error", Object.values(fieldMessages(definition)));
      input.addEventListener("input", () => { request.death_date = input.value; input.setCustomValidity(""); });
      const validate = () => validateField(input, definition);
      input.addEventListener("change", validate);
      fields.push(validate);
    }
    return drop;
  }
  function structuralConflicts(editor) {
    // Resolve whole semantic/structure requests explicitly. Values stay in
    // memory and are never serialized to markup, URLs or persistence.
    conflicts.forEach((conflict, path) => {
      const terminal = /^members\.([0-9]+)\.request$/.exec(path);
      const proposed = /^proposed_members\.([0-9a-f-]+)$/.exec(path);
      if ((!terminal && !proposed) || conflict.choice !== undefined) return;
      const group = node("fieldset", null, editor, {"data-conflict": path});
      node("legend", "A household request changed in another response. Choose which to keep.", group);
      [["Keep my household request", conflict.edited], ["Use the updated response", conflict.refreshed]].forEach(([label, value], index) => {
        let summary;
        if (terminal) summary = value?.moved_household ? "No longer in household" : value?.deceased_status ?
          "Passed away, date: " + (value.death_date ? calendarDate(value.death_date) : "not provided") : "Still in household";
        else summary = value ? [value.first_name, value.last_name].filter(Boolean).join(" ") || "Proposed member" : "Remove proposed member";
        const choose = node("button", label + ": " + summary, group, {type: "button"});
        choose.addEventListener("click", () => {
          if (terminal) {
            requests[terminal[1]] = structuredClone(value);
          } else if (value === undefined) delete answers.proposed_members[proposed[1]];
          else answers.proposed_members[proposed[1]] = structuredClone(value);
          // The updated response's blank language is Not provided, not this
          // tab's Another language still to be typed.
          if (proposed && index) languageTyping.delete(path + ".language");
          conflict.choice = index;
          edit();
        });
      });
    });
  }
  function memberEditor(member, index, editor, fields, deferValidation) {
    // ParishSoft's relationship ("Head", "Spouse") is an internal parish
    // designation, so Families don't see it; the fieldset groups the Member's
    // fields for assistive technology without drawing another box.
    const group = node("fieldset", null, editor, {id: "member-section-" + member.id, tabindex: "-1",
      class: "member-section"});
    node("legend", memberName(member, index), group, {class: "visually-hidden"});
    if (member.proposed) {
      node("p", NEW_MEMBER, group, {class: "changed"});
      const remove = node("button", "Remove proposed member", group, {type: "button"});
      remove.addEventListener("click", async () => {
        const removing = await ask({title: "Remove this proposed household member from this response?",
          yes: "Remove", no: "Keep them", danger: true, from: remove});
        // The session may have ended while the question was open (clear()).
        if (finished || !form) return;
        if (removing) { delete answers.proposed_members[member.id]; edit(); }
      });
    }
    // The census fields fall into the family's panels (#2668): the household
    // question first (#3051: it decides whether the rest applies), then
    // Name, About and Contact, then Ministry participation. A Member with a
    // household request shows only the household question (and the death
    // date). An existing Member's panels sit under the summary card, shown
    // by its Change details; Ministry participation is its own card below,
    // built the same way (#2998). A proposed Member has no household
    // question.
    const intro = ministryIntro(member);
    if (form.household) {
      const terminal = !member.proposed && requests[member.id];
      // All correct drops a household answer still waiting for its button.
      let dropWaiting = null;
      const card = member.proposed || terminal ? null : memberCard(member, group,
        (value) => { if (value === "ok") dropWaiting?.(); });
      const holder = card ? card.details : group;
      if (!member.proposed) dropWaiting = memberHouseholdPanel(member, index, holder, fields);
      if (terminal) { ministryEditor(member, group, intro); return; }
      const panels = {};
      panels.name = memberPanel(holder, member, "name", "Name");
      panels.about = memberPanel(holder, member, "about", aboutTitle(member));
      panels.contact = memberPanel(holder, member, "contact", "Contact");
      const byName = new Map(member.fields.map((definition) => [definition.name, definition]));
      let more = null;
      MEMBER_GROUPS.forEach(([key, names]) => names.forEach((name) => {
        const definition = byName.get(name);
        if (!definition) return;
        byName.delete(name);
        if (key === "more") more ||= moreNames(member, panels.name, names.map((other) =>
          member.fields.find((field) => field.name === other)).filter(Boolean), Boolean(card));
        memberField(member, index, definition, key === "more" ? more : panels[key], fields, deferValidation);
      }));
      // A field this list does not name yet still shows, under About.
      byName.forEach((definition) => memberField(member, index, definition, panels.about, fields, deferValidation));
      card?.settle();
    }
    ministryEditor(member, group, intro);
  }
  function ministryIntro(member) {
    // Whether this Member's page carries the parish's Ministry text: the
    // first page with Ministry choices, so never a page whose Member moved
    // out or died (#3051), and no page when none has them.
    return allMembers().find(ministryEligible)?.id === member.id;
  }
  // The Member page's groups (#2668), in the approved mockup's order. "more"
  // is the More name fields disclosure at the end of the Name panel.
  const MEMBER_GROUPS = [
    ["name", ["first_name", "middle_name", "last_name"]],
    ["more", ["prefix", "suffix", "nickname", "maiden_name"]],
    ["about", ["birth_date", "gender", "marital_status", "language"]],
    ["contact", ["email", "mobile_phone", "home_phone", "work_phone"]],
  ];
  function memberPanel(parent, member, key, title, {named = true} = {}) {
    // One of a Member's family panels, named by its h2. An unnamed panel
    // (the household question, #3051) leaves its heading to name the group
    // inside it, so a screen reader reads the question once, not as a
    // region and then a group.
    const id = "member-" + member.id + "-" + key;
    const panel = node("section", null, parent, {class: "panel member-panel", id: id + "-panel",
      ...(named ? {"aria-labelledby": id + "-heading"} : {})});
    node("h2", title, panel, {id: id + "-heading"});
    return panel;
  }
  // What a census card's answers say on its status line (#2668); "fix" is
  // All correct while a field in the hidden panels shows an error. On a
  // page with Ministry participation below the card, the "-ministry"
  // wordings name it before Next, so the line never tells the Family to
  // move on while that part of the page is still theirs to answer (#2997;
  // both shortened on #2998). They are always true, so nothing guesses
  // whether it was answered.
  const CARD_STATUS = {ok: "Marked correct. Choose Next to continue.",
    "ok-ministry": "Marked correct. Ministry participation is next, below.",
    edit: "Change what is different below, then choose Next.",
    "edit-ministry": "Change details below. Ministry participation is next.",
    fix: "A detail above needs a fix. Choose Change details to fix it."};
  // What the Ministry card's answers say (#2998): it is the page's last
  // question, so All correct says Next.
  const MINISTRY_STATUS = {ok: "Marked correct. Choose Next to continue.",
    edit: "Change details below, then choose Next."};
  // The same card for a Member in no Ministry: there is nothing to confirm,
  // so it asks whether to join one (#3090).
  const JOIN_STATUS = {ok: "Not joining one for now. Choose Next to continue.",
    edit: "Choose ministries below, then choose Next."};
  function ministryBelow(member) {
    // Whether an existing Member's page shows Ministry participation under
    // the census card (#2997): the Ministry card, or, for a Member a refresh
    // took off the campaign's Ministry list, its unanswered "no longer
    // available" question (Next stops on that). Both stay fixed until the
    // page is redrawn: answering the question redraws it, as does every
    // change to the form that could add or remove the card.
    if (!form.ministries) return false;
    const conflict = conflicts.get("ministries.members." + member.id);
    return ministryEligible(member) || Boolean(conflict && conflict.choice === undefined);
  }
  // The facts every card lists (the mockup's); any other field is listed
  // when it carries a mark. Short names for the two long labels.
  const CARD_FACTS = ["birth_date", "marital_status", "language", "email", "mobile_phone"];
  const CARD_LABELS = {email: "Email", language: "Language"};
  // Family information's page, and the cardChoices key of its card (#3090).
  const HOUSEHOLD = "household", HOUSEHOLD_TITLE = "Family information";
  const AWAITING = "Your requested change is awaiting parish review.";
  function answerBoxes(parent, name, answers, attributes, changed) {
    // One question's answers as boxes holding their own radio button: the
    // summary cards' All correct and Change details, and each current
    // Ministry's Continue and Stop (#3040), so the two look and behave
    // alike. ``answers`` lists [value, words]; ``attributes`` go on every
    // radio button; ``changed(value, label)`` runs when the Family chooses
    // one. Returns the radio buttons by value.
    const options = node("div", null, parent, {class: "card-options"});
    const radios = {};
    answers.forEach(([value, words]) => {
      const label = node("label", null, options, {class: "card-option"});
      radios[value] = node("input", null, label, {type: "radio", name, value, id: name + "-" + value, ...attributes});
      label.append(" " + words);
      radios[value].addEventListener("change", () => changed(value, label));
    });
    return radios;
  }
  function chooseAnswer(radios, value) {
    // Choose one of answerBoxes' answers; its box takes the chosen look.
    radios[value].checked = true;
    Object.values(radios).forEach((radio) => radio.parentElement.classList.toggle("is-chosen", radio.checked));
  }
  function summaryCard(key, group, {title = "What the parish has", question = "Are these details right?",
    answers: words = ["All correct", "Change details"], status = CARD_STATUS, paint, chosen = null, both = false}) {
    // One summary card (#2668): a panel headed ``title`` listing facts, then
    // ``question`` answered All correct or Change details (or ``answers``,
    // for a question worded otherwise). A Member's census card and Ministry
    // card ("Ministry participation", #2998) and Family information's
    // (#3090) are all this one component, so they look and behave alike.
    // Change details shows ``details`` (filled by the caller) directly after
    // the card, so nothing above moves; All correct hides it again, keeps
    // every edit made meanwhile, and repaints the facts, which then list
    // those edits. One of the two answers is required (#3319); either will
    // do, and neither changes what the fields send.
    // ``status`` holds the wordings this card's status line can show ({ok,
    // edit} and, for details, fix), fixed for the page; ``paint(facts)``
    // fills the facts list and returns whether one shows an error (All
    // correct then says "fix"). ``key`` names the answer in cardChoices and
    // the card's ids ("member-" + key + ...).
    // ``chosen(value, byFamily)`` runs at every answer, before the facts
    // repaint: the Family's own, or one the form gives (a redraw, a refusal).
    // ``both`` shows the details under either answer (the join question,
    // whose Not now keeps the "cannot participate" box, #3090); ``chosen``
    // then hides what belongs to the second answer only.
    // Returns {details, settle}; settle() runs once the details are drawn.
    const id = "member-" + key, unanswered = `Choose ${words.join(" or ")}.`;
    const panel = node("section", null, group, {class: "panel member-card", id: id + "-card",
      "aria-labelledby": id + "-card-heading"});
    node("h2", title, panel, {id: id + "-card-heading"});
    const facts = node("dl", null, panel, {class: "member-facts"});
    const choice = node("fieldset", null, panel, {class: "card-choice"});
    node("legend", question + " (required)", choice);
    const radios = answerBoxes(choice, id + "-card", [["ok", words[0]], ["edit", words[1]]],
      {required: "", "data-group-check": "", "aria-describedby": id + "-card-error"},
      (value, label) => { navNote(""); choose(value, label); });
    radios.edit.setAttribute("aria-controls", id + "-details");
    // The status line keeps room for every wording this card can show
    // (invisible copies in one grid cell), so choosing moves nothing
    // (UI-R-011). Which wordings those are is fixed for the page (#2997).
    const line = node("div", null, choice, {class: "card-status-line"});
    (status.fix ? ["ok", "edit", "fix"] : ["ok", "edit"]).forEach((value) =>
      statusWords(node("p", null, line, {class: "card-status card-status-size", "aria-hidden": "true"}), value));
    const statusLine = node("p", null, null, {id: id + "-card-status", class: "card-status", role: "status"});
    // What Next and Review say when neither answer is chosen (#3319), in the
    // same reserved room: the status line is empty until there is an answer.
    // It is not a live region: the answer that takes focus is described by
    // it, so it is read once.
    reserveError(line, [unanswered]);
    const missing = node("p", "", line, {id: id + "-card-error", class: "error family-error", hidden: ""});
    const details = node("div", null, group, {id: id + "-details", class: "member-details",
      "data-member-details": key});
    function statusWords(element, value) {
      element.replaceChildren();
      if (value === "ok") icon("ok", element);
      if (value) node("span", status[value], element);
    }
    // Whether the facts showed an error when last painted, and the words
    // the status line holds now.
    let errors = false, said = "";
    function say() {
      // Put the words for the answer on the status line (a polite live
      // region, so its text is what is announced), only when they change,
      // so nothing is announced twice.
      const value = cardChoices.get(key) || "";
      const now = value === "ok" && errors && status.fix ? "fix" : value;
      if (now !== said) statusWords(statusLine, said = now);
    }
    function mark(refused) {
      // Show or clear the "choose one" message, and mark the two answers.
      showError(missing, refused ? unanswered : "");
      Object.values(radios).forEach((radio) => {
        radio.setAttribute("aria-invalid", String(refused));
        radio.parentElement.classList.toggle("is-missing", refused);
      });
    }
    function draw() {
      // The facts as the form holds them now.
      facts.replaceChildren();
      errors = paint(facts);
    }
    function refresh() {
      // Repaint the facts, and say so when All correct now stands over an
      // error (a page shown again after a refusal, for example).
      draw();
      say();
    }
    function choose(value, anchor = null) {
      // Show an answer: the chosen option, the details shown or hidden, and
      // its words. ``anchor`` (the option the Family chose) stays where it is
      // on screen while the facts above it redraw and the details below it
      // close; the form keeps its height until the next page (as edit()).
      const top = anchor?.getBoundingClientRect().top;
      // Closing the details must not cap the scroll (the answer stays put),
      // so the form is a window taller until the answer is back in place,
      // then keeps only the height the window's place needs, which leaves no
      // blank page below it. Trimmed even if drawing the answer fails.
      const closing = anchor && !details.hidden;
      if (closing) root.style.minHeight = root.offsetHeight + innerHeight + "px";
      try {
        cardChoices.set(key, value);
        chosen?.(value, Boolean(anchor));
        chooseAnswer(radios, value);
        mark(false);
        details.hidden = value !== "edit" && !(both && value);
        // All correct over a field that shows an error lists that error and
        // says so, rather than "Marked correct" (Next would stop on it anyway).
        // Change details over listed errors repaints too: Family
        // information's card lists them only while its fields are hidden.
        if (value === "ok" || errors) draw();
        say();
        if (anchor) window.scrollBy(0, anchor.getBoundingClientRect().top - top);
      } finally {
        if (closing) fitHeight();
      }
    }
    cards.set(key, {choose, paint: refresh, validate: () => mark(!cardChoices.get(key))});
    return {details, settle({insist = false, open = false} = {}) {
      // The first answer: the Family's earlier one, else Change details while
      // a field needs the Family (a competing-value choice, or a required
      // value the parish record lacks) or ``open`` says that the details
      // hold something to see first, else none, with the details hidden.
      // With ``insist`` (the Ministry card), or when the answer is an
      // earlier visit's (#3319), that need outranks All correct. The status
      // joins the page already filled, so a rebuild says nothing.
      const needed = open || unresolvedConflict(details) || details.querySelector(":is(input, select, textarea):invalid");
      const value = ((insist || earlierChoices.delete(key)) && needed ? "edit" : cardChoices.get(key)) || (needed ? "edit" : "");
      if (value) choose(value);
      else { details.hidden = true; draw(); }
      line.append(statusLine);
    }};
  }
  function memberCard(member, group, chosen) {
    // An existing Member's census card (#2668): what the form holds for
    // them, then "Are these details right?". Change details shows the
    // household question and the Name, About and Contact panels (#3051);
    // All correct lists any edit made meanwhile as Updated
    // (decision 6 on #2420). Every field sends its value either
    // way, so All correct changes no answer. The card lists the usual facts
    // and every other field the form marks (Updated, awaiting review, added
    // by the parish), so a Family never confirms unseen a value that differs
    // from parish records, such as a reviewed form's shown value
    // (review-pipeline spec, "Shown items").
    const id = "member-" + member.id;
    const suffix = ministryBelow(member) ? "-ministry" : "";
    return summaryCard(String(member.id), group, {
      status: {ok: CARD_STATUS["ok" + suffix], edit: CARD_STATUS["edit" + suffix], fix: CARD_STATUS.fix},
      paint: (facts) => memberFacts(member, id, facts), chosen});
  }
  function cardFact(facts, term, text, {kind = "", mark = "", added = false, error = ""} = {}) {
    // One fact of a card, with what the form says about its field: its mark
    // (markOf), "Added by the parish", and an error.
    node("dt", term, facts);
    const fact = node("dd", null, facts), words = node("span", null, fact);
    // A phone number breaks only at its spaces, never inside "555-0100".
    if (kind === "phone") {
      text.split(" ").forEach((part, at) => {
        if (at) words.append(" ");
        node("span", part, words, {class: "nowrap"});
      });
    } else breakable(text, words);
    if (mark === "review") node("span", AWAITING, fact, {class: "card-mark muted"});
    if (mark === "updated") updated(fact);
    if (added) node("span", "Added by the parish", fact, {class: "badge badge-info"});
    if (error) node("span", error, fact, {class: "family-error card-error"});
  }
  function householdFacts(facts) {
    // Family information's facts as its fields hold them now (#3090), as
    // Review lists them, each with its mark. While the panels are hidden
    // (All correct), a fact also lists what its first refused control asks
    // for, shown there yet or not, so All correct never covers one unsaid.
    // While they show, the fields say it by their usual rules, so an
    // address the Family has yet to complete is not called wrong on first
    // view, and nothing here goes stale as they fix it. Returns whether any
    // fact lists an error.
    let errors = false;
    const hidden = document.getElementById("member-" + HOUSEHOLD + "-details").hidden;
    recordFacts(facts, cardFact);
    form.household.fields.forEach((definition) => {
      const {name, added} = definition, value = answers.family[name];
      const error = hidden && document.getElementById("family-" + name + "-panel")
        .querySelector(":is(input, select):invalid")?.validationMessage;
      cardFact(facts, REVIEW_LABELS[name] || definition.label, familyWords(definition, value),
        {mark: markOf(definition, value, initial.family[name]), added, error});
      errors ||= Boolean(error);
    });
    return errors;
  }
  function breakable(text, parent) {
    // Adds ``text``, in which a long email address may break before its @
    // and not inside a word (a 320 px phone's column).
    text.split(/(?=@)/).forEach((part, at) => {
      if (at) node("wbr", null, parent);
      parent.append(part);
    });
  }
  function memberFacts(member, id, facts) {
    // A census card's facts as the fields hold them now, in the page's
    // order: the household answer always first (#3051), in the words of the
    // question's first answer, then every usual fact, every marked field,
    // and every field showing an error, with that error, so All correct
    // never hides one unsaid. Returns whether any fact shows an error.
    let errors = false;
    const byName = new Map(member.fields.map((definition) => [definition.name, definition]));
    const names = MEMBER_GROUPS.flatMap(([, list]) => list);
    member.fields.forEach(({name}) => { if (!names.includes(name)) names.push(name); });
    node("dt", "Household", facts);
    node("dd", HOUSEHOLD_ANSWERS[0][1], facts);
    names.forEach((name) => {
      const definition = byName.get(name), value = memberValues(member)[name];
      const mark = definition && fieldMark(member, definition, value);
      const error = definition && shownError(id + "-" + name);
      if (!definition || (!CARD_FACTS.includes(name) && !mark && !definition.added && !error)) return;
      cardFact(facts, CARD_LABELS[name] || definition.label, memberWords(member, definition, value, true),
        {kind: definition.kind, mark, added: definition.added, error});
      errors ||= Boolean(error);
    });
    return errors;
  }
  function asksToJoin(member) {
    // Whether a Member's Ministry card asks about joining (#3090): no
    // current Ministry to confirm. "Cannot participate" does not change the
    // question: its box shows under either answer (Administrator,
    // 2026-12-17), so ticking it under Not now leaves the answer in place.
    return !ministryCurrent(member).size;
  }
  function ministryCard(member, group, chosen) {
    // An existing Member's Ministry card (#2998), the census card's twin:
    // "Ministry participation" lists the Member's current Ministries in this
    // campaign, then asks "Are these ministries right?". Change details
    // shows the Ministry choices directly after it; All correct hides them,
    // keeps every choice made, and the card lists those choices. A Member
    // in none is asked whether to join one instead (asksToJoin, #3090), and
    // its "cannot participate" box, where the form has one, shows under
    // either answer.
    const join = asksToJoin(member) ? {question: "Would this person like to join a ministry?",
      answers: ["Not now", JOIN], status: JOIN_STATUS, both: Boolean(form.service)} :
      {question: "Are these ministries right?", status: MINISTRY_STATUS};
    return summaryCard(member.id + "-ministry", group, {title: "Ministry participation", ...join,
      paint: (facts) => ministryFacts(member, facts), chosen});
  }
  function ministryFacts(member, facts) {
    // A Ministry card's facts as the choices stand now: the Member's current
    // Ministries in this campaign (a closed one is not listed, so a Member
    // whose only Ministries are closed reads as in none), then
    // "cannot participate", in the checkbox's words, and the Ministries
    // being stopped and those being joined, each marked as differing from
    // parish records. Parish records hold no "cannot participate", so that
    // line has no mark. A Member in none who cannot participate reads only
    // that line, not "Not in any ministry yet" too (#3090). Never an error.
    const choices = ministryChoices(member), unable = Boolean(form.service && serviceEntry(member).cannot_serve);
    const names = (ids) => form.ministries.options.filter((option) => ids.includes(option.id))
      .map((option) => option.name).join(", ");
    const fact = (term, text, marked) => {
      node("dt", term, facts);
      const value = node("dd", null, facts);
      node("span", text, value);
      if (marked) updated(value);
    };
    const current = names([...ministryCurrent(member)]);
    if (current || !unable) fact("Ministries", current || NO_MINISTRY, false);
    if (unable) fact("Limitations", CANNOT_PARTICIPATE, false);
    const stopping = names(choices.leave || []), joining = names(choices.join);
    if (stopping) fact("Stopping", stopping, true);
    if (joining) fact("Joining", joining, true);
    return false;
  }
  function fieldMark(member, definition, value) {
    // A Member field's mark (#2668): "review" while a change the Family
    // asked for awaits the parish, "updated" when its value differs from
    // parish records (never for a proposed Member, who has none), else "".
    return member.proposed && !definition.conflict ? "" : markOf(definition, value, initialMember(member)[definition.name]);
  }
  function markOf(definition, value, original) {
    // The mark of any field, the household's included.
    return definition.conflict ? "review" : differs(definition, value, original) ? "updated" : "";
  }
  function shownError(fieldId) {
    // The error a Member field shows now: a server refusal's, else its own
    // check's (the language's on its drop-down), or "".
    return ["-error", "-inline-error", "-choice-error", "-choice-inline-error"].map((end) =>
      document.getElementById(fieldId + end)).find((line) => line && !line.hidden &&
      line.textContent.trim())?.textContent.trim() || "";
  }
  function aboutTitle(member) {
    // "About Francis", following the first name as it is typed.
    return "About " + firstName(member);
  }
  function firstName(member, unnamed = "this person") {
    return String(memberValues(member).first_name || "").trim() || unnamed;
  }
  function cannotParticipate(member) {
    // The "cannot participate" answer (#3090), on its box,
    // about this one person by first name. A form without census has only
    // the whole name.
    return "Because of physical limitations, " + firstName(member, member.display_name || undefined) +
      " cannot participate in any ministries at this time.";
  }
  function moreNames(member, parent, definitions, withCard) {
    // Prefix, suffix, nickname and maiden name behind one disclosure (#2668).
    // Beside a summary card, which lists every one of them that is marked,
    // it starts closed; without one (a proposed Member) it starts open
    // whenever one of them holds a value, differs from parish records or
    // carries a mark, so nothing the parish holds is hidden. Either way a
    // competing-value choice inside opens it, and so does anything that
    // focuses a field inside (reveal(): Next, Review, a refusal). Once the
    // Family opens or closes it (its summary), or reveal() opens it, a
    // rebuilt form keeps that; an opening by default is not recorded, so it
    // lasts only while its reason does. Returns its body.
    const key = String(member.id);
    const path = (name) => (member.proposed ? "proposed_members." : "members.") + member.id + "." + name;
    const details = node("details", null, parent, {class: "more-names", id: "member-" + member.id + "-more-names",
      "data-member": key});
    const summary = node("summary", null, details);
    icon("chevron-right", summary);
    const words = node("span", "More name fields", summary);
    node("span", "Prefix, suffix, nickname, maiden name", words, {class: "more-names-hint"});
    const choosing = definitions.some((definition) => {
      const conflict = conflicts.get(path(definition.name));
      return conflict && conflict.choice === undefined;
    });
    details.open = choosing || (moreOpen.get(key) ?? (!withCard && definitions.some((definition) => {
      const value = memberValues(member)[definition.name];
      return String(value ?? "").trim() || definition.added || conflicts.has(path(definition.name)) ||
        differs(definition, value, initialMember(member)[definition.name]);
    })));
    // A click (or Enter or Space) on the summary toggles it after this runs.
    summary.addEventListener("click", () => moreOpen.set(key, !details.open));
    return node("div", null, details, {class: "more-names-body"});
  }
  function reveal(element) {
    // Show ``element`` so it can be seen and take focus: open every closed
    // disclosure around it (More name fields) and answer its Member's card
    // Change details. Returns the element.
    const closed = "details:not([open]), [data-member-details][hidden]";
    for (let around = element?.closest(closed); around; around = around.parentElement?.closest(closed)) {
      if (around.tagName === "DETAILS") {
        around.open = true;
        if (around.dataset.member) moreOpen.set(around.dataset.member, true);
      }
      else cards.get(around.dataset.memberDetails)?.choose("edit");
    }
    return element;
  }
  function memberField(member, index, definition, group, fields, deferValidation) {
    // One census field of a Member: its label, control and one shared line
    // under it for its error or its status (#2668, the UI-R-015 exception),
    // plus the birth date's Unknown and the language's "Which language?".
    const id = "member-" + member.id + "-" + definition.name;
    const path = (member.proposed ? "proposed_members." : "members.") + member.id + "." + definition.name;
    const choices = definition.choices || [];
    const labelText = definition.label + (definition.required ? " (required)" : " (optional)");
    let language = null, other = null, statusLine = null;
    if (definition.name === "language") {
      // One language control (#2668): English, Spanish or Another language,
      // which shows "Which language?" directly under it (appearing below the
      // control, it moves nothing above). The answer stays the text box's
      // value (member-<id>-language); it is turned off and hidden, holding
      // the chosen language, unless Another language is chosen. The language
      // is optional (#3258): its blank choice uses the card's words for one.
      node("label", labelText, group, {for: id + "-choice"});
      language = node("select", null, group, {id: id + "-choice",
        "aria-describedby": id + "-choice-inline-error " + id + "-status"});
      [["", MISSING], ["English", "English"], ["Spanish", "Spanish"], ["other", "Another language"]].forEach(
        ([value, label]) => node("option", label, language, {value}));
      language.required = definition.required;
      language.disabled = conflicts.has(path);
      statusLine = errorLine(group, id + "-choice-inline-error", Object.values(fieldMessages(
        {...definition, choices: ["English"]}))).parentElement;
      other = node("div", null, group, {id: id + "-other", class: "language-other"});
    }
    const parent = other || group;
    if (definition.kind === "phone") {
      tipLabel(labelText, id, "Use a US number, or + and the country code for an international " +
        "number. You can add an extension.", parent);
    } else node("label", language ? "Which language? (required)" : labelText, parent, {for: id});
    const input = node(choices.length ? "select" : "input", null, parent, {id,
      autocomplete: "off", "aria-describedby": id + "-inline-error " + id + "-status" +
        (definition.added ? " " + id + "-added" : "")});
    if (choices.length) {
      if (!choices.includes("")) node("option", "Choose an option", input, {value: ""});
      choices.forEach((value) => node("option", value || "Unknown", input, {value}));
      if (definition.value && !choices.includes(definition.value)) {
        node("option", "Current record: " + definition.value, input, {value: definition.value});
      }
    } else {
      input.type = definition.kind === "date" ? "date" : "text";
      input.maxLength = definition.max_length;
    }
    if (definition.kind === "date") input.max = form.today;
    input.required = definition.required;
    if (definition.name === "email") input.inputMode = "email";
    if (definition.kind === "phone") input.inputMode = "tel";
    // Directly under the field. Its status shares this line (the language's
    // shares the drop-down's), so the line keeps room for every message and
    // status the field can show, and neither coming nor going moves anything.
    const line = errorLine(parent, id + "-inline-error", Object.values(fieldMessages({...definition,
      required: definition.required || definition.kind === "date" || Boolean(language)}))).parentElement;
    statusLine ||= line;
    const status = node("p", "", statusLine, {id: id + "-status", class: "muted family-status"});
    reserveError(statusLine, [definition.conflict ? AWAITING : "",
      member.proposed || definition.available ? "" : NOT_AVAILABLE + "."].filter(Boolean));
    addedBadge(definition, id, group);
    if (other) group.append(other);
    let unknown = null;
    if (definition.kind === "date") {
      const label = node("label", null, group);
      unknown = node("input", null, label, {type: "checkbox", id: id + "-unknown"});
      label.append(document.createTextNode(" Birth date is unknown"));
      // Always shown, so ticking the box moves nothing (#1674). It is also
      // the visible reason the greyed birth-date field names.
      // A proposed Member has no recorded date to remove (#3089).
      node("p", "Check this box if you don't know the birth date." + (member.proposed ? "" :
        " The parish office will remove any date it has after checking."), group,
        {id: id + "-unknown-help", class: "muted"});
      unknown.setAttribute("aria-describedby", id + "-unknown-help");
      input.setAttribute("aria-describedby", input.getAttribute("aria-describedby") + " " + id + "-unknown-help");
      unknown.disabled = conflicts.has(path);
      unknown.addEventListener("change", () => {
        input.value = "";
        unknownState();
        input.dispatchEvent(new Event("input"));
        validateField(input, {...definition, required: !unknown.checked});
      });
    }
    // The language drop-down's own check, which also clears a refusal.
    const choiceDefinition = {...definition, choices: ["English"]};
    const validateChoice = () => validateField(language, choiceDefinition);
    if (language) {
      language.addEventListener("change", () => {
        input.value = language.value === "other" ? "" : language.value;
        languageState();
        input.dispatchEvent(new Event("input"));
        validateChoice();
        validate();
        if (language.value === "other") input.focus();
      });
      language.addEventListener("blur", (event) => {
        if (!deferValidation() && !event.relatedTarget?.closest?.(".family-nav")) validateChoice();
      });
    }
    function languageState() {
      // "Which language?" shows, and is required, only for Another language.
      other.hidden = language.value !== "other";
      input.disabled = language.value !== "other";
      input.required = !input.disabled;
    }
    function unknownState() {
      // A ticked Unknown greys the empty birth-date field (disabled, so it
      // is neither typed in nor validated); unticked, it is required again.
      input.disabled = unknown.checked;
      input.required = !unknown.checked;
    }
    function setValue(value) {
      if (unknown) {
        unknown.checked = value === "unknown";
        unknownState();
        input.value = unknown.checked ? "" : value;
      } else input.value = definition.kind === "phone" ? Phone.format(value) : value;
      if (language) {
        // Outer spaces never count, so a record of only spaces is Not provided.
        // A blank is Another language while its text is still to be typed.
        const text = value.trim();
        language.value = ["English", "Spanish"].includes(text) || (!text && !languageTyping.has(path)) ?
          text : "other";
        languageState();
      }
    }
    // A competing choice's "my edit" may be that unfinished language; kept
    // with the choice, so going to the other value and back restores it.
    const competing = language ? conflicts.get(path) : null;
    if (competing) competing.typing ??= languageTyping.has(path);
    setValue(memberValues(member)[definition.name]);
    function update() {
      // A reformatted but unchanged phone keeps the parish record's exact
      // value; a real change is sent as typed and normalized by the server.
      const original = initialMember(member)[definition.name];
      // A newly added person has no record to keep, so only a stored value
      // (never undefined) can replace what was typed.
      const value = unknown?.checked ? "unknown" :
        definition.kind === "phone" && original !== undefined && Phone.same(input.value, original) ?
          original : input.value;
      memberValues(member)[definition.name] = value;
      if (language?.value === "other" && !value.trim()) languageTyping.add(path);
      else if (language) languageTyping.delete(path);
      if (["first_name", "last_name"].includes(definition.name)) {
        retitle("member-" + member.id, memberName(member, index));
        renames.get(member.id)?.();
      }
      const about = document.getElementById("member-" + member.id + "-about-heading");
      if (definition.name === "first_name" && about) about.textContent = aboutTitle(member);
      const unable = document.getElementById("service-" + member.id + "-words");
      if (unable) unable.textContent = cannotParticipate(member);
      // A proposed Member has no parish record, so comparing with one only
      // marks every field (#1675); the empty line keeps its place.
      const mark = fieldMark(member, definition, value);
      status.textContent = mark === "review" ? AWAITING :
        mark || member.proposed || definition.available ? "" : NOT_AVAILABLE + ".";
      if (mark === "updated") updated(status);
    }
    input.addEventListener("input", () => { update(); input.setCustomValidity(""); });
    const validate = () => validateField(input, {...definition, required: input.required});
    // Reformat a recognized phone number once the Family leaves the field.
    if (definition.kind === "phone") input.addEventListener("blur", () => {
      if (Phone.parse(input.value) !== null) input.value = Phone.format(input.value);
    });
    input.addEventListener("blur", (event) => {
      // Revealing an error during a button's mousedown can move that button
      // before mouseup, swallowing the click. Review validates after click.
      if (!deferValidation() && !event.relatedTarget?.closest?.(".family-nav")) validate();
    });
    if (input.tagName === "SELECT") input.addEventListener("change", validate);
    update();
    if (language) fields.push(validateChoice);
    fields.push(validate);
    conflictChoice(path, input, group, (value) => {
      if (competing?.typing && !value.trim()) languageTyping.add(path);
      setValue(value);
      if (unknown) unknown.disabled = false;
      if (language) language.disabled = false;
    }, choices.includes("") ? "Unknown" : MISSING);
    // The error that choosing Another language showed is drawn again, so the
    // Member's card never says "Marked correct" over it.
    if (languageTyping.has(path) && !input.disabled) validate();
  }
  function ministryChoices(member) {
    const group = member.proposed ? "proposed_members" : "members";
    return answers.ministries[group][member.id] ||= member.proposed ? {join: []} : {join: [], leave: []};
  }
  function ministryEligible(member) {
    return Boolean(form.ministries && (member.proposed ||
      (!requests[member.id] && Object.hasOwn(form.ministries.members, member.id))));
  }
  function ministryCurrent(member) {
    return new Set(member.proposed ? [] : form.ministries.members[member.id]?.current || []);
  }
  function ministryRecord(source, baseline, id) {
    // What a Member's Ministry card (#2998) stands for in one form and its
    // baseline: the names of the Member's current Ministries in the
    // campaign, the stored stops and joins, and "cannot participate". A
    // refresh that changes any of them clears that card's All correct.
    const ministries = source?.ministries;
    if (!ministries) return "";
    const names = (ids) => ministries.options.filter((option) => (ids || []).includes(option.id))
      .map((option) => option.name);
    const entry = baseline?.ministries?.members?.[id] || {};
    return JSON.stringify([names(ministries.members[id]?.current), names(entry.join), names(entry.leave),
      Boolean(baseline?.service?.members?.[id]?.cannot_serve)]);
  }
  function cardRecord(key, source, baseline) {
    // What the card ``key`` confirms in one form and its baseline.
    const ministry = /^(.+)-ministry$/.exec(key);
    if (ministry) return ministryRecord(source, baseline, ministry[1]);
    // Family information (#3090) also lists two facts no field holds.
    return key !== HOUSEHOLD ? canonical(baseline?.members[key], "member") : JSON.stringify(
      [source?.family.envelopeNumber, source?.family.registration_date, canonical(baseline?.family, "family")]);
  }
  function preserveMinistries(previous, before) {
    if (!form.ministries) return;
    const offered = new Set(form.ministries.options.map((option) => option.id));
    allMembers().forEach((member) => {
      const group = member.proposed ? "proposed_members" : "members";
      const old = before.ministries[group]?.[member.id] || {};
      const edited = previous.ministries[group]?.[member.id] || {};
      if (!ministryEligible(member)) {
        if (canonical(old, "ministries") !== canonical(edited, "ministries")) {
          conflicts.set("ministries." + group + "." + member.id, {unavailable: true});
        }
        return;
      }
      const current = ministryCurrent(member), choices = ministryChoices(member);
      Object.keys(choices).forEach((action) => {
        const original = new Set(old[action] || []), changed = new Set(edited[action] || []);
        const result = new Set(choices[action]);
        new Set([...original, ...changed]).forEach((id) => {
          if (original.has(id) === changed.has(id)) return;
          const allowed = offered.has(id) && (action === "leave" ? current.has(id) : !current.has(id));
          if (allowed) { if (changed.has(id)) result.add(id); else result.delete(id); }
          else {
            // Do not expose a now-hidden Ministry's old label or a removed
            // Member. Both selection and withdrawal edits need acknowledgement:
            // hidden omission preserves existing intent on the server.
            conflicts.set("ministries." + group + "." + member.id, {unavailable: true});
          }
        });
        choices[action] = [...result].sort((a, b) => a - b);
      });
    });
  }
  function serviceEntry(member) {
    const group = member.proposed ? "proposed_members" : "members";
    return answers.service[group][member.id] ||= {cannot_serve: false};
  }
  function lockMinistries(member) {
    // "Cannot participate": stop every current Ministry and join none,
    // keeping the Family's own choices aside so unchecking restores them.
    // Joins Not now took back (#3090) go aside with them: while the box is
    // checked no answer can bring them back, and unchecking returns them
    // to the card's answer (Join a ministry keeps them, Not now takes them
    // back again), so no join is ever sent beside "cannot participate".
    const choices = ministryChoices(member), key = "ministries." + member.id, notNow = "join." + member.id;
    if (!setAside.has(key)) setAside.set(key, structuredClone(choices));
    const saved = setAside.get(key);
    saved.join = [...new Set([...saved.join, ...(setAside.get(notNow) || [])])].sort((a, b) => a - b);
    setAside.delete(notNow);
    choices.join = [];
    if (!member.proposed) choices.leave = [...ministryCurrent(member)].sort((a, b) => a - b);
  }
  function unlockMinistries(member) {
    const choices = ministryChoices(member), key = "ministries." + member.id;
    const saved = setAside.get(key);
    setAside.delete(key);
    choices.join = saved ? saved.join : [];
    if (!member.proposed) choices.leave = saved ? saved.leave : [];
  }
  function preserveService(previous, before) {
    // Keep this tab's own "cannot participate" edits across a refreshed form:
    // the flag merges against the form this tab started from, so another
    // tab's change to a Member this tab left alone is not overwritten.
    if (!form.service) return;
    allMembers().forEach((member) => {
      if (!ministryEligible(member)) return;
      const group = member.proposed ? "proposed_members" : "members";
      const old = before.service?.[group]?.[member.id] || {cannot_serve: false};
      const edited = previous.service?.[group]?.[member.id];
      if (!edited) return;
      if (edited.cannot_serve !== old.cannot_serve) serviceEntry(member).cannot_serve = edited.cannot_serve;
    });
  }
  function rebaseIds(kept, old, fresh, allowed) {
    // This tab's own additions and removals (kept versus old) applied to the
    // refreshed list, so another tab's changes are not overwritten. Only
    // ids still allowed (as in preserveMinistries) are applied.
    const result = new Set(fresh || []);
    new Set([...(kept || []), ...(old || [])]).forEach((id) => {
      const mine = (kept || []).includes(id), before = (old || []).includes(id);
      if (mine === before || !allowed(id)) return;
      if (mine) result.add(id); else result.delete(id);
    });
    return [...result].sort((a, b) => a - b);
  }
  function rebaseAside(member, kept, before) {
    // A set-aside kept across a refresh holds this tab's choices from before
    // the lock. It matters only while the Member is still locked: if another
    // tab unlocked them, it is dropped so a later lock captures the current
    // choices. If the refreshed form itself is locked, its stored choices are
    // the lock's (all stopped), so the set-aside is kept as is.
    // Otherwise only this tab's own changes, against the form it started
    // from, are applied on top of the refreshed choices, as preserveMinistries
    // and preserveService do for visible choices.
    const group = member.proposed ? "proposed_members" : "members";
    const key = "ministries." + member.id;
    if (!serviceEntry(member).cannot_serve) return;
    const freshLocked = Boolean(form.service?.[group]?.[member.id]?.cannot_serve);
    if (kept.has(key)) {
      const mine = kept.get(key), old = before?.ministries?.[group]?.[member.id];
      const fresh = form.ministries?.[group]?.[member.id];
      const offered = new Set((form.ministries?.options || []).map((option) => option.id));
      const current = ministryCurrent(member);
      setAside.set(key, freshLocked || !old || !fresh ? mine : {
        join: rebaseIds(mine.join, old.join, fresh.join, (id) => offered.has(id) && !current.has(id)),
        ...(member.proposed ? {} : {leave: rebaseIds(mine.leave, old.leave, fresh.leave,
          (id) => offered.has(id) && current.has(id))})});
    }
  }
  function enforceLimitations(kept, preserve, before = null, previousForm = null) {
    // After every merge, a "cannot participate" Member stops every current
    // Ministry and joins none, and "cannot contribute" leaves no pledge, even
    // when another tab set the limitation while this one had other edits.
    // Set-aside choices restore on uncheck: kept ones from before a refresh,
    // else this tab's merged choices, or nothing for a freshly loaded form.
    allMembers().forEach((member) => {
      if (!form.service || !ministryEligible(member)) return;
      const key = "ministries." + member.id;
      rebaseAside(member, kept, before);
      if (!serviceEntry(member).cannot_serve) return;
      if (!preserve && !setAside.has(key)) setAside.set(key, member.proposed ? {join: []} : {join: [], leave: []});
      lockMinistries(member);
    });
    if (!form.financial || !answers.financial) return;
    // A kept-aside pledge belongs to a checked "cannot contribute" only. When
    // the merged answer no longer has it checked (another device unchecked
    // it), the visible pledge preserveFinancial merged is the Family's, with
    // its own choices, and the old aside copy is dropped (#778 review).
    if (kept.has("financial") && answers.financial.cannot_give) {
      setAside.set("financial", before ? rebaseFinancial(kept.get("financial"), before, previousForm) : kept.get("financial"));
    }
    if (answers.financial.cannot_give) {
      if (!setAside.has("financial")) setAside.set("financial", {annual_pledge: preserve ? answers.financial.annual_pledge : "",
        frequency: preserve ? answers.financial.frequency : "", shares: preserve ? {...answers.financial.shares} : {}});
      Object.assign(answers.financial, {annual_pledge: "", frequency: "", shares: {}});
    }
  }
  function rebaseFinancial(saved, before, previousForm) {
    // The pledge "cannot contribute" set aside meets a refreshed form the way
    // visible answers do in preserveFinancial (#784): a value this tab never
    // changed takes the refreshed record, and one both this tab and another
    // device changed becomes a changed-record choice. The choice is hidden
    // (and skipped by Next and Review) while the box stays checked, and is
    // shown with the restored pledge when it is unchecked. The conflicts
    // preserveFinancial recorded for the emptied, hidden fields compare
    // nothing the Family entered, so they are replaced.
    if (!before.financial || !initial.financial) return saved;
    const result = structuredClone(saved), offered = form.financial.options.map((option) => option.id);
    const rebase = (path, kind, mine, old, fresh, set) => {
      conflicts.delete(path);
      if (canonical(mine, kind) === canonical(old, kind)) set(fresh);
      else if (canonical(old, kind) !== canonical(fresh, kind) && canonical(mine, kind) !== canonical(fresh, kind)) {
        conflicts.set(path, {edited: mine, refreshed: fresh});
      }
    };
    for (const key of ["annual_pledge", "frequency"]) {
      rebase("financial." + key, key, saved[key], before.financial[key], initial.financial[key],
        (value) => { result[key] = value; });
    }
    const setShare = (id) => (value) => {
      if (value === undefined) delete result.shares[id]; else result.shares[id] = value;
    };
    offered.forEach((id) => {
      rebase("financial.shares." + id, "share", saved.shares[id], before.financial.shares[id],
        initial.financial.shares[id], setShare(id));
    });
    // A method no longer offered takes the refreshed record when this tab
    // never touched it; one it changed stays for the removed-method choice,
    // which names it from the previous form's options, as preserveFinancial
    // does for a visible one.
    new Set([...Object.keys(saved.shares), ...Object.keys(before.financial.shares)]).forEach((id) => {
      if (offered.includes(id)) return;
      if (canonical(saved.shares[id], "share") === canonical(before.financial.shares[id], "share")) {
        setShare(id)(initial.financial.shares[id]);
        return;
      }
      const oldOption = previousForm && [...previousForm.options, ...previousForm.unavailable_options]
        .find((option) => option.id === id);
      if (oldOption && !form.financial.unavailable_options.some((option) => option.id === id)) {
        form.financial.unavailable_options.push(structuredClone(oldOption));
      }
    });
    // Another device's zero pledge would hide the frequency or way to give
    // this tab changed in the set-aside pledge: ask on the amount, as
    // preserveFinancial does for visible answers (#778 review walks).
    const positive = (value) => (moneyCents(value ?? "") ?? 0) > 0;
    if (!conflicts.has("financial.annual_pledge") && positive(saved.annual_pledge) &&
        canonical(saved.annual_pledge, "annual_pledge") === canonical(before.financial.annual_pledge, "annual_pledge") &&
        !positive(initial.financial.annual_pledge) &&
        (canonical(saved.frequency, "frequency") !== canonical(before.financial.frequency, "frequency") ||
         canonical(saved.shares, "shares") !== canonical(before.financial.shares, "shares"))) {
      conflicts.set("financial.annual_pledge", {edited: saved.annual_pledge, refreshed: initial.financial.annual_pledge});
    }
    return result;
  }
  function carryFinancial(open) {
    // Re-ask each financial choice that was still open before this refresh
    // (#778 review): this tab's value (``edited``, which it could not change
    // while the choice was open or hidden) against the newly refreshed
    // record, unless they now agree. Two refreshes in a row could otherwise
    // send a hidden 20 over another device's 30 without a choice.
    if (!form.financial || !initial.financial) return;
    open.forEach(([path, conflict]) => {
      if (conflicts.has(path)) return;
      const key = path.slice("financial.".length);
      const share = key.startsWith("shares.") ? key.slice("shares.".length) : null;
      const fresh = share ? initial.financial.shares[share] : initial.financial[key];
      const kind = share ? "share" : key;
      const same = key === "cannot_give" ? Boolean(conflict.edited) === Boolean(fresh) :
        canonical(conflict.edited, kind) === canonical(fresh, kind);
      // Everything else the choice carries (the pledge "Use my edit" restores)
      // goes with it.
      if (!same) conflicts.set(path, {...conflict, refreshed: fresh, choice: undefined});
    });
  }
  function limitationEditor(member, parent) {
    // "Cannot participate", inside the Ministry panel under its heading and
    // above the Ministry choices it locks.
    if (!form.service) return;
    const entry = serviceEntry(member), prefix = "service-" + member.id;
    const lockId = prefix + "-cannot-serve";
    const wrapper = node("label", null, parent, {for: lockId, class: "limitation"});
    const lock = node("input", null, wrapper, {type: "checkbox", id: lockId});
    // edit() rebuilds the page, so a live region would be new and silent.
    // Instead the checkbox (focus returns to it) is described by the note.
    if (entry.cannot_serve) lock.setAttribute("aria-describedby", lockId + "-note");
    lock.checked = entry.cannot_serve;
    // Its words follow the first name as it is typed (memberField).
    node("span", cannotParticipate(member), wrapper, {id: prefix + "-words"});
    lock.addEventListener("change", () => {
      entry.cannot_serve = lock.checked;
      if (lock.checked) lockMinistries(member); else unlockMinistries(member);
      // Unticked under Not now (#3090): the joins it brings back, Not now's
      // own among them (lockMinistries), wait for Join a ministry again, so
      // none is sent that the card denies.
      const choices = ministryChoices(member);
      if (!lock.checked && cardChoices.get(member.id + "-ministry") === "ok" && asksToJoin(member) &&
        choices.join.length) {
        setAside.set("join." + member.id, choices.join);
        choices.join = [];
      }
      edit(lockId, {anchor: lockId});
    });
  }
  function ministryEditor(member, parent, intro) {
    // ``intro`` (the first page with Ministry choices, ministryIntro) draws
    // the parish's Ministry text first, just above the card it describes,
    // once in the whole form. It used to open the first Member's page and
    // pushed the summary card's answers below a phone's first screen (#292;
    // option (a), Administrator, 2026-12-05, on #2680). A Member without
    // Ministry choices (moved out or died) never shows it (#3051).
    if (!form.ministries) return;
    const path = "ministries." + (member.proposed ? "proposed_members." : "members.") + member.id;
    const conflict = conflicts.get(path);
    if (!ministryEligible(member)) {
      if (conflict && conflict.choice === undefined) {
        const group = node("fieldset", null, parent, {"data-conflict": path});
        node("legend", "Ministry choices for this member are no longer available.", group);
        node("button", "Discard unavailable Ministry edits", group, {type: "button"}).addEventListener("click", () => {
          conflict.choice = 0; edit();
        });
      }
      return;
    }
    if (intro) block("ministry", parent);
    // An existing Member's choices sit behind the Ministry card's Change
    // details (#2998); a proposed Member, who has no parish record to
    // summarize, keeps the open panel. The leader-contact notice that used
    // to open the panel is gone (Administrator, 2026-12-10, on #2998): the
    // leader contact rule itself (#1591) is unchanged.
    const card = member.proposed ? null : ministryCard(member, parent, answered);
    const panel = node("section", null, card ? card.details : parent, {class: "panel ministry-panel"});
    // Under Not now only the "cannot participate" box shows (#3090): the
    // heading and the choices belong to Join a ministry, which reveal()
    // chooses for anything that must show inside them (data-member-details).
    const joinOnly = card ? {"data-member-details": member.id + "-ministry"} : {};
    const heading = node("h2", card ? "Ministry choices" : "Ministry participation", panel, joinOnly);
    limitationEditor(member, panel);
    const choices = ministryChoices(member), current = ministryCurrent(member);
    const locked = Boolean(form.service && serviceEntry(member).cannot_serve);
    // Read with the "cannot participate" checkbox through aria-describedby.
    if (locked) node("p", (current.size ? "Every current ministry will stop, and no" : "No") +
      " new ministry will be joined, because of the choice above.", panel, {class: "changed", id: "service-" + member.id + "-cannot-serve-note"});
    // Locked choices stay visible and readable (not inert): each row is a
    // disabled fieldset, and the join disclosure cannot be opened. The
    // server enforces the same rule.
    const choicesBox = node("div", null, panel, {class: "ministry-choices" + (locked ? " is-locked" : ""), ...joinOnly});
    // What Not now hides: the notice below points at the choices, so it goes
    // with them (#3090 review).
    const joinParts = [heading, choicesBox];
    if (conflict && conflict.choice === undefined) {
      const notice = node("div", null, panel, {"data-conflict": path, ...joinOnly});
      joinParts.push(notice);
      node("p", "Some of your edited Ministry choices are no longer available. Review the current choices below.", notice);
      const acknowledge = node("button", "Discard unavailable choices and use the current list", notice, {type: "button"});
      acknowledge.addEventListener("click", () => { conflict.choice = 0; edit(); });
    }
    function toggle(action, id, selected) {
      const next = new Set(choices[action]);
      if (selected) next.add(id); else next.delete(id);
      choices[action] = [...next].sort((a, b) => a - b);
    }
    // Current Ministries: each row states the choice once, as the cards'
    // own answer boxes (#3040): Continue, the default, or Stop. The words
    // are short because the row names the Ministry, for screen readers too:
    // the group is labelled by it, not by a legend, which WebKit always
    // gives a line of its own.
    // No visible heading (#292): the rows speak for themselves on a phone, but
    // screen readers still get a named heading for the list.
    const currentOptions = form.ministries.options.filter((option) => current.has(option.id));
    if (currentOptions.length) node("h3", "Current ministries", choicesBox, {class: "visually-hidden"});
    // The card has just said so, where there is one.
    else if (!card) node("p", NO_MINISTRY + ".", choicesBox);
    currentOptions.forEach((option) => {
      const id = "ministry-" + member.id + "-" + option.id;
      const row = node("fieldset", null, choicesBox, {class: "ministry-row", "aria-labelledby": id + "-name"});
      row.disabled = locked;
      node("span", option.name, row, {id: id + "-name", class: "ministry-name"});
      const radios = answerBoxes(row, id,
        [["continue", "Continue"], ["leave", "Stop"]], {}, (value) => {
          toggle("leave", option.id, value === "leave");
          show(value);
        });
      function show(value) {
        // Stopping is a notable change, shown in the attention (amber)
        // colour rather than the accent used for additions.
        chooseAnswer(radios, value);
        row.classList.toggle("stopping", value === "leave");
      }
      show(choices.leave.includes(option.id) ? "leave" : "continue");
    });
    const details = node("details", null, choicesBox, {class: "ministry-join"});
    // "Join more ministries" on every device (#2668).
    const summary = node("summary", null, details);
    icon("plus", summary);
    summary.append(current.size ? "Join more ministries" : JOIN);
    if (locked) {
      // A <summary> cannot be disabled natively: mark it disabled for
      // assistive technology, take it out of the tab order, and refuse to open.
      summary.setAttribute("aria-disabled", "true");
      summary.setAttribute("tabindex", "-1");
      summary.addEventListener("click", (event) => event.preventDefault());
    }
    let render = null;
    const joining = node("div", null, panel, {class: "changed ministry-joining", "aria-live": "polite"});
    const showJoining = () => {
      const names = form.ministries.options.filter((option) => choices.join.includes(option.id)).map((option) => option.name);
      joining.replaceChildren();
      if (names.length) nameList("Joining:", names, joining);
      joining.hidden = !names.length;
    };
    const populate = () => {
      if (render) return;
      const searchId = "ministry-search-" + member.id;
      node("label", "Search ministries", details, {for: searchId});
      const search = node("input", null, details, {id: searchId, type: "search", autocomplete: "off"});
      const list = node("div", null, details, {role: "group", "aria-label": "Ministries you can join"});
      render = () => {
        list.replaceChildren();
        const query = search.value.normalize("NFC").trim().toLocaleLowerCase("en-US");
        const options = form.ministries.options.filter((option) => !current.has(option.id) &&
          option.name.toLocaleLowerCase("en-US").includes(query));
        options.forEach((option) => {
          const label = node("label", null, list);
          const input = node("input", null, label, {type: "checkbox", id: "ministry-" + member.id + "-join-" + option.id});
          input.checked = choices.join.includes(option.id);
          label.append(document.createTextNode(" " + option.name));
          input.addEventListener("change", () => { toggle("join", option.id, input.checked); showJoining(); });
        });
        if (!options.length) node("p", "No matching ministries.", list);
      };
      search.addEventListener("input", render);
      render();
    };
    details.addEventListener("toggle", () => { if (details.open) populate(); });
    // Keep the chosen ministries visible even while the list is collapsed.
    panel.append(joining);
    showJoining();
    function answered(value, byFamily) {
      // The answer to "Would this person like to join a ministry?" (#3090).
      // Join a ministry opens the list. Not now takes back the Ministries
      // ticked there, so the form never sends a join the card denies;
      // choosing Join a ministry again brings them back. Only the Family's
      // own answer does either. Not now shows only the "cannot participate"
      // box; while it is ticked, Join a ministry leaves the list closed and
      // the joins stay aside with the lock's (lockMinistries), never in the
      // answer beside "cannot participate", which the server refuses.
      if (!asksToJoin(member)) return;
      joinParts.forEach((part) => { part.hidden = value !== "edit"; });
      const key = "join." + member.id, kept = value === "ok" ? [] : setAside.get(key);
      if (byFamily && !locked && kept && (choices.join.length || kept.length)) {
        if (value === "ok") setAside.set(key, choices.join); else setAside.delete(key);
        choices.join = kept;
        render?.();
        showJoining();
      }
      if (value === "edit" && !locked) { details.open = true; populate(); }
    }
    // A join already asked for is shown, never left behind an unanswered card.
    card?.settle({insist: true, open: !current.size && choices.join.length > 0});
  }
  function nameList(heading, names, parent) {
    // One ministry per line: a heading, then a bulleted list.
    node("p", heading, parent);
    const list = node("ul", null, parent);
    names.forEach((name) => node("li", name, list));
  }
  function ministryReview(member, joining, parent) {
    // A person's Ministries that this response leaves alone, among their
    // unchanged details; a stop or a join is in their box (#3088). One who
    // stops their only Ministry has none here, rather than "not yet", and so
    // does one who cannot participate: their box says only that (#3090).
    if (!ministryEligible(member)) return;
    const current = ministryCurrent(member), leaving = ministryChoices(member).leave || [];
    const staying = form.ministries.options.filter((option) => current.has(option.id) && !leaving.includes(option.id));
    const unable = Boolean(form.service && answers.service?.members?.[member.id]?.cannot_serve);
    if (!staying.length && (current.size || joining || unable)) return;
    node("h3", "Ministries", parent);
    if (staying.length) reviewRows(staying.map((option) => ({term: "Continuing ministry", text: option.name})), parent);
    else node("p", NO_MINISTRY, parent, {class: "review-empty"});
  }
  function moneyCents(value) {
    // Annual pledges fit exactly in JS integer cents; never multiply a parsed
    // floating-point dollar amount. Source aggregates are formatted by Python.
    if (typeof value !== "string" || value.length > 24) return null;
    const text = value.normalize("NFC").trim();
    if (!/^(?:[0-9]{1,9}|[0-9]{1,3}(?:,[0-9]{3}){1,2})(?:\.[0-9]{1,2})?$/.test(text)) return null;
    const [whole, fraction = ""] = text.replaceAll(",", "").split(".");
    const cents = Number(whole) * 100 + Number(fraction.padEnd(2, "0"));
    return Number.isSafeInteger(cents) && cents <= 99999999999 ? cents : null;
  }
  function pledgePositive() {
    // Frequency and share methods apply only to a pledge above zero: then they
    // are required; otherwise they are hidden, cleared and left out.
    const cents = moneyCents(answers.financial?.annual_pledge ?? "");
    return cents !== null && cents > 0;
  }
  function submittedFinancial() {
    if (answers.financial.cannot_give) return {annual_pledge: "", frequency: "", shares: {}, cannot_give: true};
    return pledgePositive() ? answers.financial : {...answers.financial, frequency: "", shares: {}};
  }
  function moneyDisplay(cents) {
    // Whole-dollar amounts omit ".00"; other amounts show both cent digits.
    if (cents === null) return MISSING;
    const dollars = "$" + Math.floor(cents / 100).toLocaleString("en-US");
    return cents % 100 ? dollars + "." + String(cents % 100).padStart(2, "0") : dollars;
  }
  function financialLabel(option) {
    const count = form.household ? form.members.filter((member) => !requests[member.id]).length +
      Object.keys(answers.proposed_members).length : form.effective_member_count;
    return option.labels[count === 0 ? "none" : count === 1 ? "one" : "many"];
  }
  function preserveFinancial(previous, before, previousForm) {
    if (!previous.financial || !before.financial) return;
    if (!form.financial) {
      if (canonical(previous.financial, "financial") !== canonical(before.financial, "financial")) {
        conflicts.set("financial.removed", {unavailable: true});
      }
      return;
    }
    form.financial.refreshed = true;
    for (const key of ["annual_pledge", "frequency", "cannot_give"]) {
      const edited = previous.financial[key], old = before.financial[key], fresh = initial.financial[key];
      if (canonical(edited, key) === canonical(old, key)) continue;
      answers.financial[key] = edited;
      if (canonical(old, key) !== canonical(fresh, key) && canonical(edited, key) !== canonical(fresh, key)) {
        conflicts.set("financial." + key, {edited, refreshed: fresh});
      }
    }
    const offered = new Set(form.financial.options.map((option) => option.id));
    new Set([...Object.keys(previous.financial.shares), ...Object.keys(before.financial.shares)]).forEach((id) => {
      const edited = previous.financial.shares[id], old = before.financial.shares[id];
      const fresh = initial.financial.shares[id];
      if (canonical(edited, "share") === canonical(old, "share")) return;
      if (edited === undefined) delete answers.financial.shares[id];
      else answers.financial.shares[id] = edited;
      if (!offered.has(id)) {
        // Deselecting an unavailable option is already the only valid outcome.
        // Do not create a conflict with no remaining control that could resolve it.
        if (edited === undefined) return;
        const oldOption = [...previousForm.options, ...previousForm.unavailable_options].find((option) => option.id === id);
        if (oldOption && !form.financial.unavailable_options.some((option) => option.id === id)) {
          form.financial.unavailable_options.push(structuredClone(oldOption));
        }
      } else if (canonical(old, "share") !== canonical(fresh, "share") && canonical(edited, "share") !== canonical(fresh, "share")) {
        conflicts.set("financial.shares." + id, {edited, refreshed: fresh});
      }
    });
    // Next and Review skip choices hidden with the pledge fields, which is
    // right only when this tab hid them. When the refreshed record hides
    // fields this tab changed (another device checked "cannot contribute",
    // or set a zero pledge while this tab changed the frequency or a method),
    // the choice is asked on the control that hides them instead, so this
    // tab's edit is never dropped without one (#778 review).
    const changed = (key) => canonical(previous.financial[key], key) !== canonical(before.financial[key], key);
    const sharesChanged = canonical(previous.financial.shares, "shares") !== canonical(before.financial.shares, "shares");
    const positive = (value) => (moneyCents(value ?? "") ?? 0) > 0;
    if (initial.financial.cannot_give && !before.financial.cannot_give && !previous.financial.cannot_give &&
        (changed("annual_pledge") || changed("frequency") || sharesChanged)) {
      // "Use my edit" restores the pledge as this tab had it: amount,
      // frequency and methods, all of which the other device's box emptied.
      const {annual_pledge, frequency, shares} = previous.financial;
      conflicts.set("financial.cannot_give", {edited: false, refreshed: true,
        pledge: structuredClone({annual_pledge, frequency, shares})});
    } else if (!initial.financial.cannot_give && !previous.financial.cannot_give && !changed("annual_pledge") &&
        positive(before.financial.annual_pledge) && !positive(initial.financial.annual_pledge) &&
        (changed("frequency") || sharesChanged)) {
      conflicts.set("financial.annual_pledge", {edited: before.financial.annual_pledge,
        refreshed: initial.financial.annual_pledge});
    }
  }
  function installment(cents, frequency) {
    // Each payment's amount, and whether it is exact: $6,000 monthly is
    // exactly $500, but $1,000.01 monthly is only about $83.33.
    const periods = form.financial.frequencies[frequency];
    if (cents === null || !periods) return null;
    return {amount: moneyDisplay(Math.floor((cents + Math.floor(periods / 2)) / periods)),
      exact: cents % periods === 0,
      unit: ({weekly: "week", monthly: "month", quarterly: "quarter", annual: "year"})[frequency]};
  }
  function requiredCheck(box, parent, text, validators) {
    // A required confirmation checkbox with its own inline error line.
    const error = errorLine(parent, box.id + "-error", [text]);
    validators.push(() => {
      showError(error, box.checked ? "" : text);
      box.setAttribute("aria-invalid", String(!box.checked));
    });
  }
  function financialSource(parent) {
    // The Family's giving history: one sentence, then any notice that the
    // records are incomplete or changed while the Family was editing.
    const value = form.financial;
    // Calendar dates use the parish date format (date-format-v1.js).
    const dates = window.ParishDates, shown = value.contributions.available && value.through_date;
    if (shown) {
      // "towards your <year> pledge of $y" only when there was one to give
      // towards; otherwise "in <year>". The server names the years (#1923).
      const pledged = value.pledge.available && Number(value.pledge.amount) > 0;
      node("p", "As of " + (dates ? dates.date(value.through_date) : value.through_date) +
        ", you have contributed " + value.contributions.display + (pledged ?
          " towards your " + value.comparison.years + " pledge of " + value.pledge.display + "." :
          " in " + value.comparison.years + "."), parent);
    }
    // Either notice is the family's, with its icon (#2681); "all of" only
    // under the history (#3089).
    if (!value.pledge.available || !value.contributions.available) familyNotice("info", "We can't show " +
      (shown ? "all of " : "") + "your giving history right now. You can still make your pledge.", parent);
    if (value.refreshed) familyNotice("warning", REFRESHED_FINANCIAL, parent);
  }
  function pledgePeriod(parent) {
    // Which period the pledge covers, merged with the "intention only" note.
    const {start, end} = form.financial.upcoming, dates = window.ParishDates;
    const day = (value) => dates ? dates.date(value) : value;
    node("p", "This pledge is for the stewardship period of " + day(start) + " – " + day(end) +
      ". This form records your intention only. It does not take a payment or ask for bank or card details.", parent);
  }
  function financialEditor(parent, validators, deferValidation = () => false) {
    const removed = conflicts.get("financial.removed");
    if (removed && removed.choice === undefined) {
      const group = node("fieldset", null, parent, {"data-conflict": "financial.removed"});
      node("legend", "The parish stopped taking pledges while you were editing.", group);
      node("button", "Discard your pledge changes", group, {type: "button"}).addEventListener("click", () => {
        removed.choice = 0; edit();
      });
    }
    if (!form.financial) return;
    // The parish's words, then one family panel for the pledge (#2681), as
    // the Member pages put the parish's text above their panels. The panel
    // is the section's fieldset (Review's Edit focuses it), headed by the
    // commitment period's years, as Review's "Your 2055 pledge" line.
    block("financial", parent);
    const group = node("fieldset", null, parent, {class: "panel financial-panel", id: "financial-section",
      tabindex: "-1"});
    node("legend", "Financial stewardship", group, {class: "visually-hidden"});
    node("h2", "Your " + form.financial.year_label + " pledge", group);
    // The box comes straight after the heading: all it hides, the giving
    // history too, is below it, so it never moves (#3276, UI-R-011).
    const unable = node("label", null, group, {for: "financial-cannot-give", class: "limitation"});
    const unableBox = node("input", null, unable, {type: "checkbox", id: "financial-cannot-give"});
    unableBox.checked = answers.financial.cannot_give;
    unable.append(document.createTextNode(" Because of financial limitations, I/we cannot contribute financially at this time."));
    const unableConflict = conflicts.get("financial.cannot_give");
    if (unableConflict && unableConflict.choice === undefined) {
      // Another device checked "cannot contribute" while this tab changed
      // the pledge: keep this tab's pledge, or the updated record.
      unableBox.disabled = true;
      const choose = node("fieldset", null, group, {"data-conflict": "financial.cannot_give"});
      node("legend", "Choose which value to keep before continuing", choose);
      [["Use my edit: my pledge", false], ["Use updated records: cannot contribute", true]].forEach(([label, value], index) => {
        const wrapper = node("label", null, choose);
        const radio = node("input", null, wrapper, {type: "radio", name: "resolve-financial.cannot_give"});
        wrapper.append(document.createTextNode(" " + label));
        radio.addEventListener("change", () => {
          unableConflict.choice = index;
          // This choice decides the pledge; the hidden pledge choices it
          // stood in for (this tab's pledge against the emptied record) go.
          ["financial.annual_pledge", "financial.frequency", ...form.financial.options.map((option) => "financial.shares." + option.id)]
            .forEach((path) => conflicts.delete(path));
          if (!value) {
            // Restore this tab's pledge as it had it before the refresh.
            setAside.delete("financial");
            Object.assign(answers.financial, structuredClone(unableConflict.pledge ||
              {annual_pledge: "", frequency: "", shares: {}}), {cannot_give: false});
          }
          // The choice goes with the rebuild; the box it is about stays put.
          edit("financial-cannot-give", {anchor: "financial-cannot-give"});
        });
      });
    }
    unableBox.addEventListener("change", () => {
      // Hide the pledge fields, keeping the Family's entries aside so that
      // unchecking the box brings them back.
      if (unableBox.checked) {
        setAside.set("financial", structuredClone(answers.financial));
        Object.assign(answers.financial, {annual_pledge: "", frequency: "", shares: {}, cannot_give: true});
      } else {
        const saved = setAside.get("financial");
        setAside.delete("financial");
        Object.assign(answers.financial, saved || {annual_pledge: "", frequency: "", shares: {}}, {cannot_give: false});
      }
      // Pledge choices still to make are kept: hidden (and skipped by Next
      // and Review) while the box is checked, and shown again with the
      // restored pledge when it is unchecked, so a value another device
      // changed is never restored over without a choice (#784).
      // The box sits above all it hides or shows, so only the window losing
      // its place in the rebuild could move it; anchored, as "cannot
      // participate" is, it stays where it is on screen (#3251, UI-R-011).
      edit("financial-cannot-give", {anchor: "financial-cannot-give"});
    });
    // A disabled fieldset takes its controls out of validation, so hidden
    // pledge fields never block a Family that cannot contribute.
    const pledge = node("fieldset", null, group, {class: "financial-pledge", "data-unsent-when-disabled": ""});
    node("legend", "Your pledge", pledge, {class: "visually-hidden"});
    pledge.hidden = pledge.disabled = answers.financial.cannot_give;
    // Inside the pledge fieldset, so the giving history, its notices and the
    // period hide with the pledge they support: while the box is checked the
    // panel is only its heading and the box (#3276), and any choice above
    // still to make. Review still says that the records changed.
    financialSource(pledge);
    pledgePeriod(pledge);
    // A money field (#2192): a plain label whose unit only screen readers
    // hear, and a "$" before the field that they skip, so it is said once.
    const money = node("div", null, pledge, {class: "money-input"});
    const annualLabel = node("label", "Annual pledge ", money, {for: "financial-annual_pledge"});
    node("span", "in dollars", annualLabel, {class: "visually-hidden"});
    node("span", "$", money, {class: "money-prefix", "aria-hidden": "true"});
    const annual = node("input", null, money, {id: "financial-annual_pledge", type: "text", inputmode: "decimal",
      required: "", maxlength: "24", autocomplete: "off", "aria-describedby": "financial-annual-hint"});
    annual.value = answers.financial.annual_pledge;
    const annualMessages = {missing: "Enter an annual pledge.",
      tooLarge: "Enter an annual pledge under $1,000,000,000.",
      format: "Enter a dollar amount, like 1200 or 1200.50."};
    const annualError = errorLine(pledge, "financial-annual-hint", Object.values(annualMessages));
    // A disabled fieldset removes its controls from validation, so hidden
    // frequency and share fields can never block a zero pledge.
    const conditional = node("fieldset", null, pledge, {class: "financial-conditional", "data-financial-conditional": "",
      "data-unsent-when-disabled": ""});
    node("legend", "Pledge details", conditional, {class: "visually-hidden"});
    // One function per share method that redraws its checkbox (and details
    // box) from the answers, so they can change without a rebuild.
    const shareSyncs = [];
    // An amount that doesn't parse yet ("1," on the way to "1,200", or a
    // cleared field being retyped) changes nothing: only a positive pledge
    // shows the details and only an exact zero hides and clears them, so a
    // Family's methods and notes survive typing a comma. A fresh form with
    // no amount starts hidden unless it already carries details.
    const pledged = () => moneyCents(annual.value);
    let shown = pledgePositive() || (pledged() === null &&
      Boolean(answers.financial.frequency || Object.keys(answers.financial.shares).length));
    const setConditional = () => {
      // Show frequency and share methods only for a positive pledge. This
      // runs on every keystroke, so it changes what it must in place: a
      // rebuild (edit()) replaces the field being typed in, scrolls to the
      // top and refocuses it, which flickered and jumped on iOS Safari (#295).
      const cents = pledged(), show = cents === null ? shown : cents > 0;
      if (shown && !show) {
        // Clear hidden answers so a zero pledge never carries a stale
        // frequency or share method into review or submission.
        answers.financial.frequency = "";
        answers.financial.shares = {};
        const cleared = ["financial.frequency", ...form.financial.options.map((option) => "financial.shares." + option.id)]
          .map((path) => conflicts.delete(path)).includes(true);
        if (cleared || shares.querySelector('[id^="financial-discard-"], [id^="financial-removed-"]')) {
          // Rare: a changed-record choice or an old note must leave the page
          // too, so rebuild, keeping the caret where the Family is typing.
          shown = show;
          const caret = annual.selectionStart;
          edit("financial-annual_pledge");
          document.getElementById("financial-annual_pledge")?.setSelectionRange(caret, caret);
          return;
        }
        frequency.value = "";
        shareSyncs.forEach((sync) => sync());
      }
      shown = show;
      conditional.hidden = conditional.disabled = !show;
    };
    node("label", "Pledge frequency (required)", conditional, {for: "financial-frequency"});
    const frequency = node("select", null, conditional, {id: "financial-frequency", "aria-describedby": "financial-frequency-hint"});
    node("option", "Select a frequency", frequency, {value: ""});
    for (const [key, label] of [["weekly", "Weekly"], ["monthly", "Monthly"], ["quarterly", "Quarterly"], ["annual", "Once annually"]]) {
      node("option", label, frequency, {value: key});
    }
    frequency.value = answers.financial.frequency;
    const frequencyMessage = "Select how often you will give.";
    const frequencyError = errorLine(conditional, "financial-frequency-hint", [frequencyMessage]);
    const approximation = node("p", null, conditional, {"aria-live": "polite", id: "financial-installment"});
    // The controls whose errors are revealed. Leaving the pledge reveals only
    // its own: flagging the untouched frequency then would insert an error
    // line above the share methods just as the Family taps one, moving it
    // from under their finger (#295). Next, Review and a frequency change
    // reveal both.
    const revealed = new Set();
    const validate = (...reveal) => {
      reveal.forEach((input) => revealed.add(input));
      const cents = moneyCents(annual.value), periods = form.financial.frequencies[frequency.value];
      // A blank pledge is asked for plainly, a well-formed amount that is too
      // large gets the limit, and anything else (text, three decimals, a
      // negative) shows the format. The server uses the same wording.
      const typed = annual.value.trim();
      const tooLarge = /^[1-9][0-9,]*(\.[0-9]{1,2})?$/.test(typed) && Number(typed.replaceAll(",", "")) >= 1e9;
      annual.setCustomValidity(cents !== null ? "" : !typed ? annualMessages.missing :
        tooLarge ? annualMessages.tooLarge : annualMessages.format);
      frequency.required = cents !== null && cents > 0;
      frequency.setCustomValidity(frequency.required && !periods ? frequencyMessage : "");
      for (const [input, error] of [[annual, annualError], [frequency, frequencyError]]) {
        showError(error, revealed.has(input) ? input.validationMessage : "");
        input.setAttribute("aria-invalid", String(revealed.has(input) && !input.checkValidity()));
      }
      const each = installment(cents, frequency.value);
      approximation.textContent = !each ?
        "Enter a pledge and select a frequency to see the amount of each payment." : each.exact ?
        each.amount + " per " + each.unit + "." :
        "Approximately " + each.amount + " per " + each.unit + ". The annual total remains " +
        moneyDisplay(cents) + "; the final payment may differ slightly.";
    };
    annual.addEventListener("input", () => {
      answers.financial.annual_pledge = annual.value; setConditional(); validate();
    });
    frequency.addEventListener("input", () => { answers.financial.frequency = frequency.value; validate(); });
    annual.addEventListener("blur", (event) => {
      // As for Member fields: Next and Review validate after their click.
      if (!deferValidation() && !event.relatedTarget?.closest?.(".family-nav")) validate(annual);
    });
    frequency.addEventListener("change", () => validate(annual, frequency));
    validators.push(() => validate(annual, frequency));
    conflictChoice("financial.annual_pledge", annual, pledge);
    conflictChoice("financial.frequency", frequency, conditional);
    validate();
    // A section of the pledge panel under a divider, not a box in its box
    // (#2681); stewardship-family-form.css draws its outline only when no
    // method is chosen, in a border it always keeps, so nothing moves.
    // Share options' What Families will see (share-preview.html, #2995) shows
    // Staff this question, its options and their details boxes: change both
    // together (test_share_options_preview.py compares them).
    const shares = node("fieldset", null, conditional, {class: "choice-group share-group"});
    node("legend", "How would you like to share? (choose at least one)", shares);
    const sharesMessage = "Choose at least one way to share your pledge.";
    const sharesError = errorLine(shares, "financial-shares-error", [sharesMessage]);
    form.financial.options.forEach((option) => {
      const path = "financial.shares." + option.id, conflict = conflicts.get(path);
      if (conflict && conflict.choice === undefined) {
        const choices = node("fieldset", null, shares, {"data-conflict": path});
        node("legend", "This sharing choice changed in another response: " + financialLabel(option), choices);
        [["Keep my edit", conflict.edited], ["Use the updated response", conflict.refreshed]].forEach(([label, value], index) => {
          node("button", label + ": " + (value === undefined ? "Not selected" : value || "Selected"), choices,
            {type: "button"}).addEventListener("click", () => {
            if (value === undefined) delete answers.financial.shares[option.id];
            else answers.financial.shares[option.id] = value;
            conflict.choice = index; edit();
          });
        });
      }
      const wrapper = node("label", null, shares, {for: "financial-option-" + option.id});
      const checkbox = node("input", null, wrapper, {type: "checkbox", id: "financial-option-" + option.id});
      checkbox.checked = option.id in answers.financial.shares;
      checkbox.disabled = Boolean(conflict && conflict.choice === undefined);
      wrapper.append(document.createTextNode(" " + financialLabel(option)));
      const stale = !option.free_text && checkbox.checked && Boolean(answers.financial.shares[option.id]);
      if (stale) {
        // A draft configuration can change an option's text requirement.
        // Never erase a previously entered note without an explicit choice.
        node("p", "This method no longer accepts details. Your note: " + answers.financial.shares[option.id], shares);
        const discardId = "financial-discard-" + option.id;
        const label = node("label", null, shares, {for: discardId});
        const discard = node("input", null, label, {type: "checkbox", required: "", id: discardId,
          "aria-describedby": discardId + "-error"});
        label.append(document.createTextNode(" Discard this note and keep the selected method"));
        requiredCheck(discard, shares, "Check this box to discard the note, or choose a different method.", validators);
        discard.addEventListener("change", () => {
          if (discard.checked) { answers.financial.shares[option.id] = ""; edit(); }
        });
      }
      // A free-text method's details box is always built and shown only
      // while the method is ticked; disabled, it is never validated.
      let sync = () => { checkbox.checked = option.id in answers.financial.shares; };
      if (option.free_text) {
        const id = "financial-shares-" + option.id;
        const details = node("div", null, shares);
        node("label", "Details for " + financialLabel(option), details, {for: id});
        const extra = node("textarea", null, details, {id, required: "", maxlength: String(form.financial.share_text_limit), rows: "3", "aria-describedby": id + "-hint"});
        const missing = "Provide details for this share method.";
        const error = errorLine(details, id + "-hint", [missing]);
        const validateText = () => {
          extra.setCustomValidity(extra.value.trim() ? "" : missing);
          showError(error, extra.validationMessage);
          extra.setAttribute("aria-invalid", String(!extra.checkValidity()));
        };
        sync = () => {
          checkbox.checked = option.id in answers.financial.shares;
          details.hidden = !checkbox.checked;
          extra.disabled = checkbox.disabled || !checkbox.checked;
          extra.value = answers.financial.shares[option.id] ?? "";
          // A newly ticked (or hidden) box starts without an error.
          showError(error, ""); extra.setAttribute("aria-invalid", "false");
        };
        extra.addEventListener("input", () => { answers.financial.shares[option.id] = extra.value; validateText(); });
        extra.addEventListener("blur", validateText);
        validators.push(validateText);
      }
      sync();
      shareSyncs.push(sync);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) answers.financial.shares[option.id] = "";
        else delete answers.financial.shares[option.id];
        // An old note awaiting "Discard" goes with a rebuild; otherwise
        // change in place, leaving focus and scroll alone (#295). Focus
        // stays on the checkbox: moving it into the new details box would
        // raise a phone's keyboard and scroll the page.
        if (stale) { edit("financial-option-" + option.id); return; }
        sync();
        if (!sharesError.hidden) validateShares();
      });
    });
    const offered = new Set(form.financial.options.map((option) => option.id));
    Object.keys(answers.financial.shares).filter((id) => !offered.has(id)).forEach((id) => {
      const option = form.financial.unavailable_options.find((row) => row.id === id);
      node("p", "A previously selected method is no longer available: " + (option ? financialLabel(option) : "Unavailable method") +
        (answers.financial.shares[id] ? ". Your note: " + answers.financial.shares[id] : ""), shares);
      const label = node("label", null, shares, {for: "financial-removed-" + id});
      const remove = node("input", null, label, {type: "checkbox", required: "", id: "financial-removed-" + id,
        "aria-describedby": "financial-removed-" + id + "-error"});
      label.append(document.createTextNode(" Remove this unavailable method before continuing"));
      requiredCheck(remove, shares, "Check this box to remove the unavailable method.", validators);
      remove.addEventListener("change", () => {
        if (remove.checked) { delete answers.financial.shares[id]; conflicts.delete("financial.shares." + id); edit(); }
      });
    });
    const firstShare = shares.querySelector('input[type="checkbox"][id^="financial-option-"]');
    // Its error is about the whole group, so a blocked Next names the legend.
    if (firstShare) {
      firstShare.dataset.groupCheck = "";
      firstShare.setAttribute("aria-describedby", sharesError.id);
    }
    const validateShares = () => {
      if (!firstShare) return;
      const offered = form.financial.options.some((option) => option.id in answers.financial.shares);
      firstShare.setCustomValidity(pledgePositive() && !offered ? sharesMessage : "");
      showError(sharesError, firstShare.validationMessage);
      firstShare.setAttribute("aria-invalid", String(!firstShare.checkValidity()));
    };
    validators.push(validateShares);
    setConditional();
  }
  function pledgeSentence(cents, frequency) {
    // The pledge and its schedule, as Review and the Thank You page's recap
    // (#3092) both say it. year_label is the upcoming period's years, so it
    // agrees with Review's start date (#1923).
    return pledgeTerm() + ": " + pledgeWords(cents, frequency);
  }
  function pledgeTerm() { return "Your " + form.financial.year_label + " pledge"; }
  function pledgeWords(cents, frequency) {
    // The pledge's amount and, for one above zero, what each payment is.
    const each = installment(cents, frequency);
    return moneyDisplay(cents) + (!each ? "" : each.exact ?
      " (" + each.amount + " per " + each.unit + ")" :
      " (approximately " + each.amount + " per " + each.unit + "; the final payment may differ slightly)");
  }
  function financialReview(financial) {
    // ``financial`` is what Submit sends. The pledge is always this year's
    // answer, so all of it is in the box.
    if (!form.financial) return;
    const panel = reviewPanel("Financial stewardship", "financial-section");
    if (form.financial.refreshed) familyNotice("warning", REFRESHED_FINANCIAL, panel);
    const cents = moneyCents(financial.annual_pledge);
    const rows = [{term: pledgeTerm(), text: financial.cannot_give ? "Cannot contribute financially at this time" :
      pledgeWords(cents, financial.frequency)}];
    if (!financial.cannot_give) {
      const start = form.financial.upcoming.start;
      if (cents > 0) rows.push({term: start > form.today ? "Starts" : "Began", text: calendarDate(start)});
      const chosen = form.financial.options.filter((option) => option.id in financial.shares);
      chosen.forEach((option) => rows.push({term: "How you will give",
        text: financialLabel(option) + (option.free_text ? ": " + financial.shares[option.id] : "")}));
      if (cents > 0 && !chosen.length) rows.push({term: "How you will give", text: "No share methods selected"});
    }
    reviewBox(YOUR_ANSWER, rows, panel);
  }
  // A census value the parish added (#2008) is drawn in its field, editable;
  // this badge, directly under the field, says so for as long as the form is
  // drawn. It is drawn with the field and never changes while the Family
  // types, so nothing moves; the field's description names it. Returns the
  // badge's line, or null when the value is not one the parish added.
  function addedBadge(definition, id, parent) {
    if (!definition.added) return null;
    const line = node("p", null, parent, {id: id + "-added", class: "parish-added"});
    node("span", "Added by the parish", line, {class: "badge badge-info"});
    return line;
  }
  function updated(parent) {
    // The mark of a value that differs from parish records (#2648): the
    // family's info badge, "Updated", read as "Updated from parish records".
    const badge = node("span", "Updated", parent, {class: "badge badge-info family-updated"});
    badge.prepend(icon("edit"));
    node("span", " from parish records", badge, {class: "visually-hidden"});
    return badge;
  }
  function householdDisplay(value) {
    if (value === null) return MISSING;
    if (typeof value === "boolean") return value ? "Yes" : "No";
    return [value.line1, value.line2, value.city, value.region, value.postal_code,
      value.country].filter(Boolean).join(", ") || MISSING;
  }
  // The Family information page's panel headings (#2690): an address's is
  // its label; the opt-out's names its subject, since the box's own words
  // already ask the question.
  const HOUSEHOLD_PANELS = {email_opt_out: "Parish email"};
  function householdPanel(parent, name, title) {
    // One of the Family information page's family panels, named by its h2.
    const id = "family-" + name;
    const panel = node("section", null, parent, {class: "panel household-panel", id: id + "-panel",
      "aria-labelledby": id + "-heading"});
    node("h2", title, panel, {id: id + "-heading"});
    return panel;
  }
  function householdEditor(editor) {
    // The Family information page's fields (#2690): one family panel each
    // for the home address and the parish email opt-out, inside the
    // section that Next, Review and server refusals find by its id.
    // Its summary card comes first (#3090), as on a Member's page, and Change
    // details shows the panels. The section has no name of its own: the
    // page's region is already "Family information", and a second region of
    // that name inside it would be announced twice.
    const section = node("section", null, editor, {id: "household-section", tabindex: "-1"});
    const card = summaryCard(HOUSEHOLD, section, {paint: householdFacts});
    const validators = [];
    let reviewRequested = false;
    // Country comes first (#1777): it decides how State and the postal code
    // are asked for. A US address picks its State from the codes the server
    // accepts; any other country types a region. showCountry() swaps them.
    const labels = {country: "Country", line1: "Address line 1", line2: "Address line 2",
      city: "City or locality", region: "State, province or region", postal_code: "Postal code"};
    const usLabels = {region: "State", postal_code: "ZIP code"};
    // What each part's checks say, naming the part (#2598); validate() alone
    // decides what is refused.
    const partMessages = Object.fromEntries(Object.keys(labels).map((key) => [key, {
      plain: key === "country" ? "" : PLAIN_TEXT}]));
    partMessages.line1.missing = "Enter address line 1.";
    partMessages.city.missing = "Enter a city or locality.";
    partMessages.country.missing = "Choose a country.";
    partMessages.region.state = "Choose a state from the list.";
    partMessages.postal_code.zip = "Enter a five-digit ZIP code or ZIP+4.";
    const usCodes = new Set(form.household.us_regions);
    const plainRegion = (text) => text.trim().toUpperCase().replace(/\./g, "").replace(/\s+/g, " ");
    const usNames = new Map(form.household.us_region_choices.map(([code, title]) =>
      [plainRegion(title.slice(0, -(code.length + 3))), code]));
    // The US code for region text: the code itself, ignoring case and outer
    // spaces as the server does. Leniently (when a typed region carries over
    // to the drop-down) also a listed name or a code with periods ("Ky.").
    function usCode(text, lenient = false) {
      const typed = text.trim().toUpperCase();
      if (usCodes.has(typed)) return typed;
      if (!lenient) return "";
      const plain = plainRegion(typed);
      return usCodes.has(plain) ? plain : usNames.get(plain) || "";
    }
    const textParts = ["line1", "line2", "city", "region", "postal_code"];
    function status(definition, output) {
      const changed = differs(definition, answers.family[definition.name], initial.family[definition.name]);
      output.textContent = definition.conflict ? AWAITING :
        changed || definition.available ? "" : NOT_AVAILABLE + ".";
      if (changed && !definition.conflict) updated(output);
      // ParishSoft's address lacks a part the form needs, or may not be in
      // the United States, so its country is the Family's to choose (#3257).
      else if (definition.incomplete && !definition.conflict) output.textContent = "Please complete this address.";
    }
    form.household.fields.forEach((definition) => {
      const name = definition.name, path = "family." + name;
      const panel = householdPanel(card.details, name, HOUSEHOLD_PANELS[name] || definition.label);
      // The status (Updated, not available, awaiting review) keeps a line's
      // room whether or not it says anything, so the Updated mark that
      // typing brings moves nothing below (UI-R-011). An address's names the
      // whole address and sits under the heading; the opt-out's follows its
      // box (placed below).
      const output = node("p", "", name === "email_opt_out" ? null : panel,
        {id: "family-" + name + "-status", class: "muted household-status"});
      const group = node("fieldset", null, panel);
      // The heading shows the group's name; the legend keeps it for screen
      // readers, naming the group as before.
      node("legend", definition.label, group, {class: "visually-hidden"});
      const inputs = {};
      const touched = new Set();
      // An address's region has two controls for one place: the US State
      // drop-down and the free-text region. Both carry the region's id, and
      // only the one for the selected country is in the page, so the label,
      // error lines, server error links and page checks all find it; the
      // other keeps its value while out of the page, so switching back
      // restores it. (Moving an id between two attached controls instead
      // leaves WebKit naming the wrong one by the label.)
      let regionList = null, regionText = null, regionLabel = null, postalLabel = null;
      // Put the region control for the selected country in the page, and
      // set the region and postal labels to match. ``carry`` (only when the
      // Family changes Country) lets typed region text the drop-down offers
      // carry over to it; a repaint never changes what the answer holds.
      function showCountry(carry = false) {
        const us = inputs.country.value === "US";
        const [active, idle] = us ? [regionList, regionText] : [regionText, regionList];
        if (!active.isConnected) {
          // A server error line belongs to the control taken out: it goes
          // with it, and that control stops pointing at it.
          const serverError = document.getElementById(idle.id + "-error");
          if (serverError) {
            serverError.remove();
            idle.setAttribute("aria-describedby", idle.getAttribute("aria-describedby").split(" ")
              .filter((reference) => reference !== serverError.id).join(" "));
          }
          idle.replaceWith(active);
        }
        idle.setCustomValidity("");
        idle.setAttribute("aria-invalid", "false");
        // A typed region the drop-down offers carries over to it.
        const typed = carry && usCode(regionText.value, true);
        if (us && !regionList.value && typed) regionList.value = typed;
        regionLabel.textContent = us ? usLabels.region : labels.region;
        postalLabel.textContent = us ? usLabels.postal_code : labels.postal_code;
        inputs.region = active;
      }
      // Copy the shown controls into the answer. A country on its own never
      // makes an address nonblank: the default United States is recorded
      // only once another part is entered.
      function readAddress() {
        const address = answers.family[name];
        textParts.forEach((key) => { address[key] = inputs[key].value; });
        address.country = textParts.some((key) => address[key].trim()) ? inputs.country.value : "";
      }
      // Draw the answer into the controls and clear their checks.
      function repaint() {
        if (name !== "email_opt_out") {
          // Draw an assigned address (a chosen record) without changing
          // it. Only a blank address shows a default country (the last one
          // chosen, else United States); one with parts but no country
          // shows none, so its "complete this field" error matches what the
          // Family sees.
          const value = answers.family[name], country = value.country.toUpperCase();
          const draft = addressDrafts[name] || {};
          inputs.country.value = country || (textParts.some((key) => value[key].trim()) ? "" : draft.country || "US");
          const us = inputs.country.value === "US", listed = us ? value.region : draft.list || "";
          const code = usCode(listed);
          regionList.querySelector("[data-unlisted]")?.remove();
          if (!code && listed.trim()) {
            // A US region the list does not offer (parish records take any
            // text) stays selectable, never silently dropped, also while
            // another country shows; its check asks the Family to choose
            // from the list.
            regionList.insertBefore(node("option", listed, null, {value: listed, "data-unlisted": ""}),
              regionList.options[1]);
          }
          regionList.value = code || listed;
          regionText.value = us ? draft.text || "" : value.region;
          showCountry();
        }
        Object.entries(inputs).forEach(([component, input]) => {
          const value = answers.family[name];
          if (name === "email_opt_out") input.checked = value === true;
          else if (!["country", "region"].includes(component)) input.value = value[component];
          input.setCustomValidity("");
          const explanation = document.getElementById(input.id + "-constraint");
          if (explanation) showError(explanation, "");
          input.setAttribute("aria-invalid", "false");
        });
        status(definition, output);
      }
      if (name === "email_opt_out") {
        const id = "family-" + name;
        tipLabel(definition.label, id, "The parish will follow up if you change this. " +
          "It does not change emails about this campaign.", group);
        // A checkbox (#2668), the toggletip's words its reason. Checked sends
        // true. Unchecked sends false, except that a parish record with no
        // answer (null) stays null, as the old "Not provided" choice did, so
        // an untouched or re-unchecked box changes nothing.
        const box = node("input", null, null, {type: "checkbox", id,
          "aria-describedby": id + "-inline-error " + output.id});
        const row = group.querySelector(".tip-line");
        const label = row.querySelector("label");
        label.textContent = "";
        label.classList.replace("label", "check");
        label.append(box, " " + definition.label);
        // The box's own words name it. Its own error line, keeping room for
        // the server's only refusal of it (responses/census.py), and then
        // its status line follow the box's row, so a refusal never lands
        // inside the label and its name.
        const error = errorLine(group, id + "-inline-error", ["Review the parish email preference."]);
        row.after(error.parentElement, output);
        inputs.value = box;
        box.addEventListener("change", () => {
          answers.family[name] = box.checked ? true : initial.family[name] === null ? null : false;
          status(definition, output);
        });
      } else {
        Object.entries(labels).forEach(([component, text]) => {
          const id = "family-" + name + "-" + component;
          const label = node("label", text, group, {for: id});
          const attributes = {id, autocomplete: "off", "aria-describedby": id + "-constraint " + output.id +
            (definition.added ? " family-" + name + "-added" : "")};
          const pair = [];
          if (component === "country") {
            pair.push(node("select", null, group, attributes));
            // Shown only for an address with parts but no country; never offered.
            node("option", "Select a country", pair[0], {value: "", disabled: "", hidden: ""});
            form.household.countries.forEach(([code, title]) => node("option", title, pair[0], {value: code}));
          } else {
            if (component === "region") {
              // Both region controls share the id and the one error line; the
              // text one starts out of the page (showCountry swaps them).
              regionLabel = label;
              regionList = node("select", null, group, attributes);
              node("option", "Select a state", regionList, {value: ""});
              form.household.us_region_choices.forEach(([code, title]) => node("option", title, regionList, {value: code}));
              pair.push(regionList);
            }
            if (component === "postal_code") postalLabel = label;
            const input = node("input", null, component === "region" ? null : group, attributes);
            input.type = "text";
            input.maxLength = form.household.address_limits[component];
            if (component === "region") regionText = input;
            pair.push(input);
          }
          errorLine(group, id + "-constraint", Object.values(partMessages[component]).filter(Boolean));
          inputs[component] = pair[0];
          pair.forEach((input) => {
            input.addEventListener("input", () => {
              if (component === "country") showCountry(true);
              readAddress();
              addressDrafts[name] = {country: inputs.country.value, list: regionList.value, text: regionText.value};
              input.setCustomValidity("");
              validate();
              status(definition, output);
            });
            input.addEventListener("blur", () => { touched.add(component); validate(); });
            if (input.tagName === "SELECT") input.addEventListener("change", () => { touched.add(component); validate(); });
          });
        });
        // Under the address fields, naming the whole address (#2008).
        if (addedBadge(definition, "family-" + name, group)) group.setAttribute("aria-describedby", "family-" + name + "-added");
      }
      function validate() {
        if (name === "email_opt_out") return;
        const value = Object.fromEntries(Object.entries(answers.family[name]).map(
          ([key, text]) => [key, text.normalize("NFC").trim()]));
        const nonblank = Object.values(value).some(Boolean), usa = value.country.toUpperCase() === "US";
        Object.entries(inputs).forEach(([key, input]) => {
          const messages = partMessages[key];
          let error = /[\u0000-\u001f\u007f\u0085\u2028\u2029]/.test(value[key]) ?
            messages.plain || messages.missing : "";
          if (nonblank && ["line1", "city", "country"].includes(key) && !value[key]) error = messages.missing;
          if (nonblank && usa && key === "region" && !form.household.us_regions.includes(value.region.toUpperCase())) {
            error = messages.state;
          }
          if (nonblank && usa && key === "postal_code" && !/^\d{5}(-\d{4})?$/.test(value.postal_code)) {
            error = messages.zip;
          }
          input.setCustomValidity(error);
          const show = touched.has(key) || reviewRequested;
          input.setAttribute("aria-invalid", String(show && !input.checkValidity()));
          showError(document.getElementById(input.id + "-constraint"), show ? error : "");
        });
      }
      validators.push(validate);
      repaint();
      const conflict = conflicts.get(path);
      if (conflict) {
        group.disabled = conflict.choice === undefined;
        const choices = node("fieldset", null, panel, {"data-conflict": path});
        node("legend", definition.label + ": choose which value to keep", choices);
        [["Use my edit", conflict.edited], ["Use updated records", conflict.refreshed]].forEach(([label, value], index) => {
          const wrapper = node("label", null, choices);
          const radio = node("input", null, wrapper, {type: "radio", name: "resolve-" + path});
          radio.checked = conflict.choice === index;
          wrapper.append(document.createTextNode(" " + label + ": " + householdDisplay(value)));
          radio.addEventListener("change", () => {
            answers.family[name] = structuredClone(value);
            conflict.choice = index;
            group.disabled = false;
            repaint();
          });
        });
      }
    });
    // Checked now, and shown only once the Family leaves a field or asks for
    // the next page, so that an address to complete opens the panels.
    const check = () => validators.forEach((validate) => validate());
    check();
    // So does anything an earlier response, a review or the parish put there:
    // it is seen before it is confirmed.
    card.settle({open: form.household.fields.some((field) =>
      field.changed || field.conflict || field.added || field.incomplete)});
    return () => {
      reviewRequested = true;
      check();
    };
  }
  function stepText(step, number, total, title) {
    // "Step 3 of 9" on screen, ": Francis Bell" for screen readers only: the
    // h1 below shows the title (#2648). The line's text is the whole phrase.
    if (!step) return;
    step.replaceChildren("Step " + number + " of " + total);
    node("span", ": " + title, step, {class: "visually-hidden", "data-step-title": ""});
  }
  function pageOf(element) {
    return element?.closest("[data-page]")?.dataset.page || null;
  }
  function artwork(slot, parent, className) {
    // Optional campaign images (#248). They repeat what the headings and text
    // already say, so they are decorative (empty alt) and never focusable.
    const image = (form.images || {})[slot];
    if (!image) return null;
    return node("img", null, parent, {src: image.url, alt: "", width: String(image.width),
      height: String(image.height), class: className, decoding: "async"});
  }
  function addPage(editor, key, title, presence, icon = null) {
    // Each page is a section of the one editor form, so every answer, conflict
    // and validator keeps working unchanged; only visibility is paged.
    const element = node("section", null, editor, {class: "family-page", "data-page": key,
      "aria-labelledby": "page-" + key + "-title"});
    element.hidden = true;
    if (icon) artwork(icon, element, "family-page-icon");
    node("h1", title, element, {id: "page-" + key + "-title", tabindex: "-1", class: "fam-subject"});
    const page = {key, title, presence, element, validators: []};
    pages.push(page);
    return page;
  }
  function showPage(key, {focus = true, push = false} = {}) {
    // Unknown keys (a removed Member, a disabled module) fall back to the
    // first page rather than leaving an empty screen.
    const page = pages.find((entry) => entry.key === key) || pages[0];
    // Space an anchored edit() kept below the form belongs to that page only.
    if (page.key !== currentPage) root.style.minHeight = "";
    currentPage = page.key;
    navNote("");
    const lastSubmitted = root.querySelector(".family-submitted");
    if (lastSubmitted) lastSubmitted.hidden = page.key !== "intro";
    pages.forEach((entry) => { entry.element.hidden = entry !== page; });
    const index = pages.indexOf(page);
    session.dataset.presenceSection = page.presence;
    visited.add(page.key);
    // A Member's cards show the fields and choices as they are now (#2668,
    // #2998); nothing is under the pointer on a page just shown.
    const member = page.key.replace(/^member-/, "");
    cards.get(member)?.paint();
    cards.get(member + "-ministry")?.paint();
    stepText(root.querySelector("[data-family-step]"), index + 1, pages.length + 1, page.title);
    paintTrack(page.key);
    actions.querySelector("[data-page-back]").hidden = index === 0;
    actions.querySelector("[data-page-next]").hidden = index === pages.length - 1;
    actions.querySelector("[data-page-review]").hidden = index !== pages.length - 1;
    if (push) pushPage({familyPage: page.key}, "");
    if (focus) focusTop(page.element.querySelector("h1"));
  }
  function navButton(short, rest, parent, attributes, chevron = "") {
    // A bar button whose label shortens on a phone (#1933): short, then rest
    // in a span stewardship-family-form.css hides below 40rem, so the row
    // stays one line. The full label is its name, which holds the visible
    // words (WCAG label in name). Back's chevron points left, Next's right
    // (#2648), decorative.
    const button = node("button", null, parent, rest ? {...attributes, "aria-label": short + rest} : attributes);
    // One inline run, so the flex gap (to the chevron) never splits it.
    const words = node("span", short, button, {class: "family-nav-label"});
    if (rest) node("span", rest, words, {class: "family-nav-long"});
    if (chevron === "left") button.prepend(icon("chevron-left"));
    if (chevron === "right") button.append(icon("chevron-right"));
    return button;
  }
  function cancelSlot(nav) {
    // Cancel and sign out in the editing pages' middle slot (#1933). It
    // submits the page's own #family-cancel form (outside the row) by its
    // form attribute, and that form's button hides meanwhile, so one Cancel
    // shows. A phone shows "Sign out", as its dialog says (#3089). Returns it.
    const button = navButton("Cancel", " and sign out", nav, {type: "submit", form: cancel.id,
      class: "button-secondary btn-quiet", "data-nav-slot": "action"});
    button.querySelector(".family-nav-label").classList.add("family-nav-long");
    node("span", "Sign out", button, {class: "family-nav-phone"});
    cancelButton.hidden = true;
    return button;
  }
  function retitle(key, title) {
    // Keep a Member page's heading, step link and counter in step with the
    // name being typed, so a new person's page stops saying "Household member".
    const page = pages.find((entry) => entry.key === key);
    if (!page || page.title === title) return;
    const previous = page.title;
    page.title = title;
    page.element.querySelector("h1").textContent = title;
    const link = root.querySelector('[data-step-link="' + key + '"]');
    if (link) {
      link.querySelector("span").textContent = title;
      link.dataset.tip = link.dataset.tip.replace(": " + previous, ": " + title);
    }
    if (currentPage === key) {
      const shown = root.querySelector("[data-step-title]");
      if (shown) shown.textContent = ": " + title;
    }
  }
  function unresolvedConflict(scope) {
    // A choice for answers the form does not send while their fieldset is
    // disabled does not apply then: the pledge fields "cannot contribute"
    // hides, or the frequency and share fields a zero pledge disables
    // (#384 M1). Next and Review must not stop on (and focus) a control the
    // Family cannot see. The conflict itself is kept, so it is shown again
    // with the fields: when "cannot contribute" is unchecked or a pledge is
    // entered. Only fieldsets marked data-unsent-when-disabled qualify; a
    // fieldset disabled for another reason still blocks.
    return [...scope.querySelectorAll("[data-conflict]")].find((element) => {
      const conflict = conflicts.get(element.dataset.conflict);
      return conflict && conflict.choice === undefined && conflictApplies(element.dataset.conflict) &&
        !element.parentElement?.closest("fieldset[data-unsent-when-disabled]:disabled");
    });
  }
  function navNote(text, target = null, quiet = false) {
    // Why Next or Review did not advance, shown right beside those buttons
    // (the sticky bar on phones). A live alert is often dropped while focus
    // moves, so the note also describes the element receiving focus; an
    // empty text hides it and removes that description. A quiet note is for
    // assistive technology only: sighted Families already see the field's
    // own error line.
    const note = actions.querySelector("[data-nav-error]");
    if (!note) return;
    note.textContent = text;
    note.hidden = !text;
    note.classList.toggle("visually-hidden", Boolean(text && quiet));
    root.querySelectorAll('[aria-describedby~="' + note.id + '"]').forEach((element) => {
      const rest = element.getAttribute("aria-describedby").split(" ").filter((id) => id !== note.id);
      if (rest.length) element.setAttribute("aria-describedby", rest.join(" "));
      else element.removeAttribute("aria-describedby");
    });
    if (text && target) {
      const ids = (target.getAttribute("aria-describedby") || "").split(" ").filter(Boolean);
      target.setAttribute("aria-describedby", [...ids, note.id].join(" "));
    }
  }
  function inlineError(control) {
    // Whether the control already shows its own visible error line: an
    // error line it names in aria-describedby, or its "-inline-error" line.
    // Such a control needs no second note beside the navigation buttons;
    // the red outline, that line and focus say enough (#295).
    const ids = (control.getAttribute("aria-describedby") || "").split(" ").concat(control.id + "-inline-error");
    return ids.some((id) => {
      const line = id && id !== "family-nav-error" ? document.getElementById(id) : null;
      return Boolean(line && (line.classList.contains("error") || id.endsWith("-error")) &&
        line.textContent.trim() && line.getClientRects().length);
    });
  }
  function shownText(element) {
    // An element's text as drawn: a label's visually hidden unit ("in
    // dollars", #2192) is for its field's accessible name, so sighted text
    // built from the label (error links, question names) leaves it out.
    return element ? [...element.childNodes].filter((child) => !child.classList?.contains("visually-hidden"))
      .map((child) => child.textContent).join("").trim() : "";
  }
  function questionName(input) {
    // The question as the Family sees it: a share group's legend for its
    // "choose at least one" check, or the household question's heading that
    // names its group (#3051), otherwise the field's own label.
    const group = input.dataset.groupCheck !== undefined && input.closest("fieldset");
    const legend = group && (group.querySelector(":scope > legend") ||
      document.getElementById(group.getAttribute("aria-labelledby") || ""));
    const text = shownText(legend || input.labels?.[0]);
    return text ? "“" + text.replace(/\s*\(.*\)$/, "") + "”" : "the highlighted question";
  }
  function stopTarget(control) {
    // What Next or Review focuses for an invalid control: itself, or the
    // button that confirms the household answer waiting on it (#3051), its
    // line then saying what to do.
    const button = document.getElementById(control.dataset.stopFocus || "");
    return button && !button.hidden ? button : control;
  }
  function focusStop(target) {
    // Focus what Next or Review stopped on. A card's question (#3319) is
    // also brought wholly above the sticky button row: its answer may be in
    // view already, so focus alone scrolls nothing, while the row covers the
    // message below it.
    target?.focus();
    target?.closest(".card-choice")?.scrollIntoView({block: "nearest"});
  }
  function pageValid(page) {
    // Validate only this page before moving forward; the final Review step
    // still validates every page, so skipping ahead cannot bypass a check.
    const conflict = unresolvedConflict(page.element);
    if (conflict) {
      const control = reveal(conflict.querySelector("input, button"));
      navNote(KEEP, control);
      control?.focus();
      return false;
    }
    page.validators.forEach((validate) => validate());
    const invalid = [...page.element.querySelectorAll("input, select, textarea")].find(
      (input) => !input.disabled && !input.checkValidity());
    if (invalid) {
      const target = reveal(stopTarget(invalid));
      // Next pressed (Enter) on the card answer it would focus: focus does not
      // move, so nothing would be read. The quiet note says it instead.
      const again = document.activeElement === target && Boolean(target.closest(".card-choice"));
      navNote(inlineError(target) && !again ? "" : "Please check " + questionName(invalid) + ".", target, again);
      focusStop(target);
      return false;
    }
    navNote("");
    return true;
  }
  function edit(target = null, options = {}) {
    // Draw the form again (rebuild()). An anchored rebuild holds the form
    // taller than its content until it ends, so if it fails part way, drop
    // that height and show the top, as an unanchored one would end up: the
    // Family never faces a long blank page (#3251). The error still goes on.
    try {
      rebuild(target, options);
    } catch (error) {
      if (options.anchor) {
        root.style.minHeight = "";
        window.scrollTo(0, 0);
      }
      throw error;
    }
  }
  function rebuild(target, {anchor = null}) {
    // Called only by edit(), which cleans up if this fails part way.
    // ``anchor`` (an element id) keeps the page still around a control that
    // changed the form's shape (#384 L5). The rebuild below starts by
    // scrolling to the top (heading), and focusing the target afterwards
    // scrolls again wherever the browser likes, so on a phone the page
    // jumped. With an anchor, the rebuilt anchor is scrolled back to where
    // it was on screen and the target is focused without scrolling, all in
    // this one task, so nothing moves between frames. The form is also kept
    // a window taller than it was meanwhile: when the change removes content
    // below the anchor near the end of the page, a shorter page would cap the
    // scroll and the anchor would still move. (Its old height alone falls
    // short by its last child's bottom margin, which a minimum height takes
    // in, #3251.) Once the anchor is back in place, the form keeps only the
    // height the window's place needs, so a change that removed most of the
    // page (a Member moved out, #3051) leaves no long blank page below it.
    // That space lasts until the Family moves to another page (showPage).
    const anchored = anchor ? document.getElementById(anchor) : null;
    const anchorTop = anchored?.getBoundingClientRect().top;
    const keptHeight = anchored ? root.offsetHeight + innerHeight + "px" : "";
    frame("welcome");
    root.style.minHeight = keptHeight;
    // The "last submitted" notice sits above the Family heading (below the
    // Testing banner, which is outside the form) and shows on Welcome only.
    const lastSubmitted = submittedBanner(root);
    if (lastSubmitted) root.prepend(lastSubmitted);
    pages = [];
    cards.clear();
    renames.clear();
    stepHeader(root);
    const editor = node("form", null, root, {id: "family-editor", autocomplete: "off", novalidate: ""});
    let reviewPointerDown = false;
    function watchPresses(target) {
      // Any navigation button (Back, Next, Review): an error revealed on blur
      // during its mousedown could move it before mouseup and lose the click.
      // Watched on the form and on the button row, which is outside it (#2063).
      target.addEventListener("pointerdown", (event) => {
        reviewPointerDown = Boolean(event.target.closest('.family-nav button, button[type="submit"]'));
      }, true);
      target.addEventListener("keydown", () => { reviewPointerDown = false; }, true);
      target.addEventListener("pointercancel", () => { reviewPointerDown = false; });
    }
    watchPresses(editor);
    const fields = [];
    // The wide campaign banner is for emails only; the Welcome page shows just
    // its icon, above the Welcome heading, as the other pages do (below the
    // Family heading and any "last submitted" notice above it).
    const intro = addPage(editor, "intro", "Welcome", "welcome", "welcome");
    // The "last submitted" notice sits above the focused Welcome heading and
    // is inserted already filled, so a live region may stay silent; the
    // heading is described by it instead, and read when it takes focus.
    if (form.last_submitted_display) {
      intro.element.querySelector("h1").setAttribute("aria-describedby", "family-last-submitted");
    }
    // The parish's text, always in full, comes before the answer's panel, as
    // on Financial (Administrator, #3091). Text that opens with its own
    // heading ("Welcome to ...") shows that one; "Welcome" is then only for
    // screen readers and focus, so the page never shows two in a row.
    const welcome = block("welcome", intro.element);
    if (welcome && opensWithHeading(welcome)) intro.element.querySelector("h1").classList.add("visually-hidden");
    // The page's one answer, in a family panel like Financial's pledge, so
    // it reads as the thing to do here after however long a text.
    const worship = node("div", null, intro.element, {class: "panel welcome-panel"});
    node("h2", "Attending Mass and prayer services", worship);
    const attend = node("label", null, worship, {for: "cannot-attend", class: "limitation"});
    const attendBox = node("input", null, attend, {type: "checkbox", id: "cannot-attend"});
    attendBox.checked = answers.cannot_attend;
    attend.append(document.createTextNode(" Because of physical limitations, I/we cannot attend Mass or prayer services at this time."));
    attendBox.addEventListener("change", () => { answers.cannot_attend = attendBox.checked; });
    structuralConflicts(intro.element);
    if (form.household) {
      const household = addPage(editor, HOUSEHOLD, HOUSEHOLD_TITLE, "census");
      block("census", household.element);
      household.validators.push(householdEditor(household.element));
      household.validators.push(cards.get(HOUSEHOLD).validate);
    }
    if (form.household || form.ministries) {
      const members = allMembers();
      members.forEach((member, index) => {
        const page = addPage(editor, "member-" + member.id, memberName(member, index),
          form.household ? "census" : "ministry", "member");
        // The parish's Ministry text is drawn by ministryEditor, just above
        // the first Ministry card or panel (#292; ministryIntro, #3051).
        if (index === 0 && form.household) block("member_census", page.element);
        const start = fields.length;
        memberEditor(member, index, page.element, fields, () => reviewPointerDown);
        page.validators.push(...fields.slice(start));
        // Each card the page shows must be answered (#3319).
        [String(member.id), member.id + "-ministry"].forEach((key) => {
          if (cards.has(key)) page.validators.push(cards.get(key).validate);
        });
        if (form.household && index === members.length - 1) addMemberButton(page.element);
      });
      if (form.household && !members.length) addMemberButton(pages.at(-1).element);
    }
    const removedFinancial = conflicts.get("financial.removed");
    if (form.financial || (removedFinancial && removedFinancial.choice === undefined)) {
      const financial = addPage(editor, "financial", "Financial stewardship", "financial",
        "financial");
      financialEditor(financial.element, financial.validators, () => reviewPointerDown);
    }
    // The optional closing page has content only (no answers). The server
    // sends it only when its text is non-empty, so an Admin removes the page
    // by removing its content.
    if (form.content.closing) {
      const closing = addPage(editor, "closing", "Closing", "closing", "closing");
      block("closing", closing.element);
      // When the closing text opens with its own heading, keep "Closing"
      // for screen readers and focus only, so no title shows twice.
      const lead = closing.element.querySelector(".content-block")?.firstElementChild;
      if (lead && /^H[1-6]$/.test(lead.tagName)) closing.element.querySelector("h1").classList.add("visually-hidden");
    }
    if (form.additional_enabled) {
      const additional = addPage(editor, "additional", "Additional information", "additional");
      block("additional", additional.element);
      node("label", "Additional information (optional)", additional.element, {for: "additional-information"});
      const extra = node("textarea", null, additional.element, {id: "additional-information", rows: "5",
        maxlength: String(form.additional_max_length), autocomplete: "off"});
      extra.value = answers.additional_information;
      extra.addEventListener("input", () => { answers.additional_information = extra.value; });
      conflictChoice("additional", extra, additional.element);
    }
    // The row is drawn outside the form, at the end of main (#2063), so its
    // buttons join the form by its id, as Review's Submit does.
    const nav = node("div", null, actions, {class: "actions family-nav"});
    watchPresses(nav);
    node("p", null, nav, {class: "notice notice-danger family-nav-error", role: "alert",
      id: "family-nav-error", "data-nav-error": "", hidden: ""});
    // One three-slot row on every page (#1933): Back left, the action
    // (Cancel and sign out) centered, Next right (Submit on Review, #3087).
    // Each button names its slot and stewardship-family-form.css places it
    // there, so a hidden Back or Next leaves its slot empty and nothing else
    // moves.
    const back = navButton("Back", "", nav, {type: "button", class: "button-secondary",
      "data-page-back": "", "data-nav-slot": "back"}, "left");
    back.addEventListener("click", () => {
      reviewPointerDown = false;
      const index = pages.findIndex((page) => page.key === currentPage);
      if (index > 0) showPage(pages[index - 1].key, {push: true});
    });
    // Its press is over once it clicks: if the Family then declines the
    // discard prompt, blur validation must work again, as after Next or Back.
    cancelSlot(nav).addEventListener("click", () => { reviewPointerDown = false; });
    // Next is the page's one filled, primary button (#2648).
    const next = navButton("Next", "", nav, {type: "button", class: "button-secondary btn-primary",
      "data-page-next": "", "data-nav-slot": "next"}, "right");
    next.addEventListener("click", () => {
      // The press that deferred blur validation is over; a later outside click
      // must validate as usual.
      reviewPointerDown = false;
      const index = pages.findIndex((page) => page.key === currentPage);
      if (pageValid(pages[index])) showPage(pages[index + 1].key, {push: true});
    });
    // The last page's Next is the form's submit button, so the submit handler
    // below checks every page before Review (#330). It looks and reads exactly
    // like the earlier pages' Next (#1422): both carry the same class, so they
    // share one style and position whatever their type.
    navButton("Next", "", nav, {type: "submit", form: editor.id, class: "button-secondary btn-primary",
      "data-page-review": "", "data-nav-slot": "next"}, "right");
    // Enter in a field (or a phone keyboard's Go) means Next on every page but
    // the last, instead of implicitly submitting straight to Review. So it
    // does on a radio button or checkbox: the submit would pass the page,
    // and a card Next stopped on (#3319), unchecked.
    editor.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.isComposing || !(event.target instanceof HTMLInputElement)) return;
      if (["button", "submit"].includes(event.target.type)) return;
      if (currentPage !== pages.at(-1).key) { event.preventDefault(); next.click(); }
    });
    editor.addEventListener("submit", (event) => {
      event.preventDefault();
      reviewPointerDown = false;
      // Every Family, including one that submitted before, goes through every
      // page before Review, so no section is skipped by jumping ahead (#330).
      // The step bar already blocks jumps; this also covers browser history.
      const unvisited = pages.find((page) => !visited.has(page.key));
      if (unvisited) {
        // Attach the note before focus moves, so the heading is announced
        // together with its description.
        showPage(unvisited.key, {push: true, focus: false});
        const title = unvisited.element.querySelector("h1");
        navNote("Please go through each page before reviewing. This one is next.", title);
        focusTop(title);
        return;
      }
      const conflict = unresolvedConflict(editor);
      if (conflict) {
        showPage(pageOf(conflict), {focus: false});
        const control = reveal(conflict.querySelector("input, button"));
        navNote(KEEP, control);
        control?.focus();
        return;
      }
      pages.forEach((page) => page.validators.forEach((validate) => validate()));
      // Inline errors already explain each failure. Native validation popups
      // can steal focus from the requested field after it is scrolled into view.
      if (editor.checkValidity()) {
        // Keep hidden field conflicts through Review/Back. Returning a Member
        // to ordinary status must restore the unresolved choices, not erase them.
        // So must showing the pledge fields again: a choice Next and Review
        // skipped while its fields are unsent stays open (#778 review).
        const unsent = new Set([...editor.querySelectorAll("fieldset[data-unsent-when-disabled]:disabled [data-conflict]")]
          .map((element) => element.dataset.conflict).filter((path) => conflicts.get(path)?.choice === undefined));
        [...conflicts.keys()].filter((path) => conflictApplies(path) && !unsent.has(path))
          .forEach((path) => conflicts.delete(path));
        review();
      } else {
        const invalid = editor.querySelector("input:invalid, select:invalid, textarea:invalid");
        const target = invalid && stopTarget(invalid);
        showPage(pageOf(invalid), {focus: false});
        reveal(target);
        // Review may have moved to another page, so the note always names
        // the question and its page. Checked after showPage, so the invalid
        // control's own error line is on screen: then the note is quiet (for
        // screen readers only), so sighted Families see one notice.
        if (invalid) {
          const title = pages.find((page) => page.key === currentPage)?.title;
          navNote("Please check " + questionName(invalid) + (title ? " on the “" + title + "” page" : "") + ".",
            target, inlineError(target));
        }
        focusStop(target);
      }
    });
    const targetElement = reveal(target ? document.getElementById(target) : null);
    showPage(pageOf(targetElement) || currentPage || "intro", {focus: !targetElement});
    if (!anchored) { targetElement?.focus(); return; }
    targetElement?.focus({preventScroll: true});
    const moved = document.getElementById(anchor) || targetElement;
    if (moved) window.scrollBy(0, moved.getBoundingClientRect().top - anchorTop);
    fitHeight();
  }
  function fitHeight() {
    // Keep only the form height the window's place needs (#3051): enough
    // that the scroll position holds, so an anchored change never caps it,
    // and no more, so a change that removed most of the page leaves no
    // long blank page below the form. It lasts until the next page.
    //
    // What sits below the form (the button row and spacing) fills part of
    // the window too, so a page that fits the window gains no scroll. That
    // is measured as the page's height past the form, so the caller first
    // makes the form a window taller: a page shorter than the window would
    // count the empty space below it as content.
    const {top, bottom} = root.getBoundingClientRect();
    const below = document.documentElement.scrollHeight - (bottom + scrollY);
    root.style.minHeight = Math.max(0, Math.ceil(innerHeight - top - below)) + "px";
  }
  function localMemberId() {
    // A local UUID that starts with the time (version 7), so the added
    // Members stay in the order added (#3259) wherever they are listed by
    // id: here, on a later visit and in the Admin portal.
    const time = Date.now().toString(16).padStart(12, "0");
    return time.slice(0, 8) + "-" + time.slice(8) + "-7" + crypto.randomUUID().slice(15);
  }
  function addMemberButton(parent) {
    const add = node("button", "Add a household member", parent, {type: "button", class: "button-secondary"});
    add.disabled = Object.keys(answers.proposed_members).length >= form.max_proposed_members;
    add.addEventListener("click", () => {
      const id = localMemberId();
      answers.proposed_members[id] = Object.fromEntries(form.new_member_fields.map((field) => [field.name, field.value]));
      currentPage = "member-" + id;
      pushPage({familyPage: currentPage}, "");
      // A new page: show it from its top, as Next does, with the first name
      // focused, rather than wherever focusing scrolls on the rebuilt page
      // (#384 L5).
      edit("member-" + id + "-first_name");
      focusTop(document.getElementById("member-" + id + "-first_name"));
    });
  }
  function conflictApplies(path) {
    const ministry = /^ministries\.(members|proposed_members)\.([0-9a-f-]+)$/.exec(path);
    if (ministry) return ministry[1] === "members" ?
      !requests[ministry[2]] || conflicts.get(path)?.unavailable : ministry[2] in answers.proposed_members;
    const member = /^members\.([0-9]+)\.([a-z_]+)$/.exec(path);
    return !member || member[2] === "request" || !requests[member[1]];
  }
  function editControl(parent, label, target) {
    // Rebuild from tab memory, then focus the requested section. Never navigate
    // away from or mutate a final submission whose outcome is still pending.
    // A quiet button on the section's heading row (#2681): a pencil and
    // "Edit" shown, named "Edit <section>" in full, so each is told apart.
    const button = node("button", null, parent, {type: "button", class: "btn btn-quiet review-edit",
      "data-review-edit": ""});
    icon("edit", button);
    node("span", "Edit", button);
    node("span", " " + label, button, {class: "visually-hidden"});
    button.addEventListener("click", () => {
      if (busy || finished) return;
      edit(target);
      pushPage({familyPage: currentPage}, "");
    });
  }
  function reviewPanel(title, target, parent = root) {
    // One Review section (#2681): a family panel whose heading row holds the
    // section's name and its Edit button. Returns the panel for its facts.
    const panel = node("section", null, parent, {class: "panel review-panel"});
    const header = node("div", null, panel, {class: "review-header"});
    node("h2", title, header);
    editControl(header, title, target);
    return panel;
  }
  // The words Review shows for an empty value, drawn quieter than a value.
  const EMPTY_VALUES = new Set([MISSING, NOT_AVAILABLE]);
  const YOUR_CHANGES = "Your changes", YOUR_ANSWER = "Your answer", NO_CHANGES = "No changes";
  function reviewRows(list, parent) {
    // Review's one layout for every fact (#3088): a term, its value and,
    // quieter, a note such as the value before. A term is said once for the
    // rows that share it.
    const rows = node("dl", null, parent);
    list.forEach(({term, text, note}, index) => {
      if (list[index - 1]?.term !== term) node("dt", term, rows);
      const value = node("dd", null, rows, EMPTY_VALUES.has(text) ? {class: "review-empty"} : {});
      breakable(text, node("span", null, value));
      if (!note) return;
      value.append(" ");
      node("span", note, value, {class: "review-note"});
    });
  }
  function reviewBox(title, list, panel, none) {
    // What the Family told us, first in its section and always shown, in the
    // same box whatever kind of answer it is (#3088); ``none`` says that
    // there is nothing, in the same place.
    if (!list.length) { node("p", none, panel, {class: "review-empty review-none"}); return; }
    const box = node("div", null, panel, {class: "changed review-box"});
    const heading = node("h3", null, box);
    icon("edit", heading);
    node("span", title, heading);
    reviewRows(list, box);
  }
  function unchangedDetails(panel, name, draw) {
    // What the Family left alone, behind the form's disclosure (as More name
    // fields) and closed at first in every section (#3088). What it opens
    // comes after it, so nothing above moves. Nothing the Family must act
    // on, and nothing that changed, is ever inside.
    const details = node("details", null, panel, {class: "review-details"});
    const summary = node("summary", null, details);
    icon("chevron-right", summary);
    const label = node("span", null, summary);
    node("span", "Show", label, {class: "review-show"});
    node("span", "Hide", label, {class: "review-hide"});
    label.append(" unchanged details");
    node("span", " for " + name, label, {class: "visually-hidden"});
    draw(details);
    if (details.children.length === 1) details.remove();
  }
  function submittedAnswers() {
    // The answers exactly as Submit sends them. Review's list of changes
    // reads this too (#3088), so it can never leave out what is sent.
    const payload = {...answers, members: Object.fromEntries(Object.entries(answers.members).map(
      ([id, value]) => [id, requests[id] || value]))};
    if (form.financial) payload.financial = submittedFinancial();
    if (form.ministries) payload.ministries = {
      members: Object.fromEntries(form.members.filter((member) => !requests[member.id] && ministryEligible(member)).map(
        (member) => [member.id, ministryChoices(member)])),
      proposed_members: Object.fromEntries(allMembers().filter((member) => member.proposed).map(
        (member) => [member.id, ministryChoices(member)]))
    };
    // "Cannot participate" follows exactly the same Member identities as
    // the Ministry answer. The server stores each entry with the empty
    // talents map the retired Talents question (#970) left in its shape.
    payload.service = form.service ? Object.fromEntries(["members", "proposed_members"].map((group) => [group,
      Object.fromEntries(Object.keys(payload.ministries[group]).map((id) => [id,
        answers.service[group][id] || {cannot_serve: false}]))])) : {};
    return payload;
  }
  // What Review calls a Family field: the opt-out says what happens to the
  // emails, not whether a box that stops them is ticked (#3088).
  const REVIEW_LABELS = {email_opt_out: "Parish emails"};
  // An earlier answer this response withdraws, in the list of changes.
  const TAKEN_BACK = "Taken back";
  const CANNOT_PARTICIPATE = "Cannot participate in any ministries";
  const CANNOT_ATTEND = "Cannot attend Mass or prayer services";
  function familyWords(definition, value) {
    // A Family field's value, on its card and on Review. Opting out stops
    // regular parish emails only, so it says that campaign emails still come.
    if (definition.name === "email_opt_out" && value !== null) {
      return value ? "Don't send them. Emails about this campaign still come." : "Send them";
    }
    const text = householdDisplay(value);
    return text === MISSING && !definition.available ? NOT_AVAILABLE : text;
  }
  function memberWords(member, definition, value, short = false) {
    // A Member field's value in words, on Review and, ``short``, on the
    // card; one of only spaces is empty, as the server reads it. An empty
    // choice reads as its drop-down's blank option ("Unknown").
    if (definition.name === "birth_date" && value === "unknown") {
      return "Unknown" + (short || member.proposed ? "" : " — the parish office will remove any date it has after checking");
    }
    const text = String(value ?? "").trim();
    return (definition.kind === "phone" ? Phone.format(text) :
      definition.kind === "date" && text ? calendarDate(text) : text) ||
      (!member.proposed && !definition.available ? NOT_AVAILABLE :
        (definition.choices || []).includes("") ? "Unknown" : MISSING);
  }
  function requestWords(request) {
    // A move or a death, in the household question's own words.
    return HOUSEHOLD_ANSWERS.find(([key]) => key in request)[1];
  }
  function differs(definition, value, original) {
    // Whether a census answer differs from parish records: the server says
    // that the value it gave the form does (an earlier answer, or one the
    // parish reviewed or added), or this one is not the value it gave.
    // "Birth date is unknown" where the parish has none asks for nothing.
    return definition.changed || definition.conflict ||
      (canonical(value, definition.name) !== canonical(original, definition.name) &&
        !(definition.kind === "date" && value === "unknown" && !original));
  }
  function fieldChange(definition, term, value, original, words) {
    // One changed field: its new value and, when the value the form opened
    // with was the parish's own and not empty, that one too. The form never
    // learns the parish's value behind an earlier answer. ``name`` keeps the
    // field out of the unchanged details.
    const known = !definition.changed && !definition.conflict && original !== "unknown" &&
      String(original ?? "").trim() !== "";
    const was = known ? words(original) : "", text = words(value);
    const same = canonical(value, definition.name) === canonical(original, definition.name);
    return {name: definition.name, term, text: text === MISSING ? "Removed" : text,
      note: was && !EMPTY_VALUES.has(was) ? "Was: " + was : definition.added && same ? "Added by the parish" : ""};
  }
  function householdChanges(payload) {
    // What this response changes for the household as a whole.
    const list = [];
    (form.household?.fields || []).forEach((definition) => {
      const value = payload.family[definition.name], original = initial.family[definition.name];
      if (differs(definition, value, original)) {
        list.push(fieldChange(definition, REVIEW_LABELS[definition.name] || definition.label, value, original,
          (shown) => familyWords(definition, shown)));
      }
    });
    Object.entries(initial.proposed_members).forEach(([id, person]) => {
      if (!(id in payload.proposed_members)) {
        list.push({term: TAKEN_BACK, text: "New household member: " + person.first_name + " " + person.last_name});
      }
    });
    return list;
  }
  function memberChanges(member, payload) {
    // What this response changes for one person, a line for each thing the
    // parish is asked to change: the household answer, each field that
    // differs from parish records, "cannot participate", and each Ministry
    // stopped or joined; then each of an earlier response's that this one
    // takes back. A new person's values are all new, so all are listed.
    const list = [], back = [], group = member.proposed ? "proposed_members" : "members", id = member.id;
    if (member.proposed) {
      list.push({term: "Household", text: "New household member"});
      reviewFacts(member, list).forEach(([, rows]) => list.push(...rows));
    } else if (requests[id]) {
      const request = payload.members[id];
      return [{term: "Household", text: requestWords(request)}, ...(!request.deceased_status ? [] :
        [{term: "Date of death", text: request.death_date ? calendarDate(request.death_date) : MISSING}])];
    } else {
      if (initialRequests[id]) back.push(requestWords(initialRequests[id]));
      member.fields.forEach((definition) => {
        const value = payload.members[id][definition.name], original = initialMember(member)[definition.name];
        if (differs(definition, value, original)) {
          list.push(fieldChange(definition, definition.label, value, original,
            (shown) => memberWords(member, definition, shown)));
        }
      });
    }
    const sent = payload.ministries[group]?.[id];
    if (sent) {
      if (payload.service[group]?.[id]?.cannot_serve) list.push({term: "Limitations", text: CANNOT_PARTICIPATE});
      else if (initial.service[group]?.[id]?.cannot_serve) back.push(CANNOT_PARTICIPATE);
      const names = (ids = []) => form.ministries.options.filter((option) => ids.includes(option.id))
        .map((option) => option.name);
      [["leave", "Stopping"], ["join", "Joining"]].forEach(([action, term]) => {
        names(sent[action]).forEach((text) => list.push({term: term + " ministry", text}));
        const ended = (initial.ministries[group][id]?.[action] || []).filter((option) => !sent[action].includes(option));
        names(ended).forEach((name) => back.push(term + " " + name));
      });
    }
    return [...list, ...back.map((text) => ({term: TAKEN_BACK, text}))];
  }
  // Paper has nothing to open, so a printed Review shows the
  // unchanged details too; the ones opened for it close again afterwards.
  window.addEventListener("beforeprint", () => {
    root.querySelectorAll(".review-details:not([open])").forEach((details) => {
      details.open = true;
      details.dataset.printing = "";
    });
  });
  window.addEventListener("afterprint", () => {
    root.querySelectorAll(".review-details[data-printing]").forEach((details) => {
      details.open = false;
      delete details.dataset.printing;
    });
  });
  function reviewFacts(member, listed) {
    // A Member's facts that ``listed`` does not have, in the Member page's
    // groups and order (#2681): Name (with the four More name fields after
    // the last name), About and Contact; a field no group names joins About,
    // as on the page. An optional field that is empty is left out
    // (Administrator, 2026-12-05, on #2682): prefix, suffix, nickname and
    // maiden name are usually empty, and "Not provided" four times told the
    // Family nothing. A required field always shows, and so does one the
    // parish does not have (available: false) of a parish Member, as "Not
    // available in parish records" (Administrator, 2026-12-05). Returns
    // [title, rows] for each group that has any.
    const values = memberValues(member), names = new Set(listed.map((change) => change.name));
    const shown = (definition) => !names.has(definition.name) && (definition.required ||
      String(values[definition.name] ?? "").trim() !== "" || (!member.proposed && !definition.available));
    const byName = new Map(member.fields.map((definition) => [definition.name, definition]));
    const take = (group) => group.map((name) => {
      const definition = byName.get(name);
      byName.delete(name);
      return definition;
    }).filter(Boolean);
    const groups = Object.fromEntries(MEMBER_GROUPS.map(([key, group]) => [key, take(group)]));
    return [["Name", [...groups.name, ...groups.more]], ["About", [...groups.about, ...byName.values()]],
      ["Contact", groups.contact]].map(([title, all]) => [title, all.filter(shown).map((definition) => (
      // An unchanged "unknown" birth date asks the office for nothing.
      {term: definition.label, text: definition.name === "birth_date" && values.birth_date === "unknown" ? "Unknown" :
        memberWords(member, definition, values[definition.name])}))])
      .filter(([, rows]) => rows.length);
  }
  function cardAnswers(payload) {
    // How each Member's cards were answered (#3319), for the Members whose
    // page has that card: not a proposed Member, nor one who moved out or
    // died. The server keeps them with the response, apart from ``payload``.
    const chosen = (ids, suffix) => Object.fromEntries(ids.filter((id) => cardChoices.has(id + suffix))
      .map((id) => [id, cardChoices.get(id + suffix)]));
    return {members: chosen(form.household ? Object.keys(payload.members).filter((id) => !requests[id]) : [], ""),
      ministries: chosen(Object.keys(payload.ministries?.members || {}), "-ministry")};
  }
  function responseRecap(payload) {
    // What this submission sends, for the Thank You page (#3092), read from
    // its payload before clear() empties the form: Review's pledge sentence
    // when it pledges more than zero, and each Member who asks to join
    // Ministries, with the Ministries' shown names. A part with nothing in
    // it is null or empty, and the page leaves it out.
    const financial = form.financial ? payload.financial : null;
    const cents = financial && !financial.cannot_give ? moneyCents(financial.annual_pledge) : null;
    // Without the Ministry module the payload still carries the answers'
    // empty Ministry shape, so the form, not the payload, decides.
    const joins = !form.ministries ? [] : allMembers().map((member, index) => {
      const ids = payload.ministries?.[member.proposed ? "proposed_members" : "members"]?.[member.id]?.join || [];
      return {member: memberName(member, index),
        names: form.ministries.options.filter((option) => ids.includes(option.id)).map((option) => option.name)};
    }).filter((entry) => entry.names.length);
    return {pledge: cents > 0 ? pledgeSentence(cents, financial.frequency) : null, joins};
  }
  function ministriesUnsaved(told) {
    // The server kept the response but not its Ministry changes (#3307), and
    // ``told`` the Administrators, unless it could not. Nothing here asks the
    // Family to submit again, which could end the same way.
    const office = parishPhone ? `call the parish office at ${parishPhone}` : "contact the parish office";
    let next;
    if (assisted) {
      next = (told ? "The site's Administrators have been told. " :
        "The site's Administrators could not be told, so please tell them. ") +
        "Make those changes in Ministry requests or, for a New Member, by opening this form again. ";
    } else if (told) {
      next = `The parish has been told, and you don't need to submit again. If nobody is in touch, ${office}. `;
    } else {
      next = `The parish doesn't know yet, so please ${office} and say which ministries you want to join or leave. ` +
        "You don't need to submit again. ";
    }
    familyNotice("warning", "Your response was submitted, but your changes to ministries were not saved. " + next +
      "You are now signed out.", root, {class: "family-thanks"});
  }
  function drawRecap(recap, confirmation) {
    // The Thank You page's recap (#3092), under the success notice and above
    // the parish's Thank You text: who the confirmation email comes from,
    // only when the server queued one, then "Your response", only when it
    // has a pledge or a Ministry to join. Testing draws it the same way; its
    // receipt goes to the Testing recipient, as all Testing mail does.
    // One wording, true for every reader: the Family, a household adult
    // whose own address may not be the one on file, Staff in an Open form
    // session, and a tester. "held" (a paused delivery holds the receipt
    // until resume) says it will be sent rather than that it is on its way.
    if (confirmation?.address) {
      const from = confirmation.name ? confirmation.name + " (" + confirmation.address + ")" : confirmation.address;
      node("p", (confirmation.held ? "A confirmation email will be sent" : "A confirmation email is on its way") +
        " to the household's email address on file, from " + from +
        (confirmation.held ? ". If it doesn't arrive, check the spam folder." :
          ". If it doesn't arrive soon, check the spam folder."), root, {class: "family-receipt"});
    }
    if (!recap.pledge && !recap.joins.length) return;
    const panel = node("section", null, root, {class: "panel family-recap", "aria-labelledby": "family-recap-heading"});
    node("h2", "Your response", panel, {id: "family-recap-heading"});
    if (recap.pledge) node("p", recap.pledge, panel);
    recap.joins.forEach((entry) => nameList(entry.member + " asked to join:", entry.names, panel));
    if (!recap.joins.length) return;
    // The old Ministry text's promise (#2998), kept where a join is made, in
    // words that do not assume the reader is the one contacted. One distinct
    // Ministry is "the ministry", however many Members join it.
    const one = new Set(recap.joins.flatMap((entry) => entry.names)).size === 1;
    node("p", one ? "Someone from the ministry will be in touch." :
      "Someone from each ministry will be in touch.", panel);
  }
  function review() {
    frame("review");
    const step = stepHeader(root);
    stepText(step, pages.length + 1, pages.length + 1, "Review and submit");
    visited.add("review");
    paintTrack("review");
    focusTop(node("h1", "Review and submit", root, {tabindex: "-1", class: "fam-subject"}));
    if (history.state?.familyPage !== "review") pushPage({familyPage: "review"}, "");
    const payload = submittedAnswers();
    block("review", root);
    // One pattern for every section (#3088): what the Family told us is
    // always shown, first; what they left alone is behind Show unchanged
    // details. Both are drawn from ``payload``, what Submit sends.
    const attend = payload.cannot_attend ? "Limitations" : initial.cannot_attend ? TAKEN_BACK : null;
    if (attend) {
      reviewBox(YOUR_ANSWER, [{term: attend, text: CANNOT_ATTEND}], reviewPanel("Attending Mass", "cannot-attend"));
    }
    if (form.household) {
      const title = HOUSEHOLD_TITLE, panel = reviewPanel(title, "household-section");
      const changes = householdChanges(payload), listed = changes.map((change) => change.name);
      reviewBox(YOUR_CHANGES, changes, panel, NO_CHANGES);
      unchangedDetails(panel, title, (details) => {
        const rows = [];
        recordFacts(rows, (list, term, text) => list.push({term, text}));
        form.household.fields.filter((definition) => !listed.includes(definition.name)).forEach((definition) => {
          rows.push({term: REVIEW_LABELS[definition.name] || definition.label,
            text: familyWords(definition, payload.family[definition.name])});
        });
        reviewRows(rows, details);
      });
    }
    (form.household || form.ministries ? allMembers() : []).forEach((member, index) => {
      const name = memberName(member, index), panel = reviewPanel(name, "member-section-" + member.id);
      const changes = memberChanges(member, payload);
      reviewBox(YOUR_CHANGES, changes, panel, NO_CHANGES);
      if (member.proposed) node("p", "The parish office will add this person after checking.", panel);
      else if (requests[member.id]) {
        node("p", "The parish office will review this request. Other edits for this person are not included.", panel);
      } else {
        unchangedDetails(panel, name, (details) => {
          reviewFacts(member, changes).forEach(([title, rows]) => {
            node("h3", title, details);
            reviewRows(rows, details);
          });
          ministryReview(member, Boolean(payload.ministries.members?.[member.id]?.join.length), details);
        });
      }
    });
    financialReview(payload.financial);
    if (form.additional_enabled) {
      const note = payload.additional_information.trim();
      reviewBox(YOUR_ANSWER, note ? [{term: "Your note", text: note}] : initial.additional_information.trim() ?
        [{term: TAKEN_BACK, text: "Your earlier note"}] : [],
      reviewPanel("Additional information", "additional-information"), "No note");
    }
    // "Submit" shows alone on a phone; the rest joins it on wider screens.
    const submitRest = testing ? " test response" : " to " + form.parish_name;
    const confirmation = node("form", null, root, {autocomplete: "off", id: "family-confirmation"});
    // The same sticky bar as the editing pages, so Submit stays in reach,
    // in the same place at the end of main (#2063); its Submit button joins
    // the confirmation form by id.
    const bar = node("div", null, actions, {class: "actions family-nav family-nav-review"});
    // The editing pages' slots (#1933): Back to edit left, the middle empty,
    // and Submit at the right, where Next was on every page before (#3087,
    // UI-R-040). Cancel and sign out shows below the flow again, as the
    // page's own button, but as a quiet link at the end of the content, so
    // Submit is the one emphasized action and nothing outlined sits above
    // the row. It is still its form's submit button (a POST with the CSRF
    // token), only drawn quietly.
    cancelButton.hidden = false;
    quietCancel(true);
    const back = navButton("Back", " to edit", bar, {type: "button", class: "button-secondary",
      "data-nav-slot": "back"}, "left");
    back.addEventListener("click", () => { edit(); pushPage({familyPage: currentPage}, ""); });
    // Submit is Review's one filled, primary button (#2648).
    const submit = navButton("Submit", submitRest, bar, {type: "submit", form: confirmation.id,
      class: "btn btn-primary", "data-nav-slot": "next"});
    confirmation.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy || !confirmation.reportValidity()) return;
      busy = true; submit.disabled = back.disabled = true; say("");
      const sectionEdits = [...root.querySelectorAll("[data-review-edit]")];
      sectionEdits.forEach((button) => { button.disabled = true; });
      submissionAttempted = true;
      const submittedThankYou = form.content.thank_you;
      try {
        const payload = submittedAnswers();
        // The recap is a courtesy: a fault in it must never stop the answers
        // being sent, so the Thank You page then simply goes without it.
        let recap = {pledge: null, joins: []};
        try { recap = responseRecap(payload); } catch { /* drawn without a recap */ }
        const result = await send("/family/submit", {baseline: form.baseline, answers: payload,
          card_answers: cardAnswers(payload)});
        if (closedForMaintenance) showMessage();
        if (!result) return;
        if (!result.accepted) submissionAttempted = uncertainSubmission;
        if (result.accepted) {
          accepted = true;
          uncertainSubmission = false;
          document.dispatchEvent(new Event("stewardship:family-finished"));
          finished = true; clear(); cancel.hidden = true;
          say("");
          // Testing shows exactly what Production shows; the Testing banner
          // at the top of the page is the only difference (#289).
          heading("Thank you!", "welcome");
          // Said plainly, as the family's success notice with its tick (#2681).
          if (result.unsaved) {
            ministriesUnsaved(result.told);
            recap.joins = [];
          } else {
            familyNotice("success", "Your response was submitted. You are now signed out.", root,
              {class: "family-thanks"});
          }
          // The answers are committed by now: a fault in the recap must not
          // reach the catch below, which would call the submission uncertain
          // and skip the parish's text. The page just goes without it.
          try { drawRecap(recap, result.confirmation); } catch { /* drawn without a recap */ }
          if (submittedThankYou) {
            // The parish's words, under the page's h1 like every parish
            // block, so its headings never outrank it (#2648).
            const thanks = node("div", null, root, {class: "content-block"});
            thanks.innerHTML = submittedThankYou;
            demoteHeadings(thanks);
          }
          // In a session Open form started, Staff's way on is the Admin
          // portal (#3114): the ended screen's button, which the server
          // draws only for such a session, so a Family's page has none.
          const adminReturn = document.querySelector("#session-expired [data-assisted-return]");
          if (adminReturn) root.append(adminReturn.cloneNode(true));
        } else if (finished) {
          expired();
          return;
        } else if (result.error === "review_required" || result.error === "reload_required") {
          // review_required carries the fresh form. reload_required means this
          // tab's form was replaced (the form was opened in another tab of this
          // session) or a deploy changed the form version; nothing was saved,
          // so fetch a fresh form here. Either way accept() keeps the Family's
          // edits relative to the form they started from. A failed fetch is
          // not an uncertain Submit, so it must not reach the catch below.
          const fresh = result.form || (await send("/family/form", {}).catch(() => null))?.form;
          if (closedForMaintenance) showMessage();
          if (finished || closedForMaintenance) return;
          if (!fresh) {
            submitFailed("The response could not be submitted. Your edits remain in this tab; please try again.");
          } else {
            accept(fresh, true);
            say(result.error === "review_required" ?
              "Parish records or a previous Family response changed. Your edits to remaining fields are preserved. Please review everything and submit again." :
              "This form was opened again in another tab or window, or the site was updated. Your edits are preserved. Please review everything and submit again.");
          }
        } else if (result.error === "validation") {
          fieldErrors(result.fields);
        } else {
          submitFailed("The response could not be submitted. Your edits remain in this tab; please try again.");
        }
      } catch {
        uncertainSubmission = submissionAttempted = true;
        if (finished) expired();
        else submitFailed(`We could not confirm submission. Keep this tab open and try again, or ${assisted ? "choose Open form" : "sign in"} again to check the last submission time.`);
      } finally {
        busy = false; submit.disabled = back.disabled = false;
        sectionEdits.forEach((button) => { button.disabled = false; });
      }
    });
  }
  const start = document.getElementById("family-start");
  const entry = document.getElementById("family-entry");
  function quietCancel(quiet) {
    // On the load-failure and maintenance screens Cancel and sign out is a
    // quiet link under Try again, the one emphasized action (#3086); on
    // Review, under the content, with Submit the one emphasized (#3087).
    cancelButton.classList.toggle("btn-quiet", quiet);
    cancel.classList.toggle("family-cancel-quiet", quiet);
  }
  async function begin() {
    // Load the Family's form. Both modes open it as soon as the page loads;
    // a Family following a real invitation should not meet an extra click
    // (#466). The entry panel is hidden until a load fails, when it offers
    // the Try again button so the Family isn't left with nothing.
    if (busy) return;
    busy = true; start.disabled = true;
    const retry = (kind) => {
      // No page is drawn, so the screen's own h1 shows (#2648), saying what
      // happened, with focus; Try again is the one full-width action (#3086).
      entry.hidden = false;
      quietCancel(true);
      showTitle(true, kind);
    };
    const failed = (text) => { say(text, "warning"); retry("failed"); };
    try {
      const result = await send("/family/form", {});
      if (!result && closedForMaintenance && !finished) {
        // Closed for maintenance: keep the notice and offer a retry.
        retry("maintenance");
        return;
      }
      if (!result || finished) return;
      if (result.form) { say(""); accept(result.form, false); }
      else failed("Your form isn't available right now. Please try again later.");
    } catch {
      failed("Your form couldn't be loaded. Check your internet connection, then try again.");
    }
    finally { busy = false; start.disabled = false; }
  }
  start.addEventListener("click", begin);
  begin();
  // A status for the sign-out's "Working…", for screen readers (visually
  // hidden, as ui-v1.js's shared one was).
  const working = node("span", "", cancel, {class: "visually-hidden", role: "status"});
  let signingOut = false;
  function signOutBusy(submitter) {
    // Cancel and sign out is under way (UI-R-023), as ui-v1.js's shared
    // submit handler showed it before the form left that script (#2648):
    // the form is busy, its buttons take no second press, the pressed one
    // shows the spinner, and the status says "Working…". The page then
    // leaves for sign-in. The spinner is a clone of the shared include
    // that family.html keeps in a template, so this script writes none.
    signingOut = true;
    cancel.setAttribute("aria-busy", "true");
    [...cancel.elements].forEach((control) => {
      if (control.type === "submit") control.setAttribute("aria-disabled", "true");
    });
    if (submitter?.isConnected) {
      submitter.setAttribute("aria-busy", "true");
      const mark = document.querySelector("template[data-busy-mark]");
      if (mark) submitter.append(mark.content.cloneNode(true));
    }
    working.textContent = "Working…";
  }
  const CHECK_MS = 10000;
  async function stillThisTabsSession() {
    // Whether the browser's Family session is still the one this page was
    // drawn for (#3207), asked with the answer-free keepalive and this
    // page's CSRF token. Every Family sign-in replaces that token, so a tab
    // that a later sign-in has replaced (another Family's Open form,
    // another household's link) gets a 403, as does a session the server
    // has ended. Only a 403 says no: any other answer, or none, lets the
    // sign-out go on, and the server's own token check still decides. A
    // check with no answer within CHECK_MS is abandoned the same way (a hung
    // connection must not hold the button busy). A window timer, not
    // AbortSignal.timeout, so a test's fake clock can run it out.
    const stop = new AbortController();
    const timer = setTimeout(() => stop.abort(), CHECK_MS);
    try {
      const response = await fetch("/family/keepalive", {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {"X-CSRFToken": csrf, "Accept": "application/json"},
        signal: stop.signal
      });
      return response.status !== 403;
    } catch {
      return true;
    } finally {
      clearTimeout(timer);
    }
  }
  cancel.addEventListener("submit", async (event) => {
    // With unsubmitted changes, ask first (#2648). Then check that the
    // session is still this tab's (#3207): a stale tab shows the ended
    // screen and sends no sign-out, which the server would refuse anyway,
    // so the newer session keeps working. Otherwise the sign-out goes on as
    // the same form's submission, which fires no second submit event. A
    // second press while it goes on does nothing.
    event.preventDefault();
    if (signingOut) return;
    if (dirty()) {
      const leave = await ask({title: "Discard your unsubmitted changes and sign out?",
        body: "Nothing is saved until you submit. If you leave now, the parish receives none of these changes.",
        yes: "Discard and sign out", no: "Keep working", danger: true,
        from: event.submitter});
      // The session may have ended while the question was open (clear()).
      if (finished || !form || !leave) return;
    }
    signOutBusy(event.submitter);
    const current = await stillThisTabsSession();
    // The session may have ended (its timer) while the check was out.
    if (finished) return;
    if (!current) {
      working.textContent = "";
      refusedByServer();
      return;
    }
    finished = true; clear();
    cancel.submit();
  });
  window.addEventListener("beforeunload", (event) => {
    if (!finished && dirty()) { event.preventDefault(); event.returnValue = ""; }
  });
  // Page changes scroll to the top themselves (focusTop); stop the browser
  // from restoring an older scroll position on back/forward.
  if ("scrollRestoration" in history) history.scrollRestoration = "manual";
  window.addEventListener("popstate", (event) => {
    const key = event.state?.familyPage;
    if (!key || !form || finished || busy) return;
    const editing = Boolean(root.querySelector("[data-page]"));
    if (key === "review") {
      if (editing) actions.querySelector("[data-page-review]")?.click();
      return;
    }
    if (!editing) edit();
    showPage(key);
  });
  window.addEventListener("pagehide", clear);
  window.addEventListener("pageshow", (event) => { if (event.persisted) window.location.reload(); });
  document.addEventListener("stewardship:family-expired", expired, {once: true});
})();
