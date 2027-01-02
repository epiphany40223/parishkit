# ParishKit UI conventions

The general UI rules and the shared visual foundation of ParishKit's web
products: the rules every page, form, table and control follows, whichever
product it belongs to
([#2442](https://github.com/epiphany40223/parishkit/issues/2442)).

## Scope and precedence

- **Governs:** [ParishKit Sync](../sync/spec.md), every new ParishKit web
  product, and every Stewardship page on a new base template.
- **Stewardship, page by page.** Stewardship joins this family during its
  revamp ([#2420](https://github.com/epiphany40223/parishkit/issues/2420),
  [#2599](https://github.com/epiphany40223/parishkit/issues/2599)). A
  Stewardship page's base template says which spec governs its look and
  layout; behaviour rules that did not change (what "stays" in
  [where each rule lives](../stewardship/ui/spec.md#where-each-rule-lives-now))
  stay in force on both.
  - A page on a new base follows this spec and the
    [Stewardship UI spec](../stewardship/ui/spec.md), which names the base
    templates and records Stewardship's exceptions.
  - A classic page follows the
    [Stewardship UX conventions](../stewardship/ui-conventions/spec.md).
    Since every Admin page converted
    ([#3076](https://github.com/epiphany40223/parishkit/issues/3076)), only
    the error page outside both portals and a Family address's availability
    page are classic
    ([which pages](../stewardship/ui/spec.md#which-pages-this-governs)).
- **Shared by default.** ParishKit's web products have one common theme,
  language and look and feel. When it is unclear whether a UI component,
  style or behaviour belongs to one product or to all, it belongs here and
  in the family's shared code; a product keeps one to itself only for a
  recorded reason. Administrator, 2026-12-03
  ([#2599](https://github.com/epiphany40223/parishkit/issues/2599)).
- **Rules that came from Stewardship** are restated and owned here, not
  linked, so a change for classic pages never moves them.
- **Outranks product UI specs on general rules.** A product's UI spec, such
  as the [Sync UI spec](../sync/ui/spec.md) or the
  [Stewardship UI spec](../stewardship/ui/spec.md), holds only that
  product's own UI: its accent and identity, its shell, its pages and
  components, and its recorded [exceptions](#changing-this-spec). When a
  product spec disagrees with a general rule here, this spec wins and the
  product spec is corrected, unless the product spec records an exception.
- **Rule IDs.** Each rule has a stable ID such as `UI-R-001`. IDs are never
  reused or renumbered; a dropped rule keeps its ID with the word
  "Retired". Code comments, tests and reviews cite rules by ID.

## Product facts that shape the UI

- **Small parish offices.** The people who use ParishKit's admin products
  are parish staff and volunteers, not developers. Wording is plain, and
  each page says what it does and what happens next.
- **Occasional, task-driven visits.** People come to change one thing or
  check one result, so the page they land on shows problems first and puts
  the main task within one click.
- **Desktop first, phone usable.** Admin work is done at a desk; every page
  still works at 320 px, without sideways page scrolling.
- **Public repository, real people's data.** Prototypes, screenshots and
  tests use synthetic names and addresses only.

Each product records its own users and main job in its UI spec (Sync:
[users and main job](../sync/ui/spec.md#users-and-main-job); Stewardship:
[users and main jobs](../stewardship/ui/spec.md#users-and-main-jobs)).

## Interaction rules

The Administrator adopted these on 2026-11-29
([#2442](https://github.com/epiphany40223/parishkit/issues/2442)) from the
Stewardship conventions, reworded so they hold for any product. A rule
that changed in the move says so. The rules not carried over are listed in
[not carried over](#not-carried-over).

### Pages and navigation

- **UI-R-001 JavaScript is required.** Admin pages need JavaScript. Without
  it, the page shows only a panel saying JavaScript is needed; there are no
  no-script versions of controls. The server still checks every request as
  if no script had run.
- **UI-R-002 Navigation.**
  - Every page is reachable from the menu or from a parent page.
  - Every page except home, sign-in and setup has a way back.
  - A page's heading matches its menu label.
  - After an action, the person lands where they started.
  - A message that names a page links to it.
  - The menu has the same groups and entries on every page.
  - A page lives under one menu entry only.
  - There are no links at the top of a page that repeat the menu.
- **UI-R-003 Friendly failures.** A person never sees raw JSON, a stack
  trace or a server's default error page. A failed page load shows a page
  in the product's frame saying what happened and what to do next. A
  not-found page repeats nothing from the address. Only script requests get
  JSON answers.
- **UI-R-004 Out-of-date forms.** A save based on data that has changed
  since the page loaded is refused, not merged. The page says so in plain
  words ("This page is out of date"), keeps the person's edits, and offers a
  way to see the current version.
- **UI-R-005 Page help.**
  - The page's data comes first.
  - Longer explanation sits one click away, in help topics
    ([UI-R-006](#help-topics)), when the product's UI spec chooses them. A
    product may need none. Changed 2026-12-03
    ([#2599](https://github.com/epiphany40223/parishkit/issues/2599)): a
    closed "About this page" panel was the only form. Changed 2026-12-14
    ([#3196](https://github.com/epiphany40223/parishkit/issues/3196)): the
    "About this page" panel is retired as a form; a product's remaining
    panels stay only until its UI spec retires them. Since 2026-12-18
    (#3196) no page has one
    (Stewardship: [retiring About this page](../stewardship/ui/spec.md#retiring-about-this-page)).
  - A field has at most one short help line, about 25 words.
  - More help sits behind an "i" toggletip that opens on click or keyboard.
    The toggletip has one shared implementation, in the family's shared
    code, that every product with a toggletip uses; its text is announced
    once, by a live region, when it opens; its button carries
    `aria-expanded` and `aria-controls` and no `aria-describedby` pointing
    at its text (one pointing at its field's label is fine); its script
    never writes `innerHTML` from a template; and the shared component test
    of [help topics](#help-topics) covers it. Added 2026-12-03
    ([#2599](https://github.com/epiphany40223/parishkit/issues/2599)).
    - Sync's Search help
      ([Logs and Audit](../sync/ui/spec.md#logs-and-audit)) specifies a
      note that is also the field's description, heard without opening it,
      and is said aloud when it opens. It is unaffected until Sync's own
      adoption,
      [#2601](https://github.com/epiphany40223/parishkit/issues/2601).
  - Nothing is ever shown only on hover.
  - Help is written for the product's main user, named in its UI spec.
  - Internal identifiers (run numbers, key IDs, error codes) may appear
    where the person who fixes problems needs them. Changed 2026-11-29: the
    Stewardship rule bans technical-details panes.
- **UI-R-006 Help topics.** Optional; see [help topics](#help-topics).
- **UI-R-007 One shell.** A product's admin pages stand in the family's one
  sidebar shell ([the shell](#the-shell)), from the family's shared code. A
  product adds only its own entries, counts and notices to it, and never
  keeps a copy of the shell's layout or drawer. The rule applies to a
  product from its adoption of the shell (Sync in step 2, Stewardship in
  step 3 of [#2627](https://github.com/epiphany40223/parishkit/issues/2627));
  until then its own shell stands. Added 2026-12-04
  ([#2627](https://github.com/epiphany40223/parishkit/issues/2627)), under
  the Administrator's shared-by-default decision of 2026-12-03.
- **UI-R-008 Menu groups collapse.** Each menu group with a heading can be
  collapsed from its heading, and each browser remembers the groups a
  person collapsed. Every group starts open, and the group holding the
  current page is always open when a page loads. The shell's shared part
  does this ([collapsible groups](#the-shell)); a product opts in. Added
  2026-12-05 ([#2685](https://github.com/epiphany40223/parishkit/issues/2685)):
  the Administrator kept Stewardship's collapsible groups (see
  [#2662](https://github.com/epiphany40223/parishkit/issues/2662)) for both
  products.
- **UI-R-009 Help topic groups.** A product that chooses help topics sorts
  them into five groups, opens each page's Help at that page's topic, and
  cross-links the groups; see [help topics](#help-topics), "Topic groups".
  Added 2026-12-14
  ([#3196](https://github.com/epiphany40223/parishkit/issues/3196)), from
  the Administrator's outline; he approved the details that were proposed
  there on 2026-12-14 (#3196).
- **UI-R-026 A printed page is whole.** Printed with the browser's own
  Print, a page shows its title, every column and every text whole.
  Paper cannot be scrolled, so no scroll box, text box or two-line cut
  holds anything back; a table takes smaller type, and its dates may wrap
  there ([UI-R-030](#tables) is for the screen). A table's row stays on one
  page where it fits one. An open dialog is left out, except the notice
  that the person is signed out, which prints alone. What the reader left
  closed stays closed, unless the product says otherwise. Sync adopts the
  rule when its work resumes. Added 2026-12-30
  ([#4338](https://github.com/epiphany40223/parishkit/issues/4338)).

### Help topics

UI-R-006 and UI-R-009 bind only a product whose UI spec chooses help
topics; they ask nothing of any other. Added 2026-12-03
([#2599](https://github.com/epiphany40223/parishkit/issues/2599)). The Administrator
decided the points below on 2026-12-03 (#2599 and
[#2420](https://github.com/epiphany40223/parishkit/issues/2420)).

**The Help control and panel:**

- A page has one Help control, on its heading's line, which opens the
  page's topic in a help panel. Any other help link on the page (by a
  section heading, in a toggletip or an empty state) opens the same panel
  at its section.
- The panel is non-modal and floats over the page. Opening or closing it
  moves nothing on the page ([UI-R-011](#controls-and-saving)), and the
  page keeps its unsaved edits. While the panel floats, the page stays
  usable.
- Below 60rem it is a full-height sheet over the page, with Close at its
  top.
- Close or the Help control closes it and returns focus to the control
  that opened it.
  - Escape closes it too, and returns focus to that control if focus was
    in the panel. Focus on a control in the page, such as a field being
    typed in, stays where it is. (Administrator, 2026-12-09,
    [#2616](https://github.com/epiphany40223/parishkit/issues/2616).)
    Focus on no control at all goes to that control, as Close gives it, so
    the next Tab has a place to start.
  - Rejected: Escape always returns focus to the opener, because a person
    who closes the panel while typing in a field would lose their place.
  - Focus given back from a panel that was reopened from its remembered
    state (below), which no control opened, goes to the page's Help
    control.
- When a person opens it, focus moves to its heading once the panel is
  visible, found by its state and not by a fixed delay, so the reduced
  motion preference ([UI-A-007](#accessibility)) needs no second path.
- **Keyboard focus is never left hidden under the panel** (WCAG 2.2, 2.4.11
  Focus Not Obscured) at any width, including a wide screen, where the panel
  floats over the row controls at a table's right. When keyboard focus
  lands on a control under the open panel, the panel closes and focus stays
  on that control; pointer use leaves the panel open. (Administrator,
  2026-12-03, [#2420](https://github.com/epiphany40223/parishkit/issues/2420).)
  - Focus that a script moves onto a covered control (returned to a
    control by [UI-R-010](#controls-and-saving), to an error summary, or by
    a closing dialog) closes the panel too, whatever the last input, and
    stays there.
  - A click on a label that gives focus to a control wholly under the
    panel closes the panel too, and focus stays on that control, since the
    person cannot see what the click reached. A control only partly under
    it, pressed or reached by its label, leaves the panel open.
    (Administrator, 2026-12-09,
    [#2616](https://github.com/epiphany40223/parishkit/issues/2616).)
  - Rejected: the panel moves aside or narrows until the control shows,
    because the help being read would reflow or jump.
  - Rejected: the page always keeps a column free for the panel, because
    every page would lose that width, open or not.
  - A panel closed this way keeps its remembered state below; only an
    explicit close (Escape, Close or the Help control) clears it.
- Whether the panel is open is remembered per browser. On another page it
  opens at that page's own topic, the one its Help control opens. On the
  same page (a reload, or a save that returns to it), or one with the same
  topic and section, it opens at the topic it last showed. With nothing
  stored, or with storage missing or refused, the panel is closed. A panel
  reopened from that memory as a page loads takes no focus.
  - Changed 2026-12-15 (Administrator,
    [#3196](https://github.com/epiphany40223/parishkit/issues/3196)): the
    panel stayed at the last page's topic, to keep the steps in view through
    a task that spans pages. It read as a mistake: help for a page the
    person had left.
  - A page with no topic, or one whose topic the person may not read, has no
    Help control and no panel. The remembered state is kept, so the next
    page that has a topic opens it.
  - Below 60rem a page does not reopen the sheet, which would cover each
    page a person moves to; it opens there only when asked for, and the
    remembered state is kept.
- A read that fetches a topic is passive
  ([UI-S-003](#security-relevant-ui)); a failed one says so in the panel
  and links the topic's full page.

**The "i" toggletip:**

- A field's toggletip ([UI-R-005](#pages-and-navigation)) may end with a
  link to the topic section that says more.

**Topics:**

- A help centre lists every topic the person's role may use, and is where
  the panel's "Open in full page" goes.
- A topic has one audience and one voice, which the product's UI spec
  names. Its audience takes the place of the main user in
  [UI-R-005](#pages-and-navigation) for that topic.
- A topic never explains another audience's task. Where a task crosses to
  IT, an "Ask IT" callout says what to ask for and links the IT topic.
- A change to what a page does changes its topic in the same pull request.
- CI fails when a page has no topic, outside a reviewed list that may only
  shrink, or when a page, section anchor or control that a topic names no
  longer exists.

**Topic groups** (UI-R-009), from the Administrator's outline of
2026-12-14 ([#3196](https://github.com/epiphany40223/parishkit/issues/3196)).
The outline gives the five groups, the Help link to a page's topic and
cross-links throughout; the rules that spell out more than it says were
proposed, and the Administrator approved them on 2026-12-14 (#3196):

- Every topic is in exactly one of five groups. The product's UI spec says
  how each maps onto its own work, and its help centre shows them in this
  order, except the glossary (below):
  1. **Introduction:** what the product is for, its concepts, its terms (a
     glossary), and the overall flow of its work, with diagrams where the
     product's topics may hold them. The glossary is an Introduction topic,
     but the help centre shows it last, as a reference part of its own,
     and not again among the Introduction's topics.
  2. **Stages of the work:** one guide for each stage of the product's
     working cycle, with that stage's common tasks and a part on resolving
     its common problems.
  3. **Roles:** one topic for each role, saying what that role does and
     linking the guides and page topics it uses.
  4. **Questions:** short answers to the questions readers ask, each
     headed by the question itself.
  5. **Page help:** a topic for one page, or for a group of related pages
     that serve one task.
- Only a page topic names, in its metadata (Stewardship's
  front matter `pages`), the pages it is for; any topic, a guide too, may
  still link a page in its text.
- A product whose work has no stages, or that has one role, leaves out
  that group.

**Page help links:**

- A page's Help control opens the page topic that names that page: at the
  top, or at the page's own section when the topic covers several pages.
- The control's address comes from the product's page registry and the
  topics, never from a page's own template, so a page cannot point at
  another page's topic.

**Cross-links.** A topic says a thing once and links it everywhere else, as
the specs do, so copies cannot drift:

- A page topic links at least one topic of groups 1 to 3 other than the
  glossary, usually the step of the stage guide that uses the page.
- Groups 1 to 3 together link every page topic, so every page's help can
  be reached from the guides.
- The introduction links each stage guide and each role topic.
- A role topic links each stage guide its role reads.
- A role topic for a role other than the product's highest
  also links every page topic its role reads.
- A question's answer is short and links the topic section that says more.
  A stage guide's common problems link the questions and page topic
  sections that resolve them.
- A topic links a glossary term where it first uses it; the reviewer
  checks this.
- A topic's full page lists the topics that link to it
  ("Linked from"), worked out from their links, so no link is kept in both
  directions by hand.
- Tests check each rule above except the glossary's, from the step that
  writes the product's topics of groups 1 to 4.

**Shared code and tests:**

- The panel has one shared implementation, in the family's shared code. A
  product that chooses help topics uses it and never keeps its own copy.
  The toggletip's is in [UI-R-005](#pages-and-navigation).
- The panel's script never writes `innerHTML` from a template; it clones
  nodes or writes text nodes.
- One shared Playwright component test covers the panel in the three
  browser engines (Chromium, Firefox and WebKit), with axe at 320 px,
  across 641 to 760 px and at 1440 px, beyond the widths of
  [UI-A-002](#accessibility).

### Controls and saving

- **UI-R-010 Controls act in place.** A control never reloads the page or
  jumps to its top. Its result appears on a reserved status line beside
  it, which a polite live region announces, and focus stays on or returns
  to the control. A control sends one request at a time, and a saving
  request is never re-sent automatically.
- **UI-R-011 No layout shift.** Nothing appears, disappears or changes
  size under the pointer. Space for a message, reason or spinner is
  reserved in advance, or new content appears after the control rather
  than above it.
- **UI-R-012 Pages update themselves.** A page showing work in progress
  updates in place with no Refresh button.
  - Reads pause while the tab is hidden, never move focus or scroll, and
    leave fields being edited alone.
  - A reload shows the same view.
  - Reads are passive ([UI-S-003](#security-relevant-ui)).
- **UI-R-013 Unavailable until ready, with a reason.**
  - An action whose prerequisites are not met is unavailable, and the
    reason shows next to it in words.
  - It stays focusable (`aria-disabled`) with the reason as its
    description, so keyboard and screen-reader users can find out why.
  - There is one unavailable look across the product.
  - Availability is checked again when the page is shown from the
    browser's back/forward cache.
- **UI-R-014 Conditional fields.**
  - A field shows only when it applies, and is required only while shown.
  - A hidden field's value is not sent.
  - Where hiding would move the controls around it, the field stays in
    place, unavailable, with a reason.
- **UI-R-015 Field errors.**
  - A refused form marks each field at the field: `aria-invalid`, plus a
    message on the field's reserved error line, linked as its description.
  - A summary at the top of the form names each error and links to its
    field.
  - Browser and server share one validation rule, and the server always
    validates.
  - A field's mark clears when it is edited.
- **UI-R-016 Explicit save.**
  - Form edits are saved only when the person selects Save; nothing is
    autosaved.
  - A single control that is itself the choice, such as an on/off switch
    or the appearance choice, may save on change, saying so on its status
    line.
  - Whether a save takes effect at once or needs a later step is the
    product's decision, recorded in its spec. Changed 2026-11-29: the
    Stewardship Review dialog is not a general rule.
- **UI-R-017 Secret fields.**
  - A secret is typed into a masked field with a Show/Hide toggle button.
  - A saved secret is never sent back to the browser, unless the product
    spec allows a deliberate, audited reveal
    ([UI-S-004](#security-relevant-ui)); the field says one is saved and
    that typing replaces it.
  - The field masks again when the form is submitted and when the person
    leaves the page.
  - A secret field keeps `type="password"` with `autocomplete="off"` and
    opts out of password managers (`data-1p-ignore`,
    `data-lpignore="true"`, `data-bwignore`, `data-form-type="other"`),
    because browsers ignore `autocomplete="off"` on password fields and
    would offer to save an API key as the site's password.
  - See also [UI-S-004](#security-relevant-ui).
- **UI-R-018 Dates and times.**
  - Times are shown and entered in the browser's time zone, stored in UTC,
    and never labelled "UTC".
  - They are entered with the browser's native date and time inputs and
    read by one server-side parser.
  - Dates appear in the browser's locale format: compact in table cells,
    ISO 8601 in CSV files.
  - Email and other messages sent from the server name the time zone they
    use.
  - Changed 2026-11-29: Stewardship uses typed time text boxes and seven
    parish-chosen date formats.
- **UI-R-019 Reordering a list.** A list a person puts in order has a
  **Position** menu in each row. Choosing a number moves the row there at
  once and renumbers the rest.
  - Focus stays on the menu, which goes with its row. The move is said once,
    on a status line ("Envelopes moved to position 2 of 7."). The window
    scrolls only if the row went out of view.
  - The menu is the way by keyboard, touch, screen reader and a single press
    (WCAG 2.2, 2.5.7 Dragging Movements). A list may add a **drag handle**
    to each row, for a mouse or a pen. Dragging is never the only way.
  - The handle is hidden from assistive technology and takes no focus, so a
    person meets one control for the position, not two. Only the handle
    drags: the rest of the row is fields.
  - A finger on the handle scrolls the page, as anywhere else. Where a
    finger is the main pointer there is no handle.
  - While a row is dragged, it stays in its place, marked, and a line shows
    where it would go; a drop that would change nothing shows no line. Near
    the edge of the view the page scrolls toward the rest of the list. The
    pointer's press takes no focus, and Escape cancels.
  - Only the main button drags, and not with Control, which is a Mac's right
    click. A drag whose release never reaches the page ends at the next move
    and moves nothing.
  - Nothing slides or fades, so reduced motion ([UI-A-007](#accessibility))
    needs no second path.
  - A row that must stay first or last keeps its place: it has no menu and no
    handle, and says so where its menu would be ("Always first", "Always
    last"; with two at the end, "Always next to last" for the one before). No other
    row can be put past it, so the menus offer, and the status
    line counts, only the places between, and a drag that goes past it shows
    its line on its near side. A list may have several of each. Last was added
    2026-12-16
    ([#3279](https://github.com/epiphany40223/parishkit/issues/3279)), first
    2026-12-25
    ([#1063](https://github.com/epiphany40223/parishkit/issues/1063)).
  - A move or a drop changes only the page; saving is still the person's
    ([UI-R-016](#controls-and-saving)).
  - **Shared code:** `reorder.css` and `reorder.js`
    ([family components](#family-components)). No product writes its own.
  - Not covered: dragging something onto another thing, such as a calendar
    day.
  - Added 2026-12-15 by the Administrator
    ([#2995](https://github.com/epiphany40223/parishkit/issues/2995)), who
    chose the menu and the handle together.
  - Rejected: Move up and Move down buttons. A second press without moving
    the pointer lands on the neighbour's button and puts the list back.
- **UI-R-027 Back starts a form again.** After the browser's Back, an admin
  form that posts shows and holds what is saved. What was typed there and not
  saved is gone, in every browser. Only a page that the browser kept whole in
  memory comes back as it was left.
  - The form says `autocomplete="off"` in the page as the server sends it, on
    the `<form>` tag itself: Chromium and WebKit otherwise put typed values
    back, Chromium after the page's scripts have run and only in part, and by
    a field's place, so a tick could land on another row. Firefox puts none
    back on a page sent with `no-store`.
  - A field in such a form has no `autocomplete` of its own but `off`: any
    other value wins over the form's. A field that the page draws before the
    form it belongs to (`form="…"`) has that `off` too: Firefox otherwise
    misses the form's.
  - In a tab that Firefox restores, the form's `off` is missed for a multi-line
    text and for a drop-down list, which need their own, and a tick box outside
    any form is put back even with its own, so it names a form that has the mark
    (`form="…"`). Seen in Sync on 2027-01-02 in a trial by hand; not yet checked
    in Stewardship.
  - A filter form that sends its choices in the address (GET) needs no mark.
  - An exception is listed, with its reason, in the product's own test over its
    templates (Stewardship: `tests/stewardship/test_back_forms.py`; Sync:
    `tests/sync/test_back_forms.py`).
  - Rejected: putting the mark on by script, which is too late in WebKit; and
    drawing the page again from the values put back, which keeps an older text
    ready to replace a newer one.
  - Added 2026-12-31
    ([#4468](https://github.com/epiphany40223/parishkit/issues/4468)); for
    Stewardship's lists since
    [#4447](https://github.com/epiphany40223/parishkit/issues/4447), and for
    Sync since
    [#4510](https://github.com/epiphany40223/parishkit/issues/4510).

### Buttons and status

- **UI-R-020 Button emphasis.** A group of controls has at most one primary
  button. A destructive action uses the danger style. A control that shows a
  selected state (a segmented choice, a tab) is not a button. In forced
  colours, which repaint every button alike, the primary button keeps a
  2 px edge and every other button 1 px, so its emphasis is a shape and not
  only a colour ([UI-A-006](#accessibility);
  [#3093](https://github.com/epiphany40223/parishkit/issues/3093)).
- **UI-R-021 Button labels.** A label says what the button does, usually as
  a verb and an object ("Add rule"). It never breaks inside a word and
  never ends in "…".
- **UI-R-022 Status is a word, a shape and a colour.** Every state shows
  all three, never colour alone. A product uses one fixed vocabulary of
  state words, each with one icon. ("Shape" means a distinct icon, not only
  a coloured dot.)
  - States that can appear side by side, such as a run's step states, each
    have their own icon.
  - Words that mean the same outcome in different places may share one,
    such as Succeeded and Valid sharing the success icon.
  - Work in progress uses the one spinner
    ([UI-R-023](#buttons-and-status)).
- **UI-R-023 One working indicator.**
  - Work in progress shows the family spinner, always with words beside it
    ("Saving…"), in space reserved for it.
  - The working control is `aria-busy`.
  - Loading content shows still skeleton rows under real headings.
- **UI-R-024 Cautions about what cannot be undone.** Every caution that
  says an action cannot be undone, recalled, restored or resumed, that it
  permanently ends something, or that what it removed is not restored, is
  the family's irreversible caution
  ([family components](#family-components)): the warning notice with the
  warning icon. Its words, the icon's shape and the warning colour make
  the word, shape and colour of [UI-R-022](#buttons-and-status). It looks
  the same in every product and on every page; each caution keeps its own
  words.
  - Among notes about an action, only such a caution takes this look. A
    note beside an action that says what can still be done, or what stays
    as it was, is a plain notice, so the warning icon keeps its meaning. A
    refusal that only waiting clears is also the warning notice with the
    warning icon ([UI-R-025](#buttons-and-status)), drawn by the refusal
    notice, not by the caution's partial: it says why a request was not
    done, not what an action will do.
  - A caution said only in some cases (for some chosen rows) is shown or
    hidden before its dialog or region appears, so it never appears or
    vanishes under the pointer ([UI-R-011](#controls-and-saving)).
  - A dialog that names its description for assistive technology includes
    its caution in that description, so what cannot be undone is heard as
    the dialog opens.
  - Added 2026-12-10 by the Administrator
    ([#3050](https://github.com/epiphany40223/parishkit/issues/3050)); on
    2026-12-11 the Administrator added cautions that an action permanently
    ends something, such as Stewardship's Cancel setup. Changed 2026-12-14:
    a temporary refusal shares the look
    ([#3197](https://github.com/epiphany40223/parishkit/issues/3197)).
- **UI-R-025 Refusal levels.** A refusal (a request the product will not
  carry out) is one family notice at the level its HTTP status gives it,
  the same whether it is drawn as a whole page, beside the control that
  asked, or in a region the server redraws.
  - A refusal that only waiting clears (an outage, 503, or too many
    attempts, 429) is the warning notice with the warning icon, said
    politely: `role="status"`, or, for a notice a script adds, a polite live
    region that says its words (below).
  - Every other refusal (a value to correct, a changed record, a denial, a
    missing item) is the error notice with the error icon and
    `role="alert"`.
  - The word, the icon's shape and the colour agree
    ([UI-R-022](#buttons-and-status)), and the role agrees with the level,
    so a screen reader hears a temporary refusal politely and a failure at
    once. A script that adds a warning notice beside a control says its
    words in the page's polite live region, since an added status is not
    read by itself, and the notice then has no role, since a second live
    region would say them again
    ([#3360](https://github.com/epiphany40223/parishkit/issues/3360)). A
    modal dialog makes the page behind it inert, so a warning shown in one
    is said in a live region of the dialog's own, and that notice too has
    no role. A page script that says a refusal's reason in a live region of
    its own (a status line beside the field that asked) says it there only:
    the notice then has no role, whatever its level.
    A notice that takes focus as it is drawn has no role, since focus reads
    it and a live region would say it a second time.
  - A refusal that must not reveal its reason is one notice for every
    reason, so it is always the error and its level reveals nothing.
  - A standing state that a page reads again on every load and poll, such
    as a task waiting to try again or a refresh that is late, is not a
    refusal. Its notice takes the level of what it says (a failure is the
    error, waiting the warning) and keeps its panel's live region,
    `role="status"`, so a poll does not announce it again as an alert.
  - **Shared code.** Today the mapping and the notice that draws it are
    Stewardship's (`parishkit.stewardship.web.refusal_levels` and the
    template `stewardship/components/refusal-notice.html`). When a second
    product adopts this rule, they move to the shared `parishkit.ui` app:
    the mapping as a module of that app, and the notice as a partial in its
    `templates/parishkit/` beside the
    [irreversible caution](#family-components), with any script copy of
    the levels kept equal to the mapping by a test. No product keeps a copy
    of its own.
  - **Where it applies.** Stewardship applies it to every Admin error page
    ([#3100](https://github.com/epiphany40223/parishkit/issues/3100)), to
    its refusals drawn in place and in page regions
    ([#3186](https://github.com/epiphany40223/parishkit/issues/3186)), and
    to its signed-out refusal and its dialogs' refusal line
    ([#3198](https://github.com/epiphany40223/parishkit/issues/3198)). Its
    [refusal levels](../stewardship/ui-conventions/spec.md#accessibility-and-client-behavior)
    name the pages that stand apart. Sync adopts the rule when its work
    resumes.
  - Added 2026-12-14 by the Administrator
    ([#3197](https://github.com/epiphany40223/parishkit/issues/3197)), from
    Stewardship's #3100.

### Tables

- **UI-R-030 Table fit.**
  - A table fits a 1366 px laptop window. Where it cannot, it scrolls
    sideways inside its own focusable region, never the page.
  - Rows are short.
  - Numbers and dates never wrap, and numbers align at the end.
  - A value cut short shows in full on focus and hover.
- **UI-R-031 Empty tables say why.**
  - An empty table keeps its headings.
  - One row says why it is empty and what to do next.
  - An empty result from a search or filter says so, names the filter and
    offers to clear it, so it reads differently from a table with nothing
    in it.
- **UI-R-032 Row actions.**
  - A row's actions are same-sized icon buttons in its last column, each
    named for the row and with a tooltip.
  - An action that removes or deletes its row draws the trash can icon,
    whichever of the two words its name uses. (Administrator, 2026-12-15,
    [#3227](https://github.com/epiphany40223/parishkit/issues/3227).)
  - A destructive action asks first in a native `<dialog>` that names what
    will happen, never with `window.confirm()`.
  - Actions a person's role can never use are hidden. Actions unavailable
    for now follow [UI-R-013](#controls-and-saving).
- **UI-R-033 Row actions stay in view.**
  - While a table is wider than its scrolling box, its actions column and
    that column's heading stay at the box's end, and the other columns
    scroll under them.
  - A pinned cell has its row's own background, and the column a visible
    edge only while other columns are under it. The edge takes no room, so
    the box never scrolls up and down for it.
  - It applies where every row has at most two icon buttons, which take
    about a third of the table's box at 320 px. A table with a row of
    three or more, or with a button or link in words, scrolls whole, since
    the pinned column would leave too little to read.
  - A control that takes keyboard focus under the column scrolls clear of it
    ([UI-A-005](#accessibility)), and a tip or dialog opened from a pinned
    button is drawn whole, as is the focus ring of a row that takes focus.
  - The shared code does all of this from one class
    ([pinned row actions](#family-components)); no page has a rule or a
    script of its own for it. Sync adopts it when its work resumes.
  - Added 2026-12-17 by the Administrator
    ([#3277](https://github.com/epiphany40223/parishkit/issues/3277)).

### Wizards

- **UI-R-040 Wizards.**
  - **Place:** a step bar and the step's heading say where the person is,
    which steps are done and what comes next. A step that cannot open yet
    is unavailable, with its reason.
  - **Buttons:** one primary button per step, at the right, with Back at
    the left. Changed 2026-11-29: Stewardship's review wizard centres Finish on its
    last page.
  - **Primary label:** it reads "Continue to …" while the step is
    unchanged, and "Save and continue" once it has changes.
  - **Back:** it never saves. With unsaved changes, it asks before
    discarding them.
  - **Progress:** step completion is stored, so leaving and returning
    resumes. Leaving the wizard is an explicit action.

### Wording

- **UI-R-050 ParishSoft's names for its numbers.** User-facing text calls
  a ParishSoft Family's or Member's number a **Family DUID** or
  **Member DUID** ("Family DUIDs" for several), never "Family ID",
  "Member ID", "Family id" or "Member id". A button or label with no room
  for the whole name says **DUID** ("Fix DUID"), never "ID" alone.
  - It covers every label, heading, help line, help topic, dialog,
    notice, refusal, download heading and command-line message, and the
    specs and guides that quote them.
  - **Why:** DUID is ParishSoft's own term, which staff know from
    ParishSoft, so the products and ParishSoft use the same words.
  - **Not covered:** names in code (`family_id`, `member_id`, a
    `--member-id` option) and ParishSoft's API field names, which are not
    user-facing text.
  - **Guard:** `tests/test_ui_duid_wording.py` reads every product's
    templates, scripts, stylesheets and help topics whole, comments
    included, so their comments say DUID as the page does, and its Python
    string literals (not docstrings or frozen migrations). It fails on a
    retired name, also one a line break splits, and on a whole button or
    label whose "ID" names no owner ("Fix ID"); "Client ID", or "ID number"
    where the text explains what a DUID is, passes.
  - Added 2026-12-15 by the Administrator
    ([#3227](https://github.com/epiphany40223/parishkit/issues/3227),
    decision D9;
    [#3233](https://github.com/epiphany40223/parishkit/issues/3233)); short
    buttons and labels, the same day
    ([#3262](https://github.com/epiphany40223/parishkit/issues/3262)).

## Supported browsers

- **UI-B-001 Browser floor.** Every page works, with its whole layout, in
  Safari 16.4 (iOS and iPadOS 16.4, March 2023), Chrome 111 and Edge 111
  (March 2023) and Firefox 121 (December 2023), and in every later
  version; another Chromium browser counts by its Chromium version.
  Administrator, 2026-12-05
  ([#2660](https://github.com/epiphany40223/parishkit/issues/2660)).
  - **At the floor, used freely:** range syntax in `@media` and
    `@container` queries, `@container`, `color-mix()`, `:has()`, the `dvh`,
    `svh` and `lvh` units, the `lh` unit and `scroll-padding`.
  - **Above the floor, only with a fallback:** a feature some floor
    browser lacks is used only where that browser still gets a working
    page, such as inside an `@supports` test for it. `light-dark()`
    colours fall back to their light values ([tokens](#tokens)). A
    feature whose absence costs only polish (balanced heading lines, a
    reserved scrollbar gutter, a text box that grows with its text) needs
    no fallback.
  - **CSS nesting is not used:** Safari has it from 16.5 (17.2 without a
    leading `&`), Chrome from 112 and Firefox from 117.
  - **Why these versions.** Safari 16.4 is the first Safari with range
    syntax in media queries; below it a phone never gets the narrow
    layout. Every iPhone that runs iOS 16 can update to 16.7. Chrome 111
    is the first Chrome with `color-mix()`. Firefox 121 is the first
    Firefox with `:has()`, which the stylesheets use in over a hundred
    rules; Firefox updates itself, and its extended-support releases from
    128 are above the floor (115, the last for Windows 7 to 8.1 and older
    macOS, is not). Phones stuck on iOS 15 (iPhone 6s and 7) are below the
    floor. In practice, Firefox ESR 115 (Windows 7 to 8.1 and macOS 10.12
    to 10.14) and Chrome 109 (Windows 7 and 8.1) are below the floor, so
    people on those see the Family form's update notice.
  - **Checked by** `tests/test_browser_floor.py`, whose table names each
    feature's first Safari, Chrome and Firefox versions and its fallback.
    Moving the floor changes this rule and that test's one floor line
    together.

## Accessibility

- **UI-A-001 WCAG 2.2 AA.** Every page meets WCAG 2.2 level AA in both
  colour schemes: 4.5:1 for text, 3:1 for control borders, focus rings and
  meaningful graphics.
- **UI-A-002 Checked pages.** Every page and every state of it passes
  axe-core's WCAG 2.2 AA rules with no violations, at 1440 px and 320 px,
  in light and dark.
- **UI-A-003 Visible labels.** Every control has a visible label; an icon
  button carries an accessible name, and the name of a control repeated in
  every row says which row it acts on ("Edit lectors@…").
- **UI-A-004 Targets.** Every target is at least 24 px square at every
  width, 320 px included.
- **UI-A-005 Focus.** Keyboard focus is always visible, as the family
  layer's focus ring, and never trapped except inside an open dialog.
- **UI-A-006 Never colour alone.** See
  [UI-R-022](#buttons-and-status).
- **UI-A-007 Reduced motion.** Under the reduced-motion preference nothing
  slides, spins or fades; the working state still shows in words.

## Visual foundation (the family layer)

**Direction.** The family look is the category standard for admin tools,
played straight: quiet neutrals, one accent per product, the device's own
type, full-bordered panels and notices, and no parish-themed or novelty
styling. The quality bar is GitHub's settings pages, Linear, the Stripe
Dashboard and the Google Workspace Admin console. The Administrator chose
this on 2026-11-29, over three themed directions in an Impeccable design
round
([#2436](https://github.com/epiphany40223/parishkit/issues/2436)).

ParishKit products share one **family layer**, a stylesheet that holds
everything except a product's accent and shell. Its values live only in
the file; this spec names the tokens and their roles, so the two cannot
disagree on a number.

- **Source of values:** `parishkit.css`, in the shared `parishkit.ui` app at
  [`src/parishkit/ui/static/parishkit/parishkit.css`](../../../src/parishkit/ui/static/parishkit/parishkit.css),
  beside the icon sprite (`icons.svg`) and the JavaScript-is-on marker
  (`theme.js`). No product ships a copy. The approved reference,
  [`docs/specs/sync/ui/prototypes/static/parishkit.css`](../sync/ui/prototypes/static/parishkit.css),
  has the same bytes; a test keeps them equal.
- **Behaviour:** A family component's behaviour ships in the family script
  beside the family stylesheet, so every product gets it. The prototype's
  is [`parishkit.js`](../sync/ui/prototypes/static/parishkit.js); a
  product's own script holds only its shell and its own components.
- **The family layer is product-neutral.** It declares no hue of its own;
  every accent comes from the [product layer](#the-product-layer-contract).
- **Strict CSP.** No inline script, inline style, `style` attribute or
  event-handler attribute (see [security-relevant UI](#security-relevant-ui)).

### Tokens

| Group | Tokens | Role |
|---|---|---|
| Surfaces | `--surface`, `--surface-subtle`, `--surface-sunken`, `--surface-hover` | Work area; sidebar and table headings; unavailable controls and skeletons; row hover |
| Lines | `--border`, `--border-control`, `--border-unavailable` | Dividers; borders of inputs and secondary buttons (3:1); borders of unavailable fields |
| Text | `--text`, `--text-muted`, `--text-subtle` | Body; secondary text and help; placeholders and unavailable labels |
| Status | `--success`, `--warning`, `--danger`, each with `-soft` and `-border`; `--danger-hover`, `--danger-on` | Status words, icons, notices and badges; destructive buttons. Information uses the product accent (see [the contract](#the-product-layer-contract)) |
| Type | `--font`, `--font-mono`, `--text-xs` … `--text-2xl` | The device's interface font; a fixed seven-step size scale |
| Space | `--s1` … `--s12` | A 4 px grid |
| Shape | `--radius-sm`, `--radius`, `--radius-lg`, `--shadow-pop`, `--scrim` | Corners of small parts, controls, panels; the one shadow, for floating layers, and the scrim that dims the page behind a dialog or drawer |
| Size | `--control-h`, `--control-h-sm`, `--content-max` | Control heights; the widest a content column grows |
| Motion | `--ease` | The one easing curve for state changes |

- Every colour token has a light and a dark value, declared once with
  `light-dark()`, so the schemes cannot drift. A product that uses the
  family layer must also load the family's `fallback-light.css`, after
  `parishkit.css` ([UI-B-001](#supported-browsers)): it gives browsers
  without `light-dark()` the family tokens' light values, whatever their
  scheme, and a test keeps them equal to `parishkit.css`. The product must
  supply light values the same way, in its own layer and with a test, for
  each of its own `light-dark()` values (its accent set, `--focus` and
  `--selection` included); without them the focus ring vanishes there
  ([UI-A-005](#accessibility)).
- `--scrim` is declared on `::backdrop` as well as `:root`, in both
  sheets: a dialog's backdrop inherits nothing before Chrome 122, Safari
  17.4 and Firefox 120, so below them it would otherwise get no scrim.
- `--surface-subtle` is darker than `--surface` in both schemes, so a
  card or panel on the chrome layer reads as raised, never sunken
  ([#2802](https://github.com/epiphany40223/parishkit/issues/2802)).
  `--surface-sunken` is darker than `--surface` in both schemes too, so
  an unavailable control, neutral badge, skeleton or progress track in a
  card reads as recessed
  ([#2812](https://github.com/epiphany40223/parishkit/issues/2812)); in
  dark it lies between `--surface-subtle` and `--surface`, so the chrome
  layer stays the darkest and no part turns near-black. Tests keep these
  orders.
- An unavailable field (disabled or `aria-disabled`) has the sunken fill,
  `--text-subtle` words and the `--border-unavailable` edge, and an
  unavailable check box or radio's words are `--text-subtle` too, whether
  its label wraps the box or sits beside it, with one rule on every
  converted Admin page
  ([UI-R-013](#controls-and-saving),
  [#3094](https://github.com/epiphany40223/parishkit/issues/3094),
  [#3247](https://github.com/epiphany40223/parishkit/issues/3247)). In
  dark the sunken fill is barely darker than the work area, so the edge
  fades to the `--border` value, as an unavailable button's does; in light
  it stays the control edge, since the sunken fill already reads as
  unavailable there. The words still meet the 4.5:1 of
  [UI-A-001](#accessibility) on the fill, although WCAG exempts unavailable
  controls. A locked list box's chosen items, which a browser draws on its
  own grey, are drawn on the `--border` colour with `--text-muted` words,
  which meet it too
  ([#2804](https://github.com/epiphany40223/parishkit/issues/2804)). The
  faded edge falls below its 3:1 for control borders, as
  WCAG allows for an unavailable control. Two marks outrank the faded
  edge: a focused `aria-disabled` field keeps the focus edge, and a refused
  and unavailable field keeps its whole error look (the red edge and its
  inset line, [UI-R-015](#controls-and-saving)), since the error line
  beside it still asks the reader to act. Tests check both schemes.
- Colours, type sizes, spacing, corner radii and control heights come
  from tokens only. Layout widths and small one-off offsets (a column's
  minimum width, a hairline nudge) may be literal values in `rem`.
- The type is the device's interface font, with no web fonts. Sizes are
  fixed, not fluid. Numbers in tables use tabular figures.
- Shadows appear only on floating layers (menus, dialogs). Notices and
  panels have full borders, never a coloured side bar.

### Appearance

- **UI-V-001 Light, Dark or Match this device.** Every product offers the
  three, with Match this device as the default.
- **UI-V-002 The choice follows the account.** It is each person's saved
  preference, not a browser setting, so it follows them to every computer.
  The server renders `<html data-theme="light|dark">` from it, with no
  attribute for Match this device, so the first paint is right and no
  script runs before it.
- **UI-V-003 Applies at once, saves in place.** Choosing applies
  immediately; a failed save puts the previous choice back and says why on
  the control's reserved status line.

Where the switch sits is the product's choice (Sync: the foot of its
sidebar).

### Density

- **UI-V-004 Comfortable size.** Optional: a product may offer the family's
  comfortable size on public-facing pages, where its UI spec says so.
  - The values live only in the family's `comfortable.css`, which changes
    sizes and spacing, never a colour. A product switches it on with
    `data-density="comfortable"` and sets no sizes of its own.
  - Admin pages keep the family's standard size. A region of one that shows
    how a public page will look may take the switch on its own element
    ([#2995](https://github.com/epiphany40223/parishkit/issues/2995)), so the
    two cannot differ in size.
  - Approved 2026-12-03
    ([#2420](https://github.com/epiphany40223/parishkit/issues/2420)).

### Icons

One authored SVG sprite per product family, drawn on a 24 px grid in
strokes and `currentColor`. An icon sits beside a word or carries an
accessible name. Unicode glyphs and emoji are never icons.

## The product layer contract

A product stylesheet imports the family layer and adds its own layer.

**A product sets:**

- **Its accent**, as the token set `--accent`, `--accent-hover`,
  `--accent-text`, `--accent-soft`, `--accent-on`, `--focus` and
  `--selection`, each with light and dark values. Each must meet the
  contrast in [UI-A-001](#accessibility) against the family surfaces. They
  are separate tokens rather than one value with derived shades, because a
  shade worked out by formula does not reliably pass contrast in both
  schemes. A product may have several such sets for its customer to choose
  from; each meets the same contrast, and a page uses one.
- **Its name and mark**, and how a customer's own logo is shown.
- **What its shell holds:** its navigation entries and their counts, its
  page-wide notices, and where global controls such as the appearance
  switch sit. The shell itself is the family's
  ([UI-R-007](#pages-and-navigation)).
- **Its own components**, built from family tokens.

**A product does not set:** the success, warning and danger colours,
neutrals, the type scale, the spacing grid, corner radii, or the focus
ring's shape (its colour is the product's `--focus`). A product needing
one of those changes this spec. Switching on the family's comfortable size
([UI-V-004](#density)) is not setting one.

The accent marks only primary actions, the current place in navigation,
selection and links. It is never decoration. It also serves as the
**information** status colour (info notices, and the Running and Preview
badges) and as the fill of progress bars, so neutral activity reads in the
product's colour while success, warning and danger stay the family's.

## Family components

The family layer provides each of these. Each product uses them as they
are, and its UI spec links the prototypes that show them in every state.

The reference rendering of each is in the
[Sync prototypes](../sync/ui/prototypes/index.html). Its first state is on
[the visual system page](../sync/ui/prototypes/foundations.html), and the
rest on [common states](../sync/ui/prototypes/states.html).

| Component | Classes | Required states and behaviour |
|---|---|---|
| Buttons | `.btn`, `-primary`, `-danger`, `-quiet`, `-sm`, `-icon`, `-wrap` (a label of any length, which wraps) | Default, hover, focus, unavailable with a reason ([UI-R-013](#controls-and-saving)), working (`aria-busy`, spinner and words, keeps its look) |
| Fields | `.field`, `.label`, `.help`, `.field-error`, `.input`, `.select`, `.textarea`, `.check`, `.search` | A visible label, at most one help line, a reserved error line ([UI-R-015](#controls-and-saving)), refused (`aria-invalid`: a doubled edge, and in forced colours an outline inside the border, so the mark is never colour alone and no field changes size; [UI-A-006](#accessibility), [UI-R-011](#controls-and-saving), [#2944](https://github.com/epiphany40223/parishkit/issues/2944)), unavailable with a reason (see [the unavailable field](#tokens)), read-only |
| Segmented choice | `.segmented` | Native radios; one selected; for two to four short options |
| Tabs | `.tabs` | ARIA tabs with arrow keys, for panels of one form or one view; the current tab in the URL; an unavailable tab greyed out, with its reason; one line that scrolls sideways where it is wider than its box, fading out at its end while more tabs follow there: an overlay that takes no room, drawn only while the row can scroll further (the optional `tabs.js`, loaded with `defer`, marks the row; Sync's two-tab rows, which fit, do not load it yet), so a row that fits looks as it would with no fade ([#3423](https://github.com/epiphany40223/parishkit/issues/3423)); a tab brought into view stops short of the fade |
| Section navigation | `.tabs` on a `<nav>` | Links styled as tabs, for sections that each have their own address (and, where they edit, their own Save); the `<nav>` named for what it navigates (for example aria-label "Settings sections"); the current one marked `aria-current="page"`; one line that scrolls sideways on a narrow screen, keeping the current link in view (`tabs.js` scrolls the row to it, never the page, as the page opens and when the row's size changes) and fading out at its end as [Tabs](#family-components) do |
| Notices | `.notice-info`, `-success`, `-warning`, `-danger` | An icon, a title, a body and at most one action; a full border; the icon in a column of its own beside the text at every width, 320 px included (approved 2026-12-03, [#2420](https://github.com/epiphany40223/parishkit/issues/2420); [#2643](https://github.com/epiphany40223/parishkit/issues/2643)); below 40rem the action goes under the text, lined up with it, and wraps only where it is longer than the line; from 40rem it stands at the notice's end, beside the text, taking at most half the notice, so in a narrow panel or dialog the text keeps a readable width. A notice without an icon gives its text the whole line. A product's sheet spaces a notice but never redraws this layout |
| Irreversible caution | `.notice-warning` with the warning icon, drawn by the partial `parishkit/irreversible-caution.html` | Every caution about what cannot be undone ([UI-R-024](#buttons-and-status)); see below |
| Badges | `.badge-*` | A status word with an icon ([UI-R-022](#buttons-and-status)) |
| Panels and facts | `.panel`, `.facts` | A header, a body and an optional footer; facts as a definition list |
| Tables | `.table-wrap`, `.table`, `.sort`, `.table-footer` | Sortable headings with `aria-sort`, a pager, and the empty, filtered-empty and loading states ([UI-R-030](#tables) to [UI-R-033](#tables)) |
| Dialogs | `.dialog` | A native `<dialog>`, titled with a question; stays open while its request is out, with its own reserved status line for a refusal; focus returns to the opener |
| Status line | `.status-line` | Reserved space under a control for its result or reason ([UI-R-010](#controls-and-saving)) |
| Working | `.spinner`, `.skeleton`, `.progress` | One spinner with words; still skeleton rows; a progress bar whose value is set by script, never by a `style` attribute |
| Error summary | `.error-summary` | Focused when shown; links each error to its field |
| JavaScript panel | `.js-required`, `.no-js-panel` | [UI-R-001](#pages-and-navigation) |
| Skip link | `.pk-skip-link` | A page's first Tab stop, shown only while focused, leading to its main content ([UI-A-005](#accessibility)); at least a control's height, so 44 px at the comfortable size ([UI-V-004](#density)); every family page uses it, with or without the shell ([#2643](https://github.com/epiphany40223/parishkit/issues/2643)) |
| Shell | `.shell`, `.sidebar`, `.topbar` and the classes below | `shell.css` and `shell.js`, separate files that are not part of `parishkit.css`, and the opt-in `nav-groups.css` and `nav-groups.js`; see [the shell](#the-shell), [UI-R-007](#pages-and-navigation) and [UI-R-008](#pages-and-navigation) |
| Toggletip | `.tip-line`, `.tip-toggle`, `.tip-note` | Optional `toggletip.css` and `toggletip.js`; see below and [UI-R-005](#pages-and-navigation) |
| Pinned row actions | `.table-actions` | Optional `pinned-actions.css` and `pinned-actions.js`; see below and [UI-R-033](#tables) |
| Drag to reorder | `.reorder-handle` | Optional `reorder.css` and `reorder.js`; see below and [UI-R-019](#controls-and-saving) |
| Help panel | `.help-panel`, `-top`, `-body`, `-state`, `-topic`, `-foot` | Optional `help.css` and `help.js`; see below and [UI-R-006](#help-topics) |

The irreversible caution is the family's one template partial, in the
shared `parishkit.ui` app's `templates/parishkit/`, which every product's
template loader finds. A product's template gives it the caution's words
and never writes the notice out itself:

```django
{% translate "Email already sent cannot be recalled." as caution %}
{% include "parishkit/irreversible-caution.html" with caution=caution %}
```

- It draws `<p class="notice notice-warning" data-irreversible-caution>`
  with the warning icon (the family's sprite, from the product's static
  files) and the words in `.notice-body`. It has no title, unlike the
  [notice](#family-components) it is drawn from: the caution's words are
  its body, so no product adds a "Warning" heading of its own.
- An optional `caution_id` gives the notice an `id`, so a dialog can name
  it in its accessible description (UI-R-024).
- A caution said only in some cases is hidden by a wrapper of the product's
  own, so the partial's markup never changes.
- A guard test (`tests/test_ui_irreversible_caution.py`) fails when a
  template says something cannot be undone, recalled, restored or resumed,
  or is not restored, outside the partial, or a script says it at all.
  Comments are exempt, as are a few reviewed sentences that describe a
  page or a past action rather than caution before one, each named in the
  test.

A product's page that uses the toggletip loads `toggletip.css` after
`parishkit.css`, and `toggletip.js` with `defer`. Markup is its whole
interface: `data-tip-toggle` marks the button, and the button's
`aria-controls` names its one note, which starts `hidden` and directly
follows the button. Neither stands in a live region, nor the button in a
`<label>`. The script's listeners are on the document, so tips drawn later
work with no call and removed ones leave nothing behind. The button needs its
own name; `aria-describedby` may name its field's label, never the note or
anything around it. (The `href` is the product's address of the sprite.)

- Tab from the button goes into a link in the note, and Shift+Tab back;
  neither closes it.
- Its button, Escape, a press outside, or a press on the note closes it; so
  does its button or note leaving view. A press outside or on the note
  leaves focus where it went.
- Escape closes the note wherever focus is. With focus on the button or in
  the note it returns focus to the button, and elsewhere leaves focus
  where it is. While focus is in the note's own layer (the page, or the
  modal dialog the note is in) the key closes nothing else. With focus in
  another layer, such as a modal dialog opened while the note was open,
  the key goes on too, so that dialog closes on it.
- Focus moving on (Tab past the note, or Shift+Tab before its button) leaves
  it open, as Stewardship's does: it opened on a press, not on focus, so
  WCAG 1.4.13 (content on hover or focus) does not apply.
- A press outside is a tap or click anywhere but the button and its note,
  plain text and the page's background included, and it closes the note as
  it ends. The script reads pointer events, not `click`, because iPhone and
  iPad Safari send no click to the document for a tap on plain text
  ([#2706](https://github.com/epiphany40223/parishkit/issues/2706)); a
  finger that scrolls the page (the browser cancels its press) leaves the
  note open.
- A press on the note is a tap or click that begins and ends on the note,
  and it closes the note as it ends, unless the person is selecting its
  words (the selection is not collapsed): a floating note may cover the next
  field, so a tap on it is how a person reaches what lies under it. A click
  on words already selected closes it if the selection is gone as the click
  comes; where a browser clears it only after the click, the next click
  closes it. A link or control in the note does what it does when
  activated, and the note closes too. Only the primary pointer counts, and
  of a mouse only its main button.
- What the note's link opens (a help panel) and later gives focus back, gives
  it to the note's button, `[data-tip-toggle][aria-controls="<note id>"]`:
  activating its link closed the note, so the link is hidden.
- Both products' toggletips behave the same by these rules, which are
  Stewardship's
  ([Page help](../stewardship/ui-conventions/spec.md#page-help),
  [#1289](https://github.com/epiphany40223/parishkit/issues/1289);
  Administrator, 2026-12-05,
  [decision](https://github.com/epiphany40223/parishkit/issues/2610#issuecomment-7447205804)).
  Stewardship runs this code on every page with a tip and keeps no copy
  of its own
  ([#2728](https://github.com/epiphany40223/parishkit/issues/2728)) and no
  look of its own
  ([#2804](https://github.com/epiphany40223/parishkit/issues/2804)).

```html
<div class="tip-line">
  <label class="label" for="sender" id="sender-label">Sender name</label>
  <button class="tip-toggle" type="button" data-tip-toggle
    aria-expanded="false" aria-controls="sender-tip"
    aria-label="More information" aria-describedby="sender-label"><svg
    class="icon" aria-hidden="true"><use href="icons.svg#i-info"/></svg></button>
  <span class="tip-note" id="sender-tip" hidden>Shown as the From name.</span>
</div>
```

A product whose tables pin their row actions loads `pinned-actions.css`
after `parishkit.css`, and `pinned-actions.js` with `defer`. Markup is its
whole interface:

- `.table-actions` marks each row's last cell, the one that holds its
  actions, an empty one included. The heading row's last cell is a `th`,
  also when it is empty, and needs no mark. The table is a child of
  its scrolling box, which has a solid background.
- The sheet counts the buttons and pins the column by itself, so it is in
  place from the first paint and no size is measured
  ([UI-R-011](#controls-and-saving)). It draws a pinned cell in its row's
  colour, whether the sheet that colours the row does so on the row or on
  its cells.
- The script marks the box `data-columns-under` while columns are under the
  pinned one, for its edge, and scrolls a control focused there clear. A
  table drawn later works with no call.
- A product's sheet takes a table back by setting `--actions-position:
  static` on it. None does now: Stewardship's classic Admin pages did, for
  two larger buttons on a small phone, until they went
  ([#3076](https://github.com/epiphany40223/parishkit/issues/3076)).

A page whose list can be dragged into order loads `reorder.css` after
`parishkit.css`, and `reorder.js` with `defer`. Markup is its interface:

- `data-reorder` marks the list, `data-reorder-item` each row (a child of the
  list), and `data-reorder-handle` the handle. A hidden row takes no part. The
  script's listeners are on the document, so rows drawn later work with no
  call.
- `data-reorder-first` and `data-reorder-last` mark a row that must stay first or
  last, with no handle. No drop and no `move` puts a row past it. Those rows stand
  together at their end of the list.
- A drop moves the row in the page and sends `parishkit:reorder`, which
  bubbles, from it. The page then renumbers its menus and says the move.
- The page's own control moves a row with
  `ParishKitReorder.move(row, before)`, where `before` is the child of the
  list to stand before, or null for the end (before the rows that stay last).
  The rows around a row that holds focus move instead of it, so focus and the
  caret are never lost.
- The sheet draws the handle's dots itself, in the text colour. It marks the
  dragged row and the drop line with the accent, as a selection.

```html
<ol data-reorder>
  <li data-reorder-item>
    <span class="reorder-handle" data-reorder-handle aria-hidden="true"></span>
    <label for="place-1">Position of Envelopes</label>
    <select class="select" id="place-1"><option>1</option></select>
  </li>
</ol>
```

A product that chooses help topics loads `help.css` after `parishkit.css`, and
`help.js` with `defer`, on every page with the Help control. How the panel
opens, closes, moves focus and is remembered is [UI-R-006](#help-topics);
markup is its whole interface, and links drawn later work with no call.

- `data-help-toggle` (the address of the page's topic) marks the one Help
  control; `data-help-open` marks any other link to a topic. The panel's
  `data-help-base` is the path every topic's address lies under. A topic's
  link to another topic opens it in the panel.
- The panel stands outside live regions and redrawn regions, as does the Help
  control. Its words are the product's, in `data-help-state` elements
  (`loading`, `failed`, `signed-out`); the script says them once, politely.
- A control counts as covered if any of it is under the panel, a heading if
  any of its words are, and `<main>` or a `role="region"` box only if all of
  it is. A label's click closes the panel only over a control all of which
  is under it, and, for a label that holds its control, only if all of the
  label is under it too: a wide one straddling the panel's edge is partly
  in view.
- Opened at a section, focus goes on from the panel's heading to the section's
  once the topic is there, if it is still on the panel's heading.
- Opened from a modal `<dialog>` (only that makes the page inert), the panel
  is moved into it; it comes home when the dialog closes.
- Escape goes first to a toggletip's note, then to any handler that prevents
  its default (a page's own Escape handler must, when it acts), a modal dialog
  or popover over the panel, and a search field it empties; then it closes the
  panel, before a dialog the panel is in.
- Focus given back to a control out of view brings it just into view
  ([UI-A-005](#accessibility)). Focus that returns with the window is the
  pointer's if the pointer put it there.

A topic's address is its full page, an absolute path with no query. That page
holds no panel, since the topic's ids would be doubled, and is `no-store` or
sends `Vary: X-ParishKit-Region`. The panel reads the address with a GET
carrying `X-ParishKit-Read: passive` ([UI-S-003](#security-relevant-ui)) and
`X-ParishKit-Region: help`, and the product answers, with
`Cache-Control: no-store` and no cookie (the family's check of an answer is
`answer_problems` in `tests/shared_ui/help_panel.py`):

- **200**, `text/html`, `X-ParishKit-Region: help`: the topic alone. It begins
  with its title (`<h3>`); every `id` is unique and begins with `help-`, not
  `help-panel`; links and images are absolute paths; no script, style, form,
  frame, live region or `data-help-*` attribute. The script parses it apart,
  takes out what it may not hold and moves its nodes in; it writes no markup.
- **401** with `{"error": "signed_out"}` (and any message beside it): the
  panel says the session ended.
- Anything else (a redirect, another status or type, no region header, no
  answer in 20 seconds): the panel says it could not be loaded. A read is
  repeated only when the person asks again.

The page's policy needs `connect-src 'self'`.

```html
<button class="btn btn-sm" type="button" data-help-toggle="/help/requests/"
  aria-expanded="false" aria-controls="help-panel">Help</button>
<a href="/help/requests/#help-requests-stages" data-help-open>Learn how</a>

<aside class="help-panel" id="help-panel" aria-labelledby="help-panel-heading"
  data-help-panel data-help-base="/help/" hidden>
  <div class="help-panel-top">
    <h2 id="help-panel-heading" tabindex="-1" data-help-heading>Help</h2>
    <button class="btn btn-icon" type="button" data-help-close
      aria-label="Close help"><svg class="icon" aria-hidden="true"><use
      href="icons.svg#i-close"/></svg></button>
  </div>
  <div class="help-panel-body" tabindex="0" role="group"
    aria-label="Help topic" data-help-body>
    <p class="help-panel-state" data-help-state="loading" hidden><span
      class="spinner" aria-hidden="true"></span>Loading this topic…</p>
    <p class="help-panel-state" data-help-state="failed" hidden>This topic
      could not be loaded. <a href="/help/" data-help-full target="_blank"
      rel="noopener">Open it in full page<span class="visually-hidden"> (new
      tab)</span></a></p>
    <p class="help-panel-state" data-help-state="signed-out" hidden>Your
      session ended. Sign in again in a new tab, then open Help again.</p>
    <div class="help-panel-topic" data-help-topic></div>
  </div>
  <div class="help-panel-foot"><a href="/help/">All help topics</a>
    <a href="/help/" data-help-full target="_blank" rel="noopener">Open in
      full page<span class="visually-hidden"> (new tab)</span></a></div>
</aside>
```

Two richer components are built for Sync first. They are family patterns,
and their rules apply to any product that needs one:

- **The collection table**: search, a Show filter, selection with an
  always-drawn bulk bar, row actions and a pager
  ([prototype](../sync/ui/prototypes/table.html)).
- **The entity picker**: a searchable multi-select that expands under its
  field, with removable chips, and with missing references kept and marked
  ([prototype](../sync/ui/prototypes/picker.html)).

### The shell

The family's sidebar shell
([UI-R-007](#pages-and-navigation)) is `shell.css` and `shell.js` in the
shared `parishkit.ui` app. A page loads `shell.css` after the family
layer and its light values (`parishkit.css`, then `fallback-light.css`;
see [Tokens](#tokens)) and before its product layer, and `shell.js` with
`defer`. Where the product's sheet imports `parishkit.css` (as Sync's
does), that sheet imports `parishkit.css`, `fallback-light.css` and then
`shell.css` itself, before its own rules, so the page links only the
product sheet and keeps the order; linking `shell.css` beside it would put
it before the imported family layer or after the product's own rules. It was built from Sync's shell and keeps its values
and behaviour, with a few fixes (a long name with no break wraps, the
current entry includes `aria-current="true"`, and the narrow query is
`(max-width: 59.99rem)`). Sync adopted it in step 2 of
[#2627](https://github.com/epiphany40223/parishkit/issues/2627), dropping
its own copy. In step 3 only Stewardship's new Admin base,
`admin-page.html`, adopted it, linking `shell.css` after the family layer
and its fallback and before Stewardship's sheets, which keep only
Stewardship's own parts. Its classic
base, `admin-base.html`, drew the same shell round every unconverted page
([#2662](https://github.com/epiphany40223/parishkit/issues/2662)) through
`classic-bridge.css`, until the last Admin page converted and both went
([#3076](https://github.com/epiphany40223/parishkit/issues/3076)).

**What it holds.** A 15rem sidebar with, in order: the brand (the parish
logo or initials, the parish name and the product beneath), the
navigation in groups with headings, an optional foot navigation (such as
Help), Appearance ([UI-V-001](#appearance)) with its reserved status line,
and the account with Sign out on its own row. The page column beside it
holds the page. A page with no one signed in has the bare shell, the page
column alone.

- The current entry is `aria-current="page"`. An entry whose sub-page is
  shown is `aria-current="true"` and looks current too; an unavailable
  entry stays grey even when current.
- An unavailable entry keeps its place, greyed and focusable, with its
  reason in view on a second line, which is also its description
  ([UI-R-013](#controls-and-saving)).
- A long name wraps in the sidebar, never scrolling sideways.

**A box round each menu group** (Administrator, 2026-12-15,
[#3263](https://github.com/epiphany40223/parishkit/issues/3263)). In a tall
menu the entries of one group ran into the next, so each group with a
heading stands in a box of its own, in `shell.css`, for every product.

- **The box** is `--surface` on the sidebar's `--surface-subtle`, as a card
  is, with a one-pixel `--border` edge and `--radius-lg` corners. It has
  8 px of padding above and below and 4 px at the sides, and 12 px between
  it and what comes before. It has no shadow, which is for floating layers.
- **The heading** is in the entries' own `--text`, at `--text-sm` and
  weight 650: smaller than the entries and bolder, never weaker than they
  are.
- **A group with no heading** (Home, or Sync's Dashboard) has no box, and
  neither has the foot navigation.
- **The box takes no width from its entries.** It reaches past them, into
  the sidebar's margin, so an entry is as wide as one outside a box and
  level with it, and a label that fits on one line keeps to it, also in a
  wide font beside a scroll bar.
- **It clips nothing**, so the focus ring of an entry at its edge is whole
  ([UI-A-005](#accessibility)), and in forced colours its edge still shows
  the group. A collapsed group is the same box round its heading alone.
- **Not chosen**, from the four drawn for the Administrator: dividers with
  indented entries (lighter, and what
  [#449](https://github.com/epiphany40223/parishkit/issues/449) had used in
  the old menu; he preferred the boxes); dividers alone (heading and entries
  share one edge); and a vertical guide line beside the entries (it reads as
  a file tree, makes a long entry wrap and does not part collapsed groups).
  A colour for each group was not drawn: colour already means status and the
  current page. #449 had turned boxes down as too heavy; this decision
  supersedes it.

**Below 60rem** a top bar replaces the sidebar. It holds the menu button
and the parish name, cut short with "…" when long, and the sidebar becomes
a drawer. The sheet and the script use the one query
`(max-width: 59.99rem)`, not range syntax, which iOS before 16.4 ignores.
The top bar stays at the top as the page scrolls, so the page keeps a
scroll padding a little taller than the bar: an in-page link's target, a
control reached by Tab and one a script scrolls into view stop below the
bar, never under it ([UI-A-005](#accessibility)). The bare shell, which
has no bar, keeps the padding too: it costs nothing there. A control
under 24 px that the page scrolls partly under the bar is obscured there,
and WCAG's Understanding of 2.5.8 exempts a target while content obscures
it after a user interaction (here, scrolling under the bar), so
Stewardship's axe checks ([UI-A-002](#accessibility)) leave every control
under 24 px across the bar's lower edge or the window's top out of the
target-size rule
([#2952](https://github.com/epiphany40223/parishkit/issues/2952)).

- The drawer opens below the top bar, over a scrim, so the menu button
  stays in view; focus moves to the drawer's first control.
- While it is open, everything behind it is `inert`, the skip link
  included, so Tab moves only through the menu button and the drawer, as
  in an open dialog ([UI-A-005](#accessibility)).
- The menu button, Escape or a press on the scrim closes it and puts focus
  back on the menu button. An Escape that a control in the drawer has
  already used (it closed a popup of its own and called `preventDefault`)
  leaves the drawer open; so does an Escape pressed while a modal dialog
  shows (such as one opened from the drawer), which closes only the
  dialog, wherever focus is. The Escape that does close the drawer is
  marked used (`preventDefault`), so it closes nothing else.
- Widening the window past 60rem closes it without moving focus.
- The closed drawer is out of view and out of the tab order. Under the
  reduced-motion preference it does not slide ([UI-A-007](#accessibility)).

At any width, a control that sits below its row's first line, as a review
card's decisions sit under its name and selection box, keeps a scroll
margin that covers that line. Reached by Tab or scrolled into view by a
script, it keeps the row's first line in view with it, below the top bar
where there is one, so the reader still sees which row it acts on
([UI-A-005](#accessibility)).

**Collapsible groups** ([UI-R-008](#pages-and-navigation)) are an opt-in
part of the shell: `nav-groups.css` and `nav-groups.js` in the same shared
app. They are files of their own, so a product links them only when it
opts in, and so a product that has not yet adopted the shell can opt in
too.

- **Markup.** The product marks its navigation
  `data-nav-collapse="<product>"` and each group with a heading
  `data-nav-group="<id>"`, an id unique in the navigation (a renamed id
  only forgets that group's remembered state). The group's first child is
  its heading and the next is its list. The script moves the heading's text into a
  `<button type="button" data-nav-group-toggle>` inside the heading, so the
  heading keeps its role, and the button carries `aria-expanded` and
  `aria-controls` (the list). Enter and Space toggle it, as any button.
  A group with no heading or id is left alone.
- **No script, or print.** The markup collapses nothing: without the
  script there is no button and every group is open. Printing shows every
  group open.
- **Storage.** Every group starts open. A collapsed group is remembered in
  `localStorage` under one key per product, `pk-nav-collapsed:<product>`,
  as a JSON object keyed by group id (`{"<id>": true}`); opening the group
  again removes its id, and the key goes when none is left. A value that is
  not such an object is ignored, an id that no group on the page has
  changes nothing, and a group with no entry is open. The value is
  rewritten only when the person next toggles a group, keeping other ids
  and dropping anything unusable. Without storage every group starts open
  and the buttons still work.
- **The current page.** The group holding the current entry
  (`aria-current` of `page` or `true`) is open when the page loads, even if
  it is remembered as collapsed; the stored value is not rewritten for it.
  The person may still collapse it.
- **Nothing moves** ([UI-R-011](#controls-and-saving)). The heading is a
  24 px row with or without the script ([UI-A-004](#accessibility)), and its
  text stays in place when the button is added. Collapsing a group moves
  nothing above it and leaves its button where it was; only what follows
  the group moves up. In a menu scrolled to its end, where the browser
  would pull the shorter menu back down, room is added below the menu so
  the button stays put, also when the shorter menu would fit the window.
  Opening a group works out the room again, so its button stays put too
  while another group is still collapsed; the room is never negative, and
  none is left once the menu is long enough without it, also after a
  resize.
- **Focus.** Collapsing the group that holds focus moves focus to its
  button, so focus never falls out of the menu or out of the open drawer.
  The drawer below 60rem behaves the same as the sidebar.
- **Motion.** Only the chevron turns, by a transition that the
  reduced-motion preference stops ([UI-A-007](#accessibility)); the list
  shows and hides at once.
- **Loading.** A page links `nav-groups.css` (or its product sheet imports
  it; its selectors name data attributes only, so its place among the
  sheets does not matter) and loads `nav-groups.js` without `defer`, right
  after the navigation. Remembered groups are then set once the menu is
  parsed and before the page below it is, so the menu does not jump after
  the page shows. It does not need `shell.js`.

**The skip link** is the family's `.pk-skip-link` (see
[Family components](#family-components)): the first Tab stop, shown only
while focused ([UI-A-005](#accessibility)), leading to the page's `main`.
`parishkit.css` draws it, so a page without the shell has the same one.
**Printing**
shows the page column alone, with no scrim even if the drawer was left
open.

**Markup is the script's whole interface**, through data attributes, so it
names no product's classes: `data-shell` marks the shell, whose direct
children are the top bar, the drawer and the page; `data-nav-toggle` marks
the menu button, whose `aria-controls` names the drawer; and
`data-skip-link` marks the skip link, which stands before the shell. The
script sets `data-nav-open` on the shell while the drawer is open. Two class
names differ from Sync's old ones (`.brand`, `.skip-link`), because
Stewardship's classic stylesheet (`ui-v1.css`) styled those while classic
pages stood in the shell (#2662 to #3076): the brand link is
`.sidebar-brand` and the skip link `.pk-skip-link`.

```html
<a class="pk-skip-link" data-skip-link href="#main">Skip to content</a>
<div class="shell" data-shell>
  <header class="topbar">
    <button class="btn btn-icon" type="button" data-nav-toggle
      aria-expanded="false" aria-controls="sidebar"><svg class="icon icon-lg"
      aria-hidden="true"><use href="icons.svg#i-menu"/></svg><span
      class="visually-hidden">Menu</span></button>
    <span class="brand-name">St. Example</span>
  </header>
  <aside class="sidebar" id="sidebar">
    <a class="sidebar-brand" href="/"><span class="brand-mark"
      aria-hidden="true">S</span><span><span class="brand-name">St.
      Example</span><span class="brand-product">ParishKit Sync</span></span></a>
    <nav class="nav" aria-label="Main">…</nav>
    <form class="appearance">…</form>
    <div class="account">…</div>
  </aside>
  <main class="main" id="main" tabindex="-1"><div class="page">…</div></main>
</div>
```

## Not carried over

The Administrator kept only the rules above for now (2026-11-29). The other
general rules in the
[Stewardship conventions](../stewardship/ui-conventions/spec.md#convention-index)
stay with Stewardship, on its converted pages too
([Stewardship's own rules](../stewardship/ui/spec.md#stewardships-own-rules)).
Each one is added here, reworded and given an ID, when a product first needs
it, or replaced by a new design decision. That covers organization names,
number formatting, translation-ready strings, disclosures, binary-choice
links, Basic and Advanced modes, choices that fill a form, unavailable menu
pages, access-refused pages, capitalization, overview pages, stat tiles,
schedules and schedule previews, column and row order, Family and Member
names, "no longer in ParishSoft" badges, names of people who acted,
downloads, charts and the site footer.

Decided for when they are added:

- **Downloads** offer the formats each page's readers need, at least CSV,
  rather than CSV, XLSX and PDF everywhere.
- **Clear filters** keeps its behaviour, resetting to the defaults and
  being unavailable while every filter is at its default, without
  Stewardship's three-step placement script.

Dropped as general rules: the Review dialog (see
[UI-R-016](#controls-and-saving)) and the ban on technical-details panes
(see [UI-R-005](#pages-and-navigation)).

## Security-relevant UI

- **UI-S-001 Strict CSP.** Pages carry no inline script, inline style,
  `style` attribute or event-handler attribute, and the portal sends a
  Content-Security-Policy with no `'unsafe-inline'` or `'unsafe-eval'`.
  Script and style load only from the product's own static files; values
  a script must size (such as a progress bar) are set from data
  attributes by the script.
- **UI-S-002 No third-party script.** Pages load no script, font or style
  from another site, and the products use no front-end build step.
- **UI-S-003 Passive reads never renew a session.** A background read
  (polling a self-updating region) is a GET or HEAD carrying
  `X-ParishKit-Read: passive`; the server answers it without renewing the
  session. A POST is never passive. When a session has ended, the server
  answers a passive read with HTTP 401 and `{"error": "signed_out"}`,
  never a redirect, and the page stops reading and says so in place
  without losing unsaved edits. The header is defined by each product's
  core (Sync:
  [#2212](https://github.com/epiphany40223/parishkit/issues/2212)).
- **UI-S-004 Secrets are never shown back.** A stored secret is shown as a
  fact (when it was set, by whom, a short fingerprint), never as its value,
  unless a product spec allows a deliberate, audited reveal.

## Changing this spec

- **Approval.** A rule is added, changed or retired only with the
  Administrator's approval, recorded on the rule with its date and issue.
- **Tests move with rules.** A changed rule updates the tests that enforce
  it in the same pull request. A test that enforces a rule cites the rule
  ID in its docstring.
- **Product exceptions.** A product that departs from a rule records the
  exception in its own UI spec, with the reason, the decision, and a link
  to the rule here. This spec does not list them.
- **New general rules go here,** never in a product or feature spec.
