# ParishKit admin automation

How agents, scripts and people reach a ParishKit product's admin pages
without a browser
([#2777](https://github.com/epiphany40223/parishkit/issues/2777)). The
rules are product-neutral: each product's specs say how it meets them and
link here rather than restating them.

**Status: proposed.** The Administrator decided this approach on
2026-12-06 (recorded on #2777) for every ParishKit product. This text
awaits the Administrator's review, and the Sync PM's review of the
shared parts and of this spec, on
[#2778](https://github.com/epiphany40223/parishkit/issues/2778). The
Sync PM's reviews are addressed here, and the Administrator approved the
spec and decided its two open points on 2026-12-06
([decided points](#decided-points)).

## Scope and precedence

- **Governs** the actions a person takes on a ParishKit product's admin
  pages, and the state those pages show, when they are reached from a
  command line instead of a browser: Stewardship's Admin portal, Sync's
  admin pages and every new product's.
- **Does not govern host tools.** A host tool works without a signed-in
  admin session: a break-glass recovery or a host-level job. Host tools
  are outside these rules and keep their own specs:
  - Sync's installer, host command and updater
    ([host tooling](../sync/host-tooling/spec.md),
    [#2225](https://github.com/epiphany40223/parishkit/issues/2225)), and
    its in-image host commands `recover`, `setup`, `create-key`,
    `rotate-key`, `delete-key` and the legacy YAML import;
  - Stewardship's operator scripts (`tools/stewardship-ops/*`), its
    upgrade and backup tools and its offline operator commands
    ([existing operator commands](../stewardship/admin-automation/spec.md#existing-operator-commands));
  - the per-tool commands under `scripts/`.

  A host tool is not a "twin" ([AUTO-R-001](#one-interface)), even where
  it does what an admin page does (as Sync's `recover add` and
  `recover reset-binding` do what Settings > Administrators does), because
  it exists for when no one can sign in.
  [Process safety](../process-safety/spec.md) and
  [security](../security/spec.md) still apply to host tools.
- **The command line's host half.** The part of a product's command line
  that runs on the host (pairing, the session file, file transfer, `--out`
  files and the `exec` into the container) is governed by this spec and by
  the product's host-side spec (Sync:
  [host tooling](../sync/host-tooling/spec.md); Stewardship: its
  [session file](../stewardship/admin-automation/spec.md#session-file)
  and [uploads and downloads](../stewardship/admin-automation/spec.md#uploads-and-downloads)).
  Each product writes its own host half (Stewardship's is a POSIX shell
  wrapper; Sync's belongs in its Python host command). The framing between
  host and container (the session preamble and file frames on standard
  input) is a versioned, product-neutral wire format, specified here once
  with shared test vectors: shared code in the container parses it, and
  each host half writes it independently, since a host half cannot import
  the shared package (Sync's host command is a stdlib-only zipapp;
  Stewardship's is a shell wrapper). Frame names carry no product prefix. `--out` files
  are written on the host, never in the container (Sync's container has a
  read-only root file system).
- **Each product owns its sessions,** within a shared minimum. How a
  command line proves who it acts for (pairing, session files, scopes,
  revocation, notices), the product's threat model and its audit live in
  the product's spec; [AUTO-R-021](#shared-code-and-session-adapters)
  sets the minimum every product's sessions meet, and
  [AUTO-R-012](#shared-code-and-session-adapters) the rest an adapter
  supplies.
- **When the rules bind a product.** [AUTO-R-001](#one-interface) binds
  every product now: no product adds a twin. The other rules, and the
  guard tests they ask for, bind a product from the issue that adds its
  session adapter (Stewardship:
  [#2779](https://github.com/epiphany40223/parishkit/issues/2779); Sync:
  its adapter issue, not yet filed). Until then a product's new admin
  templates should already give every form an id, every table column an
  id and every route a personal-data declaration
  ([AUTO-R-008](#page-documents), [AUTO-R-013](#secrets-personal-data-and-logs)),
  so nothing needs retrofitting.
- **Products may be stricter, never looser.** A product that departs from
  a rule records an exception, as [changing this spec](#changing-this-spec)
  says.
- **Rule IDs.** Each rule has a stable ID such as `AUTO-R-001`. IDs are
  never reused or renumbered; a dropped rule keeps its ID with the word
  "Retired". Rules are grouped by subject, so IDs are not always in order
  within a section. Code comments, tests and reviews cite rules by ID.
- **Each rule** gives what is required, why, and what a test checks.

## Words

- **Admin page:** a page of a product's admin portal, named by its route
  (for Stewardship, an `admin:` URL name), with the forms and links it
  shows.
- **Admin route set:** the routes automation reaches: the product's admin
  URL namespace less its named exclusions ([AUTO-R-002](#one-interface)).
- **Action:** a form a person submits on an admin page, including the
  confirmation a review dialog offers.
- **Submitter:** a form's submit button, with its own name and value; a
  form may have several (Save and Delete, sort headings, a pager).
- **Client prerequisite:** a reason an action waits that the person
  resolves on the page itself, such as "No changes to save." or nothing
  selected yet.
- **Server unavailability:** a reason the server refuses an action now,
  such as a stale form, a locked record, an update in progress or the last
  administrator.
- **Twin:** a hand-written command that copies one admin page or action:
  its own arguments, admission, read model, output and tests.
- **Page document:** the JSON description of a rendered admin page that
  the [generic interface](#the-generic-interface) prints.
- **Session adapter:** the product code that admits a command-line
  session and builds the in-process request a view runs under.
- **Host tool:** a tool that works without a signed-in admin session
  ([scope](#scope-and-precedence)).

## Rules

### One interface

- **AUTO-R-001 No command-line twins.** No product adds a per-page or
  per-action command for an admin page. A new page or action needs no
  command-line work beyond the extraction rules below
  ([AUTO-R-008](#page-documents)).
  - *Why:* Stewardship's twins grew to about 34,000 lines and 1,400 tests
    (about 9% of the suite and of CI time), plus a parity ledger that
    failed every new page without one, for no rule the page did not
    already hold
    ([#2777](https://github.com/epiphany40223/parishkit/issues/2777)).
  - *Test:* no route-parity ledger or per-page command catalog exists; a
    product's command line has only the generic verbs, its session verbs
    and its operator commands.
- **AUTO-R-002 Every admin action through one generic interface.** Every
  action and read an admin page offers is reachable through four verbs:
  `pages`, `get`, `post` and `help`
  ([the generic interface](#the-generic-interface)). The session adapter
  defines the product's admin route set: its admin namespace less named
  exclusions. The product's spec names each excluded route with its
  reason, and each falls in one of these classes:
  - browser sign-in, sign-out and session plumbing (a CSRF-token route, a
    session-state or renewal route, a health check);
  - one-time first-run setup (a first-administrator wizard and its status
    reads);
  - a route whose answer carries a secret or token
    ([AUTO-R-019](#secrets-personal-data-and-logs));
  - a route that keeps state only in a web process's memory
    ([AUTO-R-015](#one-interface)), until it no longer does;
  - a page that acts on the automation sessions themselves (revoking them,
    acknowledging their notices), so a session cannot hide itself;
  - a route that only redirects to another;
  - a page a product keeps browser-only by an Administrator decision.

  The dispatcher refuses an excluded page as a usage error.
  - *Why:* agents and scripts must be able to do everything a person can,
    without waiting for someone to write a command first.
  - *Test:* the product's guard test (AUTO-R-008) reaches every route in
    its admin route set, and fails on an exclusion that names no route.
- **AUTO-R-003 The real views, in process, under an authenticated
  session.** `get` and `post` run the product's own view for the route,
  resolved by the product's URL resolver, inside the command's process,
  under the web's own middleware ([AUTO-R-014](#one-interface)) and a
  session the [session adapter](#shared-code-and-session-adapters)
  admitted. Nothing crosses HTTP, so no listener or cookie is involved.
  Every check the page makes (role, capability, object scope, mode,
  version and preview checks, maintenance and setup gates, database
  guards) runs because the web's middleware and the view itself run; the
  session's scope can only narrow what the view allows.
  - *Why:* one code path means the command line cannot drift from the page
    or skip a rule, and no new network surface appears. Serializing each
    view's context instead would leak internal names and need per-view
    work.
  - *Test:* a read-only session is refused a state-changing form by the
    view's own admission; a capability the page denies is denied the same
    way; a state-changing form is refused while the product's update or
    maintenance barrier is held; no route outside the admin route set
    resolves.
- **AUTO-R-014 The web's middleware, with named browser-only
  exemptions.** The dispatcher runs every request through the web's
  middleware stack, from the web's own settings module, never a
  command-line settings module that drops a middleware. It skips only
  parts that concern a browser connection alone, each named in the
  product's spec: CSRF, response security headers (the
  Content-Security-Policy among them), compression and static files.
  Every request-level gate (an update or maintenance barrier, a
  setup-required redirect, session policy, sign-in and access checks)
  applies as on the web.
  - The CSRF exemption is per request: it is set only on request objects
    the dispatcher builds, as Django's test client does, never from a
    header, cookie, body or setting, so the web's own CSRF check is
    unchanged.
  - *Why:* many refusals are middleware, not view code (Sync's update
    barrier, its setup and session-policy gates). A dispatcher that called
    the view alone could, for example, change Sync's sign-in provider
    while an update holds the barrier.
  - *Test:* each adapter has a test that lists the web's middleware and
    fails when one is neither run by the dispatcher nor named as
    browser-only; a web POST without a valid CSRF token still fails the
    CSRF check whatever header, cookie or body it carries.
- **AUTO-R-015 Views share state only through the database.** A dispatched
  view runs in the command's process, apart from the web's workers, so it
  cannot reach their memory: a scheduler thread, progress kept in memory,
  an in-memory cache. A route in the admin route set communicates only
  through the database or another store every process shares: an action
  that starts, previews or cancels work queues it there, and a page that
  shows live progress reads it from there. A route that does not is
  excluded ([AUTO-R-002](#one-interface)), with that reason, until it
  does.
  - *Why:* a command-process view that signals a thread or reads memory it
    does not share would silently do nothing or show stale state.
  - *Test:* each adapter's end-to-end tests start and cancel work with
    `post` and follow it with `get --watch`, in a process apart from any
    web worker.

### Discovery

- **AUTO-R-004 The interface describes itself.** `pages [--search TEXT]`
  lists every route in the admin route set with its route name, kind (a
  page, an action that only accepts a form's POST, a status read a page
  polls, or a download), title, menu group, one-line purpose and
  arguments, generated from the URL resolver and the product's own
  registries.
  - The adapter supplies each route's kind and purpose from a per-route
    registry of the product's own (Stewardship: its navigation registry
    plus naming rules). `purpose` may be null until the product has the
    source it comes from, such as its help topics. A route's `args` are
    its route arguments and the query parameters that registry lists for
    it, if it lists any. A product with roles, capabilities or an export
    permission adds the least role or capability a route needs; these
    members are optional.
  - An action, status or download route takes its title and purpose from
    the page that offers it.
  - The adapter's hand-named lists (exclusions, `confirm` forms,
    personal-data declarations) only mark routes the resolver found; none
    adds a route.
  - Where the product has help topics
    ([UI-R-006](../ui-conventions/spec.md#help-topics)), `help` lists them
    and `help TOPIC` prints one as people read it. `help` prints the verbs'
    usage too, for every product.
  - A `get` of the product's home route (Stewardship: `index`) includes
    the menu.
  - *Why:* an agent can start from nothing and find any page the way a
    person does, and the list cannot go stale.
  - *Test:* every route in the admin route set appears in `pages`; a page
    route missing a title, or a purpose once the product has its source,
    fails the guard test, as does a hand-named list entry that matches no
    route.

### Page documents

- **AUTO-R-005 One self-describing JSON document per page.** By default
  `get` and `post` print one [page document](#page-document-schema)
  produced from the rendered page's main region by one generic extractor:
  the page, its title, its notices and errors, the outcome of a POST, its
  tables, its links and its forms. `--html` and `--text` print the
  rendered page instead, for debugging, under the same secret and
  personal-data rules as the document
  ([AUTO-R-019](#secrets-personal-data-and-logs),
  [AUTO-R-013](#secrets-personal-data-and-logs)). A state the page
  enforces only through script, such as a blocking dialog, appears among
  the document's `notices`, and the product enforces it on the server
  too, since automation never runs the page's script.
  - *Why:* one extractor for every page replaces a read model per page,
    and an agent reads the same facts a person sees.
  - *Test:* extractor unit tests over fixed HTML; the guard test extracts
    every page.
- **AUTO-R-006 Forms carry everything needed to submit them.** Each form
  in a page document gives its id, its target page and arguments, its
  method, its fields, its hidden fields already filled in (preview
  tokens, versions, request keys), its submitters, whether it is
  available and, when it is not, the reason the page shows.
  - A navigation form (filters, sorting, a pager, Compare) has method
    `get` and is submitted with `get --from … --form`; every other form
    has method `post`.
  - Fields include controls outside the form element that its `form`
    attribute attaches (such as a table's row tickboxes). Each field gives
    its name, label, type, choices, whether it is required, its current
    value, its limits and its field errors. A conditional field
    ([UI-R-014](../ui-conventions/spec.md#controls-and-saving)) also gives
    the field it depends on and the values that enable it or, for a
    negated condition, the values that disable it.
  - Submitters are the form's submit buttons, each with its name, value,
    label and availability; `action_label` is the label of the form's
    default submitter.
  - A client prerequisite never blocks a submission, since the caller
    supplies the change or the selection; the form lists it under
    `prerequisites`, in the page's words. Server unavailability sets
    `available` false with its reason; the dispatcher sends nothing
    (exit 1, or exit 3 when the adapter's kind marker says `temporary`:
    an update or maintenance in progress, which the form or submitter
    shows as `temporary` true), and the
    view refuses the form again if it is sent another way.
  - An action the page shows unavailable without a form (a disabled
    control with its reason) appears as a form with `available` false.
  - *Why:* an agent submits a form exactly as offered, with the button
    and attached controls the page has, supplying only what a person would
    type or choose, and learns why an action is unavailable instead of
    guessing.
  - *Test:* a form with an unlabelled or unnamed field or submitter, an
    unavailable action without a reason, or one that does not say which
    kind of unavailability it is, fails the guard test.
- **AUTO-R-016 Server-rendered forms are complete and the source of
  truth.** A page's server-rendered HTML holds a complete, submittable
  form for every action it offers: its fields, its hidden fields with the
  values the server filled in, and its named submitters. Script may
  enhance a form (hold its button until something changes, show a
  conditional field, submit in place) but never supplies a field, value or
  submitter the submission needs. Each product fixes its own forms to meet
  this; there is no separately declared action model, which would be a
  second source of truth that could drift from the page.
  - *Why:* automation never runs the page's script, so an action that
    script assembles (a hidden field it fills in, a button outside the
    form that it turns into a submission, inputs a dialog creates) cannot
    be reached.
  - *Test:* the guard test fails an action whose submission needs a
    value, field or submitter that is not in the server-rendered form: an
    empty hidden field that script sets, a submit control associated
    with no form (neither inside one nor attached by its `form`
    attribute), or a dialog whose inputs script creates.
- **AUTO-R-007 Stable keys and a schema version.** Scripts key on route
  names, form ids, field names and column ids, never on labels. Every
  document carries a schema version; adding members keeps it, and removing
  or renaming a member, or changing its meaning, raises it. Labels and
  wording may change at any time without a version change.
  - *Why:* pages are reworded often; scripts must not break when they are.
  - *Test:* golden documents for a few fixed pages; a schema change without
    a version change fails them.
- **AUTO-R-008 Pages extract cleanly.** A product's admin templates give
  every form a stable id, every field and submitter a name and a label,
  every table column an id, every unavailable control its kind and reason,
  and every other state [AUTO-R-017](#page-documents) lists its marker,
  through the product's shared templates and components, not per-page
  code. A `data-` attribute is added only as one of those markers, or
  where a value is purely visual (a chart, a colour, an icon) and the
  extractor could not otherwise read it. Each product has a guard test
  that renders every admin page in its test data and fails on anything
  the extractor cannot describe.
  - *Why:* the cost of automation moves into the shared templates once,
    instead of into a twin per page.
  - *Test:* the guard test itself.
- **AUTO-R-017 One markup contract for the extractor.** The extractor is
  product-neutral: it reads standard HTML and ARIA, and the markers whose
  meanings the table below fixes. Where a meaning has no standard HTML or
  ARIA form, the session adapter names the one attribute its shared
  components use for it, with the values given here (for example Sync's
  `data-poll` for a self-updating region); the extractor reads nothing
  else, so it encodes no product's markup.

  | Meaning | Read from |
  | --- | --- |
  | A field's or submitter's label | `<label for>`, `aria-label` or `aria-labelledby`; a button's own text |
  | A control outside its form | Its `form` attribute |
  | A submitter | `<button type="submit">` or `<input type="submit">`, with its `name` and `value` |
  | An unavailable control and its reason | `disabled` or `aria-disabled="true"`, with the reason in the element `aria-describedby` names ([UI-R-013](../ui-conventions/spec.md#controls-and-saving)) |
  | The kind of unavailability | The adapter's marker: `prerequisite`, `server`, or `temporary` (server unavailability while an update or maintenance is in progress; exit 3) |
  | A conditional field | The adapter's marker, naming the field it depends on and the values that enable it, written `FIELD=VALUE[,VALUE…]` (enabled by any listed value) or `FIELD!=VALUE` (enabled by any other value) |
  | A notice and its level | `role="status"` or `role="alert"`, or the product's notice component, with the adapter's level marker (`success`, `info`, `warning` or `error`); an adapter may instead map the product's existing notice classes to those levels, its level classes first and the base class every notice carries giving the default level |
  | The error summary | An `error` notice by the row above, with the adapter's error-summary marker on the summary element the product's base template draws; each of its links points at the field it concerns |
  | A POST's outcome on the landed page | The adapter's outcome marker on the status line: `saved`, `refused`, `invalid` or `none`, with the closed reason and the line's words, unless the adapter declares a convention instead ([AUTO-R-018](#progressive-disclosure)) |
  | A table column's id | The adapter's column marker on each heading |
  | A page or region that updates itself | The adapter's live marker |
  | A form that needs `--yes` | The adapter's confirm marker, its value the kind's name ([AUTO-R-010](#confirmations-requests-and-files)), on the form, a submitter, or the product's confirmation dialog, which names the form it confirms with the adapter's confirm-form marker |
  | A submitter that clears the form's filters | The adapter's clear marker; the fields it keeps are the hidden fields without the adapter's filter marker and the fields with its view marker |
  | A time | `<time datetime>`, never the browser-local text |
  | A value to read or copy that is not a field | `<output>`, by its `name`, listed in `outputs` and never submitted |

  - *Why:* one generic extractor must not grow a branch per product, and
    fixing the meanings once lets each product keep its components'
    attribute names.
  - *Test:* the extractor's unit tests run the same fixtures under each
    adapter's marker names; the guard test fails a page that shows one of
    these states without its marker.

### Progressive disclosure

- **AUTO-R-009 Responses offer the next step.** A POST follows the
  redirect and prints the page it lands on, with the outcome (saved,
  refused with its reason, or field errors). A preview's response offers
  the confirm form with its target and signed token; a wizard's response
  offers the next step's form. `post --from FILE --form ID` submits form
  `ID` from a saved page document exactly as offered (target, hidden
  fields and current values), with the caller's `FIELD=VALUE` arguments
  for the fields a person would fill in (route arguments are given apart,
  with `--arg`, so they cannot be mistaken for fields) and, when the form
  has several submitters, `--submit` naming the one a person would press.
  `get --from FILE --form ID` submits a navigation form the same way. A
  hidden field cannot be overridden, except the form's request key
  through `--request-key`
  ([AUTO-R-011](#confirmations-requests-and-files)).
  - *Why:* an agent follows the page's own flow one step at a time and
    never builds a token, version or target itself.
  - *Test:* a preview then confirm flow driven only by `--from … --form`;
    a filter or pager driven by `get --from … --form`; a form with several
    submitters needs `--submit`; an attempt to set a hidden field is a
    usage error.
- **AUTO-R-018 The adapter declares how a POST's outcome is read.** A
  product's views may answer a browser's form POST with a bare redirect,
  and give the outcome's words, reason code or refusal only to an
  in-place request. The session adapter therefore declares how the
  dispatcher fills `outcome` (`result`, `reason`, `message`), in one of
  three ways:
  - the requests the dispatcher builds carry the product's in-place
    request headers, and the adapter maps the answer to `outcome`: the
    status, the outcome header, a JSON refusal and field errors (Sync:
    `X-ParishKit-Status` and its JSON `error` and `message`); the
    dispatcher then reads the page landed on as `get` does;
  - the product's views show the outcome on the page the browser lands on,
    with the outcome marker ([AUTO-R-017](#page-documents)); or
  - the adapter declares a convention every one of the product's views
    keeps, by which the answer's shape (its status, whether it
    redirected, field errors and the product's in-place refusal mark)
    gives the outcome without a marker. The product's spec records the
    convention (Stewardship:
    [in-process dispatch](../stewardship/admin-automation/spec.md#in-process-dispatch)).
    An outcome marker on the landed page, where one is present, wins.

  `result` is `none` only when the page says nothing changed. An outcome
  the adapter cannot read is never guessed: the command exits 6
  (`outcome_unknown`).
  - *Why:* an agent must tell a save from a no-op, and a refusal from a
    success, without reading prose.
  - *Test:* each adapter's tests drive a save, a save with no changes, a
    refusal with a reason and a field error through `post`, and check
    `outcome` and the exit code of each.

### Confirmations, requests and files

- **AUTO-R-010 Confirmations need `--yes`.** A form that asks for a typed
  confirmation (such as typing a mode's name) or an irreversibility
  acknowledgement, or that confirms an action the product marks
  privileged or destructive (a preview's confirm, or a destructive
  dialog's, [UI-R-032](../ui-conventions/spec.md#tables)), is submitted
  only with `--yes`. Each product decides which of its forms are
  `confirm` forms and lists them in its spec. The typed value or the
  acknowledgement is still an ordinary field the caller gives, as a
  person types or ticks it; `--yes` does not fill it in. Without `--yes`
  nothing changes and the command exits 4. The page document marks such a
  form (`confirm`), from the product's shared confirmation components, and
  the dispatcher refuses a marked form before sending it; the product also
  enforces the rule where a privileged action is taken, so a form the
  document did not mark is still refused. There is no interactive prompt.
  - *Why:* a script must state its intent for the steps a person is made to
    stop and think about, and a prompt cannot be answered by an agent.
  - *Test:* each kind of marked form is refused without `--yes`, changes
    nothing, and succeeds with it and the right value.
- **AUTO-R-011 Request keys, watching, uploads, downloads and secret
  input.**
  - `--request-key UUID` fills a form's request key, so a repeat returns
    the first receipt, as a repeated page submission does.
  - `get PAGE --watch SECONDS` re-reads a page that updates itself (its
    live marker, [AUTO-R-017](#page-documents)), printing one document
    per read, until the page no longer updates itself or a stated limit
    passes. The first read is an ordinary open; every later read carries
    the product's passive-read marker
    ([UI-S-003](../ui-conventions/spec.md#security-relevant-ui)), which
    the adapter supplies, so a watch never renews a session or records a
    view event the page's own re-read would not.
  - `FIELD=@PATH` uploads a file to a file field; `--out FILE` writes a
    download, or a page document, to an owner-only file on the host that
    is never overwritten. A download is a `file` route's own answer: read
    with `get`, or, where the view takes only its page form's POST (an
    export answered with the file itself), with that form's `post`, which
    is refused without `--out` before anything is sent.
  - A secret field (a password input, a key) takes its value only from a
    file or standard input, never from an argument, and the value is never
    printed, logged or put in a page document. An empty value, or only
    whitespace, is a usage error before anything is sent, since a page
    reads a blank secret field as "keep the current one".
  - *Why:* these carry the page's own idempotency, progress and file
    handling to the command line without per-page code.
  - *Test:* a repeated key returns the first receipt; a watch ends when the
    page settles and its later reads are passive; a secret given as an
    argument is refused.

### Secrets, personal data and logs

- **AUTO-R-019 Secrets never reach the output.**
  - A route whose answer carries a secret or token (a CSRF-token route,
    or a credential Reveal that answers with the stored value) is
    excluded ([AUTO-R-002](#one-interface)) in every product, with no
    exception: automation never retrieves a stored secret. Revealing a
    secret stays a person's action in the browser
    ([SEC-R-001](../security/spec.md#authentication)). (Administrator,
    2026-12-06: the same decision for Stewardship and Sync.)
  - Every output mode redacts alike: page documents, `data`, errors,
    `--html`, `--text` and logs. A CSRF token, a session key or secret, a
    secret field's value and a stored credential never appear; `--html`
    and `--text` print a fixed mask in their place.
  - *Why:* output reaches terminal scrollback, logs and an assistant's
    context. Host root can read the stored secrets anyway, so printing them
    adds risk and no ability.
  - *Test:* the guard test seeds known secrets (credential values, the
    sign-in provider's client secret, including values with quotes and
    line breaks) and the session's key and secret. It renders every page
    in every output mode, and also submits each form that holds a secret
    with another field invalid, so the re-rendered page is checked too. It
    fails if a seeded value appears, raw, HTML-escaped or JSON-escaped, in
    a document, `data`, an error, `--html` or `--text` output, or a log
    record. The CSRF token is checked by structure, not by value (Django
    masks it differently on every render): no output carries a
    `csrfmiddlewaretoken` field's value or the product's CSRF token
    element.
- **AUTO-R-013 Personal data stays out of the terminal.** Personal data
  means data about the people the product serves, as each product's spec
  defines it (Stewardship: Family-level data; Sync: see
  [how the products meet these rules](#how-the-products-meet-these-rules)).
  A product's own administrators' addresses are not personal data under
  this rule. Every admin route's registry entry declares whether it shows
  personal data; there is no default. A marked page prints its document,
  or its `--html` or `--text`, only to an owner-only file with `--out`,
  never to standard output, and, where the product has an export
  permission, only from a session that holds it; standard output then
  carries only the file's path, size and digest. A `get` of a marked page
  without `--out` is a usage error and reads nothing. A `post` whose
  redirect lands on a marked page without `--out` prints the outcome
  only, with the landed page's name and no other member, since the POST
  has already acted.
  - *Why:* terminal output reaches scrollback and an assistant's context;
    a file is deliberate and can be deleted once used. A missing
    declaration must fail, not print.
  - *Test:* the guard test fails on a route with no declaration, and on any
    test-data person's name, email or code in an unmarked page's document
    (administrators' test addresses excepted); a marked page without
    `--out` is refused, and a `post` landing on one prints the outcome
    only; with `--out`, the file is owner-only and standard output carries
    no personal data.
- **AUTO-R-020 Logs name the request, never its values.** The dispatcher
  logs each invocation's verb, route, form id, submitter, outcome, exit
  code and correlation ID. It logs nothing from the fields, uploads, page
  or document: no field value, even under a neutral name (an added
  administrator's address, a group's email address), no file content and
  no page text.
  - *Why:* products redact log values by key name, which misses values
    under neutral names.
  - *Test:* a dispatcher test posts fields with distinctive values and
    finds none of them in any log record.

### Shared code and session adapters

- **AUTO-R-012 Shared dispatcher and extractor, per-product session
  adapter.** The dispatcher (argument handling, in-process dispatch,
  redirects, `--from … --form`, `--yes`, watching, files, the
  host-to-container framing), the extractor, discovery and the exit codes
  are shared, product-neutral code in `src/parishkit` (proposed:
  `parishkit.automation`), reviewed by the Sync PM. Each product supplies
  one small session adapter that:
  - admits the command-line session as a named person, with that person's
    current roles and the session's scope, and ends it at exit, under
    [AUTO-R-021](#shared-code-and-session-adapters); a read-only session
    is refused every `post` and every download before anything is sent,
    except forms the adapter names as passive reads (filters that travel
    in a POST body), and the product's own checks refuse it again where
    the action is taken;
  - builds the in-process request a view runs under, carrying that
    session and the product's caller, so the view's own admission sees
    it; nothing a web request can send selects this path;
  - names its admin route set and exclusions, its navigation registry and
    route purposes, its help topics where it has them, its `confirm` forms,
    its personal-data pages, its markers
    ([AUTO-R-017](#page-documents)), how it reads outcomes
    ([AUTO-R-018](#progressive-disclosure)), its passive-read marker and
    its browser-only middleware ([AUTO-R-014](#one-interface));
  - keeps a view's session state across one session's invocations, and
    makes each invocation's session pass the web's session-policy checks
    for that invocation (for example by setting its sign-in and activity
    instants at admission) without renewing any browser session; the
    automation session's own deadline governs;
  - leaves the view's own audit unchanged (the person as actor, as on the
    page) and makes automation identifiable in it: either an event for
    each POST that names the automation session and shares the
    invocation's correlation ID, recorded after the view returns in its
    own transaction and in addition to the view's own records, or a
    channel or session reference on the view's own records. The
    product's spec says which, and what links an action to its session if
    the command fails between the view's commit and that event.
  - *Why:* each product's sessions and threat model differ; the rest is
    the same everywhere and is written once.
  - *Test:* the shared package imports no product module, checked in
    `tests/test_import_boundary.py`; each adapter's tests drive a read, a
    save, a preview then confirm and a refusal end to end.
- **AUTO-R-021 A minimum for every product's automation sessions.** Host
  access counts as already compromised: anyone who can run the command
  line on the host already holds the product's database login, keys and
  mounted credentials (Stewardship's
  [threat model](../stewardship/admin-automation/spec.md#threat-model),
  Sync's [credential store](../sync/credential-store/spec.md#master-key)).
  Sessions therefore do not try to stop a host operator, and add no limit
  that would hinder the real administrator more than an intruder. What
  stays guaranteed is attribution (every change is the named person's,
  through the named automation session), integrity (every change goes
  through the page's own checks and guards) and no new network listener.
  Every product's sessions meet this minimum:
  - **A live sign-in behind each session.** A session is created only by
    approval from a live browser session signed in through the product's
    own sign-in (Stewardship: Google; Sync: its OIDC provider, as an
    allowlisted administrator with a bound subject). No host command,
    standing token or service account creates one.
  - **Bounded lifetime.** Each session has a deadline, at most 30 days in
    every product (Administrator, 2026-12-06: Sync's maximum is the same
    as Stewardship's); nothing extends it.
  - **Digest only.** The product stores only a digest of the session
    secret. The session file on the host is owner-only, bound to the host
    and never printed.
  - **Listed and revocable.** The product's admin pages list the live
    sessions, and an administrator can revoke any of them there.
  - **Re-checked every time.** Each invocation re-checks, before anything
    runs, that the session is unexpired and unrevoked and that its person
    may still sign in as an administrator.
  - **Ends when the person could no longer sign in.** A session ends when
    its person is removed, loses the administrator role, or has their
    sign-in reset (for Sync: removal from the allowlist, Unlink account,
    `recover reset-binding`, and a provider, client ID or tenant change
    that resets bindings).
  - **Refused in each other's path.** A browser cookie cannot drive an
    automation session, and the web path refuses any session that is an
    automation session.
  - **No rate limits.** Automation has no limits per session or per host
    beyond the page's own.
  - **Public ID only.** A page document's `session` member is the
    automation session's public ID, never the Django session key.

  The shared package may provide the secret, digest, owner-only file and
  host-binding helpers, so each adapter supplies only approval and its
  admission re-check.
  - *Why:* AUTO-R-012 leaves sessions to each product; this floor keeps a
    weak adapter (a long-lived token, a session created on the host
    without a browser, one that outlives the person's administrator
    status) from appearing.
  - *Test:* each adapter's tests refuse a session after each ending event
    the product has, refuse a web request carrying an automation session
    and an invocation carrying a browser session key, and find no Django
    session key in any page document.

## The generic interface

The shape every product's command line takes. A product names its own
command (Stewardship: `pk-admin`, through its host wrapper) and its own
session verbs.

```text
<command> pages [--search TEXT]
<command> get PAGE [ARG=VALUE ...] [--watch SECONDS [--timeout SECONDS]]
              [--out FILE] [--html | --text]
<command> get --from FILE --form ID [FIELD=VALUE ...] [--submit NAME[=VALUE]]
              [--out FILE] [--html | --text]
<command> post PAGE --form ID [--arg ARG=VALUE ...] [FIELD=VALUE ...]
               [--submit NAME[=VALUE]] [--secret FIELD=PATH|-] [--yes]
               [--request-key UUID] [--out FILE] [--html | --text]
<command> post --from FILE --form ID [FIELD=VALUE ...] [--yes] [...]
<command> help [TOPIC]
```

- In `get`, `ARG=VALUE` names a route argument or a query parameter of
  the page; in `post` the same is given as `--arg ARG=VALUE`, so a bare
  `NAME=VALUE` there is always a form field. The dispatcher places each
  argument where the route takes it and refuses, as a usage error, one
  that is neither a route argument nor a query parameter the route
  registry lists for the page ([AUTO-R-004](#discovery)). A product whose
  registry lists no query parameters may instead have the dispatcher watch
  what the page looks at (`checks_parameters`): in a `get`, or the read that
  starts a `post PAGE`, a parameter the page never looked at is a usage
  error once the page has answered. The page's answer is not printed, and
  the error's `detail` names the arguments the page looked for, never what
  was typed. A page that goes through all its parameters together judges
  them itself; an answer that is already a refusal stays that refusal. A
  redirect made before the page's view runs, such as an access gate's, is
  followed and its page printed, since the page asked for ignored nothing.
- `post PAGE --form ID` first reads `PAGE` as `get` does, then submits its
  form `ID`. `post --from FILE --form ID` takes the form from a saved page
  document instead, without reading the page again. `get --from FILE
  --form ID` submits a navigation (GET) form; `post` of a GET form, and
  `get --from` of a POST form, are usage errors.
- `FIELD=VALUE` sets a visible field, including one the `form` attribute
  attaches; a repeated name gives a multiple choice several values;
  `FIELD=@PATH` uploads a file; a value of `-` reads it from standard
  input; `--secret FIELD=PATH|-` gives a secret field
  ([AUTO-R-011](#confirmations-requests-and-files)). An unknown field, a
  hidden field, or a choice the form does not offer is a usage error,
  checked before anything is sent.
- A conditional field takes a value only when the form's values, with
  the caller's, enable it; otherwise it is a usage error. A field whose
  condition is unmet is not sent
  ([UI-R-014](../ui-conventions/spec.md#controls-and-saving)).
- `--submit NAME[=VALUE]` chooses one of the form's submitters, by name
  and, where several share a name (sort headings, a pager), by value. A
  form with more than one submitter needs it, unless all but one of them
  clear the form's filters (a filter form's Apply and Clear): the one that
  sends the form's values is then the default. A clearing submitter sends
  only the form's `kept` fields, as drawn, never its own name, and takes no
  field arguments, as the page's script sends a Clear. An unavailable
  submitter is refused like an unavailable form.
- A form with server unavailability is refused before anything is sent
  (exit 1 with the page's reason, or exit 3 when the reason is marked
  temporary); a client prerequisite never blocks it.
- A POST that redirects is followed (at most a few hops, all within the
  admin route set) and the page landed on is printed with the POST's
  outcome ([AUTO-R-018](#progressive-disclosure)). A view that answers in
  place is read as the page it renders.

### Page document schema

Each page document is one JSON object. Members a page has no use for are
empty or absent; the product's spec shows a full example.

| Member | Content |
| --- | --- |
| `schema` | The document's schema version, such as `pk-page/1` |
| `ok` | False when the command failed; `error` then holds a closed `code` and the page's own `message`, and the document keeps the members of any page it read |
| `page` | `name` (route name), `args`, `title`, `group` (menu group) |
| `status` | The HTTP status of the page printed, after any redirect |
| `outcome` | For a POST: `result` (`saved`, `refused`, `invalid` or `none`), `reason` (the page's closed reason code, when it has one), `message` (what the page says) and `status` (the POST's own HTTP status) |
| `notices` | Each notice the page shows, including a state it enforces only through script: `level` (`success`, `info`, `warning`, `error`) and `text` |
| `live` | True while the page, or a region of it, would keep updating itself because work it follows is still running; the product decides which (a page waiting for a person, or one that only re-reads itself on a timer, need not be live) |
| `final` | With `--watch`: false on every document but the last |
| `data` | A status route's JSON answer, as the page's script receives it, redacted as [AUTO-R-019](#secrets-personal-data-and-logs) says |
| `tables` | Each table: `id`, `caption`, `columns` (`id`, `label`) and `rows` (cells keyed by column id, with each row's own links and forms) |
| `links` | Each link: `text`, and `page` with `args` for an admin page, or `url` otherwise |
| `forms` | Each form, as [AUTO-R-006](#page-documents) lists: `id`, `target`, `method`, `action_label`, `submitters` (`name`, `value`, `label`, `available`, `reason`, and `clears` on a submitter that clears the form's filters), `available`, `reason`, `prerequisites`, `confirm` (for a form that needs `--yes`), `kept` (on a form with a clearing submitter: the fields it sends), `temporary` (true on a form or submitter whose unavailability is temporary, exit 3; absent otherwise), `fields` (with `depends_on` for a conditional field: its `field` and either `values`, those that enable it, or `except`, those that disable it, for a negated condition whose field offers no choices) and `hidden` |
| `outputs` | Each value the page shows to read or copy that is not a field (an `<output>`): `name`, `label` and `value`; the same name and value shown in several places is listed once; absent when the page shows none |
| `menu` | The menu's groups and entries, on the home page only |
| `session` | The automation session's public ID and deadline, never the Django session key |
| `correlation_id` | The invocation's correlation ID |

`pages` prints a document with `schema` (such as `pk-pages/1`) and
`pages`, each with `name`, `kind` (`page`, `action`, `status` or `file`),
`title`, `group`, `purpose`, `args`, `personal_data`, `role` where the
product has roles, and `excluded` with its reason for an excluded route.
A product may add members of its own; its spec lists them.

### Exit codes

| Exit | Meaning |
| --- | --- |
| 0 | Done: the page was read, or the POST's outcome is `saved` or `none` |
| 1 | Refused by the page; nothing changed (`refused` or `invalid`, a denied capability, a form or page not available now, a stale version or token) |
| 2 | Usage, configuration or admission error before anything was sent (an unknown or excluded page, form, field or submitter, a hidden field set, a personal-data page without `--out`); or a read whose page never looked at a query parameter given, so its answer is not printed |
| 3 | Temporarily unavailable before any change (an update or maintenance in progress, a read's 503, an outage); retry |
| 4 | A form that needs `--yes` was submitted without it; nothing changed |
| 5 | No usable session |
| 6 | Outcome unknown, or done in part: read the page before retrying; repeat with the same request key or token only where the form has one |
| 7 | A watch timed out or was stopped |

A failure prints one document with `ok` false and `error` holding a
closed `code` and the page's own message, never exception text. When the
command read a page before it failed (a refusal drawn in place, a form
refused before sending), the document keeps that page's members too, so
the caller sees its forms, notices and field errors. The shared code
raises these codes itself: `usage`, `excluded` (an excluded page) and
`personal_data` (a personal-data page without `--out`), exit 2;
`denied`, `invalid`, `not_available` and `stale_version` (a refused read's
by its status), exit 1; `unavailable` and `internal`,
exit 3; `confirmation_required`, exit 4; `outcome_unknown`, exit 6. A
product spec lists its own codes within these exits.

A POST's 503, or an outage after it is sent, is exit 3 only when the
command knows that nothing changed: the dispatcher saw that the page's view
was never called (maintenance, or an outage while admitting the session),
or the product says that the view only reads for this POST, or so of the
view's own answer. Any other is `outcome_unknown` (exit 6), since the view
may have committed first.

Once a POST is sent, any error raised while the dispatcher follows the
POST's redirects, a redirect to sign-in that the adapter refuses
included, is `outcome_unknown` (exit 6), never a refusal or a session
error, since the view may have acted before it stopped. A redirect the
dispatcher stops at without an error (to a page whose document may not
be printed, or past its hop limit) still prints the POST's outcome.

The dispatcher is the transport of the answers its requests get: it reads
a streamed answer whole and closes it on the request's own thread,
whether or not the page is printed, as the web's server does. A product
whose stream stops its transport at a deadline stops the dispatcher's
through the request (`abort_transport`, on the dispatcher's request class
alone), as the web's server socket is shut; the dispatcher then discards
what it read, which may be cut short, as it does when a stream fails
part-way: `unavailable`, or `outcome_unknown` after a POST.

## How the products meet these rules

- **Stewardship:** its
  [Admin automation interface](../stewardship/admin-automation/spec.md)
  is the first session adapter: its sessions meet
  [AUTO-R-021](#shared-code-and-session-adapters), its middleware and
  CSRF exemption are in
  [in-process dispatch](../stewardship/admin-automation/spec.md#in-process-dispatch),
  and its per-POST audit event in
  [audit attribution](../stewardship/admin-automation/spec.md#audit-attribution).
  Its existing per-page commands are deprecated and removed by
  [#2780](https://github.com/epiphany40223/parishkit/issues/2780) once
  [#2779](https://github.com/epiphany40223/parishkit/issues/2779) builds
  the shared code and deletes the route-parity ledger; until then they are
  known exceptions to AUTO-R-001.
- **Sync:** has no command-line automation of its admin pages and no
  twins, and must not grow any. Its other obligations start with its
  session adapter's issue, which the Sync PM schedules; until then new
  Sync templates give forms ids, table columns ids and routes
  personal-data declarations. The adapter:
  - pairs from a signed-in Sync administrator, host-only, under
    AUTO-R-021, with sessions of at most 30 days, as in every product
    ([decided points](#decided-points));
  - fixes Sync's forms to [AUTO-R-016](#page-documents): real submitters
    for the table's bulk Turn on and Turn off and for Delete, complete
    forms where script now assembles them, and distinct markers for a
    client prerequisite ("No changes to save.") and server unavailability
    (a stale or locked form);
  - reads outcomes as [AUTO-R-018](#progressive-disclosure) requires;
  - excludes sign-in and sign-out, the setup wizard and its state read,
    the health check, the session's CSRF-token and state reads and,
    credential Reveal ([AUTO-R-019](#secrets-personal-data-and-logs)); it decides
    the appearance and escrow-confirmation routes;
  - reaches Run now, Preview and Cancel, and live run progress, only once
    they go through the database
    ([AUTO-R-015](#one-interface),
    [#2214](https://github.com/epiphany40223/parishkit/issues/2214));
  - lists its `confirm` forms ([AUTO-R-010](#confirmations-requests-and-files));
    the Sync PM suggests a provider, client ID or tenant change (it signs
    everyone out), Remove and Unlink administrator, credential Delete and
    module Reset;
  - treats as personal data parishioners' names and email addresses (in
    its logs, log tail and exports) and the group addresses in module
    configuration; administrators' addresses are not;
  - makes automation identifiable in its audit, whose records have no
    channel or session field today
    ([AUTO-R-012](#shared-code-and-session-adapters)).

## Decided points

- **Credential Reveal is not reachable through automation** in any
  product (Administrator, 2026-12-06): automation never retrieves a stored
  secret ([AUTO-R-019](#secrets-personal-data-and-logs)).
- **Automation sessions last at most 30 days** in every product
  (Administrator, 2026-12-06), so Sync's maximum matches Stewardship's
  ([AUTO-R-021](#shared-code-and-session-adapters)).

## Changing this spec

- **Approval.** A rule is added, changed or retired only with the
  Administrator's approval, recorded on the rule with its date and issue.
- **Tests move with rules.** A changed rule updates the tests that enforce
  it in the same pull request. A test that enforces a rule cites its ID in
  its docstring.
- **Product exceptions.** A product that departs from a rule records the
  exception in its own spec, with the reason, the decision and a link to
  the rule here.
- **New general automation rules go here,** never in a product or
  feature spec.
