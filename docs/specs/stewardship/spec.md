# ParishKit Stewardship and Census Campaign

This specification set defines a web application for running a parish's annual
census, Ministry stewardship, and financial stewardship campaign. It is
normative: together with the linked subsystem specifications, it should be
sufficient to derive implementation epics, migrations, interfaces, and
acceptance tests without revisiting product decisions.

ParishKit's shared design, runtime paths, credential posture, and service-client
conventions remain defined by the [top-level ParishKit specification](../intro/spec.md).
ParishSoft API capabilities and limitations are defined by the
[API analysis](../../parishsoft-api-analysis.md). This specification overrides
the existing command-line tool convention only where an interactive web
application necessarily differs, as called out below.

## Goals and boundaries

One deployment serves exactly one parish and runs exactly one campaign, for
its whole life, through preparation, execution, close, and reconciliation
(see [One campaign per installation](#one-campaign-per-installation)). A later
campaign is a fresh installation. A campaign may enable
any combination of census, Ministry stewardship, and financial stewardship,
with at least one enabled.

The application provides:

- a Google-authenticated administration portal under `/admin/`;
- a short, mobile-first Family response flow at `/`;
- repeated atomic synchronization from ParishSoft;
- personalized, scheduled Family email and Administrator report emails;
- live campaign reports and post-campaign workflows;
- controlled ParishSoft contact-data write-back where the API supports it; and
- durable, replayable operational and audit history.

The application does not process payments, modify ParishSoft Ministry rosters,
create ParishSoft Members or Families, or expose a public integration API. New
pledges and unsupported ParishSoft changes are resolved by report/export or a
human workflow. ParishSoft remains the source of truth; submitted answers are a
versioned proposal overlay until upstream data reflects them. Contact-data
write-back (ParishSoft publication) is not built yet; it is the
[post-launch priority](../../plans/stewardship/v1-launch.md#post-launch-priority-parishsoft-write-back)
([#528](https://github.com/epiphany40223/parishkit/issues/528)).

## Specification map

Implementation tracking: [plans](../../plans/stewardship/README.md) and
[per-spec task lists](../../tasks/stewardship/README.md).

- [UI](ui/spec.md): Stewardship's product UI spec, for pages on the new base
  templates: accent, shells, pages and recorded exceptions to the
  [ParishKit UI conventions](../ui-conventions/spec.md).
- [UX conventions](ui-conventions/spec.md): the general, portal-wide UX
  rules of classic pages and the rules that stay Stewardship's own, their
  shared code and precedents; it has precedence over the feature
  specifications for general UX rules.
- [Architecture](architecture/spec.md): components, technology, security,
  deployment, configuration, and nonfunctional requirements.
- [Data and reconciliation](data/spec.md): durable records, snapshots, campaign
  lifecycle, merge rules, and ParishSoft publication.
- [Administration portal](admin-portal/spec.md): login, setup, configuration,
  authorization, workflows, activity indicators, and logs.
- [Parishioner portal](parishioner-portal/spec.md): Family access, data-entry
  flow, validation, submission, and repeat visits.
- [Background processing](background-processing/spec.md): polling, mail,
  schedules, retries, task state, and error notification.
- [Reports and exports](reports/spec.md): report definitions, calculations,
  access, visualizations, and output formats.
- [Operations and quality](operations/spec.md): Compose environments, release
  images, backup/restore, observability, CI, and test expectations.
- [Hosted files](hosted-files/spec.md): the Admin-managed library of PDF,
  Office and image files that content links with `{{ file.<slug> }}`.
- [Campaign setup file](campaign-setup-file/spec.md): the one file from which
  next year's new site can start, its format and what is never in it.
- [Admin automation interface](admin-automation/spec.md): the host
  `pk-stewardship admin` command line whose generic `pages`, `get`, `post`
  and `help` commands run the Admin portal's own views, so they reach every
  action and read under the same authorization, previews and audit as the
  pages; the ParishKit-wide rules are in the
  [admin automation spec](../automation/spec.md).
- [Campaign history and comparison](campaign-history/spec.md): the
  campaign archive workbook format, importing past campaigns, and the
  day-by-day comparison of the current campaign with them.
- [Local laptop environment](local-environment/spec.md): the
  production-shaped `local` profile in a Lima VM, with a mail catcher, fake
  ParishSoft, synthetic parish, seeded campaign and local test sign-in.
- [Review pipeline](review-pipeline/spec.md): one stage model,
  vocabulary and review worklist for every Family-submitted stream, from
  baseline through review to ParishSoft update or manual handling.
- [Report emails](report-emails/spec.md): Administrator-designed report
  emails made of report blocks, sent once or repeating to chosen
  recipients, which replaced the daily and weekly Admin digests.
- [Family page designer](family-page-designer/spec.md): a decided design, being
  built in slices, for a parish's own page order, pages and questions on the
  Family form. The page order, own pages and the form's own parts within a text
  are built.

## Terminology

- **ParishSoft snapshot**: one validated, internally consistent version of
  upstream Family, Member, Ministry, roster, fund, pledge, and contribution
  data. A promoted snapshot is the application's current upstream truth.
- **Family** and **Member**: records identified by their ParishSoft DUIDs.
- **Portal-eligible Family**: a campaign Family, one the campaign's
  [Families rule](data/spec.md#campaign-families) selects (since
  [#1393](https://github.com/epiphany40223/parishkit/issues/1393); Admin text
  calls it a campaign Family, per the
  [wording rule](ui-conventions/spec.md#campaign-families-wording)). Email is
  not required; every such Family receives a campaign identity and manual code.
- **Email-eligible Family**: a Portal-eligible Family with at least one valid
  email address among the active Members returned by `get_family_heads()`.
- **Email-deliverable Family**: an Email-eligible Family with at least one
  normalized eligible-head address that is not currently suppressed after a
  permanent provider refusal. Deliverability changes when source addresses or
  suppression records change; it is distinct from syntactic eligibility.
- **Effective response**: the latest live submission version for a Family and
  campaign. Testing submissions are never effective live responses.
- **Proposed value**: the value in an effective response after applying any
  authorized review edit; it is not yet necessarily present in ParishSoft.
- **Current value**: the value in the currently promoted ParishSoft snapshot.
- **Baseline value**: the upstream value shown to the Family when the response
  version was started.
- **Campaign-local day**: midnight through the instant before the following
  midnight in the Campaign's IANA timezone snapshot. Timestamps remain UTC in
  storage. The mutable Parish time zone is used for non-campaign presentation
  and is only the fallback zone for a new draft when the browser reports none
  it can use.
- **Admin**: a user with the Administrator role. Administrator implies every
  other portal role.
- **Ministry leader**: the canonical name of the role called Minister in some
  source material. It is not an ordained-status designation.

## Actors and authorization

The application uses application-owned authorization after Google verifies an
administration user's identity. It does not delegate campaign RBAC to an
external identity-policy service. Each Admin portal user has one role, and the
roles are levels: Ministry leader, then Staff, then Administrator, each
including everything below it
([Portal user management](admin-portal/spec.md#portal-user-management)).

| Capability | Administrator | Staff | Ministry leader | Family |
| --- | --- | --- | --- | --- |
| Configure parish/campaign/integrations | Yes | No | No | No |
| Manage Admin portal users and choose Ministry leader roles | Yes | No | No | No |
| View the Campaign Family directory and ParishSoft fixes | Yes | Yes | No | No |
| View/export Family manual codes and use Open form | Yes | With the [Family pledges designation](#family-pledges-designation) | No | Own code through login or campaign invitation email |
| Trigger/view operational background work | Yes | No | No | No |
| Trigger/view own authorized report exports | Yes | Yes | Assigned Ministries only | No |
| View all campaign reports | Yes | Yes, except system logs | Assigned-Ministry reports only | No |
| View or review Family-level financial detail | Yes | With the [Family pledges designation](#family-pledges-designation) | No | Own Family only |
| Edit additional-information follow-up | Yes | Yes | No | Submit own text |
| Edit Ministry follow-up | All Ministries | All Ministries | Assigned Ministries | Submit own requests |
| Resolve unsupported census work | Yes | Yes | No | Submit own proposals |
| Review/edit/publish API-writable census work | Yes | View only | No | No |
| View system/audit logs | Yes | No | No | No |

"Read-only" for Staff and Ministry leaders therefore has explicit operational
exceptions: Staff may maintain follow-up/manual-resolution state, and assigned
leaders may maintain their own Ministry follow-up state. Neither exception
allows editing a Family submission or configuration.

### Family pledges designation

One Family's pledge (its annual amount, frequency, installment and share
methods) is not a password-level secret, but it is kept to the people who
need to know it. Campaign-wide financial figures (totals, counts and
charts) stay with every Staff member. So individual pledges need one
designation beside the role, **Family pledges**
([#3018](https://github.com/epiphany40223/parishkit/issues/3018),
Administrator decisions of 2026-12-10):

- **Administrators always hold it.** The Administrator role has full access
  to the whole system, so the designation is implied by the role and cannot
  be removed. At least one Administrator always exists (the
  [last-Administrator guard](admin-portal/spec.md#user-change-checks-and-alerts)),
  so someone can always see pledges.
- **Staff may be designated**, one person at a time, by an Administrator on
  the [Users page](admin-portal/spec.md#new-and-edit-user). The data
  specification
  [stores it](data/spec.md#administration-user-and-policy) as part of the user.
- **Ministry leaders cannot be designated.** Their Admin world is scoped to
  the Ministries they lead, and pledges are not per Ministry. A person who
  needs pledge access is made Staff and designated.
- **One designation covers viewing and reviewing**, and Family codes and
  Open form too: a Family's code or Open form opens that Family's own form,
  pledge included.

What the designation gates, everywhere the portal shows or sends it:

- the Family table and its export on
  [Financial stewardship](reports/spec.md#financial-stewardship-detail),
  whose totals and charts every Staff member keeps;
- [Pledges](reports/spec.md#pledges) in Review work, its count, export and
  row actions;
- a Family hub's
  [Financial stewardship tab](admin-portal/spec.md#hub-financial-tab), the
  pledge lines of its [Timeline](reports/spec.md#timeline), the review
  wizard's pledge section and the "Cannot contribute" part of
  [Limitations](reports/spec.md#limitations);
- a Family's code wherever it is shown (the
  [Campaign Family directory](reports/spec.md#campaign-family-directory)'s
  code column, Exact Family code filter and exports, a Family Timeline and a
  user's Timeline) and [Open form](reports/spec.md#open-form);
- the campaign archive download and
  [Past campaigns](campaign-history/spec.md#past-campaigns-page), which are
  Administrator-only and so always designated; and
- a [pk-admin automation session](admin-automation/spec.md#same-checks-as-the-page), which acts with
  its approving user's current access.

A Staff member without the designation keeps everything else a Staff member
has, including the Campaign Family directory (without codes, Open form or its
code-bearing downloads) and ParishSoft fixes. Where a whole page needs the
designation, its menu entry and any count are left out, and a direct
address gets the standard
[role refusal](ui-conventions/spec.md#pages-the-role-may-not-open), which
names the designation: "This page is for people designated to see
individual Family pledges. Your access doesn't include it." Where only part
of a page needs it, that part is left out, or replaced by a notice where
leaving it out would puzzle the reader, as on Financial stewardship and
for the code and Open form on a Family's Timeline. The
SQL rechecks require the designation too
(`stewardship_pledges_authorized_v1`): the financial and directory export
captures and requests, the pledge review guard and Open form's assisted
sign-in, so a crafted request still fails. A Family session Open form
started is refused from its next request once its opener loses the
designation (or Open form access at all;
[Open form](reports/spec.md#open-form) says how).
A Family Timeline export holds
the code and pledge lines only for a requester who held the designation
under the configuration it was requested under, so downloading such a file
needs the designation then and now: a requester who loses it can no longer
download a file made while they held it.

Two aggregates can still reveal one Family's pledge, and the Administrator
accepted both as they are (no in-portal small-group protection): a
[Campaign comparison](campaign-history/spec.md#comparison-report) band that holds
one Family, and the day-by-day cumulative pledges on a day only one Family
responded.

The upgrade that brings the designation designates no one: Administrators
see pledges by role, and every Staff member loses individual pledges,
Family codes and Open form until an Administrator designates them. The
release notes say so prominently, and the deploy hand-off tells the
Administrator before the upgrade.
[#3029](https://github.com/epiphany40223/parishkit/issues/3029)'s future
Campaign leader role is to hold the designation by default and may designate
Staff.

## Campaign lifecycle

A campaign moves through `draft`, `scheduled`, `active` and `closed`. State
transitions are explicit and audited, although entering `active` and `closed`
is driven by the configured local dates once the campaign is live. The sole
portal exception is a Testing rehearsal against the current `draft` campaign
until that campaign's end, before its start too
([Testing use of real credentials](architecture/spec.md#testing-use-of-real-credentials));
it does not change lifecycle state or admit Production background work.

1. **Draft**: configuration is editable and Testing mode is mandatory. Creation
   must satisfy the complete
   [authoritative database guard](data/spec.md#campaign); the portal offers it
   only while the deployment has never had a campaign.
2. **Scheduled**: Production readiness has passed, but the local start date has
   not arrived. An Admin may use the guarded pre-start withdrawal workflow to
   return it to `draft` and Testing.
3. **Active**: the half-open interval begins at 12:00:00 a.m. on the start date
   and ends immediately before 12:00:00 a.m. following the end date in the
   campaign-timezone snapshot. At that closing instant the campaign is
   `closed`; portal submissions and scheduled sends at exactly that instant are
   rejected.
4. **Closed**: Family access is denied, but reporting and reconciliation remain
   available. Apart from reopen (below), `closed` is the last state: the
   campaign stays the current campaign, in Production, for the rest of the
   installation's life.

Reopen is cut from v1
([v1 launch scope](../../plans/stewardship/v1-launch.md#cut-from-v1), item 2;
[#527](https://github.com/epiphany40223/parishkit/issues/527)); the rule below
keeps its intended design, and the [campaign data model](data/spec.md#campaign)
says what exists today.

The only reopen transition is `closed` to `active`. The Admin proposes an
extended closing date and passes the guarded readiness workflow; the end-date
change is not committed separately. The final transaction atomically applies
the new closing date only if its commit instant is within the resulting
campaign interval, preserves or asserts Production mode, issues new Family
access-link tokens, and restores Family access. Reopen never returns to
`scheduled` or changes/unlocks the original start date. Occurrences that became
due and were skipped while closed remain terminal; only explicitly configured
future schedules run after reopening.

Resolving either campaign boundary to UTC uses the scheduling DST policy: a
nonexistent local midnight moves to the first valid instant after the gap, and
an ambiguous local midnight uses its earlier UTC occurrence. The same resolved
instants gate portal access and local-day report buckets.

Structural settings lock when Production readiness atomically moves the
campaign from `draft` to `scheduled` before its start or directly to `active`
within its open interval: enabled modules, financial periods and fund mappings,
campaign Ministry set, identity/population semantics, and the campaign start
date and campaign-timezone snapshot. A Production transition at or after the
closing instant is rejected. Testing activity does not lock them.
Administrators may continue editing content, future unsent schedules, and the
end date. The configuration also admits a change of the
[Family form's pages](family-page-designer/spec.md#stored-design). An `active` campaign never unlocks structural settings.

A new draft's campaign timezone is any IANA zone the Administrator chooses
when creating it, starting on the browser's zone (see the admin portal's
[Create the campaign](admin-portal/spec.md#create-the-campaign), #1330).
Admins may edit that campaign value while it remains `draft`. Production
readiness resolves boundaries and future schedule instants from it and locks it
for the remainder of the campaign's life, including after it closes and in
its archive workbook. Changing the Parish time zone later affects only general
presentation and subsequently created drafts; it never rebuckets or reschedules
an existing campaign. A `scheduled` campaign must use Cancel go-live
to return to `draft` before its timezone can change.

Shortening a `scheduled` or `active` campaign cannot strand configured Family
mail outside the proposed interval. The edit opens a combined reconciliation
workflow listing every affected schedule; the Admin must reschedule each one to
a valid future instant or remove it. The new end date and all resulting schedule
revisions/cancellations commit atomically with exact affected counts. Any
provider-submitting or delivery-unknown affected work blocks the operation until
resolved. If the campaign closes first, the ordinary editor loses the race and
the guarded reopen workflow applies instead. Campaign settings, Dates and mail
schedules (and so the command line) offer this end-date edit
([#912](https://github.com/epiphany40223/parishkit/issues/912)); extending or
shortening it never invalidates a Family code or link before the new end.

Before the resolved start instant, a freshly authenticated Admin may use an
explicit, confirmed **Cancel go-live** workflow. It transactionally
locks the campaign, verifies that it is still `scheduled`, cancels all safely
cancellable future live work, changes global mode to Testing, invalidates the
readiness result, moves the campaign to `draft`, unlocks its structural
settings, and records the reason and complete audit event. Provider-submitting
or delivery-unknown work blocks withdrawal until resolved. A race that has
already moved the campaign to `active` is rejected. Previously deleted Testing
responses and delivery details are not restored; a later Production transition
must pass the complete readiness workflow again. Reopening a closed campaign
likewise requires readiness validation, explicit
confirmation, and an audit event before its atomic transition to `active`.

Closing a campaign stops Family access and live schedules but leaves it as
the sole current campaign in Production while reporting and reconciliation
finish. The administration UI and server both enforce the complete
[draft-creation guard](data/spec.md#campaign), so no second campaign can be
created; the server checks it transactionally rather than relying on
disabled controls.

Temporarily stopping outgoing campaign email uses the Campaign's independent
live-delivery pause, not a transition from Production to Testing. An active
campaign remains active, Family access/submissions remain live, and production
messages are durably held until the guarded resume/coalescing workflow. Testing
mode is reserved for draft preparation, pre-start Production withdrawal, or a
deployment without a current Production campaign. A closed current campaign
remains Production.

All configured Family mail times must fall within the open campaign interval
and be chronological. Financial stewardship describes a period whose inclusive
end date is the day before the first anniversary of its start. That period may
start before, during or after the campaign
([Commitment period](data/spec.md#commitment-period)).

### One campaign per installation

The Administrator decided on 2026-12-06
([#145](https://github.com/epiphany40223/parishkit/issues/145),
[#143](https://github.com/epiphany40223/parishkit/issues/143)) that a
Stewardship installation runs exactly one campaign, forever. It never runs one
campaign and then a different one. A later campaign is a fresh installation:
before the old installation is
[taken down](../../guides/stewardship-take-down.md), the Administrator downloads its
[archive workbook](campaign-history/spec.md), and the new installation imports
it as a past campaign for comparisons. Year-over-year comparisons come from
those imported workbooks, never from an earlier campaign kept in the database.

The earlier multi-campaign designs are retired: Copy campaign (cloning a
campaign into a successor draft), archive and unarchive, Return to Testing
after archive, successor drafts, historical-campaign reporting and campaign
purge. Only Copy campaign reached the portal, as a greyed-out control the
server refused, and #145 removed it. No portal page or command offers the
others, and the close-out wizard
([#527](https://github.com/epiphany40223/parishkit/issues/527)) no longer needs
an in-place next campaign. Parts of them were built, though, and remain
until #145 removes them after the current campaign and its close-out:

- The `campaign_known_state` check still admits the `archived`, `purging`,
  `purge_cleanup_failed` and `purged` states; nothing creates them. The
  campaign transition guard (`stewardship_campaign_transition_v1`) still admits
  archive and unarchive. Return to Testing after archive lives in the runtime
  transition guard (`stewardship_runtime_transition_v1`), whose restore-release
  check also names the purging states.
- Working service code that nothing calls: `transition_campaign` accepts
  archive and unarchive, `return_to_testing` returns an archived campaign to
  Testing, the work-gate reserve and release services prepare a purge, and
  the lifecycle registry lists the purge actions.
- Reachable UI branches mention archived campaigns: greyed menu reasons, the
  read-only notices on report emails and statistics, and refusals. None can
  show in practice, because nothing archives a campaign.
- The purge work gate: the `stewardship_campaign_work_gate` table, whose
  trigger admits a new gate only for an archived campaign, and its many readers
  in admission, job and report code.
- The pointer guard (`stewardship_campaign_pointer_v1`) admits creating a
  successor campaign only while every existing campaign is archived or purged.
- The `purge_inconsistency` and `purge_cleanup_failed` operational incident
  kinds.
- The report-email end option "Until the site is taken down" (stored as
  `until: archive`;
  [decision 9](report-emails/spec.md#administrator-decisions)), which in
  practice means no end date.

Issue #145 removes them in three slices, in this order:

1. **C1 (Python only):** the lifecycle actions and services (archive,
   unarchive, Return to Testing, purge and the work-gate reserve and release)
   and the tests that drive them.
2. **C2 (Python only):** the dead archived and purging branches in views,
   reads, templates and help, and their tests.
3. **D:** one frozen forward migration
   ([post-launch schema policy](operations/spec.md#post-launch-schema-policy))
   narrows `campaign_known_state` to draft, scheduled, active and closed, and
   drops the archive, unarchive, Return to Testing and purging clauses from the
   two transition guards. It refuses, committing nothing, if any campaign row
   is in a removed state; on a live installation it changes no rows. The
   Python state vocabulary narrows with it. C comes first because tests that
   write the removed states must be gone before D's check refuses them.

Some pieces stay on purpose:

- Reopening a closed campaign (above; cut from v1 and not built yet) and
  Cancel go-live are single-campaign operations.
- The `campaign_id` columns and the current-campaign pointer: Family code and
  link digests include the campaign id, so nothing rewrites it.
- The [archive workbook](campaign-history/spec.md): it is how a later
  installation gets its past campaigns.
- The stored `until: archive` value stays as data; its label is "Until the
  site is taken down" (the Administrator's wording, 2026-12-14).
- The pointer guard's successor check: once no campaign can be archived or
  purged, any existing campaign refuses a successor, so after D it is the
  database's one-campaign enforcement, despite its wording.
- Inert after D, and left alone because changing them would churn
  often-replaced functions: the work gate table, trigger and readers (no gate
  can be created), the audit payload validator's state list, the purge
  incident kinds and the dead `archived` branches inside report SQL
  functions.

## End-to-end sequence

Steps 2 and 3 describe the setup split
([#142](https://github.com/epiphany40223/parishkit/issues/142)): the setup
wizard collects no campaign, and Create the campaign creates it afterwards.
Publishing census changes in step 7 is not built yet (#528).

1. An operator runs the minimal bootstrap command and starts Compose.
2. The initial Admin authenticates with Google and completes the transactional
   setup wizard, including an initial ParishSoft load. Setup creates no
   campaign.
3. An Administrator creates the campaign with
   [Create the campaign](admin-portal/spec.md#create-the-campaign); its
   ParishSoft refresh adds the campaign's giving and Family codes.
4. Admins preview pages/mail, exercise Testing mode, and correct configuration.
5. A readiness workflow verifies integrations and deletes segregated test
   responses before moving to Production and truthfully selecting `scheduled`
   or `active` from the commit instant.
6. The system opens the campaign, sends idempotent scheduled invitations and
   reminders, refreshes ParishSoft, collects versioned responses, and reports
   progress.
7. Staff and assigned leaders perform follow-up while Admins review and publish
   supported census changes in batches.
8. The campaign closes; remaining Ministry, financial, and unsupported census
   work is exported/resolved, and the Administrator downloads the campaign's
   archive workbook before the installation is taken down.

## Global presentation rules

The portal-wide presentation rules live in the
[UX conventions](ui-conventions/spec.md), which have precedence for them:
[devices and browsers](ui-conventions/spec.md#devices-and-browsers),
[language](ui-conventions/spec.md#language-and-localization),
[numbers and money](ui-conventions/spec.md#numbers-and-money),
[dates and times](ui-conventions/spec.md#dates-and-times) and the
[date format](ui-conventions/spec.md#date-format).

## Requirement traceability

Every source requirement maps to one normative section:

| Source area | Normative specification |
| --- | --- |
| Initial setup, Google login, RBAC, config, users | [Admin portal](admin-portal/spec.md) |
| Deployment, database, sessions, responsive/security rules | [Architecture](architecture/spec.md) |
| ParishSoft refresh and atomic truth | [Background processing](background-processing/spec.md) and [data](data/spec.md) |
| Family email, critical alerts | [Background processing](background-processing/spec.md) |
| Reports by email: designed emails, blocks, schedules, recipients | [Report emails](report-emails/spec.md) |
| Family login and census/stewardship form | [Parishioner portal](parishioner-portal/spec.md) |
| Reports, charts, filters, downloads | [Reports](reports/spec.md) |
| Review of Family changes and ParishSoft publication | [Review pipeline](review-pipeline/spec.md), [data](data/spec.md) and [admin portal](admin-portal/spec.md) |
| Commands for Administrators on the deployment host | [Admin automation](admin-automation/spec.md) |
| Past campaigns, the archive workbook and comparison | [Campaign history](campaign-history/spec.md) |
| General, portal-wide UX conventions | [UI](ui/spec.md) and [UX conventions](ui-conventions/spec.md) |
| Logs and campaign replay | [Admin portal](admin-portal/spec.md) and [data](data/spec.md) |
| Compose, TLS, persistence, release, backups, tests | [Operations](operations/spec.md) |
| Hosted parishioner files and file placeholders | [Hosted files](hosted-files/spec.md) |
| Next year's starting file and its format | [Campaign setup file](campaign-setup-file/spec.md) |
| Testing changes on a laptop before Production | [Local environment](local-environment/spec.md) |

When requirements conflict, the explicit decisions and definitions in this
specification set take precedence over the
[initial narrative](../../reference/stewardship-initial-prompt.md). In
particular, email links use opaque tokens rather than embedding the manual code
in a URL;
the manual code uses eight letters from a confusable-free alphabet rather than
six alphanumeric characters to resist credential guessing; campaign history is
retained as imported archive workbooks; Staff has the named workflow-write
exceptions; whole local days replace the earlier 12:01/11:59 wording;
safety-critical operational notifications reach all current Admins instead
of using the Testing-recipient override; parish-specific configuration is authoritative in versioned YAML with
immutable PostgreSQL applied snapshots; and an installation runs one campaign,
so there is no campaign purge.
