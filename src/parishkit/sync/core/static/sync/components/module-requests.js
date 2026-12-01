/*
 * The requests of a module's page (#2216 2b; modules spec, "Changes go
 * first; reads never hold a change"), so none lands on a part of the page
 * another has replaced or is about to (UI-R-010). Every in-place request
 * of the page passes here: config-form.js's (Save, Revert, Reset, the
 * switch, History's paging, Rows per page and Compare) and
 * collection-table.js's (a table's reads and changes). sync.js only
 * carries a request; this script owns its whole life.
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
 *    Focus, by who gives it back: the control that sent a request gets
 *    focus back through ParishKitSync.refocus, which first blurs a
 *    control a pointer clicked and still active, so WebKit's keyboard
 *    starting point really moves there (never after a key or an
 *    assistive click): sync.js does it for a submitter (submitInPlace
 *    and swap), and collection-table.js for a table's Turn on, Turn off
 *    and Delete, which submit its form themselves. Everything else
 *    focused after an outcome (``giveFocusBack``, a table's frame after
 *    Delete or Undo, History's table after a Revert, the switch's
 *    choice) is another element, or one focus left (the body has it),
 *    so it is never the active element and a plain focus() is the same.
 *
 * Rules, and the invariants they keep:
 *
 * - A change goes first and never waits: it is refused (nothing sent or
 *   queued) while another change is out or, from outside it, while a
 *   confirm dialog is open. So at most one change is out, and none is
 *   ever sent after the action that asked for it (a Cancel leaves
 *   nothing behind). While a change is out every other change control
 *   (data-cf-action, and each switch's choices) has the "wait" reason,
 *   whatever reasons of its own it has, its words "Wait for the current
 *   change to finish." on the line it names (UI-R-013, UI-R-011), never
 *   inert; its end takes exactly that reason away (``lock``,
 *   ``unlock``: words and aria-describedby as they were). No words are
 *   written outside those records: a refused change's control already
 *   shows the reason.
 * - Availability has one owner, sync.js's reason set: every reason a
 *   control is unavailable for (its own prerequisite, such as Save's "No
 *   changes to save." or a table's ticks; an update installing; a change
 *   out; the reload lock) is added and taken away on its own, and the
 *   control is available only once none is left, so one reason lifting
 *   never makes it available while another holds. Its line shows the
 *   highest (sync.js's REASONS order): its own request out ("busy"), then
 *   an update installing, a request this one's answer would undo
 *   ("held"), a change out ("wait"), the reload lock, and its own
 *   prerequisite last. So Save during a table's change says to wait, not
 *   "No changes to save.", and says that again once the change ends. A
 *   table's bar shares one line, which collection-table.js writes the
 *   same way.
 * - A change calls off every read out and every read waiting; once it is
 *   answered (and no confirm dialog is open) each is read again once,
 *   from its form's controls as the person left them (``resolve`` puts
 *   back values an answer redrew). A call-off returns a handle
 *   (``callOff``), and releasing every handle is the only way the reads
 *   called off go again: a change's is released exactly once whichever
 *   way it ends (answered, failed, or refused by sync.js before it
 *   started), a confirm dialog's when it closes.
 * - A read's footprint is its region plus those its form names in
 *   data-touches (``footprint``), the one source. The latest read of a
 *   form wins: one out or waiting is called off and the new one goes. A
 *   new read whose form or controls lie in the footprint of a read out
 *   calls that one off and goes first; the one called off is read again
 *   after it. Otherwise one read goes at a time, the rest waiting, one
 *   per form. Reads wait while a change is out or a confirm dialog is
 *   open. An answer called off is never shown, and a call-off is no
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
  var WAIT = "Wait for the current change to finish.";
  var CONFIRM = "dialog[open][data-revert-dialog], dialog[open][data-reset-dialog], dialog[open][data-ct-dialog]";
  // What a change makes unavailable while it is out: every action
  // (data-cf-action, which names its reason line) and each switch's
  // choices (their line is the switch's, data-inplace-status).
  var CHANGES = "[data-cf-action], form[data-cf-switch] input[type=radio]";
  var watchers = []; // each component's hooks (``watch``)
  var live = []; // the requests out now (``start`` to ``end``)
  var queue = []; // entries (``entryOf``) whose read waits, in the order asked
  var called = []; // entries whose read was called off, to read again
  var holds = []; // the call-offs (``callOff``) not yet released
  var dialogHold = null; // the open modal dialog's call-off
  var locked = []; // what ``lock`` changed: {el, described, words}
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

  /** The open confirm dialog, or null. */
  function dialog() {
    return document.querySelector(CONFIRM);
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

  /** Whether a read can go now: none out or let go, no confirm dialog open. */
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
   * control to give focus back to (an id), and its status line with the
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
    return entryOf(request.form, request.focus ? request.focus.id : "", request.line, request.said);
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
   * call-off released (no change out, no confirm dialog open), the reads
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
   * Makes every change control unavailable while a change is out, the
   * acting form's own excepted: each gets the wait reason whatever other
   * reasons it has, so one whose own reason lifts while the change is out
   * (Save once a field is edited) stays unavailable. sync.js shows the
   * highest of its reasons (``lockOne``).
   */
  function lock(acting) {
    document.querySelectorAll(CHANGES).forEach(function (el) {
      if (!acting.contains(el) && !el.contains(acting)) {
        lockOne(el);
      }
    });
  }

  /**
   * Gives one control the wait reason, its words WAIT on the line it names
   * (data-cf-action; a switch's choice, its switch's), and records what
   * it changed for ``unlock``, once: a control already waiting is left.
   */
  function lockOne(el) {
    if (sync.hasReason(el, "wait")) {
      return;
    }
    locked.push({
      el: el,
      described: el.getAttribute("aria-describedby"),
      words: el.getAttribute("data-reason-wait")
    });
    var line = el.getAttribute("data-cf-action");
    var described = (el.getAttribute("aria-describedby") || "").split(" ").filter(Boolean);
    if (line && described[0] !== line) {
      el.setAttribute("aria-describedby", [line].concat(described.filter(function (id) {
        return id !== line;
      })).join(" "));
    }
    el.setAttribute("data-reason-wait", WAIT);
    sync.addReason(el, "wait");
  }

  /** Sets an attribute back to ``value``, or removes it when it had none. */
  function restore(el, name, value) {
    if (value === null) {
      el.removeAttribute(name);
    } else {
      el.setAttribute(name, value);
    }
  }

  /**
   * Undoes ``lock`` exactly: each control still on the page loses the
   * wait reason (its words leave the line) and gets back its own words
   * and description, as they were before the change.
   */
  function unlock() {
    locked.forEach(function (record) {
      if (record.el.isConnected) {
        sync.removeReason(record.el, "wait");
        restore(record.el, "data-reason-wait", record.words);
        restore(record.el, "aria-describedby", record.described);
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
   * ends it), and a confirm dialog is modal, so nothing outside it can be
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
   * The control to give focus back to when ``request`` ends: the one
   * focused as it is sent (a hold may make it inert, an answer replace
   * it), else the button that asked for it (``focus``, an id).
   */
  function focusOf(focus) {
    var active = document.activeElement;
    var main = document.querySelector(".cf-main");
    if (active && active !== document.body && main && main.contains(active)) {
      return { el: active, id: active.id || "" };
    }
    return focus ? { el: null, id: focus } : null;
  }

  /** Whether focus can rest on ``el``: on the page, shown, not inert. */
  function focusable(el) {
    return !!el && el.isConnected && !el.closest("[inert]") && !el.disabled && el.getClientRects().length > 0;
  }

  /**
   * After a request ends: focus that a hold or the answer took away
   * (none, or on something gone, hidden or inert) goes back to the
   * control noted, or to the one that took its place (UI-R-010). Focus
   * the person or the answer put elsewhere stays.
   */
  function giveFocusBack(request) {
    var active = document.activeElement;
    if (!request.focus || (active && active !== document.body && focusable(active))) {
      return;
    }
    var el = request.focus.el;
    var target = focusable(el) ? el : document.getElementById(request.focus.id || "");
    if (focusable(target)) {
      target.focus({ preventScroll: true });
    }
  }

  /**
   * What a read may write on its status line (sync.js's pkTell): words
   * only while the line still shows what it showed when the read was
   * asked, or what the read wrote since; otherwise another request's
   * newer outcome is there, and the read says nothing. Nor while a newer
   * outcome is about to be written there (data-outcome-pending: Revert's,
   * moving to History's line just after its answer).
   */
  function teller(request) {
    return function (line, text, kind) {
      if (line && line === request.line && line.isConnected && line.textContent === request.said &&
          !line.hasAttribute("data-outcome-pending")) {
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
      write: write,
      line: line,
      said: entry ? entry.said : line ? line.textContent : "",
      focus: focusOf(entry ? entry.focus : form.pkFocus),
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
   * busy now) and its request starts; one sync.js refused never does.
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
    if (BUSY.test(form.getAttribute("data-unavailable") || "") && !already) {
      start(request);
    } else {
      releaseCallOff(request.callOff); // refused by sync.js: the reads go again
    }
  }

  /** Starts a request sync.js just sent (see the header, step 2). */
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
      lock(form);
    }
    function onEnded(event) {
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
  }

  /**
   * Ends a request, once (see the header, step 3): ``how`` is "answer"
   * (the answer replaced the region), "fail" (a refusal, no answer) or
   * "calledoff".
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
    } else if (how === "fail" && request.form.isConnected) {
      putBackShown(request.form);
    }
    var hook = { answer: "onAnswer", fail: "onFail", calledoff: "onCalledOff" }[how];
    request.hooks.forEach(function (hooks) {
      if (hooks[hook]) {
        hooks[hook](request);
      }
    });
    giveFocusBack(request);
    releaseCallOff(request.callOff); // the change's call-off, if it made one
    next();
  }

  /* ---- Submissions ------------------------------------------------------------ */

  /**
   * Whether sync.js will refuse the submission: a reason on the form (an
   * update installing refuses no read, nor its own read out: the latest
   * wins) or on its button.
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
    form.pkFocus = button.id || "";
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
      return;
    }
    if (refused(form, submitter)) {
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
   * A confirm dialog opening calls off the reads out and waiting (their
   * answers would replace what it asks about); its closing lets them go.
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
      out: live.map(function (request) {
        return { id: request.id, write: request.write, form: request.form.id || "" };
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
