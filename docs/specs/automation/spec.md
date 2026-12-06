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
[#2778](https://github.com/epiphany40223/parishkit/issues/2778).

## Scope and precedence

- **Governs** the actions a person takes on a ParishKit product's admin
  pages, and the state those pages show, when they are reached from a
  command line instead of a browser: Stewardship's Admin portal, Sync's
  admin pages and every new product's.
- **Does not govern host-level tools.** Tools that act on the host rather
  than through admin pages are outside these rules and keep their own
  specs: Sync's installer, host command and updater
  ([host tooling](../sync/host-tooling/spec.md),
  [#2225](https://github.com/epiphany40223/parishkit/issues/2225));
  Stewardship's operator scripts (`tools/stewardship-ops/*`), its upgrade
  and backup tools and its offline operator commands
  ([existing operator commands](../stewardship/admin-automation/spec.md#existing-operator-commands));
  and the per-tool commands under `scripts/`. A host tool is not a "twin"
  ([AUTO-R-001](#one-interface)) because no admin page does its job.
  [Process safety](../process-safety/spec.md) and
  [security](../security/spec.md) still apply to them.
- **Each product owns its sessions.** How a command line proves who it
  acts for (pairing, session files, scopes, revocation, notices), the
  product's threat model and its audit live in the product's spec; this
  spec asks only what [AUTO-R-012](#shared-code-and-session-adapters)
  states.
- **Products may be stricter, never looser.** A product that departs from
  a rule records an exception, as [changing this spec](#changing-this-spec)
  says.
- **Rule IDs.** Each rule has a stable ID such as `AUTO-R-001`. IDs are
  never reused or renumbered; a dropped rule keeps its ID with the word
  "Retired". Code comments, tests and reviews cite rules by ID.
- **Each rule** gives what is required, why, and what a test checks.

## Words

- **Admin page:** a page of a product's admin portal, named by its route
  (for Stewardship, an `admin:` URL name), with the forms and links it
  shows.
- **Action:** a form a person submits on an admin page, including the
  confirmation a review dialog offers.
- **Twin:** a hand-written command that copies one admin page or action:
  its own arguments, admission, read model, output and tests.
- **Page document:** the JSON description of a rendered admin page that
  the [generic interface](#the-generic-interface) prints.
- **Session adapter:** the product code that admits a command-line
  session and builds the in-process request a view runs under.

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
  ([the generic interface](#the-generic-interface)). A product excludes a
  page only by naming it in its spec with the reason (for example a
  one-time first-administrator wizard, or browser sign-in chrome); the
  dispatcher refuses an excluded page as a usage error.
  - *Why:* agents and scripts must be able to do everything a person can,
    without waiting for someone to write a command first.
  - *Test:* the product's guard test (AUTO-R-008) reaches every route in
    its admin namespace except the named exclusions.
- **AUTO-R-003 The real views, in process, under an authenticated
  session.** `get` and `post` run the product's own view for the route,
  resolved by the product's URL resolver, inside the command's process,
  under a session the [session adapter](#shared-code-and-session-adapters)
  admitted. Nothing crosses HTTP, so no listener, cookie or CSRF token is
  involved. Every check the page makes (role, capability, object scope,
  mode, version and preview checks, database guards) runs because the view
  itself runs; the session's scope can only narrow what the view allows.
  - *Why:* one code path means the command line cannot drift from the page
    or skip a rule, and no new network surface appears. Serializing each
    view's context instead would leak internal names and need per-view
    work.
  - *Test:* a read-only session is refused a state-changing form by the
    view's own admission; a capability the page denies is denied the same
    way; no route outside the admin namespace resolves.

### Discovery

- **AUTO-R-004 The interface describes itself.** `pages [--search TEXT]`
  lists every admin route with its route name, kind (a page, an action
  that only accepts a form's POST, a status read a page polls, or a
  download), title, menu group, one-line purpose, required role and
  arguments, generated from the URL resolver, the product's navigation
  registry and its help topics, never from a hand-kept list. An action,
  status or download route takes its title and purpose from the page that
  offers it. `help` lists the help topics and `help TOPIC` prints the same
  help text people read on the page. A `get` of the product's home route
  (Stewardship: `index`) includes the menu.
  - *Why:* an agent can start from nothing and find any page the way a
    person does, and the list cannot go stale.
  - *Test:* every non-excluded admin route appears in `pages`; a page
    route missing a title or purpose fails the guard test.

### Page documents

- **AUTO-R-005 One self-describing JSON document per page.** By default
  `get` and `post` print one [page document](#page-document-schema)
  produced from the rendered page's main region by one generic extractor:
  the page, its title, its notices and errors, the outcome of a POST, its
  tables, its links and its forms. `--html` and `--text` print the
  rendered page instead, for debugging. The document never carries a CSRF
  token, a session key or a secret field's value.
  - *Why:* one extractor for every page replaces a read model per page,
    and an agent reads the same facts a person sees.
  - *Test:* extractor unit tests over fixed HTML; the guard test extracts
    every page.
- **AUTO-R-006 Forms carry everything needed to submit them.** Each form
  in a page document gives its id, its target page and arguments, its
  method, its fields (name, label, type, choices, required, current value,
  limits and field errors), its hidden fields already filled in (preview
  tokens, versions, request keys), its primary action's label, whether it
  is available and, when it is not, the reason the page shows. An action
  the page shows unavailable without a form (a disabled control with its
  reason) appears as a form with `available` false.
  - *Why:* an agent submits a form exactly as offered, supplying only what
    a person would type or choose, and learns why an action is unavailable
    instead of guessing.
  - *Test:* a form with an unlabelled or unnamed field, or an unavailable
    action without a reason, fails the guard test.
- **AUTO-R-007 Stable keys and a schema version.** Scripts key on route
  names, form ids, field names and column ids, never on labels. Every
  document carries a schema version; adding members keeps it, and removing
  or renaming a member, or changing its meaning, raises it. Labels and
  wording may change at any time without a version change.
  - *Why:* pages are reworded often; scripts must not break when they are.
  - *Test:* golden documents for a few fixed pages; a schema change without
    a version change fails them.
- **AUTO-R-008 Pages extract cleanly.** A product's admin templates give
  every form a stable id, every field a name and a label, every table
  column an id, and every action's unavailability a reason, through the
  product's shared templates and components, not per-page code. A `data-`
  attribute is added only where a value is purely visual (a chart, a
  colour, an icon) and the extractor could not otherwise read it. Each
  product has a guard test that renders every admin page in its test data
  and fails on anything the extractor cannot describe.
  - *Why:* the cost of automation moves into the shared templates once,
    instead of into a twin per page.
  - *Test:* the guard test itself.

### Progressive disclosure

- **AUTO-R-009 Responses offer the next step.** A POST follows the
  redirect and prints the page it lands on, with the outcome (saved,
  refused with its reason, or field errors). A preview's response offers
  the confirm form with its target and signed token; a wizard's response
  offers the next step's form. `post --from FILE --form ID` submits form
  `ID` from a saved page document exactly as offered (target, hidden
  fields and current values), with the caller's `FIELD=VALUE` arguments
  for the fields a person would fill in (route arguments are given apart,
  with `--arg`, so they cannot be mistaken for fields). A hidden field cannot be
  overridden, except the form's request key through `--request-key`
  ([AUTO-R-011](#confirmations-requests-and-files)).
  - *Why:* an agent follows the page's own flow one step at a time and
    never builds a token, version or target itself.
  - *Test:* a preview then confirm flow driven only by `--from … --form`;
    an attempt to set a hidden field is a usage error.

### Confirmations, requests and files

- **AUTO-R-010 Typed confirmations need `--yes`.** A form that asks for a
  typed confirmation (such as typing a mode's name) or an
  irreversibility acknowledgement, or that confirms an action the product
  marks privileged, is submitted only with `--yes`. The typed value or
  the acknowledgement is still an ordinary field the caller gives, as a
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
- **AUTO-R-011 Request keys, watching, uploads, downloads and secrets.**
  - `--request-key UUID` fills a form's request key, so a repeat returns
    the first receipt, as a repeated page submission does.
  - `get PAGE --watch SECONDS` re-reads a page that updates itself, as a
    passive read like the page's own automatic reads, printing one
    document per read, until the page no longer updates itself or a
    stated limit passes.
  - `FIELD=@PATH` uploads a file to a file field; `--out FILE` writes a
    download, or a page document, to an owner-only file that is never
    overwritten.
  - A secret field (a password input, a key) takes its value only from a
    file or standard input, never from an argument, and the value is never
    printed, logged or put in a page document.
  - *Why:* these carry the page's own idempotency, progress and file
    handling to the command line without per-page code.
  - *Test:* a repeated key returns the first receipt; a watch ends when the
    page settles; a secret given as an argument is refused.

### Shared code and session adapters

- **AUTO-R-012 Shared dispatcher and extractor, per-product session
  adapter.** The dispatcher (argument handling, in-process dispatch,
  redirects, `--from … --form`, `--yes`, watching, files), the extractor,
  discovery and the exit codes are shared, product-neutral code in
  `src/parishkit` (proposed: `parishkit.automation`), reviewed by the Sync
  PM. Each product supplies one small session adapter:
  - admit the command-line session as a named person, with that person's
    current roles and the session's scope, and end it at exit; a
    read-only session is refused every `post` and every download before
    anything is sent, except forms the adapter names as passive reads
    (filters that travel in a POST body), and the product's own checks
    refuse it again where the action is taken;
  - build the in-process request a view runs under, carrying that session
    and the product's caller, so the view's own admission sees it; nothing
    a web request can send selects this path;
  - name its admin URL namespace, navigation registry, help topics,
    excluded pages, privileged forms and personal-data pages;
  - keep a view's session state across one session's invocations;
  - record the product's audit event for each POST.
  An adapter adds no network listener and no new way to sign in: a
  command-line session is a delegation that a signed-in administrator
  approved in the browser, as the product's spec defines.
  - *Why:* each product's sessions and threat model differ; the rest is
    the same everywhere and is written once.
  - *Test:* the shared package imports no product module; each adapter's
    tests drive a read, a save, a preview then confirm and a refusal end to
    end.
- **AUTO-R-013 Personal data stays out of the terminal.** Every admin
  route's registry entry declares whether it shows personal data about the
  people the product serves (for Stewardship, Family-level data); there is
  no default. A marked page prints its document only to an owner-only
  file with `--out`, never to standard output, and only from a session
  that may export it; standard output then carries only the file's path,
  size and digest. A `get` of a marked page without `--out` is a usage
  error and reads nothing. A `post` whose redirect lands on a marked page
  without `--out` prints the outcome only, with the landed page's name and
  no other member, since the POST has already acted.
  - *Why:* terminal output reaches scrollback and an assistant's context;
    a file is deliberate and can be deleted once used. A missing
    declaration must fail, not print.
  - *Test:* the guard test fails on a route with no declaration, and on any
    test-data person's name, email or code in an unmarked page's document;
    a marked page without `--out` is refused, and a `post` landing on one
    prints the outcome only; with `--out`, the file is owner-only and
    standard output carries no personal data.

## The generic interface

The shape every product's command line takes. A product names its own
command (Stewardship: `pk-admin`, through its host wrapper) and its own
session verbs.

```text
<command> pages [--search TEXT]
<command> get PAGE [ARG=VALUE ...] [--watch SECONDS [--timeout SECONDS]]
              [--out FILE] [--html | --text]
<command> post PAGE --form ID [--arg ARG=VALUE ...] [FIELD=VALUE ...]
               [--secret FIELD=PATH|-] [--yes] [--request-key UUID]
               [--out FILE] [--html | --text]
<command> post --from FILE --form ID [FIELD=VALUE ...] [--yes] [...]
<command> help [TOPIC]
```

- In `get`, `ARG=VALUE` names a route argument or a query parameter of
  the page; in `post` the same is given as `--arg ARG=VALUE`, so a bare
  `NAME=VALUE` there is always a form field. The dispatcher places each
  argument where the route takes it and refuses an unknown one.
- `post PAGE --form ID` first reads `PAGE` as `get` does, then submits its
  form `ID`. `post --from FILE --form ID` takes the form from a saved page
  document instead, without reading the page again.
- `FIELD=VALUE` sets a visible field; a repeated name gives a multiple
  choice several values; `FIELD=@PATH` uploads a file; a value of `-`
  reads it from standard input; `--secret FIELD=PATH|-` gives a secret
  field ([AUTO-R-011](#confirmations-requests-and-files)). An unknown
  field, a hidden field, or a choice the form does not offer is a usage
  error, checked before anything is sent.
- A POST that redirects is followed (at most a few hops, all within the
  admin namespace) and the page landed on is printed with the POST's
  outcome. A view that answers in place is read as the page it renders.

### Page document schema

Each page document is one JSON object. Members a page has no use for are
empty or absent; the product's spec shows a full example.

| Member | Content |
| --- | --- |
| `schema` | The document's schema version, such as `pk-page/1` |
| `ok` | False when the command failed; `error` then holds a closed `code` and the page's own `message` |
| `page` | `name` (route name), `args`, `title`, `group` (menu group) |
| `status` | The view's HTTP status |
| `outcome` | For a POST: `result` (`saved`, `refused`, `invalid` or `none`), `reason` (the page's closed reason code, when it has one) and `message` (what the page says) |
| `notices` | Each notice the page shows: `level` (`success`, `info`, `warning`, `error`) and `text` |
| `live` | True while the page would keep updating itself |
| `final` | With `--watch`: false on every document but the last |
| `data` | A status route's JSON answer, as the page's script receives it |
| `tables` | Each table: `id`, `caption`, `columns` (`id`, `label`) and `rows` (cells keyed by column id, with each row's own links and forms) |
| `links` | Each link: `text`, and `page` with `args` for an admin page, or `url` otherwise |
| `forms` | Each form, as [AUTO-R-006](#page-documents) lists: `id`, `target`, `method`, `action_label`, `available`, `reason`, `confirm` (for a form that needs `--yes`), `fields` and `hidden` |
| `menu` | The menu's groups and entries, on the home page only |
| `session` | The session's id and deadline |
| `correlation_id` | The invocation's correlation ID |

`pages` prints a document with `schema` (such as `pk-pages/1`) and
`pages`, each with `name`, `kind` (`page`, `action`, `status` or `file`),
`title`, `group`, `purpose`, `role`, `args`, `personal_data`, and
`excluded` with its reason for an excluded route. A product may add
members of its own; its spec lists them.

### Exit codes

| Exit | Meaning |
| --- | --- |
| 0 | Done: the page was read, or the POST's outcome is `saved` or `none` |
| 1 | Refused by the page; nothing changed (`refused` or `invalid`, a denied capability, a page not available now, a stale version or token) |
| 2 | Usage, configuration or admission error before anything was sent (an unknown or excluded page, form or field, a hidden field set, a personal-data page without `--out`) |
| 3 | Temporarily unavailable before any change; retry |
| 4 | A form that needs `--yes` was submitted without it; nothing changed |
| 5 | No usable session |
| 6 | Outcome unknown, or done in part; read the page or repeat with the same request key or token |
| 7 | A watch timed out or was stopped |

A failure prints one document with `ok` false and `error` holding a
closed `code` and the page's own message, never exception text. A product
spec lists its own codes within these exits.

## How the products meet these rules

- **Stewardship:** its
  [Admin automation interface](../stewardship/admin-automation/spec.md)
  is the first session adapter. Its existing per-page commands are
  deprecated and removed by
  [#2780](https://github.com/epiphany40223/parishkit/issues/2780) once
  [#2779](https://github.com/epiphany40223/parishkit/issues/2779) builds
  the shared code and deletes the route-parity ledger; until then they are
  known exceptions to AUTO-R-001.
- **Sync:** has no command-line automation of its admin pages and no
  twins, and must not grow any. When it wants automation it adds its own
  session adapter (pairing from a signed-in Sync administrator,
  host-only), scheduled by the Sync PM.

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
