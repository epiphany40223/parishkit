/*
 * ParishKit Help panel (#2616, UI-R-006).
 *
 * One non-modal panel that floats over the page and shows a help topic
 * beside the task. Load it with <script src defer>, beside help.css. The
 * markup is the whole interface (docs/specs/ui-conventions/spec.md, Family
 * components): the panel, its Help control (data-help-toggle), links to
 * topics (data-help-open) and the words it shows, all drawn by the server.
 *
 * The listeners are on the document, so a link drawn after the page loaded
 * works with no call. A topic is fetched by a passive read (UI-S-003), never
 * by itself a second time, and the panel touches nothing else on the page.
 *
 * Focus moves only where a person asked: into the panel as it is opened, and
 * back to its opener as it is closed from inside it. No timing decides where
 * it goes.
 */
(function () {
  "use strict";
  const root = document.documentElement;
  const panel = document.querySelector("[data-help-panel]");
  // A second copy of this file would open and close it at once.
  if (!panel || root.hasAttribute("data-help-ready")) return;
  root.setAttribute("data-help-ready", "");

  // How long a read may take before the panel says it failed.
  const READ_MS = 20000;
  // How long the said words stay in the live region (toggletip.js).
  const SAID_MS = 1500;
  // Below this the panel is a sheet over the whole page (help.css).
  const narrow = window.matchMedia("screen and (width < 60rem)");

  const heading = panel.querySelector("[data-help-heading]");
  const body = panel.querySelector("[data-help-body]");
  const topic = panel.querySelector("[data-help-topic]");
  // Where a topic's address must lie; its own end is a slash.
  const base = new URL(panel.getAttribute("data-help-base"), document.baseURI);
  const KEY = "parishkit-help:" + base.pathname;

  // Where the panel stands when no dialog holds it.
  const home = document.createComment("help panel");
  panel.before(home);

  let opener = null; // the control that opened it; null if from memory
  let asked = ""; // the topic and section the panel is open at
  let shown = ""; // the path of the topic the panel holds
  let read = null; // the AbortController of the read under way
  let pressed = null; // what the pointer pressed, while that may take focus
  let pointed = null; // the control that has focus by the pointer
  let left = null; // that control, while the person is in another window
  let typed = null; // a search field, and its words, at an Escape left to it
  let saidTimer = 0;

  // Not role="status": a page's status lines are its controls' own.
  const said = document.createElement("div");
  said.className = "visually-hidden";
  said.setAttribute("aria-live", "polite");
  said.setAttribute("aria-atomic", "true");
  said.setAttribute("data-help-said", "");
  document.body.append(said);

  /** Whether the panel shows (in a dialog that closed or went, it does not). */
  function isOpen() {
    return !panel.hidden && panel.getClientRects().length > 0;
  }

  /** Says ``text`` once, or (with "") says nothing more. */
  function say(text) {
    window.clearTimeout(saidTimer);
    said.textContent = text;
    if (text) {
      saidTimer = window.setTimeout(function () {
        said.textContent = "";
      }, SAID_MS);
    }
  }

  /** ``address`` as a URL, if it is a topic's (a path under the base). */
  function topicURL(address) {
    try {
      const url = new URL(address, document.baseURI);
      const inside = url.origin === window.location.origin && url.origin === base.origin
        && url.pathname.startsWith(base.pathname) && url.pathname !== base.pathname && !url.search;
      return inside ? url : null;
    } catch (malformed) {
      return null;
    }
  }

  /* ---- The remembered state ---------------------------------------------- */

  /** The topic this page's own Help control opens, or "". */
  function ownTopic() {
    const control = document.querySelector("[data-help-toggle]");
    const url = control && topicURL(control.getAttribute("data-help-toggle"));
    return url ? url.pathname + url.hash : "";
  }

  /**
   * Keeps ``address`` as the open topic, with the topic of the page it was
   * opened on after a space (an address holds none), or forgets it.
   */
  function remember(address) {
    try {
      if (address) window.localStorage.setItem(KEY, address + " " + ownTopic());
      else window.localStorage.removeItem(KEY);
    } catch (refused) {
      // No storage: the next page starts with the panel closed.
    }
  }

  /**
   * The topic to reopen at, or null to stay closed: the remembered one on
   * a page whose own topic is that of the page it was opened on, and on any
   * other page that page's own, so the panel does not stay at the help of a
   * page the person has left (UI-R-006).
   */
  function remembered() {
    try {
      const [address, page] = (window.localStorage.getItem(KEY) || "").split(" ");
      const url = address ? topicURL(address) : null;
      const own = ownTopic();
      return url && own && page !== own ? topicURL(own) : url;
    } catch (refused) {
      return null;
    }
  }

  /* ---- Where the panel stands -------------------------------------------- */

  /**
   * Puts ``node`` where the person can reach it: inside the modal <dialog>
   * that holds ``link`` (everything outside one is inert), else at home.
   */
  function stand(node, link) {
    const dialog = link && link.closest("dialog:is(:modal)");
    if (dialog) {
      if (node.parentNode !== dialog) dialog.append(node);
    } else if (node === panel) {
      if (home.nextSibling !== panel) home.after(panel);
    } else if (node.parentNode !== document.body) {
      document.body.append(node);
    }
  }

  /**
   * Brings the panel home, still open, if what held it no longer shows (its
   * dialog closed, or is gone). Below 60rem it would then be a sheet nobody
   * asked for, unless the person is in it.
   */
  function comeHome() {
    if (panel.hidden || isOpen() || window.matchMedia("print").matches) return;
    stand(panel, null);
    stand(said, null);
    if (narrow.matches && !panel.contains(document.activeElement)) hide();
  }

  /**
   * Whether Escape is another's: a modal dialog's that does not hold the
   * panel, or a popover's that Escape closes by itself.
   */
  function underAnother(target) {
    const modal = target instanceof Element && target.closest("[aria-modal='true']");
    return Boolean(modal && !modal.contains(panel))
      || [...document.querySelectorAll("dialog:is(:modal), [popover]:is(:popover-open)")].some(
        (each) => each.popover !== "manual" && !each.contains(panel));
  }

  /* ---- Opening and closing ----------------------------------------------- */

  /** Draws the open state on the panel and on the Help control. */
  function draw(open) {
    panel.hidden = !open;
    document.querySelectorAll("[data-help-toggle]").forEach(function (control) {
      control.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  /**
   * Opens the panel at ``url`` because a person asked, from ``link``. It is
   * visible as soon as it is not hidden, so focus goes to its heading at
   * once; help.css may slide it in, which changes nothing here.
   */
  function open(url, link) {
    // Focus that goes into the panel closes a toggletip's note, its link
    // with it, so the note's button is what focus comes back to.
    const note = link.closest(".tip-note");
    const button = note && document.querySelector(
      '[data-tip-toggle][aria-controls="' + CSS.escape(note.id) + '"]');
    panel.toggleAttribute("data-help-arriving", !isOpen());
    // A link inside the panel leaves it, and its opener, as they were.
    if (!panel.contains(link)) {
      opener = button || link;
      stand(panel, link);
    }
    stand(said, panel);
    draw(true);
    // Afresh, so it is told of the panel even if it goes at once.
    sight.disconnect();
    sight.observe(panel);
    remember(url.pathname + url.hash);
    takeFocus(heading);
    show(url, true);
  }

  /** Closes the panel: no read, no words, no focus moved. */
  function hide() {
    stopReading();
    say("");
    opener = null;
    sizes.disconnect();
    draw(false);
    panel.removeAttribute("data-help-arriving");
    stand(panel, null);
    stand(said, null);
  }

  /**
   * Closes the panel because a person asked, and gives focus back: to its
   * opener, else the Help control, else what can take it in the dialog the
   * panel was in. What takes it is brought just into view if it was not
   * (UI-A-005). With ``stay``, focus stays where it is instead.
   */
  function close(stay = false) {
    const dialog = panel.closest("dialog");
    const inside = dialog ? dialog.querySelectorAll("a[href], button, input, select, textarea, [tabindex]") : [];
    const back = [opener, document.querySelector("[data-help-toggle]"), ...inside].filter((each) => !panel.contains(each));
    remember("");
    hide();
    if (stay) return;
    const taker = back.find(takeFocus);
    if (taker) taker.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
  }

  /** Gives ``target`` focus, scrolling nothing; whether it took it. */
  function takeFocus(target) {
    if (target && target.isConnected) target.focus({ preventScroll: true });
    return Boolean(target) && document.activeElement === target;
  }

  /**
   * Opens the panel from its remembered state, as a page loads. It takes no
   * focus and says nothing but a failure. Not below 60rem, where it would
   * cover the page, and not over the control that already has focus.
   */
  function restore() {
    const url = narrow.matches ? null : remembered();
    if (!url) return;
    // Now this page's, so the page it was opened on does not bring its old
    // topic back when the person returns there.
    remember(url.pathname + url.hash);
    draw(true);
    if (covered(document.activeElement)) draw(false);
    else show(url, false);
  }

  /* ---- The topic --------------------------------------------------------- */

  /** Shows one of the panel's states: a message of its own, or the topic. */
  function state(name) {
    panel.querySelectorAll("[data-help-state]").forEach(function (message) {
      message.hidden = message.getAttribute("data-help-state") !== name;
    });
    topic.hidden = name !== "ready";
    body.setAttribute("aria-busy", name === "loading" ? "true" : "false");
    const message = panel.querySelector('[data-help-state="' + name + '"]');
    return message ? message.textContent.trim().replace(/\s+/g, " ") : "";
  }

  /** Stops the read under way; its answer is not shown. */
  function stopReading() {
    if (read) read.abort();
    read = null;
  }

  /** Shows ``url``'s topic at its section, reading it if it is not here. */
  function show(url, byPerson) {
    const address = url.pathname;
    asked = url.pathname + url.hash;
    stopReading();
    panel.querySelectorAll("[data-help-full]").forEach(function (link) {
      link.href = url.href;
    });
    if (address === shown) {
      state("ready");
      arrive(url, byPerson);
      return;
    }
    shown = "";
    const words = state("loading");
    if (byPerson) say(words);
    const mine = read = new AbortController();
    const timer = window.setTimeout(function () {
      console.warn("Help: no answer after " + READ_MS + " ms; stopped waiting.");
      mine.abort();
    }, READ_MS);
    fetchTopic(address, mine.signal).then(function (nodes) {
      if (read !== mine) return;
      if (Array.isArray(nodes)) {
        topic.replaceChildren(...nodes);
        shown = address;
        state("ready");
        const title = topic.querySelector("h1, h2, h3, h4");
        const moved = arrive(url, byPerson);
        // The section's heading is read out as it takes focus.
        if (byPerson) say(title && !moved ? title.textContent.trim() : "");
      } else {
        say(state(nodes));
      }
    }).finally(function () {
      window.clearTimeout(timer);
      if (read === mine) read = null;
    });
  }

  /**
   * Reads a topic: its nodes, or the name of the state that says why not.
   * The answer must say it is the panel's fragment, so a whole page (a
   * sign-in page, a proxy's error) is never shown in the panel.
   */
  async function fetchTopic(address, signal) {
    try {
      const answer = await fetch(address, {
        headers: { "X-ParishKit-Read": "passive", "X-ParishKit-Region": "help" },
        credentials: "same-origin", mode: "same-origin",
        redirect: "error", cache: "no-store", signal,
      });
      if (answer.status === 401) {
        return (await answer.json()).error === "signed_out" ? "signed-out" : "failed";
      }
      const fragment = answer.status === 200 && answer.headers.get("X-ParishKit-Region") === "help"
        && /^text\/html\b/i.test(answer.headers.get("Content-Type") || "");
      if (!fragment) return "failed";
      // Parsed apart, where nothing runs, and moved in as nodes.
      const parsed = new DOMParser().parseFromString(await answer.text(), "text/html");
      strip(parsed.body);
      return parsed.body.children.length ? [...parsed.body.childNodes] : "failed";
    } catch (unread) {
      return "failed";
    }
  }

  /**
   * Takes out of a topic what none may have, whatever the server's own check
   * and the page's policy let through (UI-S-001).
   */
  function strip(nodes) {
    // SVG and MathML carry their own links (xlink:href) and scripts, and a
    // topic needs neither.
    nodes.querySelectorAll("script, style, link, meta, base, iframe, object, embed, form, svg, math").forEach(function (each) {
      each.remove();
    });
    nodes.querySelectorAll("*").forEach(function (each) {
      [...each.attributes].forEach(function ({ name, value }) {
        if (/^(?:on|style$|data-help-)/.test(name)) each.removeAttribute(name);
        // Any attribute that holds an address may not run anything.
        else if (/(?:^|:)(?:href|src|srcset|action|formaction|poster)$/i.test(name)
          && /^\s*(?:javascript|vbscript|data):/i.test(value)) each.removeAttribute(name);
      });
    });
  }

  /**
   * Scrolls the panel to the section ``url`` names, or to its top. If a
   * person asked for the section, and focus is still on the panel's heading,
   * it goes on to the section's: whether it did.
   */
  function arrive(url, byPerson) {
    const id = url.hash.slice(1);
    const section = id ? topic.querySelector("#" + CSS.escape(id)) : null;
    // In a very short window the whole panel scrolls (help.css).
    const box = getComputedStyle(body).overflowY === "visible" ? panel : body;
    box.scrollTop = 0;
    if (!section) return false;
    box.scrollTop = section.getBoundingClientRect().top - box.getBoundingClientRect().top
      - parseFloat(getComputedStyle(body).paddingTop);
    if (!byPerson || document.activeElement !== heading) return false;
    if (!section.hasAttribute("tabindex")) section.tabIndex = -1;
    return takeFocus(section);
  }

  /* ---- Focus is never left under the panel (WCAG 2.2, 2.4.11) -------------- */

  /**
   * Whether the open panel covers ``target``. A control counts if any of it
   * is under the panel, a heading if any of its words are, and a box that
   * holds the page or a table only if all of it is; with ``wholly``, anything
   * only if all of it is. Only the inline place counts, since the panel is
   * as tall as the window.
   */
  function covered(target, wholly = false) {
    if (!(target instanceof Element) || target.contains(panel) || panel.contains(target)) return false;
    // What is drawn over the panel: a modal dialog, a popover.
    const above = target.closest("dialog, [popover]");
    if (above && above.matches(":is(:modal, :popover-open)") && !above.contains(panel)) return false;
    let at = target.getBoundingClientRect();
    if (/^H[1-6]$/.test(target.tagName)) {
      const words = document.createRange();
      words.selectNodeContents(target);
      at = words.getBoundingClientRect();
    }
    const over = panel.getBoundingClientRect();
    if (wholly || target.matches("main, [role='main'], [role='region']")) {
      return at.left >= over.left - 1 && at.right <= over.right + 1;
    }
    return at.right > over.left + 0.5 && at.left < over.right;
  }

  /**
   * Closes the panel, and keeps its remembered state, if focus is under it.
   * Focus stays where it is. A control the pointer put focus on is in use
   * by the pointer, which leaves the panel open.
   */
  function uncover() {
    const target = document.activeElement;
    if (isOpen() && target !== pointed && covered(target)) hide();
  }

  // The panel stops showing as the dialog that holds it closes or goes.
  const sight = new IntersectionObserver(function () {
    comeHome();
    uncover();
  });
  // The control in use, which a redrawn page may make wider. One that it moves
  // without a change of size, a scroll or a resize is not noticed until one
  // comes.
  const sizes = new ResizeObserver(uncover);

  document.addEventListener("focusin", function (event) {
    const target = event.target;
    const label = pressed && pressed.closest("label");
    // A label's press reaches a control the person may not see: one wholly
    // under the open panel is not the pointer's, so the panel closes over it
    // as for the keyboard (UI-R-006; Administrator, 2026-12-09, #2616). A
    // label that holds its control is what the person sees of it, so it too
    // must be wholly under: a control at the far end of a wide one that
    // straddles the panel's edge is reached from words in view.
    const byLabel = Boolean(label && label.control === target) && !target.contains(pressed);
    const byPointer = pressed && (target.contains(pressed) || byLabel);
    const unseen = byLabel && isOpen() && covered(target, true)
      && (!label.contains(target) || covered(label, true));
    // Focus that comes back with the window is still the pointer's.
    pointed = (byPointer && !unseen) || (left && target === left) ? target : null;
    left = null;
    // A press gives focus once; a script may then give it to the same one.
    if (byPointer) pressed = null;
    uncover();
    sizes.disconnect();
    if (isOpen()) sizes.observe(target);
    // In place before its words, so they are said.
    const link = target.closest("[data-help-open]");
    if (link) stand(said, link);
  });
  // The browser gives focus to what is pressed right after mousedown, which
  // every pointer's press sends, and to a label's control after its click
  // (below), before the control's own click or, in WebKit, after it.
  document.addEventListener("mousedown", function (event) {
    pressed = event.target instanceof Element ? event.target : null;
  }, true);
  // Both come after it: what was pressed has had its chance.
  ["mouseup", "pointercancel"].forEach(function (type) {
    document.addEventListener(type, function () {
      pressed = null;
    }, true);
  });
  window.addEventListener("blur", function () {
    left = pointed && pointed === document.activeElement ? pointed : null;
  });
  // Focus scrolls what it lands on into view after it is announced; and a
  // window or a zoom that changes size may put focus under the panel.
  document.addEventListener("scroll", uncover, { capture: true, passive: true });
  window.addEventListener("resize", uncover);
  // A sliding panel is not yet where it will be; and it slides in once.
  panel.addEventListener("animationend", function () {
    panel.removeAttribute("data-help-arriving");
    uncover();
  });

  // As the window narrows, the panel would become a sheet that nobody asked
  // for, unless the person is in it.
  narrow.addEventListener("change", function () {
    if (narrow.matches && isOpen() && !panel.contains(document.activeElement)) hide();
  });

  /* ---- The person's part ------------------------------------------------- */

  // In the capture phase, so no page handler for links acts on one first.
  document.addEventListener("click", function (event) {
    const target = event.target instanceof Element ? event.target : null;
    // A press on a label goes on to click its control and give it focus.
    const label = target && target.closest("label");
    if (label && label.control && label.control !== target) pressed = target;
    if (!target) return;
    if (target.closest("[data-help-close]") && panel.contains(target)) {
      close();
      return;
    }
    const control = target.closest("[data-help-toggle]");
    if (control) {
      const url = topicURL(control.getAttribute("data-help-toggle"));
      if (isOpen()) close();
      else if (url) open(url, control);
      return;
    }
    const link = target.closest("a[href]");
    // A new tab or window, and any other link, are the browser's.
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    if (link.hasAttribute("download") || (link.target && link.target !== "_self")) return;
    if (!link.hasAttribute("data-help-open") && !topic.contains(link)) return;
    const href = link.getAttribute("href");
    // A link to a section of the topic itself.
    const url = topicURL(topic.contains(link) && href.startsWith("#") ? shown + href : href);
    if (!url) return;
    event.preventDefault();
    open(url, link);
  }, true);

  /**
   * Whether focus is on a control in the page, outside the panel, which
   * Escape leaves where it is: a person typing in the page keeps their place
   * (UI-R-006; Administrator, 2026-12-09, #2616). Focus on no control goes
   * to the opener, as Close gives it, so the next Tab has a place to start.
   */
  function inPage() {
    const at = document.activeElement;
    return Boolean(at) && at !== document.body && !panel.contains(at);
  }

  // Escape, in this order: a toggletip's open note (toggletip.js takes it
  // early); what prevents its default, so this is heard last, on the window
  // as it bubbles; a modal dialog or a popover that Escape closes; a search
  // field it empties; then the panel.
  window.addEventListener("keydown", function (event) {
    pressed = null;
    typed = null;
    const target = event.target;
    // 229: a key of an input method, which Safari sends after it ends.
    if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    if (!isOpen() || underAnother(target)) return;
    if (target instanceof Element && target.matches("input[type='search']") && target.value) {
      typed = { field: target, words: target.value };
      return;
    }
    // Not also the dialog around a panel that one holds.
    event.preventDefault();
    close(inPage());
  });
  // A browser in which Escape empties no search field leaves it the panel's.
  window.addEventListener("keyup", function (event) {
    const unused = typed && event.key === "Escape" && event.target === typed.field
      && typed.field.value === typed.words;
    if (event.key === "Escape") typed = null;
    if (unused && isOpen()) close(inPage());
  });

  // A page that comes back as it was left follows what was remembered since.
  window.addEventListener("pageshow", function (event) {
    const url = event.persisted ? remembered() : null;
    const same = url && isOpen() && !narrow.matches && asked === url.pathname + url.hash;
    if (!event.persisted || same) return;
    hide();
    restore();
  });

  restore();
})();
