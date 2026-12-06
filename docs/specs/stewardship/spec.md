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

One deployment serves exactly one parish. It supports many archived historical
annual campaigns, but exactly one campaign at a time is treated as the current
campaign through preparation, execution, close, and reconciliation. A
successor cannot be created until the current campaign is archived and the
deployment has completed the guarded return to Testing. A campaign may enable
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
  authorization, workflows, activity indicators, logs, and purge.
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
| View/export Family manual codes | Yes | Yes | No | Own code through login or campaign invitation email |
| Trigger/view operational background work | Yes | No | No | No |
| Trigger/view own authorized report exports | Yes | Yes | Assigned Ministries only | No |
| View all campaign reports | Yes | Yes, except system logs | Assigned-Ministry reports only | No |
| View Family-level financial detail | Yes | Yes | No | Own Family only |
| Edit additional-information follow-up | Yes | Yes | No | Submit own text |
| Edit Ministry follow-up | All Ministries | All Ministries | Assigned Ministries | Submit own requests |
| Resolve unsupported census work | Yes | Yes | No | Submit own proposals |
| Review/edit/publish API-writable census work | Yes | View only | No | No |
| View system/audit logs | Yes | No | No | No |
| Purge an archived campaign | Yes, guarded workflow | No | No | No |

"Read-only" for Staff and Ministry leaders therefore has explicit operational
exceptions: Staff may maintain follow-up/manual-resolution state, and assigned
leaders may maintain their own Ministry follow-up state. Neither exception
allows editing a Family submission or configuration.

## Campaign lifecycle

A campaign has `draft`, `scheduled`, `active`, `closed`, `archived`, `purging`,
`purge_cleanup_failed`, and `purged` states. State transitions are explicit and
audited, although entering `active` and `closed` is driven by the configured
local dates once the campaign is live. The sole portal exception is a Testing
rehearsal against the current `draft` campaign during that campaign's resolved
date interval; it does not change lifecycle state or admit Production
background work.

1. **Draft**: configuration is editable and Testing mode is mandatory. Creation
   must satisfy the complete
   [authoritative database guard](data/spec.md#campaign), including exclusion
   of every nonterminal purge request, not just purge lifecycle states.
   The prior campaign
   must be archived and the Admin must explicitly return the deployment to
   Testing.
2. **Scheduled**: Production readiness has passed, but the local start date has
   not arrived. An Admin may use the guarded pre-start withdrawal workflow to
   return it to `draft` and Testing.
3. **Active**: the half-open interval begins at 12:00:00 a.m. on the start date
   and ends immediately before 12:00:00 a.m. following the end date in the
   campaign-timezone snapshot. At that closing instant the campaign is
   `closed`; portal submissions and scheduled sends at exactly that instant are
   rejected.
4. **Closed**: Family access is denied, but reporting and reconciliation remain
   available.
5. **Archived**: the campaign is retained and read-only except for permitted
   workflow notes, guarded return to `closed`, and the guarded purge operation.
6. **Purging**: an archived campaign has entered the irreversible guarded purge
   job and is inaccessible except for Admin purge status.
7. **Purge cleanup failed**: database-owned campaign data is no longer visible,
   but generated-file cleanup needs an idempotent retry. The campaign cannot be
   restored to an earlier lifecycle state.
8. **Purged**: only the non-sensitive tombstone and purge audit metadata remain.

v1 builds the states through `closed`. Archive, unarchive, reopen, Return to
Testing and purge are cut from v1
([v1 launch scope](../../plans/stewardship/v1-launch.md#cut-from-v1), items 1
and 2; [#527](https://github.com/epiphany40223/parishkit/issues/527)); the
rules below keep their intended design, and the
[campaign data model](data/spec.md#campaign) says what exists today.

The only purge transitions are `archived` to `purging`; `purging` to `archived`
only if the job fails before its first deletion batch commits; `purging` to
`purged` or `purge_cleanup_failed`; and `purge_cleanup_failed` back through
cleanup to `purged`. After irreversible deletion starts, the campaign remains
inaccessible until cleanup succeeds.

The only unarchive transition is `archived` to `closed`. It is permitted only
while the Campaign is still exactly `archived` and is still the global current-
campaign pointer, no other campaign is `draft`, `scheduled`, `active`, or
`closed`, and it has no nonterminal `PurgeRequest` or conflicting campaign work.
Once Return to Testing clears that pointer, the historical Campaign cannot be
unarchived. The transition requires explicit
confirmation and audit. It preserves the global mode and does not enable
Family access or restart schedules; those effects require the distinct closed-
campaign reopen workflow.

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
end date. An `active` campaign never unlocks structural settings.

A new draft's campaign timezone is any IANA zone the Administrator chooses
when creating it, starting on the browser's zone (see the admin portal's
[Create the campaign](admin-portal/spec.md#create-the-campaign), #1330).
Admins may edit that campaign value while it remains `draft`. Production
readiness resolves boundaries and future schedule instants from it and locks it
for the remainder of the campaign's life, including closed, archived, and
historical reporting. Changing the Parish time zone later affects only general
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

Successor-campaign preparation is intentionally sequential. The administration
UI and server both enforce the complete
[draft-creation guard](data/spec.md#campaign), including unfinished purge
preparation as well as campaign lifecycle restrictions. The server checks it
transactionally rather than relying on disabled controls. Closing a
campaign stops Family access and live schedules but leaves it as the sole
current campaign in Production while reporting and reconciliation finish. The
Admin must resolve remaining campaign work, archive the campaign, and then use
the guarded web workflow to return the deployment to Testing before creating a
successor draft. Return to Testing opens the only exceptional-purge window; an
Admin either completes the guarded purge then or defers it until the next
campaign has also been archived and returned to Testing. Creating the successor
draft closes that window. Archived campaigns remain available for historical
reporting when not purged.

In the Admin portal, successor drafts and historical-campaign reporting are
superseded by the [navigation decisions](admin-portal/spec.md#navigation-decisions):
the deployment moves to a single campaign (#145), and until then those
controls are greyed out and refused by the server.

Temporarily stopping outgoing campaign email uses the Campaign's independent
live-delivery pause, not a transition from Production to Testing. An active
campaign remains active, Family access/submissions remain live, and production
messages are durably held until the guarded resume/coalescing workflow. Testing
mode is reserved for draft preparation, pre-start Production withdrawal, or a
deployment without a current Production campaign. A closed current campaign
remains Production until archive and Return to Testing.

All configured Family mail times must fall within the open campaign interval
and be chronological. Financial stewardship describes a period whose inclusive
end date is the day before the first anniversary of its start. An overlap
between campaign dates and that period is allowed only after a visible warning
and Admin confirmation.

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
   work is exported/resolved and the campaign is archived.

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
| Testing changes on a laptop before Production | [Local environment](local-environment/spec.md) |

When requirements conflict, the explicit decisions and definitions in this
specification set take precedence over the
[initial narrative](../../reference/stewardship-initial-prompt.md). In
particular, email links use opaque tokens rather than embedding the manual code
in a URL;
the manual code uses eight letters from a confusable-free alphabet rather than
six alphanumeric characters to resist credential guessing; campaign history is
retained; Staff has the named workflow-write exceptions; whole local days
replace the earlier 12:01/11:59 wording; safety-critical operational
notifications reach all current Admins instead of using the Testing-recipient
override; parish-specific configuration is authoritative in versioned YAML with
immutable PostgreSQL applied snapshots; and campaign purge is an Admin web
workflow rather than an offline command.
