/*
 * The requests of a module's page (#2216 2b; modules spec, "Changes go
 * first; reads never hold a change"), so none lands on a part of the page
 * another has replaced or is about to (UI-R-010). Every in-place request
 * of the page passes here: config-form.js's (Save, Revert, Reset, the
 * switch, History's paging, Rows per page and Compare) and
 * collection-table.js's (a table's reads and changes). sync.js only
 * carries a request; this script owns its whole life.
 *
 * Owners, one each, so no two scripts write the same state:
 *
 * - status lines: sync.js's renderer draws every line from its last
 *   outcome (ParishKitSync.say, moveOutcome) and its controls' reasons;
 *   no page script writes a line's text or sets aria-disabled (a test
 *   holds them to it);
 * - availability: sync.js's reason set (addReason, removeReason); this
 *   script adds and removes only "wait", config-form.js the reload lock
 *   and the switch's maintenance, each component its own prerequisites;
 * - the acting control: the request carries it (``request.actor``: its
 *   submitter, or the control a page script submitted the form for with
 *   ParishKitSync.submit), and sync.js shows it busy;
 * - focus after a request: this script alone (step 3 below);
 * - dialogs: sync.js's (opened by ParishKitSync.openDialog, closed by
 *   data-dialog-close), which keep a dialog open while its request is
 *   out; every close resets the dialog and clears its lines (an outcome
 *   to keep moves first: Revert's to History's line, config-form.js's
 *   ``outcomeShown``), and gives focus back by sync.js's focus rule;
 *   whether a modal is open is ParishKitSync.modalDialog(), asked of the
 *   page itself.
 *
 * Requests. A change is a POST (a write); a read is a GET. A read's state
 * is only ever in its form's controls, never in a submitter: a submit
 * button of a read (a sort heading, a pager button, Compare) writes its
 * value into the form's control of the same name (a hidden one the region
 * renders), clears those it names in data-inplace-resets (a new sort
 * starts on the first page), and the form is read with no submitter
 * (``onClick``). So whichever read of a form goes last, it asks for the
 * person's latest choice.
 *
 * Life of a request, all here:
 *
 * 1. Asked: a submission passes ``onSubmit`` (capture phase, before
 *    sync.js), so Enter in a field can't go around the rules below.
 * 2. Sent: sync.js accepted it (``onSent``, after sync.js's listener).
 *    The request starts (``start``): it is recorded as out, the focused
 *    control is noted, a change locks every other change, and each
 *    component whose watch matches the form gets ``onStart(request)``,
 *    where it holds what the answer will replace (``request.hold``) and
 *    shows its own state. Deferred, queued and re-read requests start
 *    the same way, only when they are actually sent.
 * 3. Ended (``end``), exactly once, by sync.js's "parishkit:ended" (the
 *    answer shown, swapped or not) or "parishkit:calledoff": the holds
 *    are released and a change's lock undone exactly (``unlock``); a read
 *    that got no answer or a refusal puts its form's controls back to the
 *    view the page shows (``putBackShown``; typed search words stay);
 *    each component gets ``onAnswer``, ``onFail`` or ``onCalledOff``;
 *    focus a hold or a swap took away goes back to the control, or the
 *    one that took its place (its id; UI-R-010); then the reads waiting
 *    go on (``next``).
 *
 *    Focus has one owner, this script (the page is data-focus-owned,
 *    so sync.js moves none after a request; config-form.js and
 *    collection-table.js move none either). When a request ends
 *    (``giveFocusBack``), focus the person put somewhere stays (the body
 *    too, after a press outside any control while it was out); only the
 *    acting control, still focused, is focused again through
 *    ParishKitSync.refocus (after a pointer click WebKit's keyboard
 *    starting point must really move there). Focus the hold or the answer
 *    took away goes to the first that takes it: the answer's own target
 *    (sync.js's: an error summary, or the data-inplace-focus a table's
 *    Delete or Undo marks), the form's data-focus-after (Revert's
 *    History table, Reset's Settings tab), the control focused last
 *    while the request was out, or the one with its stable key now (its id, or a row
 *    link's data-focus-key; UI-R-010). Components only declare targets.
 *    A request lost to the back/forward cache (``onPageShow``) is the one
 *    exception: this script moves no focus for it; sync.js's focus rule
 *    (``returnFocus``, its ``regainFocus`` for every hold out) decides.
 *
 * Rules, and the invariants they keep:
 *
 * - A change goes first and never waits: it is refused (nothing sent or
 *   queued) while another change is out or, from outside it, while a
 *   modal dialog is open (``dialog``). So at most one change is out, and none is
 *   ever sent after the action that asked for it (a Cancel leaves
 *   nothing behind). While a change is out every other change control
 *   (a button marked data-cf-action, and each switch's choices; never
 *   the Add and Duplicate links, which change nothing) has the "wait"
 *   reason, whatever reasons of its own it has, its words "Wait for the
 *   current change to finish." on the line it declares
 *   (data-reason-line; UI-R-013, UI-R-011), never inert. The change's
 *   acting control is not among them: its submitter, or the control a
 *   page script submitted the form for (``request.actor``), is busy
 *   (UI-R-023). The change's end takes exactly that reason away
 *   (``lock``, ``unlock``); the line's outcome and the control's own
 *   reasons are never touched, and its description follows what its
 *   line says (sync.js's ``describe``). A refused change writes nothing:
 *   its control already shows the reason. A picker's request (picker.js)
 *   is a POST that changes nothing. It locks the same way, but without the
 *   words (sync.js's "quiet"): the panel's own line says what is loading.
 *   The panel may be closed since, so after a second they say to wait
 *   ("asking").
 *   The pickers' buttons stay available, as picker.js sends what they ask
 *   once its form is free (data-inplace-quiet names them).
 * - Availability and status lines have one owner, sync.js: every reason
 *   a control is unavailable for (its own prerequisite, such as Save's
 *   "No changes to save." or a table's ticks; an update installing; a
 *   change out; the reload lock) is added and taken away on its own, and
 *   the control is available only once none is left, so one reason
 *   lifting never makes it available while another holds. Its line
 *   shows the last outcome said there, then the highest reason
 *   (sync.js's REASONS order): its own request out ("busy", alone), then
 *   an update installing, a change out ("wait"), the reload lock, and
 *   its own prerequisite last. So Save during a table's change says
 *   its outcome and to wait, not "No changes to save.", and its outcome
 *   and that again once the change ends. A
 *   table's bar shares one line, whose reason collection-table.js says
 *   itself (data-reason-owner).
 * - A change calls off every read out and every read waiting; once it is
 *   answered (and no modal dialog is open) each is read again once,
 *   from its form's controls as the person left them (``resolve`` puts
 *   back values an answer redrew). A call-off returns a handle
 *   (``callOff``), and releasing every handle is the only way the reads
 *   called off go again: a change's is released exactly once whichever
 *   way it ends (answered, failed, refused by sync.js before it started,
 *   or ended by the page coming back from the back/forward cache), a
 *   modal dialog's when it closes.
 * - A page back from the back/forward cache has nothing out: every
 *   request out ends as failed, saying so on its own line, and nothing
 *   waits, is called off or locked (``onPageShow``).
 * - A read's footprint is its region plus those its form names in
 *   data-touches (``footprint``), the one source. The latest read of a
 *   form wins: one out or waiting is called off and the new one goes. A
 *   new read whose form or controls lie in the footprint of a read out
 *   calls that one off and goes first; the one called off is read again
 *   after it. Otherwise one read goes at a time, the rest waiting, one
 *   per form. Reads wait while a change is out or any modal dialog is
 *   open: a confirm dialog, the leave dialog, one any script opened. An answer called off is never shown, and a call-off is no
 *   refusal: nothing is put back.
 * - A read writes its form's status line ("Loading…", its outcome) only
 *   while the line still shows what it showed when the read was asked, or
 *   what the read itself wrote since (``teller``): a read sent later (it
 *   waited, or is read again) never overwrites a newer outcome there,
 *   such as Revert's on History's line.
 * - Every request carries the page's address (data-carry): a POST's
 *   address takes the page's query; a GET form gets the page's names it
 *   doesn't own (data-owns) as hidden fields. So every answer shows the
 *   tables and History as the page showed them, and the address it names
 *   is the page's whole view (UI-R-012; config-form.js puts it in the bar).
 *
 * Components use it through window.ParishKitRequests: ``watch(hooks)``
 * (hooks.test(form) chooses the forms; onStart, onAnswer, onFail and
 * onCalledOff take the request: its form, submitter, write, data for the
 * component's own use, and hold(container, submitter, options), held
 * until it ends), ``read(form)``, ``choose(form, name, value)``,
 * ``waiting(form)``, ``writing()`` and WAIT; ``state()`` shows tests what
 * is out. No dependencies, no inline script (UI-S-001, UI-S-002). Loaded
 * after sync.js and before config-form.js and collection-table.js.
 */
(function () {
  "use strict";

  var sync = null;
  var BUSY = /(^|\s)busy(\s|$)/;
  var WAIT = "Wait for the current change to finish."; // sync.js's words for "wait"
  // What a change makes unavailable while it is out: every other change
  // (a button marked data-cf-action, which declares its reason line,
  // data-reason-line) and each switch's choices (their line is the
  // switch's, data-inplace-status). Add and Duplicate are links: they go
  // to another page and change nothing, so they never wait.
  var CHANGES = "button[data-cf-action], form[data-cf-switch] input[type=radio]";
  var watchers = []; // each component's hooks (``watch``)
  var live = []; // the requests out now (``start`` to ``end``)
  var queue = []; // entries (``entryOf``) whose read waits, in the order asked
  var called = []; // entries whose read was called off, to read again
  var holds = []; // the call-offs (``callOff``) not yet released
  var dialogHold = null; // the open modal dialog's call-off
  var locked = []; // the controls ``lock`` gave the reason ``lockedBy``
  var lockedBy = "wait";
  var SLOW_MS = 1000; // how long one that changes nothing holds them without words
  var slow = 0; // that timer
  var pumping = false;
  var going = null; // a form let go to sync.js, its request not yet started
  var counts = { sent: 0, writes: 0, most: 0 }; // for tests (``state``)

  /* ---- What is out ------------------------------------------------------ */

  /** Whether ``form`` sends a change (POST) rather than a read. */
  function writes(form) {
    return (form.getAttribute("method") || "get").toLowerCase() === "post";
  }

  /** Whether ``form`` is one of the module page's in-place forms. */
  function coordinated(form) {
    return !!(form && form.matches && form.matches("form[data-inplace]") && form.closest(".cf-main"));
  }

  /** The change out now (its request), or null. */
  function writing() {
    return live.filter(function (request) {
      return request.write;
    })[0] || null;
  }

  /** Whether a change is out, or let go and about to be. */
  function changing() {
    return !!writing() || !!(going && writes(going));
  }

  /**
   * The modal dialog open on the page, or null: a confirm dialog
   * (Revert, Reset, a table's Delete), the leave dialog, or any other,
   * however it was opened (sync.js's modalDialog asks the page itself).
   * The one answer to whether reads pause and changes from outside it
   * wait.
   */
  function dialog() {
    return sync.modalDialog();
  }

  /** The status line ``form``'s requests write (data-inplace-status). */
  function lineOf(form) {
    return document.getElementById(form.getAttribute("data-inplace-status") || "");
  }

  /* ---- Controls --------------------------------------------------------------- */

  /**
   * Sets a control's value. A hidden control's value is its markup, so
   * the first change since the region drew it remembers what it showed
   * (``putBackShown``).
   */
  function setValue(el, value) {
    if (el.type === "hidden" && el.pkShown === undefined) {
      el.pkShown = el.value;
    }
    el.value = value;
  }

  /** ``form``'s own control named ``name`` (not a button), or null. */
  function control(form, name) {
    return Array.prototype.filter.call(form.elements, function (el) {
      return el.name === name && el.tagName !== "BUTTON" && el.type !== "submit";
    })[0] || null;
  }

  /**
   * Records a choice in ``form``'s control ``name`` (a hidden one the
   * region renders: the sort, the page, the revision compared), so the
   * next read of the form asks for it.
   */
  function choose(form, name, value) {
    var el = control(form, name);
    if (el) {
      setValue(el, value);
    }
  }

  /**
   * After a read with no answer or a refusal: its form's controls go
   * back to the view the page still shows, so they never claim a view it
   * isn't: choices and lists to what the region drew (their defaults,
   * which a table keeps in step with each answer), hidden ones to what
   * they showed. Typed words stay.
   */
  function putBackShown(form) {
    Array.prototype.forEach.call(form.elements, function (el) {
      if (el.type === "radio" || el.type === "checkbox") {
        el.checked = el.defaultChecked;
      } else if (el.tagName === "SELECT") {
        Array.prototype.forEach.call(el.options, function (option) {
          option.selected = option.defaultSelected;
        });
      } else if (el.type === "hidden" && el.pkShown !== undefined) {
        el.value = el.pkShown;
        el.pkShown = undefined;
      }
    });
  }

  /* ---- Reads ---------------------------------------------------------------- */

  /** Whether a read can go now: none out or let go, no modal dialog open. */
  function free() {
    return !dialog() && !live.length && !going;
  }

  /**
   * The regions a read's answer may replace: its own
   * (data-inplace-region) and those its form declares in data-touches (a
   * table's answer also brings History and the switch, page_state.html).
   * The one source of a read's footprint.
   */
  function footprint(form) {
    var ids = [form.getAttribute("data-inplace-region") || ""].concat(
      (form.getAttribute("data-touches") || "").split(/\s+/));
    return ids.filter(Boolean).map(function (id) {
      return document.getElementById(id);
    }).filter(Boolean);
  }

  /**
   * Whether the answer to ``other``'s read may replace ``form`` or any of
   * its controls (a table's Rows per page and sort headings sit in its
   * region, its form in the toolbar).
   */
  function covers(other, form) {
    var parts = [form].concat(Array.prototype.slice.call(form.elements));
    return footprint(other).some(function (region) {
      return parts.some(function (el) {
        return region.contains(el);
      });
    });
  }

  /** Reads ``form`` as its controls now ask; it passes ``onSubmit``. */
  function read(form) {
    form.requestSubmit();
  }

  /**
   * A read waiting (queued, or called off to read again): its form, the
   * values of the controls the form owns (data-owns) as the person left
   * them, to put back if an answer redraws them first (``resolve``), the
   * control to give focus back to (its focus key), and its status line with the
   * words it showed when the read was asked (``teller``).
   */
  function entryOf(form, focus, line, said) {
    var owns = (form.getAttribute("data-owns") || "").split(" ");
    var shot = Array.prototype.filter.call(form.elements, function (el) {
      return el.name && owns.indexOf(el.name) >= 0 && el.tagName !== "BUTTON" && el.type !== "submit";
    }).map(function (el) {
      return { el: el, name: el.name, type: el.type, value: el.value, checked: el.checked };
    });
    if (line === undefined) {
      line = lineOf(form);
      said = line ? line.textContent : "";
    }
    return { form: form, shot: shot, focus: focus || "", line: line, said: said };
  }

  /** A read out, as an entry to read again (after it was called off). */
  function entryAgain(request) {
    return entryOf(request.form, request.focus ? request.focus.key : "", request.line, request.said);
  }

  /** Adds ``entry`` to ``list`` once per form: a newer one replaces its values. */
  function coalesce(list, entry, at) {
    var same = list.filter(function (each) {
      return each.form === entry.form;
    })[0];
    if (same) {
      same.shot = entry.shot;
      same.focus = entry.focus || same.focus;
      same.line = entry.line;
      same.said = entry.said;
    } else {
      list.splice(at === undefined ? list.length : at, 0, entry);
    }
  }

  /**
   * ``entry``'s form as it is now on the page: itself, or the form that
   * took its place (its id), with its controls put back as the person
   * left them if an earlier answer (a change's, a Save's) redrew the form
   * or any of them (a table's sort and page are in its region, its form
   * outside), so the read still asks what they asked; or null.
   *
   * Its status line follows the same way: an answer that redrew the line
   * (a Save's, Revert's or Reset's swaps cf-region, every table's line
   * with it) leaves the read the line that took its place (its id, else
   * its form's), expected empty as drawn: the read then says its words
   * there, and a newer outcome already written there (Revert's, on
   * History's line) is kept (``teller``).
   */
  function resolve(entry) {
    var redrawn = !entry.form.isConnected || entry.shot.some(function (item) {
      return !item.el.isConnected;
    });
    if (!entry.form.isConnected) {
      entry.form = entry.form.id ? document.getElementById(entry.form.id) : null;
    }
    if (entry.form && redrawn) {
      putBack(entry.form, entry.shot);
      entry.shot = entryOf(entry.form, "", null, "").shot;
    }
    if (entry.form && entry.line && !entry.line.isConnected) {
      entry.line = (entry.line.id && document.getElementById(entry.line.id)) || lineOf(entry.form);
      entry.said = "";
    }
    return entry.form ? entry : null;
  }

  /**
   * Gives ``form``'s owned controls that an answer redrew (their recorded
   * element is gone) the values ``shot`` recorded; one still on the page
   * keeps its value, which may be newer (words typed since).
   */
  function putBack(form, shot) {
    shot.filter(function (item) {
      return !item.el.isConnected;
    }).forEach(function (item) {
      Array.prototype.forEach.call(form.elements, function (el) {
        if (el.name !== item.name || el.type !== item.type) {
          return;
        }
        if (el.type === "radio" || el.type === "checkbox") {
          if (el.value === item.value) {
            el.checked = item.checked;
          }
        } else if (el.tagName !== "SELECT" || Array.prototype.some.call(el.options, function (option) {
          return option.value === item.value;
        })) {
          setValue(el, item.value);
        }
      });
    });
  }

  /**
   * Sends one queued read when nothing holds it: the first whose answer
   * would replace no other queued read's form (that one goes first).
   */
  function pump() {
    if (pumping) {
      return;
    }
    pumping = true;
    try {
      queue = queue.map(resolve).filter(Boolean);
      if (queue.length && free()) {
        var entry = queue.filter(function (each) {
          return !queue.some(function (other) {
            return other !== each && covers(each.form, other.form);
          });
        })[0] || queue[0];
        queue.splice(queue.indexOf(entry), 1);
        if (!send(entry)) {
          queue.unshift(entry); // its form's submission is still firing
          window.setTimeout(pump, 0);
        }
      }
    } finally {
      pumping = false;
    }
  }

  /**
   * Sends a waiting read now through sync.js (requestSubmit, which
   * ``onSubmit`` lets through). Returns whether it went: a browser
   * ignores requestSubmit while the form's own submit event is still
   * firing (this script queued it from that event).
   */
  function send(entry) {
    var form = entry.form;
    form.pkGo = entry;
    form.pkWent = false;
    form.requestSubmit();
    form.pkGo = null;
    return form.pkWent;
  }

  /**
   * Calls off, for a new read of ``form``, the reads out its answer can't
   * wait for: the form's own (the latest wins), and each whose footprint
   * covers ``form`` or its controls (its answer would replace them, and
   * the choice made): those are returned, to read again after it.
   */
  function makeWay(form) {
    var again = [];
    live.slice().forEach(function (request) {
      if (request.write) {
        return;
      }
      if (request.form === form) {
        abort(request);
      } else if (covers(request.form, form)) {
        abort(request);
        again.push(entryAgain(request));
      }
    });
    return again;
  }

  /** Calls a read out off (sync.js drops its answer; ``end`` follows). */
  function abort(request) {
    if (request.form.pkAbort) {
      request.form.pkAbort();
    }
    end(request, "calledoff"); // in case sync.js had nothing to abort
  }

  /**
   * Calls off every read out and every read waiting, remembering each to
   * read again once nothing holds the reads, from its form's controls as
   * the person left them now: a waiting read's own values are from when
   * it was asked, and words typed since (the search's pause, which the
   * read again calls off) are newer. Returns the call-off's handle
   * (``existing``, when given, is kept instead of a new one): the reads go
   * again only once every handle is released (``releaseCallOff``), so whatever
   * called them off must release its handle, once, however it ends.
   */
  function callOff(existing) {
    live.slice().forEach(function (request) {
      if (!request.write) {
        abort(request);
        coalesce(called, entryAgain(request));
      }
    });
    queue.forEach(function (entry) {
      coalesce(called, entry.form.isConnected ? entryOf(entry.form, entry.focus, entry.line, entry.said) : entry);
    });
    queue = [];
    if (existing) {
      return existing;
    }
    var handle = { released: false };
    holds.push(handle);
    return handle;
  }

  /**
   * Releases a call-off's handle (none: nothing); the reads called off go
   * again once none is left (``next``). A handle released already is
   * left: each is released once.
   */
  function releaseCallOff(handle) {
    if (!handle || handle.released) {
      return;
    }
    handle.released = true;
    holds.splice(holds.indexOf(handle), 1);
    next();
  }

  /** Reads again, once, what was called off. */
  function readAgain() {
    var again = called.map(resolve).filter(Boolean);
    called = [];
    again.forEach(function (entry) {
      coalesce(queue, entry);
    });
  }

  /**
   * What goes on once a request ended or a dialog closed: with every
   * call-off released (no change out, no modal dialog open), the reads
   * called off are read again; then the queue goes on. Run after every
   * observer has seen the answer (a microtask queued at its end runs
   * after the mutation observers' own): config-form.js puts its address
   * in the bar first, which the next read carries.
   */
  function next() {
    window.queueMicrotask(function () {
      if (!holds.length) {
        readAgain();
      }
      pump();
    });
  }

  /* ---- Changes ------------------------------------------------------------- */

  /**
   * Makes every change control unavailable while a change is out, except
   * the request's own: its form's controls and the control acting for it
   * (``request.actor``: its submitter, or the control a page submitted
   * the form for, sync.js's ``submit``; it is busy, never waiting). Each
   * gets the wait reason whatever other reasons it has, so one whose own
   * reason lifts while the change is out (Save once a field is edited)
   * stays unavailable; sync.js shows the highest on the line the control
   * declares. A control already waiting is left.
   */
  function lock(request) {
    // A form that changes nothing (a picker's) says so with data-inplace-quiet:
    // it makes no control say to wait for a change, and those the selector in
    // it names don't wait at all.
    var free = request.form.getAttribute("data-inplace-quiet");
    lockedBy = free ? "quiet" : "wait";
    document.querySelectorAll(CHANGES).forEach(function (el) {
      if (el === request.actor || request.form.contains(el) || el.contains(request.form) ||
          (free && el.matches(free)) || sync.hasReason(el, lockedBy)) {
        return;
      }
      locked.push(el);
      sync.addReason(el, lockedBy);
    });
    slow = free ? window.setTimeout(saySlow, SLOW_MS) : 0;
  }

  /** A request without words takes long: now they say to wait for it. */
  function saySlow() {
    locked.forEach(function (el) {
      if (el.isConnected) {
        sync.addReason(el, "asking");
        sync.removeReason(el, lockedBy);
      }
    });
    lockedBy = "asking";
  }

  /**
   * Undoes ``lock`` exactly: each control still on the page loses the wait
   * reason and nothing else, so its own reasons, its description and the
   * outcome on its line are as they were (sync.js draws the line again).
   */
  function unlock() {
    window.clearTimeout(slow);
    locked.forEach(function (el) {
      if (el.isConnected) {
        sync.removeReason(el, lockedBy);
      }
    });
    locked = [];
  }

  /**
   * A change refused here (another is out, or a dialog it isn't in is
   * open): nothing sent or queued, and a switch's choice goes back to
   * what is saved. It writes no words: a change can only be asked from a
   * control ``lock`` already holds (every change control on the page has
   * the wait reason while a change is out, its words on its line, and a
   * region redrawn while one is out is the change's own answer, which
   * ends it), and a modal dialog makes the page inert, so nothing outside it can be
   * asked while it is open.
   */
  function refuse(form) {
    if (form.hasAttribute("data-cf-switch")) {
      form.querySelectorAll("input[type=radio]").forEach(function (radio) {
        radio.checked = radio.defaultChecked;
      });
    }
  }

  /* ---- A request's life ---------------------------------------------------- */

  /**
   * The control to give focus back to when a request ends: the one
   * focused as it is sent (a hold may make it inert, an answer replace
   * it), else the button that asked for it (``key``): the element and its
   * stable key (sync.js's focusKey), which finds the one that took its
   * place after a redraw.
   */
  function focusOf(key) {
    var active = document.activeElement;
    var main = document.querySelector(".cf-main");
    if (active && active !== document.body && main && main.contains(active)) {
      return { el: active, key: sync.focusKey(active) };
    }
    return key ? { el: null, key: key } : null;
  }

  /**
   * Focuses ``el`` if it can take focus (sync.js's ``focusable``), through
   * sync.js's ``refocus``; whether it did.
   */
  function take(el) {
    if (!sync.focusable(el)) {
      return false;
    }
    sync.refocus(el);
    return document.activeElement === el;
  }

  /**
   * After a request ends (the header, "Focus has one owner"): the acting
   * control still focused is focused again for real; focus the hold or
   * the answer took away (none, or on something removed, hidden or
   * inert) goes to the answer's target, the form's data-focus-after, the
   * control noted, or the one with its key now. Focus the person put
   * elsewhere stays, the body too: a press outside any control while the
   * request was out (``onPointer``) means focus is where they left it.
   */
  function giveFocusBack(request) {
    var active = document.activeElement;
    if (active && active !== document.body && sync.focusable(active)) {
      if (active === request.actor) {
        sync.refocus(active);
      }
      return;
    }
    if (request.moved) {
      return; // the person pressed somewhere since: focus is where they put it
    }
    var noted = request.focus || { el: null, key: "" };
    var chosen = null;
    [request.target, document.getElementById(request.after), noted.el, sync.byFocusKey(noted.key)].some(function (el) {
      chosen = take(el) ? el : null;
      return !!chosen; // the first that takes it
    });
    if (chosen && request.dialog) {
      // WebKit moves focus to the body a moment after a modal dialog an
      // answer removed is gone (a confirm dialog's): once, shortly after,
      // focus left on the body goes back. The page's only focus timer.
      window.setTimeout(function () {
        if (!document.activeElement || document.activeElement === document.body) {
          take(chosen);
        }
      }, 50);
    }
  }

  // What a press lands on when it is on a control (focus follows it, and
  // ``onFocusIn`` notes it), rather than on the page around them.
  var PRESSABLE = "a[href], button, input, select, textarea, summary, label, [tabindex]:not([tabindex='-1'])";

  /**
   * A press on the page around the controls (empty space, words): focus
   * is the person's now, wherever it went (the body), for every request
   * out. A press on a control, unavailable ones too, is not: focus went
   * to the control, which is given back like any other.
   */
  function onPointer(event) {
    if (event.target.closest && event.target.closest(PRESSABLE)) {
      return;
    }
    live.forEach(function (request) {
      request.moved = true;
    });
  }

  /**
   * Focus moved on the page while requests are out (the person tabbed
   * into the table while its read was out): that is the control each
   * gives focus back to, by its key, when the answer replaces it, also
   * after a press away from the controls before it.
   */
  function onFocusIn(event) {
    var main = document.querySelector(".cf-main");
    if (!main || !main.contains(event.target)) {
      return;
    }
    live.forEach(function (request) {
      request.focus = { el: event.target, key: sync.focusKey(event.target) };
      request.moved = false; // focus is on a control again
    });
  }

  /**
   * What a read may write on its status line (sync.js's pkTell): words
   * only while the line still shows what it showed when the read was
   * asked, or what the read wrote since; otherwise another request's
   * newer outcome is there (Revert's, moved to History's line as its
   * answer is shown), and the read says nothing.
   */
  function teller(request) {
    return function (line, text, kind) {
      if (line && line === request.line && line.isConnected && line.textContent === request.said) {
        sync.say(line, text, kind);
        request.said = line.textContent;
      }
    };
  }

  /**
   * A submission about to go to sync.js: it carries the page's address,
   * and its request is made ready to start when sync.js sends it
   * (``onSent``). ``entry`` is a waiting read's (its focus and line);
   * until then the form counts as out (``going``): a browser runs pending
   * microtasks between the listeners of an event it dispatches itself (a
   * click), which would otherwise send the reads just called off again.
   */
  function prepare(form, submitter, entry) {
    carry(form);
    var write = writes(form);
    var line = entry ? entry.line : write ? null : lineOf(form);
    var request = {
      id: 0,
      form: form,
      submitter: write ? submitter || null : null,
      // The control acting for a change: its submitter, else the one a
      // page script submitted the form for (sync.js's ``submit``).
      actor: write ? submitter || sync.actorOf(form) : null,
      write: write,
      line: line,
      said: entry ? entry.said : line ? line.textContent : "",
      focus: focusOf(entry ? entry.focus : form.pkFocus),
      target: null, // the answer's focus target (sync.js's "parishkit:ended"), or a watcher's
      after: form.getAttribute("data-focus-after") || "",
      dialog: !!form.closest("dialog"),
      moved: false, // a press since it was sent (``onPointer``)
      held: [],
      hooks: [],
      data: {},
      ended: false,
      hold: function (container, by, options) {
        this.held.push(sync.hold(container, by || null, options || {}));
      }
    };
    form.pkFocus = "";
    form.pkTell = write ? null : teller(request);
    form.pkNext = request;
    going = form;
    window.setTimeout(function () {
      if (going === form) {
        going = null; // sync.js didn't send it: nothing started
        form.pkNext = null;
        releaseCallOff(request.callOff);
      }
      pump();
    }, 0);
  }

  /**
   * After sync.js's listener: the submission prepared went (the form is
   * busy now) and its request starts. One sync.js refused never does (it
   * said why on the line), and a read refused, a waiting one sent from
   * the queue included, is no silent loss: its form's controls go back to
   * the view the page shows, as after a read with no answer, so they
   * never claim a view that will not come.
   */
  function onSent(event) {
    var form = event.target;
    var request = form.pkNext;
    if (!request) {
      return;
    }
    form.pkNext = null;
    form.pkTell = null;
    if (going === form) {
      going = null;
    }
    var already = live.some(function (other) {
      return other.form === form;
    });
    var started = BUSY.test(form.getAttribute("data-unavailable") || "") && !already && start(request);
    if (!started && !request.write && !already) {
      putBackShown(form);
    }
    if (!started) {
      releaseCallOff(request.callOff); // refused by sync.js: the reads go again
    }
  }

  /** Starts a request sync.js just sent (see the header, step 2); true. */
  function start(request) {
    var form = request.form;
    counts.sent += 1;
    request.id = counts.sent;
    live.push(request);
    if (request.write) {
      counts.writes += 1;
      counts.most = Math.max(counts.most, live.filter(function (each) {
        return each.write;
      }).length);
      lock(request);
    }
    function onEnded(event) {
      request.target = (event.detail && event.detail.focus) || null;
      end(request, event.detail && event.detail.swapped ? "answer" : "fail");
    }
    function onCalledOff() {
      end(request, "calledoff");
    }
    form.addEventListener("parishkit:ended", onEnded);
    form.addEventListener("parishkit:calledoff", onCalledOff);
    request.detach = function () {
      form.removeEventListener("parishkit:ended", onEnded);
      form.removeEventListener("parishkit:calledoff", onCalledOff);
    };
    request.hooks = watchers.filter(function (hooks) {
      return !hooks.test || hooks.test(form);
    });
    request.hooks.forEach(function (hooks) {
      if (hooks.onStart) {
        hooks.onStart(request);
      }
    });
    return true;
  }

  /**
   * Ends a request, once (see the header, step 3): ``how`` is "answer"
   * (the answer replaced the region), "fail" (a refusal, no answer),
   * "calledoff", or "lost" (the page came back from the back/forward
   * cache: ended as failed, but no focus moves here, never
   * ``giveFocusBack``: sync.js gives back what each hold took, by its
   * focus rule, once every request is lost).
   */
  function end(request, how) {
    if (request.ended || !request.detach) {
      return;
    }
    request.ended = true;
    request.detach();
    live.splice(live.indexOf(request), 1);
    request.held.forEach(sync.release);
    if (request.write) {
      unlock();
    } else if ((how === "fail" || how === "lost") && request.form.isConnected) {
      putBackShown(request.form);
    }
    var hook = { answer: "onAnswer", fail: "onFail", lost: "onFail", calledoff: "onCalledOff" }[how];
    request.hooks.forEach(function (hooks) {
      if (hooks[hook]) {
        hooks[hook](request);
      }
    });
    if (how !== "lost") {
      giveFocusBack(request);
    }
    releaseCallOff(request.callOff); // the change's call-off, if it made one
    next();
  }

  /* ---- Submissions ------------------------------------------------------------ */

  /**
   * Whether sync.js will refuse the submission: a reason on the form (an
   * update installing refuses no read, nor its own read out: the latest
   * wins) or on its acting control (its submitter, or the control it was
   * submitted for).
   */
  function refused(form, submitter) {
    var reasons = (form.getAttribute("data-unavailable") || "").split(" ").filter(function (reason) {
      return reason && !(!writes(form) && (reason === "maintenance" || reason === "busy"));
    });
    return reasons.length > 0 ||
      !!(submitter && (submitter.getAttribute("data-unavailable") || submitter.getAttribute("aria-disabled") === "true"));
  }

  /** Stops a submission here (before sync.js). */
  function stop(event) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }

  /**
   * A read's submit button (a sort heading, a pager button, Compare, the
   * search's hidden default) never submits itself: its value goes into
   * the form's control of its name, the controls it names in
   * data-inplace-resets are cleared, and the form is read with no
   * submitter, so its state is all in its controls (the header).
   */
  function onClick(event) {
    var button = event.target.closest ? event.target.closest("button, input[type=submit]") : null;
    var form = button && button.type === "submit" ? button.form : null;
    if (!coordinated(form) || writes(form) || button.getAttribute("aria-disabled") === "true" ||
        button.hasAttribute("data-unavailable")) {
      return;
    }
    event.preventDefault();
    if (button.name) {
      choose(form, button.name, button.value);
    }
    (button.getAttribute("data-inplace-resets") || "").split(" ").filter(Boolean).forEach(function (name) {
      choose(form, name, "");
    });
    form.pkFocus = sync.focusKey(button);
    read(form);
  }

  /**
   * Every submission of a region's form on the page passes here first
   * (capture phase, before sync.js). A change goes at once, calling off
   * the reads, unless another change is out or a dialog it isn't in is
   * open; a read goes when nothing holds it, else waits in the queue.
   */
  function onSubmit(event) {
    var form = event.target;
    if (!coordinated(form)) {
      return;
    }
    var submitter = event.submitter || null;
    if (form.pkGo) {
      form.pkWent = true;
      prepare(form, null, form.pkGo);
      return;
    }
    var acting = writing();
    var open = dialog();
    var other = (acting && acting.form !== form) || (going && going !== form && writes(going));
    if (writes(form) && (other || (open && !open.contains(form)))) {
      stop(event);
      refuse(form);
      form.pkFocus = "";
      return;
    }
    if (refused(form, submitter || sync.actorOf(form))) {
      form.pkFocus = ""; // nothing goes: a later read is asked anew
      return; // sync.js refuses it and says why
    }
    if (writes(form)) {
      var handle = callOff();
      prepare(form, submitter, null);
      form.pkNext.callOff = handle; // released however the change ends
      return;
    }
    var again = makeWay(form);
    // The latest read of a form wins over one called off too.
    called = called.filter(function (entry) {
      return entry.form !== form && !(form.id && entry.form.id === form.id);
    });
    if (free() && !queue.length) {
      again.forEach(function (entry, at) {
        coalesce(queue, entry, at); // after this one
      });
      prepare(form, null, null); // nothing holds it: it goes as sent
      return;
    }
    stop(event);
    coalesce(queue, entryOf(form, form.pkFocus));
    form.pkFocus = "";
    var mine = queue.map(function (entry) {
      return entry.form;
    }).indexOf(form);
    again.forEach(function (entry, at) {
      coalesce(queue, entry, mine + 1 + at);
    });
    pump();
  }

  /**
   * A modal dialog opening calls off the reads out and waiting (their
   * answers would replace what it asks about, or the control it gives
   * focus back to); its closing lets them go.
   */
  function onMutations() {
    window.queueMicrotask(function () {
      if (dialog()) {
        dialogHold = callOff(dialogHold);
      } else if (dialogHold) {
        var handle = dialogHold;
        dialogHold = null;
        releaseCallOff(handle);
      }
    });
    next();
  }

  /**
   * The page came back from the back/forward cache (persisted only):
   * nothing sent before it left will be answered here. Every read waiting
   * or called off is dropped, its form's controls put back to the view
   * the page shows; every call-off is released and the lock lifted; each
   * request out ends as failed (``end`` "lost": its controls put back;
   * no focus moves here: sync.js then gives back what each hold took, by
   * its focus rule, never off a live element). sync.js
   * then ends its side and says on each request's own line that it
   * didn't finish (its ``lose``). Run on sync.js's "parishkit:back",
   * which sync.js sends before it loses any request (the order of a
   * window's pageshow listeners differs between engines), so no read
   * called off goes again meanwhile and each request ends here as lost,
   * never through sync.js's "parishkit:ended" as failed. What a control's
   * own prerequisite depends on is checked again by its component's
   * pageshow (config-form.js, collection-table.js).
   */
  function onPageShow() {
    queue.concat(called).forEach(function (entry) {
      if (entry.form.isConnected) {
        putBackShown(entry.form);
      }
    });
    queue = [];
    called = [];
    going = null;
    holds.forEach(function (handle) {
      handle.released = true;
    });
    holds = [];
    dialogHold = null;
    live.slice().forEach(function (request) {
      end(request, "lost");
    });
    unlock();
  }

  /* ---- The page's address (UI-R-012) ------------------------------------------ */

  /** A hidden input. */
  function hidden(name, value) {
    var input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = value;
    return input;
  }

  /**
   * Whether ``name`` in a page's address is a question only a table's
   * read asks: shown, and a table's search, which on a page of several
   * collections carries its table's prefix ("<key>.search", views.py
   * prefix_of).
   */
  function readOnly(name) {
    return name === "shown" || name === "search" || /\.search$/.test(name);
  }

  /**
   * Gives a request from a module's page the page's address: a POST's
   * address takes its query, less the questions only a table's read asks
   * (``readOnly``: views.py page_state), so an address left holding them
   * (a bookmark, a reload of a read made without script) never asks a
   * write about the state; a GET form gets each name of it the form
   * neither owns (data-owns) nor has, as a hidden field (data-carried).
   */
  function carry(form) {
    if (!form.closest("[data-carry]")) {
      return;
    }
    if (writes(form)) {
      if (!form.hasAttribute("data-action")) {
        form.setAttribute("data-action", form.getAttribute("action") || window.location.pathname);
      }
      var query = new URLSearchParams(window.location.search);
      Array.from(query.keys()).filter(readOnly).forEach(function (name) {
        query.delete(name);
      });
      var rest = query.toString();
      form.setAttribute("action", form.getAttribute("data-action").split("?")[0] + (rest ? "?" + rest : ""));
      return;
    }
    form.querySelectorAll("[data-carried]").forEach(function (input) {
      input.remove();
    });
    var owns = (form.getAttribute("data-owns") || "").split(" ");
    new URLSearchParams(window.location.search).forEach(function (value, name) {
      if (owns.indexOf(name) >= 0 || form.elements.namedItem(name)) {
        return;
      }
      var input = hidden(name, value);
      input.setAttribute("data-carried", "");
      form.appendChild(input);
    });
  }

  /** Wires the coordinator on a module's page. */
  function init() {
    sync = window.ParishKitSync;
    if (!sync || !document.querySelector(".cf-main")) {
      return;
    }
    window.addEventListener("click", onClick, true);
    window.addEventListener("submit", onSubmit, true);
    document.addEventListener("pointerdown", onPointer, true);
    document.addEventListener("focusin", onFocusIn, true);
    document.addEventListener("parishkit:back", onPageShow);
    // After sync.js's own listener (it was added first).
    document.addEventListener("submit", onSent);
    new MutationObserver(onMutations).observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["open"]
    });
  }

  /**
   * Whether a read of ``form`` waits (queued, or called off to read
   * again): its controls ask for a view not yet shown.
   */
  function waiting(form) {
    return queue.concat(called).some(function (entry) {
      return entry.form === form || (form.id && entry.form.id === form.id);
    });
  }

  /** What is out and waiting, for tests (invariants, not timing). */
  function state() {
    return {
      // ``took``: the focus key each of its holds took focus from
      // (sync.js's holdFields record, for ``regainFocus``).
      out: live.map(function (request) {
        var took = request.held.filter(function (held) {
          return held.took;
        }).map(function (held) {
          return held.took.key;
        });
        return { id: request.id, write: request.write, form: request.form.id || "", took: took };
      }),
      queued: queue.length,
      called: called.length,
      handles: holds.length,
      sent: counts.sent,
      writes: counts.writes,
      most: counts.most,
      locked: locked.length
    };
  }

  window.ParishKitRequests = {
    watch: function (hooks) {
      watchers.push(hooks);
    },
    read: read,
    choose: choose,
    waiting: waiting,
    writing: function () {
      return changing();
    },
    state: state,
    WAIT: WAIT
  };
  document.addEventListener("DOMContentLoaded", init);
})();
