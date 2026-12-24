# ParishKit security conventions

The security rules every ParishKit product follows
([#2699](https://github.com/epiphany40223/parishkit/issues/2699)). They are
product-neutral: each product's specs say how it meets them and link here
rather than restating them.

**Status: approved.** The Administrator approved SEC-R-001 on 2026-12-05
(recorded on #2484 for Sync and #2699 for every product) and SEC-R-002 on
2026-12-18 (recorded on #3417).

## Scope and precedence

- **Governs** every ParishKit product: its web portals, command-line tools
  and host tools.
- **Product specs link here.** A product spec says how it meets a rule and
  links to it; it does not copy the rule's text, so the copies cannot
  drift. A product that departs from a rule records an exception, as
  [changing this spec](#changing-this-spec) says.
- **Rule IDs.** Each rule has a stable ID such as `SEC-R-001`. IDs are
  never reused or renumbered; a dropped rule keeps its ID with the word
  "Retired". Code comments, tests and reviews cite rules by ID.
- **Each rule** gives what is required, why, and what a test checks.

## Authentication

- **SEC-R-001 No re-authentication gate for viewing or revealing
  secrets.** No OIDC step-up or recent-sign-in check (`max_age=0`,
  `prompt=login`, `auth_time` freshness, "sign in again to reveal") guards
  viewing or revealing a secret, credential, code or key, in any product.
  The bar is a signed-in Administrator session within its idle and
  absolute limits, an explicit action, and an audit record of the reveal.
  - *Why:* only administrators can sign in, and with Google the step-up
    usually completes silently, so it adds almost nothing against an
    unattended session and costs a sign-in round trip. Decided 2026-12-05
    ([#2484](https://github.com/epiphany40223/parishkit/issues/2484) for
    Sync, [#2699](https://github.com/epiphany40223/parishkit/issues/2699)
    for all products).
  - *Test:* a product's reveal path is reachable from a normal signed-in
    session without a fresh sign-in, and records an audit event.

## Return addresses

- **SEC-R-002 A way back never leaves the site.** An address that comes
  with a request (a `next` value, the Referer, a form field or a query
  value) becomes a link or a redirect only after the server has checked
  that it leads to a page of the same site. Anything else is dropped for a
  page the product chooses, such as its home page. The refused value is
  neither shown nor logged.
  - *Why:* otherwise a prepared link to the real site could send a person
    on to a copy of it, with the real site's name vouching for the step (an
    open redirect). Decided 2026-12-18
    ([#3417](https://github.com/epiphany40223/parishkit/issues/3417)).
  - *Test:* another host, a scheme-relative address (`//host`), another
    scheme such as `javascript:`, backslashes, control characters, encoded
    forms and a malformed address each give the product's own page.

## How the products meet these rules

- **Stewardship:** no Admin action checks a sign-in's age; the browser
  step-up was retired in
  [#1547](https://github.com/epiphany40223/parishkit/issues/1547)
  ([identity and session security](../stewardship/architecture/spec.md#identity-and-session-security)).
  Every Admin return address, for sign-in and for the
  [error pages](../stewardship/ui-conventions/spec.md#error-page-ways-on),
  passes `admin_return_path` (SEC-R-002). The Family page for a
  [busy emailed link](../stewardship/parishioner-portal/spec.md#availability-and-entry)
  offers that link again only when its path is `/access/` and one segment of
  a link token's characters (SEC-R-002).
- **Sync:** its step-up for revealing credentials is removed by
  [#2484](https://github.com/epiphany40223/parishkit/issues/2484). Its
  sign-in's `next` passes `safe_next`, and the shell follows the Referer
  only to the site's own host (SEC-R-002).

## Changing this spec

- **Approval.** A rule is added, changed or retired only with the
  Administrator's approval, recorded on the rule with its date and issue.
- **Tests move with rules.** A changed rule updates the tests that enforce
  it in the same pull request. A test that enforces a rule cites its ID in
  its docstring.
- **Product exceptions.** A product that departs from a rule records the
  exception in its own spec, with the reason, the decision and a link to
  the rule here.
- **New cross-product security rules go here,** never in a product or
  feature spec.
