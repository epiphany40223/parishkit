# ParishKit Sync — UI

Sync's own UI: its accent, what its shell holds, its pages and components,
and the places it departs from the general rules
([#2436](https://github.com/epiphany40223/parishkit/issues/2436)).
Overview: [Sync spec](../spec.md). Pages: [core](../core/spec.md#pages).
Generated configuration UI: [modules](../modules/spec.md#generated-ui).

General UI rules, the family visual foundation and the product layer
contract are in the
[ParishKit UI conventions](../../ui-conventions/spec.md), which govern
Sync and win over this spec on general rules. This spec cites them by ID
(such as [UI-R-010](../../ui-conventions/spec.md#controls-and-saving)) and
never restates them; a departure is recorded under
[exceptions](#exceptions).

The static prototypes under [prototypes/](prototypes/) are part of this
spec. They show every component in every state with synthetic data, and
their `static/` files are the assets the portal adopts
([#2212](https://github.com/epiphany40223/parishkit/issues/2212),
[#2216](https://github.com/epiphany40223/parishkit/issues/2216)). To view
them, serve the folder (for example
`python -m http.server -d docs/specs/sync/ui/prototypes`) and open
`index.html`, because the icon sprite does not load from `file://`
addresses.

## Users and main job

- **The regular operator** is the main user: parish office staff who open
  Sync weekly or more often to change module configuration. They are at
  ease with computers but are not developers.
- **The parish IT administrator** installs Sync, runs first-run setup,
  sets up credentials and handles failures that need the host.
- **Editing configuration is the main job**, ahead of watching status.
  Pages put the edit within one click and show what is broken first.

Both are administrators on the allowlist
([sign-in](../core/spec.md#sign-in)). Help is written for the regular
operator, as
[UI-R-005](../../ui-conventions/spec.md#pages-and-navigation) requires;
text only IT needs stays on the setup, credentials and settings pages.
This replaces the earlier "mid-level IT admin" audience for everyday pages
(Administrator decision, 2026-11-29). Pages name a ParishSoft Family's or
Member's number as [UI-R-050](../../ui-conventions/spec.md#wording)
requires.

## Sync's layer

[`sync.css`](../../../../src/parishkit/sync/core/static/sync/sync.css)
imports the family layer
[`parishkit.css`](../../../../src/parishkit/ui/static/parishkit/parishkit.css)
and adds only what the
[product layer contract](../../ui-conventions/spec.md#the-product-layer-contract)
allows; the [prototypes](prototypes/index.html) keep the approved reference
copies. The portal ships its own layer from its static assets
([#2212](https://github.com/epiphany40223/parishkit/issues/2212)) and the
family layer from the
[shared app](../../ui-conventions/spec.md#visual-foundation-the-family-layer),
which its `sync.css` imports. Right after it, `sync.css` imports the
family's `fallback-light.css` and gives its own `light-dark()` values their
light values, as the [Tokens](../../ui-conventions/spec.md#tokens) rule
asks, so Sync keeps its colours and focus ring in browsers without
`light-dark()`
([#2691](https://github.com/epiphany40223/parishkit/issues/2691)).
Stewardship, the Family portal (yearly,
phones, no JavaScript) included, will use the same family layer with
[#2420](https://github.com/epiphany40223/parishkit/issues/2420), and its
Admin pages the same sidebar shell
([UI-R-007](../../ui-conventions/spec.md#pages-and-navigation)).

Sync follows the ParishKit browser floor,
[UI-B-001](../../ui-conventions/spec.md#supported-browsers); its
`light-dark()` colours have that rule's fallback, as above.

- **Accent: blue.** The values are in `sync.css`. The
  [accent proof](prototypes/proto-accent-demo.html) shows the family layer
  unchanged under a second, illustrative accent, with both passing AA in
  light and dark. That second hue is not a Stewardship decision.
- **Shell.** Sync's pages stand in the family's sidebar shell
  ([the shell](../../ui-conventions/spec.md#the-shell),
  [UI-R-007](../../ui-conventions/spec.md#pages-and-navigation)), which
  `sync.css` imports after the family layer and which holds its layout,
  its drawer below 60rem and the skip link. Sync's sidebar holds, in
  order:
  - the parish logo and name, with "ParishKit Sync" beneath (until a
    parish name is stored, with
    [#2437](https://github.com/epiphany40223/parishkit/issues/2437), the
    mark and "ParishKit Sync" alone);
  - navigation grouped as Dashboard, Modules, Activity (Runs, Logs, Audit)
    and Administration (Credentials, Settings, About); Modules, Activity
    and Administration collapse from their headings and are remembered per
    browser ([UI-R-008](../../ui-conventions/spec.md#pages-and-navigation);
    product key `sync`, group ids `modules`, `activity` and
    `administration`);
  - the appearance switch;
  - the signed-in account with Sign out.

  While an update or a repair runs, every page shows a status notice
  ([UI-R-022](../../ui-conventions/spec.md#buttons-and-status)), "Sync is
  being updated or repaired", with the reason that either gave, and controls
  that change data are unavailable with that reason
  ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)). The words
  are the same for both; the reason says which it is.

  While a master key has no recorded escrow
  ([credentials](../credential-store/spec.md#master-key)), every signed-in
  page except setup shows a warning notice above its content, which
  cannot be dismissed.
  - For each such key it shows the file path on the host, the key ID, the
    fingerprint and the host command that prints the key, never the key.
  - One tickbox, "I saved this key in our password manager" ("these keys"
    for several), makes "Confirm key saved" available
    ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)).
  - Confirming records escrow for exactly the keys shown, in place. The
    notice gives way to a short "Confirmed" notice that takes focus, and
    its region keeps its height until the next page load, so nothing below
    moves ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).
  - A key added or replaced after the page loaded makes the confirmation
    out of date
    ([UI-R-004](../../ui-conventions/spec.md#pages-and-navigation)):
    nothing is recorded, and the notice shows the keys as they are now.
  - Confirming is a change, so it waits while an update installs.

  Below 60rem the sidebar is the shared shell's drawer, behind a menu
  button in a top bar that shows the parish name
  ([the shell](../../ui-conventions/spec.md#the-shell)).
- **Navigation states:**
  - The current page is `aria-current`.
  - A module with open problems shows an icon and a count in the colour of
    its worst problem (see [exceptions](#exceptions)).
  - An unavailable item stays focusable, greyed, with its reason on a
    second line
    ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)).
- **Appearance** follows the family rules
  ([UI-V-001 to UI-V-003](../../ui-conventions/spec.md#appearance)). Sync
  puts the switch at the foot of the sidebar: a three-way radio group with
  icons and accessible names. The core stores a per-administrator
  `appearance` value of `device`, `light` or `dark`
  ([#2212](https://github.com/epiphany40223/parishkit/issues/2212)). Its
  save endpoint answers a stored choice with 204 and never with a
  redirect, so a save after the session ended reports that it was not
  saved.

### Parish logo

The parish's uploaded logo
([#2437](https://github.com/epiphany40223/parishkit/issues/2437)) appears
in the sidebar and on sign-in. It is never cropped or stretched.

| Place | Height | Width | Fit |
|---|---|---|---|
| Sidebar | 36 px, as the initials fallback, so the name never moves | 36 to 72 px (square to 2:1) | Scaled to fit inside; a portrait logo centred in a square |
| Sign-in | 64 px | 64 to 192 px (square to 3:1) | The same |

- **Wider logos.** A logo wider than the box allows is scaled down; a 4:1
  wordmark becomes hard to read
  ([shell states](prototypes/shell.html#states-h)), so the upload guidance asks
  for square up to 2:1.
- **Upload guidance.** SVG, or a PNG with transparency at least 128 px
  tall.
- **Dark scheme.** The logo gets a soft light backing, because most logos
  are dark ink on a transparent background. The padding is the same in both
  schemes, so nothing moves.
- **No logo.** The parish's initials in an accent square.
- **Narrow top bar.** It shows the parish name only.

## The in-place helper

Sync's `sync.js` implements
[UI-R-010](../../ui-conventions/spec.md#controls-and-saving),
[UI-R-012](../../ui-conventions/spec.md#controls-and-saving) and
[UI-S-003](../../ui-conventions/spec.md#security-relevant-ui) with one small
helper, built with the core
([#2212](https://github.com/epiphany40223/parishkit/issues/2212)). It has
no dependencies and no build step
([UI-S-002](../../ui-conventions/spec.md#security-relevant-ui)).

- **Regions.** A region is an element with a stable `id` that the server
  can render on its own.
  - A form or button marked `data-inplace` sends its request with `fetch`.
  - The server answers with the HTML of the region named by
    `data-inplace-region`, and the helper swaps that region's content.
  - Focus returns to the acting control, found by its `id`, and its status
    line is filled.
  - A page whose script owns focus after its requests (`data-focus-owned`,
    the module pages) gets no focus moves from the helper: the form's
    `parishkit:ended` event names where focus would go (an error summary,
    the answer's `data-inplace-focus`, the acting control), and the
    page's one focus owner decides. A control without an `id` (a row's
    links) has a stable `data-focus-key` to be found by after a redraw.
- **Saving.** A saving request is never repeated, and is cancelled only
  when the page comes back from the back/forward cache (below). After
  five seconds its status line reads "Still saving…".
- **Back from the back/forward cache.** A request still out when the
  page comes back from the browser's back/forward cache is never answered
  there: it ends as unanswered, its control available again, and its own
  status line says it didn't finish and to check the page and try again.
  No line is added and nothing moves; focus moves only by the focus rule
  (below), back to the control the request's hold took it from. Its
  request is aborted (a change not yet sent never goes; one that went may
  still have been done, hence "check the page"), and nothing of it that
  arrives later (an answer, a token refresh it waited on) sends, says or
  ends anything.
- **Back to a page that is loaded anew shows what is saved**
  ([UI-R-027](../../ui-conventions/spec.md#controls-and-saving),
  [#4510](https://github.com/epiphany40223/parishkit/issues/4510)). So does
  Reload. Every form of Sync's that posts says `autocomplete="off"`, with no
  exception: module pages and records, a table's ticks and dialogs, the On/Off
  switch, Settings, credentials and the setup wizard. What was typed and not
  saved is gone, as "Discard changes" says; the question on leaving is what
  protects it. Otherwise a tick could come back on another row, an older choice
  could stand ready to replace a newer one, which the check for an out-of-date
  page can't see, and a switch could show Off for a module that is on.
  - In a tab that the browser restores, nothing is put back either. The page
    itself may be an old one there; the check for an out-of-date page is what
    protects a newer save. Firefox then asks a text of several lines and a
    drop-down list themselves, so each says `autocomplete="off"` too, and a
    tickbox only through its form, so a table's "select every" belongs to the
    form of its actions, though it is never sent.
  - A field drawn before its form, such as a picker's, has the mark itself.
  - **The safety net:** each time a page shows, whether kept or loaded anew,
    what depends on its fields is brought in line with them: Save and its
    reason, the fields of the chosen type, a table's count and actions, and in
    the setup wizard the button's words, the provider's fields and the master
    key's tickbox. A browser may still fill a field in, after the page's
    scripts ran and without an event.
- **Modal dialogs.** One question answers whether a modal dialog is open:
  the page itself (`dialog:modal`), so a dialog any script opened is
  seen. While a dialog's request is out, its Cancel (`data-dialog-close`)
  is unavailable with the request's working words on the dialog's line
  ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)), Escape
  does nothing, and a dialog a browser closes anyway opens again, so the
  outcome lands where the person sees it. Every close puts the dialog's
  forms back as the server sent them and clears its outcomes; focus goes
  back to the control that opened it, found by its stable key (so one
  drawn again while the dialog was open still gets it), by the focus
  rule (below).
- **Focus taken away.** One rule, in sync.js (`returnFocus`), gives back
  focus that Sync's own code took: a hold that made the focused control
  inert, or a modal dialog. Page scripts use it and never give focus back
  themselves from a dialog's `close` or a lost request.
  - What was taken is recorded as it is taken (the control the hold made
    inert; what had focus just before the dialog opened), never inferred
    later.
  - Focus goes back only while it is still adrift: on nothing, on
    something that can't hold it (inert, hidden, gone), or where the
    browser itself put it back when the dialog closed. Focus on any other
    live element was put there by someone (the person, a page script's
    error summary, an answer's focus target) and stays; after a hold,
    any move of focus since (a press, focus arriving anywhere) means the
    same.
  - It goes back only to the control recorded, by its stable key, and
    only if that control can take focus then; otherwise focus is left
    alone, with no fallback.
  - It applies when a dialog closes (only its focus step is conditional)
    and when a request is lost to the back/forward cache, then to every
    hold out, whichever page script made it (a dialog's, a Settings
    section's, the Logs viewer's).
- **Acting controls.** A page script can submit a form for a control that
  acts for it without being its submitter (a button outside the form,
  such as a collection table's Turn on). That control is busy while the
  request is out, exactly as a submitter is (its busy reason, `aria-busy`
  and the spinner;
  [UI-R-023](../../ui-conventions/spec.md#buttons-and-status)), and an
  unavailable one sends nothing.
- **Status lines.** A status line shows the last outcome said on it,
  then the highest reason its controls are unavailable for
  ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)), drawn by
  the helper alone from both whenever either changes.
  - A control's next step (its own request working, its prerequisite
    changing, an update starting or ending, the reload lock) replaces the
    outcome; a module page's wait for another change comes and goes
    around it, so the outcome is still there when the change ends.
  - An outcome is news, which a polite live region announces; a reason is
    a description, read when its control is reached and never announced
    ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)). Every
    line has one shape, two parts, both in its markup from the start (or
    made so by the helper, for a line it makes): the outcome part is the
    live region, and the reason part, not live, holds the reason's words.
    The line itself is not live, and its icon or spinner stands before
    both. A request's working words are its news, said as its outcome.
    The helper never draws a line without its two parts: it says so on
    the console, and the browser tests fail on it. A line's reserved
    height holds both parts filled, so a part that fills or empties moves
    nothing, the line included (a line in a header has a set width too).
  - A control is described by exactly the words that say why it is
    unavailable now: its line's outcome part while the line shows a
    request's working words, its reason part while it shows another
    reason's, and nothing at all while the control is available (or
    quiet) or the part is empty. The helper keeps `aria-describedby` so,
    on every control however it came onto the page; a page's own
    descriptions (a field's help) stay beside it, and a field's help
    line is named whole, as its words are the field's either way. Tests
    read a description as the words its ids give, not the ids.
  - A line whose reason a page script says itself (`data-reason-owner`,
    such as a collection table's bar) shows only what that script says,
    as its reason; its controls' reasons still make them unavailable.
  - A line may have a hint: what it says about its controls as they are
    now (Settings' "Saving signs every administrator out, you
    included."), shown only while it has neither an outcome nor a
    reason's words. A hint is no outcome: setting it never replaces one,
    so a request that didn't finish while the page was away keeps saying
    so, and it never makes the line longer than its outcome. A field's
    help line declares its hint in the page (`data-hint`, the Logs page's
    From), the field's reason replacing it while the field is unavailable.
  - A control whose reason another control says (the wizard's ways off a
    step while its primary says "Saving…") is quiet: unavailable with no
    words and no line of its own.
  - Two controls side by side that wait for the same thing say it once in
    view. One names the other's line (`data-reason-also`, Preview that of
    Save): while that shows the very words of its own reason, its own line
    stays empty and keeps its room, and it is described by the other's. With
    different reasons each line has its own.
  - A control may declare its line (`data-reason-line`). A page that
    declares its lines (`data-lines-declared`, the module pages) never
    gets a line made up for a control that has none: the helper says so on
    the console, and the browser tests fail on it, so no line can appear
    and stay behind
    ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)). Other
    pages keep a line made after the control.
  - Page scripts say outcomes through the helper, never by writing a
    line's text, and make a control unavailable only through its reasons,
    never by setting `aria-disabled` themselves. An outcome on a line an
    answer just put on the page is announced a moment later through a
    visually hidden polite region; the words appear on the line at once.
    A test holds every script but the helper to this: a line is an
    element with the `status-line` class or `role="status"` in a Sync
    template, a line's part, or one a control names (`data-reason-line`,
    `data-inplace-status`, or an `aria-describedby` id ending in
    `-reason`); no script may write text, an outcome or a class into one
    (found by its id, by the helper's line lookups, or held in a variable
    named like a line or set from one), set or remove `aria-disabled`, or
    touch `data-shown-reason`, which the helper derives. No script is
    excepted. The browser tests also watch what pages do: every page they
    open runs a trip-wire first that wraps the DOM's writers, so a write a
    script other than the helper makes to a line, or to `aria-disabled`,
    fails the test however the script reached the element. Another test
    reads every template so that no control's reasons can be drawn in a
    live region, and the helper says on the console, failing the browser
    tests, if it would draw them there.
- **Self-updating regions.** A region marked `data-poll` re-reads itself,
  with no Refresh button; see
  [self-updating regions](#self-updating-regions).
- **Ended session.** A read answered with HTTP 401 and
  `{"error": "signed_out"}` stops every poll on the page.
  - The page shows the warning "Your session ended. Sign in again to
    continue." and "This page stopped updating at …".
  - Its link reads "Sign in again (opens a new tab)".
  - The warning joins the end of the page content and stays pinned to the
    bottom of the window, so nothing above it moves and it stays in view.
  - Unsaved edits stay; a Save attempted meanwhile says it was not saved
    and stays available.
  - A Save in an open dialog says so on the dialog's own status line, with
    the same sign-in link there: everything behind a modal dialog is out
    of reach. The dialog stays open with the person's choices.
  - **A page goes on only for the account it was made for.** Once a request
    is answered for that account's session again, the warning goes and the
    page reads and saves as before. An answer made for another account is
    neither drawn nor acted on, whatever was asked: a save, a filter, a
    pager, newer log records, an export's check, the page's own re-check.
    - The page ends, and its warning reads "You are signed in differently
      now. Reload this page.", with a "Reload this page" link. The words
      fit another person, and the same one whose account was made anew or
      who signed in after the site's key changed.
    - An old such answer, which comes after the page's own account answered
      a later request, ends nothing. It counts as no answer.
    - The control that asked says the same on its line, and a save says
      that it was not saved. Edits stay on the page.
    - Sign out works all the same and signs out whoever is signed in. It is
      the only action that does: everything else, the Appearance switch
      too, belongs to an account.
  - **Whose answer it is** is known from an opaque mark of the account. Each
    page carries its own (`data-account`), and every view's answer to the
    helper the one it was made for (`X-ParishKit-Account`). The mark is
    keyed with the site's secret, so it cannot be guessed and does not say
    who the person is. One function sends every request of Sync's scripts
    and compares the marks before it hands the answer on.
    - Every POST it sends carries the page's mark too, and the server
      refuses one from another account's page before it does anything. The
      CSRF token alone would not do. The browser can still hold the old one
      after another sign-in: the answer to Firefox's request for the page's
      icon, a 404 page, sets its cookie again. Ordinary forms carry no mark;
      they are a separate issue
      ([#4517](https://github.com/epiphany40223/parishkit/issues/4517)).
    - A successful answer, or a region's content, without a mark counts as
      no answer. A refusal made before the server knows who asks (an ended
      session, a stale token, a proxy's error) has none, and only its
      words are shown.
    - A page without a mark (signed out, or the setup wizard) compares
      nothing. Nor does a page left open over the update that brought the
      marks: it runs the script it was loaded with, and behaves as before
      until it is reloaded.
  - Passive reads never extend the session; its lifetimes are assumed of
    the core (see [Back-end behaviour](#back-end-behaviour-the-designs-assume)).
  - [Prototype](prototypes/states.html#session-h).
- **CSRF.** Every write carries the form's CSRF token.

### Self-updating regions

A region whose content changes on its own carries `data-poll` and a stable
`id` ([UI-R-012](../../ui-conventions/spec.md#controls-and-saving),
[#2460](https://github.com/epiphany40223/parishkit/issues/2460)). The helper
reads it again with a passive GET
([UI-S-003](../../ui-conventions/spec.md#security-relevant-ui)) and draws the
answer if it differs from what the region shows.

**What a page provides:**

- `data-poll` holds the address to read, or is empty for the page's own
  address. A view the person chose (a filter, a page) is in that address,
  so a read, like a reload, shows the same view.
- The server answers as it does an action: the region's HTML, with the
  region's `id` echoed. The GET has no side effects: it comes again and
  again, and nobody asked for it.
- `data-poll-status` names a status line outside the region, with its place
  reserved, where failed reads and a waiting answer are said. Regions may
  share one. The helper checks for it as a region's polling starts, and
  reports a missing one on the console. Each page that polls has a browser
  test that opens it with its regions, which that report fails.
- **One page of rows at most**, 100, in a region. Each read compares all of
  it, and each change draws all of it again. A long list stays out of a
  region that changes every 2 s.
- **Nothing that differs in every answer**, or each read is a change, which
  is drawn and never slows down: an elapsed time, "in 5 minutes", a random
  `id`. The server sends the moment itself, and the browser counts.
- **Controls sit in a region of their own**, which changes only when they
  do, apart from what changes every 2 s. Focus is given back at each
  redraw, and a screen reader may then read the control out again. So a
  live run has one region for its links and buttons and another for its
  figures and progress. What changes only as a job starts or ends, such as
  the [jobs table](#runs), can hold its buttons itself.
- **An action's outcome goes on a status line.** The region is read again
  right after the action, and words drawn in it would go.
- **A key** (an `id` or a `data-focus-key`) on each `<details>`, each box
  that scrolls and each control that can have focus. Only by its key is it
  found again in an answer: another row may have taken its place.
- **`data-poll-focus`**, where a control can go by itself, such as Cancel run
  as its run ends or a link whose row changed: the `id` of what then takes
  the focus, such as the region's heading (`tabindex="-1"`). Otherwise the
  region would show what is old for as long as the focus is on that control.
  A field being typed in still holds the answer back.
- A box that scrolls is inside the region, not the region itself.
- A region inside another `data-poll` region does not read itself: the
  outer region's reads draw it.
- **`data-poll-parts`**, on a live region: each of its children has an `id`,
  and only those that changed are drawn again. Otherwise one change would
  have a screen reader say all of them again.
- **`data-poll-moves`**, on a region that may move what is below it as it is
  drawn. Regions don't do that (UI-R-011). The one exception is the
  [Dashboard's alerts](#dashboard).
- A page script hears `parishkit:drawn` on the region after each answer
  drawn.
- **Text that only grows**, such as a log's tail, is no region: a page
  script adds to it. `ParishKitSync.passive` reads for the script as the
  regions' polls do: when, the states and the events below are the same, and
  another account's answer is never given to it. The script says what to
  read, afresh before each read, and uses the answer. It starts each read
  after the last thing it used, so a dropped read loses nothing and repeats
  nothing. It can say that news may come at any moment: its reads are then
  at most 10 s apart, unless they fail. After the session has ended its
  line says "Updates have stopped."

**When it reads:**

- 2 s after a change, then 1.5 times longer after each read that changed
  nothing, up to 10 s, and every 30 s after 10 of those in a row.
- A failed read (an error, an answer without the region or that cannot be
  drawn, no answer in 20 s) makes the next wait 1.5 times longer, up to
  30 s. The third in a row says "Couldn't check for updates — retrying." on
  the region's line, until a read succeeds, the session ends or the region
  goes. Later failures do not replace other words said there since. So an
  update's restart needs no rule of its own: the reads fail, slow down, and
  recover.
- When Sync answers that the region's target was deleted (404,
  `{"error": "not_found"}`), the line says "This no longer exists; someone
  may have deleted it." What the region shows stays, and it reads no more,
  but for once after each event below that starts every region's reads.

**States.** Each region has one poll, which is in one state at a time:

| State | It has | It leaves when |
|---|---|---|
| Stopped | Nothing | Reading is allowed again: it reads at once |
| Waiting | One timer | The timer ends: it reads |
| Reading | One request and its 20 s limit | The read is answered or fails: it waits, or stops if the target was deleted |
| Gone | Nothing; it is forgotten | A region with that `id` is on the page again: a new poll waits |

Reading is allowed while the session lasts, the tab is shown, and no in-place
request is out on the page. Each of those facts has one owner, and no poll
keeps a copy:

| Event | Owner of the fact | What the polls do |
|---|---|---|
| A save or other in-place request starts | The form's busy reason | Drop every read that is out, and stop |
| The last such request ends, whatever its outcome | The form's busy reason | Read at once, so every region shows what the action changed |
| The session ends (any request's 401), or is another account's | The helper's session state | Drop every read that is out, and stop |
| The session is back (proved by a 200 for the page's own account) | The helper's session state | Read at once |
| The tab is hidden | The browser | Drop every read that is out, and stop |
| The tab is shown, or the page is back from the back/forward cache | The browser | Read at once |
| A read is answered or fails | That region's poll | Draw the answer if it may, then wait |
| A read finds the region's target deleted | That region's poll | Say so, and stop |
| A region arrives, in an answer or from a script | The page itself | Its poll starts |
| A region is replaced by another with its `id` | The page itself | Its one poll goes on with the new element; a read asked for the old one is dropped |
| A region leaves the page | The page itself | Its poll is gone, and asks nothing more |
| An update starts or ends | The helper's maintenance state | Nothing: reads go on, and controls they draw are unavailable as the page's are |

- **A dropped read is over.** It is aborted, and if its answer still
  arrives, nothing is drawn, said or timed from it. So an answer given
  before a save never covers the save's result, and a region never has two
  chains of reads.
- **One response to a change of those facts.** Whichever of the three
  changes, and whichever way, each poll drops what it was doing and asks
  afresh whether it may read.

**Drawing an answer** changes only what the server changed:

- An answer that says what the region already shows draws nothing, so
  nothing is announced. The CSRF tokens, which differ in every answer, are
  not compared.
- An answer waits for a later read while drawing it would take something
  from the person:
  - an edit in the region, a half-typed number too (a hidden input is none,
    nor is a value the browser itself gave a field or a list);
  - focus in a text field or list there, or, unless the region has a
    `data-poll-focus` for it, on a control that has no `id` or
    `data-focus-key`, or that the new content lacks or has where it cannot
    take focus;
  - a button or key held down there, text selected there, or a dialog, a
    toggletip's note or a row's fields open there;
  - a button or key held down anywhere on the page, if the region has
    `data-poll-moves`, or the press would end on something else;
  - a `<details>` the person opened there that has no key, or that the new
    content lacks;
  - a refused save's error summary there.
- Once a changed answer has waited 10 s, the region's line says "Newer
  information is waiting until you finish here.": once, until the answer
  is drawn, and not while it says that reads fail.
- Otherwise focus stays on the same control, without scrolling. Boxes with
  a key stay scrolled where they were, a `<details>` with one stays as the
  person left it, and an outcome said on a status line there stays if the
  answer has the line.
- It never opens a dialog, and never follows `data-inplace-focus`.

## Pages and components

Each prototype shows its component's main state first, then every other
state under a States heading. The family components they use are listed in
the [UI conventions](../../ui-conventions/spec.md#family-components).

### Dashboard

[Prototype](prototypes/shell.html). The page, top to bottom:

- **Heading:** a data line (module count, version), and beside it the
  refresh line, which on a phone is below it with its space kept. Each part
  below the heading updates itself.
- **Alerts:** one notice per problem, most severe first, each linking to
  where it is fixed. Each stays for as long as its problem does. The
  catalogue covers:
  - no job can run: Sync isn't in its own container, doesn't know the saved
    time zone, or hasn't been able to use its database for 30 s, or the
    scheduler hangs: it has done nothing at all for 5 minutes. Then it sees
    no job that is turned on or has a new schedule, so this one alert stands
    for every job that is late;
  - a job is late: its time passed more than 10 minutes ago, and the
    scheduler, which looks every few seconds, hasn't seen it. One that waits
    in line, is caught up or is let go was seen. Times from before Sync
    started don't count, nor, while an update is under way, those of as long
    as it may wait for jobs to end and an hour more;
  - a job that failed, timed out or stalled the last time, until one goes
    well, however long ago that was: a run that is skipped, cancelled or
    interrupted says nothing of that. *Proposed:* jobs that were skipped for
    it have no alert of their own until the third time in a row;
  - a job that was interrupted after it had started, until it runs to an end
    again: nobody knows what it did, so a person should look;
  - a [paused](../jobs/spec.md#paused-after-three-crashes) job, in place of
    the alert that it failed;
  - rules that use a reference Sync can no longer find, in
    [the words for it](../modules/spec.md#missing-references), not the
    prototype's "no longer in ParishSoft". A rule or a module that is off has
    none, as the rule doesn't run: the module's own page still says it;
  - jobs skipped three times in a row, one alert for all with the same
    reason ([jobs](../jobs/spec.md#datasets)). The reason is what is in the
    way now. If nothing is, it says so. A job that waits for a paused one has
    none while that one is on and so has its own alert;
  - a job that could not be stopped. No job of its module, and none that needs
    its data, runs until Sync is restarted
    ([jobs](../jobs/spec.md#never-twice-at-once)), also once it is turned off,
    as it may still be running. In a [Preview](../jobs/spec.md#preview-runs)
    it blocks nothing, so its alert says that it may still be running and that
    the jobs go on;
  - a module turned off after its configuration upgrade failed;
  - low disk;
  - log retention has stopped: no [pass](../logging/spec.md#retention) for a
    day, where one is due each hour. It is what finds low disk. Not in the
    first two hours after Sync started, whose first pass may still go on.
    The free space that it measured before is left out then;
  - an update of Sync that a person has to finish, in red. It says whether jobs start
    meanwhile;
  - a release that could not be installed, with its day, for as long as an older one runs.
    It says that Sync works as before, and that this stays until that release or a newer
    one is installed, so that nobody takes it for a new fault after weeks. Both go by what
    [the server's updater says](../host-tooling/spec.md#telling-people). While Sync is held,
    its pages are down, so neither shows;
  - automatic updates off;
  - an update installing.

  The last two come with the update settings (13.7). With no problems, one quiet line
  replaces the stack.

  An alert appears at once, although it moves what is below it, which
  nothing else that updates itself does (UI-R-011). It is rare, it matters
  more than what it moves, and what it moves are only links. It waits while
  a button or key is down.
- **Modules table:** module (linking to its configuration), state (On, Off,
  Broken or Paused), last run and next run. Of a module with several jobs, the
  last run is the worst last result of those that are on, not the latest. A
  job that waits or runs is judged by its run before. If a job that one of
  them needs is off, Next run says so at once ("ParishSoft download is
  off"), in place of a time at which the job would be skipped.
- **Running now:** one row per step, showing its phase, a progress bar
  with a text value ("31 of 76 sheets"), then how many runs wait. Between two
  steps of a run it is the next one's row. It keeps the height of one row, and
  of the line below, when nothing runs.
- **Recent runs:** the last five, with a link to all past runs. Previews are
  left out, as they say nothing of how the jobs do; Past runs has them.

*Proposed:* the Dashboard shows, and the [Runs page](#runs) acts: Run now and
Cancel run are there alone, where a run's whole state is in view. The
prototype has them here too.

### Sign-in

[Prototype](prototypes/signin.html).

- **The page:** a centred card on the subtle surface, holding the logo or
  initials, the parish name, "Sign in to ParishKit Sync", one line of
  introduction, and one full-width primary button, "Sign in with Google"
  (or Microsoft).
- **Before sign-in:** the page follows the device scheme, because there is
  no account yet.
- **Outcomes:** each one re-renders the page with one notice, and the page
  title names it. They are:
  - refused, as the account isn't on the list. It shows the person the address
    they used ("You used the email address …", or "… the Microsoft 365 sign-in
    name …"), so that they can tell an administrator which one to add (the
    Administrator, 2027-01-02). It offers "Sign in with a different account"
    and keeps the page the person asked for;
  - the address now belongs to a different account;
  - signed out, a reminder that the person is still signed in to Google;
  - the session expired;
  - sign-in did not finish;
  - signing in, with the button working.

### The administrator's address

With Google, Sync compares the person's email address; with Microsoft, their user
principal name ([Sign-in](../core/spec.md#sign-in)). In Microsoft 365 that often is
not their email address, and whoever enters the wrong one can't sign in. So with
Microsoft, Sync says **"Microsoft 365 sign-in name"**: in setup's First administrator
and its review, in Settings' Administrators (its introduction, column, Add form and
errors), and in what `recover add` and `recover reset-binding` answer. The help says
where to find it: the User principal name on the person's page under Users, in
Properties, in the Microsoft Entra admin center. The texts are in one table,
`accounts/words.py`.

A change from one kind of provider to the other can lock everybody out, so:

- **In setup** the First administrator step counts as not done again, and setup leads
  back to it, with the same entry in the field. A page of that step which was opened
  before the change, in another tab, is out of date
  ([UI-R-004](../../ui-conventions/spec.md#pages-and-navigation)).
- **In Settings**, Sign-in says before the save to check the names under
  Administrators and add what is missing, once the other kind is chosen.
- **The way out** that the warning names is two host commands: `recover setup-token`
  for an app that doesn't work, and `recover add` for a list with the wrong names.
  After `recover setup-token` there is no step for the list, so the review says which
  names must be on it, and names `recover add` too.

### First-run setup wizard

[Prototype](prototypes/wizard.html). It follows
[UI-R-040](../../ui-conventions/spec.md#wizards), in a minimal header with
no sidebar. Its five steps are:

1. Sign-in provider: client ID and secret, and the redirect address to
   copy.
2. First administrator: their email address, or with Microsoft their
   [Microsoft 365 sign-in name](#the-administrators-address).
3. Save the master key. The page shows the key's file path, ID and
   fingerprint and the host command that prints it, never the key itself.
   The step cannot finish until "I saved the key in our password manager"
   is ticked, which records escrow for each key shown.
4. Time zone and ParishSoft, with Check connection.
5. Review and finish.

The step list is shown beside the form at 64rem and wider, and collapsed
below that. Leaving with unsaved changes asks first.

The wizard opens with a **one-time setup code** that
`sudo parishkit-sync setup` prints on the server. The person types it into the setup page; it is never part
of an address. Step completion lives in the session that entered the
code. A new code (`sudo parishkit-sync recover setup-token`) starts the step
bar again, but every saved value is kept and pre-filled, so nothing is
retyped. A code that no longer works (entered in another browser already,
replaced by a newer one, or ended when setup finished) gets a page that
says so and what to do next: carry on in that browser, enter the newest
code, or sign in, with the recovery command for a new code. Until setup
finishes, every page except the wizard and the health check shows "Setup
isn't finished"; a passive read gets HTTP 409 with
`{"error": "setup_unfinished"}`
([#2212](https://github.com/epiphany40223/parishkit/issues/2212)). Setup
pages have no signed-in session, so they re-check an update through their
own passive read, `/setup/state`, which never reads, renews, ends or
creates a session; the update notice lifts in place
([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)). A refused
step shows what was submitted, never a secret
([UI-R-015](../../ui-conventions/spec.md#controls-and-saving)), and the
first administrator step sets one address: a changed address replaces the
one the wizard added before. A step saved in another tab after this one
opened is refused as out of date, with the person's entries kept
([UI-R-004](../../ui-conventions/spec.md#pages-and-navigation)). The setup
code form sends the code once, however often it is pressed, since the code
is single-use.

Escrow is mandatory
([#2213](https://github.com/epiphany40223/parishkit/issues/2213)): with no
master key, step 3 says so, names the host command that creates one
(`sudo parishkit-sync create-key`), and setup cannot go on until it has run.
Until the ParishSoft module
([#2219](https://github.com/epiphany40223/parishkit/issues/2219)) brings the
API key and Check connection to this step, it has the time zone only and says
the ParishSoft connection is not available in this version. It is in Settings
already, where the parish's name is confirmed, not typed as in the prototype.

### Turning a module on or off

The switch on the Modules page and on the module's own page saves at once. It asks
first, in a dialog, only if another module is concerned
([the rules](../modules/spec.md#modules-that-need-one-another)):

- **On, and it needs one that is off:** "Turn both on?" with "Google Groups needs
  ParishSoft download, which is off. It can't run without it." and the buttons
  Cancel and "Turn both on". For three modules it is "Turn all three on?". A line
  follows for each that has no credential yet.
- **Off, and others that are on need it:** "Turn ParishSoft download off?" with
  "Google Groups and Constant Contact need it. They stay on, but they can't run
  until ParishSoft download is on again." and the buttons Cancel and "Turn off".
- While the dialog is open the switch shows what holds. After Cancel the focus is on
  it again, and nothing has changed.
- Afterwards the switch's line says "Turned on, and ParishSoft download too.", and
  on the Modules page the other module's switch changes in the same moment.

### Collection table

[Prototype](prototypes/table.html), with Google Groups rules as the
example.

- **The parts:**
  - a broken-rules notice, with "Show broken rules";
  - search;
  - the Show filter (All, Broken, Off) with counts;
  - Add rule;
  - an always-drawn bulk bar (Turn on, Turn off, Delete), whose reserved
    line holds the unavailable reason or the last result;
  - sortable headings;
  - row actions (Edit, Duplicate, Delete);
  - a pager with 25, 50, 100 or All rows.
- **Broken records** are those with a reference that Sync can no longer find
  ([missing references](../modules/spec.md#missing-references)). The
  notice counts them and its button sets the Show filter to Broken, without
  a search. Each says what is missing under its name ("No longer found in
  ParishSoft, or no longer shared with Sync's account: Lectors; Ushers."),
  which replaces the prototype's "no longer in ParishSoft": the sentence once
  for each service, then at most five names and "and 3 more". A name that two
  of the record's references bear comes with its kind and ID ("Lectors
  (Ministry 4417)"). The notice is always drawn, at zero too, so the table
  never moves ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).
  It is in its success colour only when every reference in the table was
  checked and none is missing. If none is missing but some weren't checked,
  it says how many records use one of those, in the neutral colour, and so
  for those that Sync asked about without a clear answer ("Sync couldn't tell
  whether 1 calendar still exists."), with "Asked" and the time on a second
  line. Otherwise that line says "As of" and the time of the oldest answer
  that the notice rests on. A record that is itself the upstream entity (its
  only reference is one that no other record may hold, as for a calendar to
  audit) isn't said to use something: "1 calendar can no longer be found."
  Neither the notice nor the choice is drawn for
  records that can't hold a reference, or until a service has answered for
  what they can hold, unless Check now can ask it. Off is offered only for
  records that turn on and off.
- **Check now** stands under the notice where a
  [lookup](../modules/spec.md#lookups) can ask about what the records use, with
  a link to where its credential is chosen and a reserved status line.
  - Without a credential that can be used it is unavailable with the reason.
    During an update it is unavailable like every change.
  - While a check runs, the line says "Checking Google Calendar…", also on a
    page opened meanwhile, and the rest of the page can be used. Pressing it
    again joins the check that runs.
  - Then the line says what came of it, in the warning's tone where the
    service gave no clear answer about something. A check covers the whole
    module, so after an answer every table of it on the page reads its
    notice, counts and rows again, in the view it shows. A failure says why
    and that nothing was changed, or what to do.
  - Less than 30 seconds after the last check began it is refused, with the
    seconds to wait.
- **Bulk actions save at once.** Turn on, Turn off and Delete each save as
  one revision and offer Undo, so the table never holds unsaved changes.
  Preview stays on the rule's own page.
- **Duplicate** opens a new rule page copied from the row, with the target
  group left empty, because two rules for one group would fight over its
  members.
- **Selection** covers the current page only. A row that leaves the view is
  unticked, so a bulk action never touches a row nobody can see.
- **Narrow screens** keep the real table: the selection and name columns
  stay pinned while the rest scroll
  ([UI-R-030](../../ui-conventions/spec.md#tables)).

### Configuration form

[Prototype](prototypes/config-form.html). It shows one rule rendered from
its module's schema. The example's fields are illustrative; the
[Google Groups spec](../google-groups/spec.md) governs the real ones.

- **Widgets:**
  - a single reference;
  - an On/Off segmented choice;
  - a union: a Type select that shows only its variant's fields, with a
    reserved line under it naming the fields a save drops;
  - a list of unions (sources): numbered items, each such a union, with
    Remove. Add, its status line and the list's error line stand above the
    items, not below them as in the prototype, so a new item never moves
    the button that added it
    ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)). Focus
    goes to an added item's Type; after a removal, to the Type of the item
    beside it, else to Add;
  - multi-references as chips that open the [entity picker](#entity-picker);
  - nested option groups.
  - a reference that has no [picker](#entity-picker) yet
    ([#2217](https://github.com/epiphany40223/parishkit/issues/2217)) shows
    what is stored, and its Change button is unavailable with the reason
    beside it ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)).
- **Credentials:** a module that needs any lists them on its Settings tab,
  each with its state in the [Credentials page](#credentials)'s words, its
  credential's label, and a link that opens that page at its slot. Sync's
  own slots that the module uses come first.
- **Schedule tab** (a module's page only): a panel for each of its jobs
  (approved by the Administrator, 2027-01-02):
  - At the top, the job's next run, its last result and Run now, in the
    [Runs page](#runs)'s words. They update themselves.
  - Below, a form of its own, so saving one job leaves what is typed for
    another: On or Off, when it runs, and, folded away, its time limits.
  - When it runs is one of four phrases with their fields in them: "Every
    30 minutes", "Every 4 hours", "Every day at 7:00 AM" and "Every week on
    Monday at 6:00 AM". All four stay in view, and using a field chooses its
    phrase. Only the chosen phrase's fields are checked.
  - Under them, in words, what the choice means: an interval's times of day,
    when the job would run next if this were saved, and what becomes of a
    time that Sync misses. The server works it out after each edit. The room
    for the longest of them is kept, so no choice moves Save.
  - Times are in the parish's time zone, which the form names
    ([exception](#exceptions)). The next run names it too where the browser's
    clock is another one, as the last run is told by that.
  - A saved schedule that can't be used since an update gives way to the
    module's own. The form says so, and Save is available to keep that. The
    audit record of that save has the old one.
  - "Use the defaults" fills in the module's own values, which stand beside it.
    It saves nothing; Save does.
  - A job that makes a dataset has no schedule: it runs when another job
    needs its data.
- **Actions:** Save, Preview this change, and a link back to the module,
  above a reserved status line. Save is unavailable with "No changes to
  save" until something changes.
- **Preview this change** sends the form as Save does and saves nothing. The
  form then shows what was sent, still unsaved, or the problems in it. The
  button is unavailable, with its reason, while a Preview of the module is
  under way, without a credential that the module needs, and on a page that
  is out of date. Its line says to who asked for it how the Preview ended.
  If the Preview under way is of something else, which this page's panel
  doesn't show, a link to the Runs page is beside the reason.
- **Preview panel:** last on the tab, where it moves nothing as it grows. It
  updates itself and shows the queued (with its place), running, finished,
  out-of-date, cancelled and failed states.
  - A finished Preview reads "Adds 14, removes 2, 41 unchanged", with an
    expandable list of people and why each changes, 50 to a page. What is
    removed or overwritten comes first. A list that was cut says how many are
    not shown.
  - It says that a Preview saves nothing, or that it tried what is saved now,
    who asked for it and when it ended. It is shown for a day.
  - If the form was not drawn for it, it says that the form may show other
    settings: to another administrator, or after a reload, the form shows
    what is saved, and not what was tried.
  - It names people, so an answer with a Preview in it is `no-store`, and the
    panel is emptied as the page is left: a page back from the back/forward
    cache reads it again, which needs a session.
  - *Proposed:* "Out of date" means that the saved settings have changed
    since. If only the form on the page has, the panel says so in a line of
    its own, as the result is still right for what it tried.
  - A new record has its panel on the Add page, and keeps it once added. To
    reload that page starts a new record, without it.
- **History tab:** the revision table with Compare and Revert, and a diff
  of only the fields that changed. Reverting creates a new revision.
- **Leaving with unsaved changes:** a dialog for links inside Sync, and the
  browser's own prompt for reloading or closing the tab.

### Entity picker

[Prototype](prototypes/picker.html).

- **Shape:** an inline panel that expands under its field. A dialog would
  stack over other dialogs, and a separate page would lose unsaved edits.
- **The panel:**
  - a filter box;
  - "Select all shown" and "Clear shown";
  - a live count;
  - the scrolling list;
  - Done, and Cancel, which restores the field's previous value.
- **While the panel is open,** ticks change only the panel's live count;
  the chips above update on Done (or when the field's button closes the
  panel), so nothing above the list moves under the pointer.
- **Keyboard:** the list is one Tab stop; arrow keys, Home and End move
  inside it, and Space ticks. Up from the first entry goes to the filter.
- **Missing reference:** shown as a red chip with its last known name (or
  "Ministry 4417") and Remove. All of them stand first, under
  [the words for it](../modules/spec.md#missing-references), which replace the
  prototype's "no longer in ParishSoft". Nothing is dropped silently.
- **Renamed entries** show the current name and, for 30 days, "was Lectors"
  beside it (*Proposed*).
- **Single-select variant:** a native radio group.
- **The picker for several** differs from the prototype in these ways:
  - **The first twelve chips** show, and "Show all 144" shows the rest. Missing
    ones are always all shown (decided by the Administrator, 2027-01-01).
  - **A removed chip** stays in its place, struck out and with "Put back",
    until Done, a save or a Preview: so no other chip moves under the pointer,
    and a double click removes one (decided by the Administrator, 2027-01-01).
    The count says "11 chosen, 1 removed", to a screen reader too, which also hears
    "removed" at the chip. Removing one while the panel is open clears its tick
    there, and Cancel doesn't put it back: the chip was changed, not the panel.
  - **One that config stores twice** has one chip, which removes it. A save
    that changes the list stores each ID once.
  - **The chips** are in order of name. Two of one name show their IDs too.
    Above them stands how many there are ("12 chosen", "None chosen").
  - **"Select all shown" and "Clear shown"** are always available, with no
    line for reasons, and are out of sight while there is no list. They act on
    the list's own entries that the filter shows, which "18 of 287 shown"
    counts, and never on what was looked up by its ID.
  - **The line under the filter** also counts what is chosen, what the filter
    hides too: "287 ministries. 287 chosen.", "18 of 287 shown. 12 chosen in
    all. 1 of them can't be found.", "1 chosen. It can't be found." It says
    "isn't on this list" of one that isn't known to be missing.
  - **What is looked up by its ID** is ticked whatever else the person ticked
    meanwhile. It stays in view above the list, while it is ticked, when
    another ID is looked up. That waits until the one before is answered, and
    the line says so.
  - **A short ID** (a number) stands beside the name, not under it, so a list
    of hundreds is half as long.
- **Both pickers** differ from the prototype in these ways. What is said of
  the ticked entry holds for each one of several:
  - **The field** for one shows the name and, under it, what tells two of a
    name apart (a calendar's ID), then Change. The button says Choose while
    nothing is chosen; this spec calls it Change. Without a usable credential it
    is unavailable, with the reason and a link to where one is chosen. The
    [words for a missing entity](../modules/spec.md#missing-references) stand
    under the name, and it can stay.
  - **The list** opens where the chosen entry is, which is ticked, or for
    several at its start. Its height is fixed, so nothing under it moves as it
    loads, and cuts a row in half, which shows that there is more where the
    system hides scroll bars. A field for one that may be empty has "Not set"
    first.
  - **The line under the filter** says that the list is loading, how many
    there are ("14 calendars.", "3 of 14 shown."), that the chosen one isn't
    among them, or why the list couldn't be loaded. With no list from before,
    Try again stands in the list's place, and Done leaves the field as it is,
    but for what was looked up by its ID.
  - **"Not on the list? Look it up by its ID"** stands under the list, with
    where to find an ID, always in view. What it finds stands at the top of the
    list and is ticked, unless the person chose another or typed another ID
    since. The list scrolls to it, unless the person chose or scrolled since:
    then no row moves. The line names it, cut to 40 letters, as a screen
    reader hears nothing else of it: "Found Visits and selected it. Done keeps
    it.", with "at the top of the list" if the list didn't scroll to it, or
    "What is selected stays." Its line keeps room for two lines, and for three
    on a phone, so Done doesn't move. On a phone the words for a failure can
    need more, and then it does. Clearing the ID calls its look-up off. A kind
    whose IDs its service doesn't show, such as a ministry, has no such part, and
    its filter says "Filter by name".
  - **The list of the last opening** stands there, and can be used, until the
    new one comes. That has the same entry ticked. The row under the pointer
    stays where it is, whatever came or went above it, or else the one in
    focus, or else the first in view that both have. Rows after an entry that
    came or went do move, and the list can't scroll above its start: so for
    0.4 seconds a press on a row that wasn't there before ticks nothing. Focus
    stays on its entry. If that is gone, the filter has focus. If no new list
    comes, the last one stays with its ticks, which Done takes: the line says
    "The list couldn't be loaded again. This is the one from before.", and at
    the list's lower edge, always in view, stand why and Try again.
  - **If the organization or the credential was changed meanwhile,** the list of
    the last opening goes at the first answer, with all that was ticked since
    the panel opened. The line then says "This is another list now: choose
    again." until something is chosen, and the filter has focus if a row had it.
    What the field took from the old list before is refused at Save
    ([Pickers](../modules/spec.md#pickers)).
  - **Done** with an ID that wasn't looked up, or whose answer is still to
    come, says so and stays open, so the ID is never dropped without a word.
    Otherwise it writes the ticked entry to the field, the same one too, and
    the field's marks go. That is how "Choose it again" is obeyed.
  - **Pressing Change while the panel is open** does what Done does.
  - **Asking while something is asked:** a list or a look-up that can't be
    sent yet goes as soon as the one before it is answered, and its line says
    meanwhile that it is loading. No other control says to wait for a change,
    as none is made. Once a request has been out for a second, Save and the
    page's other changes say "Wait for Sync to answer.", as the panel may be
    closed by then. After 20 seconds the page gives the request up and says
    that the server didn't answer, so a dead connection doesn't hold Save.
  - **Keyboard:** the filter has focus when the panel opens. Enter in it does
    nothing, Down goes to the list, and Escape empties it. Enter in the ID's
    field looks it up. None of them saves the form or closes the panel. Done
    and Cancel give focus back to Change.
  - **While a panel is open** Save is unavailable with "Finish choosing first:
    Done or Cancel.", which also describes it to a screen reader. One panel is
    open at a time: opening another cancels the first. Leaving the page with
    another choice in it asks first, as for any unsaved change.

### Runs

[Prototype](prototypes/runs.html).

- **Jobs table:** each job's status, its next run, and Run now. As on the
  Dashboard, the next run of a job that needs one that is off says which.
  - The status is the last result with its time, and its reason if it went
    badly. While the job waits or runs, it says that, with the last result
    in small text under it.
  - **Every state takes the same lines,** so that no job that starts, ends,
    fails or is paused moves a button: one failed download changes the row of
    every job that needs its data at once. They are the state with "See the
    log" beside it, the time, and one line of the reason, cut if it is longer.
    It stands whole in that log.
  - Run now is unavailable with its reason under it, on one line too.
  - A [paused](../jobs/spec.md#paused-after-three-crashes) job says so in
    place of its next run, and has Turn back on after Run now.
  - Below 80rem the first three columns are stacked beside the buttons, and on
    a phone the buttons are under them, so that they are always in view.
  - It is one self-updating region: nothing in it changes but when a job
    starts, ends or is changed, and a button and the reason that it is
    unavailable must change together. The columns have fixed widths, so that
    no result moves a button sideways.
- **Every administrator** may use all of this: Sync has no lesser role.
- **Reasons are for office staff:** "It was stopped by the server, perhaps
  because memory ran out", and not the signal's name, which is in the log.
- **With no run under way** the last one that ended stands in its place.
- **Runs in line** are below it: each with its place, why it waits, and
  Cancel run.
- **The live run:**
  - Cancel run and the links to each step's logs are in the section's
    header, above the steps, so that nothing that grows moves them under
    the pointer. They are one
    [self-updating region](#self-updating-regions), which changes only when
    a step or the run starts or ends. (The prototype still has each link
    inside its step.)
  - Steps are numbered, each with its state, phase, progress bar, memory,
    CPU and changes so far. These change every 2 s, in a second region.
  - A tail of the latest log lines (`role="log"`, not announced line by
    line) follows new lines. It pauses when scrolled up, or while text in it
    is selected, and counts the lines below; Jump to latest goes on. It
    keeps to the end when the window is resized or a phone is turned. While
    a run is under way it is read at least every 10 s.
    - It has the lines of every run since the one shown started, each with
      its time and its job: the last line of a run that ends isn't lost, and
      a run that starts goes on below it. A level is named only where it is
      Warning or worse.
    - It keeps the newest 200 lines. While it is paused nothing is removed
      from above what the person reads, and it stops adding at 600.
    - It shows what the Logs page shows at its usual level, Info and above,
      as the log's handler redacted it, without the records' fields. A
      message is cut at 500 characters, and says that the rest is in Logs.
      "Open in Logs" leads to the run's whole log there.
    - Its height is fixed, with room below for all that its line can say, so
      the runs in line don't move.
  - Cancel run asks first. Steps that finished keep their result, and
    steps never started say so. What it does depends on whether the run has
    started. So if one in line starts while the person is asked about it,
    nothing is cancelled, and they are asked again with what is true then.
- **Past runs** (*proposed:* a page of its own, linked from this one and the
  Dashboard, so that nothing live moves it) lists the runs that have ended,
  newest first, 50 at a time: when, the jobs, how it was started, the result with
  the start of its reason, how long it took, what changed and the most memory.
  (The prototype still has this as History, below the live run.)
  - Its filters are the job and the result. Each applies as it is changed,
    in place, and the address follows. One that changes while the last answer
    is still awaited is sent once that has come.
  - With a job chosen, the result is that job's own, in the filter and in the
    rows, and so are the time it took, what changed and the memory. A row says
    how the run as a whole went if that is something else.
  - A run that succeeded, but skipped a job that was asked for, says which.
  - They are in the order of their numbers, in which they came into the
    queue. They start in that order too, unless several jobs may run at
    once and one has to wait for its data.
  - Older and Newer go on from a run's number, so that no run that ends
    meanwhile moves the page. They show the list from its start, while the
    focus stays on the button, for the next press.
  - Each row leads to **the run's own page**: its steps, with their whole
    reasons, and links to its log and to each step's. A run that has not
    ended leads to this page instead.
  - A run is deleted once it ended longer ago than logs are kept, but for
    [each job's last ones](../logging/spec.md#retention). So a job without
    a run says "No run yet".
- **Step states** match the [jobs spec](../jobs/spec.md#model), plus the
  page-only state "Cancel requested": a run may still succeed after that.

### Logs and Audit

[Prototype](prototypes/logs.html). Built in
[#2215](https://github.com/epiphany40223/parishkit/issues/2215) and laid
out results first in
[#2517](https://github.com/epiphany40223/parishkit/issues/2517); what the
pages read and send is in the logging spec's
[Search and export](../logging/spec.md#search-and-export).

- **Results first:** above the table, in this order, there is only the
  page heading (with the exports and their line), the filter bar, the
  More filters band while it is open, the bar's reserved line, a refused
  Apply's summary while it stands, the line about the results (with Show
  newer records) and Newer records' reserved line. The first result row
  shows without scrolling at 1280×800, and without scrolling on a phone
  at 360×740.
- **Heading:** the data line says what the page shows and how long it is
  kept. Logs' gives the age and size limits and links to the Logs
  section of Settings ("Kept 90 days, or less once Sync's data reaches
  1 GB. Change in Settings"). Audit's says how long audit records are
  kept and that nothing else removes them, and links to the same section,
  which holds audit retention too. Export CSV and Export JSON Lines are
  the page actions, at the heading's right on a laptop, with their status
  line under them. The buttons alone set that group's width, and the line
  reserves two lines, so a result wraps under the buttons without moving
  them or anything below. While the saved time zone is unknown it reserves
  the lines that its longer result needs. On a narrow screen, where that room
  would be a gap above Search, it opens as an export is pressed and then
  stays: what is below moves down once (recorded under
  [Exceptions](#exceptions)).
- **Filter bar:** one row holding Search, Time range and Level (Audit:
  Actor), then Apply filters, Clear filters and More filters. More
  filters is last so the band it opens follows it in focus order as well
  as on screen. Apply and Clear show only their first word; hidden words
  complete their names. Apply is as wide idle as working, so its spinner
  moves nothing. On a narrow screen the row wraps: Search, then the two
  lists, then the three buttons; at the 320 px floor More filters shows
  "More" and its count, its full name kept for screen readers. The
  filters live in the page address (the
  [filters](../logging/spec.md#filters)), so a reload or a shared link
  shows the same view.
  - **More filters** opens a band under the bar holding the less-used
    filters: From, To, Module, Job, Run and Step (Audit: From, To and
    Module). It opens below the button, so no control moves. Its button
    counts the filters set there, a custom range counting as one, so a
    closed band never hides a filter that is narrowing the results. A page
    opens with the band closed, unless a field there is in error, and an
    answer leaves it as it was. Choosing Custom range opens it.
  - **Search help** is behind a button beside Search: the family's
    [toggletip](../../ui-conventions/spec.md#family-components), a note that
    floats over the page under its button, so opening it moves nothing. The
    note is also the field's description, so a screen reader hears it
    without opening it; opening it says it aloud. Its button, Escape, or a
    press elsewhere or on the note closes it; moving on with Tab leaves it
    open. It reads: "Finds records containing every word. Use "quotes" for a
    phrase, and end a word with * to match its start. OR, AND, NOT and minus
    signs have no special meaning." The rule is the logging spec's
    [search syntax](../logging/spec.md#search-syntax).
  - From and To stay in place, unavailable with their reason, unless the
    range is custom: hiding them would move the fields after them
    ([UI-R-014](../../ui-conventions/spec.md#controls-and-saving)). Their
    help lines reserve the room of the longest one, so changing the range
    moves nothing. Either end of a custom range may be left out, for a
    range open at that end, as the logging spec's
    [filters](../logging/spec.md#filters) allow; with both, From can't be
    after To. A part-typed date is refused at its field ("Finish the date
    and time, or clear it for no limit."), never taken as an open end.
    Step lists the steps of the run that was applied. With none, or while
    another is typed, it has only "Any step", and its help line says to enter
    or apply the run first.
  - One reserved line under the bar holds Search's error or the result of
    Apply or Clear (a refusal empties the result, as its summary says it),
    then Clear's reason. It reserves two lines on a narrow screen, where the
    longest message wraps.
  - More filters' count keeps its room when there is none to show, so
    the button never changes width.
  - Apply, Clear, Previous, Next and Rows per page read the viewer again
    in place and write the view into the address. One viewer request is
    out at a time, Newer records and the export check included: the rest
    of the viewer is held until it is answered, so an older answer never
    undoes a newer one
    ([UI-R-010](../../ui-conventions/spec.md#controls-and-saving)). A held
    control is unavailable, described by the line that says what is being
    waited for ("Loading records…", "Preparing export…"), and gets its own
    state back with the answer
    ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)).
  - A refused Apply marks each field
    ([UI-R-015](../../ui-conventions/spec.md#controls-and-saving)), opens
    More filters when a marked field is there, and keeps the results of
    the last filters that worked. A page opened with a bad value shows the
    value marked and the results without it, never an error page. The
    summary sits under the bar's line, above the results, so a refusal
    moves no filter or button
    ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)), a
    departure from UI-R-015 recorded under [Exceptions](#exceptions). Its
    last line says the results below are from the last filters that
    worked.
  - Clear filters is unavailable, with its reason, while every field and
    the results shown are at the defaults; it is checked again as the
    fields are edited
    ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)).
  - A custom range end the clocks skipped (the spring-forward gap) is
    refused at its field before anything is sent: "That time doesn't exist
    here: the clocks went forward. Choose a time outside the change." A
    typed time that happens twice (the fall-back overlap) means the earlier
    one. An end the page came with is sent unchanged, seconds and all,
    until its field is edited. Such a refusal, and that of a part-typed
    date, sends nothing and has no summary: the bar's line says it, and
    focus goes to the field, in More filters, which opens.
- **Results:** one line above the table says what is shown ("3,214
  records from Google Groups in the last 24 hours · showing 1–50"), with
  Show newer records at its end. It names the time range ("in everything
  kept" without a limit), and the module or the run when the results are of
  one, so that whoever comes from Runs sees why there are so few. Of a run
  with everything kept it says only "38 records of run 42 · showing 1–38".
  The other filters stand in the bar or are counted on More filters; with
  one of them set, the line counts "matching records" ("3 matching records
  in the last 24 hours"), as there may be more. On a narrow screen "Showing
  1–50" has a line of its own, whose room is there without any records too,
  so Show newer records under it doesn't move.
  The "Results" heading is for screen readers only. The
  table shows time (with seconds, in the browser's zone), level (an icon
  and a word), module, job and message. A disclosure expands a row's fields
  in place; nested values show as compact JSON. An empty table says "No
  logs yet" or "No records match these filters", the second with Clear
  filters. A successful Apply removes a refused Apply's summary, so the
  results come back up under the bar.
- **Newer records:** a button at the end of the results line, on the first
  page only (elsewhere unavailable with its reason), adds the records
  after the newest one shown at the top, in place, and updates the
  counts. Its icon becomes the spinner while it reads, and its own
  reserved line says what came ("3 newer records added at the top.").
  When more are waiting than one read returns (the
  [tail](../logging/spec.md#pages-and-the-tail)'s limit), it says so and
  offers the first page instead. It reads only when pressed; the page
  updates itself once self-updating regions arrive
  ([#2460](https://github.com/epiphany40223/parishkit/issues/2460)).
- **Below the table:** the pager ("Showing 1–50 of N records", Previous,
  Next, and Rows per page: 25, 50 or 100).
- **Exports** hold all the records that the results are from, by the filters
  that were applied, not by what was typed since. The button works
  ("Preparing export…") while the export's check answers, and the other
  export waits, as both do while the viewer is read. Then the browser
  downloads the file itself, and the line reads "Export ready: (the file
  name), N records. Recorded in Audit." If the server doesn't know the saved
  time zone, it adds that the file's date is in UTC and to choose the time zone
  again in Settings. A refusal reads "Export failed:" and its reason; no answer
  reads "Export failed: Sync stopped responding while preparing the file. Try
  again." (the
  [exports](../logging/spec.md#exports)).
- **Audit** uses the same viewer and the same bar, with time, actor, what
  happened (the action in words, then its target, such as "Credential
  revealed: parishsoft.api_key"), outcome (a word and an icon) and module,
  and details in the expanded fields. Its bar holds Search, Time range and
  Actor; From, To and Module are under More filters.
  - Actor offers Everyone, each administrator's address, and "Sync (on a
    schedule or the host)": the scheduler, the commands on the host, a
    change of the master key and the first setup.

### Credentials

[Prototype](prototypes/credentials.html).

- **Slots table:** each named slot, Sync's own first, what uses it (and
  whether it is on), its credential, status and last use. The status
  words are Valid, Expires in 6 days, Refresh failed, Not set, Unreadable
  and Not authorized, with the reason beneath when it needs attention (a
  credential of a kind the slot no longer accepts, Not checked, needed
  before the module is turned on). A row's button opens a dialog that
  binds the slot in place
  ([UI-R-010](../../ui-conventions/spec.md#controls-and-saving)). If any
  binding changed since the page loaded, nothing is saved; the dialog comes
  back open over the current slots with the person's choice still
  selected, says what the slot holds now, and Save then applies the choice
  ([UI-R-004](../../ui-conventions/spec.md#pages-and-navigation)). A
  choice that can no longer fill the slot is not kept: the dialog says so
  and asks for another. Cancel discards a kept choice; reopened from its
  row, the dialog shows the current binding. While Save is out, the
  choices cannot change. A module page's link to a slot marks and focuses
  its row.
- **Stored credentials:** name, kind, who set it and when, last used,
  fingerprint and key ID, with Reconnect, Replace and Delete. No secret is
  shown ([UI-R-017](../../ui-conventions/spec.md#controls-and-saving)).
  What each column holds is in the
  [credentials spec](../credential-store/spec.md#display-and-reveal).
  A module credential's name opens its own page. Secrets with no module
  kind have no page and no action.
- **Add credential** (the page header) opens a page that asks for the
  kind, then that kind's form. Replace has its own page too. Both save in
  place ([UI-R-010](../../ui-conventions/spec.md#controls-and-saving)):
  Add leaves a notice linking to the new credential, and Replace gives the
  new fingerprint on its status line.
- **Encryption keys:** the keys in use with counts, retired keys, a
  rotation's progress, and a note that rotation runs on the host. Until
  self-updating regions arrive
  ([#2460](https://github.com/epiphany40223/parishkit/issues/2460)), a
  Refresh button reads the section again in place.
- **Delete:** unavailable, with the reason
  ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)), while an
  enabled module or Sync itself uses the credential. Otherwise its dialog
  names each slot of a module that is off that it would leave empty
  ("Google Groups (off), slot google.directory"). The row goes in place
  and the table takes focus. A refusal brings the dialog back open with
  the reason. The rules are in the
  [credentials spec](../credential-store/spec.md#display-and-reveal).
- **The credential's own page:** its facts, the slots it fills,
  Reconnect, Replace, Delete and Reveal.
- **Reveal:** offered only on the credential's own page, in the steps the
  prototype shows: Reveal, then the value masked with Show/Hide, which the
  page says it hides again. There is no "Sign in again" step first
  ([SEC-R-001](../../security/spec.md#authentication)). The rules
  (`no-store`, hiding, no OAuth tokens, audit) are in the
  [credentials spec](../credential-store/spec.md#display-and-reveal).
- **Reconnect:** a link, shown only for a kind with a connect flow. The
  "Reconnected" notice arrives with Constant Contact
  ([#2221](https://github.com/epiphany40223/parishkit/issues/2221)).

### Settings

Prototypes: [Administrators](prototypes/settings-administrators.html),
[Sign-in](prototypes/settings-sign-in.html),
[Parish](prototypes/settings-parish.html),
[Logs](prototypes/settings-logs.html) and
[Coming later](prototypes/settings-later.html). Laid out one section per
page in [#2517](https://github.com/epiphany40223/parishkit/issues/2517);
what each section holds and how it saves is in the
[core spec](../core/spec.md#settings).

- **One page per section**, each with its own address:
  `/settings/administrators/`, `/settings/sign-in/`, `/settings/parish/`,
  `/settings/parishsoft/`,
  `/settings/jobs/` (no prototype: one number, as in Logs),
  `/settings/logs/` and `/settings/later/`, all under the one "Settings"
  heading. Each page's Save posts to its own address. Administrators'
  add, remove and reset (Unlink account) addresses are under
  `/settings/administrators/`. `/settings/` itself goes to the first
  section. The sign-in provider and time zone saves' earlier addresses,
  `/settings/provider/` and `/settings/timezone/`, still save, for a page
  left open across the update that moved them, and opening one goes to
  its section's page. A row of
  [section links](../../ui-conventions/spec.md#family-components) under
  the heading reaches each section and marks the current one. The
  sidebar's Settings entry opens the first
  section and stays current on every section's page: as the page itself
  on the first section, and as the current location
  (`aria-current="true"`) on the others, so no page announces two links
  to different addresses as the current page. There is no overview page.
- **The sections, in order:**
  - **Administrators:** the allowlist table, then Add an administrator.
    First because staff use it most.
  - **Sign-in:** the sign-in provider, which IT sets once.
  - **Parish:** the time zone. If the saved one isn't in the list (an
    update's zone data can drop a name), the list starts at "Choose the
    time zone", which can't be saved. The parish name and logo join it with
    [#2437](https://github.com/epiphany40223/parishkit/issues/2437).
  - **ParishSoft** (no prototype): the key, with its state if it can't be used
    or soon expires and a link to choose it on the Credentials page, the
    confirmed organization, and Check connection with its line. What a check
    found stands below and takes focus: the name as a heading and Confirm
    organization, or a choice among several, none chosen beforehand. If the key
    doesn't open the confirmed one, a warning says what a change would bring.
    The rules are the core spec's
    [The ParishSoft connection](../core/spec.md#the-parishsoft-connection).
  - **Logs:** how long logs are kept, the size cap and how long audit
    records are kept, each with help saying what happens at its limit.
    The settings and their limits are the logging spec's
    [Retention](../logging/spec.md#retention).
  - **Jobs:** how many jobs run at the same time, one, two or three, and how
    long an update waits for those that run. *Proposed:* beside the first
    stand the most memory a job has used on this server and the memory that
    the server has, and when Sync itself went
    [back to one](../jobs/spec.md#crashed-beside-others), until the
    number is changed. With too little, two and three are unavailable with the
    reason ([jobs spec](../jobs/spec.md#concurrency)).
  - **Coming later**, last (below).
- **Moving between sections** is moving between pages: each section's
  Save covers only that page, and leaving a page with unsaved changes
  asks first, as every Settings form does. A link to a section, such as
  Logs' "Change in Settings", goes to that section's page.
- **Coming later** lists each setting not built yet, with the issue that
  adds it. The links are deliberate: Sync's administrators are the
  parish's IT people, who install and run it, and the public issue is
  where they can follow the work and add what their parish needs:
  - the parish name and logo
    ([#2437](https://github.com/epiphany40223/parishkit/issues/2437));
  - notifications and mail
    ([#2468](https://github.com/epiphany40223/parishkit/issues/2468));
  - updates ([#2226](https://github.com/epiphany40223/parishkit/issues/2226)).

  The page is built from one list in the code
  (`core/settings_sections/later.py`; the sections are registered beside
  it). Each entry names the
  settings it promises, by key, and its issue, and each section declares
  the setting keys it holds; a setting can join an existing section, as
  the parish name and logo join Parish. A test fails while an entry's key
  is declared by any registered section, so the change that adds a
  setting removes its own entry. The check needs no network. When the
  list is empty, the tab and its page go away.

### Common states

[Prototype](prototypes/states.html):

- empty, and filtered-empty;
- loading;
- a failed load, a failed action and a failed background refresh;
- unavailable with a reason, including while an update installs;
- success;
- whole-page states (not found, no access, a setup code that no longer
  works, out of date, JavaScript needed);
- a save refused because someone else saved first;
- a session that ended.

## Exceptions

Sync departs from these general rules, each with the Administrator's
2026-11-29 approval of this design:

- **Dashboard alerts arrive at the top**, pushing content below them down,
  against [UI-R-011](../../ui-conventions/spec.md#controls-and-saving).
  Problems must be seen first ("fail loudly"), and the browser's scroll
  anchoring keeps what the person is reading in place.
- **Sidebar problem counts show no visible word**, against
  [UI-R-022](../../ui-conventions/spec.md#buttons-and-status). A sidebar
  has no room for one; the count has an icon, a colour and an accessible
  name ("2 broken rules"), and the module's own page shows the words.
- **The Logs row disclosure is the first column**, against
  [UI-R-032](../../ui-conventions/spec.md#tables). It shows the row's
  detail rather than acting on the row, and readers expect a disclosure at
  the start.

One more has the Administrator's 2026-12-01 approval
([#2215](https://github.com/epiphany40223/parishkit/issues/2215)):

- **The Logs and Audit filters' error summary sits under the filter bar**,
  above the results, against
  [UI-R-015](../../ui-conventions/spec.md#controls-and-saving)'s "summary
  at the top of the form". The filters are re-applied in place again and
  again, and a summary arriving above them would move every filter and
  button (UI-R-011). Each field still shows its own error (Search's on
  the bar's reserved line), and the summary appears after the control
  that was used, as UI-R-011 allows.

One more has the Administrator's 2027-01-01 approval
([#2217](https://github.com/epiphany40223/parishkit/issues/2217)):

- **On a phone a collection table moves up when its last broken record is
  mended or deleted**, against
  [UI-R-011](../../ui-conventions/spec.md#controls-and-saving). Below 40rem
  the notice's button takes a line only while it is shown, as an empty line
  would stand above every table without a broken record.

One more was decided for the pages laid out results first
([#2517](https://github.com/epiphany40223/parishkit/issues/2517)); the
Administrator may change it:

- **On a phone Logs and Audit move down once, as the first export is
  pressed**, against
  [UI-R-011](../../ui-conventions/spec.md#controls-and-saving). Wherever
  the export buttons are under the heading, as they are on a tablet too,
  their line gets its room then and keeps it, as an empty line would stand
  above Search on every visit.

One more has the Administrator's 2027-01-02 approval
([#2214](https://github.com/epiphany40223/parishkit/issues/2214)):

- **A job's schedule is shown and entered in the parish's time zone**, which
  the form names, against
  [UI-R-018](../../ui-conventions/spec.md#controls-and-saving). "Every day at
  7:00 AM" is a rule for the parish's clock, not a moment: in another zone its
  hour would change with the clocks, and its weekday could be another.

One more (*Proposed*) waits for the Administrator's approval
([#2217](https://github.com/epiphany40223/parishkit/issues/2217)):

- **On a phone a long message may move a collection table** (*Proposed*),
  against
  [UI-R-011](../../ui-conventions/spec.md#controls-and-saving). In a column
  narrower than 34rem, Check now's line and the bulk bar's line keep room for
  two lines, which the usual messages need. Room for the longest would leave
  a gap above the table all the time, and nobody is pointing at the table
  while a message arrives. The notice may also take a line more or less
  there. Wider columns keep room for the longest.

## Back-end behaviour the designs assume

The prototypes assume behaviour the Sync specs did not describe when they
were drawn. Each item is tracked on the issue that owns it, which either
implements it and adds it to its spec, or changes the design with the
Administrator's agreement.

- **Core
  ([#2212](https://github.com/epiphany40223/parishkit/issues/2212)):**
  - the per-administrator `appearance` preference;
  - after sign-in, returning to the page asked for, with "Sign in with a
    different account" after a refusal;
  - per-step setup completion and the "Setup isn't finished" page;
  - administrator session lifetimes of 60 minutes idle and 12 hours in
    all, which passive reads never extend;
  - the maintenance reason: the first line of the update flag file, at
    most 200 characters, shown after "Sync is being updated or repaired".
- **Credentials
  ([#2213](https://github.com/epiphany40223/parishkit/issues/2213)):**
  - checking a replaced key with its provider before saving;
  - per-key credential counts;
  - refusing Delete while an enabled module or the core uses the
    credential.
- **Jobs ([#2214](https://github.com/epiphany40223/parishkit/issues/2214)):**
  - a progress read returning every step's state, phase, counts, memory
    and CPU;
  - a queued run's place and the reason it waits;
  - cancelling a queued run;
  - the cancel grace period.
- **Logs and audit
  ([#2215](https://github.com/epiphany40223/parishkit/issues/2215)):**
  - a log-tail read of lines after a given ID (specified: the logging
    spec's [Pages and the tail](../logging/spec.md#pages-and-the-tail));
  - log filters in the page address (specified: its
    [Filters](../logging/spec.md#filters));
  - plain-language search syntax errors (specified: its
    [Search syntax](../logging/spec.md#search-syntax));
  - streamed exports (specified: its
    [Exports](../logging/spec.md#exports));
  - how long the audit is kept: two years (its
    [Retention](../logging/spec.md#retention)).
- **Configuration
  ([#2216](https://github.com/epiphany40223/parishkit/issues/2216)):**
  - each bulk action saved as one revision, with Undo (in the
    [modules spec's Revisions](../modules/spec.md#revisions));
  - stale-revision checks on Save, Revert and Delete that report who saved
    and when (also there);
  - Preview results that list people and why each changes;
  - saving a rule that still has a missing reference.
- **References
  ([#2217](https://github.com/epiphany40223/parishkit/issues/2217)):**
  missing references keep their last known name and date, and rename notes
  come from the current-names table (specified: the modules spec's
  [Current-names table](../modules/spec.md#current-names-table)).
- **ParishSoft
  ([#2219](https://github.com/epiphany40223/parishkit/issues/2219)):**
  Check connection on the setup step, refusing a save for the wrong parish.
- **Google Groups
  ([#2220](https://github.com/epiphany40223/parishkit/issues/2220)):**
  one rule per Google Group.

## Design tool context

[PRODUCT.md](PRODUCT.md) and [DESIGN.md](DESIGN.md) are the context files
of the Impeccable design tool, kept beside this spec. They are thin
pointers into this spec and the
[UI conventions](../../ui-conventions/spec.md), so the tool and the specs
cannot drift; a change is made in the spec and the pointer follows.

## Human runtime verification

Serve the prototypes, then open `http://127.0.0.1:8436/`:

```sh
python -m http.server -d docs/specs/sync/ui/prototypes 8436
```

1. On `index.html`, every listed page opens.
2. On `foundations.html`, choose Dark, then Light, then Match this device in
   the sidebar's Appearance switch. The page changes at once, with no
   reload.
3. On `proto-accent-demo.html`, the blue and violet panels differ only in
   accent colour.
4. On `shell.html`, narrow the window below about 960 px and open the menu.
   Focus moves into the drawer, Escape closes it, and focus returns to the
   menu button.
5. On `shell.html`, select Cancel on a running row, then Keep running. The
   dialog closes and focus is back on Cancel.
6. On `signin.html`, the parish logo and each sign-in outcome are shown, and
   the refused one offers "Sign in with a different account".
7. On `wizard.html`, type in step 2, then select Back and Discard. The typed
   value is gone when you return.
8. On `table.html`, search for "lectors", then sort by Members. Select two
   rows, Turn off, then Undo.
9. On `table.html`, delete a rule. The dialog names it, and the result line
   offers Undo.
10. On `config-form.html`, change a field, then Preview this change. Edit
    again: the preview says it is out of date.
11. On `config-form.html`, open History and revert an older revision. A new
    current revision appears at the top.
12. On `picker.html`, filter the ministries, tick two with the keyboard
    (arrow keys and Space), then Cancel. The chips are as before.
13. On `runs.html`, scroll the log tail up. It pauses and counts new lines;
    Jump to latest resumes.
14. On `credentials.html`, Reveal shows the key, and leaving the page hides
    it.
15. On `states.html`, the session-ended example keeps the edited field's
    text and leaves Save available.

**Negative check:** at a 320 px wide viewport, no page scrolls sideways
(only tables scroll inside their own frame).

## Rejected approaches

- **A themed or parish-styled look.** Three themed directions were
  explored and set aside for the category standard (see
  [Direction](../../ui-conventions/spec.md#visual-foundation-the-family-layer)).
- **The appearance choice in the browser's storage.** It would not follow
  the person to another computer, and the first paint would flash.
- **A third-party JavaScript library** (htmx, Alpine and similar). One
  small helper covers regions and polls, without a dependency or a build
  step.
- **Pausing only the regions a save touches**
  ([#2460](https://github.com/epiphany40223/parishkit/issues/2460)). An
  answer can change more regions than the one its form names, and a region
  missed would show its old content over the save's. A request is short, so
  every [self-updating region](#self-updating-regions) waits for it, and
  reading at once afterwards shows its effect everywhere.
- **Stacked cards for narrow tables.** Changing a table's display strips
  its meaning for screen readers in WebKit, and phones are secondary.
- **A dialog or a separate page for the entity picker.** A dialog stacks
  over other dialogs, and a separate page loses unsaved edits.
- **Preview on the collection table.** Bulk actions save at once with
  Undo; Preview belongs to the rule's own page, where edits wait for Save.
- **A separate dark-mode logo upload.** It is more work for each parish
  than a light backing in the dark scheme.
- **Settings as ARIA tabs on one page**
  ([#2517](https://github.com/epiphany40223/parishkit/issues/2517)). Each
  section has its own form and Save, so hidden panels would hold unsaved
  edits out of sight, and switching tabs would need its own warning. Pages
  with their own addresses keep back, forward, links and the browser's
  prompt before leaving with changes.
- **A smaller Settings or Logs page made by shrinking spacing and type.**
  It doesn't shorten the page much, and it fights the family layer.
- **A separate sidebar entry for each Settings section.** It crowds the
  main navigation; the section row keeps Settings in one place.
- **Logs filters that apply as soon as they change**
  ([#2517](https://github.com/epiphany40223/parishkit/issues/2517)). Apply
  stays: one request per decision, and the same rhythm as every other
  form in Sync.
- **Showing the master key in the wizard.** The page names its file and
  the host command that prints it, so the key never passes through a
  browser.
