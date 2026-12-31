# Stewardship — UI

Stewardship's product UI spec: its accent and identity, its shells, and the
places it departs from the general rules, for every page on a new base
template
([#2599](https://github.com/epiphany40223/parishkit/issues/2599), part of
[#2420](https://github.com/epiphany40223/parishkit/issues/2420),
[#2396](https://github.com/epiphany40223/parishkit/issues/2396) and
[#2582](https://github.com/epiphany40223/parishkit/issues/2582)). The
Administrator approved the direction and the mockups on 2026-12-03; the
mockups are kept as [prototypes](#prototypes).
Overview: [Stewardship spec](../spec.md).

General UI rules, the family visual foundation and the product layer
contract are in the
[ParishKit UI conventions](../../ui-conventions/spec.md), which win over
this spec on general rules. This spec cites them by ID and never restates
them; a departure is recorded under [exceptions](#exceptions).

## Which pages this governs

The [precedence rule](../../ui-conventions/spec.md#scope-and-precedence)
decides by a page's base template:

| Base template | Page | Look and layout |
|---|---|---|
| `admin-page.html` | A converted Admin page | ParishKit UI conventions and this spec |
| `family-base.html` | A Family portal or public page, but for the two on `base.html` | ParishKit UI conventions and this spec |
| `base.html` | The error page of an address outside both portals, and the availability page of a Family address (`/`, `/family/…`, `/access/…`) while the site is not set up yet or a restore is reviewed | [UX conventions](../ui-conventions/spec.md) |

- `admin-page.html` is built
  ([#2615](https://github.com/epiphany40223/parishkit/issues/2615)); the
  pages on it are listed, group by group, in the converted-pages test
  (`tests/stewardship/test_converted_pages.py`). `family-base.html` carries
  the Family and public pages that work without JavaScript: sign-in, the
  Family refusals (`family-denied.html`; `denied.html` is the Admin
  portal's), the campaign's availability, maintenance, Open form refused, a
  hosted file that is gone, and About this site, Privacy policy and Terms of
  use ([#2633](https://github.com/epiphany40223/parishkit/issues/2633)), the
  [Family error pages](#family-error-pages)
  ([#3083](https://github.com/epiphany40223/parishkit/issues/3083)), and
  the Family form, whose chrome, fields and confirmations are the family's
  ([#2648](https://github.com/epiphany40223/parishkit/issues/2648)), with
  its Member pages grouped in family panels
  ([#2668](https://github.com/epiphany40223/parishkit/issues/2668)) under a
  summary card with All correct and Change details, and its Financial,
  Review and thank-you pages built on them too
  ([#2681](https://github.com/epiphany40223/parishkit/issues/2681)), as is
  its Family information page, in family panels
  ([#2690](https://github.com/epiphany40223/parishkit/issues/2690)) under
  the same summary card
  ([#3090](https://github.com/epiphany40223/parishkit/issues/3090)). Only
  the pages on `base.html` are still classic.
- **Every Admin page is converted.** The classic Admin base
  (`admin-base.html`), its `classic-bridge.css` and the classic stepper's
  sheet (`stepper-v1.css`) went with the last classic Admin page
  ([#3076](https://github.com/epiphany40223/parishkit/issues/3076)), and
  the converted-pages test keeps any template from extending a classic
  Admin base again. Only `base.html` still loads the classic sheet,
  `ui-v1.css`, which keeps only what that base's pages draw.
- **Sign-in, its refusals and Open form's two pages are one card while no
  one is signed in.** On the converted base, Administration sign-in, Local
  test sign-in, Access denied, and Open form's hand-off and its refusal
  ([#3076](https://github.com/epiphany40223/parishkit/issues/3076)) have no
  menu without a signed-in person
  ([the bare shell](../../ui-conventions/spec.md#the-shell)). The page
  column is then one centred card on the subtle surface, as a short
  [Family page](#shells) is, with the parish's logo and name at its top
  when the parish is known
  ([admin portal](../admin-portal/spec.md#login-and-denial-behavior),
  [#3153](https://github.com/epiphany40223/parishkit/issues/3153)), drawn
  by the Family header's own include and rules
  (`stewardship/components/parish-brand.html` and `stewardship-brand.css`),
  the name 19 px as on the Family sign-in card (an
  [exception](#exceptions)), and with its button as wide as the card. The
  site footer ends the card. Open form's two pages keep the menu and the
  ordinary page column for a signed-in person.
  - What the page has to say is a notice with an icon
    ([UI-R-022](../../ui-conventions/spec.md#buttons-and-status)). Signed
    out, and setup cancelled, are information; what to do when a cancelled
    setup was already finishing, and a local sign-in opened without its
    link, are warnings.
  - A refusal takes its
    [refusal level](../../ui-conventions/spec.md#buttons-and-status)
    (UI-R-025, [#3100](https://github.com/epiphany40223/parishkit/issues/3100)):
    sign-in unavailable for now, or too many attempts, is a warning, and
    any other refusal an error. A refused Family code that itself reaches a
    limit is an error like any
    [refused code](../parishioner-portal/spec.md#availability-and-entry)
    ([#4305](https://github.com/epiphany40223/parishkit/issues/4305)).
    Open form's refusal is one page for every reason, so it is always the
    error and its level reveals none.
  - The words, the forms and where they post are the
    [admin portal's](../admin-portal/spec.md#login-and-denial-behavior) and
    [Open form's](../reports/spec.md#open-form), as before.
  - The Admin error page and the portal's availability page (not
    configured yet, or a restore being reviewed) are laid out the same
    way: the card when there is no menu to draw, and otherwise the menu
    and the ordinary page column. There is no menu with no one signed in
    (on the error page; the availability page answers only a signed-in
    person), before setup (no configuration exists yet, so the
    availability page is always the card), or when the menu's data cannot
    be read (the error page's fallback). On the card, once setup has saved
    a parish, the parish's logo and name stand above the heading, as on
    the sign-in card. Their refusal is one notice at its refusal level.
    The error page's buttons are its
    [ways on](../ui-conventions/spec.md#error-page-ways-on), where the
    availability page's are too
    ([#3417](https://github.com/epiphany40223/parishkit/issues/3417)).
    Outside the Admin portal both pages stay classic: the availability page
    on a Family address, and the error page on an address outside both
    portals. A failed page load on a Family address is a
    [Family error page](#family-error-pages).
- **The Campaign setup stepper.** Every Campaign setup step draws the
  same stepper and action row, from the same templates, which keep the
  markup they had on the classic pages. `stewardship-stepper.css`, which
  `admin-page.html` links only while the stepper shows, draws them from
  family tokens with the same
  [step bar](../ui-conventions/spec.md#step-bars) and
  [stepper button row](../ui-conventions/spec.md#stepper-button-row)
  rules. The current step is a soft fill with a full outline, never a
  side stripe.
- **Refresh from ParishSoft is the wizard's Load step.** The Campaign setup
  wizard visits Refresh from ParishSoft, a Parish data page, as its Load
  ParishSoft data step, so the page is converted ahead of its menu group
  ([#3071](https://github.com/epiphany40223/parishkit/issues/3071)) and
  draws the stepper as every other step does. On the step, its state (the
  summary line, the [stage boxes](../ui-conventions/spec.md#stage-boxes),
  the records checked or the Family count, and the load button) is one
  family panel that keeps its reserved lines and button slot in every
  state, and the action row keeps an invisible copy of Continue until
  Continue comes, so a live update moves nothing
  ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)). Outside
  the wizard, the data's age and the connection are a panel, with Refresh
  now and the requested run's status below it.
- **The ParishSoft pages keep their reserved lines and live status.** On
  the converted base, Update ParishSoft and Families the form cannot open
  with its refusal page
  ([#3072](https://github.com/epiphany40223/parishkit/issues/3072), the
  first Parish data pages after Refresh from ParishSoft) keep what waits
  as a panel, the reserved reason lines under Check ParishSoft, Update and
  Run again ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)),
  the check's and the update's live status in place, and their tables,
  which scroll inside their own region
  ([UI-R-030](../../ui-conventions/spec.md#tables)). Their Background
  task's progress bar, and Refresh from ParishSoft's, follows
  [the product layer contract](../../ui-conventions/spec.md#the-product-layer-contract).
  The refusal page is one family notice at its
  [refusal levels](../../ui-conventions/spec.md#buttons-and-status)
  (UI-R-025): a warning while
  the list is only unavailable for now, an error for a bad address.
- **Ministries keeps its tabs.** On the converted base, Ministries
  ([#3072](https://github.com/epiphany40223/parishkit/issues/3072)) draws
  Catalog, Leaders and Leaders by Ministry with the family's
  [tabs](../../ui-conventions/spec.md#family-components), as the Timeline
  does: each tab still opens its panel in place, by pointer or keyboard,
  with the chosen tab in the address. Its tables scroll inside their own
  region, and a name or address cut short shows whole on hover and focus
  ([UI-R-030](../../ui-conventions/spec.md#tables)).
- **A Ministry request's page keeps its compact form.** On the converted
  base, a Ministry request's own page and its refusal page
  ([#3072](https://github.com/epiphany40223/parishkit/issues/3072)), which
  Ministry leaders and Staff both use, draw the request, its contact
  details, the follow-up form and its history as family panels, and every
  notice as a family notice with its icon; the refusal page is one family
  notice at its
  [refusal level](../../ui-conventions/spec.md#buttons-and-status)
  (UI-R-025). The form keeps its compact layout: short fields side by side
  on a wide screen and one under another on a phone, fields that do not
  apply in place and greyed with their reason in a tip
  ([UI-R-014](../../ui-conventions/spec.md#controls-and-saving)), and every
  reserved line (a field's error, the contact time's reading and the
  future-time message), so editing it moves nothing
  ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)). Save,
  Save and next, the roster tick and the history's pager still act in
  place ([UI-R-010](../../ui-conventions/spec.md#controls-and-saving)),
  and what each reader sees is still the server's: a leader sees only
  their Ministries' requests, and never the roster tick.
- **Data to fix in ParishSoft's sections are panels.** On the converted
  base, Data to fix in ParishSoft
  ([#3072](https://github.com/epiphany40223/parishkit/issues/3072)) draws
  each [section](../admin-portal/spec.md#data-to-fix-sections) as a family
  panel, its name in the header, in the sections' fixed order: two side
  by side where they fit, one under another on a phone. The data line and
  the panels are still one live region that updates itself
  ([UI-R-012](../../ui-conventions/spec.md#controls-and-saving)), and a
  section that cannot count keeps its panel, with its Open link greyed
  and its reason ([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)).
- **The schedule pages keep Stewardship's date and time entry.** On the
  converted base, Dates and mail schedules, New and Edit scheduled email,
  the date-change review and the Campaign calendar
  ([#2772](https://github.com/epiphany40223/parishkit/issues/2772)) still
  take send times in typed
  [time boxes](../ui-conventions/spec.md#time-entry) and dates in native
  date inputs (the UI-R-018 [exception](#exceptions)), and keep every
  reserved line: the time's reading, the repeat summary, the gate hints
  and the test status.
- **Finishing setup is converted ahead of the setup wizard's steps.** The
  page that follows a confirmed first setup
  ([#3075](https://github.com/epiphany40223/parishkit/issues/3075)) draws
  no step bar, so it converts first; the setup wizard's other pages, which
  all draw the bar, convert together. Its
  [stage boxes](../ui-conventions/spec.md#stage-boxes) are one Progress
  panel and keep their equal rows and reserved words. The line above them
  is empty while setup simply runs, the family's warning notice when the
  server operator must act or the final load waits to retry, its information
  notice while that load runs again, and its error notice
  when setup could not finish, in one reserved
  place. A failed step is explained in a
  [panel](../admin-portal/spec.md#a-failed-step) between the boxes and
  Cancel setup. Once setup is complete, the family's success notice takes
  the boxes' place, with Continue at the right. Cancel setup is a panel of
  its own below, with the page's only red button, and goes when setup is
  complete. A recorded cancellation is a warning notice, since the original
  settings are still being put back. Sign out is secondary: it is never the
  page's next step
  ([UI-R-020](../../ui-conventions/spec.md#buttons-and-status)).
- **The setup wizard's steps draw the Campaign setup stepper's look.** The
  [setup wizard](../admin-portal/spec.md#bootstrap-and-first-admin-wizard)'s
  pages that draw the step bar (the overview, each step, Check parish data,
  Test email, Test Slack, Finish setup and a step not available yet)
  convert together
  ([#3075](https://github.com/epiphany40223/parishkit/issues/3075)), so
  the bar never changes look halfway through setup. Their step bar, step
  list and action row are the Campaign setup stepper's, drawn by
  `stewardship-stepper.css`, which these pages link themselves, so the two
  wizards look alike; Back and Continue are the family's buttons. The bar
  stays above the heading, and at 320 px the setup wizard's longer bar
  wraps into rows of eight, so no segment is narrower than 24 px. Each
  notice is the family's with its icon
  ([UI-R-022](../../ui-conventions/spec.md#buttons-and-status)): Testing
  mode and what is saved are information, a step that waits for another
  and a stale check are warnings, a check that answered is a success, and
  a failed check or test is an error. Every reserved line, invisible copy
  and in-place region keeps its place, and the Off-site backups step's
  folder link keeps room for its longest refusal
  ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).
- **The Pages and emails pages keep the email as it is read.** On the
  converted base, Pages and emails, the page and email editor with its
  review, Content history and its Saved versions, Preview and test
  email and Try this email as real Families
  ([#2773](https://github.com/epiphany40223/parishkit/issues/2773)) draw
  every email sample in the light scheme whatever the page's, as the
  [colour scheme](../ui-conventions/spec.md#colour-scheme) rule says (a
  sample's folded plain-text version is not the rendered email, so it
  follows the page's scheme).
- **The Users pages keep their reviews, live lines and samples.** On the
  converted base, Users, New and Edit user and a user's Timeline
  ([#3073](https://github.com/epiphany40223/parishkit/issues/3073), part
  1) keep the leaders' import and email reviews in the one
  [review dialog](../ui-conventions/spec.md#review-dialog), Email
  Ministry leaders' sample in the light scheme as the email is read,
  the Family pledges designation shown only for Staff, and every reserved
  line: the delete and import outcome lines with their Email them now
  action, the never-signed-in count, the roles' reason, the name lookup
  and Save's gate hint. A user's Timeline draws its summary, filter bar
  and table as a Family's Timeline does. Signed-in sessions, Automation
  access and its approval page (part 2) keep their in-place table
  regions, row actions and confirmations, the automation notices region
  (drawn empty, and taking no room, when nothing is pending), every
  approval state and its fields, and the code's reserved gate hint; the
  review's warning to approve only a code you started is a danger
  notice, as it was an error notice. Their session tables fit beside the
  sidebar at laptop width: Approved and Expires share one cell, one over
  the other, under a heading with both sort controls, a long
  Administrator address or session label is cut short, whole in the
  shared tip, as on Users, and How it ended wraps between words.
- **Share options is a table editor**
  ([#2995](https://github.com/epiphany40223/parishkit/issues/2995)): one row
  an option, its column headings saying who reads each label, and its rows
  stacked under their own labels where its panel is narrower than 50rem (a
  container query, since the sidebar takes part of the window). It is the first user of the
  family's [reordering](../../ui-conventions/spec.md#controls-and-saving)
  (UI-R-019). Under the form, What Families will see draws the options at
  the [size of Family pages](#size-of-family-pages). What both hold is in the
  [admin portal spec](../admin-portal/spec.md#campaign-configuration).
- **Share options, Campaign images and the WorkGroup keep their reviews
  and fixed slots.** On the converted base, Share options, Campaign
  images and the No-reminders WorkGroup
  ([#2774](https://github.com/epiphany40223/parishkit/issues/2774)) keep
  their reviews, in the one
  [review dialog](../ui-conventions/spec.md#review-dialog) every page
  shares. Campaign images draws each slot's current image in a fixed
  [image preview](../ui-conventions/spec.md#image-previews) frame above
  its file field, scaled to fit inside it whatever its shape, and keeps
  the slot's reserved status line, which also says why an upload was
  refused, so a change or a refusal moves no control under the reader. The images were drawn
  for light backgrounds: Families see the banner in emails, which sit on
  white, and the icons on the Family pages, which in dark put a light
  plate behind them
  ([colour scheme of Family pages](#colour-scheme-of-family-pages)). So
  each page icon, current or in the review, is drawn in a Light and a
  Dark panel side by side, and the banner in one light panel; an empty
  slot says so on one line, with no frame
  ([image previews](../ui-conventions/spec.md#image-previews), #3001,
  [#3425](https://github.com/epiphany40223/parishkit/issues/3425)).
- **Hosted files, Parish settings and Parish logos keep their reviews,
  previews and reserved lines.** On the converted base, Hosted files and
  Change placeholder name, Parish settings and Parish logos
  ([#3072](https://github.com/epiphany40223/parishkit/issues/3072)) draw
  their forms and Operating mode as family panels and each notice of their
  own as a family notice at the level its classic notice had, with its
  icon ([UI-R-022](../../ui-conventions/spec.md#buttons-and-status)): the
  standing cautions (a file's link opens it for anyone; what a new Parish
  time zone changes) and a full library's reason are warnings, an upload's
  confirmation is information, and a file in use on Change placeholder
  name is an error. The file table keeps its selection bar, its
  confirmation and its row actions pinned in view while it scrolls
  ([UI-R-033](../../ui-conventions/spec.md#tables)), and each thumbnail
  its Light and Dark panels. Upload, Change name, Save and Upload and
  review logos keep their gates' reserved hints, a refused field says why
  on its reserved line under its box
  ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)), and
  Parish settings and Parish logos keep their reviews in the one
  [review dialog](../ui-conventions/spec.md#review-dialog). Parish logos
  keeps each current logo's fixed frame and each chosen image's fixed
  [preview](../ui-conventions/spec.md#image-previews) box, the menu logo
  in a Light and a Dark panel and each other size in one light panel,
  so a logo chosen, refused or applied moves nothing.
- **Go live keeps one step bar and its reserved lines.** On the converted
  base, Go live's Check, Prepare and Confirm Production steps, Testing
  responses and Production activation
  ([#2775](https://github.com/epiphany40223/parishkit/issues/2775)) keep
  the [Go live page](../admin-portal/spec.md#go-live-page)'s own step bar,
  drawn as the Campaign setup stepper is, and it stays the page's only step
  indicator: the Campaign setup stepper draws nothing on Go live, and no Go
  live step names a flow, so no Make changes, Review, Apply steps show. Each
  step's content is a family panel above its action row, and Production
  activation keeps its reserved lines and its action row's height in every
  state, so a live update moves nothing. Their reviews (Start go-live, Stop
  go-live, Confirm Production, Cancel go-live) scroll in the dialog's body
  as the schedule pages' do, and each caution about what cannot be undone
  is the family's irreversible caution
  ([UI-R-024](../../ui-conventions/spec.md#buttons-and-status)).
- **Shared partials keep one markup.** A partial that classic and
  converted pages both drew (the Family hub's sections, row dialogs,
  disclosures, link cards, the Review work split, stat tiles, charts, the
  binary choice, the export row, the review worklist, the table selection bar, sort headings, the time entry's
  reading line, the repeat rule, the schedule preview, the HTML content
  editor, the email sample and the [stage boxes](../ui-conventions/spec.md#stage-boxes))
  keeps its classic classes. `stewardship-parts.css`, which only
  `admin-page.html` loads, draws it in the family look from family tokens.
  The toggletip is the exception: every page draws the shared toggletip's
  markup ([#2728](https://github.com/epiphany40223/parishkit/issues/2728)),
  which the shared `toggletip.css` draws in the family's look, its info icon
  and colours, on every page alike
  ([#2804](https://github.com/epiphany40223/parishkit/issues/2804)). The
  family's irreversible caution
  ([UI-R-024](../../ui-conventions/spec.md#buttons-and-status)) is another:
  the confirmation dialog's caution and the review answers draw the
  family's partial
  ([#3050](https://github.com/epiphany40223/parishkit/issues/3050)), and so
  do every Admin error page's refusal notice
  (`components/refusal-notice.html`) and a failed ParishSoft reload's
  notice, which Integration settings shows
  ([#3100](https://github.com/epiphany40223/parishkit/issues/3100)). The
  breadcrumbs are the family's. A partial that only
  converted pages draw may use the family's markup instead, and a
  converted group's own layout is in a page sheet of its own
  (`stewardship-*.css`) that only converted pages link. A shared partial's
  rules are in `stewardship-parts.css` once: each selector is in one of
  its rules, and a page sheet repeats none of them, so a group's rule
  never restyles another group's pages
  (`tests/stewardship/test_converted_sheet_rules.py`, which lists the few
  overrides that are left, each a page's own spacing or fit, such as My
  review work's shorter count line, and the looks kept on purpose, such as
  the content editor's folds,
  [#2804](https://github.com/epiphany40223/parishkit/issues/2804)).
- **The Admin shell is one shell.** The [new shell](#shells) frames every
  Admin page
  ([#2662](https://github.com/epiphany40223/parishkit/issues/2662)). From
  then until the last classic Admin page converted
  ([#3076](https://github.com/epiphany40223/parishkit/issues/3076)), the
  shell stood round classic bodies too, which the family's shared tokens
  coloured while the [UX conventions](../ui-conventions/spec.md) kept
  their layout and components (Administrator, 2026-12-03,
  [#2599](https://github.com/epiphany40223/parishkit/issues/2599)).
- **The System pages keep their steps, reviews and reserved lines.** On the
  converted base, Backup encryption key and Restore review
  ([#3074](https://github.com/epiphany40223/parishkit/issues/3074), the
  first of the group) are family panels, and each step still acts in
  place. Backup encryption key keeps its standing caution as a family
  warning notice, its steps in closed disclosures, and the reserved lines
  its refusals and Clear the field show in
  ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)). A
  command is a plain code box; the challenge, copied but never pasted as
  a command, is a dashed, tinted box with its own caption. Restore review
  draws the held-email table and each step's outcome with the partials
  Held emails draws.
- **System health keeps its tiles, and its states need no start bar.** On
  the converted base
  ([#3074](https://github.com/epiphany40223/parishkit/issues/3074)) the
  overall line, the tile grid, the actions and the live poll work as the
  [health dashboard](../admin-portal/spec.md#health-dashboard) says. The
  [status indicators](../ui-conventions/spec.md#status-indicators) there
  keep their words, icon shapes and colour roles in the family's tokens,
  without the start bar, as the family draws no side bar:
  - Each state's border, on its tile and its details band, has that
    state's full colour. An error's tile also has a thicker border all
    round and a bold state word, so it still stands out more than a
    warning.
  - Each problem in a tile's details is a family notice of its own level
    (danger for an error, warning for a warning), with that level's
    status icon beside its sentence, from the same icon set as the tile's
    row. A problem already handled (a refused change accepted once) is
    drawn as a warning, whatever its level, and isn't counted in the row.
- **System logs keeps its filters open and tells its levels by shape.** On
  the converted base
  ([#3074](https://github.com/epiphany40223/parishkit/issues/3074)) every
  filter, icon, page, sort and download of
  [System logs](../admin-portal/spec.md#logs) works as before, and its
  error page is one family notice at its
  [refusal levels](../../ui-conventions/spec.md#buttons-and-status)
  (UI-R-025; an outage a
  warning):
  - The filter form is a family panel, always open, not the folded Filters
    panel of the Reports pages: the Show choices on their own line, then
    the fields, with Filter by identifier a disclosure at its foot. The
    gate's hint and a refusal share one row, which keeps the lines its
    hints take at each width, so neither moves what follows
    ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).
  - The level icons take the family's tokens: Debug muted, Information the
    accent, Warning the warning colour, Error and Critical the danger
    colour, and Audit record, which is no level, the page's text colour (it
    was purple). Their shapes tell them apart, with the word beside each
    Show choice and in each row's tip and hidden text
    ([UI-R-022](../../ui-conventions/spec.md#buttons-and-status)).
  - A Critical row keeps its danger tint and loses its start bar, as the
    family draws no side bar. Its type is bold instead, which also shows in
    forced colours and in print, where the tint may not.
  - The Related column's icons are the family's icon buttons, in the same
    five slots. A long value wraps in its cell, and a table too wide for
    the page scrolls in its own box
    ([UI-R-030](../../ui-conventions/spec.md#tables)).
  - Its table notices' place: [System logs](../admin-portal/spec.md#logs)
    and [Admin tables](../ui-conventions/spec.md#admin-tables) (#3134).
- **Background work tells its states by badge.** On the converted base
  ([#3074](https://github.com/epiphany40223/parishkit/issues/3074)) every
  state choice, sort, page size, update and Retry of
  [Background work](../admin-portal/spec.md#background-indicators) and a
  task's page works as before, and the export cleanup's and the delivery
  commands' error pages are one family notice each, at its
  [refusal levels](../../ui-conventions/spec.md#buttons-and-status)
  (UI-R-025), with the ways
  on below it:
  - Each State cell is a family badge: the state's words, unchanged, beside
    an icon of its own, so no two states differ by colour alone
    ([UI-R-022](../../ui-conventions/spec.md#buttons-and-status)). Waiting
    to start and Cancelled are neutral, Running the accent, Waiting to try
    again and Stopped unexpectedly the warning colour, Finished
    successfully the success colour, and Failed the danger colour. Running
    draws the working spinner in the list, but a still icon in a task's
    history, whose rows are over.
  - Both tables fit their box in a window 1280 px wide or more. A long name
    wraps in its cell and a long state in its badge, and a narrower window
    or larger text scrolls the table in its own box
    ([UI-R-030](../../ui-conventions/spec.md#tables)). With no row, the line
    saying why keeps to the part of the box in sight, so it is read without
    scrolling.
  - A task's status panel, which Background task, Refresh from ParishSoft
    and Update ParishSoft draw, all converted, draws its notices as the
    family's, at the levels its state's badge has
    ([UI-R-022](../../ui-conventions/spec.md#buttons-and-status),
    [#3100](https://github.com/epiphany40223/parishkit/issues/3100)): a
    failed task's sentence is the error notice with the error icon, and a
    task waiting to try again, trying again, or on a worker that stopped
    responding is the warning notice with the warning icon. Its other
    lines keep their classic parts.
- **The integration pages keep their reviews, live lines and schedule.** On
  the converted base
  ([#3074](https://github.com/epiphany40223/parishkit/issues/3074), the
  last of the group) Integrations, an integration's settings and Change
  status work as
  [parish and integration configuration](../admin-portal/spec.md#parish-and-integration-configuration)
  says, with every word, review and in-place update as before:
  - Integrations is one family panel holding a table, a row per
    integration with its state as a badge
    ([the Integrations list](../admin-portal/spec.md#parish-and-integration-configuration),
    [#3419](https://github.com/epiphany40223/parishkit/issues/3419)).
  - An integration's key and Off-site backups' check and copy lines are
    family notices of their outcome's level, each with its icon
    ([UI-R-022](../../ui-conventions/spec.md#buttons-and-status)):
    information while a key installs, success once a key
    is in use, access works or a copy is made, and danger for a failed or
    unfinished key change, a failed check or a failed copy. Finish
    switching or Dismiss is the notice's one action. A check that runs is
    the shared running line alone, with no notice; once it has finished, its
    notice links to the tested folder and doesn't spell out the address.
  - Where they stand
    ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving),
    [#4219](https://github.com/epiphany40223/parishkit/issues/4219)): the
    newest copy's line, and the error summary of a refused Test access, are
    at the top, above the form. Test access's own line is under the form,
    after the line that says what was applied. Its room, that of a check
    that passed, is kept while it is blank, so a check that comes, passes or
    goes moves neither the form nor the removal panel; a longer failure
    moves only the removal panel. No room is kept where Test access is
    unavailable. A key's line stays
    above the form: the form goes while the key installs and comes back once
    it has finished, which would push a line under it down the page.
  - The settings form and Remove are panels, and a field's reserved error
    line is under its box. ParishSoft's
    [refresh schedule](../admin-portal/spec.md#parishsoft-refresh-schedule-settings)
    is a section of the form under a divider, and keeps every reserved
    line, the seven-day grid's shapes and its outlook below the form.
  - Change status keeps the change's status panel, which Create the
    campaign draws too, and Cancel this change's dialog.
- **Past campaigns and the worklists' refusals keep what they do.** On the
  converted base
  ([#3072](https://github.com/epiphany40223/parishkit/issues/3072), slice
  4 of the Parish data pages) Past campaigns keeps its
  table of imported years with Remove pinned in view while the table
  scrolls ([UI-R-033](../../ui-conventions/spec.md#tables)) and its long
  headings wrapping between words, as on the classic page, so fewer
  columns sit under Remove, This
  campaign's archive and Add an archive file as panels, the archive's
  reserved status line, and Review's reserved hint and review dialog
  ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)), whose
  card lists its figures and notes as labels beside their values (stacked
  on a phone), a long file name wrapping whole. The refusal pages of
  Census changes, Pledges, Limitations and Additional information are one
  family notice each at their
  [refusal levels](../../ui-conventions/spec.md#buttons-and-status)
  (UI-R-025; an outage a warning), with their ways back a step below it
  in the shared refusal column.
- **Help moves page by page**, apart from the base template; see
  [help](#help).
- A page converts whole, in one pull request. A test lists the converted
  pages; the list may only grow. When it holds every page, the test goes,
  and the UX conventions keep only
  [Stewardship's own rules](#stewardships-own-rules).
- Feature rules stay in their feature's spec, whichever base its page uses.

## Users and main jobs

- **Administrators** set up and run the campaign: in depth about once a
  year, and weekly while it runs.
- **Staff** do the daily review work and read reports during a campaign.
- **Ministry leaders** are volunteers who visit a few times a year, for
  their Review work only.
- **IT staff** install Stewardship, connect its integrations and handle
  failures. They may also be an Administrator.
- **Families** are parishioners who use the Family portal about once a
  year, often on a phone.

The main job of the Admin portal is running the campaign and reviewing its
responses. Its help, for
[UI-R-005](../../ui-conventions/spec.md#pages-and-navigation), has the
audiences under [help](#help).

## Accent and identity

- **Accent: teal** unless the parish chooses another palette (below): the
  approved [mockups'](#prototypes) set of the seven
  accent tokens in the
  [product layer contract](../../ui-conventions/spec.md#the-product-layer-contract).
  The values live in `stewardship-accent.css`, and a test ties them to
  `design_tokens.py`, which emails, files and charts read. The revamp does
  not change those values.
- **Palettes** (Administrator, 2026-12-25,
  [#3012](https://github.com/epiphany40223/parishkit/issues/3012)): teal is
  the default of six: Teal, Deep blue, Burgundy, Forest green, Purple and
  Bronze brown, in that order.
  - An Administrator chooses one in Parish settings, **Colors**. It is a
    value of the versioned Parish settings (`palette`), reviewed, applied and
    audited like the others; absent means teal. Each choice shows its name and
    a small light and dark preview in its own colours, whatever palette the
    page is in, and choosing one moves nothing
    ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).
  - It colours both portals, the sign-in pages, emails, PDF and Excel files
    and charts. The setup wizard has no such choice and is teal until setup
    has saved a parish.
  - A palette sets the accent tokens, links, the pledge bands and the content
    editor's tints. Neutrals, status colours and the chart colours that tell
    data apart are the same in all six. Each meets the
    [contrast rules](../../ui-conventions/spec.md#accessibility) in both
    schemes.
  - A link in an email has the accent's colour; teal's emails keep their blue
    links.
  - "Last year" in the Campaign comparison's charts is gold, but blue in
    Bronze brown, where gold is too near the accent.
  - `PALETTES` in `design_tokens.py` holds the values. In each palette but
    teal, `palettes/accent-CODE.css` takes the place of
    `stewardship-accent.css`, and `palettes/charts-editor-CODE.css` comes
    after `chart-v1.css` or `content-editor-v1.css`. Tests hold the sheets to
    the module.
  - The server links the palette's sheets (`accent_sheet`, `palette_sheet`),
    so the first paint is right, and a page drawn without the request has them
    too. A test finds a page that would stay teal. A page is teal while the
    settings can't be read and during a restore review, and so are the two
    pages outside both portals (`base.html`), which only show before a parish
    may be named. So is a Family's page for too many attempts (429), a
    throttled personal link's among them: none reads the palette or the
    header, since a crowd can meet it right after a mailing. A throttled
    link's page reads nothing at all; a refused code's reads the parish's
    text, and the page for paused codes the phone number.
  - A page that is already open keeps its colours until it is reloaded, the
    page the choice was made on too. The review and the help say so.
  - An email, a PDF, a workbook and an email's chart are drawn in the palette
    lent to the request or the worker task, as the date format is; a command
    draws in teal, except the notice of a failed update, which lends it
    itself. A background export has the palette of the configuration it was
    requested under. The mail helper is a process of its own, so its request
    names the palette, which mail dispatch reads before it records a send.
  - A report email already compiled keeps its colours, and is still accepted
    and sent after a change of palette.
- **Name and mark:** the parish's own logo and name lead, with
  "Stewardship" beneath.
- Everything else comes from the family layer unchanged.

## Shells

- **Admin:** the family's shared sidebar shell
  ([the shell](../../ui-conventions/spec.md#the-shell),
  [UI-R-007](../../ui-conventions/spec.md#pages-and-navigation)), with
  Stewardship's own parts: Find a Family at its top, to-review counts beside
  the review entries, and Help and the person's name and role in the
  sidebar's foot. The name reads "Last, First MI." (the middle name's
  initial and a period), or "Last, First" with no middle name, taken from
  the user's one Name on the Users page, whose help line asks for "Last,
  First" (for example, Smith, Ann M.); a Name with no comma is shown as entered, and with no Name the
  person's email address is shown (Administrator, 2026-12-05,
  [#2678](https://github.com/epiphany40223/parishkit/pull/2678)). It costs
  one read per page. Its page-wide notices, the standing banners and the
  status counts, are compact notices at the page column's top
  ([admin portal](../admin-portal/spec.md#navigation-and-home),
  [#2663](https://github.com/epiphany40223/parishkit/issues/2663)). Above
  them, on one page only, stands the information notice of
  [whose session it is](../admin-portal/spec.md#login-and-denial-behavior)
  after somebody chose an account again.
  An Administrator's sidebar ends 3rem above the window's foot, which keeps a
  place for the
  [notice of a new critical problem](../admin-portal/spec.md#new-critical-problem-on-an-open-page);
  below 60rem the notice stands at the top bar's end, where the parish's name
  is cut short sooner.
  A page's heading and its Help control share one line, with the page's
  data line beneath.
  - **On a phone** (below the family notice's 40rem;
    [#3426](https://github.com/epiphany40223/parishkit/issues/3426), from
    the #3078 review's A-12) the notices take short words, so the page's
    heading starts on the first screen: the
    [background indicators](../admin-portal/spec.md#background-indicators)
    read "Work 1 · On the form now 0" on one line, with a dash for a count
    whose read failed ("Work –"); the delivery warning's link for the
    operating mode reads "Review needed: 2", and each of its links takes
    its own line; and the Testing banner reads "Testing mode · Operating
    mode", its link inline after the title, on one line where it fits.
    The Testing recipient is on Operating mode's section of Parish
    settings. The banner is never hidden: it always stands above the
    page's heading, on the first screen.
  - The full words stay in the page, visually hidden, so every link, the
    banner and the live warning keep the names and words a screen reader
    gets on a desktop. A link's short words are a run of its name's words,
    so a voice control user can say what they see (WCAG 2.5.3, under
    [UI-A-001](../../ui-conventions/spec.md#accessibility)), and the
    banner's inline link is a 24 px target
    ([UI-A-004](../../ui-conventions/spec.md#accessibility)). Each count's
    number is the one element both forms
    show, so the page's own updates keep them in step, and a failed read
    still moves nothing
    ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)). From
    40rem up, 768 px included, the notices are as before.
  - With larger text a word or a code name longer than its line breaks in a
    page's running text; tables keep their least width. Outside a table a
    button, a badge or a stage chip wider than its line wraps between
    words, and one that fits its line is unchanged; only the review
    wizard's heading, whose lines have a fixed height, keeps its badge on
    one line. A facts list's columns, the selection bar and the Basic and
    Advanced switch are no wider than their box. The help centre's audience
    filter wraps too, and so do the daily report chart's tip and the backup
    key's choice of computer. Where an indented list, a notice or a panel's
    fold is narrower than one long word of its badge, button or heading
    (Re-save recommended, Acknowledge), that word breaks. The Admin wizards'
    buttons take a line each
    ([stepper button row](../ui-conventions/spec.md#stepper-button-row)).
    The aim is that no page scrolls sideways at 320 px and 200% text; one
    long phone number on a Ministry request, which stays whole, still
    widens its page a little
    ([UI-A-001](../../ui-conventions/spec.md#accessibility),
    [#3899](https://github.com/epiphany40223/parishkit/issues/3899),
    [#3913](https://github.com/epiphany40223/parishkit/issues/3913)).
- **Family:** a header with the parish's identity, the step bar, and a
  sticky bar with Back and the filled primary button. It has no sidebar and
  no account.
  - A short page without the form (sign-in, a refusal, a status page) is
    one centred card with the parish's logo and name at its top, its
    message as a notice, and its one action as a full-width button, as the
    approved wrong-code mockup. A long public page has a header row with
    the parish's logo and name, and a reading column. Both end with the
    [site footer](../ui-conventions/spec.md#site-footer).
  - The parish's logo keeps its reserved box
    ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)); without
    a known parish the header says "Parish campaign".

### Family error pages

A failed page load on a Family address (`/family/…`), which
[UI-R-003](../../ui-conventions/spec.md#pages-and-navigation) turns into a
page, is a Family card (`family-error.html`), never the Admin portal's
error page (`error.html`), which keeps every Admin address
([#3083](https://github.com/epiphany40223/parishkit/issues/3083)). The
general rule, the not-found case and what scripts get are in the
[UX conventions](../ui-conventions/spec.md#accessibility-and-client-behavior);
this is the Family page's own shape.

- **Outside `/family/`** the same card answers a person's page load in three
  cases, each described below: a form that its CSRF check refused, an internal
  error, and an unknown address
  ([#4293](https://github.com/epiphany40223/parishkit/issues/4293)). Which
  addresses keep a plain not-found answer is in the
  [UX conventions](../ui-conventions/spec.md#accessibility-and-client-behavior).
- **Two cards read nothing:** an internal error's, and the one for an unknown
  address outside `/family/`. No database, parish setting or session is read for
  them, so their header says "Parish campaign" and their palette is teal. LOCAL's
  banner still shows: it comes from the process's own settings. If such a card
  can't be drawn, the plain answer with the same status remains.
- **The card.** The parish's logo and name at its top, as on sign-in, or
  "Parish campaign" when no parish is known or read; a heading
  that names what happened; one notice saying it; a sentence saying what
  to do next; on a denial (`denied`) only, "If it keeps happening, call the
  parish office at +1 (202) 555-0100.", with the parish's own number, or
  without one when it can't be read; and one full-width **Go to the sign-in
  page** button. The parish's access-denied text never shows here: it asks
  to check the code, and
  [it stands only under a code or link that was looked up](../parishioner-portal/spec.md#availability-and-entry).
  No other link except the number
  ([a call link](../ui-conventions/spec.md#accessibility-and-client-behavior)),
  so the page needs no menu and no account.
- **Its level** follows the
  [refusal levels](../../ui-conventions/spec.md#buttons-and-status)
  (UI-R-025, [#3100](https://github.com/epiphany40223/parishkit/issues/3100)):
  an outage or too many attempts is the warning notice, every other
  refusal the error notice. Neither has a coloured side bar.
- **Family words for each closed error code.** The page never says "menu",
  "Administrator" or "mode": the Family portal has none of them. It shows
  only its own fixed text for the code: an Admin refusal's explanation,
  fix and link (`web.refusals`) are written for the Admin portal and never
  appear on it, though a script still gets them in the JSON.

  | Case | Heading | Notice | Next step |
  |---|---|---|---|
  | No page at the address | Page not found | There is no page at this address. | The link may be incomplete or out of date. Check the address, or go to the sign-in page and use your Family code. |
  | Not found (a view's own 404) | Page unavailable | This item may have been removed, or the link may be incomplete. | Go to the sign-in page to continue. |
  | `invalid` | Check your answers | Some of what was sent could not be accepted. | Go back, check your answers, and send them again. If this keeps happening, go to the sign-in page and open your form again. |
  | `required` | Check your answers | Something that is needed was missing. | Go back, fill in what is needed, and send your answers again. |
  | `stale_version` | This information changed | This information changed after you opened the page. | Go to the sign-in page and open your form again to see the current information, then make your change again. |
  | `unavailable` | Temporarily unavailable | This page is temporarily unavailable. | Wait a moment, then go to the sign-in page to try again. |
  | `denied` | Access unavailable | You may have been signed out, or this page is not open to your Family code or link. | Sign in again with your Family code or the link in your email. |
  | `not_available` | Not available right now | This is not available right now. | The campaign may not be open at the moment. Go to the sign-in page to see what you can do now. |
  | `gone` | Page unavailable | This link no longer works. | Go to the sign-in page to start again. |

- **A form that its CSRF check refused** is the same card, on every address
  outside the Admin portal, the sign-in page at `/` included. Its words are
  in the UX conventions'
  [forms refused before any view](../ui-conventions/spec.md#forms-refused-before-any-view).
- **An internal error** (500) is the same card, for a person's page load on
  any address outside the Admin portal, the sign-in page at `/` and an emailed
  link included ([#4293](https://github.com/epiphany40223/parishkit/issues/4293)).
  - Its heading is "Something went wrong", its notice, an error, "This page
    couldn't be shown just now.", and its next step "Wait a few minutes, then
    try again. If it keeps happening, call the parish office."
  - It reads nothing, since the database, the settings or the session may be
    what failed. So the line has no phone number.
  - When it was the sign-out that failed, the session may still be alive. The
    button then leads to the sign-in page that says "Signing out didn't
    finish, so you may still be signed in." and has a **Sign out** button.
  - The error is logged and counted as before, and the status and the security
    headers stay. If the page itself can't be drawn, the plain sentence "The
    request could not be completed." remains. Scripts, the Admin portal, static
    files, images, parish files and health checks always get that sentence.
- **What the other cards read.** Nothing about the Family, the session or the
  address: only the parish's branding and phone number, rendered without
  the request. With no campaign yet, during a restore review or after a
  failed read there is neither, so a restore under review shows Families
  nothing of the restored campaign, and
  presentation never turns a refusal into a different error. It checks no
  Admin session, sets no cookie of its own and keeps the refusal's status,
  `no-store`, `Retry-After` and cookie changes, except that a form its CSRF
  check refused changes no cookie at all.

## Help

Stewardship's Admin portal chooses help topics
([UI-R-006](../../ui-conventions/spec.md#help-topics)). Family and public
pages need neither help form.

- **One form: the Help control.** An Admin page's longer help is its help
  topic, which its Help control opens
  ([UI-R-005](../../ui-conventions/spec.md#pages-and-navigation)); the
  pages' old panels went into their topics
  ([retiring About this page](#retiring-about-this-page)). On a converted
  page the heading's line holds the Help slot
  ([#2420](https://github.com/epiphany40223/parishkit/issues/2420)).
  - The Admin base draws a page's Help control, in its Help slot, and the
    shared help panel when a topic names the page for its reader and the
    page's template keeps the control
    ([#3196](https://github.com/epiphany40223/parishkit/issues/3196)).
- **Five groups** of topics
  ([UI-R-009](../../ui-conventions/spec.md#help-topics)), as
  [help topic groups](#help-topic-groups) maps them onto the campaign.
- **Two audiences, two voices** (Administrator, 2026-12-02,
  [#2420](https://github.com/epiphany40223/parishkit/issues/2420)):

| Audience | Topics | Voice |
|---|---|---|
| Church staff and Ministry leaders | Campaigns, Ministries, pledges, additional information, Families, responses, review work, reports, and mail as a campaign task | Plain and task first: what to do and why. Explains any term the reader would not know, with no IT vocabulary |
| IT staff | Setup, integrations, users and access, backups, System health, logs | Precise and technical; may assume DNS, OAuth and admin consoles. Marked "For IT staff" |

- **The help centre opens with a getting-started guide** by the campaign's
  life: before, during and after it. Each step opens its section of the guide,
  which links the pages and topics.
- **Role-filtered:** a person sees only the topics whose pages they may
  open.

### Help topic groups

Stewardship's topics follow the five groups of
[UI-R-009](../../ui-conventions/spec.md#help-topics), with the campaign's
phases as its stages of work and its three Admin roles as its roles
([#3196](https://github.com/epiphany40223/parishkit/issues/3196)):

| Group | `group` | Topics | Rules |
|---|---|---|---|
| Introduction | `intro` | How Stewardship works (`getting-started`), concept topics such as how an answer reaches ParishSoft (`review-work`), and the glossary | `phase: any` |
| The campaign year | `phase` | Before, During and After the campaign, each a guide; and topics for a task that spans pages, such as using the review lists (`review-lists`) or what to do on a bad day (`when-something-goes-wrong`, which is meant to be printed before the campaign) | `phase` is `before`, `during` or `after`. Each phase has one guide, the topic with `steps`, which ends with a `## Common problems {#problems}` section |
| By role | `role` | For Administrators, For Staff, For Ministry leaders | One topic for each role. The role it is for is the one of its `roles` with the fewest rights; `phase: any` |
| Questions | `faq` | Questions (church staff and Ministry leaders) and Questions for IT staff | `phase: any`. Each `##` heading is a question that ends in `?` |
| Page help | `page` | Every topic of one or more Admin pages | `pages` names at least one page |

- **`group` is a required front matter field,** one of `intro`, `phase`,
  `role`, `faq` and `page`. A topic has a non-empty `pages` exactly when
  its group is `page` (as in
  [UI-R-009](../../ui-conventions/spec.md#help-topics)); a topic of any
  group may still link a page in its text. The help centre places topics
  by their group and phase, not by a fixed list of topic names in its
  code; only two keep their names, the glossary (`glossary`) and How
  Stewardship works (`getting-started`), which leads the introduction.
- **A page's section.** A `pages` entry may end in the anchor of one of
  the topic's `##` headings, such as `go_live_confirm#confirm`, for a topic
  of several pages: that page's Help opens the topic there. Without one,
  the page's Help opens the topic at its top.
- **A question** is a `##` heading that ends in `?`, with its anchor,
  perhaps kept to some roles as any section may be. Its answer is at most
  two short paragraphs, about 60 words, and links (`help:`) at
  least one topic section that says more. It never restates that section.
- **Voices.** Each topic keeps one audience and its voice (above), so
  there are two question topics, one for each audience. The introduction,
  the guides and the role topics are written for church staff and
  Ministry leaders, and send IT work to IT topics through Ask IT callouts.
- **An Ask IT callout** is the information notice of the
  [family components](../../ui-conventions/spec.md#family-components),
  titled Ask IT, on a topic's page and in the Help panel. Its title is not a
  heading. The panel's has no icon, since the panel takes every SVG out of
  a topic ([#3428](https://github.com/epiphany40223/parishkit/issues/3428)).
- **Diagrams**
  ([#3016](https://github.com/epiphany40223/parishkit/issues/3016)). A topic
  holds no image or screenshot. It may hold a diagram where one says
  something faster than words: three or more steps in order, or one choice.
  - At most one in a topic, of at most seven steps, with at most one choice
    of two named branches, and at most 25 words a line. The topic's text
    doesn't repeat what the diagram says.
  - Its author writes plain text, a `flow` block (the docstring of
    `parishkit.stewardship.help`), and a malformed one fails the tests. The
    topic's checks of words, links and controls read it too.
  - It is drawn as a named, ordered list of boxes joined by arrows, from the
    family's tokens. The arrows are decoration that no screen reader reads,
    and the branches are told apart by their names, never by colour.

**Cross-links**, as [UI-R-009](../../ui-conventions/spec.md#help-topics)
asks, for Stewardship's topics:

- A page topic ends with `## Related {#related}`, which links at least one
  topic of the first three groups other than the glossary. That is usually
  the step of its phase's guide; a topic of `phase: any` links an
  introduction or role topic.
- In the rules below, a topic links a page topic when it has a `help:`
  link to it, or a `page:` link to one of its pages.
- The topics of the first three groups together link every page topic.
- How Stewardship works links each guide and each role topic.
- Each role topic links each guide its role reads. For Staff
  links every page topic that Staff read, and For Ministry leaders every
  page topic that Ministry leaders read; For Administrators links the
  guides and the first IT topics, System health, Integrations and Users.
- A guide's Common problems section links at least one question or page
  topic section.
- A link counts for a rule only for the readers who may follow it.
- `test_admin_help_topics.py` checks these rules, and that each guide ends
  with its Common problems. The pull request help check
  ([keeping help accurate](#keeping-help-accurate)) is unchanged: a topic
  of the first four groups names no page, so it covers only its `covers`
  and `specs`.

### The help centre

`/admin/help/` (**Help** in the sidebar's foot) and a page for each topic,
`/admin/help/<topic>/`
([#2614](https://github.com/epiphany40223/parishkit/issues/2614)), both
[converted pages](#which-pages-this-governs) from the start, laid out as
the approved [help-centre mockup](prototypes/admin-help-centre.html). The
mockup predates the [topic groups](#help-topic-groups): By role and
Questions use the same family components as the parts it shows.

- **In order:** search, Getting started (the introduction and the campaign
  year), By role, Questions, Page help and Glossary: the groups' order,
  except that the glossary, an introduction topic, comes last as a
  reference part of its own
  ([UI-R-009](../../ui-conventions/spec.md#help-topics)). A
  line of links under the page heading jumps to each part. A part with
  nothing for the reader's role is left out, and so is its link.
- **Getting started** lists the introduction's topics other than the
  glossary, How Stewardship works first, then shows Before, During and After
  the campaign, each listing the sections of its guide. A step may have a line
  about it, and one with an Ask IT callout is marked **IT staff** when the
  callout links an IT topic, or **Ask IT**. Each phase ends with a link to
  its guide's Common problems. The help centre makes a step of every
  headed section of a guide (`_guide` in `help/centre.py`), so it must
  leave Common problems out of the steps, or it shows twice. A phase's
  other topics, such as Using the review lists, follow its guide's steps;
  one whose guide the reader does not read is listed with the
  introduction's topics instead. The campaign's phase
  is marked **You are here** from its state: draft or scheduled is before,
  active is during, closed or archived is after. Any other state (a purge,
  even one Home still counts as closed), or no current campaign, marks none.
- **By role** lists the role topics the reader sees, the reader's own role
  first, each with its sections as steps, as the Ministry leaders' guide
  was shown before the groups. A Ministry leader sees only For Ministry
  leaders.
- **Questions** lists each question the reader sees, under its audience's
  label, linking its answer.
- **Page help** (called Topics before the groups) lists the page topics
  under their audience, with its label, then under the menu
  group of the first of their pages the reader may open. A topic's own page
  has its audience's label, or **For Administrators** when it is a staff topic
  that only Administrators read.
- **The audience filter** (Everyone, Staff and Ministry leaders, IT staff) is
  beside the search for a reader with items of both audiences. It chooses
  among the questions and page topics the page already shows this reader;
  the guides and role topics, written for church staff and Ministry
  leaders, stay. It works with the
  search, and is kept only for the page. The parts keep their height
  and width, so nothing moves; a part the choice leaves empty says so in
  one line, within that height.
- **Glossary** terms say which of the reader's topics use them.
- **A topic's own page** ends with **Linked from**: the topics this reader
  sees that link to it, under the names of the help centre's parts above.
  A link counts as in the [cross-links](#help-topic-groups), for the
  readers who may follow it. The help panel leaves it out (as in
  [UI-R-009](../../ui-conventions/spec.md#help-topics)).
- **A printed topic**, from its own page, leaves out Linked from and the
  panel's frame. Its type is smaller than on the screen, no list entry is
  split between two pages, and no heading is left at the foot of one.
- **Search** runs in the browser on what the page already shows this reader.
  Every word typed, or its singular or plural, must start a word of an item's
  title, summary or text, of a heading over it, or of its guide's summary or
  introduction; a question is an item. The page keeps its height while a
  search is on, so nothing
  moves under the pointer, and a status line whose place is kept says how many
  match. A glossary term's link to a term the search hides ends the search.
- **A topic's link to a page** is greyed out, with the menu's reason, while
  the menu greys that page out
  ([navigation rule 6](../ui-conventions/spec.md#navigation-rules)), on the
  topic's own page and in the help panel alike
  ([#3202](https://github.com/epiphany40223/parishkit/issues/3202)). The
  panel shows the menu's state of the moment it read the topic, as the page
  beside it shows that of its own load.
- **A topic's address is its file name,** and stays. One the reader's role may
  not read is refused as
  [a page the role may not open](../ui-conventions/spec.md#pages-the-role-may-not-open);
  an address with no topic is a missing page.
- It holds no parish data but the campaign's name, so views are not audited.
- **Family components:** the search is the family's search field, the
  audience filter its segmented control, and the phase, audience and step
  marks its badges; the current
  phase's "You are here" badge carries the current-step icon, as Home's
  Getting started does.

When the help centre has its own spec, this section links it instead of
listing the guide and the audiences.

### Keeping help accurate

Help is kept in step with the code in the pull request that changes the
code, as [UI-R-006](../../ui-conventions/spec.md#help-topics) asks, and a
help audit before each campaign backs that up (Administrator, 2026-12-10,
[#3017](https://github.com/epiphany40223/parishkit/issues/3017)). Tests
already fail when a topic names a page, link, anchor or control that is gone.
No test can read prose that describes behaviour, such as "Apply sends the
emails at the next mail window", so:

- **The help check.** On every pull request (skipped, like Stewardship's
  other checks, for a Sync-only change), CI's `help-check` job lists the
  topics that the pull request's own diff covers. The pull request must
  change each of them, or name it in a `Help checked:` line of its
  description. If it does neither, the job fails (advisory: see below). It is a small job of its
  own that no other job waits for, so a missing line never holds back the
  other jobs, and it reports even when validate fails. It reads the
  description when it runs, so rerunning that job after adding the line is
  enough. `tools/ci/pr-ready` prints its verdict and topics. Run it before
  pushing with
  `python -m parishkit.stewardship.help.coverage --body-file <description>`.
- **The `Help checked:` line** is
  `Help checked: <topics> unchanged because <reason>`. Its topics are
  separated by commas, semicolons or spaces, and each may be in backticks or
  followed by `.`, `;` or `:`. The line may be a bulleted or numbered list
  item, quoted, or both; its label may be bold, with the colon inside or
  outside the bold; and case does not matter. The reason must be a real
  one: a placeholder such as `...`, `…` or `<reason>`, or a reason with no
  word in it, does not count. A line inside an HTML comment, which the
  reviewer cannot see, does not count either. A comment is one whose `<!--`
  starts a line, after optional spaces, and it runs to its `-->`, or to the
  end of the description when it has none; an `<!--` later in a line is
  shown as text.
- **What a topic covers:** its pages' view modules, the templates those name,
  the templates those templates name, and the page scripts those templates
  load. A file that more than five topics' pages draw is shared UI and covers
  none of them. Style sheets are not followed: they set how pages look,
  which help seldom describes, and each serves a whole section. Pages that
  one address serves, such as the integration settings pages, share their
  files, so a change to one asks for each of their topics. A topic also
  covers the paths in its optional `covers` front matter, for behaviour that
  no page file shows, such as a job, a template whose name a view builds or
  that a module it imports names, a template that a template tag draws, or a
  shared part that the topic describes. A test fails for a template that no
  Admin page draws and no topic covers, unless it is listed as no topic's
  (Family and public pages, sign-in and error pages, and shared parts; the
  setup wizard's templates are the Set up Stewardship topic's, by its
  `covers`). The `stewardship.help` package's docstring gives the
  format.
- **Spec links.** A topic stays task-focused and never restates a spec. Where
  it sums up a rule, its optional `specs` front matter names the governing
  Stewardship spec section, and a change to that section's lines counts as a
  change the topic covers.
- **Reviewer duty.** The independent review of each pull request reads the
  topics the check lists, and checks that they still say what the code does.
- **Stale help noticed in passing.** Whoever notices help that no longer
  matches the code, outside the change at hand (an author, a reviewer, the
  help check's list, or a user), files a `stewardship` issue naming the
  topic, what it says and what is now true, rather than leaving it for the
  next audit (Administrator, 2026-12-11). The help check stays advisory: it
  reports, but it is not a required check, so it never blocks a merge.
- **The help audit is a backstop, not the plan.** Run the
  [help audit](../../../guides/stewardship-help-audit.md) before each
  campaign and after each batch of UI revamp work. It is run when needed,
  with no schedule to keep. It files one issue for each mismatch that a
  second read confirms, with suggested wording.
- **Guards grow.** When the audit finds a kind of drift that a test could
  catch, such as a number or limit quoted in help that lives in
  configuration, add a guard for that kind rather than relying on the audit
  again.

### Retiring About this page

The Admin portal's "About this page" panels went, page by page, once each
page's topic said what its panel said (Administrator, 2026-12-14,
[#3196](https://github.com/epiphany40223/parishkit/issues/3196);
[UI-R-005](../../ui-conventions/spec.md#pages-and-navigation)), after the
Help control and panel came to Admin pages (part of
[#2420](https://github.com/epiphany40223/parishkit/issues/2420), on the
shared panel of
[#2616](https://github.com/epiphany40223/parishkit/issues/2616)). This
section records how; no page has a panel now.

- **In batches,** each a pull request of related pages with the
  Administrator's look on a local deployment, Staff and Ministry leader
  pages first. For each page, its batch moved into a topic everything in
  the panel that was still true and that a reader needs (the page's topic,
  or a question, a guide or the glossary when other pages say it too),
  left out what was out of date or only repeated the page, kept on the
  page what is data or a caution, as
  [page help](../ui-conventions/spec.md#page-help) asks, gave the page its
  Help control, and pointed the page's feature spec lines at its topic.
  Each pull request's description held a ledger of where each point of
  each panel went, which its independent review checked.
- **Then the panel's code went,** in one pull request after the last
  panel: the `aboutpage` template tag and its tests, the script in
  `ui-v1.js` that remembered an open panel, the panel's rules in
  `stewardship-parts.css`, and the checks that a page draws none. The
  keys that script left in browsers are not cleared: they are small and
  nothing reads them.
- **No panel comes back.** `test_admin_help_guards.py` fails for any
  template that uses the old tag or draws the panel's markup (its
  `about-page` class). Django would refuse the tag only in a template it
  loads, and neither a tag brought back nor markup written by hand.
- **The setup wizard and the restore review** stand outside the page
  registry, so no topic names them in its `pages`; `help/control.py` gives
  their topics instead (Administrator, 2026-12-14). The "Set up
  Stewardship" topic, for IT staff, has a section for each wizard step,
  named for the step's key and headed by its label, and one for Finishing
  setup; Held emails has a "Restore review" section. That section is in
  Held emails' own plain voice, not the IT voice the 2026-12-14 decision
  named, since a topic keeps one voice ([Voices](#help-topic-groups)); its
  one IT step is an Ask IT callout. Each page's Help control opens its own
  section, for an Administrator only. While setup or a review closes the
  portal, the access gate lets an Administrator read that one topic, as a
  page and as the panel's read, since topics hold no parish data. The help
  centre and every other topic stay closed, so the sidebar draws no Help,
  the panel no All help topics, and the topic page no Help in its trail
  and no Linked from; the topic's links to other Admin pages and topics
  are drawn as their plain words. The help check counts the setup
  wizard's templates as the setup topic's
  ([keeping help accurate](#keeping-help-accurate)), and
  `restore-review.html` as Held emails'.

### Decisions of 2026-12-14

The Administrator approved the whole help proposal on 2026-12-14
([#3196](https://github.com/epiphany40223/parishkit/issues/3196)), with the
recommended answer to each question:

- The setup wizard and the restore review get topics and a Help control,
  readable during setup and restore (above).
- The audience filter sits beside the search and filters the Questions and
  Page help parts; the guides and role topics stay.
- The help centre's parts are named Getting started, By role, Questions,
  Page help and Glossary.
- "Linked from" shows on a topic's own page.
- Each concept topic (practising in Testing mode, how campaign mail works,
  Families, codes and links) is written with the first batch that links to
  it, not all up front.
- Every rule once marked proposed in this section and in
  [UI-R-009](../../ui-conventions/spec.md#help-topics) stands.

## Size of Family pages

Family and public pages use the family's comfortable size
([UI-V-004](../../ui-conventions/spec.md#density)). Admin pages use the
standard size, except inside What Families will see on
[Share options](../admin-portal/spec.md#campaign-configuration), which shows
part of a Family page
([#2995](https://github.com/epiphany40223/parishkit/issues/2995)).

## Colour scheme of Family pages

Family and public pages follow the device's light or dark scheme, with no
switch (an [exception](#exceptions) to UI-V-001 to UI-V-003;
[#2754](https://github.com/epiphany40223/parishkit/issues/2754)). An
Appearance choice saved for the Admin portal in the same browser never
reaches them.

- Colours come from the family tokens and Stewardship's accent, so both
  schemes meet the [family contrast](../../ui-conventions/spec.md#accessibility)
  minimums. A browser without `light-dark()` gets the light scheme from
  `fallback-light.css` and the accent's own light values.
- The parish's logo and any image in the parish's own content were drawn
  for light pages and emails. In dark, a light plate sits behind their
  transparent parts, as behind the Admin shell's logo, and adds no size.
- A printed Family page is light, and
  [whole](../../ui-conventions/spec.md#pages-and-navigation) (UI-R-026).
  Review's closed details are printed open.

## Weight of Family pages

Families often use an older phone on a slow connection, so each Family
page's own stylesheets and scripts, counted in the bytes that ship, stay
within a budget, and none is the classic Admin sheet or script (`ui-v1.*`).
The form weighed 293 KB when the dark scheme shipped, against 962 KB before
the revamp. `test_family_page_weight.py` checks the budgets. Raising one is
a reviewed decision that names what grew.

The bytes that ship are not the source: `collect-static` empties every
whole-line comment in the first-party scripts and stylesheets
([production ingress](../operations/spec.md#production-ingress-and-tls),
[#3109](https://github.com/epiphany40223/parishkit/issues/3109)), and the
test weighs files through the same function. Comments cost a phone nothing
once they are not sent, so a change never shortens a comment to fit a
budget; the code stays commented for its maintainers. The budgets count raw
shipped bytes, because what a phone parses is the cost they bound, and a
comment that ships costs almost nothing to parse while it fills a raw
budget all the same: on 2026-12-11 the form's 310 KB of source shipped as
212 KB. Source bytes have no budget. The budgets are about 10 percent over
the shipped weights measured then, counting the Family changes open that
day ([#3102](https://github.com/epiphany40223/parishkit/pull/3102) and
[#3108](https://github.com/epiphany40223/parishkit/pull/3108)): 240 KB for
the Family form (its steps, Review and the thank-you page are one document;
212 KB, of which `family-v1.js` is 150 KB, and 218 KB with those changes)
and 29 KB for any other page (26 KB). Every script and stylesheet a Family
page links must strip: one the rule ships whole fails the test by name.

Phones download these files gzip-compressed
([production ingress](../operations/spec.md#production-ingress-and-tls),
[#3095](https://github.com/epiphany40223/parishkit/issues/3095)), so what
they transfer is far less than the raw weight. The raw budgets above stay
the binding ones. The same test also checks each page's compressed weight,
counted as Caddy sends it, against a second budget. For any other page than
the Family form it is about 10 percent over the shipped weight measured with
them: 9.7 KB (8.8 KB). For the form it is 66 KB, about 2.4 percent over the
64.4 KB it shipped on 2026-12-29
([#4229](https://github.com/epiphany40223/parishkit/issues/4229)). The
compressed budgets are a backstop against losing compression: a file sent
without its copy, or content that compresses far worse. Counting gzip bytes
as the binding budget was rejected
([#2754](https://github.com/epiphany40223/parishkit/issues/2754)): raw growth
is what a reviewer sees in the diff, and prose compresses worse than code,
so a gzip budget would tax comments more per byte, not less.

## Prototypes

The mockups the Administrator approved on 2026-12-03
([#2420](https://github.com/epiphany40223/parishkit/issues/2420),
[#2582](https://github.com/epiphany40223/parishkit/issues/2582)) are kept as
static pages under [prototypes/](prototypes/) and are part of this spec
([#2617](https://github.com/epiphany40223/parishkit/issues/2617)). They use
synthetic data only. Where a prototype and a rule disagree, the rule wins.

To view them, serve the specs folder and open
`http://127.0.0.1:8437/stewardship/ui/prototypes/`:

```sh
python -m http.server --bind 127.0.0.1 -d docs/specs 8437
```

The folder above is served because the pages link the family layer
(`parishkit.css`, `parishkit.js`, `theme.js`, the icon sprite and the sample
logo) from its one reference copy, in
[Sync's prototypes](../../sync/ui/prototypes/index.html). From
[#2604](https://github.com/epiphany40223/parishkit/pull/2604) the products
load that layer from shared code, and a test keeps the two `parishkit.css`
files equal. Stewardship never keeps a copy.

| Page | Shows | Decisions it carries |
|---|---|---|
| [A Member page](prototypes/family-member.html) | The Family shell; the card with All correct and Change details; details grouped into Name, About, Contact and Ministries; field errors; native dialogs | [#2582](https://github.com/epiphany40223/parishkit/issues/2582): the direction; the one reserved line and following the device ([exceptions](#exceptions)). [#2420](https://github.com/epiphany40223/parishkit/issues/2420): the comfortable size; the notice icon beside its text; Ministry choices stay when All correct is chosen; edits made before it are kept |
| [Wrong Family code](prototypes/family-code-refused.html) | The parish's logo and name, trying again in place, the parish contact; works without script | [#2582](https://github.com/epiphany40223/parishkit/issues/2582): branding on every page |
| [Ministry requests with Help](prototypes/admin-page-help.html) | The Admin shell and compact heading line; the Help panel, a section's help and an "i" toggletip; an Ask IT callout; labelled row decisions | [#2420](https://github.com/epiphany40223/parishkit/issues/2420): labelled decisions ([exception](#exceptions)); keyboard focus that lands under the panel closes it. [#2599](https://github.com/epiphany40223/parishkit/issues/2599): the Help control and panel ([UI-R-006](../../ui-conventions/spec.md#help-topics)); the shared toggletip |
| [Help centre](prototypes/admin-help-centre.html) | Getting started by campaign phase; topics for two audiences, with a filter; the Ministry leaders' list; a glossary | [#2420](https://github.com/epiphany40223/parishkit/issues/2420): two audiences, two voices; the guide by campaign phase |
| [Navigation sketch](prototypes/admin-nav.html) | The 40 menu entries of 2026-12-03 beside 23 proposed ones, and one hub with section navigation | The direction only; names and groups are settled when the menu changes |

What is in `static/`:

- **The design:** `stewardship.css` (the accent), the two shells,
  `stewardship-icons.svg` and `components/`. Only the prototypes have that
  sprite. One of its icons, Help, has joined the shared sprite; the shipped
  pages draw the others they need inline, from `components/action-icon.html`
  and its like.
- **Approved for the family, and shipped in it since:** `comfortable.css`,
  whose values the shared layer's own sheet of that name has
  ([#2607](https://github.com/epiphany40223/parishkit/issues/2607)), and
  `family-additions.css`, whose rules the reference copy now has. The pages
  still link both; a change is made in the shared layer.
- **Never the design:** `proto.css` and `proto.js`, the mockups' demo
  controls. The pages hold no demo markup; `proto.js` adds it.

Where the shipped code still differs, and why. A row goes when the code that
closes it ships, as the rows for the field errors, the wrong-code page, the
Admin shell, the help centre and the labelled decisions have:

| Prototype | Shipped today | Why |
|---|---|---|
| About 23 menu entries, with hubs | 40 entries | Regrouped last, now that the Admin pages are converted ([#2420](https://github.com/epiphany40223/parishkit/issues/2420)) |

The help centre's topics describe today's pages, so their words differ from
the mockup's sample text.

**The prototypes do not draw:** a Help panel remembered per browser or
topics read from the server
([UI-R-006](../../ui-conventions/spec.md#help-topics)); Appearance being
kept; or the card showing edited values marked Updated once All correct is
chosen (decided 2026-12-03,
[#2420](https://github.com/epiphany40223/parishkit/issues/2420)); or the
card's status naming Ministry participation before Next on a page that has
it, where the prototype says Next at once
([Existing Member census](../parishioner-portal/spec.md#existing-member-census),
[#2997](https://github.com/epiphany40223/parishkit/issues/2997)); or
Ministry participation as a second summary card with its choices behind
Change details, where the prototype always shows them, with a
leader-contact notice the form no longer has
([Ministry stewardship](../parishioner-portal/spec.md#ministry-stewardship),
[#2998](https://github.com/epiphany40223/parishkit/issues/2998)), and with the
"cannot participate" box below the choices instead of straight after the
card's heading
([Cannot participate in ministries](../parishioner-portal/spec.md#cannot-participate-in-ministries),
[#3459](https://github.com/epiphany40223/parishkit/issues/3459)); or
a card without an answer stopping Next, with its message
([Answering each card](../parishioner-portal/spec.md#answering-each-card),
[#3319](https://github.com/epiphany40223/parishkit/issues/3319)).

**Decided (Administrator, 2026-12-05):** what closes a toggletip. For
toggletip behaviour the Impeccable guidance is followed where it has an
opinion, and Stewardship's existing behaviour is kept otherwise; it has no
opinion here. A press that begins and ends on an open note closes it unless
text is being selected, and focus moving on leaves it open. Escape and a press
outside close it. The prototype's behaviour (a press on the note, or focus
moving on, leaves it open) and the shared toggletip's earlier one (focus
moving on closes it) are therefore not the rule. The decision
is recorded in
[a comment on #2610](https://github.com/epiphany40223/parishkit/issues/2610#issuecomment-7447205804);
the rule is Stewardship's
[page help](../ui-conventions/spec.md#page-help) rule, and the shared
toggletip ([#2610](https://github.com/epiphany40223/parishkit/issues/2610),
[family components](../../ui-conventions/spec.md#family-components)) has
followed it since
[#2727](https://github.com/epiphany40223/parishkit/issues/2727).
Stewardship runs that shared code, and no copy of its own, since
[#2728](https://github.com/epiphany40223/parishkit/issues/2728).

[PRODUCT.md](PRODUCT.md) and [DESIGN.md](DESIGN.md) are the context files of
the Impeccable design tool. They only point into the specs; a change is made
in the spec and the pointer follows.

## Where each rule lives now

On a converted page, the ParishKit rule governs the subject of each
[UX conventions](../ui-conventions/spec.md) section below and wins wherever
the two conflict, unless an [exception](#exceptions) is recorded. For each
section:

- **Gives way** names the parts that no longer apply on a converted page. A
  section's look and layout, and the stylesheet that draws them, always give
  way, unless "Stays" names them.
- **Stays:** everything else in the section stays in force on classic and
  converted pages alike, alongside the ParishKit rule, as one of
  [Stewardship's own rules](#stewardships-own-rules). The column names only
  the parts most easily missed.

When the last page converts, a section keeps only what stays, with a link to
the ParishKit rule.

| UX conventions section | ParishKit rule | Gives way | Stays |
|---|---|---|---|
| [JavaScript requirement](../ui-conventions/spec.md#javascript-requirement) | UI-R-001 | Nothing | All of it, on Admin pages |
| [Navigation rules](../ui-conventions/spec.md#navigation-rules), [unavailable menu pages](../ui-conventions/spec.md#unavailable-menu-pages), [error page ways on](../ui-conventions/spec.md#error-page-ways-on), [not-found pages](../ui-conventions/spec.md#not-found-pages) | UI-R-002, UI-R-003, UI-R-013, UI-R-020 | Nothing | The numbered navigation rules, and what each refusal page says |
| [Page help](../ui-conventions/spec.md#page-help) | UI-R-005, UI-R-006, UI-R-009 | The pages' old panels, which [help](#help) topics replaced ([retiring About this page](#retiring-about-this-page)); the toggletip's look (its behaviour and markup are the [shared toggletip](../../ui-conventions/spec.md#family-components)'s on every page, [#2728](https://github.com/epiphany40223/parishkit/issues/2728)) | Data first, visible cautions, Filters panels, the first-data target, field rows, the one-help-line detail, a floating note that moves nothing |
| [In-place controls](../ui-conventions/spec.md#in-place-controls), [no layout shift](../ui-conventions/spec.md#no-layout-shift), [pages that update themselves](../ui-conventions/spec.md#pages-that-update-themselves) | UI-R-010, UI-R-011, UI-R-012 | Nothing | Their detail, with the [exceptions](#exceptions) |
| [Prerequisite gates](../ui-conventions/spec.md#prerequisite-gates), [conditional fields](../ui-conventions/spec.md#conditional-fields), [field errors](../ui-conventions/spec.md#field-errors-and-live-checks) | UI-R-013, UI-R-014, UI-R-015 | The error style, for the family's | Their behaviour; [exceptions](#exceptions) |
| [Review, Apply and Change status](../ui-conventions/spec.md#review-apply-and-change-status), [review dialog](../ui-conventions/spec.md#review-dialog) | UI-R-016 leaves this to the product | Nothing | Both sections |
| [Secret fields](../ui-conventions/spec.md#secret-fields) | UI-R-017, UI-S-004 | Nothing | Its detail; one [exception](#exceptions) |
| [Dates and times](../ui-conventions/spec.md#dates-and-times) | UI-R-018 | Nothing | Its detail, with the [exceptions](#exceptions) |
| [Button emphasis](../ui-conventions/spec.md#button-emphasis), [button labels](../ui-conventions/spec.md#button-labels) | UI-R-020, UI-R-021 | "Green", for the accent | Their wording and placement rules |
| [Status indicators](../ui-conventions/spec.md#status-indicators), [working spinner](../ui-conventions/spec.md#working-spinner) | UI-R-022, UI-R-023, UI-R-024 | The icons and badges, for the family's; on every page, classic too, the look of each caution about what cannot be undone, for the family's irreversible caution | The states and their words; each caution's words |
| [Table fit](../ui-conventions/spec.md#table-fit-and-row-height), [empty tables](../ui-conventions/spec.md#empty-tables-and-lists), [row actions](../ui-conventions/spec.md#row-actions-and-confirmation) | UI-R-030, UI-R-031, UI-R-032, UI-R-033 | Icons for review decisions ([exception](#exceptions)) | Their other detail |
| [Wizards](../ui-conventions/spec.md#wizards), [stepper button row](../ui-conventions/spec.md#stepper-button-row) | UI-R-040 | Centred actions: Back is at the left and the primary button at the right | The other numbered rules |
| [Accessibility](../ui-conventions/spec.md#accessibility-and-client-behavior), [shared visual style](../ui-conventions/spec.md#shared-visual-style), [colour scheme](../ui-conventions/spec.md#colour-scheme) | UI-A-001 to UI-A-007, UI-R-025, the visual foundation, UI-V-001 to UI-V-003 | The type, colours and focus ring of pages, for the family's | Error pages, refusals (the refusal levels' pages that stand apart and status panels' notices) and drag equivalents; emails, print, files and charts; the Appearance [exception](#exceptions) |
| [Tabs](../ui-conventions/spec.md#tabs), [disclosures](../ui-conventions/spec.md#disclosures) | The family's [tabs](../../ui-conventions/spec.md#family-components); none for disclosures | Their look | Their behaviour |

### Stewardship's own rules

Every section of the UX conventions, or part of one, that the table above
does not list as giving way and the
[dropped list](#dropped-on-converted-pages) does not name is Stewardship's
own, in force on classic and converted pages. These rules live in the UX
conventions, and stay there after the last page converts; a converted page
draws them as the product's
[own components](../../ui-conventions/spec.md#the-product-layer-contract).

Where they disagree on a converted page, the ParishKit rule wins over this
spec, this spec over the UX conventions, and the UX conventions over a
feature spec. An exception recorded below wins over the rule it departs
from.

Among the sections the table above does not list:

- **Language and devices:**
  [language](../ui-conventions/spec.md#language-and-localization),
  [devices and browsers](../ui-conventions/spec.md#devices-and-browsers).
- **Values and names:**
  [organization names](../ui-conventions/spec.md#parishsoft-organization-names),
  [numbers and money](../ui-conventions/spec.md#numbers-and-money),
  [date format](../ui-conventions/spec.md#date-format),
  [time entry](../ui-conventions/spec.md#time-entry),
  [Family and Member names](../ui-conventions/spec.md#family-and-member-names),
  [no longer in ParishSoft](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft),
  [people who acted](../ui-conventions/spec.md#admin-users-who-acted).
- **Wording:** every terminology section,
  [capitalization](../ui-conventions/spec.md#capitalization),
  [retired words](../ui-conventions/spec.md#retired-words).
- **Controls:** [step bars](../ui-conventions/spec.md#step-bars),
  [binary choices](../ui-conventions/spec.md#binary-choices),
  [Clear filters](../ui-conventions/spec.md#clear-filters),
  [Basic and Advanced modes](../ui-conventions/spec.md#basic-and-advanced-modes),
  [choices that fill a form](../ui-conventions/spec.md#choices-that-fill-a-form),
  [image previews](../ui-conventions/spec.md#image-previews),
  [decision toggles](../ui-conventions/spec.md#decision-toggles).
- **Pages:** [overview pages](../ui-conventions/spec.md#overview-pages),
  [stat tiles](../ui-conventions/spec.md#stat-tiles),
  [report population](../ui-conventions/spec.md#population-of-report-figures),
  [stage boxes](../ui-conventions/spec.md#stage-boxes),
  [schedules](../ui-conventions/spec.md#schedules) and
  [their previews](../ui-conventions/spec.md#schedule-previews),
  [charts](../ui-conventions/spec.md#charts),
  [site footer](../ui-conventions/spec.md#site-footer),
  [pages the role may not open](../ui-conventions/spec.md#pages-the-role-may-not-open),
  [legacy URLs](../ui-conventions/spec.md#addresses-and-legacy-urls),
  [single campaign](../ui-conventions/spec.md#single-campaign).
- **Tables and files:**
  [Admin tables](../ui-conventions/spec.md#admin-tables),
  [new pages and in-page panes](../ui-conventions/spec.md#new-pages-and-in-page-panes),
  [review work tables](../ui-conventions/spec.md#review-work-tables),
  [short labels](../ui-conventions/spec.md#short-labels-in-tables),
  [column](../ui-conventions/spec.md#table-column-order) and
  [row order](../ui-conventions/spec.md#default-row-order),
  [downloaded files](../ui-conventions/spec.md#downloaded-files),
  [downloads in place](../ui-conventions/spec.md#downloads-happen-in-place),
  [point-in-time downloads](../ui-conventions/spec.md#point-in-time-downloads).
- **[No Technical details panes](../ui-conventions/spec.md#no-technical-details-panes)**,
  which is stricter than UI-R-005, as a product may be.
- **[Family portal](../ui-conventions/spec.md#family-portal)**, except what
  is dropped below.

None of these is promoted to the ParishKit conventions now; each is
[added there](../../ui-conventions/spec.md#not-carried-over) when a second
product first needs it.

### Dropped on converted pages

- The gold stripe, serif headings, amber focus ring and side-stripe notices.
- The Family portal's light-only rule and its own spacing.
- `window.confirm` in the Family form.

## Exceptions

Stewardship departs from these general rules. Each has the Administrator's
decision of 2026-12-03 on
[#2420](https://github.com/epiphany40223/parishkit/issues/2420), unless its
row names another. An exception that a UX conventions section already
records with its decision stays in force on converted pages, whether or not
it has a row here.

| Departs from | Exception | Reason | Decision |
|---|---|---|---|
| [UI-R-032](../../ui-conventions/spec.md#tables) | Review decisions (Accept, Edit, Ignore) are labelled buttons, not icon buttons; each is still named for its row. [Labelled decisions](#labelled-decisions) says how they are drawn | As icons they needed a paragraph of help | Approved with the mockups, 2026-12-03 ([#2420](https://github.com/epiphany40223/parishkit/issues/2420)) |
| [UI-R-015](../../ui-conventions/spec.md#controls-and-saving) | In the Family form, a Member's field has one reserved line for its error or its status (Updated, not available, awaiting review) | Nothing moves as either appears, and each field takes one line less | Updated approved with the mockups, 2026-12-03 ([#2582](https://github.com/epiphany40223/parishkit/issues/2582)); the Not available and awaiting-review lines approved, 2026-12-05 ([#2677](https://github.com/epiphany40223/parishkit/pull/2677)); built in [#2668](https://github.com/epiphany40223/parishkit/issues/2668) |
| [UI-R-004](../../ui-conventions/spec.md#pages-and-navigation) | The Family form puts an out-of-date Submit onto the current form and accepts it ([last Submit wins](../data/spec.md#last-submit-wins)). Where it still refuses one, the Family's edits are not kept: the page shows the current form under a message that says nothing was saved, why, and to fill in the form again ([review and submission](../parishioner-portal/spec.md#review-and-submission)) | A Family's last page is its answer; the refusals left are rare, and keeping refused answers would need a page that holds them | Last Submit wins, 2026-12-18 ([#3371](https://github.com/epiphany40223/parishkit/issues/3371)); refused answers not kept, 2026-12-20 ([#3464](https://github.com/epiphany40223/parishkit/issues/3464)) |
| [UI-R-015](../../ui-conventions/spec.md#controls-and-saving) | When Next or Review stops in the Family form, no summary lists the errors. Every refused field on the page shows its own, focus goes to the first, and a screen reader hears how many are left. A refusal by the server still has its summary | A step is short and the first wrong field gets the focus; a summary that comes and goes would move the page, or cover it from the button row; and [each problem is reported once](../parishioner-portal/spec.md#form-state-and-navigation) | Built in [#3097](https://github.com/epiphany40223/parishkit/issues/3097); settled, 2026-12-26 ([#3792](https://github.com/epiphany40223/parishkit/issues/3792)) |
| [UI-R-001](../../ui-conventions/spec.md#pages-and-navigation) | Family sign-in and status pages work without script; the Family form shows a notice | Families use whatever device they have, and an emailed link cannot be re-sent | Existing rule ([Family portal](../ui-conventions/spec.md#family-portal)) |
| [UI-V-001 to UI-V-003](../../ui-conventions/spec.md#appearance) | Family pages follow the device's [colour scheme](#colour-scheme-of-family-pages), with no switch | A Family has no account to keep a choice | Approved with the mockups, 2026-12-03 ([#2582](https://github.com/epiphany40223/parishkit/issues/2582)); built in [#2754](https://github.com/epiphany40223/parishkit/issues/2754) |
| [UI-V-002, UI-V-003](../../ui-conventions/spec.md#appearance) | The Admin portal's Appearance choice is kept per browser, as in [colour scheme](../ui-conventions/spec.md#colour-scheme) | Keeping it on the account needs a schema change | Kept for now, 2026-12-03 ([#2420](https://github.com/epiphany40223/parishkit/issues/2420)) |
| [UI-R-018](../../ui-conventions/spec.md#controls-and-saving) | Stewardship keeps its parish [date format](../ui-conventions/spec.md#date-format) and typed [time boxes](../ui-conventions/spec.md#time-entry) | Shipped, parish-chosen settings | Kept, 2026-12-03 ([#2420](https://github.com/epiphany40223/parishkit/issues/2420)) |
| [Icons](../../ui-conventions/spec.md#icons) | The 13 icons the mockups add stay in a Stewardship sprite, beside the family's one ([where it is](#prototypes)) | Adding them to the shared sprite needs Sync's agreement | Kept in Stewardship for now, 2026-12-03 ([#2420](https://github.com/epiphany40223/parishkit/issues/2420)); some may join the shared sprite later |
| [UI-R-010 and UI-R-012](../../ui-conventions/spec.md#controls-and-saving), [UI-R-030 to UI-R-033](../../ui-conventions/spec.md#tables) | These do not bind the Family portal, except that its confirmations use a native dialog ([dropped](#dropped-on-converted-pages)) | They are Admin conventions; pages that work without script cannot act in place | Existing rule ([Family portal](../ui-conventions/spec.md#family-portal)) |
| [UI-R-018](../../ui-conventions/spec.md#controls-and-saving) | The ParishSoft refresh times are shown and entered in the refresh schedule's own time zone | The parish's own clock decides when each refresh runs | Existing exception, permanent ([dates and times](../ui-conventions/spec.md#dates-and-times)) |
| [UI-R-018](../../ui-conventions/spec.md#controls-and-saving) | Where the settings can't be changed there, [Updates](../admin-portal/spec.md#updates) lists the update window's day and hours in the time zone they were saved in, and names it, even UTC; the reader's own hours are beside them where the two differ | The window is a rule for the server's day, not a moment: its weekday, and its hours across a change of clocks, hold only in that zone | *Proposed*, 2026-12-27 ([#3214](https://github.com/epiphany40223/parishkit/issues/3214)) |
| [UI-R-011](../../ui-conventions/spec.md#controls-and-saving) | Paging a mail message's attempt history may move what follows it; the line under a review row's stage has no reserved space | The page's reading order; row height | Existing exceptions, 2026-10-11 ([#1015](https://github.com/epiphany40223/parishkit/issues/1015)) and 2026-10-21 ([#1905](https://github.com/epiphany40223/parishkit/pull/1905)), in [no layout shift](../ui-conventions/spec.md#no-layout-shift) |
| [UI-R-024](../../ui-conventions/spec.md#buttons-and-status) | In the [review of a new or changed user](../admin-portal/spec.md#new-and-edit-user), the notes that the change makes somebody an Administrator, or lets somebody see Family pledges, are the warning notice with its icon, though the change can be undone. They are not drawn by the irreversible caution's partial | They warn of wide access | Approved by the Administrator, 2026-12-24 ([#3806](https://github.com/epiphany40223/parishkit/issues/3806)) |
| [UI-R-005](../../ui-conventions/spec.md#pages-and-navigation) | A share method's short label in a table carries its full label as a bare `title`, which is also its accessible name | A toggletip on every chip would add a control per method for little gain | Existing exception, 2026-10-25 ([#2198](https://github.com/epiphany40223/parishkit/issues/2198)), in [short labels](../ui-conventions/spec.md#short-labels-in-tables) |
| [UI-R-017](../../ui-conventions/spec.md#controls-and-saving) | A multi-line secret (the service-account key) is a visible text area ([secret fields](../ui-conventions/spec.md#secret-fields)) | Browsers cannot mask a text area in a standard way | Existing exception, kept 2026-12-03 ([#2599](https://github.com/epiphany40223/parishkit/issues/2599)) |
| [Family components](../../ui-conventions/spec.md#family-components) (Notices: at most one action) | The Admin shell's critical-problems notice (`#critical-events`) keeps two buttons, View these events in System logs and Acknowledge, each problem's link to its System health tile, and its help line; its general System health link shows only when a listed problem links no tile of its own ([admin portal](../admin-portal/spec.md#navigation-and-home)) | Both buttons act on the same list of events, and each is needed where the Administrator first sees it | Approved, 2026-12-05 ([#2678](https://github.com/epiphany40223/parishkit/pull/2678), [#2663](https://github.com/epiphany40223/parishkit/issues/2663)) |
| [Tokens](../../ui-conventions/spec.md#tokens) (type sizes from tokens only), [UI-V-004](../../ui-conventions/spec.md#density) (Admin pages keep the standard size) | The parish's name on a sign-in card is 19 px on both the Family and the Admin card, one literal size in `stewardship-brand.css`: the comfortable size's `--text-lg`, which the Admin card's standard size has no token for | The parish's name reads the same on both sign-in cards | Approved, 2026-12-13 ([#3153](https://github.com/epiphany40223/parishkit/issues/3153)) |
| [UI-R-014](../../ui-conventions/spec.md#controls-and-saving) | The hidden Advanced panel of an editor with [Basic and Advanced modes](../ui-conventions/spec.md#basic-and-advanced-modes) is still sent | Its fields carry the configuration the server validates | Existing exception, kept 2026-12-03 ([#2599](https://github.com/epiphany40223/parishkit/issues/2599)) |
| [UI-R-027](../../ui-conventions/spec.md#controls-and-saving) | [Create the campaign](../admin-portal/spec.md#create-the-campaign), started fresh, gets its typing back after Back where the browser does that | By far the longest form, filled in once, with nothing saved to start again from. Filled in from last year's starting file it has the mark, since Back would put the fresh form's fields over the file's ([#4465](https://github.com/epiphany40223/parishkit/issues/4465)) | *Proposed*, 2026-12-31 ([#4468](https://github.com/epiphany40223/parishkit/issues/4468)) |

### Labelled decisions

The review worklists, the
[Family hub](../admin-portal/spec.md#hub-row-actions) and the review
wizard draw their
[decision toggles](../ui-conventions/spec.md#decision-toggles) as
labelled small buttons, the icon beside the word, the same everywhere
([#2767](https://github.com/epiphany40223/parishkit/issues/2767),
[#2768](https://github.com/epiphany40223/parishkit/issues/2768); the hub's,
[#3792](https://github.com/epiphany40223/parishkit/issues/3792)). Their
behaviour, names, tips and dialogs are the decision toggles' own.

- **One word at every state.** Accept, Edit, Ignore, Withdraw, Handled,
  and Entered for Entered by hand, whose full name stays in its accessible
  name and tip and on the bulk bar. A census New Member's Member DUID
  correction is Fix DUID (Add DUID when the mark names none). A New
  Member's row keeps the room for the wider of the two before it is marked,
  so gaining the button never widens the Actions column
  ([#3262](https://github.com/epiphany40223/parishkit/issues/3262)).
  Only the colours change with a decision: the
  decision or mark in force is filled (accepted and marked in the accent,
  Ignored in the muted ink), so nothing moves. The accessible name holds
  the word: where a state's own words lack it, the word leads them
  ("Accept: Already in ParishSoft; select to send Pat back to review").
- **Two to a line** in the Actions cell, which keeps the column narrow. A
  row of three or four decisions takes two lines of buttons, so a row of
  one line, as in a review wizard section (drawn with the Family hub's
  tables), is taller than with icons. Where the table's box is between the
  card layout's 57rem and 62rem (about a 1,280 px window beside the menu)
  the words alone are drawn, so the widest table keeps its table layout.
  A New Member's "Adding this Member:" line, outside the tables, takes
  them one to a line where two no longer fit it, measured in the line's
  own text size, so larger text on a phone never runs them past the
  screen's edge (WCAG 1.4.4, 1.4.10;
  [#3435](https://github.com/epiphany40223/parishkit/issues/3435)).
- **Cards.** In the
  [card layout](../ui-conventions/spec.md#review-work-tables) the decisions
  take the line under the row's name, which keeps its selection box
  beside it, so a decision that adds a line further down never moves them.
