# Stewardship Family denials

This guide records a correction found by the
[pre-launch gate](../plans/stewardship/v1-launch.md#v1-process-changes)
review: every Family sign-in failure showed the same outage-like message. It
is part of the [v1 launch scope](../plans/stewardship/v1-launch.md) and needs
no schema change.

## The defect

Family sign-in failures rendered one page, "Access unavailable. Sign-in is
unavailable. Please try again.", for a mistyped or otherwise rejected code
(403), a rate-limited source (429), a limiter, Valkey or configuration outage
(503) and a rejected secure link (403). A Family that mistyped its code on
launch day was told sign-in was unavailable, which reads as an outage.

The [parishioner portal specification](../specs/stewardship/parishioner-portal/spec.md#availability-and-entry)
requires a fixed "This Family code cannot be found or used" result with a
retry link for every rejected code, and a fixed "This secure Family link
cannot be found or used" page with a link to manual code entry for every
rejected link. The
[architecture specification](../specs/stewardship/architecture/spec.md#identity-and-session-security)
gives rate limiting and limiter outages a separate generic
temporary-unavailability response.

## The correction

`login_denial()` takes a closed denial kind that selects only the message
category, never a reason within it. The kinds and their callers:

| Kind | Text | Callers |
| --- | --- | --- |
| `code` | This Family code cannot be found or used. | Manual code entry, 403, or 429 when this failure itself reaches a limit ([#4305](https://github.com/epiphany40223/parishkit/issues/4305)) |
| `link` | This secure Family link cannot be found or used. | `/access/<token>`, 403 |
| `busy_link` | Many people are signing in at once. Wait a few seconds, then choose Try again. | `/access/<token>`, 429 with a wait of at most 5 seconds ([#3802](https://github.com/epiphany40223/parishkit/issues/3802)) |
| `wrong_codes` | Too many wrong codes were entered from this network, perhaps by other people. We didn't check your code. Then, under the notice: Wait ten minutes, then try again. On a phone, you can also switch off Wi-Fi and try again. If you got an invitation email, try the personal link in it now. | Manual code entry, 429 before the code is read ([#3753](https://github.com/epiphany40223/parishkit/issues/3753)) |
| `unchecked` | Sign-in is temporarily unavailable, so we couldn't check your code. Then, under the notice: Wait a few minutes, then try again. While only the limiter is away: If you got an invitation email, try the personal link in it now. | Manual code entry, 503 ([#4293](https://github.com/epiphany40223/parishkit/issues/4293)) |
| `unchecked_link` | Sign-in is temporarily unavailable, so we couldn't check your link. Then, under the notice: Wait a few minutes, then open the link in your email again. | `/access/<token>`, 503 ([#4293](https://github.com/epiphany40223/parishkit/issues/4293)) |
| `unavailable` | Sign-in is temporarily unavailable. Please try again later. | Any other Family 429; any other 503, Family or Admin |
| `no_access` | You signed in with Google as the verified address, but that address doesn't have access to the Administration portal. | Admin sign-in refused by policy after Google verified the address, 403 |
| `unfinished` | Signing in with Google didn't complete. | Other Admin sign-in refusals (cancelled, provider error, used or expired state, local test link), 403 |
| `busy` | Sign-in is busy right now. Wait a few seconds, then try again. | Admin 429 with a wait of at most 5 seconds ([#4011](https://github.com/epiphany40223/parishkit/issues/4011)) |
| `rate_limited` | Too many sign-in attempts. Wait ten minutes, then try again. (Fifteen once Google has verified the account.) | Any other Admin 429 |
| default | Sign-in is unavailable. Please try again. | Admin refusals such as report views for a reader without a current session (a signed-in reader's page load gets the [signed-in refusal page](../specs/stewardship/ui-conventions/spec.md#pages-the-role-may-not-open), #2165, and a signed-in reader's script its typed `denied` JSON, #2172); Family fetch 400/403 |

- On the phone, a Family reads out the heading first, and three rows share
  "Sign-in temporarily unavailable". The sentence under it tells them apart:
  "so we couldn't check your code" (or "your link") is an outage. "Please try
  again later" with the line to call the office is an outage that the sign-in
  page or the form met; without that line it is an emailed link refused for
  longer than a few seconds.
- Family `denied()` maps any 429 or 503 to `unavailable`, except the kinds its
  caller names: `wrong_codes`, manual entry's first limiter check, for a
  network whose wrong-code allowance is spent (#3753); `code`, a refused code
  that itself reaches either limit (#4305); and `unchecked` and
  `unchecked_link`, which `outage()` chooses for a posted code and an opened
  link (#4293). `unavailable`
  covers Open form's hand-off,
  and the outage handlers of the opened sign-in page, the portal shell,
  keepalive and presence.
- The parish's access-denied text asks to check the code, so `denied()` adds
  it only under `code` and `link`. The page for paused codes, and an outage's
  page that a Family sees, have the fixed line "If it
  keeps happening, call the parish office at +1 (202) 555-0100.", with the
  parish's own number, or without one when it can't be read (#4293). Open
  form's hand-off, which Staff see, has neither.
- The `/access/` outage gate in the authentication middleware, and the
  access-gate outage path on Family routes, use `outage()` too, without
  looking up the number. The
  middleware's `/access/` rate limit uses `busy_link` when it ends within
  seconds and the address has a link's shape (#3802), otherwise
  `unavailable`.
- Every Admin 503 uses `unavailable` too, since the architecture
  specification gives Admin OAuth and Family code entry the same generic
  temporary-unavailability response. That reaches the sign-in routes, the
  access gate and signed-in pages such as the report views, which call the
  same helper for restore review, database and limiter outages.
- Admin sign-in refusals say which kind they are (#2116): an Admin 429
  (all are sign-in routes') uses `busy` when it ends within seconds, otherwise
  `rate_limited`; a refusal after Google
  verified the address uses `no_access`, which shows only that address and
  a "Sign in with a different account" form; every other sign-in refusal
  uses `unfinished`. The
  [login and denial behavior](../specs/stewardship/admin-portal/spec.md#login-and-denial-behavior)
  specification has their text and rationale.
- A `no_access` refusal counts against that Google account's own limit, not
  against its network, so wrong first choices don't lock a room of leaders out
  ([#4017](https://github.com/epiphany40223/parishkit/issues/4017)). An
  `unfinished` one counts against the network, unless the person cancelled at
  Google, the recovery epoch changed after Google verified the account, the
  same browser had just used up that sign-in
  ([#4021](https://github.com/epiphany40223/parishkit/issues/4021)), or the
  same browser's own sign-in had waited at Google for more than ten minutes,
  recognized until about 15 minutes after it started
  ([#4025](https://github.com/epiphany40223/parishkit/issues/4025)).
- Signed-in Admin refusals keep the original default text, and every Admin
  page except `no_access` keeps the Admin retry route, but for `busy`, whose
  link loads the page's own address again.
- The keepalive and presence endpoints are called by page scripts that never
  display the response body, so their 400 and ended-session 403 keep the
  default text.

Unknown, malformed, wrong-mode, inactive and ineligible codes still render
byte-identical pages, as do all rejected links. Since #1793, once the
campaign has ended every rejected code or link instead renders the
campaign-ended page that `/` shows, still byte-identical across credentials
(see
[after the campaign ends](../specs/stewardship/parishioner-portal/spec.md#after-the-campaign-ends)). Status
codes, `Retry-After`, `Cache-Control: no-store` and limiter accounting are
unchanged. After close the ended page's "After the campaign" content takes the
place of the optional access-denied help.

Since #2597 the `code` and `link` pages show the parish's name and logo in
the header, as the sign-in page does. The neutral header was a side effect of
rendering the page without the request. The outage and rate-limit pages keep
that header: they make no header lookup, though the parish's text or phone
number on them still reads the configuration.

## Focused validation

- PostgreSQL, after close (#1793): in Testing and after a Production close,
  valid, unknown and malformed links and codes return 403 with one
  byte-identical ended page equal to `/`, no cookies and no session; a 429
  and the maintenance 503 still win; before start and while being prepared
  stay generic; a failed campaign-state read falls back to the generic
  denial.
- Browser, after close (#1793): the ended page is accessible at phone and
  desktop widths and shows no denial text.
- PostgreSQL, Family authentication: unknown, malformed, Production-in-Testing
  and inactive codes each return 403 with one identical code
  page and no session; an unknown link and a link invalidated with its
  rehearsal return 403 with one identical link page; the pair-limit 429 and a
  repeat 429 render one identical page with a wrong code's words (#4305), after
  which the right code still signs in, and a limiter
  outage 503 one identical `unchecked` page for a right and a wrong code, with
  no private diagnostic, while the link that it suggests signs in.
- PostgreSQL, wrong codes from one network (#3753): once the allowance is
  spent, a right, a wrong and a malformed code get one identical 429 page and
  no session, while the emailed link, and the right code from another
  network, sign in. Pure: that answer never reads the code, and a wrong or a
  malformed code that itself reaches a limit gets one page, with a wrong code's
  words (#4305).
- PostgreSQL, access gates: an invalid setup marker gives `/admin/`, `/`,
  `/family/` and `/access/` the temporary-unavailability text, with
  `Retry-After: 5` on the Family routes.
- PostgreSQL, public help: configured access-denied help stays identity-free
  on both the code and link pages, and rejected codes stay byte-identical.
- Pure: each kind renders only its own text with `no-store` and, except
  `busy_link`, a fixed retry link, Admin's default text and route are
  unchanged, Admin 429 and 503 refusals render the temporary text while a 403
  keeps the default, and an unknown kind is rejected.
- Browser: the three new denial pages pass the accessibility and responsive
  component checks in Chromium, Firefox and WebKit.

## Checkpoint

Implementation, focused validation and the three
[review rounds](stewardship-family-denials-reviews.md) are complete; full
exact-head CI, DCO and protected delivery remain open. No deployment, release, live-provider write or database
deletion is authorized by this increment.

## Protected delivery

PR #101 delivered candidate `b1a174db`, two logical commits plus the receipt
of PR #99, whose tree `41aafe6c` is the retained commit-by-commit review
history on `pr/stewardship-family-denials-reviewed` (`f8393986`) plus exactly
that receipt, and is the landed tree. The three
[review rounds](stewardship-family-denials-reviews.md) were single-source
under the exemption and validated nothing; their low-severity notes were
taken where cheap. The pull request was marked ready before the candidate
was pushed. Exact-head ready-candidate CI `35759619635` and DCO passed all
25 checks, from 17:16:39 to 17:36:32 UTC on September 22, 2026 (19 minutes
53 seconds). Earlier runs on superseded draft heads stopped at the
draft-mode gates, and one was cancelled by the candidate push; none is
counted as acceptance. `origin/main` had no intervening commits since the
candidate's base `ed46c7ae`. Protected auto-merge landed as `aabcff6e` at
17:36:36 UTC and was verified on freshly fetched `origin/main`, whose second
parent's tree is the candidate's, before the next increment was committed.
This used the standing delivery authority, without deployment or release; no
real provider was contacted.
