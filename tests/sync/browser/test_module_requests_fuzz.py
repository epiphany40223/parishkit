"""Randomized sequences against a module page's request coordinator
(module-requests.js, #2216 2b; modules spec, "Changes go first; reads
never hold a change").

Each in-place request the page sends is held at the route and answered
later, in an order the test picks at random, while random actions go on:
every control that reads (the table's sort headings, Next and Previous,
Rows per page, Show, search typed and search with Enter; History's Next
and Previous, Compare and Rows per page), ticking rows, editing a field,
Save, the switch, the table's changes (Turn on or off, a row's Delete),
the Revert and Delete dialogs (open, Cancel, confirm), focusing a row's
name, Edit or Duplicate link, pressing the page away from any control,
a row's link pressed with unsaved edits (the leave dialog, then Stay),
and a Save sync.js refuses after the coordinator let it go (a stand-in
stops it before sync.js's listener, or has that listener refuse it).
A choice that asks for nothing (Show's choice already checked, the
words already in the box) changes nothing the model expects. The
coordinator's invariants are checked as it goes and once each sequence
settles:

1. a change is sent only by the action that asked for it: each action
   that may change something marks its form with a nonce, which its POST
   carries (attribution by content, not by timing); a POST without one,
   with a cancelled dialog's, or sent twice fails, and the coordinator's
   own count of changes sent (``ParishKitRequests.state()``) grows by at
   most one in a change's action and never otherwise;
2. at most one change is out at any moment (the coordinator's own count,
   and no POST arrives while another is unanswered);
3. no answer to a read the page called off is ever shown (each answer
   carries a marker naming its request; the page records the requests it
   aborted and every marker it shows), and no read sent before History
   was asked for replaces History. The Preview panel's own reads, which
   sync.js sends by itself, are followed too, and more strictly: their
   aborts are kept from the browser, so the answer to one called off
   always still arrives, and only the page can keep it from being shown.
   (sync.js also aborts such a read once it has used its answer, which
   calls off nothing);
4. at the end the table and History show the answer to the latest values
   the person chose, and their visible controls show the same;
5. nothing is left held, inert, busy or waiting;
6. the address, the reads' hidden controls (sort, page, Rows per page,
   Show, search; History's page and comparison) and what the table and
   History show (their address, the sorted heading) agree with the latest
   choice (a page past the end shows the last);
7. every lock and hold is undone exactly: each control on the page at the
   start of a sequence that is still the same element at its end has the
   same descriptions of the page's own (its help, what an Undo undoes),
   inert, disabled and (unless a standing reason came or went, or it
   follows the ticks) aria-disabled; after every action and once settled,
   every control's description of why it is unavailable is exactly its
   current explaining words or nothing (UI-R-013): a busy one is described
   by the working words on its line, one with another reason by that
   reason's words, one available (or quiet) by none, and never by an
   empty part, two parts, a missing id or words its line doesn't show
   (one unavailable whose line shows words for it names them, unless it
   names a field's whole help line); while a change is out
   every change control outside its form (the one sync.js has busy, found
   without an id, so Revert's and a Delete's are checked too; not found
   fails) (the switch's choices included)
   has the wait reason, whatever reasons of its own it has (an edit lifting
   Save's own never makes it available), and while one other than Save is
   out none is inert (it waits with its reason instead); once no change is
   out, "Wait for the current change to finish." is nowhere on the page;
8. focus is never left on something inert, hidden or gone;
9. a change's outcome is never overwritten by a read asked before it:
   Revert's stays on History's line until History is read again by
   choice;
10. a read of the table answered since the page region was last drawn
   says its outcome on the table's status line: one called off and read
   again after a Save's answer follows the line that answer drew;
11. every status line shows exactly what sync.js's renderer draws for it
   (``ParishKitSync.lineText``: its last outcome, then its controls'
   highest reason), after every action and once settled, and no reason's
   words are inside a live region (``ParishKitSync.lineParts``);
12. the number of status lines never grows: no line is made up and left
   behind (``.status-line`` and sync.js's invented lines counted against
   the page as first drawn);
13. once the page settles, focus is never on the body because of a swap:
   it is on the body only if the person put it there, or the control
   focused last (by its stable key: its id or data-focus-key) is no longer
   on the page to take it;
14. while a modal dialog is open no read is sent (the page records every
   read sent with one open), except the Preview panel's own, which go on
   behind it as any self-updating region's do;
15. once the page settles no call-off is outstanding (every change's and
   dialog's handle released) and no read is left called off.
16. while a read of the table's Show filter waits, the filter is the
   person's choice and nothing writes it, its radios' defaults (their
   checked attribute) included: an engine may reset an untouched radio
   from that attribute, losing the choice the read will ask for.

The damaged-config Reset is not among the actions: a damaged config shows
the table without actions, so the sequences could not change anything.

CI runs a fixed set of seeds (``SEEDS``, each kept for what it found or
catches), never a random one. Set ``PARISHKIT_COORD_SEED`` to replay or
explore one seed locally, and ``PARISHKIT_COORD_RUNS`` for the number of
sequences. A failure prints the seed and the actions of the failing
sequence.
"""

import os
import random
import re
from contextlib import suppress
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Error

from parishkit.sync.modules import storage

from .conftest import ENGINES, visit

pytestmark = pytest.mark.usefixtures("fake_module")

NAME = "fake-module"
MODULE = f"/modules/{NAME}/"
# The seeds CI runs, fixed: each catches something a seed found or a
# mutation check needed.
SEEDS = [
    2216,  # the first: catches a sort carried by a submitter, an unlock
    # that leaves aria-describedby, and config-form's double hold
    3,  # found the search's pause writing stale words over a newer read
    4,  # catches that pause tied to one drawing of the table again
]
if os.environ.get("PARISHKIT_COORD_SEED"):  # local replay only
    SEEDS = [int(os.environ["PARISHKIT_COORD_SEED"])]
RUNS = int(os.environ.get("PARISHKIT_COORD_RUNS", "20"))
STEPS = 14
WORDS = ["", "rule", "rule-1", "rule-2", "e", "rule-0"]
# Revert's outcome: it reverted, or there was nothing to change.
REVERTED = r"(Reverted to revision|Nothing changed)"
NONCE = re.compile(r'name="fuzz"\r\n\r\n(\d+)')

# Before any script of the page: every fetch carries its number (the
# marker its answer will carry), the page records each fetch it aborts
# before its answer is shown, and every marked answer it shows.
WATCH = """
(() => {
  const fuzz = (window.__fuzz = { aborted: [], applied: [], seq: 0, edits: 0 });
  // Every input and change event: whether an action asked for anything.
  ["input", "change"].forEach((type) => {
    document.addEventListener(type, () => { fuzz.edits += 1; }, true);
  });
  // The control focused last, by its stable key (invariant 13), and
  // whether the person then pressed the page away from it.
  fuzz.key = null;
  fuzz.away = false;
  document.addEventListener("focusin", (event) => {
    const el = event.target;
    fuzz.key = el.id || el.getAttribute("data-focus-key") || null;
    fuzz.away = false;
  }, true);
  fuzz.modalReads = [];
  // A change sync.js refuses (``act_refused``), never sent: "before" its
  // listener sees it, or "by" that listener, the form given a reason for
  // that moment only.
  fuzz.refuseNext = "";
  const refusing = (event) => {
    const method = (event.target.getAttribute("method") || "").toLowerCase();
    return method === "post" ? fuzz.refuseNext : "";
  };
  document.addEventListener("submit", (event) => {
    if (refusing(event) === "by") {
      const form = event.target;
      fuzz.refuseNext = "";
      window.ParishKitSync.addReason(form, "maintenance");
      setTimeout(() => window.ParishKitSync.removeReason(form, "maintenance"), 0);
    }
  }, true);
  document.addEventListener("submit", (event) => {
    if (refusing(event) === "before") {
      fuzz.refuseNext = "";
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  });
  const modal = () => {
    try {
      return document.querySelector("dialog:modal");
    } catch (error) {
      return document.querySelector("dialog[open]");
    }
  };
  const fetch = window.fetch;
  window.fetch = function (input, options) {
    options = options || {};
    const n = ++fuzz.seq;
    // A read of the Preview panel's own, sent by sync.js.
    const passive = (options.headers || {})["X-ParishKit-Read"] === "passive";
    if ((options.method || "GET").toUpperCase() === "GET" && !passive && modal()) {
      fuzz.modalReads.push(n);  // invariant 14
    }
    if (options.headers && !(options.headers instanceof Headers)) {
      options.headers["X-Fuzz-Seq"] = String(n);
    }
    if (options.signal) {
      options.signal.addEventListener("abort", () => {
        if (!document.querySelector(`[data-fuzz="${n}"]`)) fuzz.aborted.push(n);
      });
      if (passive) {  // its answer arrives even so (invariant 3)
        options = Object.assign({}, options, { signal: undefined });
      }
    }
    return fetch.call(this, input, options);
  };
  // Invariant 16: each write of a Show filter radio's checked attribute
  // (its default; a same-value write included) while a read of the
  // table's filter waits.
  fuzz.filterWrites = [];
  new MutationObserver((records) => {
    const nav = document.getElementById("ct-nav-rules");
    const requests = window.ParishKitRequests;
    records.forEach((record) => {
      if (record.target.matches("[data-ct-filter]") && nav && requests &&
          requests.waiting(nav)) {
        fuzz.filterWrites.push(record.target.value);
      }
    });
  }).observe(document, {
    attributes: true, attributeFilter: ["checked"], subtree: true
  });
  new MutationObserver((records) => {
    records.forEach((record) => record.addedNodes.forEach((node) => {
      if (node.nodeType !== 1) return;
      [node, ...node.querySelectorAll("[data-fuzz]")].forEach((el) => {
        if (el.hasAttribute("data-fuzz")) {
          fuzz.applied.push(Number(el.getAttribute("data-fuzz")));
        }
      });
    }));
  }).observe(document, { childList: true, subtree: true });
})();
"""

# Whether a request is out or a dialog open.
BUSY = """!!document.querySelector(
  '.cf-main form[data-inplace][data-unavailable~="busy"], dialog[open]')"""

# What is left held, busy, waiting or inert on the page (invariant 5).
LEFT_HELD = """() => {
  const found = [];
  const name = (el) => el.id || el.getAttribute("name") || el.tagName;
  document.querySelectorAll(".cf-main [inert]").forEach((el) => {
    found.push("inert " + name(el));
  });
  document.querySelectorAll(".cf-main [data-unavailable]").forEach((el) => {
    const reasons = el.getAttribute("data-unavailable").split(" ");
    if (reasons.some((r) => r === "busy" || r === "held" || r === "wait")) {
      found.push(reasons.join(",") + " " + name(el));
    }
  });
  document.querySelectorAll(".cf-main input:not([type=hidden]), .cf-main select")
    .forEach((el) => { if (el.readOnly) found.push("read-only " + name(el)); });
  document.querySelectorAll('.cf-main [aria-disabled="true"]').forEach((el) => {
    if (!el.getAttribute("data-unavailable") && !el.closest("[data-ct]")) {
      found.push("unavailable without a reason " + name(el));
    }
  });
  if (document.querySelector("dialog[open]")) found.push("a dialog open");
  return found;
}"""

# Every control with an id: its description, inert, disabled and
# aria-disabled, and its standing reasons (invariant 7). ``token`` marks
# the elements seen, so only the same element is compared later.
CONTROLS = """(token) => {
  const found = {};
  document.querySelectorAll(
    ".cf-main :is(button, a[data-cf-action], input:not([type=hidden]), select)[id]"
  ).forEach((el) => {
    if (token) el.__fuzz = token;
    else if (el.__fuzz === undefined) return;
    const standing = (el.getAttribute("data-unavailable") || "").split(" ")
      .filter((r) => r && !["busy", "held", "wait"].includes(r)).join(" ");
    // The page's own descriptions: the ids that name no line's part.
    const own = (el.getAttribute("aria-describedby") || "").split(/\\s+/)
      .filter((id) => id &&
        !document.getElementById(id)?.hasAttribute("data-line-part"))
      .join(" ");
    found[el.id] = {
      mark: el.__fuzz, own,
      inert: el.inert || el.closest("[inert]") !== null, disabled: !!el.disabled,
      unavailable: el.getAttribute("aria-disabled"), standing,
      ticks: el.hasAttribute("data-ct-bulk"),
    };
  });
  return found;
}"""

# Every control whose description of why it is unavailable is not
# exactly its current explaining words, or nothing (invariant 7; UI-R-013,
# Sync UI spec "Status lines"). The description sync.js keeps is a part of
# the control's reason line, or, while it is busy, the working words'
# part of a line that shows them; a part another line's (an Undo described
# by the outcome it undoes) is the page's own.
DESCRIPTIONS = """() => {
  const sync = window.ParishKitSync;
  const problems = [];
  // A line showing a request's working words: as its controls' busy
  // reason, or said as a working outcome (a request a control acts for).
  const working = (line) => {
    const drawn = sync.lineParts(line);
    return drawn.busy || (drawn.kind === "working" && !!drawn.said);
  };
  document.querySelectorAll(
    ".cf-main :is(button, a[data-cf-action], input:not([type=hidden]), select)"
  ).forEach((el) => {
    const name = el.id || el.getAttribute("aria-label") || el.outerHTML.slice(0, 60);
    const ids = (el.getAttribute("aria-describedby") || "").split(/\\s+/)
      .filter(Boolean);
    const named = ids.map((id) => document.getElementById(id));
    if (named.includes(null)) {
      problems.push([name, "names a missing id", ids.join(" ")]);
    }
    const shown = el.getAttribute("aria-disabled") === "true"
      ? el.getAttribute("data-shown-reason") || "drawn" : null;
    const own = document.getElementById(el.getAttribute("data-reason-line") || "") ||
      sync.statusLine(el);
    const parts = named.filter((part) => {
      if (!part || !part.hasAttribute("data-line-part")) return false;
      const line = part.closest("[data-line-parts]");
      return line === own || (shown === "busy" && working(line) &&
        part.getAttribute("data-line-part") === "outcome");
    });
    if (parts.length > 1) {
      problems.push([name, "described by two parts",
        parts.map((part) => part.id).join(" ")]);
      return;
    }
    const part = parts[0];
    if (!shown || shown === "quiet") {
      if (part) {
        problems.push([name, "described while " + (shown || "available"), part.id]);
      }
      return;
    }
    if (part) {
      const line = part.closest("[data-line-parts]");
      const drawn = sync.lineParts(line);
      const busy = shown === "busy" ? working(line) : drawn.busy;
      const words = (busy ? drawn.said : drawn.why).trim();
      const which = busy ? "outcome" : "reason";
      if (!part.textContent.trim()) {
        problems.push([name, "described by an empty part", part.id]);
      } else if (part.getAttribute("data-line-part") !== which ||
          part.textContent.trim() !== words) {
        problems.push([name, "described by words its line doesn't explain",
          part.textContent.trim(), words]);
      } else if (shown === "busy" && !busy) {
        problems.push([name, "busy, not described by working words", part.id]);
      }
      return;
    }
    if (named.some((line) => line && line.hasAttribute("data-line-parts"))) {
      return; // a field's help line, named whole: its words are the field's
    }
    const drawn = own ? sync.lineParts(own) : null;
    const words = drawn ? (drawn.busy ? drawn.said : drawn.why).trim() : "";
    if (words) {
      problems.push([name, "unavailable (" + shown + "), not described", words]);
    }
  });
  return problems;
}"""

# The form of the change out: the one POST form sync.js has busy (Revert's
# and a row's Delete have no id). Put in UNLOCKED and INERT_CHANGES.
ACTING = """const busy = [...document.querySelectorAll("form")].filter((form) =>
    (form.getAttribute("method") || "").toLowerCase() === "post" &&
    (form.getAttribute("data-unavailable") || "").split(" ").includes("busy"));"""

# While a change is out, the change controls outside its form without
# the wait reason, or the busy one of the change's acting control (a
# table's Turn on, outside the table's form; UI-R-023) (invariant 7),
# read in one step with what is out (an answer may end the change
# between two); null when none is out. A change out whose form isn't
# found fails, never skips the check.
UNLOCKED = """() => {
  const out = window.ParishKitRequests.state().out.filter((each) => each.write)[0];
  if (!out) return null;
  /* ACTING */
  if (busy.length !== 1) return [`the change's form: ${busy.length} busy POST forms`];
  const acting = busy[0];
  return [...document.querySelectorAll(
    "button[data-cf-action], form[data-cf-switch] input[type=radio]")]
    .filter((el) => !acting.contains(el) && !el.contains(acting))
    .filter((el) => el.getAttribute("aria-disabled") !== "true"
      || !(el.getAttribute("data-unavailable") || "").split(" ")
        .some((reason) => reason === "wait" || reason === "busy"))
    .map((el) => el.id || el.tagName);
}""".replace("/* ACTING */", ACTING)

WAIT = "Wait for the current change to finish."

# Change controls outside the acting form made inert while a change is
# out (invariant 7); the acting form's own are its to hold.
INERT_CHANGES = """() => {
  /* ACTING */
  const acting = busy[0];
  return [...document.querySelectorAll(
    "button[data-cf-action], form[data-cf-switch] input[type=radio]")]
    .filter((el) => !(acting && acting.contains(el)))
    .filter((el) => el.inert || el.closest("[inert]") !== null)
    .map((el) => el.id || el.tagName);
}""".replace("/* ACTING */", ACTING)

# Every status line whose text is not what sync.js's renderer draws for
# it, or whose reason's words are inside a live region (invariant 11),
# and how many lines there are (invariant 12). A line's parts are not
# lines of their own.
LINES = """() => {
  const sync = window.ParishKitSync;
  const wrong = [];
  const live = '[role="status"], [aria-live]:not([aria-live="off"])';
  document.querySelectorAll(
    ".cf-main .status-line, .cf-main [role=status]:not([data-line-part])")
    .forEach((line) => {
      const drawn = sync.lineText(line).text;
      if (line.textContent.trim() !== drawn.trim()) {
        wrong.push([line.id || line.className, line.textContent, drawn]);
      }
      const why = line.querySelector('[data-line-part="reason"]') || line;
      if (sync.lineParts(line).why && why.closest(live)) {
        wrong.push([line.id || line.className, "reason in a live region", drawn]);
      }
    });
  const count = document.querySelectorAll(
    ".cf-main .status-line, [id^=unavailable-reason-]:not([data-line-part])").length;
  return { wrong, count };
}"""

# Focus on the body because of a swap (invariant 13): the body has it,
# the person did not put it there, and the control focused last is on
# the page to take it.
FOCUS_LOST = """() => {
  const fuzz = window.__fuzz;
  if (document.activeElement !== document.body || fuzz.away || !fuzz.key) return null;
  const el = document.getElementById(fuzz.key) ||
    document.querySelector('[data-focus-key="' + CSS.escape(fuzz.key) + '"]');
  if (!el || el.closest("[inert], dialog:not([open])") || !el.getClientRects().length) {
    return null;
  }
  return fuzz.key;
}"""

# Where focus is left, if it is somewhere it can't be (invariant 8).
FOCUS = """() => {
  const el = document.activeElement;
  if (!el || el === document.body) return null;
  const name = el.id || el.tagName;
  if (!el.isConnected) return "gone " + name;
  if (el.inert || el.closest("[inert]")) return "inert " + name;
  if (el.disabled) return "disabled " + name;
  if (!el.getClientRects().length) return "hidden " + name;
  return null;
}"""

# The table's and History's views as each part of the page has them
# (invariants 4 and 6).
VIEWS = """() => {
  const value = (selector) => {
    const el = document.querySelector(selector);
    return el ? el.value : null;
  };
  const sorted = document.querySelector("#ct-rules th[aria-sort]");
  return {
    table: document.querySelector("#ct-rules [data-url]").dataset.url,
    history: document.querySelector("#history-region [data-url]").dataset.url,
    address: location.search,
    q: value("#ct-search-rules"),
    status: (document.querySelector("[data-ct-filter]:checked") || {}).value,
    per_page: value("#ct-rows-rules"),
    sort: value('input[type=hidden][name="sort"][form="ct-nav-rules"]'),
    p: value('input[type=hidden][name="p"][form="ct-nav-rules"]'),
    rows: value("#rev-rows"),
    page: value("[data-history-page]"),
    compare: value('#history-nav input[name="compare"]'),
    heading: sorted
      ? [sorted.querySelector("button").id, sorted.getAttribute("aria-sort")]
      : null,
    last: !document.querySelector("#ct-next-rules[type=submit]"),
    history_last: !document.querySelector("#rev-next[type=submit]"),
  };
}"""


def query(url) -> dict:
    """An address's query, one value per name."""
    return {key: values[0] for key, values in parse_qs(urlparse(url).query).items()}


def sort_of(value) -> str:
    """A sort as the address names it (the default, by name, is none)."""
    return "" if value in (None, "", "record-name") else value


def page_number(value) -> str:
    """A page as the address names it ("" and "1" are the first)."""
    return value if value not in (None, "", "1") else "1"


class Fuzz:
    """One page under random actions, its requests held at the route."""

    def __init__(self, page, rng):
        self.page = page
        self.rng = rng
        self.held = []  # [(seq, route)] not yet answered
        self.violations = []  # what the route saw (invariants 1 and 2)
        self.nonces = {}  # nonce -> the action that marked its form
        self.cancelled = set()  # nonces of dialogs cancelled
        self.used = set()  # nonces a POST carried
        self.next_nonce = 0
        self.asked = 0  # the page's newest request number when History was asked
        self.history_asks = 0  # History reads the person asked for
        self.reverted = None  # history_asks when Revert's outcome landed
        self.table_read = False  # a table read answered since cf-region drew
        self.log = []
        self.model = {
            "q": "",
            "status": "all",
            "per_page": "25",
            "sort": "",
            "p": "1",
            "rows": "25",
            "page": "1",
            "compare": "",
        }
        page.route(f"**{MODULE}**", self.on_route)

    @staticmethod
    def in_place(request) -> bool:
        """Whether a request is one of the page's in-place requests."""
        return "x-parishkit-region" in request.headers

    def on_route(self, route):
        """Hold every in-place request; let the page's loads through. A
        change is attributed by the nonce its body carries (invariant 1),
        and none may arrive while another is unanswered (invariant 2)."""
        request = route.request
        if not self.in_place(request):
            route.continue_()
            return
        seq = int(request.headers.get("x-fuzz-seq", "0"))
        self.log.append(f"  sent {seq}: {request.method} {urlparse(request.url).query}")
        if request.method == "POST":
            found = NONCE.search(request.post_data or "")
            nonce = int(found.group(1)) if found else None
            if nonce is None:
                problem = "carries no action's nonce"
            elif nonce in self.cancelled:
                problem = "was sent after its dialog was cancelled"
            elif nonce in self.used:
                problem = f"was sent twice ({self.nonces[nonce]})"
            else:
                problem = None
            if problem:
                self.violations.append(f"1: change {seq} {problem}")
            if nonce is not None:
                self.used.add(nonce)
            if any(held.request.method == "POST" for _, held in self.held):
                self.violations.append(f"2: change {seq} sent while another was out")
        self.held.append((seq, route))

    def state(self) -> dict:
        """The coordinator's own account of what is out and was sent."""
        return self.page.evaluate("window.ParishKitRequests.state()")

    def mark(self, selector, what) -> int:
        """Put a new nonce in the form ``selector`` names: the POST this
        action may send carries it."""
        self.next_nonce += 1
        nonce = self.next_nonce
        self.nonces[nonce] = what
        self.page.evaluate(
            """([selector, nonce]) => {
              const form = document.querySelector(selector);
              if (!form) return;
              let input = form.querySelector("input[name=fuzz]");
              if (!input) {
                input = document.createElement("input");
                input.type = "hidden";
                input.name = "fuzz";
                form.appendChild(input);
              }
              input.value = String(nonce);
            }""",
            [selector, nonce],
        )
        return nonce

    # ---- Answers ----------------------------------------------------------

    def answer(self, index):
        """Answer one held request, its answer marked with its number; one
        the page aborted is dropped, unless it is the Preview panel's own:
        that one is answered too late (invariant 3)."""
        seq, route = self.held.pop(index)
        passive = route.request.headers.get("x-parishkit-read") == "passive"
        late = seq in self.page.evaluate("window.__fuzz.aborted")
        self.log.append(f"  answer {seq}{' too late' if late else ''}")
        if late and not passive:
            with suppress(Error):
                route.abort()
            return
        # A table's read answers with History too: one sent before History
        # was asked for (and not called off) would replace what that newer
        # read asks.
        request = route.request
        if (
            request.method == "GET"
            and not passive
            and request.headers["x-parishkit-region"] != "history-region"
        ):
            assert seq > self.asked, (
                f"3: read {seq}'s answer would replace History asked for since"
            )
        if request.method == "GET" and request.headers["x-parishkit-region"] == (
            "ct-rules"
        ):
            self.table_read = True  # its words are due (invariant 10)
        with suppress(Error):
            response = route.fetch()
            body = response.text()
            if "text/html" in response.headers.get("content-type", ""):
                start = body.find("<", 0)
                while start >= 0 and not body[start + 1 : start + 2].isalpha():
                    start = body.find("<", start + 1)
                if start >= 0:
                    end = start + 1
                    while end < len(body) and (body[end].isalnum() or body[end] == "-"):
                        end += 1
                    body = f'{body[:end]} data-fuzz="{seq}"{body[end:]}'
            route.fulfill(response=response, body=body)
            if request.method == "POST" and request.headers["x-parishkit-region"] == (
                "cf-region"
            ):
                # Revert's outcome goes on History's line (invariant 9); any
                # other answer of the page region draws that line anew.
                swapped = response.ok and "text/html" in response.headers.get(
                    "content-type", ""
                )
                if "/revert/" in request.url and swapped:
                    self.reverted = self.history_asks
                elif swapped:
                    self.reverted = None
                if swapped:
                    self.table_read = False  # the table's line drawn anew

    def cancel(self):
        """Cancel the open dialog (not possible while its change is out):
        its nonce must never be sent."""
        # Read in one step: the dialog may close (its change answered)
        # between two.
        nonce = self.page.evaluate(
            """() => {
              const d = document.querySelector("dialog[open]");
              const input = d && d.querySelector("input[name=fuzz]");
              return d ? Number(input ? input.value : 0) : null;
            }"""
        )
        if nonce is None:
            return
        # Cancel, or the leave dialog's Stay (each sync.js's data-dialog-close).
        cancel = self.page.locator("dialog[open] [data-dialog-close]")
        if (
            self.do("cancel", lambda: cancel.click(timeout=300))
            and not self.page.locator("dialog[open]").count()
            and nonce
        ):
            self.cancelled.add(nonce)

    def settle(self):
        """Answer everything and close a dialog left open, until the page
        is idle: nothing held, nothing out, no search pause running. No
        change starts meanwhile (invariant 1)."""
        writes = self.state()["writes"]
        quiet = 0
        for _ in range(80):
            while self.held:
                self.answer(0)
            if self.page.locator("dialog[open]").count():
                self.cancel()
            self.page.wait_for_timeout(120)
            busy = self.page.evaluate(BUSY)
            quiet = quiet + 1 if not busy and not self.held else 0
            if quiet >= 3:  # longer than the search's pause
                assert self.state()["writes"] == writes, "1: a change started by itself"
                return
        raise AssertionError("the page never settled")

    # ---- Actions ----------------------------------------------------------

    def do(self, what, act, write=False):
        """Run one action; a change may start one change at once, anything
        else none (invariant 1, the coordinator's count). Returns whether
        the action happened."""
        before = self.state()["writes"]
        try:
            act()
        except Error:
            self.log.append(f"{what} (not possible)")
            return False
        self.log.append(what)
        state = self.state()
        sent = state["writes"] - before
        assert sent <= (1 if write else 0), f"1: {what} started {sent} changes"
        assert state["most"] <= 1, f"2: {state['most']} changes out at once"
        unlocked = self.page.evaluate(UNLOCKED)
        assert not unlocked, f"7: available while a change is out: {unlocked}"
        writing = [out for out in state["out"] if out["write"]]
        if writing and writing[0]["form"] != "cf-form":
            inert = self.page.evaluate(INERT_CHANGES)
            assert not inert, f"7: inert while a change is out: {inert}"
        self.check_lines()
        self.check_descriptions()
        self.page.wait_for_timeout(self.rng.choice([0, 10, 40]))
        return True

    def check_lines(self):
        """Invariants 11 and 12: every line as the renderer draws it, and
        never more lines than the page first had."""
        lines = self.page.evaluate(LINES)
        assert not lines["wrong"], f"11: lines not as drawn: {lines['wrong']}"
        assert lines["count"] <= self.lines, (
            f"12: {lines['count']} status lines, first {self.lines}"
        )

    def check_descriptions(self):
        """Invariant 7: every control described by exactly its current
        explaining words, or by nothing."""
        wrong = self.page.evaluate(DESCRIPTIONS)
        assert not wrong, f"7: descriptions not its explaining words: {wrong}"

    def usable(self, selector) -> bool:
        """Whether a control is on the page, shown and not held."""
        return self.page.evaluate(
            """(selector) => {
              const el = document.querySelector(selector);
              return !!el && el.offsetParent !== null && !el.closest("[inert]")
                && !el.readOnly && !document.querySelector("dialog[open]");
            }""",
            selector,
        )

    def tab(self, name):
        """Show a tab of the page, if it isn't shown."""
        tab = self.page.locator(f"#tab-{name}")
        if tab.get_attribute("aria-selected") != "true" and self.usable(f"#tab-{name}"):
            self.do(f"tab {name}", lambda: tab.click(timeout=300))

    def pick(self, selector):
        """A random usable element among ``selector``'s, as (its selector,
        its value), read in one step (an answer may redraw it); or
        (None, None)."""
        found = self.page.evaluate(
            """(selector) => Array.from(document.querySelectorAll(selector))
                 .filter((el) => el.id && el.offsetParent !== null
                   && !el.closest("[inert]")
                   && el.getAttribute("aria-disabled") !== "true")
                 .map((el) => [el.id, el.getAttribute("value")])""",
            selector,
        )
        if not found:
            return None, None
        key, value = self.rng.choice(found)
        return f"#{key}", value

    def click(self, what, target, history=False):
        """Click ``target`` as action ``what`` (a read of History when
        ``history``); returns whether it happened."""
        act = self.ask_history if history else self.do
        return bool(target) and act(what, lambda: self.page.click(target, timeout=300))

    def step(self):
        """One random action (a dialog open: only its own, or an answer)."""
        page, rng = self.page, self.rng
        if page.locator("dialog[open]").count():
            dialog = page.locator("dialog[open]")
            choice = rng.choice(["confirm", "cancel", "answer", "answer"])
            if (
                choice == "confirm"
                and page.locator("dialog[open][data-leave-dialog]").count()
            ):
                choice = "cancel"  # Discard would leave the page: Stay
            if choice == "confirm":
                go = dialog.locator("button[type=submit]").first
                self.do("confirm", lambda: go.click(timeout=300), write=True)
            elif choice == "cancel":
                self.cancel()
            elif self.held:
                self.do("answer", lambda: self.answer(rng.randrange(len(self.held))))
            return
        choice = rng.choice(
            [
                "search",
                "enter",
                "sort",
                "pager",
                "rows",
                "show",
                "tick",
                "edit",
                "switch",
                "history",
                "compare",
                "hrows",
                "save",
                "bulk",
                "delete",
                "revert",
                "rowlink",
                "away",
                "leave",
                "refused",
            ]
            + ["answer"] * 6
        )
        getattr(self, f"act_{choice}")()

    def act_answer(self):
        """Answer a random held request."""
        if self.held:
            index = self.rng.randrange(len(self.held))
            self.do("answer", lambda: self.answer(index))

    def act_search(self, enter=False):
        """Type words in the table's search box (and press Enter)."""
        self.tab("settings")
        if self.usable("#ct-search-rules"):
            words = self.rng.choice(WORDS)

            def act():
                self.page.fill("#ct-search-rules", words, timeout=300)
                if enter:
                    self.page.press("#ct-search-rules", "Enter", timeout=300)

            what = f"search {words!r}" + (" Enter" if enter else "")
            before = self.edits()
            # Words already in the box are no new search; Enter always is.
            if self.do(what, act) and (enter or self.edits() != before):
                self.model.update(q=words, p="1")

    def act_enter(self):
        """Type words in the search box and press Enter."""
        self.act_search(enter=True)

    def act_sort(self):
        """Sort by a random heading."""
        self.tab("settings")
        target, value = self.pick("[id^=ct-sort-rules-]")
        if self.click(f"sort {target}", target):
            self.model.update(sort=value, p="1")

    def act_pager(self):
        """The table's Next or Previous."""
        self.tab("settings")
        target, value = self.pick(
            "#ct-next-rules[type=submit], #ct-previous-rules[type=submit]"
        )
        if self.click(f"pager {target}", target):
            self.model["p"] = value

    def act_rows(self):
        """A random Rows per page for the table."""
        self.tab("settings")
        if self.usable("#ct-rows-rules"):
            size = self.rng.choice(["25", "50", "100"])
            before = self.edits()
            if (
                self.do(
                    f"rows {size}",
                    lambda: self.page.select_option(
                        "#ct-rows-rules", size, timeout=300
                    ),
                )
                and self.edits() != before
            ):
                self.model.update(per_page=size, p="1")

    def act_show(self):
        """Show All or Off."""
        self.tab("settings")
        status = self.rng.choice(["all", "off"])
        before = self.edits()
        # The choice already checked asks for nothing.
        if (
            self.usable(f"#ct-show-rules-{status}")
            and self.do(
                f"show {status}",
                lambda: self.page.click(f"#ct-show-rules-{status}", timeout=300),
            )
            and self.edits() != before
        ):
            self.model.update(status=status, p="1")

    def edits(self) -> int:
        """How many input and change events the page has seen."""
        return self.page.evaluate("window.__fuzz.edits")

    def act_edit(self):
        """Edit a settings field without saving (during a change, Save
        must stay unavailable though it now has something to save)."""
        self.tab("settings")
        if self.usable("#f-retries"):
            value = str(self.rng.randrange(1, 10))
            self.do(
                f"edit retries {value}",
                lambda: self.page.fill("#f-retries", value, timeout=300),
            )

    def act_switch(self):
        """Press a choice of the module's switch, whatever its state: it
        saves at once, or (a change out) goes back, sending nothing."""
        choice = self.rng.choice(["on", "off"])
        target = f"#switch-{NAME}-{choice}"
        if self.usable(target):
            self.mark(f"#switch-form-{NAME}", "switch")
            self.do(
                f"switch {choice}",
                # A waiting choice is aria-disabled: Playwright would wait.
                lambda: self.page.click(target, timeout=300, force=True),
                write=True,
            )

    def act_tick(self):
        """Tick or untick a row (no request)."""
        self.tab("settings")
        target, _ = self.pick("#ct-rules .ct-check")
        self.click(f"tick {target}", target)

    def ask_history(self, what, act):
        """A read of History the person asks for: from now, no read sent
        before it may replace History (invariant 3), and History's line
        may say its words (invariant 9)."""
        before = self.page.evaluate("window.__fuzz.seq")
        if self.do(what, act):
            self.asked = max(self.asked, before)
            self.history_asks += 1
            return True
        return False

    def act_history(self):
        """History's Next or Previous."""
        self.tab("history")
        target, value = self.pick("#rev-next[type=submit], #rev-previous[type=submit]")
        if self.click(f"history {target}", target, history=True):
            self.model["page"] = value

    def act_compare(self):
        """Compare a random revision."""
        self.tab("history")
        target, value = self.pick("[id^=compare-][type=submit]")
        if self.click(f"compare {target}", target, history=True):
            self.model["compare"] = value

    def act_hrows(self):
        """A random Rows per page for History."""
        self.tab("history")
        if self.usable("#rev-rows"):
            size = self.rng.choice(["25", "50"])
            if self.ask_history(
                f"history rows {size}",
                lambda: self.page.select_option("#rev-rows", size, timeout=300),
            ):
                self.model.update(rows=size, page="1")

    def act_save(self):
        """Change Retries and Save."""
        self.tab("settings")
        if self.usable("#f-retries"):
            value = str(self.rng.randrange(1, 10))
            if self.do(
                f"retries {value}",
                lambda: self.page.fill("#f-retries", value, timeout=300),
            ):
                self.mark("#cf-form", "save")
                self.do(
                    "save", lambda: self.page.click("#cf-save", timeout=300), write=True
                )

    def act_bulk(self):
        """Tick a row and turn it on or off."""
        self.tab("settings")
        boxes = self.page.locator("#ct-rules .ct-check")
        if boxes.count() and self.usable("#ct-rules .ct-check"):
            index = self.rng.randrange(boxes.count())
            if self.do(f"tick {index}", lambda: boxes.nth(index).check(timeout=300)):
                button = self.rng.choice(["#ct-on-rules", "#ct-off-rules"])
                self.mark("#ct-bulk-rules", "bulk")
                self.do(
                    f"bulk {button}",
                    lambda: self.page.click(button, timeout=300),
                    write=True,
                )

    def act_delete(self):
        """A row's Delete (opens its dialog)."""
        self.tab("settings")
        target, _ = self.pick("[data-ct-delete]")
        if self.click(f"delete {target}", target):
            self.mark("#ct-dialog-rules form", "delete")

    def act_revert(self):
        """A Revert button (opens its dialog)."""
        self.tab("history")
        target, _ = self.pick("[data-revert]")
        if self.click(f"revert {target}", target):
            self.mark("[data-revert-dialog] form", "revert")

    def act_rowlink(self):
        """Focus a row's name, Edit or Duplicate link (Tab into the table),
        as a read may be out or about to answer."""
        self.tab("settings")
        target = self.page.evaluate(
            """() => {
              const links = [...document.querySelectorAll("#ct-rules [data-focus-key]")]
                .filter((el) => el.offsetParent !== null && !el.closest("[inert]"));
              return links.map((el) => el.getAttribute("data-focus-key"));
            }"""
        )
        if target:
            key = self.rng.choice(target)
            self.do(
                f"focus {key}",
                lambda: self.page.locator(f'[data-focus-key="{key}"]').focus(
                    timeout=300
                ),
            )

    def act_away(self):
        """Press the page away from any control: focus goes where the
        person put it (the body), and stays there (invariant 13)."""
        if self.usable(".page-header h1"):

            def act():
                self.page.click(".page-header h1", timeout=300)
                self.page.evaluate(
                    "() => { document.activeElement.blur();"
                    " window.__fuzz.away = true; }"
                )

            self.do("away", act)

    def act_refused(self):
        """Change Retries and Save, refused by sync.js (before its listener
        sees it, or in it) after the coordinator called the reads off for
        it: nothing is sent, and the reads go again (invariant 15)."""
        self.tab("settings")
        if not self.usable("#f-retries"):
            return
        value = str(self.rng.randrange(1, 10))
        where = self.rng.choice(["before", "by"])
        if self.do(
            f"retries {value}",
            lambda: self.page.fill("#f-retries", value, timeout=300),
        ):
            self.page.evaluate(f"window.__fuzz.refuseNext = '{where}'")
            self.do(
                f"save refused {where}",
                lambda: self.page.click("#cf-save", timeout=300),
            )
            self.page.evaluate("window.__fuzz.refuseNext = ''")

    def act_leave(self):
        """With unsaved edits, press a row's name link: the leave dialog
        asks first (its Stay comes as a later step or when settling)."""
        self.tab("settings")
        if not self.usable("#f-retries"):
            return
        # Never the saved value: the edit must be unsaved, or the link
        # would leave the page.
        saved = self.page.evaluate("document.getElementById('f-retries').defaultValue")
        value = self.rng.choice([str(n) for n in range(1, 10) if str(n) != saved])
        if not self.do(
            f"edit retries {value}",
            lambda: self.page.fill("#f-retries", value, timeout=300),
        ):
            return
        link = self.page.locator("#ct-rules .ct-name a").first
        if link.count() and self.usable("#ct-rules .ct-name a"):
            self.do("leave", lambda: link.click(timeout=300))

    # ---- Invariants ---------------------------------------------------------

    def begin(self):
        """The start of a sequence: what every control is now (invariant
        7), and (once) how many status lines the page has (invariant 12)."""
        self.token = (self.token if hasattr(self, "token") else 0) + 1
        self.controls = self.page.evaluate(CONTROLS, self.token)
        if not hasattr(self, "lines"):
            self.lines = self.page.evaluate(LINES)["count"]

    def check(self):
        """The invariants that hold once the page has settled."""
        page = self.page
        assert not self.violations, "; ".join(self.violations)
        state = self.state()
        assert state["most"] <= 1, f"2: {state['most']} changes out at once"
        assert not state["out"] and not state["queued"] and not state["called"], state
        assert not state["handles"], f"15: {state['handles']} call-offs not released"
        assert not state["locked"], f"7: {state['locked']} controls still locked"
        fuzz = page.evaluate("window.__fuzz")
        shown = set(fuzz["applied"]) & set(fuzz["aborted"])
        assert not shown, f"3: answers to reads called off were shown: {sorted(shown)}"
        self.check_views(page.evaluate(VIEWS))
        left = page.evaluate(LEFT_HELD)
        assert not left, f"5: left held: {left}"
        self.check_controls(page.evaluate(CONTROLS, 0))
        self.check_descriptions()
        focus = page.evaluate(FOCUS)
        assert not focus, f"8: focus left on {focus}"
        lost = page.evaluate(FOCUS_LOST)
        assert not lost, f"13: focus on the body, though {lost} is there to take it"
        self.check_lines()
        modal = page.evaluate("window.__fuzz.modalReads")
        assert not modal, f"14: reads sent with a modal dialog open: {modal}"
        if self.reverted is not None and self.reverted == self.history_asks:
            line = page.locator("#cf-history-status").inner_text()
            assert re.match(REVERTED, line), f"9: Revert's outcome became {line!r}"
        left = page.evaluate("(wait) => document.body.textContent.includes(wait)", WAIT)
        assert not left, f"7: {WAIT!r} left with no change out"
        if self.table_read:
            line = page.locator("#ct-nav-status-rules").inner_text().strip()
            assert line, "10: the table's read said nothing on its line"
        writes = fuzz["filterWrites"]
        assert not writes, (
            f"16: the Show filter's defaults written while its read waited: {writes}"
        )

    def check_views(self, view):
        """Invariants 4 and 6: what the table and History show, their
        controls, hidden ones included, and the address all name the
        latest choice."""
        model = self.model
        table, history, address = (
            query(view["table"]),
            query(view["history"]),
            query(view["address"]),
        )
        expected = {
            "q": " ".join(model["q"].split()),
            "status": model["status"],
            "per_page": model["per_page"],
            "sort": sort_of(model["sort"]),
        }
        for where, names in (("shown", table), ("address", address)):
            got = {
                "q": names.get("q", ""),
                "status": names.get("status", "all"),
                "per_page": names.get("per_page", "25"),
                "sort": sort_of(names.get("sort")),
            }
            assert got == expected, f"4/6: table {where} {got}, asked {expected}"
        controls = {
            "q": " ".join((view["q"] or "").split()),
            "status": view["status"],
            "per_page": view["per_page"],
            "sort": sort_of(view["sort"]),
        }
        assert controls == expected, f"4/6: table controls {controls}, asked {expected}"
        key = model["sort"].removeprefix("-") or "record-name"
        order = "descending" if model["sort"].startswith("-") else "ascending"
        assert view["heading"] == [f"ct-sort-rules-{key}", order], (
            f"6: sorted heading {view['heading']}, asked {model['sort']!r}"
        )
        page = page_number(table.get("p"))
        assert page_number(view["p"]) == page == page_number(address.get("p")), (
            f"6: table page shown {page}, control {view['p']}, address {address}"
        )
        wanted = model["p"]
        assert page == wanted or (int(page) < int(wanted) and view["last"]), (
            f"6: table page {page}, asked {wanted}"
        )
        rows = history.get("rows", "25")
        assert rows == view["rows"] == address.get("rows", "25") == model["rows"], (
            f"4/6: History rows {rows}, select {view['rows']}, asked {model['rows']}"
        )
        hpage = page_number(history.get("page"))
        assert page_number(view["page"]) == hpage == page_number(address.get("page")), (
            f"6: History page {hpage}, control {view['page']}, address {address}"
        )
        wanted = page_number(model["page"])
        assert hpage == wanted or (int(hpage) < int(wanted) and view["history_last"]), (
            f"6: History page {hpage}, asked {wanted}"
        )
        # A page past the end showed the last, which the address now
        # names: that is the page asked for from here on, though later
        # changes may add pages.
        model["p"], model["page"] = page, hpage
        compare = history.get("compare", "")
        assert compare == (view["compare"] or "") == address.get("compare", ""), (
            f"6: compared {compare}, control {view['compare']}, address {address}"
        )
        assert compare == model["compare"], (
            f"4/6: compared {compare!r}, asked {model['compare']!r}"
        )

    def check_controls(self, now):
        """Invariant 7: each control still the same element as at the start
        of the sequence is as it was: its own descriptions, inert and
        disabled (aria-disabled may follow a standing reason, or the
        ticks; the description of why it is unavailable follows that, see
        ``check_descriptions``)."""
        for key, was in self.controls.items():
            after = now.get(key)
            if after is None or after["mark"] != was["mark"]:
                continue  # redrawn by an answer: a new control
            for name in ("own", "inert", "disabled"):
                assert after[name] == was[name], (
                    f"7: {key} {name} was {was[name]!r}, now {after[name]!r}"
                )
            if not (was["standing"] or after["standing"] or was["ticks"]):
                assert after["unavailable"] == was["unavailable"], (
                    f"7: {key} aria-disabled was {was['unavailable']!r}, "
                    f"now {after['unavailable']!r}"
                )


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)
def test_random_sequences_keep_the_coordinators_invariants(page, app, seed):
    """Random interleavings of reads, changes, dialogs and answers from
    ``seed``, each checked against the invariants as it goes and once it
    settles (module docstring)."""
    for index in range(30):
        _, _ = storage.add_record(
            NAME,
            "rules",
            {"group": f"rule-{index:02}@example.org", "enabled": index % 2 == 0},
            actor="admin@example.org",
        )
    page.add_init_script(WATCH)
    visit(page, app.url(MODULE))
    rng = random.Random(seed)
    fuzz = Fuzz(page, rng)
    for run in range(RUNS):
        fuzz.log = []
        try:
            fuzz.begin()
            for _ in range(STEPS):
                fuzz.step()
            fuzz.settle()
            fuzz.check()
        except AssertionError as error:
            raise AssertionError(
                f"PARISHKIT_COORD_SEED={seed}, sequence {run + 1} of {RUNS}: "
                f"{error}\nactions: {fuzz.log}"
            ) from None
