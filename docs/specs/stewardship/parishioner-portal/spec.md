# Parishioner Family portal

The Family portal is a focused, mobile-first flow: authenticate, review/update
one Family, submit, receive confirmation, and end the session. It is not a
dashboard. Parishioner-facing language never mentions ParishSoft or exposes
internal reconciliation/review terms.

## Availability and entry

At `/`, the application evaluates configuration and campaign state before
showing a code form:

- restore review required: a neutral parish-branded maintenance message with no
  Family authentication or data access;
- closed for maintenance by an Administrator: a friendly "Sorry, the site is
  temporarily unavailable" page with the Administrator's optional message and a
  "Try again" link; no Family sign-in or form data access, and no Family answer
  is saved, although an open session can still be kept alive or ended (see
  [Family portal maintenance](../admin-portal/spec.md#family-portal-maintenance));
- unconfigured: "The system is not configured yet" with parish contact help;
- before start, in Production: a "This campaign hasn't opened yet" heading, the
  configured "Before the campaign" content and a "Check again" button; only when that
  content is empty does a notice naming the campaign and its start date
  ("*campaign name* opens on *date*.", the parish's civil date with no time
  zone) stand in for it, so the page never states the date twice;
- after close: a "Sorry, the campaign is over" heading and the configured
  "After the campaign" content; only when that content is empty does a
  notice ("*campaign name* has ended.") stand in for it, so the page never
  says twice that the campaign is over
  ([#3089](https://github.com/epiphany40223/parishkit/issues/3089));
- active: Family code entry; and
- no campaign, or one not yet open for another reason (being prepared): a
  neutral message under the heading "The form isn't open right now", with
  "Check again".

A campaign without a name is "The campaign" in these notices.

**A shared link's preview**
([#4404](https://github.com/epiphany40223/parishkit/issues/4404)). A parish
posts the site's address, and a chat or a social site shows a preview of it,
often for weeks. The page at `/` therefore names, for such a reader, the
campaign and the parish ("*campaign name* – *parish name*"), the parish as the
site, and one description: "Registered households: open your form with the
Family code from your invitation email or letter." They are the same before,
during and after the campaign, unlike the page's own title. They come only from
the site's configuration, so they never hold a Family's name, a code, a token
or an address. No other page has a preview: not a refused link's, not the form,
and not an outage's. A chat's or a social site's reader usually keeps no
cookies, so it is sent on from a valid personal link to `/` and shows the
preview of `/`, which names no Family. Without a current campaign, or when the
names can't be read, the page opens without a preview. There is no picture:
that would need a rule for its size and look.

These pages reveal no Family information. In Production, lifecycle state and
the resolved boundaries govern access. In Testing, the one current `draft`
campaign is treated as active solely for portal gating until its end, before
its start too
([Testing use of real credentials](../architecture/spec.md#testing-use-of-real-credentials));
the after page still applies from its end, and the Testing banner below remains
mandatory.
Admin page previews remain available outside the interval.
The restore-maintenance gate takes precedence over Testing mode, dates, codes,
tokens, and existing Family sessions. Enabling it revokes Family sessions; no
Family route accepts or buffers answers until the Admin completes state-aware
restore release. Live Production Family access resumes only when that release
produces an `active` campaign in Production. A released `draft` in Testing may
provide the Testing rehearsal access described below and follows the Testing
date-gating rule above; every other resulting state shows its ordinary no-
campaign, before-start, or ended page.

Staff can also open the Family form for a Family through
[Open form](../reports/spec.md#open-form), which posts a single-use
hand-off to `/family/assisted` and signs that tab in as the Family.

Manual credential generation, canonicalization, and generic denial follow the
[Family credential security policy](../architecture/spec.md#family-credential-security).
Friendly entry always removes ASCII spaces and hyphens before uppercasing and
validating exactly eight ASCII letters; digits and other characters remain
invalid. An entered candidate containing `I`, `L`, or `O` still follows the
ordinary lookup/denial path and is never found. One code and one link work in
both modes
([real credentials in Testing](../architecture/spec.md#real-family-credentials-in-testing)).
Every Family
request checks the session's mode and rehearsal epoch where applicable,
including keepalive and Submit.
Unknown, inactive, non-Parishioner, earlier-campaign,
and revoked codes use the same "This Family code cannot be found or used"
result and retry link, except after the campaign ends (see
[after the campaign ends](#after-the-campaign-ends)). That page, and the
rejected-link page below, show the parish's name and logo in the header as
the sign-in page does, so a Family that is stuck sees it is in the right
place ([#2597](https://github.com/epiphany40223/parishkit/issues/2597)); they
come from the site's configuration, never the code or link, and the campaign
is not named in the header. A throttled or unavailable attempt's page keeps
the neutral header.

Family email uses `/access/<opaque-token>`, not a code query parameter. A valid
token creates the same Family session and redirects immediately to a clean
wizard URL. The generic email URL points to `/`.

An unknown, revoked, rotated, earlier-campaign, or ineligible-Family token creates
no session and shows the same generic "This secure Family link cannot be found
or used" page with a link to manual code entry, except after the campaign ends
(below). Failed attempts follow the
[bounded authentication audit policy](../architecture/spec.md#identity-and-session-security);
successful logins remain individually audited. Because the token has 256 bits of
entropy, failures do not consume guessable-code counters; ordinary request-
abuse limits still apply uniformly through the
[secure-link anti-flood policy](../architecture/spec.md#identity-and-session-security).

A link that this limit refuses, because many were opened from one network at
once, usually works again within seconds, so its page (status `429`) doesn't
send the Family away to the Family code
([#3802](https://github.com/epiphany40223/parishkit/issues/3802)). Under the
heading "Sign-in is busy right now" it says "Many people are signing in at
once. Wait a few seconds, then choose Try again." Its one button, **Try
again**, opens the same address again; the page never tries by itself. These
words are shown only while the wait is at most 5 seconds (1 second with the
default limits); a longer one keeps the "Sign-in temporarily unavailable"
page. The refusal comes before the token is read, so every link gets the same
answer, valid or not. An address under `/access/` that isn't one segment of a
link token's characters can't be a link, so it is never offered again and gets
the "Sign-in temporarily unavailable" page
([SEC-R-002](../../security/spec.md#return-addresses)). The page holds only
the address the browser already asked for, and, like every `/access/` answer,
is never stored and sends no Referer.

A Family code sent from a network that has used up its
[allowance of wrong codes](../architecture/spec.md#family-credential-security)
is refused (status `429`) even when it is right
([#3753](https://github.com/epiphany40223/parishkit/issues/3753)). Under the
heading "Family codes are paused for now" its notice says "Too many wrong
codes were entered from this network, perhaps by other people. We didn't check
your code." Under the notice it says "Wait ten minutes, then try again. On a
phone, you can also switch off Wi-Fi and try again. If you got an invitation
email, try the personal link in it now." Without Wi-Fi a phone uses its mobile
network, which has an allowance of its own; the page already says that the
network is the reason, so this tells a stranger nothing new
([#4404](https://github.com/epiphany40223/parishkit/issues/4404)). It says "if"
because some Families get their code by post, and "try" because, though this
limit never refuses a link, a link opens the form only while the campaign is
open. Its one button, **Try signing in again**, opens the sign-in page. Ten
minutes is the allowance's whole window, so waiting that long is enough unless
more wrong codes come from there; the page doesn't give the time left, and
`Retry-After` is a backoff, usually shorter than that time. A right code that
the campaign doesn't admit at that moment, and a refused Open form hand-off,
count toward the allowance too.
The refusal comes before the code is read, so a right, a wrong and a malformed
code get the same answer. The sign-in page itself is never refused by this
limit. [Open form](../reports/spec.md#open-form)'s hand-off, which shares the
network's allowance, keeps the "Sign-in temporarily unavailable" page when it is
refused for too many attempts.

A refused code that itself reaches a limit (the one for one code tried over and
over, or the network's) gets the words of any refused code, "This Family code
cannot be found or used", with the parish's text and the retry link, but status
`429` and `Retry-After`
([#4305](https://github.com/epiphany40223/parishkit/issues/4305)). Waiting
doesn't help a wrong code, and the page tells nothing that the tries before it
didn't. An unknown, a malformed and a right code that the campaign doesn't admit
at that moment get the same page there. A right code that the campaign admits
signs in, however often a wrong one was tried, until the network's allowance is
used up.

The parish's access-denied text asks the Family to check its code, so it
stands only under a refused code or link, a code that itself reaches a limit
included
([#4293](https://github.com/epiphany40223/parishkit/issues/4293)). The page
for paused codes, and the one for an outage, end instead with "If it keeps
happening, call the parish office at +1 (202) 555-0100.", with the parish's
own number, or without one when it can't be read. So does the
[Family error page](../ui/spec.md#family-error-pages) for a denial. Here and in
the form's messages the number is
[a call link](../ui-conventions/spec.md#accessibility-and-client-behavior).

During an outage (status `503`) the "Sign-in temporarily unavailable" page
says what the outage stopped. A right and a wrong code or link get the same
page.

- For a typed code: "Sign-in is temporarily unavailable, so we couldn't check
  your code." and "Wait a few minutes, then try again." When only the store of
  the sign-in limits is away, emailed links still work, so it adds "If you got
  an invitation email, try the personal link in it now."
- For an opened link: "Sign-in is temporarily unavailable, so we couldn't check
  your link." and "Wait a few minutes, then open the link in your email again."
- Opening the sign-in page or the form sent neither, so that page names
  neither.
- An outage that stops the request before its page's own code runs gets the
  same words. That page reads nothing more, so it never has the number or the
  line about the invitation email.

An explicit Cancel and sign out action is available throughout: centered in
the button row of every editing page, and on Review drawn as a quiet link
at the end of the content, below the flow, while Submit takes Next's place
at the right of the row
([#3087](https://github.com/epiphany40223/parishkit/issues/3087)), so Submit
is Review's one emphasized action. On a phone the
row shows a [short form](../ui-conventions/spec.md#stepper-button-row) of
each label. When the form
has [unsubmitted answers](#form-state-and-navigation) it first asks the
Family, in a dialog, to confirm discarding them: "Discard your unsubmitted
answers and sign out?", "Nothing is saved until you submit. If you leave now,
the parish receives none of these answers." ("Keep working" is the safe
answer, and takes focus; where large text or page zoom makes the dialog taller
than the window, the question takes it instead, so the dialog opens at its top
([#4199](https://github.com/epiphany40223/parishkit/issues/4199))). After a Submit whose answer was lost, the parish may have them, so the
question is "Sign out before your response is confirmed?", "We could not confirm
that your response was submitted. If you leave now, the parish may not have your
answers.", also when the Family changed nothing. While a Submit is
[on its way](#form-state-and-navigation) the action is unavailable, and while a
sign-out is, Submit is. It then clears client
state, revokes the server session, and returns to `/`. In a session
[Open form](../reports/spec.md#open-form) started it returns instead to the
Admin portal's [Campaign Family directory](../reports/spec.md#campaign-family-directory),
where Staff open the next Family's form
([#3114](https://github.com/epiphany40223/parishkit/issues/3114)). The server
reads which it was from the session's own record of its opener
(`assisted_by_id`) before it ends the session, never from anything the
browser sends, so a Family's sign-out always returns to `/`. A sign-out that met an
update of the site leads to `/` too, where a notice says that it
[didn't finish](../admin-portal/spec.md#login-and-denial-behavior).

Sign-out ends only the session the form was drawn for
([#3207](https://github.com/epiphany40223/parishkit/issues/3207)). A browser
holds one Family session at a time, so a later sign-in in another tab (Open
form for another Family, or another household's link or code) takes its
place, and the earlier tab is stale. Every Family sign-in replaces the
browser's Family CSRF token (cookies are
[rotated at login](../architecture/spec.md#identity-and-session-security)),
and the form posts its sign-out with the token it was drawn with, so the
server refuses a stale tab's sign-out before the sign-out runs: it ends
nothing, the newer session keeps working, and no session, emailed Family
code or link changes. A sign-out with no token is refused the same way;
that is the safe failure, since a sign-out the server cannot tie to the
current session must not end it. So that the stale tab does not stop on the
[refused form's page](../ui-conventions/spec.md#forms-refused-before-any-view),
**Cancel and sign out** first sends the answer-free keepalive
below with the same token. If the server refuses it, the tab shows the
session-ended screen below with the reason for a session the server ended
first, and sends no sign-out. Any other answer, or none within ten seconds,
lets the sign-out go on, and the server's own check decides. That holds also
when the tab's own timer ends the page before the answer comes, since the
keepalive may have renewed the session: the sign-out then follows the check in
the background, and the session-ended screen stays, even if it fails
([#4234](https://github.com/epiphany40223/parishkit/issues/4234)). A sign-out
sent in the background is marked (`X-ParishKit-Sign-Out: background`): the server
checks its token and ends the session as for any other, but its answer changes no
cookie, since a slow one would take away the cookie of a sign-in made meanwhile. The
cookie left behind names an ended session, which admits nothing. The form
carries no other session identifier: the token check runs before the
sign-out does, so a second one could never decide anything.

### After the campaign ends

Invitation and reminder emails keep reaching Families after the campaign
closes, so a followed link must not read as broken (the Family portal
[keeps its emailed links working](../ui-conventions/spec.md#family-portal)).
Whenever `/` shows the after-close page above, a rejected `/access/<token>`
link or posted Family code shows that same page instead of the generic denial:
the "Sorry, the campaign is over" heading and the Administrator's "After the
campaign" content (or, without it, the ended notice), with no "Check again" link,
since nothing a Family can do changes the answer
([#2385](https://github.com/epiphany40223/parishkit/issues/2385)). That
content replaces the access-denied contact help on this page, so it is where
after-close contact details belong (the default text includes them). The
decision uses only campaign-wide state, never the submitted token or code, so
it cannot reveal whether a link or code was ever valid: every link and every
code, valid, revoked, unknown or malformed, gets byte-identical content. The
page shows no Family information, creates no session, writes nothing beyond
the ordinary failed-attempt accounting, and changes no emailed code or link.

Only the page body changes. The status stays 403 with `Cache-Control:
no-store`, and rate limiting, lockout, anti-flood and failed-attempt audit
behave exactly as for any rejected credential; a throttled (429) or
unavailable (503) attempt still shows its own page, as before the end. The
outer gates keep precedence: restore review, Administrator
[Family portal maintenance](../admin-portal/spec.md#family-portal-maintenance),
and an unconfigured site. Before start, while a campaign or its Testing
rehearsal is being prepared, and with no current campaign, rejected links and codes keep the generic
result. A link from an earlier campaign while a newer campaign is current
follows whatever the newer campaign shows at `/`: the generic result while
it is not yet ended, since the old link belongs to no campaign the portal is
showing, and the ended page once the newer campaign has ended too.

The close applies to Families only. Staff and Administrators can still
enter or replace a Family's response after the end through
[Open form](../reports/spec.md#open-form-after-the-campaign-closes)
([#2294](https://github.com/epiphany40223/parishkit/issues/2294)). That is
the only way past the close: it is bound to the Admin's hand-off and the
Family session it creates, never to the Family's own code, link or session,
which keep getting the after-close page above, and no emailed code or link
is invalidated or changed. A Family's own session that was open at the end
still ends at its next request, as before; the close revokes it. Its tab
[says that the campaign has closed](#form-state-and-navigation). A session
Open form started stays live through the close, so Staff entering a response
at that moment keep their unsaved work.

## Form state and navigation

There is no entry page: after successful authentication the form opens
straight away in both Production and Testing, so a Family following an
invitation never meets an unexplained extra click (#466). Only when the form
cannot be loaded, or the site is
[closed for maintenance](../admin-portal/spec.md#family-portal-maintenance),
does the page say so and offer a **Try again** button that loads it again.
A failed load is a failure
([UI-R-022](../../ui-conventions/spec.md#buttons-and-status),
[#3086](https://github.com/epiphany40223/parishkit/issues/3086)): its first-level
heading is "The form didn't load", a warning notice says what happened, the
full-width **Try again** button follows it, and **Cancel and sign out** is a
quiet link under it, so only one action is emphasized. Without a usable answer the
notice says "Your form couldn't be loaded. Check that you are online, then try
again in a few minutes.", since the page can't tell a lost connection from a fault or
an update of the site. When the server refuses, because it is busy or because a value
in the parish's records can't be used, it says "Your form can't be opened right now.
Please try again in a few minutes." Both end with whom to call, as the
[messages at Submit](#form-state-and-navigation) do
([#4292](https://github.com/epiphany40223/parishkit/issues/4292)).
Closed for maintenance has the heading of the
[maintenance page](../admin-portal/spec.md#family-portal-maintenance),
"Sorry, the site is temporarily unavailable", with the same button and link.
Keyboard focus moves to the heading.

The same screen shows when the form's own script, or the phone number or session
script it needs, never arrived, or stopped before it could load the form
([#4199](https://github.com/epiphany40223/parishkit/issues/4199),
[#4217](https://github.com/epiphany40223/parishkit/issues/4217)):
"Check that you are online, then try again in a few minutes.", and whom to call, as
above ([#4295](https://github.com/epiphany40223/parishkit/issues/4295)); the server
writes these words. Its **Try again** loads the whole page again. It
comes only once the browser has given the script up, so a slow connection never
flashes it, and never beside the notice that the browser is too old. It doesn't
say that nothing was lost: a phone may have reloaded the page by itself, and
answers not yet submitted are then gone. If the session ends while it shows, the
session-ended screen takes its place, unless the session script is the lost one:
**Try again** then leads to sign-in.

While the form loads the page says so
([UI-R-023](../../ui-conventions/spec.md#buttons-and-status),
[#4005](https://github.com/epiphany40223/parishkit/issues/4005)): the working
spinner and "Opening your form…", in a polite status whose room is kept, so
nothing moves. They come after half a second, so a quick load flashes nothing.
A load without a whole answer after 60 seconds, the limit of a
[Submit](#review-and-submission), has failed as above, and an answer that comes
later changes nothing. A phone that slept past the limit gives the load, or a
Submit ([#4217](https://github.com/epiphany40223/parishkit/issues/4217)), ten
seconds more, once, since its answer may be waiting. While **Try again** loads, the screen stays as it is, with
the words under the button, which is `aria-busy` and keeps the focus; the new
load has the same limit. **Cancel and sign out** works throughout: it ends the
load, so no form appears while the Family is signed out, and Try again is then
unavailable with "Signing out…" as its reason. The current form that a refused
[Submit](#review-and-submission) loads comes under that Submit's own words and
limit.

One server response supplies a normalized baseline/effective form payload,
the enabled step definitions, and the server-issued baseline reference defined
by [submission concurrency](../data/spec.md#submission-concurrency).
Only version/pinning metadata is retained for that baseline, never unsaved
answers. In-progress edits remain in JavaScript memory for
that tab only. They are not persisted to PostgreSQL, Valkey, localStorage,
sessionStorage, cookies, logs, or analytics. Refresh, tab close, logout, or
session expiry loses edits. The expiry warning states this consequence.

Once the form is dirty, in-application navigation and supported browser
page-unload hooks warn that unsaved answers will be lost. This warning does not
create a server or browser draft: preserving the requirement that nothing is
saved before final Submit is an explicit privacy trade-off.

A card the Family answered in this visit, All correct or Change details,
makes the form dirty too, until Submit succeeds
([#3733](https://github.com/epiphany40223/parishkit/issues/3733)): a Family
that finds everything correct changes nothing else, and could believe that it
has finished. An answer the page itself gives does not: an
[earlier visit's](#answering-each-card), or Change details where a field needs
the Family. Nor does a card put back as the form opened it. A form shown again
because its Submit [was refused](#review-and-submission) is dirty at once, since
nothing was saved. So a Family that
only looks around, that has submitted, or that comes back to a form whose cards
start answered leaves without a question.

Parish content may link to [hosted files](../hosted-files/spec.md). A hosted
document is served as a download (`Content-Disposition: attachment`), so
following its link saves or opens the file without unloading the form page
and its in-memory answers; hosted images appear inline in the content.
A deleted file's link shows a friendly "This file isn't available" page.

Active form interaction keeps the authenticated session alive without saving
answers, using the rate-limited
[activity keepalive](../architecture/spec.md#identity-and-session-security).
Passive presence polling does not extend the session, though each heartbeat
does advance the Family's durable
[engagement record](../data/spec.md#family-engagement) to the furthest form
step reached.

Five minutes before the session's nearer deadline, a warning notice shows
just above the sticky button row, part of the same bar (at the screen's
foot on a screen without the row), so it is in view wherever the Family has
scrolled; it takes no focus. A polite status says its words whole when it
appears or changes kind, then only the minutes left ("4 minutes left.") as
each minute passes. While **Stay signed in** shows, it adds "To stay signed in,
choose “Stay signed in” near the end of the page.", since who only listens doesn't
see the button ([#4229](https://github.com/epiphany40223/parishkit/issues/4229)).
It grows the bar upwards over the page: the page, the
scroll position and the bar's buttons do not move, and the page's scroll
padding grows with it, so a field that takes the focus or is typed in is
never hidden under it
([#3086](https://github.com/epiphany40223/parishkit/issues/3086)). With large
text, page zoom or a low window (a phone on its side with its keyboard open)
the bar always leaves room for a field: the warning's words scroll, by keyboard
too, **Stay signed in** stays in view, and the field being filled in is brought
above the bar as the warning appears
([#4199](https://github.com/epiphany40223/parishkit/issues/4199)). The band
itself does appear and close over what lies under it, which
[UI-R-011](../../ui-conventions/spec.md#controls-and-saving) does not allow;
Stewardship's UI conventions record it, with the reasons, as a
[named exception](../ui-conventions/spec.md#no-layout-shift). So a press
meant for the page never lands on the band, nor a double tap's second tap on
what was under it, a pointer press that starts inside the band's box within
half a second after it appears or closes is ignored. It counts down in whole
minutes:

- **The idle deadline:** "You'll be signed out in 5 minutes unless you keep
  working. Your answers aren't sent until you submit." Its **Stay signed in**
  button sends the keepalive at once (a press while an automatic one is
  under way waits for its answer); while it runs, the button is busy and a
  line above it says "Keeping you signed in…" beside the shared spinner
  ([UI-R-023](../../ui-conventions/spec.md#buttons-and-status)). When the
  returned deadline is more than five minutes away the warning closes;
  when the renewal brings the idle deadline up to the four-hour limit, the
  warning becomes the four-hour one below. Either way keyboard focus, if it
  was on the button, returns to where it was before the button, or else to
  the page's heading. A refused keepalive ends the session as below; any
  other failure keeps the warning and says, above the button, "Your session
  couldn't be extended. Check your connection, then try again.", and the
  automatic keepalive is then retried about 30 seconds later rather than
  five minutes later, so a Family who keeps working stays signed in. No
  answer within 30 seconds says the same; one that still comes later closes
  the warning, but never brings back a form that has ended or was submitted
  ([#3785](https://github.com/epiphany40223/parishkit/issues/3785)).
- **The four-hour limit,** when it is the binding deadline (the idle
  deadline, which never passes it, has reached it): "You'll be signed
  out in 5 minutes, when your session reaches its four-hour limit. Your
  answers aren't sent until you submit." There is no Stay signed in button,
  since nothing can extend that limit. Only this warning mentions it.

On a form that can live into the campaign's close, a warning notice above the
form says until when it can be submitted: "You can submit until midnight
tonight. Nothing is saved until you submit."
([#3732](https://github.com/epiphany40223/parishkit/issues/3732)). Such a form's
session has its four-hour limit in the campaign's last hour or later, so it was
opened within about five hours of the end. The time is the campaign's end in the
browser's own zone and the parish's clock style ("until 9:00 PM"), or "midnight
tonight", which it is wherever the browser shares the parish's zone. The server
alone decides, by sending the end with the page and with each presence beat's
answer (`closes_at`).

- **Nothing moves** ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).
  The notice is in the page from the start. When the end is moved away, the next
  beat clears it, within about 30 seconds, and its room goes with the next page
  the Family opens. When the end is moved near while another form is open, the
  notice shows from the next page too.
- **Heard once,** with the first heading, as the
  [standing notices](#testing-mode) are.
- It is not shown where the end does not close the form: in a Production
  session Open form started. It goes with the form, on the thank-you page and
  the ended screen.

When the session ends, the form is emptied and the screen says so: its one
first-level heading is "Your session has ended", which takes keyboard focus;
in Testing it sits below the Testing banner, which is always the top-most
bar. A single error notice gives the reason, as far as the tab knows it:

- the idle deadline passed: "You were signed out after an hour without
  activity.";
- the four-hour limit passed: "Your session reached its four-hour limit, so
  you were signed out.";
- the server ended it first: "You are no longer signed in. A response may
  have been submitted, or you may have signed out or signed in again, in
  another tab or window. Sign in again to see what was saved and change it.
  On a shared computer, another household may still be signed in." (Tabs of
  one browser share one sign-in, so an accepted Submit in another tab ends
  this one's too, as the [data spec](../data/spec.md#last-submit-wins) says.
  Signing in again, even for another household, takes the place of the
  session open in that browser, so the tab's own sign-out ends nothing.);
- the campaign has closed: "The campaign has closed, so this form can no
  longer be submitted.", as below.

The notice then says "Answers you had not submitted were not saved.", which is
also true for a Family whose form shows the answers of an earlier response, or,
after an uncertain submission, "If you just submitted, sign in again to check
your last submission time." A line says how ("To continue, use the personal
link in your invitation email, or your Family code.") above a full-width
**Sign in again** button to the sign-in page, the Family code page
([UI-R-003](../../ui-conventions/spec.md#pages-and-navigation)).

**The campaign closes during the form.** A refused presence beat, keepalive
(Cancel and sign out's included), form load or Submit answers 403 with the
reason `campaign_closed`, instead of its general answer, once the
[after-close page](#after-the-campaign-ends) is what `/` shows, so an end moved
earlier reads the same
([#3732](https://github.com/epiphany40223/parishkit/issues/3732)). When a
session is refused does not change, but a Submit admitted just before the end
and stored just after it is refused this way too, not as an internal error. Only
a browser holding a session of the current campaign, live or ended, gets the
reason: without one, with one the end does not close (Open form's in
Production), or with a stale token, the answer is the general one. So it is once
the [hourly cleanup](../admin-automation/spec.md#maintenance-task) has deleted
the session, which for one that the close ended is no sooner than 15 minutes
later; the way back then leads to the after-close page. The reason carries the after-close
page's own content and nothing about the Family. While the portal is
[closed for maintenance](../admin-portal/spec.md#family-portal-maintenance),
only the keepalive gives it, and during a restore review none does: the others
answer 503, as for any Family.

The ended screen then has the after-close page's heading, "Sorry, the campaign
is over", and the reason above, even within a minute of the tab's own deadline.
A tab that slept past its own deadline as well gives that deadline's reason, as
its timer needs no answer from the server; **Sign in again** then leads to the
after-close page. The next line is the same as above, or, after an uncertain
submission, "If you just submitted, your response may have been received. The
parish office can check." The parish's "After the campaign"
content, which holds its contact details, stands in place of how to sign in
again, which could not work. Without that content the screen says "If you have
questions, call the parish office at +1 (202) 555-0100.", with the parish's own
number, or "contact the parish office." without one. A page whose Submit was
accepted keeps its thank-you page.

In a session [Open form](../reports/spec.md#open-form) started, the reader is
Staff, whose way back is the Admin portal, not a Family code
([#3096](https://github.com/epiphany40223/parishkit/issues/3096)). The screen
is the same but for these words:

- the server ended it first: "You are no longer signed in to this form. You
  may have submitted it, opened this or another Family's form, or signed out,
  in another tab or window, or you may no longer have access to Open form."
  (Opening a Family's form again takes the place of the one open in that
  browser.);
- after an uncertain submission: "If you just submitted, choose Open form
  again to check the last submission time.";
- how to go on: "To continue, choose Open form again in the Admin portal.",
  above two full-width buttons, as on the
  [thank-you page](#review-and-submission): **Return to Campaign Family
  directory**, the primary, where Open form is, then **Return to the Admin
  portal**, to the Admin portal's Home
  ([#4332](https://github.com/epiphany40223/parishkit/issues/4332)). A reader who
  has lost access meanwhile is refused at the directory or signed in again first,
  as for any Admin page.

Reloading a tab whose Open form session has ended, or pressing Back to it
after either button, opens `/family/` with no live session,
which leads to the Family code page as for any ended session
([#3114](https://github.com/epiphany40223/parishkit/issues/3114)). This is
deliberate. The server knows that Staff opened a session only from that
session's own record, and a reloaded tab's request may carry no session
(signing out gives the browser a fresh, empty one), the session of a later
sign-in in the same browser (another Family's form), or one already purged,
so the page treats every ended session alike rather than guess. A mark the
browser kept (a query parameter, a cookie or stored state) is never used: a
Family sent such a link, or using a browser that kept the mark, would be
shown Staff's words and a link to the Admin portal. Staff's ways back are the
ended screen's buttons.

The tab shows the screen when its own timer runs out, or as soon as
the server answers one of its requests (a form load, Submit, keepalive,
including the one **Cancel and sign out** sends first, or the presence beat
it sends every 30 seconds while visible) that the session has ended, so a
session the server ends early, such as one
[Open form](../reports/spec.md#open-form) started whose opener has lost Open
form, ends within about 30 seconds even while the Family is only typing. A
tab that a later sign-in in the same browser has replaced gets the same
refusal, since its CSRF token is no longer the browser's. A tab also sends a
beat at once when it comes back into view, unless one is still on its way, so
whoever returns to a replaced tab doesn't go on reading the first household's
form ([#4331](https://github.com/epiphany40223/parishkit/issues/4331)). That
beat is no activity either, and one that fails, as without a connection,
changes nothing. A refusal within a minute of a deadline is read as that
deadline passing, since the tab's clock trails the server's by the time the
page took to load and start, which on a slow phone can be many seconds. A page
whose deadlines cannot be read gives the server's reason. A question the form
was asking closes unanswered and changes nothing.

The server may have renewed the session although the page doesn't know it: a
keepalive's answer can be lost, or still be out, when the page's timer reaches the
idle deadline. When one sent within the last hour has no answer, and no later
answer settled it, the page also sends one sign-out in the background, and the ended
screen stays, even if that fails
([#4242](https://github.com/epiphany40223/parishkit/issues/4242)). So on a shared
computer nobody can open the form with that session. A keepalive that arrives after
the sign-out is refused, and the page sends none once it has ended. No such
sign-out goes when every keepalive was answered, also with an error, or none was
sent: a duplicated tab shares the session, and the Family may be working in the
other one. For the same reason a tab that is hidden at the deadline sends none, then
or when it is shown again: losing answers would be worse than a session that rarely
stays open for up to an hour. Nor does one go at the four-hour limit, which nothing extends, after a
refusal, or after an accepted Submit. While a Submit is on its way the sign-out waits
until it is answered or given up, since it could get the Submit refused; a page left
before then sends none.
**Cancel and sign out**, once pressed, sends
[its own](#availability-and-entry).

From the press until the answer comes, the page shows that it is working
([UI-R-023](../../ui-conventions/spec.md#buttons-and-status),
[#3736](https://github.com/epiphany40223/parishkit/issues/3736)). Submit
itself shows the working spinner and "Submitting…" in place of its label, since
the button row is always on the screen; it is `aria-busy`, keeps its name and
the focus, and takes no second press. The button has room for both from the
start. Back and Review's edit buttons are disabled.
A polite status, "Submitting your response…", stands under Cancel and sign out,
which is unavailable with that as its reason
([UI-R-013](../../ui-conventions/spec.md#controls-and-saving)): its question
would say that the parish receives none of the answers, which may be untrue.
Submit is unavailable in the same way from a sign-out's confirmation on
("Signing out…"), since leaving would drop the request and its answer.
Leaving the page while a Submit is on its way or in doubt always brings the
browser's own warning. Nothing moves (UI-R-011). A Submit without a whole
answer after 60 seconds (ten more, once, for a phone that slept,
[above](#form-state-and-navigation)) is abandoned and is uncertain, as one whose
answer was lost: the message below says so, the controls work again, and an answer that comes later changes
nothing on the page. The page never tries again by itself, so that the Family
sees that the first try is in doubt; trying again cannot save twice.

Once a web thread has the request, the server answers before that
([#3753](https://github.com/epiphany40223/parishkit/issues/3753)). Opening the
form and Submit work one at a time with the rest of the site's work, under the
[work-order lock](../architecture/spec.md#work-order-lock-scope), and each
request waits at most 25 seconds for it. A longer wait ends in the definite
"please try again" answer (status `503`): nothing was saved, the form stays
open, and the same answers can be sent again. The limit ends when the lock is
granted, before the request reads or writes anything, so a Submit that has
begun saving is never ended by it. No other work has this limit. It gives each
web thread back after 25 seconds but doesn't keep threads free: one long holder
of the lock can still fill them all, and a request then waits for a thread
first.

A request that meets a
[settings change being applied](../data/spec.md#parish-and-integrations) waits
up to 5 seconds for it and then goes on: the sign-in page, a code, a link, the
form's page, opening the form and Submit. At most 4 requests in each web
process, and at most half its threads, wait so at a time; one more is told at
once to try again, as is one whose wait runs out. The form's checks of its session don't
wait, since they come again by themselves.

While the session lasts, a Submit that gets no answer leaves the form open
with a message: "We could not confirm that your response arrived. Keep this page
open and choose Submit again; sending it twice does no harm." Two tries never save
twice, also when the first arrives after the second: they run one at a time, and the
accepted one ends the session, so the other is refused
([#4292](https://github.com/epiphany40223/parishkit/issues/4292)). It doesn't offer
to sign in again (or to choose Open form again), which ends the form still open, and
with it the answers if the first try never arrived.
It stays the message when a later try is refused, because the first may have
been accepted.
That message, and the one for a Submit the server definitely refused ("The
response could not be submitted. Your answers are still on this page;
please try again."), ends with whom to tell when trying again does not help: "If it
keeps happening, call the parish office at +1 (202) 555-0100.", with the
parish's own number ("contact the parish office." without one), or, in a
session Open form started, "If it keeps happening, tell an Administrator."
Either message, and the one for a Submit while the portal is closed for
maintenance, is a warning
([UI-R-025](../../ui-conventions/spec.md#buttons-and-status)) and takes focus,
as a refused field's does, so it is in view at the top of the page however far
down Submit was pressed
([#3317](https://github.com/epiphany40223/parishkit/issues/3317)).
The one for the closed portal starts with "Your response was not sent yet: this site
is temporarily closed for maintenance.", or with "This try was not sent" when an
earlier Submit may have arrived or the phone slept during this one, and then says
that the answers are still on the page and how to keep them
([#4292](https://github.com/epiphany40223/parishkit/issues/4292)).
The message for refused fields is a warning too: "Your response was not sent yet.
Please correct what is listed here, then submit again."
([#4292](https://github.com/epiphany40223/parishkit/issues/4292)).
It links to each field, named by its label and, for a
Member's, first by the person ("Alex Sample: Email address (optional): …"), since
two Members can have the same field refused
([#4229](https://github.com/epiphany40223/parishkit/issues/4229)).

Each step is its own page. Back/Next controls preserve the in-memory state,
move focus to the step heading, and never send the response; Next on every page
but the last first checks only the current page and keeps the Family there with
inline errors and focus on the first unanswered question, scrolled into view
with its label and its message above the sticky navigation. Each problem is reported once: a
question with its own visible error line (the red outline and message under it)
gets no second notice, unless Review moved to its page (below). Otherwise only a
problem with no error line of its own, such as a page not yet gone through, gets a note
beside the navigation buttons, which also describes the focused control for
assistive technology. When more answers on the page need the Family than the
focused one, a screen reader also hears how many ("2 more answers on this page
need checking."), in a note that is not seen. On Next it says only that, since
the focused question's own error is read with it; Enter on a card's answer that
already has focus, where nothing else would be read, names the question too.
The unseen note goes as soon as any answer changes, so it never says what is no
longer true. There is no visible summary, a
[recorded exception](../ui/spec.md#exceptions) to UI-R-015
([#3097](https://github.com/epiphany40223/parishkit/issues/3097)).
Only a choice group (share methods) is outlined in red, never a whole section.
The context line's "Step N of M" names the current step (screen readers also
hear its title), and a segmented [step bar](../ui-conventions/spec.md#step-bars) like the
setup wizard's has one button per step: each is named "Step N of M: name" with
its status ("Current step", "Completed" for a page already opened, or "Not
done yet"), shows the same words in a tooltip on hover or keyboard focus, and
jumps to that page on click or tap. "Review and submit" is never "Completed",
since only Submit completes it
([#3780](https://github.com/epiphany40223/parishkit/issues/3780)). Every
Family, first-time or returning, must view every page in the current visit
before Review opens, so the bar never jumps ahead: segments
up to and including the furthest page reached stay available (a Family can go
back and then forward again to where it was), while later segments and "Review
and submit" are marked unavailable (`aria-disabled`, named by their place and
title, and described to assistive technology and in the tooltip as "Not
available yet. Use Next to continue."),
and activating them by pointer or keyboard only shows that same note beside
the navigation buttons (a phone tap shows no tooltip), cleared by the next page
change. Next moves forward one page at a time. The rule is enforced in the
browser; the server does not track which pages were viewed. Once every page has
been viewed, every segment is available. Testing and Production behave the same. Review (the last segment,
or Next on the last page) also requires every page to have been
viewed: otherwise it opens the first page not yet viewed and says so. It then
checks every page and, if an answer is missing, opens that page and focuses the
question, so the response cannot be completed until all steps are done.
Because Review may change pages, its note always names the question and its
page ("Please check “First name” on the “Alex Sample” page."), then any count
of more answers, for screen readers only, and describes the focused control. All
of it but the count is seen when the question has no error line of its own. When
it has one, and Review moved to another page, a Member's name may be off the
screen, so the note shows whose page it is and no more ("Please check the “Alex
Sample” page."): a parish's own question may be longer than a phone's screen
([#4303](https://github.com/epiphany40223/parishkit/issues/4303)). On the page
that was open already, the one-notice rule keeps such a note for screen readers
only. Once an answer changes it is gone for everyone; the button row is then as
low as before, and the page keeps what height it needs for the answers to stay
where they are. Browser
Back/Forward move between pages. Every page shows the
Family's name (for example "The Squyres Family") so the Family can confirm the
right household is open, in one quiet context line with the step ("The
Squyres Family · Step 3 of 9") above the step bar; ParishSoft's mailing name
and the session deadline are not shown. Each page's subject ("Welcome",
"Alex Sample", "Review and submit") is its one first-level heading, below the
step bar, and takes focus when the page opens; the header names the parish and,
beneath it, the campaign
([#2648](https://github.com/epiphany40223/parishkit/issues/2648)). Browser
history cannot resubmit or expose a completed form.

The browser tab's title starts with that heading, then the campaign's title
("Review and submit · Stewardship 2027"), also on the thank-you page, the
session-ended screen and those without a form
([#4229](https://github.com/epiphany40223/parishkit/issues/4229)). On a Member's page
it says "Household member", never the name: the browser keeps titles in its
history, and others may use the computer.

A Member is called by first and last name. When two listed Members have the
same one when the form opens, their page titles, step-bar names, Review panels and the notes about
them add the suffix ("Sam Example Jr."); if the suffixes don't tell them all
apart, also the birth year ("Sam Example (born 1950)"), even when it leaves two
of three alike; if that helps nobody either, the name stays as it is
([#4180](https://github.com/epiphany40223/parishkit/issues/4180)). With the census
the addition follows what is typed in those Members' fields; names that typing
makes alike, and a New Member's, get none. This is only
how the form calls them: it is not stored, compared or a change, and it makes no
open form out of date. A form without the census receives the suffix or year only
inside the name shown, for these Members alone, and never a whole birth date
(`responses/member_names.py`).

Pages are action-first, because many Families answer on a phone. The Back/Next
bar (Back to edit/Submit on Review) is sticky at the bottom of the screen, so
the next action is always one tap away. It is the
[stepper button row](../ui-conventions/spec.md#stepper-button-row): Back at
the left, Cancel and sign out centered, Next (Submit on Review) at the right,
on every step including Welcome. On a phone it stays one line, showing
Back, Sign out and Next (Back and Submit on Review), while each button keeps
its full name for assistive technology. Next (Submit on Review) is the
page's one filled, primary button; Back and Cancel are quieter. Parish-written
text is always shown in full, exactly as the Administrator wrote it, with no
"Read more" collapse; only its headings are drawn lower, so that none
outranks the page's own heading (the highest becomes a second-level heading,
the rest keep their order beneath it), and the stored text is unchanged.
Their sizes step by 1.25: the text, a second-level heading, the page's own
heading. Lower levels are the text's size in bold, muted from the fourth
([#3097](https://github.com/epiphany40223/parishkit/issues/3097)).
Occasional field help (phone formats, death-date review, the email opt-out)
sits behind a small "i" toggletip beside the label: the shared ParishKit
toggletip ([family components](../../ui-conventions/spec.md#family-components)),
which opens on click, tap, Enter or Space, never on hover, closes with Escape,
a press elsewhere or focus moving on, and floats over the page, moving
nothing. Its target is 44 px square and covers no part of another control or
label ([#3097](https://github.com/epiphany40223/parishkit/issues/3097)).
Help that every Family needs stays visible, including the birth-date Unknown
explanation below and the pledge's "intention only" statement.

Optional campaign images appear when the Admin has set them for the current
campaign: a small icon (about 96 CSS pixels) above the heading of the
Welcome, Member, financial and closing pages.
The wide campaign banner is used in emails only, not on the Family pages. They are
decorative (empty text alternatives), since the headings and text already carry
their meaning, and scale down to fit a phone screen.

Steps are assembled from enabled modules, in this built-in order. An
Administrator can give steps 2 to 7 [another
order](../family-page-designer/spec.md#the-page-list), with steps 2 to 4 as one
block, and put [pages of the parish's own](../family-page-designer/spec.md#own-pages)
among them:

1. Welcome and prior-submission status.
2. Family census, when enabled.
3. One Member page per current active Member when census or Ministry
   stewardship is enabled; its census and Ministry subsections appear only when
   their respective modules are enabled. The pages, and Review's panels, are in
   [household order](../ui-conventions/spec.md#order-of-a-familys-members)
   ([#3259](https://github.com/epiphany40223/parishkit/issues/3259)). The order
   follows ParishSoft's records, never an edit on the form, and a page is
   found by its Member, so a refresh that reorders the pages keeps the Family
   on the same Member's page with the same answers. The Member census introduction
   appears at the top of the first Member page only. The Ministry
   introduction appears once, on the first Member page with Ministry
   choices, just above that Member's Ministry participation card, which it
   describes (above the open Ministry choices of a Member without a card);
   a Member who moved out or died never shows it
   ([household question](#household-question),
   [#3051](https://github.com/epiphany40223/parishkit/issues/3051)). Their defaults are
   one short paragraph each. On a 390×844 phone with the default
   introductions, the page's first control is visible without scrolling; on
   a page with a summary card, the whole All correct answer is, also when
   the card lists one or two marked fields (option (a) on
   [#2680](https://github.com/epiphany40223/parishkit/pull/2680),
   Administrator, 2026-12-05).
4. Add and fully edit proposed Members, when census is enabled, including their
   enabled census and Ministry subsections.
5. Financial stewardship, when enabled.
6. Closing, a content-only page shown only while the campaign's closing content
   has visible text; [deleting the page](../family-page-designer/spec.md#the-page-list)
   removes its text, and so the step.
7. Additional information, when enabled.
8. Review and final Submit.

When the Family has submitted before, the welcome page opens (above the
Family's name and step, below the Testing banner) with "You last
submitted your renewal on DATE AND TIME. You can review, change and submit
again as many times as you like; your most recent submission is the one we
use." The time is shown in the browser's own time zone, as every Family
page time is
([#2681](https://github.com/epiphany40223/parishkit/issues/2681)); only when
the browser cannot read the submission's instant does the server's wording,
in the campaign's time zone, stand in. In Testing mode it reports
the Testing submission from the current rehearsal; live submissions and other
rehearsals never count. Families that have never submitted see no banner.

A parish can [switch off](../family-page-designer/spec.md#switches-for-the-three-boxes)
each of the form's three "cannot" boxes, and have "cannot attend" on another page.
This spec describes the form with all three on and that one here. A parish can also
ask [questions of its own](../family-page-designer/spec.md#own-questions) on most
pages; that section says how the form and Review show them.

The page shows its "Welcome" heading, then the parish's welcome text,
always in full, then the page's one answer in a panel headed "Attending Mass
and prayer services"
([#3091](https://github.com/epiphany40223/parishkit/issues/3091)). When the
parish's text opens with its own heading ("Welcome to …", as the default
did before #3091), that heading shows and the page's "Welcome" is only for
screen readers and focus, so two are never shown in a row. In the panel the
Family may check "Because of physical limitations, I/we cannot attend Mass
or prayer services at this time." The answer is recorded with every response
(unchecked by default, prefilled on a repeat visit), shown on Review when
checked, and reported to Staff; it is never written to ParishSoft.

Under that panel, as the page's last line, a quiet line says "On a shared
computer, sign out if you leave before you submit."
([#3737](https://github.com/epiphany40223/parishkit/issues/3737)): closing the
browser usually signs a Family out, but
[not in every browser](../architecture/spec.md#identity-and-session-security).
It names no button, since a phone's says only "Sign out". It is not shown in a
session [Open form](../reports/spec.md#open-form) started, where signing out
leaves Staff's own Admin sign-in as it is.

The sign-in page shows only its title, the parish's short sign-in
instructions, the code field and, under Continue, one fixed help line: "Can't
find your code? It's in your invitation email or letter. The email's link
works too." A Family without email gets its code in a letter that the parish
writes ([#4383](https://github.com/epiphany40223/parishkit/issues/4383)). The
line under the field says "8 letters, no numbers": it stays one line at 320 px,
and leaves where the code is to the help line, which also describes the field
to a screen reader. A code of another form is not sent: the browser says so in
its own words, followed by "8 letters, no numbers", and the typed code stays in
the field ([#4048](https://github.com/epiphany40223/parishkit/issues/4048); the rule is in
[Family credential security](../architecture/spec.md#family-credential-security)).
The page's script turns a pasted no-break space or long dash into a plain one, and
a period, comma, colon, semicolon or quotation mark, straight or curly, into a
space, since a letter may print the code at the end of a sentence
([#4474](https://github.com/epiphany40223/parishkit/issues/4474));
without JavaScript such a code is refused so too. Parish contact details appear
on the page for a refused code or link instead (after close, in the "After the
campaign" content; see [after the campaign ends](#after-the-campaign-ends)). Family pages
say "sign in" and "sign-in", never "login"
([#3089](https://github.com/epiphany40223/parishkit/issues/3089)). The title
is "*campaign name* sign-in", using the name the
Administrator set in Campaign settings. A campaign without a name falls back
to its modules: "Family stewardship sign-in" (Ministry or financial
stewardship), "Family census sign-in", or "Family stewardship and census
sign-in"; with no current campaign it is "Family sign-in".

Values differing from current source data use an icon, text label such as
"Your updated value," and styling; color alone is insufficient. A source
conflict does not show the hidden current value. It says that the Family's
previously provided update remains pending and may be edited.

## Common validation

Client validation runs on blur/change and at step navigation. Invalid fields
show an accessible inline message and error style: a line directly under the
field, above the field's status line (a Member field shares one line,
below), in the error color with a circled mark (never color alone). A
Member's field has one line for both: its status (Updated, "Not available in parish records." or
"Your requested change is awaiting parish review.") gives way to an error and
returns when the error clears, the
[recorded exception](../ui/spec.md#exceptions) to UI-R-015
([#2668](https://github.com/epiphany40223/parishkit/issues/2668)). The line always keeps
room for the longest message or status its field can show, at each width and
text size, and no more
([no layout shift](../ui-conventions/spec.md#no-layout-shift)); that room is
most of the space before the next field, whose label follows closely
([#3097](https://github.com/epiphany40223/parishkit/issues/3097)). The
browser's message names the field ("Enter a first name.", "Choose a
country."), except one short line for a pasted tab or other control character
("Retype as plain text."), for which nearly every field keeps room. A server refusal takes the same line, in place of the browser's
words both on the page and for a screen reader, and its room stays once the
Family corrects it; so does the line of a refusal of a whole Member, at the
top of that Member's section. A status line that comes while the Family types
moves what follows by its own line only. The field's error border stays
visible inside its focus ring
([#2598](https://github.com/epiphany40223/parishkit/issues/2598)). Final
Submit repeats all validation server-side against the latest
campaign/schema/authorization.

Text is Unicode-normalized, whitespace-trimmed where appropriate, length
bounded, and preserved without altering meaningful punctuation/case. In a name
or other plain text about a Member, and in the home address, each run of white
space that the Family types, a no-break space too, becomes one space at Submit,
because the difference can't be seen on the lists that Staff type from
([#3717](https://github.com/epiphany40223/parishkit/issues/3717)). A field left
as the form drew it is stored as it was drawn, so it makes no change, whatever
spaces ParishSoft or an earlier answer has there; the home address, and a New
Member, count as one field. The same holds for what Staff type in the Census
changes list's **Edit** and **Add**: a value left as Edit drew it is stored as
it was. Stored answers are never rewritten, and notes and
additional information keep their spaces. In the same fields, and by the same
rules, a curly apostrophe (’ or ‘), which a phone can type and which looks like
the straight one (') on those lists, becomes the straight one. So a value that
differs from ParishSoft's only by a curly one is no change. Where ParishSoft
itself has a curly one in the field, or in that part of the address, what is
typed on the form or in Edit keeps its own sign: a straight one typed there is a
change, as any other correction is. An Add, which no refresh checks, always gets
the straight one
([#4391](https://github.com/epiphany40223/parishkit/issues/4391)). Emails
use syntax validation and case-insensitive normalized comparison. The page checks
an address by nearly the server's rule, never a stricter one, so Next stops at one
without an ending (`bob@gmail`) or with a misplaced dot, not Submit. One the form
came with, left alone, still passes Next wherever the browser's own rule takes it,
and Submit checks it
([#4292](https://github.com/epiphany40223/parishkit/issues/4292)). An email address
is also read as it looks: invisible format characters (Unicode Cf), such as a
zero-width space copied from a web page, are dropped in the browser and on the
server, and from what Staff type in **Edit**, before it is checked and stored.
ParishSoft's own address left as the form drew it stands as it is, so it makes no
change; an earlier answer that holds one is stored clean at the next Submit. Other
text keeps these characters, which emoji and some scripts need, but a required name
with nothing else in it is a blank one
([#4365](https://github.com/epiphany40223/parishkit/issues/4365)). Phone input
accepts international formats and stores a normalized value plus display form.
A number is read as it looks: direction marks and other characters that nobody
sees, which a phone's contacts put round a copied number, are dropped, and
spaces and dashes that only look plain become plain, in the browser and again on
the server ([#4010](https://github.com/epiphany40223/parishkit/issues/4010)).
A changed US number is sent as the form shows it, "+1 (502) 555-0122", so Staff
read and type what the Family reviewed. Any other is sent as the field holds it
when it is typed: one from abroad, one the form can't read, and one with an
extension, which formatted can be longer than the 25 characters ParishSoft
takes. The same number typed in
another spelling changes nothing
([#4448](https://github.com/epiphany40223/parishkit/issues/4448)).
Dates use unambiguous controls, cannot be impossible/future where prohibited,
and respect Member birth/death ordering. A birth date or date of death before
1900 is refused in the browser and on the server, since a computer's date field
takes a year typed as 85 for the year 85: "Type all four digits of the year (1900
or later)." The form never guesses the century. A birth date that is ParishSoft's
stands while the Family leaves it alone, whatever it is; one from an earlier
answer is asked for again, at its field
([#4010](https://github.com/epiphany40223/parishkit/issues/4010)). Money accepts nonnegative USD to two
decimal places and a documented maximum suitable for reporting.

The code, email, phone and name fields turn off a phone's automatic correction,
and the email field also its capitals and spelling marks
([#4048](https://github.com/epiphany40223/parishkit/issues/4048)). Fields for
ordinary words keep them. Shown elsewhere on the form, in headings, on the
summary cards and on Review, a name, an address, an email address or a phone
number stays as it was written when a browser
[translates the page](../ui-conventions/spec.md#language-and-localization).

The form keeps a field's value as it is typed or filled in, also when what fills
it (an extension, say) sends the page only a `change` event and no `input`, so
what is sent is what the field shows
([#4207](https://github.com/epiphany40223/parishkit/issues/4207)). When both
events arrive with the same value, it is stored once; a drop-down is still checked
at its `change`.

Required-but-unknown fields offer an explicit Unknown/prefer-not-to-answer
choice where defined. An untouched blank is not equivalent to explicit
Unknown. Server errors return the user to Review with a summary linked to every
problem; an error about one Member as a whole or their Ministry choices names
that Member and links to their section.

## Family census

When census is enabled, show:

- envelope number, read-only;
- registration date, read-only, only when there is one;
- structured home address; and
- "opt out of regular parish emails."

The page, **Family information**, opens with the parish's census text, then
the summary card a Member's page has
([#3090](https://github.com/epiphany40223/parishkit/issues/3090)). Headed
"What the parish has", it lists the envelope number, the registration date
when there is one, the home address and the parish emails answer, each with
its mark (Updated, awaiting parish review, added by the parish), and asks
"Are these details right?". The answer is
[required](#answering-each-card). **Change details** shows the fields below,
after the card; **All correct** hides them and keeps every edit, which the
card then lists. The card opens on the answer an earlier visit gave it, when
that [carries over](#answering-each-card). Without one it asks, as a Member's
does, also when the home address or the opt-out holds an earlier answer,
awaits parish review or was added by the parish: the card lists that value
with its mark. It always opens on Change details when the address must be
completed or the server refused either one. It opens quietly: an address part
to complete shows its error by the usual rules, after Next or a refusal, and
clears as it is filled. Under All correct, a field with an error is listed
with it on the card, shown in the field yet or not, and Next opens Change
details on that field; while Change details shows the fields, they say it and
the card does not.

An address on one line, here and on Review, ends with its country's name as
the Country control shows it, never the code: "CA" reads as California
([#3587](https://github.com/epiphany40223/parishkit/issues/3587)). United
States is named too, so that a change of the country alone shows, and an
address with no country is not taken for a US one. A code the list does not
have stays a code.

How the household's card was answered is sent and stored like a Member's
([#3376](https://github.com/epiphany40223/parishkit/issues/3376);
Administrator, 2026-12-17), and changes nothing else that the Family submits.

The registration date
is ParishSoft's, read in each refresh
([background processing](../background-processing/spec.md#parishsoft-refresh),
[#3306](https://github.com/epiphany40223/parishkit/issues/3306)), and shows
as a calendar date, never moved by a time zone. A Family without one gets no
line, here or on Review, rather than "Not available"
([#3260](https://github.com/epiphany40223/parishkit/issues/3260)). A date
that a refresh brings or changes while a form is open is a source change like
any other ([Review and submission](#review-and-submission)).
The fields are in two
family panels, each with its heading, as on a Member's page
([#2690](https://github.com/epiphany40223/parishkit/issues/2690)):
**Home address** and **Parish email**, the opt-out. The home address's
status (Updated, "Not available in parish records.", "Please complete this
address." or "Your requested
change is awaiting parish review.") sits under its heading and keeps its
room while empty, so typing that brings the Updated mark moves nothing
below it.

**There is no mailing address on the form**
([#3274](https://github.com/epiphany40223/parishkit/issues/3274);
Administrator, 2026-12-15). ParishSoft's API returns a Family's home address
and never its mailing one, so the form could only show an empty block and
could not tell a Family what the parish has on file. *Rejected:* explaining
that on the form, which asks every Family to read about a limit of the
parish's software. The rules for what remains:

- **An earlier mailing change stays as Staff left it**, whatever its stage,
  when the Family submits again. The form shows no sign of it, so the Family
  can neither change it nor take it back; Staff work it as before
  ([Census changes](../reports/spec.md#pending-census-changes)).
- **Every stored response still has a mailing answer**, which the database
  requires. The server supplies it: the value of the Family's mailing change
  in force (the Reviewer's value once Staff edited it), so that the change is
  [left as shown](../review-pipeline/spec.md#family-resubmission), and blank
  when there is none. The Family's previous answer is not copied forward: it
  is not the value in force once Staff edited the change, so copying it would
  put their accepted change back To review.
- **"Same as home"** is a stored flag of earlier answers only. It stays while
  the two addresses match. A Family that then changes its home address keeps
  its earlier mailing change, at the old address, for Staff to decide beside
  the new home address.
- **A form open across the upgrade that removed it** (#3274) is refused with
  `reload_required` as for any other change of the form, and shows the current
  form; a mailing address typed in it is not an answer.
- **The form's data has no mailing field, and one that a Submit sends is never
  stored.** No page sends one. The Submit is refused, as for any answer the
  form does not ask for; only when the current form no longer asks about the
  household is it accepted, without any household answer. Until
  [#3285](https://github.com/epiphany40223/parishkit/issues/3285) the data
  carried the field, blank, for a tab that still ran the script of the release
  before #3274, and its answer was ignored. A form open across the upgrade
  that ended this is accepted with its edits. A tab from before #3274 can't
  draw the form any more, so the
  [deployment runbook](../../../guides/stewardship-deployment-runbook.md#upgrade)
  says which sites must upgrade in two steps.

The home address starts as ParishSoft's primary address of the Family
([#3257](https://github.com/epiphany40223/parishkit/issues/3257)), which the
[write test](../review-pipeline/spec.md#family-addresses) showed to be its
home one. The rules:

- **Tidied, not changed.** Runs of white space become one space, ParishSoft's
  second and third lines are joined, a US state's name becomes its code, and
  a US ZIP code takes ParishSoft's separate last four digits. The form, the
  old value Staff see and the submission check all use this one reading, so
  a Family that leaves the address as drawn changes nothing, however
  ParishSoft typed it. Only letter case is ignored in what the Family types;
  adding or removing a ZIP+4 is an edit.
- **Country.** ParishSoft gives none. The form shows United States only when
  the state is a US one and the postal code is a ZIP code or ZIP+4;
  otherwise Country shows none and the Family chooses. The country shown is
  never recorded as ParishSoft's: the old value names none. A Family that
  chooses another country, or chooses one the form could not tell, has made
  a change, which Staff see. Later visits show the country of its newest
  change while ParishSoft still has that address
  ([the rule](../review-pipeline/spec.md#what-the-reviewed-form-shows),
  [#3270](https://github.com/epiphany40223/parishkit/issues/3270)).
- **An address the form cannot take as drawn** (a part missing, a state or
  ZIP code it does not know, a country it cannot tell) is still filled in
  as far as it goes. Its status reads "Please complete this address." until
  the Family changes it, and Next names each part to complete, on that page.
  A part longer than its field takes is left blank, never cut. No address
  ever keeps the form from opening.
- **"Not available in parish records."** shows only where ParishSoft has no
  address record for the Family. A record with every part blank is a known
  blank: the fields are simply empty.

Addresses contain country, line 1, optional line 2, city/locality,
region/state, and postal code, in that order (#1777). Country comes first and
defaults to United States on a blank address, because it decides how the rest
of the address is asked for:

- **United States.** State is a drop-down of exactly the regions the server
  accepts: the US states, the District of Columbia, the territories, and the
  military AA, AE and AP. Each choice shows a readable name with its code, such
  as "Kentucky (KY)", and submits the code. The postal field is labelled "ZIP
  code" and takes five digits or ZIP+4.
- **Any other country.** State is free text labelled "State, province or
  region", and the postal field is labelled "Postal code". Both are optional
  and are checked only as bounded single lines.

Changing Country switches these controls in place, without moving the page,
and loses nothing typed: the region text and the US selection are each kept
while the other is showing, also after Review and Edit, so switching back
restores them. Typed region text the drop-down offers, as a code or a name
("ky", "Ky.", "Kentucky"), carries over to it on switching to United States.
A US region the list does not offer, such as free text from parish records,
stays shown and selected rather than being dropped, and its check asks the
Family to "Choose a state from the list.", as the server's refusal of a US
region it does not accept says too (#1785). The Admin census address editor
asks for an address the same way
([Census changes](../reports/spec.md#automatic-census-review)).

A country on its own never makes an address nonblank: an address whose other
fields are all empty is still "Not provided", even though Country shows a
country (United States unless the Family chose another). An address that has
other parts but no country shows no country selected, and its check asks for
one. The US rule is the parish's, not ParishSoft's (which stores any text);
the server and database apply the same checks whatever the browser shows.

"Opt out of regular parish emails" is a checkbox about the parish's regular
emails, such as the weekly bulletin. It starts from the Family's ParishSoft
`sendNoMail` flag ([#3273](https://github.com/epiphany40223/parishkit/issues/3273)),
so leaving it alone changes nothing. Ticking or unticking it is a change, with
ParishSoft's value beside it for Staff. Checked sends yes; unchecked
sends no, except that when the parish record has no flag, the status says
"Not available in parish records." and an unchecked box
sends no answer, so leaving it alone changes nothing there either
([#2668](https://github.com/epiphany40223/parishkit/issues/2668)). Its error
line follows the box's row, outside its label. The box may start ticked, so
its "i" tip speaks of a change, not a request: the parish follows up if the
Family changes it, and emails about this campaign do not change.
The email-opt-out answer becomes a manual census proposal for the parish's
source systems. Neither it nor the flag alters mail from this campaign
([who gets campaign email](../background-processing/spec.md#family-invitations-and-reminders)).
Because reminders go
only to Families without any live submission, a submitted Family receives no
later reminder anyway. The non-sensitive submission receipt is transactional
campaign mail and is still sent.

## Existing Member census

Every Member is clearly delineated by name. ParishSoft's household
relationship ("Head", "Spouse") is an internal parish designation and is not
shown to Families. For a non-terminal Member, census fields are:

- first and last name, required;
- prefix, middle name, suffix, nickname, and maiden name, optional;
- birth date, required or explicit Unknown;
- gender: Male, Female, or Unspecified;
- email, optional;
- home, mobile, and work phone, individually optional;
- marital status: blank/Unknown, Annulled, Divorced, Married, Single,
  Separated, or Widowed; and
- primary spoken language, optional: blank ("Not provided"), English, Spanish,
  or Another language with required text.

The language is optional since ParishSoft has none for most Members, and
asking every Family to answer it for every person held up their response
(Administrator, 2026-12-15, on
[#3258](https://github.com/epiphany40223/parishkit/issues/3258)). It follows
the other optional fields: a blank that stays blank proposes nothing, and
clearing a recorded language asks Staff to clear it.

A Member's page groups these fields in panels, each with its heading
([#2668](https://github.com/epiphany40223/parishkit/issues/2668)): for an
existing Member, first the [household question](#household-question), whose
heading is the question itself
([#3051](https://github.com/epiphany40223/parishkit/issues/3051)); then
**Name** (first, middle and last name, then a "More name fields" disclosure
holding prefix, suffix, nickname and maiden name), **About** the person (the
heading follows the first name as it is typed, on one line that ends in an
ellipsis for a long name, so typing moves nothing; then birth date, gender,
marital status and language), **Contact** (email, then mobile, home and work
phone), and then the Member's
[Ministry participation](#ministry-stewardship) card. A proposed Member has
no household question, so its page starts with Name. The page's own heading,
the Member's name, follows the first and last name the same way: one line
that ends in an ellipsis for a long name, its text still the whole name for
screen readers, so typing never moves the field being typed in
([#2679](https://github.com/epiphany40223/parishkit/issues/2679)). What tells two
Members with one name apart stays in sight at the end of that line; the ellipsis
takes the name before it. On a form without the census nothing is typed over, so
the heading wraps and shows the whole name
([#4180](https://github.com/epiphany40223/parishkit/issues/4180)).

An existing Member's page starts with a summary card, "What the parish has"
([#2668](https://github.com/epiphany40223/parishkit/issues/2668)): the
household answer, always first and in the words of the question's first
answer ("Household: Lives in this household",
[#3051](https://github.com/epiphany40223/parishkit/issues/3051)), then birth
date, marital status, language, email and mobile phone, and every other
field the form marks (Updated, awaiting parish review, or Added by the
parish), each with its mark. Each value stands beside its name, or under it
where the card is narrow for the text's size, as on a 320 px phone or with
larger text ([#3097](https://github.com/epiphany40223/parishkit/issues/3097)).
The card asks "Are these details right?",
answered **All correct** or **Change details**. An answer's words go under
its radio button where the card is too narrow for them beside it, as with
larger text on a phone. Change details shows the
household question and the Name, About and Contact panels directly after
the card; All correct hides them again, keeps any edit made meanwhile, and
the card then lists the edited fields as Updated. A field that shows an error
when All correct hides it is listed with that error, and the status line
asks the Family to fix it under Change details instead of saying "Marked
correct" (Next would stop on it anyway). Ministry participation follows
as its own card, built the same way
([Ministry stewardship](#ministry-stewardship)). On a page with the
Member's Ministry card, the status line names it before Next, so it never
tells the Family to move on while part of the page is still theirs to
answer ([#2997](https://github.com/epiphany40223/parishkit/issues/2997)):
All correct says "Marked correct. Ministry participation is next, below."
(shortened by the Administrator, 2026-12-10, on
[#2998](https://github.com/epiphany40223/parishkit/issues/2998)) and
Change details says "Change details below. Ministry participation is
next.", which mirrors it. These are always true, so the
page never guesses whether the Ministry card was answered. A Member whose
only Ministries are closed still has the card, and so these wordings. A
page without the card says "Marked correct. Choose Next to continue." and
"Change what is different below, then choose Next." The fix wording above
outranks all four. The line is the card's one polite
live region, so what is announced is what is shown, and it keeps room for
the wordings that page can show, decided once by whether the Ministry card
is there, so changing the answer moves nothing
([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)). One of the
two answers is [required](#answering-each-card). Neither changes an answer:
every field sends its value either way, so a Member answered All correct
submits exactly the values the form was drawn with, which a reviewed form's
[shown items](../review-pipeline/spec.md#shown-items) already record.
Listing every marked field means All correct never confirms, unseen, a
value that differs from parish records, with one exception the form cannot
see: a Member field ParishSoft does not return, whose Family change was
Ignored, is drawn as the Family's own answer with no mark, so the card lists
it only when it is one of the usual facts; submitting it unchanged leaves it
as shown, so nothing is lost
([What the reviewed form shows](../review-pipeline/spec.md#what-the-reviewed-form-shows)). The panels start shown, with
Change details chosen, when one of their fields needs the Family: a
required value the parish record lacks.
Whatever moves focus to a field inside the hidden panels (Next, Review, a
refusal's link) chooses Change details first, and a refusal shows every
refused field. A form shown again after a refused Submit starts from the
card answers of the Family's last accepted response, like any fresh form. A
proposed Member, or one with a household request, has no card.

"More name fields" starts closed on a page with a card, which lists any of
its fields that carries a mark; on a proposed Member's page it starts open
whenever one of its fields has a value, differs from parish records or
carries a mark, and closed only when all four are empty. Either way
whatever moves focus to a field inside it (Next, Review, a refusal) opens
it first. The Family's own opening or closing, and an opening to show a
field, are kept when the form is redrawn; an opening by default lasts only
while its reason does. The language is one drop-down (Not provided, English,
Spanish, Another language), marked optional; "Which language?" appears
directly under it, required, only
while Another language is chosen, and a recorded language that is neither
English nor Spanish shows as Another language with its text. Another language
with nothing typed yet stays chosen when the form is redrawn, so Next and
Review still stop on it; it never becomes "Not provided" unless the Family
chooses that.

**One word for a missing value**
([#3090](https://github.com/epiphany40223/parishkit/issues/3090)). On the
cards, in the choices and on Review, a value that is empty reads "Not
provided". Two cases keep their own word,
because they tell the Family something else:

- "Not available in parish records": the parish's records have no such value
  to read, so the Family is not shown a blank as if the parish had recorded
  one. It ends in a period only where it stands alone as a field's status.
- "Unknown": marital status's blank, which is a choice in its list, and a
  birth date the Family said it does not know.

ParishSoft reads a Member's gender as a one-character code. The form shows `M`,
`F` and `U` (any case, outer spaces ignored) as Male, Female and Unspecified,
and keeping that word is no change: the answer stores ParishSoft's code, and
every comparison reads the code and the word as
[one value](../data/spec.md#effective-value-merge).
Choosing a different word is an ordinary change. Any other source text, such
as an unknown code, still shows as the current record, and a blank is never
read as Unspecified. The Ministry follow-up page and its exports show the
same words for an existing Member's code
([#1621](https://github.com/epiphany40223/parishkit/issues/1621)); the Admin
Census changes page and its downloads intentionally keep ParishSoft's raw code,
which Staff enter By hand. This decoding only reads; it writes nothing to
ParishSoft.

The normalized internal model distinguishes a ParishSoft blank marital value
from an accidentally omitted browser field while mapping explicit Unknown to
the supported blank on manual/API processing.

A missing or known-null source birth date does not preselect Unknown; only a
prior explicit Family answer may prefill that choice. Choosing Unknown instead
of a recorded date requests a blank date through the normal Admin-reviewed
change workflow. The control and review summary must explain that it requests
removal of any recorded birth date, not describe it as merely withholding an
answer from this campaign, in plain words: the help under the box reads
"Check this box if you don't know the birth date or would rather not give it.
The parish office will remove any date it has after checking."
([#4478](https://github.com/epiphany40223/parishkit/issues/4478)), and Review
shows "Unknown — the parish office will remove any date it has after checking"
("any", since a listed Member may have no recorded date)
([#3089](https://github.com/epiphany40223/parishkit/issues/3089)). A
proposed Member has no recorded date, so its help keeps only the first
sentence and Review shows a plain "Unknown". It never
clears the source record automatically.
While "Birth date is unknown" is ticked, the birth-date field is cleared and
greyed out (disabled, so it is not sent), named by the always-visible help
under the box, which says why; unticking turns the field back on, still empty
and required ([conditional fields](../ui-conventions/spec.md#conditional-fields);
[#1674](https://github.com/epiphany40223/parishkit/issues/1674)). The answer is
one value, a date or Unknown, so a date is never sent with Unknown.

### Answering each card

Every card on a Member's page, and the one on Family information, must be
answered, All correct or Change details
([#3319](https://github.com/epiphany40223/parishkit/issues/3319);
Administrator, 2026-12-16, reversing the decision of 2026-12-10 on
[#2998](https://github.com/epiphany40223/parishkit/issues/2998)). Either
answer will do: Change details needs no edit, and the Family need not go
back to All correct after editing. A card that opens on Change details
because a field needs the Family is answered. Each question ends in
"(required)", as a required field's label does; messages that name the
question leave it out. The same form, and so the same rule, serves staff
who enter a Family's answers ([Open form](../reports/spec.md#open-form)). A
page without a card asks nothing more. The one exception is a Ministry card
whose ["cannot participate" box](#cannot-participate-in-ministries) is
checked: its question is hidden, so no answer is required or sent
([UI-R-014](../../ui-conventions/spec.md#controls-and-saving),
[#3459](https://github.com/epiphany40223/parishkit/issues/3459)).

- **Next** marks every unanswered card on the page, as it marks every field
  that needs the Family, and moves focus to the first one's question. The
  check before Review covers every page again, so the browser's Back and
  Forward buttons cannot skip a card; it opens the page it stops on. Enter
  on a radio button or checkbox means Next, as it does in a text field, so
  it passes no card either.
- The card says "Choose All correct or Change details.", or names its own
  two answers where they differ, in its status line's room, with the error mark, and both answers take the error's
  border, so nothing moves. The page scrolls only as far as it must for
  the whole question, the message included, to show above the button row.
  The message describes the answer that takes focus, so a screen reader
  reads it once; pressing Enter on that answer again, where focus does not
  move, repeats it for screen readers only. Either answer clears it.
- Stopping on a card never opens its details.

The cards' answers are sent beside the form's answers and stored with the
response, apart from them ([Response records](../data/spec.md#submission)).
The server refuses a malformed entry, or one for a card the form did not
draw, as other malformed input. It accepts a missing one: the browser asks,
and what the Family submits is the same whichever answer it chose, so a form
left open across the release that added this still submits.

**A later visit starts with them**, like every other value from the earlier
response of the same mode and rehearsal, staff-entered ones included. Such
an answer counts as given, so the Family may go straight to Next. A field
that needs the Family still opens Change details. Change details always
carries over. All correct carries over only while the form still shows what
the Family confirmed; otherwise the question is unanswered. The server
decides this:

- **Details.** Every value the new form draws must equal the one the Family
  submitted. A value ParishSoft or staff changed, which the form then
  shows, asks again. The Family's own change does not, once ParishSoft holds
  it. Nor does a ParishSoft change to a field the Family also changed while
  the form still shows the Family's value, as it does until the parish has
  decided.
- **Family information.** The same, for the home address and the parish emails
  answer. The address is compared as one
  [entered in ParishSoft](../review-pipeline/spec.md#refresh-checks) is,
  ignoring a ZIP+4 suffix, but not in another spelling, which the Family is
  asked about again, and by the country the form shows, which Staff may
  have changed
  ([#3270](https://github.com/epiphany40223/parishkit/issues/3270)). The
  envelope number and the registration date, which a Family cannot change, are
  not compared.
- **Ministries.** The Ministries the Member ends up in must be the same: the
  current ones, less the stops, plus the joins. So the Family's own join or
  stop, made in ParishSoft, does not ask again, nor does a Ministry's new
  name. A response for a Member who cannot participate has no Ministry
  answer, so the question is unanswered once the box is unchecked. One sent
  before [#3459](https://github.com/epiphany40223/parishkit/issues/3459) may
  have one; the form stopped every current Ministry itself, so only a
  Ministry that card did not list asks again.
- When the earlier records cannot tell, the question is unanswered.

### Household question

Two mutually exclusive terminal choices precede the remaining fields. They
are the household question, the first panel under Change details, before
Name, since its answer decides whether anything else on the page applies
([#3051](https://github.com/epiphany40223/parishkit/issues/3051)). The
panel's heading is the question, "Does this person still live in this
household?", which also names its group of three radio buttons ("Lives in
this household", "Has moved out of this household", "Has passed away"), so
the panel never reads "Household" twice:

- this person is no longer a member of this Family household; or
- this person is deceased, with an optional "Date of death".

The form uses the gentler "passed away" and "Date of death" wherever a
Family reads it, Review ("Has passed away", "Date of death") included
([#3089](https://github.com/epiphany40223/parishkit/issues/3089)).

Every change of answer is confirmed in place, not in a dialog
([#3051](https://github.com/epiphany40223/parishkit/issues/3051)). Directly
after the radios, one line says what will happen, followed by a button that
confirms it:

- moved out: "The parish office will review this move before updating its
  records. Nothing else for *name* on this page will be sent.", with the
  button "*name* moved out";
- died: "The parish office will review this before updating its records.
  Nothing else for *name* on this page will be sent.", with the button
  "*name* has passed away";
- "Lives in this household", once moved out or died is confirmed: "The rest
  of *name*’s page will come back and be sent.", with the button "*name*
  still lives here".

When the Member has a Ministry card, the line names it: "Nothing else for
*name* on this page, including ministries, will be sent." or "The rest of
*name*’s page, including ministries, will come back and be sent." *Name* is
the Member's name as the form holds it, following a name typed meanwhile.
The button is the primary (green) style: the answer is a request the parish
reviews and the Family can reverse until it submits, so it is not a
destructive action
([UI-R-020](../../ui-conventions/spec.md#buttons-and-status),
[button emphasis](../ui-conventions/spec.md#button-emphasis)); red stays
for "Remove proposed member". The button is described by the line. The
line is a polite live region, and the question names the radio group only
(its panel is not a second region of the same name), so it is read once.

Choosing an answer only shows its line and button, so arrow keys move
between the radios, the wrap-around included, without confirming or undoing
anything. Choosing the answer the form holds again drops the waiting one,
and so does the card's All correct, which affirms "Household: Lives in this
household". While an answer waits for its button, a rebuilt form keeps it,
and Next and Review stop on it, so it is never silently left out: the line
then says what to do, with the error look ("Choose “*name* has passed away”
to confirm, or choose Lives in this household."), and the button takes focus.
The line is that stop's one visible notice
([#295](https://github.com/epiphany40223/parishkit/issues/295)), beside Review's
note where it [moved to this page](#form-state-and-navigation).

Beside the card, the line and button sit in room reserved for every wording
the line can show, the stop's included, so showing, changing or dropping
them moves nothing ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).
The room is sized with the name as the page was drawn, since resizing it
while the name is edited would move the Name panel below it
([#2679](https://github.com/epiphany40223/parishkit/issues/2679)). A name
lengthened since then can need one more line, which pushes down only what
follows the room, never the radios; a line already shown follows the name
as it is typed, and the window scrolls by any change in height, so the
field being typed in stays still.

Pressing the button for moved out or died disables/skips all other census
and Ministry inputs for that Member: the card, the other panels and the
Ministry card are no longer drawn, and the page shows only the question,
the same line (without the button, announced once drawn) and, for a death,
the optional death date. It creates the same manual semantic request as
before. There the room is reserved for the line's wordings but not the
button, which appears after the radios and pushes only the death date down,
so no blank gap sits between the line and the date. Prior in-step edits
are ignored on the final payload, but kept: pressing "*name* still lives
here" undoes the answer, and the card, the panels and the edits come back.
A date of death typed before an undo comes back when "Has passed away" is
confirmed again. Because content above the question goes or comes back, the
chosen answer stays in view and focused, but near the top of the page it can
move up rather than staying under the pointer. As after any change that redraws
the page around the control the Family used, the page then keeps only the
height its scroll position needs, so no long blank page remains below. A
Family may mark every current Member terminal and still submit so Staff can
resolve the household.

## Proposed Members

When census is enabled, "Add a household member" creates a proposed Member with
a local UUID and the same non-terminal census fields. Their pages follow the
existing Members', in the order added: the UUID begins with the time
(version 7), so every later list by UUID, here and in the Admin portal, keeps
that order ([#3259](https://github.com/epiphany40223/parishkit/issues/3259)).
Members added on the form before this change keep their earlier ids, so a
Member added after the upgrade can be listed ahead of them; no answer moves.
The Family may remove a
proposed Member before Submit; the form then shows the page before the removed
one, with focus on its heading. Where the browser's history still names a
removed page, its Back leaves the form on the page shown
([#4010](https://github.com/epiphany40223/parishkit/issues/4010)). Back while
the question about removing, or the one about discarding the answers and
signing out, is open answers it with no (Keep them, Keep working): the page
before shows, with focus on its heading
([#4468](https://github.com/epiphany40223/parishkit/issues/4468)).
At least first/last names are required; unknown
rules match existing Members. A proposed Member has no parish record to compare
with, so its fields are never marked Updated or "Not available in parish
records", neither on its page nor on Review; existing Members keep both
([#1675](https://github.com/epiphany40223/parishkit/issues/1675)).

A proposed Member may select Ministries when Ministry stewardship is enabled.
Those requests remain linked to the local proposed Member until Staff creates
and associates an upstream Member; they are manual/workflow-only. The system
does not claim to create ParishSoft Members: the proposed Member's page and
its Review panel say "New household member — the parish office will add this
person after checking."
([#3089](https://github.com/epiphany40223/parishkit/issues/3089)).

**A person on the way**
([#3738](https://github.com/epiphany40223/parishkit/issues/3738)). Once Staff mark a
proposed Member Entered by hand, the person's page is gone, and only the next
refresh lists them as a Member. Until then the page with "Add a household member"
says, above that button: "The parish has added *name* to its records. This form will
list them soon; you don't need to add them again." There is one such notice for each
person, the button is described by them, and they are drawn with the page, so nothing
moves ([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)). The name is the
one the Family typed. Nothing else of the parish's work shows, and a Submit is the
same with or without the notice.

What a returning Family sees of a person it added:

| The person is | The form shows |
| --- | --- |
| To review, or accepted and waiting to be entered | their page, as the Family filled it in |
| Entered by hand, and not in ParishSoft's data yet | the notice |
| Listed by a refresh | a Member, with ParishSoft's name and birth date, also where Staff corrected them; no notice |
| Entered by hand, but not listed after two full refreshes | nothing: the entry is probably wrong, and the Family may add the person again |
| Ignored | nothing, and no reason ([Families see reviewed changes](../review-pipeline/spec.md#families-see-reviewed-changes)) |
| Taken off by the Family | nothing |
| Listed once, and then ended by the parish | nothing, as for every Member who is not active; for a person without a Member DUID or link, the notice again until two full refreshes after the mark |

A person is never written to ParishSoft automatically. The notice ends:

- **When the person is listed.** With a Member DUID, from Staff's mark or from an
  [added Member link](../data/spec.md#proposed-changes), that Member is on the form.
  Without one, Members are counted: those who were not in the household when the
  Family added the person, and are nobody else's. One is needed for each such
  person added to that same household; people added at other times are counted
  apart. With fewer, nobody knows who is missing, so each notice stays. Names and
  birth dates are never compared.
- **When two full refreshes have ended since the mark**, the number that Not seen in
  ParishSoft takes
  ([refresh checks](../review-pipeline/spec.md#refresh-checks)). They are counted
  also for a mark without a Member DUID, which gets no check, and when that flag is
  turned off. A corrected Member DUID is a new mark, so the count starts again,
  unless a refresh has linked the person: a link ends the notice for good,
  whatever Member DUID Staff give.

`responses/on_the_way.py` holds the rule.

## Ministry stewardship

For each non-terminal existing/proposed Member, show the Ministries the
current campaign selects that are in the current ParishSoft catalog (see the
[Ministries page](../admin-portal/spec.md#ministries-page); there is no local
inactive state, #1267), in deterministic case-insensitive name order with
DUID as final tie breaker. Any other Ministry is hidden from current
memberships as well as join/leave choices. Hiding an existing membership or
earlier request does not delete it or turn omission into a new
leave/withdrawal action. Recheck the same rule at submission: a choice of a
Ministry no longer offered is left out, and the Thank You page says so
([last Submit wins](../data/spec.md#last-submit-wins)).

An existing Member's Ministry participation is a summary card, built from
the same component as the census card
([Existing Member census](#existing-member-census); Administrator,
2026-12-10, on
[#2998](https://github.com/epiphany40223/parishkit/issues/2998)). Headed
"Ministry participation", it lists "Ministries": the Member's
current Ministries in this campaign, or "Not in any ministry yet" (so also
for a Member whose only Ministries are closed, which the form never learns
of). Then it lists, each marked Updated, "Stopping" and "Joining" with the
Ministries being stopped and joined. The
["cannot participate" box](#cannot-participate-in-ministries) sits between
the heading and these facts, and while it is checked the rest of the card is
hidden. The card asks "Are these ministries right?", answered **All
correct** or **Change details**, the census card's labels word for word.
Change details shows the Ministry choices, headed "Ministry choices for
Benedict" ([whose they are](#whose-ministries-they-are)),
directly after the card; until then they are hidden.
All correct hides them again and keeps every choice made, and the card
then lists those choices. As on the census card, one of the two answers is
[required](#answering-each-card), and choosing moves nothing: the
chosen answer stays under the pointer while the facts repaint, focus stays
on the radio button, and the status line, the card's one polite live
region, keeps room for both of its wordings: "Marked correct. Choose Next
to continue." for All correct and "Change details below, then choose
Next." for Change details.

**A Member in no Ministry** has nothing to confirm, so the same card asks
"Would this person like to join a ministry?", answered **Not now** or **Join
a ministry**
([#3090](https://github.com/epiphany40223/parishkit/issues/3090)). An answer
is required like any other, and is stored as All correct or Change details.
Join a ministry opens the list of Ministries to join at once, under the
card. Not now takes back any join ticked there, so that the form never sends
one the card denies; choosing Join a ministry again brings them back, unless
a refused Submit showed the current form in between. A Member who asked
to join in an earlier response opens on Join a ministry, whatever the
earlier answer. Not now opens nothing. Joins it set aside stay aside while
"cannot participate" is checked and after it is unchecked, until Join a
ministry is chosen. The status line reads "Not joining one for now. Choose
Next to continue." or "Choose ministries below, then choose Next."

Whatever moves focus to a control inside the hidden choices (Next, Review)
chooses Change details first, and so does a refusal of the Member's Ministry
answers. A refusal of the "cannot participate" answer does not, since its
box is in the card. That box redraws the page; both cards keep their
answers. A form shown again after a refused Submit starts from the
[answers of the last accepted response](#answering-each-card), like any
fresh form. A proposed Member has no parish record to summarize, so no
card: the Ministry choices stay open under a "Ministry participation"
heading. A ministry-only campaign shows only the Ministry card. Families
are not shown a notice that the Ministry's leaders will see the Member's
contact details (the Administrator removed it on 2026-12-10, on
[#2998](https://github.com/epiphany40223/parishkit/issues/2998); it was
[#1625](https://github.com/epiphany40223/parishkit/issues/1625)). The
[leader contact rule](../reports/spec.md#ministry-change-summary) itself
is unchanged.

A Member's current Ministries are those where one of their ParishSoft roles
[counts as active](../data/spec.md#active-ministry-roles); any other Ministry the
campaign asks about is one to join.

Inside the Ministry choices, current memberships appear first (with no visible heading; screen readers get
a "Current ministries" heading), one [compact row](#continue-or-stop-rows)
per Ministry in a divided list inside the panel, each stating its choice
once as **Continue** (the default) or **Stop**. Leaving
is always honored; the form does not describe it as a request that may be
declined. Existing memberships are excluded from join choices.
"Join more ministries" ("Join a ministry" for a Member in none), on every
device, expands/searches the potentially long selected-Ministry list only on demand and
supports multiple choices, and the chosen ministries stay listed under
"Joining for Benedict:", one per line, while it is collapsed. The search ignores capitals
and accents, takes a curly apostrophe for a straight one, and finds a Ministry
by its name or by the words the page shows for it, which a browser may have
[translated](../ui-conventions/spec.md#language-and-localization). While the
Family types, rows are hidden or shown, never drawn again, so their order, ticks
and words stay. Half a second after the last letter an unseen polite status, each
search's own, says what was found ("3 ministries match.", "1 ministry matches." or
"No matching ministries."), and empties five seconds later; an emptied search
says nothing
([#4229](https://github.com/epiphany40223/parishkit/issues/4229)). Selecting and then
deselecting returns to no requested change. Review lists
each ministry stopped or joined on its own line, and the ones a Member
continues in among their unchanged details
([Review and submission](#review-and-submission)).

A repeat submission uses the latest effective requested state; removing an
unresolved choice cancels/supersedes its workflow while retaining history.

### Whose Ministries they are

With its list open, a Member's page is many screens long on a phone, so the
choices themselves say whose they are
([#4303](https://github.com/epiphany40223/parishkit/issues/4303)): in their
heading, above the chosen Ministries ("Joining for Benedict:") and, for as long
as a Ministry in the list is ticked, under its name ("for Benedict"). The last
stands in the empty space between two rows, so a tick moves nothing
([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).

- **The name** is the first name, as it is typed above, or "this person"
  without one. When another person on the form has the same first name, the last
  name follows it, or what
  [tells the two apart](#existing-member-census) ("Alex Jr. (born 1990)"). A
  form without the census has only the whole name.
- **Its room** never depends on it. The name stays on one line and ends in an
  ellipsis where it is too long, so typing it moves nothing.
- **A screen reader** hears each change of the chosen Ministries once ("Joining
  for Benedict: Greeters, Lectors"), in an unseen polite status that empties
  five seconds later, and nothing while a name is typed. The words under a
  ticked Ministry are for the eye only.

### Continue or Stop rows

Each current Ministry's row is its name and the summary cards' own
two-answer control, so the two kinds of decision on a Member's page look
and behave alike
([#3040](https://github.com/epiphany40223/parishkit/issues/3040);
Administrator, 2026-12-10, on
[#2998](https://github.com/epiphany40223/parishkit/issues/2998): less
height, but never squashed).

- **Where the control sits.** In a row narrower than 30rem (a phone) the
  control always sits under the name and fills the row, as a card's does, so
  that a Member's rows look alike whatever the length of their names
  (Administrator, 2026-12-17). In a wider row it keeps its natural size at
  the row's end, in one column with the other rows', and shares the name's
  line when both fit; otherwise it sits under the name. A name longer than
  the row wraps.
- **The two answers** stay side by side, each on one line, with a little
  less space around their words in a row of 16rem or less (a 320 px phone);
  only enlarged text too wide for the row puts one under the other, as on
  the cards.
- **Words.** The labels are short because the row's group is named by the
  Ministry, for screen readers too.
- **Stopping.** Stop, when chosen, and its whole row take the attention
  (amber) colour and edge. Every row keeps the room for that edge, so a
  choice changes only colours, and focus stays on the radio button
  ([UI-R-010 and UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).

### Cannot participate in ministries

Unless the parish [switched this box off](../family-page-designer/spec.md#switches-for-the-three-boxes):
straight after the heading of the Ministry participation card, above the
facts, each Member may check "Because of physical limitations, *first name*
cannot participate in any ministries at this time."; Review says "Cannot
participate in any ministries" under the person's name. The sentence is
about that one person ("this person" until a name is typed, the whole name
in a ministry-only campaign, whose form has no other), and follows the first
name as it is typed; the household's "cannot attend" and "cannot
contribute" keep "I/we"
([#3090](https://github.com/epiphany40223/parishkit/issues/3090)). Only the
yes or no is stored, never the sentence.

The box asks whether the Ministry card applies to this person at all, so it
belongs to that card and works as Financial's
["cannot contribute"](#financial-stewardship) does (Administrator,
2026-12-18, on
[#3459](https://github.com/epiphany40223/parishkit/issues/3459), reversing
the place decided on
[#3090](https://github.com/epiphany40223/parishkit/issues/3090)). A thin
rule under it sets it off from the facts. It sits above them, not between
them and the question, because only there does everything a tick hides lie
below it: neither the box nor anything above it moves, whether it is checked
or unchecked, also at the end of the page, and focus stays on it
([UI-R-010 and UI-R-011](../../ui-conventions/spec.md#controls-and-saving)).

- **Checked,** every current Ministry is set to Stop and every join is
  cleared. The card shows only its heading, the box and, for a Member in
  Ministries, one line in the attention (amber) colour that names what stops:
  "Choir will stop." or "Choir and Ushers will stop." A Member in none sees
  only the heading and the box. The line is the box's description, so a
  screen reader reads it after "checked". The facts, the question with its
  answers and status line, and the Ministry choices are hidden, from the
  keyboard and screen readers too. The hidden question
  [needs no answer](#answering-each-card), so Next goes straight on.
- **Unchecked** again, the card comes back as the Family left it: its facts,
  the answer given before, or none, and the Family's own stops and joins.
  Joins that Not now set aside [stay aside](#ministry-stewardship).
- **Saved checked,** the box is checked at the next visit and the rest is
  hidden. Unchecking it then stops and joins nothing, since that form never
  held other choices.
- **A proposed Member** has no card. The box opens the "Ministry
  participation" panel in the same way, and checking it hides the choices.

The server rejects a response in which such a Member continues or joins any
Ministry. This answer is recorded with the response and is never written to
ParishSoft.

The form no longer asks for talents
([#970](https://github.com/epiphany40223/parishkit/issues/970)). It sends
each Member's "cannot participate" answer alone, and the server stores it
beside an empty `talents` map; since migration 0056 the database guard
refuses any other map on a new response. A response from before then keeps
the talents it recorded, read-only, with no page that shows them, and a
revisit prefills none. A form opened before the change may still send a
talents map; the response is accepted and the talents are dropped, so no
Family loses an answer mid-campaign. A `talents` value that is not a map is
refused. For such a tab's script, the form data the server sends still
carries an empty list of talent choices, which the current script ignores.
The parish's "time, talent and treasure"
wording in the default content is stewardship language, not this question,
and stays.

## Financial stewardship

When enabled, the page shows the Admin's Financial text, always in full
(Administrator, [#3091](https://github.com/epiphany40223/parishkit/issues/3091)),
then one panel headed "Your *year* pledge" (the commitment period's years, as
on Review) that reads
([#2681](https://github.com/epiphany40223/parishkit/issues/2681)):

1. the "cannot contribute" checkbox (below), straight after the heading, unless
   the parish [switched it off](../family-page-designer/spec.md#switches-for-the-three-boxes);
2. one read-only sentence of giving history from the latest promoted snapshot
   and configured funds: "As of *date*, you have contributed *amount* towards
   your *comparison year* pledge of *prior pledge*.", or "… *amount* in
   *comparison year*." when there was no prior pledge. Once the giving data
   was read after the comparison period's last day, as in a campaign that
   runs after that period, it reads "As of *date*, our records show that you
   contributed *amount* towards your *comparison year* pledge of *prior
   pledge*.", or "… *amount* in *comparison year*."
   ([#4161](https://github.com/epiphany40223/parishkit/issues/4161)). The
   date stays, since a gift of the period's last days may be recorded later.
   The data's own date decides, never the browser's clock. The records'
   refresh time is not repeated;
3. "This pledge is for the stewardship period of *start date* – *end date*.
   This form records your intention only. It does not take a payment or
   ask for bank or card details."; and
4. the Annual pledge field, with its "$" prefix
   ([money inputs](../ui-conventions/spec.md#numbers-and-money)), and the
   rest of the pledge.

Items 2 to 4 hide while the checkbox is checked
([#3276](https://github.com/epiphany40223/parishkit/issues/3276)).

Dates use the parish date format. Money on Family pages omits zero cents
("$1,200").

Unavailable or incomplete upstream data says so instead, never `$0.00`, in
an information notice under the history ("We can't show all of your giving
history right now. You can still make your pledge.", without "all of" when
no history sentence is shown); after a refresh changed the
Family's financial records or choices, a warning notice says so there and
on Review.
Individual contribution transactions are not shown.

The Family must enter an annual upcoming-period pledge. `$0.00` is valid. For a
positive pledge, select exactly one frequency: weekly, monthly, quarterly, or
annual, and at least one share method whenever any are offered; both are
required, in the browser and by server validation. The UI divides by 52, 12, 4,
or 1 using decimal arithmetic and shows each payment's amount. When the pledge
divides evenly ($6,000 monthly) it is stated plainly ("$500 per month");
otherwise it is "Approximately" a two-decimal amount, the annual total remains
authoritative, and the page notes the final payment may differ slightly.

Once the commitment period has begun, one sentence follows the amount of a
weekly, monthly or quarterly payment: "That is for a full year of payments,
from *start date*.", since a Family that starts later makes fewer payments
(Administrator, 2026-12-28,
[#4173](https://github.com/epiphany40223/parishkit/issues/4173)). The amount
is not divided by the payments that are left, because the Family may already
have given since the period began. The server's date in the campaign's time
zone decides, never the browser's clock. A pledge given once annually, a
pledge of $0 and Review have no such sentence. From then on the line keeps
the room of its longest words, so nothing below it moves
([UI-R-011](../../ui-conventions/spec.md#controls-and-saving)), and the sentence
is not written again as the amount changes, so on a
[translated](../ui-conventions/spec.md#language-and-localization) page it stays
as translated.

The line follows each digit typed. A screen reader hears it once, whole, when the
Family leaves the amount or changes the frequency, and only if its words are new
([#4229](https://github.com/epiphany40223/parishkit/issues/4229)): an unseen
polite status says it and empties after five seconds, so somebody who reads on
later doesn't meet it twice.

Review shows the financial answer in its "Your answer" box, a row for each
fact: "Your *year* pledge" with the amount, followed in parentheses by the
payment amount under the same exact-or-approximate rule; for a positive pledge,
"Starts" ("Began" once the period has started) with the period's start date;
and "How you will give" with each chosen share method and its note ("No share
methods selected" when the campaign offers none). A Family that cannot
contribute sees only "Cannot contribute financially at this time" in the pledge
row. The *year* names the
commitment period ("2027", or "2027–2028" for a period that spans two
years), never the campaign's Stewardship year label, so it always agrees with
the start date; the giving history's "towards your *year* pledge" names the
comparison period the same way. It does not
repeat the giving history, and neither Review nor its default text adds a
"nothing is sent until Submit" prompt.

On the Financial page the [commitment period](../data/spec.md#commitment-period)
appears only in the "This pledge is for the stewardship period of …"
sentence and in any saved Financial text that names it, as the default did
before [#3091](https://github.com/epiphany40223/parishkit/issues/3091). The
sentence states its dates without claiming the start is in the
future, since a period may start before, during or after the campaign
([#3256](https://github.com/epiphany40223/parishkit/issues/3256)).

Share methods are a multi-select of campaign-versioned options. Default content
is based on:

- bank-sent check;
- existing parish online giving, with permission to update the amount;
- begin using parish electronic giving;
- stock gift;
- IRA distribution;
- offertory envelopes; and
- Other with required text.

Labels substitute parish name/year and use "This household" when the effective
Family contains zero active Members, "I" for exactly one, and "We" for two or
more. Proposed Members count, while terminal Members do not. The financial step
remains available with the same validation when no Members remain; marking all
Members terminal does not discard or clear the Family's pledge/share answers.
With a zero (or not yet entered) pledge, the frequency and share-method fields
are hidden, cleared and not required, and the form submits neither. Only an
amount that is exactly zero clears them: while the amount is not yet a number
(a half-typed "1," on the way to "1,200", or a cleared field being retyped)
the fields and the Family’s answers stay as they are, and the amount is
validated as usual.

The share methods are a section of the pledge panel under a divider, not
a box inside it; when a positive pledge has none, only their group is
outlined in red, in a border it always keeps, so nothing moves.

Typing the pledge and ticking share methods change the page in place: no
control is rebuilt, the window does not scroll, and focus and the caret stay
where the Family left them. A free-text method's details box appears under it
without taking focus (which would raise a phone keyboard and scroll). Leaving
the pledge field reveals only the pledge's own error, so an error line never
appears above the share methods as the Family taps one.

The Family may instead check "Because of financial limitations, I/we cannot
contribute financially at this time." While checked, the panel shows only its
heading and the checkbox, also when the page opens with it checked: the
giving history and its notices, the period sentence and the pledge,
frequency and share-method fields are hidden, from screen readers too, and
no field is required
([#3276](https://github.com/epiphany40223/parishkit/issues/3276)). The
parish's text above the panel stays. The response records a zero pledge
marked as "cannot contribute"; unchecking brings everything back with the
Family's earlier entries. The checkbox sits above everything it hides or
shows, and checking or unchecking it leaves it where it is on screen, with
focus, however far the page is scrolled
([UI-R-011](../../ui-conventions/spec.md#controls-and-saving),
[#3251](https://github.com/epiphany40223/parishkit/issues/3251)). The server
rejects a pledge, frequency or share method submitted with this answer.

The `campaign_year` placeholder consistently means the configured campaign year
label in Admin previews, page content, emails and share labels. When no
label is supplied it is the start year of the campaign's
commitment period, or the campaign start year when the campaign has no
commitment period. Use `financial_period`, `financial_start` and
`financial_end` for the commitment period's exact dates (the placeholders
keep their names, so saved content still renders). Preserved unresolved census
intent still contributes to the effective household count if census is later
disabled; expose the count without exposing disabled census request details.

The page does not collect bank/card credentials or initiate a payment.

## Additional information

When enabled, display the campaign-authored prompt and a bounded multiline text
field. Repeat visits prefill the latest effective text. A new Staff follow-up
item is created only when a nonblank value differs from the prior effective
text. Re-submitting unchanged text does not duplicate work; clearing it does not
erase an older follow-up record but transactionally marks the current item
withdrawn. Replacing text supersedes the prior item so Staff do not act on
obsolete content while history remains auditable.

Control characters, which a paste can bring unseen and the server refuses, are left
out of the text that is sent, as in an
[answer to the parish's own question](../family-page-designer/spec.md#own-questions)
and in the details of a free-text share method.

## Review and submission

Review presents every enabled section, clearly marks changed values and
requests, and provides Edit links back to steps. It shows annual pledge and
approximate frequency amount, but never hidden upstream conflicts/internal
states. The final button is unambiguously labeled Submit to `<Parish name>` and
is protected against double clicks.

Review has one pattern for every section, whatever kind of answer it holds
([#3088](https://github.com/epiphany40223/parishkit/issues/3088); chosen by
the Administrator, 2026-12-17): **what the Family told us is always shown,
in one box at the start of its section; what they left alone is behind
"Show unchanged details".** No fact is in both, and there is no separate
summary of changes. Below the parish's Review text the sections follow the
form's order: Attending Mass (only when "cannot attend" is given or taken
back; after the section of
[its page](../family-page-designer/spec.md#switches-for-the-three-boxes) when that isn't
Welcome), Family information, each person, Financial stewardship and Additional
information. The [parish's own questions](../family-page-designer/spec.md#own-questions)
stand in their page's section, or in one of their own. Each is a panel with, in this order:

1. **Its heading row,** which ends with its Edit button. The button shows
   "Edit" and is named for its section ("Edit Family information")
   ([#2681](https://github.com/epiphany40223/parishkit/issues/2681)). It puts the
   focus on the section or field it is named for. Family information, whose
   section has no name of its own
   ([#4229](https://github.com/epiphany40223/parishkit/issues/4229)), and a
   Member, whose name stands only at the top of their page
   ([#4303](https://github.com/epiphany40223/parishkit/issues/4303)), open at
   the page's heading instead, as Next opens them. Where
   the name's longest word does not fit beside it, as with larger text on a
   phone, Edit goes under the name, still at the row's end, so a word breaks
   only where it is wider than the card
   ([#3097](https://github.com/epiphany40223/parishkit/issues/3097)).
2. **Any notice** that belongs to it, never inside the box or the details.
3. **The box,** headed "Your changes" for the household and people, and
   "Your answer" for Mass, the pledge and the note, which have no parish
   record to change. With nothing to show, the words "No changes" or "No
   note" stand in its place.
4. **What happens next,** for a new person, or one who moved or died.
5. **Show unchanged details,** the form's disclosure, the one More name
   fields uses: closed at first for everyone, the household included. Its
   details come after it, so opening it moves nothing above. No notice,
   error, control or change is ever inside. It is left out where nothing is
   unchanged: for the pledge, the note, Mass, a new person, and one who
   moved or died. Printing opens them all.

Every fact, in the box or the details, is a term with its value: the term
above the value on a phone, beside it in one column from 40 rem. A term is
said once for the rows that share it.

The box is worked out from the answers Submit sends, never from marks on
the page, so nothing the response changes is left out or called unchanged,
a value the parish reviewed or added included
([reviewed Family form](../review-pipeline/spec.md#reviewed-family-form)).
Its rows are:

- **A census answer that differs from parish records,** or "Removed" for
  one the Family cleared. "Was: …" follows when this form opened with the
  parish's own value. Behind an earlier or reviewed answer the form never
  learns the parish's value, so none shows. For the same reason, an earlier
  answer typed back to the parish's own value is still listed, although it
  only withdraws the earlier request. A value the parish added says "Added
  by the parish". "Birth date is unknown" is no change, here or in the
  page's Updated marks, where the parish has no date.
- **A household answer** (moved out, or passed away with its date), alone,
  since nothing else is sent for that person. That answer also stands for
  whatever an earlier response asked for that person, such as a Ministry
  join, which ends without a "Taken back" row.
- **A new household member,** with every value given for them.
- **A limitation** (cannot attend, cannot participate). Parish records hold
  no such flag, so one that is given always differs from them.
- **Each Ministry stopped or joined** ("Stopping ministry", "Joining
  ministry"), one row each, as both change the parish's rosters. A stop is
  an ordinary answer here, so it has no warning color.
- **The pledge** with its schedule, its start date and each share method.
- **The note,** with the Family's own line breaks.
- **"Taken back":** what an earlier response said or asked for that this one
  withdraws (a stop, a join, a limitation, a household answer, a new member
  or a note), since the parish may already be acting on it.

The form no longer asks for [talents](#cannot-participate-in-ministries), so
none are listed. The email opt-out reads "Parish emails: Send them", or
"Don't send them. Emails about this campaign still come.", since it stops
only regular parish emails ([Family census](#family-census)).

The household's unchanged details list the envelope number first, then the
registration date when there is one. A Member's follow their page's groups
and order under small headings: Name (with prefix, suffix, nickname and
maiden name after the last name), About, Contact, then the Ministries they
continue in, or "Not in any ministry yet" for one who is in none of the
campaign's and joins none; one who cannot participate reads only "Cannot
participate in any ministries", in their box
([#3090](https://github.com/epiphany40223/parishkit/issues/3090)). An optional Member field is left out when it is empty and the Family
did not change it, so the usually empty prefix, suffix, nickname and maiden
name do not fill Review with "Not provided"; required fields always show. A
field the parish does not have ("Not available in parish records") still
shows for a parish Member, even when optional, empty and untouched, with
that wording as its value (Administrator, 2026-12-05, on
[#2682](https://github.com/epiphany40223/parishkit/pull/2682)). A group with
nothing to show is left out. An empty value ("Not provided") is drawn
quieter than a given one.

The request includes effective submission/source version IDs and its bound form-
baseline reference. An unrelated source promotion does not invalidate the form;
the server compares relevant form inputs under
[submission concurrency](../data/spec.md#submission-concurrency). A Submit
from a form that changed while open (another device or Staff submitted, or
ParishSoft changed a value it shows) is accepted, and the last page submitted
wins: its answers count as a whole, and the parish's records keep a newer value
where the page left them alone
([last Submit wins](../data/spec.md#last-submit-wins), #3371). The Family is
never asked to choose between its answer and a changed record. A form opened
again in another tab of the same browser is no reason to refuse it either, but
the tabs share one sign-in, so an accepted Submit in one signs the other out;
the data spec says [what two tabs do](../data/spec.md#last-submit-wins).

A Submit is refused, saving nothing, only in the cases the
[data spec](../data/spec.md#last-submit-wins) lists. The page then shows the
current form from its first step, with the current values and a warning at the
top; the Family's unsent changes are lost (the rule is that a page load, refresh
included, shows the server's current values). When the page cannot be put
onto the current form (`reload_required`: mostly a website update that changed
the form, but also a form already ended or gone, such as one sent again after
a lost reply) the warning is "Your response was not saved, because the form
was updated while you had it open. Please fill in the form again and submit."
When the current form needs an answer this page did not ask for
(`review_required`) it is "Your response was not saved, because the parish's
records changed while you had the form open. Please fill in the form again and
submit." Each says, in everyday words, that nothing was saved, why, and what to
do, and like every warning here it takes the focus in place (Administrator,
2026-12-20, [#3464](https://github.com/epiphany40223/parishkit/issues/3464)).
Opening the form again with the link or code in the same browser is no such
refusal: it signs the tab out, and the ended screen
([above](#form-state-and-navigation)) says why.
A definite refusal, such as a temporary server outage, says the answers were
not submitted and remain in the tab; only a lost reply, or none in
[60 seconds](#form-state-and-navigation), is reported as uncertain, and stays so when
a later try is refused. Only a refusal that brings the current form settles it:
the server then still holds the session, which an accepted Submit would have
ended.
A Submit that got the [ten seconds after a sleep](#form-state-and-navigation) is
uncertain too when it is then refused
([#4217](https://github.com/epiphany40223/parishkit/issues/4217)), since the
session may have ended because it was accepted. Only field errors, a form out
of date, or a portal closed for maintenance, which reads no Submit
([#4229](https://github.com/epiphany40223/parishkit/issues/4229)), show that it
was not saved; an earlier Submit still without an answer stays uncertain.
If eligibility/campaign closes before submit, no answers save and an
appropriate status page appears: the ended screen
([above](#form-state-and-navigation)), at the page's next request (a Submit, or
the presence check about every 30 seconds while it is shown). After a close it
says that the campaign has closed, and a form that can live into the close says
beforehand until when it can be submitted. A Family that is no longer eligible
gets the "the server ended it first" reason, which does not say why; its
**Sign in again** leads to the ordinary sign-in page, and its code and link
are refused without a reason. A Production campaign's close does not end a session that Open form started
([Open form after the campaign closes](../reports/spec.md#open-form-after-the-campaign-closes)).

On success, the response says "Your response was submitted. You are now
signed out." in a success notice under the "Thank you!" heading, draws below
it, when the form had changed while open, the notice of what could not be
kept, renders the campaign-versioned Thank You content below those, clears
all client form state, and revokes the Family session. In a session
[Open form](../reports/spec.md#open-form) started, two full-width buttons
follow the Thank You content, so Staff have a way back there too
([#3114](https://github.com/epiphany40223/parishkit/issues/3114)):
**Return to Campaign Family directory**, the primary, where the next
Family's form is opened and where **Cancel and sign out** leads too
([#4046](https://github.com/epiphany40223/parishkit/issues/4046)), then
**Return to the Admin portal**, to its Home. A Family's own thank-you page
has neither, not even hidden.

Keyboard focus goes to the "Thank you!" heading once the page is drawn. The
notices under it (what was submitted, what was not saved, what could not be kept)
describe it, so a screen reader says them with it, once: they are no live region
([#4229](https://github.com/epiphany40223/parishkit/issues/4229)).

The [notice that the browser is too
old](../ui-conventions/spec.md#accessibility-and-client-behavior) goes away as the
page is drawn, since the response is saved and the notice would cast doubt on it. A
Submit that was refused or not answered keeps it
([#4485](https://github.com/epiphany40223/parishkit/issues/4485)).

The page itself says nothing of the confirmation email. A parish that wants to
mention it does so in its own Thank You text, and the note above that text in
the page editor says so (Administrator, 2026-12-28,
[#4165](https://github.com/epiphany40223/parishkit/issues/4165)). The Submit
reply carries nothing about the email either; the email is still queued as
below.

When the form had changed while open and the answers were put onto the
current form ([last Submit wins](../data/spec.md#last-submit-wins)), a
warning notice follows the success notice, with a line for each answer that
could not be kept, such as "Food pantry is no longer offered, so it isn't in
your response." or "*Name* is no longer listed in this household, so your
changes for this person aren't in your response." One last line for them all says what
to do: "If you want to change or ask about any of this, call the parish office at
*number*." ("contact the parish office." without one), or, in a session Open form
started, "If the Family wants to change any of this, tell an Administrator." A line may
say that somebody has died, so it never asks whether this matters
([#4292](https://github.com/epiphany40223/parishkit/issues/4292)). The Submit reply carries
the lines (`notes`) only when there is at least one; otherwise the notice is
not drawn ([conditional fields](../ui-conventions/spec.md#conditional-fields)).

The parish's Thank You text is drawn as its texts on the form's pages are: a
link to a page opens a new tab, since Back would lead from it to the sign-in
page, as if nothing had been saved
([#4048](https://github.com/epiphany40223/parishkit/issues/4048)).

The page does not recap the response: no pledge and no Ministries to join,
also for a Submit put onto the current form, which adds only that warning.
The Family saw every answer on Review just before submitting (Administrator,
2026-12-21, [#3627](https://github.com/epiphany40223/parishkit/issues/3627)).
The Submit reply carries no recap either.

A fault while drawing that warning after the response was accepted leaves the
warning out; the parish's Thank You content is still drawn and the submission
is still reported done.

When the response was kept
[without its Ministry changes](../background-processing/spec.md#a-response-kept-without-its-ministry-changes),
a warning notice takes the success notice's place: "Your response was submitted, but your
changes to ministries were not saved. The parish has been told, and you don't need to
submit again. If nobody is in touch, call the parish office at *number*. You are now
signed out." It says "contact the parish office" without a number. If the
Administrators could not be told, it says instead "The parish doesn't know yet, so please
call the parish office at *number* and say which ministries you want to join or leave. You
don't need to submit again." Staff in an Open form session read "The site's Administrators
have been told. Make those changes in Ministry requests or, for a New Member, by opening
this form again.", or first that the Administrators could not be told, so Staff should
tell them.

The default Thank You text no longer repeats the page's heading or promises an
email (see
[content and email templates](../data/spec.md#content-and-email-templates)).

When a deliverable eligible Family-head address exists, Submit queues the
receipt defined by
[background processing](../background-processing/spec.md#submission-confirmation).
Having no deliverable recipient is a recorded non-error and never prevents the
submission. The receipt gives parish, campaign, Family display name, UTC-derived
submission time rendered in the campaign timezone snapshot with its timezone
abbreviation as one compact block, but no census, Ministry, additional-text,
pledge, code, or secure-token values. Contact and help information comes from
the parish-authored confirmation email (see [data](../data/spec.md)), whose
default text ends with how to change an answer (open the invitation's link again and
submit again, by the end of the campaign's last day) and the parish office phone and email.
Browser confirmation/history pages
still render timestamps in the browser timezone; email uses campaign time
because no browser context exists when the worker renders it.

## Repeat visits and source changes

A valid Family may return during the campaign using the same code/token. The
form is built from the current source snapshot merged with the latest effective
live response according to the [effective-value rules](../data/spec.md#effective-value-merge).
All prior Family proposals still differing from source are visibly marked
with the family's Updated badge (read as "Updated from parish records").
Once the parish has reviewed changes (#1705), a live form instead shows the
result of the parish's review, with the same markers and no new wording
([reviewed Family form](../review-pipeline/spec.md#reviewed-family-form)).
Each Member's cards start with the answers the Family gave them last time
([Answering each card](#answering-each-card)).

The new final submission is a complete replacement effective answer, not a
partial patch, while the old immutable version remains in history. Current
participation continues to count the Family once on the date of its first live
submission.

## Testing mode

During Testing mode every otherwise eligible Family may use the portal until
the campaign's end, before its start too, with its real code or link, the same
ones that work after go-live; no Testing-only code or link exists
([Testing use of real credentials](../architecture/spec.md#testing-use-of-real-credentials)).
The session is a Testing session of the current rehearsal. Testing has no
interstitial: the form opens straight away, exactly as in Production (see
[Form state and navigation](#form-state-and-navigation)), and the Testing
banner (below) is the only mode notice.

Every form step has a persistent, non-color-only Testing banner repeating that
answers are disposable, and the final button reads **Submit test response**.
The banner is the mode notice: neither entry nor final Submit asks for a
separate acknowledgment checkbox (#243). The server takes the mode from the
admitted session and its baseline, never from the browser, so a Testing
baseline cannot back a live submission.

The Testing banner and the
[Open form notice](../reports/spec.md#open-form) are the form's standing
notices. Both sit in one region named "About this form", above the form,
drawn only when one of them shows. Since focus starts at each page's
heading, below them, the first heading that takes focus after the page loads
(Welcome, or the screen's own heading when the form didn't load) is
described by their words, top first and before any description of its own,
so a screen reader hears them once
([UI-A-001](../../ui-conventions/spec.md#accessibility)). The description
goes when the next heading takes focus: later pages, and a return to the
same one, do not repeat it. No live region is added: they never say anything
new while the page is open. The Testing banner, whose words never change,
keeps its `role="status"`, which says nothing on load; the Open form notice
has no live role, since its time is rewritten as the page loads and its last
paragraph goes after Submit (#4352). A new live region would be silent on
load in some screen readers and repeat in others
([#3115](https://github.com/epiphany40223/parishkit/issues/3115)).

The Testing Thank You page is identical to Production's (the same heading,
notice, parish's Thank You content and layout); the Testing banner at the top
is the only difference. A Testing submission queues the same receipt, routed
to the Testing recipient as all Testing mail is.
Test submissions are marked Test in administration views and do not:

- count as participation or pledge;
- suppress live invitation/reminder eligibility;
- prefill a later live visit;
- create live census/Ministry/additional-information work; or
- send a receipt to the intended Family.

Testing-message routing follows the single normative
[mode-routing policy](../background-processing/spec.md#mode-routing). Production
transition deletes the test submissions and sensitive associated workflow/audit
detail as defined by the Admin specification.
