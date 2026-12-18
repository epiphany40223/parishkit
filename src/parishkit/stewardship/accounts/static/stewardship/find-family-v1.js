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
// Try this email as real Families has a second box, Add a Family (#531,
// #3227; campaign-mail-families.html), marked data-find-family-pick with the
// id of the page's hidden list of chosen DUIDs. It runs the same search (its
// form carries pick=1, so the answer is find-family-pick-results.html) and
// each answer's Add button (data-family-pick, the DUID) puts that DUID on
// the list and checks it in place: the list's form (a preview that sends
// nothing) is posted, and ui-v1.js swaps in the Chosen Families table and
// Send. A row's Remove (data-family-remove) takes its DUID off the list the
// same way. Send waits while a check is on its way, so it never sends an
// older list than the reader asked for. Once a check confirms the one Family
// an answer lists, that answer has nothing left to add: it closes and the
// field is emptied, ready for the next Family (finish). Every box on the page
// is set up on its own, including one a swap brings in (Try more Families).
(() => {
  const PAUSE = 300;
  const MINIMUM = 2;
  // The list's own rules (its data-duid-list, as the server's
  // duid_list_rules sends them), or the page's usual ones if it has none.
  const listRules = (field) => {
    try {
      return JSON.parse(field.dataset.duidList);
    } catch {
      return { space: "\\s", token: "[0-9]+", longest: 25, limit: 10 };
    }
  };

  // The DUIDs in ``value`` as numbers, read as the server's
  // parse_family_duids reads a list: split at the rules' white space, each
  // entry a whole DUID token of at most ``longest`` characters naming 1 to
  // 2^63 - 1. An entry that is no DUID ("0x66", "abc", "0") is left out: it
  // is not a Family already chosen and does not count toward the limit.
  const duidsIn = (value, rules) => {
    const token = new RegExp(`^(?:${rules.token})$`, "v");
    return value
      .split(new RegExp(`[${rules.space}]+`, "v"))
      .filter((entry) => entry && entry.length <= rules.longest && token.test(entry))
      .map((entry) => BigInt(entry.replaceAll(",", "")))
      .filter((number) => number >= 1n && number < 2n ** 63n);
  };

  // The chosen Families (Try this email as real Families, #3227). The page
  // draws the checked list in a field it never shows, its DUIDs separated
  // by spaces (a text field drops line breaks); Add and
  // Remove change it and post its form (ui-v1.js, data-in-place-quiet), and
  // the answer draws the field afresh. ``wanted`` is the list the reader
  // asked for while a check is on its way, or null when the page shows it:
  // a second Add or Remove before the first check's answer (which ui-v1.js
  // does not post while one is in flight) is kept here, and the list is
  // checked again once that answer is in (the swap listener, below), so no
  // choice is lost.
  let wanted = null;
  // After a Remove, the index of the Remove button to focus once the row is
  // gone (UI-R-010): the next row's, else the last, else the Add a Family
  // field. Null otherwise.
  let refocus = null;
  // The last Add or Remove whose check is on its way, {name, added}: the
  // Family's name and, for an Add, its DUID (null for a Remove). The status
  // line says "Checking …" until the answer is in, then how it went
  // (outcome). Null when nothing is waiting.
  let latest = null;
  // The Add a Family box's status line, its field, its tell() and its
  // finish(), once a box is set up.
  let pickBox = null;

  const listOf = (field) => duidsIn(field.value, listRules(field)).map(String);
  const sameList = (one, other) => one.join(" ") === other.join(" ");

  // Send (the Choose and send step's form) and Try more Families (Open and
  // try's): each changes the step.
  const SEND = '[data-in-place="family-test-send"]';
  const STEP_FORMS = `${SEND}, [data-in-place="family-test-more"]`;

  // Forget the list asked for, its pending sentence and any focus move: the
  // step changed (Send, Try more Families), so none of them applies any
  // more, and a list asked for in the old step is never posted in the new
  // one.
  const forget = () => {
    wanted = null;
    refocus = null;
    latest = null;
  };

  // Hold Send while a check is on its way, and release it once the answer
  // for the list asked for is in. Send's signed review names the last
  // answer's list, so a Send meanwhile would leave out the Family just
  // added (or send the one just removed). Held, it stays focusable and in
  // its place (aria-disabled, UI-R-013), shows the busy pointer as an
  // in-flight submitter does (aria-busy, stewardship-parts.css) and is
  // described by the Add status line, which says "Checking …"; the submit
  // guard below makes
  // a press do nothing. A check's answer redraws Send, so every swap calls
  // this again. Only the hold this script set is ever removed.
  const holdSend = () => {
    document.querySelectorAll(`${SEND} button[type="submit"]`).forEach((button) => {
      if (wanted === null) {
        if (button.hasAttribute("data-family-held")) {
          ["data-family-held", "aria-disabled", "aria-busy", "aria-describedby"]
            .forEach((name) => button.removeAttribute(name));
        }
        return;
      }
      button.setAttribute("data-family-held", "");
      button.setAttribute("aria-disabled", "true");
      button.setAttribute("aria-busy", "true");
      if (pickBox?.added?.id) {
        button.setAttribute("aria-describedby", pickBox.added.id);
      }
    });
  };

  // Ask for ``list`` and check it: write it in the field, hold Send and post
  // the form. A post while another is in flight is dropped by ui-v1.js; the
  // swap listener posts ``wanted`` again then.
  const check = (field, list) => {
    wanted = list;
    field.value = list.join(" ");
    holdSend();
    field.form?.requestSubmit();
  };

  // Put ``duid`` on the list of ``field`` unless it is there already or the
  // list holds its limit, check the list, and return the short sentence
  // for the status line, which names the Family (``name``): "Checking …"
  // while its check is on its way (``outcome`` gives the one after it).
  const addDuid = (field, duid, name) => {
    const rules = listRules(field);
    const list = wanted ?? listOf(field);
    const number = String(BigInt(duid));
    if (list.includes(number)) {
      return `${name} is already chosen.`;
    }
    if (list.length >= rules.limit) {
      return `${rules.limit} Families are chosen, the most at once.`;
    }
    latest = {name, added: number};
    check(field, [...list, number]);
    return `Checking ${name}…`;
  };

  // A row's Remove: take its DUID off the list and check the list; focus
  // moves once the answer is in (refocus). The row's Family is named by its
  // data-family-name, as an Add button's is.
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-family-remove]");
    const field = button && document.getElementById(button.dataset.familyList);
    if (!field) {
      return;
    }
    const buttons = Array.from(document.querySelectorAll("[data-family-remove]"));
    refocus = buttons.indexOf(button);
    const number = String(BigInt(button.dataset.familyRemove));
    const name = button.dataset.familyName;
    latest = {name, added: null};
    check(field, (wanted ?? listOf(field)).filter((duid) => duid !== number));
    pickBox?.tell(`Removing ${name}…`);
  });

  // Send while a check is on its way does nothing (holdSend). Window, in
  // the capture phase, so this runs before ui-v1.js's in-place and busy
  // handlers on document, which then never see the submission. A Send or
  // Try more Families that does go ahead changes the step (forget).
  window.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.matches(STEP_FORMS)) {
      return;
    }
    if (wanted !== null && form.matches(SEND)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    forget();
  }, true);

  // When a region is swapped in. A box a swap brings in (Try more
  // Families) is set up. A swap of the whole step (Send's or Try more
  // Families' answer) starts afresh (forget). When the checked list is
  // swapped in: check again if the reader asked for more meanwhile; else
  // it is in step, the status line says what was done, and a Remove's
  // focus moves to the Remove button in its place, or to the Add a Family
  // field when no row is left. Send is held or released to match.
  document.addEventListener("parishkit:swap", (event) => {
    event.target.querySelectorAll?.("[data-find-family]").forEach(setup);
    if (event.target.id === "family-test-review") {
      forget();
    }
    const field = event.target.querySelector?.("[data-duid-list]");
    if (field) {
      settle(field, event.target);
    }
    holdSend();
  });

  // A check the server refused (a typed error, shown under the table by
  // ui-v1.js, parishkit:refused) changed nothing: the list goes back to the
  // one the page last drew, Send is released, and the status line says what
  // was not done, so the reader can try again. The results stay open and may
  // cover the refusal, so the line gives the reason too. Saying it there, the
  // line claims the refusal (preventDefault): ui-v1.js then draws its notice
  // with no role and says nothing itself, so the reason is said once
  // (UI-R-025, #3360). A change asked for while that check was on its way
  // is dropped with it, so when there is more than one the line names no
  // single Family.
  document.addEventListener("parishkit:refused", (event) => {
    const field = event.target.querySelector?.("[data-duid-list]");
    if (!field || wanted === null) {
      return;
    }
    const asked = wanted;
    field.value = field.defaultValue;
    if (latest !== null && pickBox?.added) {
      const drawn = listOf(field);
      const changes = asked.filter((duid) => !drawn.includes(duid)).length
        + drawn.filter((duid) => !asked.includes(duid)).length;
      const verb = latest.added === null ? "remove" : "add";
      const what = changes > 1 ? "change the chosen Families" : `${verb} ${latest.name}`;
      pickBox.tell(`Couldn't ${what}. ${event.detail.reason}`);
      event.preventDefault();
    }
    forget();
    holdSend();
  });

  // How the ``latest`` Add or Remove went, as the checked ``region`` shows
  // it, in one sentence for the status line. An Add succeeded only if its
  // Family has a row that can be tried; then the box is finished with it.
  const outcome = (region) => {
    const {name, added} = latest;
    if (added === null) {
      return `Removed ${name}.`;
    }
    const row = region.querySelector(`[data-family-remove="${added}"]`)?.closest("tr");
    if (!row) {
      return `Couldn't add ${name}.`;
    }
    if (row.dataset.familyReason) {
      return `${name} can't be tried: ${row.dataset.familyReason}.`;
    }
    pickBox?.finish(added);
    return `Added ${name}.`;
  };

  // The checked list ``field`` is in, inside the swapped ``region``: post
  // the list asked for if it differs (once this swap is done), else end
  // the wait as described above.
  const settle = (field, region) => {
    if (wanted !== null && !sameList(listOf(field), wanted)) {
      const list = wanted;
      // Unless the step changed meanwhile or another list was asked for.
      setTimeout(() => {
        if (wanted === list) {
          check(field, list);
        }
      });
      return;
    }
    wanted = null;
    if (latest !== null) {
      pickBox?.tell(outcome(region));
      latest = null;
    }
    if (refocus !== null) {
      const buttons = Array.from(region.querySelectorAll("[data-family-remove]"));
      const target = buttons[Math.min(refocus, buttons.length - 1)] || pickBox?.input;
      refocus = null;
      target?.focus();
    }
  };

  // Where and when the one-Family answer last closed under the pointer
  // (finish), or null. Closing it uncovers the page below, where a row's
  // Remove can lie just where Add was, so a second press made there at once
  // (a double click, or an impatient one while the check was on its way)
  // was meant for Add and does nothing (UI-R-011). A press anywhere else,
  // or later, works as usual, and a key press has no place (detail 0).
  const AGAIN = 500;
  const NEAR = 8;
  let closedAt = null;
  window.addEventListener("click", (event) => {
    if (closedAt !== null && event.detail > 0
        && performance.now() - closedAt.time < AGAIN
        && Math.abs(event.clientX - closedAt.x) <= NEAR
        && Math.abs(event.clientY - closedAt.y) <= NEAR) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);

  // The boxes already wired, so a swap that brings in a box wires only it.
  const wired = new WeakSet();

  // Wire one Find a Family box: its search, its answer and its keys.
  const setup = (box) => {
    if (wired.has(box)) {
      return;
    }
    wired.add(box);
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

    const open = () => {
      if (inBox()) {
        results.hidden = false;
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

    // Add (the Add a Family box only): put the DUID on the hidden list,
    // found again each time because a check replaces the region that holds
    // it, check the list, and say what happened in the box's reserved
    // status line. The results stay open and focus stays put (the check is
    // quiet), so several Families can be added in turn, until the answer's
    // only Family is added (finish).
    if (pickTarget) {
      // The last press on Add since the field was typed in: its DUID and,
      // for a pointer, its place. Null when the reader has typed since.
      let press = null;
      // The check confirmed the Add of ``duid``. If the answer shown lists
      // that one Family, nothing is left to add from it: close it and empty
      // the field for the next search. Any search still on its way goes
      // too (reset), so a late answer never opens the list again. The
      // results float over the page, so nothing below them moves
      // (UI-R-011). Focus goes to the field only from inside the box (an
      // Add reached by keyboard is about to be hidden), never from where
      // the reader moved on to; a field that has it is left alone, so the
      // page does not scroll. Focus alone never opens the results.
      const finish = (duid) => {
        const rows = results.querySelectorAll("li");
        if (press?.duid !== duid || rows.length !== 1
            || !rows[0].querySelector(`[data-family-pick="${duid}"]`)) {
          return;
        }
        if (press.place && !results.hidden) {
          closedAt = { ...press.place, time: performance.now() };
        }
        press = null;
        if (inBox() && document.activeElement !== input) {
          input.focus();
        }
        input.value = "";
        reset();
        say("");
      };
      pickBox = { tell, input, added, finish };
      results.addEventListener("click", (event) => {
        const button = event.target.closest("[data-family-pick]");
        const field = document.getElementById(pickTarget);
        if (!button || !field) {
          return;
        }
        press = {
          duid: String(BigInt(button.dataset.familyPick)),
          place: event.detail > 0 ? { x: event.clientX, y: event.clientY } : null,
        };
        tell(addDuid(field, button.dataset.familyPick, button.dataset.familyName));
      });
      // A new search starts afresh: the last Add's words no longer apply,
      // and its answer is not closed or emptied by that Add.
      input.addEventListener("input", () => {
        press = null;
        tell("");
      });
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
