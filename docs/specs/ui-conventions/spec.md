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
    [Stewardship UX conventions](../stewardship/ui-conventions/spec.md)
    until it is converted, except the Admin shell around it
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
  - Longer explanation sits one click away: in a closed "About this page"
    panel, or in help topics ([UI-R-006](#help-topics)), as the product's
    UI spec says. A product may need neither. Changed 2026-12-03
    ([#2599](https://github.com/epiphany40223/parishkit/issues/2599)): the
    panel was the only form.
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

### Help topics

UI-R-006 binds only a product whose UI spec chooses help topics; it asks
nothing of any other. Added 2026-12-03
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
- Escape, Close or the Help control closes it and returns focus to the
  control that opened it.
  - Closing a panel that was reopened from its remembered state (below),
    which no control opened, moves focus to the page's Help control.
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
  - Rejected: the panel moves aside or narrows until the control shows,
    because the help being read would reflow or jump.
  - Rejected: the page always keeps a column free for the panel, because
    every page would lose that width, open or not.
  - A panel closed this way keeps its remembered state below; only an
    explicit close (Escape, Close or the Help control) clears it.
- Whether the panel is open, and at which topic, is remembered per
  browser, so the steps stay in view through a task that spans pages. With
  nothing stored, or with storage missing or refused, the panel is closed.
  A panel reopened from that memory as a page loads takes no focus.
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

### Buttons and status

- **UI-R-020 Button emphasis.** A group of controls has at most one primary
  button. A destructive action uses the danger style. A control that shows a
  selected state (a segmented choice, a tab) is not a button.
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
  - A destructive action asks first in a native `<dialog>` that names what
    will happen, never with `window.confirm()`.
  - Actions a person's role can never use are hidden. Actions unavailable
    for now follow [UI-R-013](#controls-and-saving).

### Wizards

- **UI-R-040 Wizards.**
  - **Place:** a step bar and the step's heading say where the person is,
    which steps are done and what comes next. A step that cannot open yet
    is unavailable, with its reason.
  - **Buttons:** one primary button per step, at the right, with Back at
    the left. Changed 2026-11-29: Stewardship centres the primary action.
  - **Primary label:** it reads "Continue to …" while the step is
    unchanged, and "Save and continue" once it has changes.
  - **Back:** it never saves. With unsaved changes, it asks before
    discarding them.
  - **Progress:** step completion is stored, so leaving and returning
    resumes. Leaving the wizard is an explicit action.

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
| Lines | `--border`, `--border-control` | Dividers; borders of inputs and secondary buttons (3:1) |
| Text | `--text`, `--text-muted`, `--text-subtle` | Body; secondary text and help; placeholders and unavailable labels |
| Status | `--success`, `--warning`, `--danger`, each with `-soft` and `-border`; `--danger-hover`, `--danger-on` | Status words, icons, notices and badges; destructive buttons. Information uses the product accent (see [the contract](#the-product-layer-contract)) |
| Type | `--font`, `--font-mono`, `--text-xs` … `--text-2xl` | The device's interface font; a fixed seven-step size scale |
| Space | `--s1` … `--s12` | A 4 px grid |
| Shape | `--radius-sm`, `--radius`, `--radius-lg`, `--shadow-pop`, `--scrim` | Corners of small parts, controls, panels; the one shadow, for floating layers, and the scrim that dims the page behind a dialog or drawer |
| Size | `--control-h`, `--control-h-sm`, `--content-max` | Control heights; the widest a content column grows |
| Motion | `--ease` | The one easing curve for state changes |

- Every colour token has a light and a dark value, declared once with
  `light-dark()`, so the schemes cannot drift. A product may also load the
  family's `fallback-light.css`, after `parishkit.css`: it gives browsers
  without `light-dark()` the family tokens' light values, whatever their
  scheme, and a test keeps them equal to `parishkit.css`. A product that
  loads it must supply light values the same way, in its own layer and with
  a test, for each of its own `light-dark()` values (its accent set, `--focus`
  and `--selection` included); without them the focus ring vanishes there
  ([UI-A-005](#accessibility)).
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
  - Admin pages keep the family's standard size.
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
  schemes.
- **Its name and mark**, and how a customer's own logo is shown.
- **Its shell and layout:** navigation, page frame, and where global
  controls such as the appearance switch sit.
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
| Buttons | `.btn`, `-primary`, `-danger`, `-quiet`, `-sm`, `-icon` | Default, hover, focus, unavailable with a reason ([UI-R-013](#controls-and-saving)), working (`aria-busy`, spinner and words, keeps its look) |
| Fields | `.field`, `.label`, `.help`, `.field-error`, `.input`, `.select`, `.textarea`, `.check`, `.search` | A visible label, at most one help line, a reserved error line ([UI-R-015](#controls-and-saving)), unavailable with a reason, read-only |
| Segmented choice | `.segmented` | Native radios; one selected; for two to four short options |
| Tabs | `.tabs` | ARIA tabs with arrow keys, for panels of one form or one view; the current tab in the URL; an unavailable tab greyed out, with its reason |
| Section navigation | `.tabs` on a `<nav>` | Links styled as tabs, for sections that each have their own address (and, where they edit, their own Save); the `<nav>` named for what it navigates (for example aria-label "Settings sections"); the current one marked `aria-current="page"`; one line that scrolls sideways on a narrow screen, keeping the current link in view |
| Notices | `.notice-info`, `-success`, `-warning`, `-danger` | An icon, a title, a body and at most one action; a full border; the action wraps below the text on narrow screens; at 320 px the icon stays beside its text (approved 2026-12-03, [#2420](https://github.com/epiphany40223/parishkit/issues/2420); ships as its own change to the family stylesheet, tested on Sync's pages too) |
| Badges | `.badge-*` | A status word with an icon ([UI-R-022](#buttons-and-status)) |
| Panels and facts | `.panel`, `.facts` | A header, a body and an optional footer; facts as a definition list |
| Tables | `.table-wrap`, `.table`, `.sort`, `.table-footer` | Sortable headings with `aria-sort`, a pager, and the empty, filtered-empty and loading states ([UI-R-030](#tables) to [UI-R-032](#tables)) |
| Dialogs | `.dialog` | A native `<dialog>`, titled with a question; stays open while its request is out, with its own reserved status line for a refusal; focus returns to the opener |
| Status line | `.status-line` | Reserved space under a control for its result or reason ([UI-R-010](#controls-and-saving)) |
| Working | `.spinner`, `.skeleton`, `.progress` | One spinner with words; still skeleton rows; a progress bar whose value is set by script, never by a `style` attribute |
| Error summary | `.error-summary` | Focused when shown; links each error to its field |
| JavaScript panel | `.js-required`, `.no-js-panel` | [UI-R-001](#pages-and-navigation) |
| Toggletip | `.tip-line`, `.tip-toggle`, `.tip-note` | Optional `toggletip.css` and `toggletip.js`; see below and [UI-R-005](#pages-and-navigation) |
| Help panel | `.help-panel`, `-top`, `-body`, `-state`, `-topic`, `-foot` | Optional `help.css` and `help.js`; see below and [UI-R-006](#help-topics) |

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
  neither closes it, nor does a press on the note.
- Its button, Escape, a press outside, or focus moving on (Tab past it)
  closes it; so does its button or note leaving view. Escape returns focus to
  the button and closes nothing else. A press outside, or focus moving on,
  leaves focus where it went.
- What the note's link opens (a help panel) and later gives focus back, gives
  it to the note's button, `[data-tip-toggle][aria-controls="<note id>"]`:
  focus moving into the panel closed the note, so its link is hidden.
- Pending: a press on the note keeping it open, and focus moving on closing
  it, depart from Stewardship's rule (a click or tap on the bubble closes it,
  and focus moving on does not:
  [Page help](../stewardship/ui-conventions/spec.md#page-help),
  [#1289](https://github.com/epiphany40223/parishkit/issues/1289)). The
  Administrator has not decided this yet
  ([#2610](https://github.com/epiphany40223/parishkit/issues/2610)).
  Stewardship keeps its own toggletip and rule until then.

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
  it is.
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
- Pending: two points are as UI-R-006 says today, and the Administrator has
  not decided whether to change them
  ([#2616](https://github.com/epiphany40223/parishkit/issues/2616)). Escape in
  a page field also gives focus to the opener (proposed: only focus that was
  in the panel goes back). A control wholly under the panel that the pointer
  gave focus, by its label, leaves the panel open (proposed: it closes).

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
