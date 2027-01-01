/*
 * Choosing a reference by name (#2217; Sync UI spec, "Entity picker";
 * markup field_reference.html and picker_state.html). Change opens a panel
 * under its field, which asks the service for its list; Done puts the
 * entry chosen in the field, and Cancel leaves the field as it was.
 *
 * - The field's value is a hidden input, its proof another (pickers.py);
 *   Done writes both and says so with a change event, which config-form.js
 *   takes as an edit: Save follows, and the field's mark clears. Nothing
 *   above the list changes before (UI-R-011), so Save is unavailable
 *   while a panel is open ("choosing"): it would save the old value.
 * - One panel is open at a time, and every panel asks through the page's
 *   one form for it (cf-pick, page.html), a request like any other of the
 *   page's (module-requests.js), which names the region that gets the
 *   answer: the field's list, or the one entity looked up by its ID. While
 *   the service is asked, that region holds one that reads itself
 *   (sync.js); once the answer is there, it is taken out of it, which ends
 *   the reading.
 * - The form is filled in only when it can go (``send``). What is asked
 *   while its request, or a change, is out waits in ``wanted``, the latest
 *   of each kind, and goes after it. Each request notes its picker, as the
 *   form may be another's by the time the answer comes.
 * - The radios, the filter and the ID belong to that form too, so the
 *   page's own form neither sends nor counts them. ``changed`` tells
 *   config-form.js of a choice in an open panel, before leaving.
 *
 * What a picker's element remembers from one opening to the next:
 * pkOpening (which opening this is), pkPicked (the value selected, by the
 * person or as a look-up's answer, or null), pkLooked (the ID looked up
 * last, or null), pkPending (its answer is still to come), pkSince and
 * pkScrolled (the person selected something, or scrolled the list, since it
 * was asked for) and pkTop (where this script last left the list's scroll).
 */
(function () {
  "use strict";

  var sync = null;
  var COUNT_MS = 400; // after the last letter typed: then the count is said
  var counting = 0;
  var NAME_MAX = 40; // letters of a name in a line, which then has room for it
  var wanted = []; // what waits to be asked: {root, what, id, actor, opening}
  var asking = null; // the one of them that is being sent

  /** Wires the page, when it has pickers' form and sync.js is there. */
  function init() {
    sync = window.ParishKitSync;
    if (!sync || !document.querySelector("[data-picker-form]")) {
      return;
    }
    document.addEventListener("click", onClick);
    document.addEventListener("input", onInput);
    document.addEventListener("change", onChange);
    document.addEventListener("keydown", onKey);
    document.addEventListener("scroll", onScroll, true); // it doesn't bubble
    document.addEventListener("parishkit:drawn", function (event) {
      var root = rootOf(event.target);
      if (root) {
        answered(root, event.target.parentNode);
      }
    });
    window.ParishKitRequests.watch({
      test: function (form) {
        return form.hasAttribute("data-picker-form");
      },
      onStart: function (request) {
        request.data.asked = asking;
      },
      onAnswer: function (request) {
        var asked = request.data.asked;
        if (!asked.root.isConnected) {
          return;
        }
        var region = part(asked.root, asked.what);
        if (asked.what === "one" && asked.opening !== asked.root.pkOpening) {
          region.replaceChildren(); // the panel was closed since
          sync.say(part(asked.root, "one-status"), "");
        } else {
          answered(asked.root, region);
          keepFocus(request);
        }
      },
      onFail: function (request) {
        unanswered(request.data.asked);
        keepFocus(request);
      }
    });
    // What waits goes once nothing is in its way: any request of the page.
    window.ParishKitRequests.watch({ onAnswer: sendSoon, onFail: sendSoon, onCalledOff: sendSoon });
    document.addEventListener("close", sendSoon, true); // a dialog's
    window.ParishKitPicker = { changed: changed };
  }

  /* ---- The parts of a picker ---------------------------------------------- */

  /** The picker ``el`` is in, or null. */
  function rootOf(el) {
    return el.closest ? el.closest("[data-picker]") : null;
  }

  /** What a picker has marked data-picker-<name>, or the element <id>-<name>. */
  function part(root, name) {
    return root.querySelector("[data-picker-" + name + "]") ||
      document.getElementById(root.getAttribute("data-picker") + "-" + name);
  }

  /** Puts focus where the person's own press leads: the filter of the panel
      it opened, the button that closed panel belongs to, an ID to finish. */
  function goTo(root, name) {
    part(root, name).focus();
  }

  /** The hidden input that holds the field's value. */
  function valueOf(root) {
    return root.querySelector("[data-cf-reference]");
  }

  /** A picker's radios, in the list's order. */
  function choicesOf(root) {
    return Array.prototype.slice.call(root.querySelectorAll("[data-picker-choice]"));
  }

  /** The radio chosen now, or null. */
  function chosenIn(root) {
    return choicesOf(root).filter(function (radio) {
      return radio.checked;
    })[0] || null;
  }

  /** An ID as two are compared (references.py, Kind.key). */
  function keyOf(root, id) {
    return root.hasAttribute("data-picker-any-case") ? id.toLowerCase() : id;
  }

  /** The words an entry is filtered by: its name and its second line. */
  function wordsOf(radio) {
    return radio.closest("label").textContent.toLowerCase();
  }

  function isOpen(root) {
    return !part(root, "panel").hidden;
  }

  /** Whether an entry is the one the field holds. */
  function isNow(root, radio) {
    return keyOf(root, radio.value) === keyOf(root, valueOf(root).value);
  }

  /** Whether an open panel holds another choice than its field. */
  function changed() {
    return Array.prototype.some.call(document.querySelectorAll("[data-picker]"), function (root) {
      var chosen = isOpen(root) ? chosenIn(root) : null;
      return !!chosen && !isNow(root, chosen);
    });
  }

  /* ---- Opening and closing ------------------------------------------------- */

  /** Opens a picker's panel, closing any other, and asks for its list. */
  function open(root) {
    document.querySelectorAll("[data-picker]").forEach(function (other) {
      if (other !== root && isOpen(other)) {
        close(other);
      }
    });
    part(root, "panel").hidden = false;
    part(root, "change").setAttribute("aria-expanded", "true");
    part(root, "filter").value = "";
    part(root, "id").value = "";
    part(root, "one").replaceChildren();
    sync.say(part(root, "one-status"), "");
    root.pkOpening = (root.pkOpening || 0) + 1;
    root.pkPicked = root.pkLooked = null;
    root.pkPending = root.pkSince = false;
    holdSave();
    pick(root);
    filter(root);
    ask(root, "list");
    goTo(root, "filter");
  }

  /** Closes a panel, leaving the field as it is. */
  function close(root) {
    part(root, "panel").hidden = true;
    part(root, "change").setAttribute("aria-expanded", "false");
    holdSave();
  }

  /**
   * Makes Save unavailable exactly while a panel is open. One that went
   * with its type (config-form.js's showVariant) is closed first.
   */
  function holdSave() {
    var open = Array.prototype.filter.call(document.querySelectorAll("[data-picker]"), isOpen);
    var gone = open.filter(function (root) {
      return valueOf(root).matches(":disabled");
    })[0];
    if (gone) {
      close(gone);
      return;
    }
    document.querySelectorAll("button[data-reason-choosing]").forEach(function (save) {
      if (!!open.length !== sync.hasReason(save, "choosing")) {
        (open.length ? sync.addReason : sync.removeReason)(save, "choosing");
      }
    });
  }

  /**
   * Puts the entry chosen in the field, then closes the panel. An ID typed
   * that wasn't looked up, or whose answer is still to come with nothing
   * selected since, is said, never dropped without a word. The field's own
   * entry is written too: its proof may be what the field lacks ("Choose it
   * again"), and the service has it, whatever a mark says.
   */
  function done(root) {
    var chosen = chosenIn(root);
    var typed = part(root, "id").value.trim();
    var looked = keyOf(root, typed) === root.pkLooked;
    if (typed && (!looked || (root.pkPending && !root.pkSince))) {
      sync.say(part(root, "one-status"), looked ?
        root.getAttribute("data-picker-where") + " hasn't answered yet. Wait, or clear the ID." :
        "Look this ID up first, or clear it.", "error");
      goTo(root, "id");
      return;
    }
    var input = valueOf(root);
    close(root);
    if (chosen) {
      var label = chosen.closest("label");
      var sub = label.querySelector(".picker-sub");
      if (!isNow(root, chosen) || part(root, "error").textContent.trim()) {
        input.value = chosen.value; // else only its case could change
      }
      part(root, "proof").value = chosen.getAttribute("data-proof") || "";
      part(root, "name").textContent = chosen.value ? label.querySelector(".picker-name").textContent : "None chosen";
      part(root, "detail").textContent = sub ? sub.textContent : "";
      if (part(root, "missing")) {
        part(root, "missing").remove(); // it was about the one before
      }
      input.dispatchEvent(new Event("change", { bubbles: true }));
    }
    goTo(root, "change");
  }

  /* ---- Asking the service -------------------------------------------------- */

  /** The line that says how the list (or ``one``) stands. */
  function lineOf(root, what) {
    return part(root, what === "one" ? "one-status" : "count");
  }

  /** What that line says while the service is asked. */
  function working(root, what) {
    var where = root.getAttribute("data-picker-where");
    return what === "one" ? "Asking " + where + "…" : "Loading " + nouns(root, 2) + " from " + where + "…";
  }

  /**
   * Asks for a picker's list, or (``what`` "one") for the entity whose ID
   * was typed: now, or once nothing is in its way. The latest wins.
   */
  function ask(root, what, actor) {
    wanted = wanted.filter(function (each) {
      return each.root !== root || each.what !== what;
    });
    wanted.push({ root: root, what: what, id: part(root, "id").value, actor: actor || null, opening: root.pkOpening });
    if (what === "list") {
      part(root, "failed").hidden = true;
    }
    send();
    if (waits(root, what)) {
      sync.say(lineOf(root, what), working(root, what), "working");
    }
  }

  /** Whether a picker's request is still to be sent. */
  function waits(root, what) {
    return wanted.some(function (each) {
      return each.root === root && each.what === what;
    });
  }

  /** Sends what waits, after every script has seen what just ended. */
  function sendSoon() {
    window.setTimeout(send, 0);
  }

  /**
   * Sends the first that waits, through the page's one form for it, unless
   * that form's request or a change is out, or a dialog is open: then it is
   * called again when that ends. Nothing on the form changes before. A
   * panel that closed meanwhile asks nothing.
   */
  function send() {
    var form = document.querySelector("[data-picker-form]");
    wanted = wanted.filter(function (each) {
      return each.root.isConnected && isOpen(each.root) && each.opening === each.root.pkOpening;
    });
    if (!wanted.length || window.ParishKitRequests.writing() || sync.modalDialog()) {
      return;
    }
    asking = wanted.shift();
    var root = asking.root;
    var one = asking.what === "one";
    var line = lineOf(root, asking.what);
    form.setAttribute("action", root.getAttribute("data-picker-action"));
    form.setAttribute("data-inplace-region", part(root, asking.what).id);
    form.setAttribute("data-inplace-status", line.id);
    form.setAttribute("data-inplace-working", working(root, asking.what));
    form.elements.namedItem("kind").value = root.getAttribute("data-picker-kind");
    var typed = form.elements.namedItem("id");
    typed.disabled = !one;
    typed.value = one ? asking.id : "";
    sync.say(line, "");
    sync.submit(form, asking.actor);
    if (!sync.hasReason(form, "busy")) {
      unanswered(asking); // not sent: sync.js said why on the line
      sendSoon();
    }
  }

  /** No answer came, as the line says: a list's place says what to do, and
      an ID counts as not looked up. */
  function unanswered(asked) {
    var root = asked.root;
    if (!root.isConnected || asked.opening !== root.pkOpening) {
      return;
    }
    if (asked.what === "one") {
      root.pkLooked = null;
      root.pkPending = false;
    } else {
      failed(root);
    }
  }

  /**
   * An answer is in ``region``, or a read of it: says how it stands, and
   * once it is over keeps what it found alone, which ends the reading.
   */
  function answered(root, region) {
    var state = region.querySelector("[data-picker-state]");
    if (!state) {
      return;
    }
    var how = state.getAttribute("data-picker-state");
    var words = state.getAttribute("data-picker-words");
    var one = region === part(root, "one");
    var line = lineOf(root, one ? "one" : "list");
    if (how === "running") {
      sync.say(line, words, "working");
      if (!one) {
        leave(root); // the list that was there is gone
      } // else it is still there, and the person may just have scrolled it
      return;
    }
    if (one) {
      root.pkPending = false;
    }
    region.replaceChildren(state);
    region.querySelectorAll("[data-picker-choice]").forEach(function (radio) {
      radio.name = root.getAttribute("data-picker") + "-choice";
    });
    if (how === "failed") {
      sync.say(line, words, "error");
      if (!one) {
        failed(root);
      }
      return;
    }
    if (one) {
      var found = region.querySelector("[data-picker-choice]");
      if (found) {
        // A choice made since, or another ID typed, is newer than this one.
        var still = !root.pkSince && keyOf(root, part(root, "id").value.trim()) === root.pkLooked;
        // Who chose or scrolled since is pointing at the list: nothing moves.
        var busy = root.pkSince || root.pkScrolled || listOf(root).scrollTop !== root.pkTop;
        if (still) {
          root.pkPicked = found.value;
          found.checked = true;
        }
        if (busy) {
          makeUp(root, region.getBoundingClientRect().height);
        } else {
          show(root, found);
        }
        sync.say(line, "Found " + nameOf(found) + (busy || !still ? " at the top of the list" : "") +
          (still ? " and selected it. Done keeps it." : ". What is selected stays."), "ok");
      }
      return;
    }
    pick(root);
    filter(root);
    count(root);
  }

  /** An entry's name for a line, cut to what fits there. */
  function nameOf(radio) {
    var letters = Array.from(radio.closest("label").querySelector(".picker-name").textContent);
    return letters.length > NAME_MAX ? letters.slice(0, NAME_MAX - 1).join("").trim() + "…" : letters.join("");
  }

  /** The list didn't come: what to do about it stands in its place. */
  function failed(root) {
    part(root, "list").replaceChildren();
    part(root, "failed").hidden = false;
    filter(root);
  }

  /**
   * If a request took away the entry that had focus, says where
   * module-requests.js gives it back (``giveFocusBack``): the same entry in
   * the new list, or else the filter.
   */
  function keepFocus(request) {
    var root = request.data.asked.root;
    var was = request.focus && request.focus.el;
    if (!was || was.isConnected || !was.hasAttribute("data-picker-choice")) {
      return;
    }
    var same = choicesOf(root).filter(function (radio) {
      return keyOf(root, radio.value) === keyOf(root, was.value);
    })[0];
    request.target = sync.focusable(same) ? same : part(root, "filter");
  }

  /** Selects what the person selected since the panel opened, in a list
      drawn again too, or else the field's own entry. */
  function pick(root) {
    var now = keyOf(root, root.pkPicked === null ? valueOf(root).value : root.pkPicked);
    choicesOf(root).forEach(function (radio) {
      radio.checked = keyOf(root, radio.value) === now;
    });
    if (chosenIn(root)) {
      show(root, chosenIn(root));
    }
  }

  /** Scrolls the list to an entry: the third row in view, never moving the
      page; the last is cut, as without a scroll (picker.css). */
  function show(root, radio) {
    var list = listOf(root);
    var row = radio.closest("label").getBoundingClientRect();
    list.scrollTop += row.top - list.getBoundingClientRect().top - 2 * row.height;
    leave(root);
  }

  /** The part of the panel that scrolls. */
  function listOf(root) {
    return root.querySelector(".picker-scroll");
  }

  /** Notes where the list's scroll is now, which the person didn't do. */
  function leave(root) {
    root.pkTop = listOf(root).scrollTop;
  }

  /** Makes up for ``height`` added at the top of the list, so that no row
      moves; one too short to scroll so far gets room under it. */
  function makeUp(root, height) {
    var list = listOf(root);
    var to = list.scrollTop + height;
    list.style.setProperty("--picker-room", list.clientHeight + "px");
    var room = Math.max(0, Math.ceil(to + 2 * list.clientHeight - list.scrollHeight));
    list.style.setProperty("--picker-room", room + "px");
    list.scrollTop = to;
    leave(root);
  }

  /* ---- The list ------------------------------------------------------------ */

  /** Shows only the entries that hold the words typed. */
  function filter(root) {
    var typed = part(root, "filter").value.trim();
    var words = typed.toLowerCase();
    var unset = root.querySelector("[data-picker-unset]");
    var all = part(root, "list").querySelectorAll("li");
    var shown = 0;
    all.forEach(function (item) {
      item.hidden = wordsOf(item.querySelector("input")).indexOf(words) < 0;
      shown += item.hidden ? 0 : 1;
    });
    if (unset) {
      unset.hidden = words !== "";
    }
    var empty = part(root, "empty");
    var loaded = part(root, "list").querySelector('[data-picker-state="done"]');
    empty.hidden = !loaded || shown > 0;
    empty.textContent = empty.hidden ? "" : all.length ?
      "No " + nouns(root, 2) + " match “" + typed + "”." :
      "The account Sync uses has no " + nouns(root, 2) + " on its list.";
    listOf(root).style.removeProperty("--picker-room"); // ``makeUp``'s
    leave(root);
  }

  function nouns(root, number) {
    return root.getAttribute("data-picker-noun") + (number === 1 ? "" : "s");
  }

  /** Says how many entries there are, or are shown, on the panel's line. */
  function count(root) {
    var all = part(root, "list").querySelectorAll("li");
    if (!part(root, "list").querySelector('[data-picker-state="done"]')) {
      return; // it still says how the list stands
    }
    var shown = Array.prototype.filter.call(all, function (item) {
      return !item.hidden;
    }).length;
    var words = part(root, "filter").value.trim() ? shown + " of " + all.length + " shown." :
      all.length + " " + nouns(root, all.length) + ".";
    var listed = !valueOf(root).value || choicesOf(root).some(function (radio) {
      return isNow(root, radio);
    });
    sync.say(part(root, "count"), words + (listed ? "" : " The one chosen now isn't on this list."));
  }

  /* ---- Events ---------------------------------------------------------------- */

  /** Whether a control is unavailable (UI-R-013). */
  function unavailable(el) {
    return el.hasAttribute("data-unavailable") || el.getAttribute("aria-disabled") === "true";
  }

  function onClick(event) {
    var button = event.target.closest ? event.target.closest("button") : null;
    if (button && button.hasAttribute("data-cf-remove")) {
      holdSave(); // an item went, with its panel
      return;
    }
    var root = button && rootOf(button);
    if (!root || unavailable(button)) {
      return;
    }
    if (button.hasAttribute("data-picker-change")) {
      if (isOpen(root)) {
        done(root);
      } else {
        open(root);
      }
    } else if (button.hasAttribute("data-picker-done")) {
      done(root);
    } else if (button.hasAttribute("data-picker-cancel")) {
      close(root);
      goTo(root, "change");
    } else if (button.hasAttribute("data-picker-again")) {
      ask(root, "list");
      goTo(root, "filter");
    } else if (button.hasAttribute("data-picker-look")) {
      look(root);
    }
  }

  function onChange(event) {
    var root = rootOf(event.target);
    if (event.target.hasAttribute("data-cf-type")) {
      holdSave();
    } else if (root && event.target.hasAttribute("data-picker-choice")) {
      root.pkPicked = event.target.value;
      root.pkSince = true;
    }
  }

  /** The person scrolled a list, unless it is where this script left it. */
  function onScroll(event) {
    var root = rootOf(event.target);
    if (root && listOf(root).scrollTop !== root.pkTop) {
      root.pkScrolled = true;
    }
  }

  /** Looks up the ID typed, if there is one. What the last look-up found
      goes; if it was selected, the field's own entry is again. */
  function look(root) {
    var typed = part(root, "id").value.trim();
    if (typed) {
      part(root, "one").replaceChildren();
      if (!chosenIn(root)) {
        root.pkPicked = null;
        pick(root);
      }
      root.pkLooked = keyOf(root, typed);
      root.pkPending = true;
      root.pkSince = root.pkScrolled = false;
      filter(root); // with no more room under the list than it needs
      ask(root, "one", part(root, "look"));
    } else {
      sync.say(part(root, "one-status"), "Enter an ID first.", "error");
      goTo(root, "id");
    }
  }

  function onInput(event) {
    var root = rootOf(event.target);
    if (!root || !event.target.hasAttribute("data-picker-filter")) {
      return;
    }
    filter(root);
    window.clearTimeout(counting);
    counting = window.setTimeout(function () {
      count(root);
    }, COUNT_MS);
  }

  /**
   * Enter in the filter sends nothing, and in the ID looks it up; Down
   * goes from the filter to the list; Escape empties the filter.
   */
  function onKey(event) {
    var el = event.target;
    var root = rootOf(el);
    if (!root || el.form !== document.querySelector("[data-picker-form]")) {
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      if (el.hasAttribute("data-picker-id") && !unavailable(part(root, "look"))) {
        look(root);
      }
      return;
    }
    if (!el.hasAttribute("data-picker-filter")) {
      return;
    }
    if (event.key === "Escape" && el.value) {
      event.preventDefault();
      el.value = "";
      filter(root);
      count(root);
    } else if (event.key === "ArrowDown") {
      var shown = choicesOf(root).filter(function (radio) {
        return radio.getClientRects().length;
      });
      var to = shown.filter(function (radio) {
        return radio.checked;
      })[0] || shown[0];
      if (to) {
        event.preventDefault();
        to.focus();
      }
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
