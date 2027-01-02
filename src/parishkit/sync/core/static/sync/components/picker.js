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
 * was asked for), pkTop (where this script last left the list's scroll), and
 * pkDrawn and pkMoved (when a new list last took the old one's place, and the
 * rows that came into view or moved there with it), and pkMark and pkAnew (the
 * mark of the last answer, and that a choice went with the one before:
 * ``renew``).
 *
 * The list of the last opening stands in <id>-before, where it can be used,
 * until a new one came to <id>-list; if none comes, it stays (``listed``).
 *
 * A picker for several (data-picker-several) works alike, with checkboxes:
 *
 * - The field's chips are its value: ``write`` puts their IDs in the hidden
 *   input, one per line, and their proofs in the other. A chip that is
 *   removed stays in its place, struck out, until Done or an
 *   answer that draws the form again (a save, a Preview).
 * - pkTicks holds what the person ticked or unticked since the panel opened,
 *   by the ID's key: {on, row}. An entry without one is ticked if the field
 *   holds it (``isTicked``). So ticks outlive a filter, and a list that is
 *   drawn again. The checkboxes have no name, so no request sends them.
 * - What was looked up by its ID and is ticked stands in data-picker-kept
 *   once another ID is looked up.
 * - Of the checkboxes only pkActive takes Tab; arrows move from it.
 */
(function () {
  "use strict";

  var sync = null;
  var COUNT_MS = 400; // after the last letter typed: then the count is said
  var counting = 0;
  var AIM_MS = 400; // after rows moved: a press then was aimed before
  var NAME_MAX = 40; // letters of a name in a line, which then has room for it
  var FIRST = 12; // chips shown until Show all (picker.css, picker_chips.html)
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
    document.addEventListener("focusin", onFocus);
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
        if (asked.what === "one" && !isWanted(asked)) {
          region.replaceChildren();
          if (!waits(asked.root, "one")) {
            sync.say(part(asked.root, "one-status"), "");
          }
        } else {
          answered(asked.root, region);
        }
      },
      onFail: function (request) {
        unanswered(request.data.asked);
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

  /** Where the list stands: the last opening's until a new one came, or the
      region that the service's answers come to. */
  function listed(root) {
    var before = part(root, "before");
    return before.firstChild ? before : part(root, "list");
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
  function wordsOf(item) {
    item.pkWords = item.pkWords || item.textContent.toLowerCase();
    return item.pkWords;
  }

  /** Whether a picker is for several. */
  function several(root) {
    return root.hasAttribute("data-picker-several");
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
      if (!isOpen(root)) {
        return false;
      }
      if (several(root)) {
        var held = heldIn(root);
        return Object.keys(root.pkTicks).some(function (key) {
          return root.pkTicks[key].on !== !!held[key];
        });
      }
      var chosen = chosenIn(root);
      return !!chosen && !isNow(root, chosen);
    });
  }

  /* ---- The value of a field for several: its chips ------------------------- */

  /** All chips, those removed too. */
  function chipsOf(root) {
    return Array.prototype.slice.call(root.querySelectorAll("[data-picker-chip]"));
  }

  function idOf(chip) {
    return chip.getAttribute("data-picker-chip");
  }

  function isRemoved(chip) {
    return chip.hasAttribute("data-chip-removed");
  }

  /** What the field holds: its chips that aren't removed, by key. */
  function heldIn(root) {
    var held = Object.create(null);
    chipsOf(root).forEach(function (chip) {
      if (!isRemoved(chip)) {
        held[keyOf(root, idOf(chip))] = chip;
      }
    });
    return held;
  }

  /** What is chosen with the panel's ticks: the keys, as an object. */
  function chosenKeys(root) {
    var keys = heldIn(root);
    Object.keys(root.pkTicks).forEach(function (key) {
      if (root.pkTicks[key].on) {
        keys[key] = true;
      } else {
        delete keys[key];
      }
    });
    return keys;
  }

  /**
   * Writes the chips to the field's inputs and says how many there are. What
   * was stored keeps its order, so putting a chip back leaves no change.
   */
  function write(root) {
    var input = valueOf(root);
    var chips = chipsOf(root);
    var held = chips.filter(function (chip) {
      return !isRemoved(chip);
    });
    var ids = held.map(idOf);
    var stored = input.getAttribute("data-initial").split("\n");
    var now = new Set(ids);
    input.value = Array.from(new Set(stored.filter(function (id) {
      return now.has(id);
    }).concat(ids))).join("\n");
    part(root, "proof").value = held.map(function (chip) {
      return chip.getAttribute("data-proof");
    }).filter(Boolean).join("\n");
    var gone = chips.length - held.length;
    sync.say(part(root, "number"), (held.length ? held.length + " chosen" : "None chosen") +
      (gone ? ", " + gone + " removed" : ""));
    told(root);
  }

  /** What is chosen was written: the button's word fits it, and the form
      hears of it. */
  function told(root) {
    var input = valueOf(root);
    part(root, "verb").textContent = input.value ? "Change" : "Choose";
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  /** Strikes a chip out, or puts it back; an open list's tick follows. */
  function toggleChip(root, chip) {
    var removed = !isRemoved(chip);
    var button = chip.querySelector("[data-picker-remove]");
    chip.toggleAttribute("data-chip-removed", removed);
    chip.querySelector("[data-chip-struck]").hidden = !removed;
    button.setAttribute("aria-label", (removed ? "Put back " : "Remove ") +
      chip.querySelector("[data-chip-name]").textContent);
    button.title = removed ? "Put back" : "Remove";
    write(root);
    if (isOpen(root)) {
      delete root.pkTicks[keyOf(root, idOf(chip))];
      pick(root);
      count(root);
    }
  }

  /** A chip for an entry of the list: as the service shows it now. */
  function chipFor(entry, was) {
    var chip = document.getElementById("cf-chip").content.firstElementChild.cloneNode(true);
    var label = entry.closest("label");
    var name = label.querySelector(".picker-name").textContent;
    chip.setAttribute("data-picker-chip", entry.value);
    chip.setAttribute("data-proof", entry.getAttribute("data-proof"));
    chip.querySelector("[data-chip-name]").textContent = name;
    chip.querySelector("[data-chip-detail]").textContent = label.querySelector(".picker-sub").textContent;
    chip.querySelector("[data-picker-remove]").setAttribute("aria-label", "Remove " + name);
    if (was) {
      chip.querySelector(".picker-chip-words").append(" ", was);
    }
    return chip;
  }

  /**
   * Draws the field's chips from the panel's ticks (Done). One that the
   * service showed is drawn anew, so it is no longer marked as missing; one
   * that it didn't show stays as it is.
   */
  function redraw(root) {
    var keys = chosenKeys(root);
    var entries = Object.create(null);
    choicesOf(root).forEach(function (entry) {
      entries[keyOf(root, entry.value)] = entry;
    });
    var refused = part(root, "error").textContent.trim();
    var chips = [];
    var drawn = Object.create(null);
    chipsOf(root).forEach(function (chip) {
      var key = keyOf(root, idOf(chip));
      if (!keys[key]) {
        return;
      }
      drawn[key] = true;
      // One ticked again isn't removed any more, even if a newer list lacks it.
      var entry = entries[key] || (isRemoved(chip) ? root.pkTicks[key].row : null);
      if (entry) {
        var id = idOf(chip);
        chip = chipFor(entry, chip.querySelector("[data-chip-was]"));
        if (!refused) {
          chip.setAttribute("data-picker-chip", id); // only its case could differ
        }
      }
      chips.push(chip);
    });
    Object.keys(keys).forEach(function (key) {
      if (!drawn[key]) {
        chips.push(chipFor(entries[key] || root.pkTicks[key].row));
      }
    });
    var bearers = Object.create(null);
    var order = new Intl.Collator();
    chips.forEach(function (chip) {
      chip.pkName = chip.querySelector("[data-chip-name]").textContent;
      bearers[chip.pkName] = (bearers[chip.pkName] || 0) + 1;
    });
    chips.sort(function (a, b) {
      return order.compare(a.pkName, b.pkName);
    });
    chips.forEach(function (chip) {
      chip.querySelector("[data-chip-detail]").hidden = bearers[chip.pkName] < 2;
    });
    var missing = chips.filter(function (chip) {
      return chip.classList.contains("picker-chip-missing");
    });
    var others = chips.filter(function (chip) {
      return missing.indexOf(chip) < 0;
    });
    part(root, "gone").hidden = !missing.length;
    part(root, "gone").querySelector("ul").replaceChildren.apply(part(root, "gone").querySelector("ul"), missing);
    part(root, "chips").replaceChildren.apply(part(root, "chips"), others);
    everyChip(root, part(root, "every").getAttribute("aria-expanded") === "true");
    write(root);
  }

  /** Shows all chips, or the first ones (picker.css) with how many there are. */
  function everyChip(root, every) {
    var button = part(root, "every");
    var number = part(root, "chips").children.length;
    button.hidden = number <= FIRST;
    button.setAttribute("aria-expanded", String(every));
    button.textContent = every ? "Show fewer" : "Show all " + chipsOf(root).length;
    part(root, "chips").classList.toggle("picker-first", !every);
  }

  /* ---- The checkboxes of a picker for several ------------------------------- */

  /** The entries in view of the filter, in order. */
  function shownIn(root) {
    return choicesOf(root).filter(function (entry) {
      return !entry.closest("li").hidden;
    });
  }

  /** Ticks or unticks ``entries``, as the person wants. */
  function tick(root, entries, on) {
    entries.forEach(function (entry) {
      root.pkTicks[keyOf(root, entry.value)] = { on: on, row: entry };
    });
    root.pkSince = true;
    root.pkAnew = false;
    pick(root);
  }

  /** Makes an answer's radios checkboxes, which none of them can send. */
  function dressBoxes(region) {
    region.querySelectorAll("[data-picker-choice]").forEach(function (entry) {
      entry.type = "checkbox";
      entry.tabIndex = -1;
    });
  }

  /** Makes one checkbox the list's Tab stop: ``entry``, or the one that was,
      or the first if that isn't shown. */
  function activate(root, entry) {
    var was = root.pkActive;
    if (!entry) {
      entry = was && was.isConnected && !was.closest("li").hidden ? was : shownIn(root)[0] || null;
    }
    if (was) {
      was.tabIndex = -1;
    }
    if (entry) {
      entry.tabIndex = 0;
    }
    root.pkActive = entry;
  }

  /** Keeps what was looked up and ticked in view, under what comes next. */
  function keep(root) {
    var kept = part(root, "kept");
    var there = Object.create(null);
    var found = part(root, "one").querySelector("li");
    [listed(root), kept].forEach(function (place) {
      place.querySelectorAll("[data-picker-choice]").forEach(function (entry) {
        there[keyOf(root, entry.value)] = true;
      });
    });
    var box = found && found.querySelector("input");
    if (box && box.checked && !there[keyOf(root, box.value)]) {
      kept.prepend(found);
    }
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
    var last = part(root, "list").querySelector('[data-picker-state="done"]');
    if (last) {
      part(root, "before").replaceChildren(last);
    }
    root.pkOpening = (root.pkOpening || 0) + 1;
    root.pkPicked = root.pkLooked = null;
    root.pkPending = root.pkSince = root.pkAnew = false;
    root.pkTicks = Object.create(null);
    if (several(root)) {
      part(root, "kept").replaceChildren();
      listOf(root).scrollTop = 0;
    }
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
    if (typed && (!looked || (root.pkPending && (several(root) || !root.pkSince)))) {
      sync.say(part(root, "one-status"), looked ? unansweredWords(root) : "Look this ID up first, or clear it.", "error");
      goTo(root, "id");
      return;
    }
    var input = valueOf(root);
    close(root);
    if (several(root)) {
      if (choicesOf(root).length || Object.keys(root.pkTicks).length) {
        redraw(root); // else no list came: the field stays as it is
      }
    } else if (chosen) {
      var label = chosen.closest("label");
      var sub = label.querySelector(".picker-sub");
      var same = isNow(root, chosen);
      if (!same || part(root, "error").textContent.trim()) {
        input.value = chosen.value; // else only its case could change
      }
      part(root, "proof").value = chosen.getAttribute("data-proof") || "";
      part(root, "name").textContent = chosen.value ? label.querySelector(".picker-name").textContent : "None chosen";
      part(root, "detail").textContent = sub ? sub.textContent : "";
      if (part(root, "missing")) {
        part(root, "missing").remove(); // it was about the one before
      }
      if (part(root, "was") && !same) {
        part(root, "was").remove();
      }
      told(root);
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

  /** Whether what was asked is still wanted: in the same opening, and of IDs
      the one looked up last, which clearing it calls off. */
  function isWanted(asked) {
    var root = asked.root;
    return root.isConnected && asked.opening === root.pkOpening &&
      (asked.what === "list" || keyOf(root, asked.id.trim()) === root.pkLooked);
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
      return isOpen(each.root) && isWanted(each);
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
    if (!isWanted(asked)) {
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
   * ``state`` came with another mark than the answer before it: the service
   * is asked with another credential or for another organization now, where a
   * number may be another ministry's. So every row from before goes, and what
   * was chosen among them, which the line then says (``count``). The server
   * refuses what the field already took from them (pickers.py).
   */
  function renew(root, state) {
    var mark = state.getAttribute("data-picker-mark");
    var was = root.pkMark;
    root.pkMark = mark;
    if (!was || was === mark) {
      return;
    }
    var active = document.activeElement;
    var inside = root.contains(active) && active.hasAttribute("data-picker-choice");
    var gone = function (name) {
      var old = part(root, name).querySelector('[data-picker-state="done"]');
      if (!old || old.getAttribute("data-picker-mark") === mark) {
        return false;
      }
      old.remove();
      return true;
    };
    gone("before");
    if (gone("list")) {
      ask(root, "list");
    }
    if (gone("one")) {
      root.pkLooked = null;
      sync.say(part(root, "one-status"), "");
    }
    if (several(root)) {
      part(root, "kept").replaceChildren();
    }
    root.pkAnew = root.pkPicked !== null || Object.keys(root.pkTicks).length > 0;
    root.pkPicked = null;
    root.pkTicks = Object.create(null);
    root.pkSince = false;
    // A press on the way was aimed at a row that is gone (``missed``).
    root.pkDrawn = performance.now();
    root.pkMoved = Array.from(state.querySelectorAll("[data-picker-choice]")).map(function (entry) {
      return keyOf(root, entry.value);
    });
    filter(root);
    if (inside && !active.isConnected) {
      sync.refocus(part(root, "filter"));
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
    renew(root, state);
    var how = state.getAttribute("data-picker-state");
    var words = state.getAttribute("data-picker-words");
    var one = region === part(root, "one");
    var line = lineOf(root, one ? "one" : "list");
    if (how === "running") {
      sync.say(line, words, "working");
      return; // a list may still be there, and the person just have scrolled it
    }
    if (one) {
      root.pkPending = false;
    }
    region.replaceChildren(state);
    if (several(root)) {
      dressBoxes(region);
    } else {
      region.querySelectorAll("[data-picker-choice]").forEach(function (radio) {
        radio.name = root.getAttribute("data-picker") + "-choice";
      });
    }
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
        // Another ID typed, or a choice made since, is newer than this one.
        // Of several, no choice takes another's place.
        var still = keyOf(root, part(root, "id").value.trim()) === root.pkLooked &&
          (several(root) || !root.pkSince);
        // Who chose or scrolled since is pointing at the list: nothing moves.
        var busy = root.pkSince || root.pkScrolled || listOf(root).scrollTop !== root.pkTop;
        if (several(root)) {
          if (still) {
            tick(root, [found], true);
          } else {
            pick(root); // it may be chosen already
          }
          activate(root);
          count(root);
        } else if (still) {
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
    dressList(root);
    count(root);
  }

  /** Where each row in ``place`` (the last opening's list, or the new one)
      starts, from the top edge of what is in view, by its entry's key: all
      that the filter leaves, or only those ``inView``. */
  function rowsIn(root, place, inView) {
    var view = listOf(root).getBoundingClientRect();
    var rows = new Map();
    place.querySelectorAll("li:not([hidden])").forEach(function (item) {
      var box = item.getBoundingClientRect();
      if (!inView || box.bottom >= view.top + 1 && box.top <= view.bottom - 1) {
        rows.set(keyOf(root, item.querySelector("[data-picker-choice]").value), box.top - view.top);
      }
    });
    return rows;
  }

  /**
   * Ticks and filters a list that came. It takes the place of the last
   * opening's, if that stands there, and focus stays. One row in view that
   * both have stays where it is: the one under the pointer, as the person may
   * be pressing it, or else the one in focus, or the first. What moved all the
   * same is noted for ``onClick``.
   */
  function dressList(root) {
    var before = part(root, "before");
    var focused = before.contains(document.activeElement) ? document.activeElement : null;
    var pointed = before.querySelector("li:hover [data-picker-choice]");
    var top = listOf(root).scrollTop;
    var had = !!before.firstChild;
    var were = rowsIn(root, before, true);
    before.replaceChildren();
    pick(root);
    filter(root);
    if (had) {
      listOf(root).scrollTop = top;
      leave(root);
      var list = part(root, "list");
      var now = rowsIn(root, list);
      var stays = [pointed, focused].filter(Boolean).map(function (entry) {
        return keyOf(root, entry.value);
      }).concat(Array.from(were.keys())).filter(function (key) {
        return were.has(key) && now.has(key);
      })[0];
      if (stays !== undefined) {
        makeUp(root, now.get(stays) - were.get(stays));
      }
      root.pkDrawn = performance.now();
      root.pkMoved = [];
      rowsIn(root, list, true).forEach(function (at, key) {
        if (!were.has(key) || Math.abs(at - were.get(key)) >= 1) {
          root.pkMoved.push(key);
        }
      });
    }
    if (focused) {
      sync.refocus(standIn(root, focused));
    }
  }

  /** Whether a press (``event``) was aimed at what stood there before: its row
      came there with the new list, a moment ago. A key aims at no place. */
  function missed(root, event) {
    var item = event.detail && root.pkMoved && performance.now() - root.pkDrawn < AIM_MS &&
      part(root, "list").contains(event.target) && event.target.closest("li");
    return !!item && root.pkMoved.indexOf(keyOf(root, item.querySelector("[data-picker-choice]").value)) >= 0;
  }

  /** An entry's name for a line, cut to what fits there. */
  function nameOf(radio) {
    var letters = Array.from(radio.closest("label").querySelector(".picker-name").textContent);
    return letters.length > NAME_MAX ? letters.slice(0, NAME_MAX - 1).join("").trim() + "…" : letters.join("");
  }

  /**
   * The list didn't come, and its line says why. The last opening's stays,
   * with its ticks, and is called so; without one, what to do about it stands
   * in its place.
   */
  function failed(root) {
    var note = part(root, "failed");
    var stale = !!part(root, "before").firstChild;
    var why = part(root, "count-outcome").textContent.trim();
    part(root, "list").replaceChildren();
    note.classList.toggle("picker-stale", stale);
    note.querySelector("p").textContent = stale ? why + " This is the list from before." :
      "The list couldn't be loaded. What is chosen now stays.";
    note.hidden = false;
    if (stale) {
      sync.say(part(root, "count"), "The list couldn't be loaded again. This is the one from before.", "error");
    }
    filter(root);
  }

  /** What has focus once the entry ``was`` is gone: the same one in the new
      list, or else the filter. */
  function standIn(root, was) {
    var same = choicesOf(root).filter(function (entry) {
      return keyOf(root, entry.value) === keyOf(root, was.value);
    })[0];
    return sync.focusable(same) ? same : part(root, "filter");
  }

  /** Selects what the person selected since the panel opened, in a list
      drawn again too, or else the field's own entry. Of several, every one
      that is chosen, wherever it stands. */
  function pick(root) {
    if (several(root)) {
      var keys = chosenKeys(root);
      choicesOf(root).forEach(function (entry) {
        entry.checked = !!keys[keyOf(root, entry.value)];
      });
      return;
    }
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

  /** Makes up for ``height`` added above the rows in view (or taken away, if
      it is negative), so that they don't move; a list too short to scroll so
      far gets room under it. */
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
    var all = listed(root).querySelectorAll("li");
    var shown = 0;
    all.forEach(function (item) {
      item.hidden = wordsOf(item).indexOf(words) < 0;
      shown += item.hidden ? 0 : 1;
    });
    if (several(root)) {
      activate(root);
    }
    if (unset) {
      unset.hidden = words !== "";
    }
    var empty = part(root, "empty");
    var loaded = listed(root).querySelector('[data-picker-state="done"]');
    empty.hidden = !loaded || shown > 0;
    empty.textContent = empty.hidden ? "" : all.length ?
      "No " + nouns(root, 2) + " match “" + typed + "”." :
      root.getAttribute("data-picker-none");
    listOf(root).style.removeProperty("--picker-room"); // ``makeUp``'s
    leave(root);
  }

  function nouns(root, number) {
    return root.getAttribute(number === 1 ? "data-picker-noun" : "data-picker-nouns");
  }

  /** What the line says of what is chosen of several: of all of it, also what
      the filter hides and what isn't on the list, as it may be missing. */
  function chosenWords(root) {
    var keys = chosenKeys(root);
    var number = Object.keys(keys).length;
    choicesOf(root).forEach(function (entry) {
      delete keys[keyOf(root, entry.value)];
    });
    var off = Object.keys(keys);
    var missing = off.every(function (key) {
      return keys[key] !== true && keys[key].classList.contains("picker-chip-missing");
    });
    var all = off.length || part(root, "filter").value.trim() ? " in all" : "";
    if (number === 1 && off.length) {
      return " 1 chosen. It " + (missing ? "can't be found." : "isn't on this list.");
    }
    var words = " " + (number || "None") + " chosen" + (number ? all : "") + ".";
    if (off.length) {
      words += " " + off.length + " of them " +
        (missing ? "can't be found." : off.length === 1 ? "isn't on this list." : "aren't on this list.");
    }
    return words;
  }

  /** Says the count once the person pauses. */
  function countSoon(root) {
    window.clearTimeout(counting);
    counting = window.setTimeout(function () {
      count(root);
    }, COUNT_MS);
  }

  /** Says how many entries there are, or are shown, on the panel's line. */
  function count(root) {
    var all = listed(root).querySelectorAll("li");
    var reads = part(root, "list").querySelector('[data-picker-state="running"]');
    if (reads || waits(root, "list") || !listed(root).querySelector('[data-picker-state="done"]')) {
      return; // it still says how the list stands
    }
    var shown = Array.prototype.filter.call(all, function (item) {
      return !item.hidden;
    }).length;
    var words = part(root, "filter").value.trim() ? shown + " of " + all.length + " shown." :
      all.length + " " + nouns(root, all.length) + ".";
    var anew = root.pkAnew ? " This is another list now: choose again." : "";
    if (several(root)) {
      sync.say(part(root, "count"), words + chosenWords(root) + anew);
      return;
    }
    var has = !valueOf(root).value || choicesOf(root).some(function (radio) {
      return isNow(root, radio);
    });
    sync.say(part(root, "count"), words + (has ? "" : " The one chosen now isn't on this list.") + anew);
  }

  /* ---- Events ---------------------------------------------------------------- */

  /** Whether a control is unavailable (UI-R-013). */
  function unavailable(el) {
    return el.hasAttribute("data-unavailable") || el.getAttribute("aria-disabled") === "true";
  }

  function onClick(event) {
    var button = event.target.closest ? event.target.closest("button") : null;
    var picker = rootOf(event.target);
    if (picker && missed(picker, event)) {
      event.preventDefault(); // it ticks nothing
      return;
    }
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
    } else if (button.hasAttribute("data-picker-remove") && event.detail < 2) {
      toggleChip(root, button.closest("li")); // a double click removes once
    } else if (button.hasAttribute("data-picker-every")) {
      everyChip(root, button.getAttribute("aria-expanded") !== "true");
    } else if (button.hasAttribute("data-picker-all") || button.hasAttribute("data-picker-clear")) {
      // Of the list alone: the filter never hides what stands above it.
      tick(root, shownIn(root).filter(function (entry) {
        return listed(root).contains(entry);
      }), button.hasAttribute("data-picker-all"));
      count(root);
    }
  }

  function onChange(event) {
    var root = rootOf(event.target);
    if (event.target.hasAttribute("data-cf-type")) {
      holdSave();
    } else if (root && several(root) && event.target.hasAttribute("data-picker-choice")) {
      tick(root, [event.target], event.target.checked);
      countSoon(root);
    } else if (root && event.target.hasAttribute("data-picker-choice")) {
      root.pkPicked = event.target.value;
      root.pkSince = true;
      root.pkAnew = false;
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
      goes; if it was selected, the field's own entry is again. Of several,
      one waits for the one before, as both are wanted. */
  function look(root) {
    var typed = part(root, "id").value.trim();
    if (typed && several(root) && root.pkPending) {
      sync.say(part(root, "one-status"), unansweredWords(root), "error");
    } else if (typed) {
      if (several(root)) {
        keep(root);
      }
      part(root, "one").replaceChildren();
      if (!several(root) && !chosenIn(root)) {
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

  /** What is said where a look-up's answer has to come first. */
  function unansweredWords(root) {
    return root.getAttribute("data-picker-where") + " hasn't answered yet. Wait, or clear the ID.";
  }

  function onInput(event) {
    var root = rootOf(event.target);
    if (root && event.target.hasAttribute("data-picker-id") && root.pkPending && !event.target.value.trim()) {
      root.pkLooked = null; // clearing the ID calls its look-up off
      root.pkPending = false;
      part(root, "one").replaceChildren();
      sync.say(part(root, "one-status"), "");
    }
    if (!root || !event.target.hasAttribute("data-picker-filter")) {
      return;
    }
    filter(root);
    countSoon(root);
  }

  /**
   * Enter in the filter sends nothing, and in the ID looks it up; Down
   * goes from the filter to the list; Escape empties the filter. Among
   * checkboxes Down, Up, Home and End move, and Up from the first one goes
   * back to the filter; radios do as the browser has them.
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
    var to = null;
    if (el.hasAttribute("data-picker-choice") && several(root)) {
      to = beside(root, el, event.key);
    } else if (!el.hasAttribute("data-picker-filter")) {
      return;
    } else if (event.key === "Escape" && el.value) {
      event.preventDefault();
      el.value = "";
      filter(root);
      count(root);
    } else if (event.key === "ArrowDown" && several(root)) {
      to = root.pkActive;
    } else if (event.key === "ArrowDown") {
      var shown = choicesOf(root).filter(function (radio) {
        return radio.getClientRects().length;
      });
      to = shown.filter(function (radio) {
        return radio.checked;
      })[0] || shown[0];
    }
    if (to) {
      event.preventDefault();
      to.focus();
    }
  }

  /** Where a key leads from a checkbox: another one, the filter, or null. */
  function beside(root, el, key) {
    var shown = shownIn(root);
    var at = shown.indexOf(el);
    var to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: shown.length - 1 }[key];
    if (to === undefined) {
      return null;
    }
    return to < 0 ? part(root, "filter") : shown[Math.min(to, shown.length - 1)];
  }

  /** The checkbox that has focus is the list's Tab stop. */
  function onFocus(event) {
    var root = rootOf(event.target);
    if (root && several(root) && event.target.hasAttribute("data-picker-choice")) {
      activate(root, event.target);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
