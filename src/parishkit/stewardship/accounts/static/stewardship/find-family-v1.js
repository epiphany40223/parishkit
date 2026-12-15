"use strict";

// The sidebar's Find a Family box (#561; admin-portal spec, "Admin
// navigation"). The markup is in admin-shell.html, rendered only for viewers
// who may use it; the answer is find-family-results.html.
//
// Load: no request per keystroke. A search starts after a pause in typing
// (PAUSE), only for MINIMUM or more characters, and a newer search aborts an
// older one still in flight, so a lookup costs a few bounded reads. Enter
// searches at once.
//
// Privacy: the text goes in a CSRF POST body, never a URL, so it stays out
// of the address bar, the history and server logs.
//
// Keyboard: the results are ordinary links (and a "See all" button) below
// the field. Down arrow in the field moves to the first (or reopens a
// closed answer), Up and Down move between them (Up from the first returns
// to the field), and Escape, in the field or the results, closes them and
// returns to the field. Tab leaves as usual, and leaving the box closes
// it. A polite live region says how many Families matched.
//
// Send this email to chosen Families has a second box, Find a Family to add
// (#531; campaign-mail-families.html), marked data-find-family-pick with the
// id of the page's Family DUIDs box. It runs the same search (its form carries
// pick=1, so the answer is find-family-pick-results.html) and each answer's
// Add button (data-family-pick, the DUID) puts that DUID on a new line of the
// Family DUIDs box, as if typed, so the page's own checks run on it. Every box
// on the page is set up on its own.
(() => {
  const PAUSE = 300;
  const MINIMUM = 2;
  // The least height, in rem, the chosen-Families results keep (fit, below).
  const FIT_MINIMUM = 7;
  // The Family DUIDs box's own rules (its data-duid-list, as the server's
  // duid_list_rules sends them), or the page's usual ones if it has none.
  const listRules = (field) => {
    try {
      return JSON.parse(field.dataset.duidList);
    } catch {
      return { space: "\\s", token: "[0-9]+", longest: 25, limit: 10 };
    }
  };

  // The DUIDs in ``value`` as numbers, read as ui-v1.js's duidProblem (and
  // the server's parse_family_duids) reads a list: split at the rules' white
  // space, each entry a whole DUID token of at most ``longest`` characters
  // naming 1 to 2^63 - 1. An entry that is no DUID ("0x66", "abc", "0") is
  // left out: it is not a Family already chosen and does not count toward
  // the limit (Check refuses it with the page's own words).
  const duidsIn = (value, rules) => {
    const token = new RegExp(`^(?:${rules.token})$`, "v");
    return value
      .split(new RegExp(`[${rules.space}]+`, "v"))
      .filter((entry) => entry && entry.length <= rules.longest && token.test(entry))
      .map((entry) => BigInt(entry.replaceAll(",", "")))
      .filter((number) => number >= 1n && number < 2n ** 63n);
  };

  // Put ``duid`` on a new line of ``field`` (the Family DUIDs box) unless it is
  // there already or the box already holds its limit of DUIDs, and return
  // the short sentence that says which. The words name only the DUID, so
  // they fit the reserved status line (the Add button's hidden words name
  // the Family). The box's own input listeners (ui-v1.js's DUID list check
  // and the form's complete gate) run as for typing, so Check reflects the
  // new list.
  const addDuid = (field, duid) => {
    const rules = listRules(field);
    const chosen = duidsIn(field.value, rules);
    if (chosen.includes(BigInt(duid))) {
      return `DUID ${duid} is already in the list.`;
    }
    if (chosen.length >= rules.limit) {
      return `The list is full: ${rules.limit} Families.`;
    }
    const kept = field.value.replace(new RegExp(`[${rules.space}]+$`, "v"), "");
    field.value = kept ? `${kept}\n${duid}` : duid;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
    return `Added DUID ${duid}.`;
  };

  // Wire one Find a Family box: its search, its answer and its keys.
  const setup = (box) => {
    const pickTarget = box.dataset.findFamilyPick || null;
    const added = box.querySelector("[data-find-family-added]");
    const form = box.querySelector("[data-find-family-form]");
    const input = box.querySelector("[data-find-family-input]");
    const status = box.querySelector("[data-find-family-status]");
    const results = box.querySelector("[data-find-family-results]");
    let timer = null;
    let controller = null;
    let announcement = null;
    // The text of the search whose answer is shown, so an unchanged field
    // (an arrow key, a repeated Enter) does not search again. It is null
    // while a search is pending or after one failed, so retyping the same
    // text searches again rather than showing a stale or failed answer.
    let shown = null;

    // Clear the live status first and write it a moment later, so the same
    // words twice in a row (the same count for a new search) are announced
    // again rather than ignored as unchanged.
    const say = (text) => {
      clearTimeout(announcement);
      status.textContent = "";
      if (text) {
        announcement = setTimeout(() => {
          status.textContent = text;
        }, 100);
      }
    };

    // Whether the reader is still in the box. Results never open over the
    // page once focus has moved on, even if an answer arrives late.
    const inBox = () => box.contains(document.activeElement);

    // A search field may not carry aria-expanded (it is no combobox); the
    // live status announces each answer instead.
    const close = () => {
      results.hidden = true;
    };

    // The chosen-Families box's results end above its Family DUIDs box, so the
    // list being built stays in view: their height is capped at the space
    // between their top and that box, but never below FIT_MINIMUM rem (about
    // two results), and they scroll inside. Read again at each opening and
    // resize, since a review or an error summary can move the box.
    const fit = () => {
      const field = pickTarget && document.getElementById(pickTarget);
      if (!field || results.hidden) {
        return;
      }
      const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
      const room = field.getBoundingClientRect().top - results.getBoundingClientRect().top - rem / 2;
      results.style.maxHeight = `${Math.max(room, FIT_MINIMUM * rem)}px`;
    };

    const open = () => {
      if (inBox()) {
        results.hidden = false;
        fit();
      }
    };

    // Stop a pending (timer) or in-flight search; its answer is never shown.
    const cancel = () => {
      clearTimeout(timer);
      controller?.abort();
      controller = null;
    };

    // Drop any pending or in-flight search and the shown answer.
    const reset = () => {
      cancel();
      shown = null;
      results.replaceChildren();
      close();
    };

    const targets = () => Array.from(results.querySelectorAll("[data-find-family-result]"));

    // Fixed text for a refused or failed search whose answer carries no
    // reviewed refusal (refused, below). A redirect (to the sign-in page) or
    // a 403 without one means the session ended or access was removed: the
    // wording matches the other live Admin regions.
    const failure = (statusCode) => {
      if (statusCode === 400) {
        return "That search could not be used. Try a shorter one.";
      }
      if (statusCode === 401 || statusCode === 403) {
        return "Couldn't search. Refresh the page or sign in again.";
      }
      return "Find a Family is unavailable right now. Try again in a moment.";
    };

    // The server's own words for a refused (403) search: a typed denial's JSON
    // refusal (message and fix), or null for any other answer. A signed-in
    // reader whose role lacks the search gets the shared role refusal, and
    // a generic denial of a session still live gets the signed-in one
    // (#2172), so that reader is never told to sign in again (#2189). A bare
    // 403 (no current session) or a denial without a refusal keeps the fixed
    // sign-in wording. A refusal's link is not shown: its fix already points
    // to the header's menu or to signing in.
    const refused = (text) => {
      try {
        const refusal = JSON.parse(text)?.refusal;
        if (refusal?.message) {
          return [refusal.message, refusal.fix].filter(Boolean).join(" ");
        }
      } catch {
        // Not JSON: the fixed text instead.
      }
      return null;
    };

    const showMessage = (text) => {
      const note = document.createElement("p");
      note.className = "find-family-summary";
      note.textContent = text;
      results.replaceChildren(note);
      open();
      say(text);
    };

    // Post the field's text and show the answer. Only the newest search's
    // answer is shown. cancel() aborts the request in flight and clears
    // controller whenever the field changes, a newer search starts, the field
    // returns to the text already shown, or focus leaves; an answer that
    // still arrives for that request then fails the controller guard below
    // and is dropped, never shown or announced.
    const search = async () => {
      clearTimeout(timer);
      const text = input.value.trim();
      if (text.length < MINIMUM) {
        reset();
        return;
      }
      if (text === shown) {
        // The answer on screen is for this text already: reopen it. The
        // input handler has already cancelled any search for other text.
        cancel();
        open();
        return;
      }
      // A new search. Until its answer lands nothing matches the field, so
      // shown is cleared: retyping this text after a failure searches again.
      cancel();
      shown = null;
      const mine = new AbortController();
      controller = mine;
      // A form-encoded body (with the CSRF token), as the form itself posts.
      const body = new URLSearchParams(new FormData(form));
      body.set("search", text);
      let response;
      let answer;
      try {
        response = await fetch(form.action, {
          method: "POST",
          body,
          credentials: "same-origin",
          signal: mine.signal,
        });
        answer = await response.text();
      } catch (error) {
        if (controller !== mine) {
          return;
        }
        controller = null;
        showMessage(failure(0));
        return;
      }
      if (controller !== mine) {
        return;
      }
      controller = null;
      // A redirect is never a search answer: something in front of the view
      // (an ended session's sign-in page) answered instead. The POST is not
      // repeated and the page is not left; the reader is told what to do.
      if (response.redirected) {
        showMessage(failure(401));
        return;
      }
      if (!response.ok) {
        const own = response.status === 403 ? refused(answer) : null;
        showMessage(own || failure(response.status));
        return;
      }
      const parsed = new DOMParser().parseFromString(answer, "text/html");
      results.replaceChildren(...parsed.body.childNodes);
      shown = text;
      open();
      say(results.querySelector("[data-find-family-summary]")?.textContent.trim() || "");
    };

    // Any edit cancels the pending and in-flight search at once, so an
    // answer for older text can never appear (or be announced) during the
    // pause before the new search starts.
    input.addEventListener("input", () => {
      cancel();
      if (input.value.trim().length < MINIMUM) {
        reset();
        say("");
        return;
      }
      timer = setTimeout(search, PAUSE);
    });

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (input.value.trim().length < MINIMUM) {
        say("Type at least 2 characters to find a Family.");
        return;
      }
      search();
    });

    input.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown") {
        const first = targets()[0];
        if (first && !results.hidden) {
          event.preventDefault();
          first.focus();
        } else if (shown !== null) {
          event.preventDefault();
          open();
        }
      } else if (event.key === "Escape" && !results.hidden) {
        event.preventDefault();
        close();
      }
    });

    results.addEventListener("keydown", (event) => {
      const list = targets();
      const index = list.indexOf(document.activeElement);
      if (event.key === "Escape") {
        event.preventDefault();
        close();
        input.focus();
      } else if (event.key === "ArrowDown" && index >= 0) {
        event.preventDefault();
        list[Math.min(index + 1, list.length - 1)].focus();
      } else if (event.key === "ArrowUp" && index >= 0) {
        event.preventDefault();
        (index === 0 ? input : list[index - 1]).focus();
      }
    });

    // A press on a result keeps focus where it was. Safari (WebKit) does
    // not focus a clicked button, so without this, pressing "See all" would
    // move focus out of the box, close the results before the click landed
    // and the click would do nothing. The click itself still follows the
    // link or submits the form.
    results.addEventListener("mousedown", (event) => {
      event.preventDefault();
    });

    // Write the Add status line as say() writes the live status: cleared
    // first and written a moment later, so the same words twice in a row (a
    // second "already in the list") are announced again.
    let told = null;
    const tell = (text) => {
      clearTimeout(told);
      if (!added) {
        return;
      }
      added.textContent = "";
      if (text) {
        told = setTimeout(() => {
          added.textContent = text;
        }, 100);
      }
    };

    // Add (the chosen-Families box only): put the DUID in the Family DUIDs box,
    // found again each time because Check replaces the region that holds it,
    // and say what happened in the box's reserved status line. The results
    // stay open and focus stays put, so several Families can be added in turn.
    if (pickTarget) {
      results.addEventListener("click", (event) => {
        const button = event.target.closest("[data-family-pick]");
        const field = document.getElementById(pickTarget);
        if (!button || !field) {
          return;
        }
        tell(addDuid(field, button.dataset.familyPick));
      });
      // A new search starts afresh: the last Add's words no longer apply.
      input.addEventListener("input", () => tell(""));
      window.addEventListener("resize", fit);
    }

    // Once focus or a click leaves the whole box, close the results and stop
    // any pending or in-flight search, so nothing opens over the page the
    // reader moved on to (where Escape would not reach it). Coming back and
    // pressing Enter or Down searches again or reopens the shown answer.
    box.addEventListener("focusout", (event) => {
      if (!box.contains(event.relatedTarget)) {
        cancel();
        close();
      }
    });
    document.addEventListener("click", (event) => {
      if (!box.contains(event.target)) {
        cancel();
        close();
      }
    });
    // A page restored from the back/forward cache keeps its last DOM, so
    // close an answer that was open when the reader followed a result.
    window.addEventListener("pageshow", (event) => {
      if (event.persisted) {
        cancel();
        close();
      }
    });
  };

  document.querySelectorAll("[data-find-family]").forEach(setup);
})();
