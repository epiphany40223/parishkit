# Stewardship data and reconciliation

This specification defines authoritative records, lifecycle states, source
snapshots, response versioning, and ParishSoft reconciliation. Portal behavior
is defined in the [administration](../admin-portal/spec.md) and
[Parishioner](../parishioner-portal/spec.md) specifications.

## Storage principles

PostgreSQL is the durable source for application state. Every mutable domain
record has created/updated UTC timestamps and actor/correlation metadata.
Configuration and workflow edits use optimistic concurrency or row locks so
two browsers cannot silently overwrite one another.

ParishSoft raw identifiers are retained as DUIDs without reuse. Application
primary keys are opaque UUIDs. Monetary values use fixed-precision decimal
columns and never binary floating point. Date-only values remain date columns;
instants are timezone-aware UTC.

Historical records reference immutable versions rather than mutable display
objects. For example, a submission references the source snapshot and content
version it used, while a delivered email references the redacted rendered
subject/body, intended recipients, template version, and fingerprints for any
credential-bearing substitutions. The plaintext code or link token is never
retained as ordinary rendered content.

## Core records

### Parish and integrations

`AppliedConfigurationVersion` is the immutable database snapshot of one
schema-versioned authoritative Stewardship YAML document. It records YAML
version ID and digest, schema version, predecessor, canonical non-secret
document, the digest of its normalized rows, and the schema that validated
it. The immutable `ConfigurationActivation` ledger records when, in what order
and by which request (none for the first) a version was activated, each
version at most once;
`SystemConfiguration` points at the one active version. The active row
must match the atomically selected YAML manifest digest; runtime code cannot
edit a normalized configuration row directly.

`ConfigurationChangeRequest` is the immutable request: patch, base digest,
candidate digest and actor. Its state is that of its latest append-only
`ConfigurationRequestCheckpoint`:
`staged`, `validating`, `prepared`, `yaml_activated`, `applied`, `failed`, or
`cancelled`. The installer state machine is idempotent. A stale base fails
without changing YAML; a crash after YAML activation leaves the application
fail-closed until the installer's next pass activates the prepared matching
database snapshot or selects the previous YAML again
([configuration](../architecture/spec.md#configuration-and-secrets)). An
ordinary change's `yaml_activated` commits with its activation, so a request
whose activation failed is still `prepared`. A release before
[#4091](https://github.com/epiphany40223/parishkit/issues/4091) could leave an
Administrator's request at `yaml_activated`. Once the YAML agrees with the
database again, the installer finishes it, or records it as failed when its base
has changed, it no longer passes its checks, or the database has refused it for
15 minutes ([#4098](https://github.com/epiphany40223/parishkit/issues/4098)). A
refusal recorded during the activation itself comes first, and the previous YAML
is selected right after it. The database allows these failures to the
installer's login alone.

Even without a crash, applying a request selects the new YAML a moment
before its database activation commits. While the selected YAML is exactly
one activation ahead (its predecessor digest is the active database digest,
and the active version is not the initial-setup bootstrap), authority checks
report a distinct *activation in progress* rather than a generic mismatch.
Work that meets it waits briefly and tries again, outside any transaction
because the activation needs the work-order lock: background tasks for up to
15 seconds, Admin pages for up to 3, and a Family's request for up to 5, in a
limited number of web threads
([Form state and navigation](../parishioner-portal/spec.md#form-state-and-navigation)).
The installer holds its session lock
from YAML selection through activation, so a one-step mismatch seen twice
while that lock is free is an interrupted activation, not one in progress: it is
the ordinary mismatch that requires recovery, at once. A background wait
that runs out holds the work (never failing it) and records a durable
`task_timed_out` entry (`what` `configuration_activation`, its limit and
elapsed time) at WARNING; an Admin page's or a Family request's logs only the
process-log line. An
Admin poll that still meets it answers its ordinary `503` retry response,
which is not logged as a server error; every other `503` still is. Every
other mismatch still requires recovery. See
[background holds](../background-processing/spec.md#configuration-activation-holds).

An exceptional end-date/reopen candidate may lose its date eligibility or
readiness before database activation can succeed. Its dedicated cancellation
workflow records an immutable `CampaignConfigurationAbort` before restoring
the YAML manifest to the exact predecessor that is **still active in the
database**. The installer must prove the candidate was never applied, serialize
cancellation against activation, recheck current Admin authority, and recover
an interrupted manifest restoration from that journal before ordinary recovery.
The request then ends as failed with `invalid_candidate`; the abort preserves
its specific reason. This narrow cancellation never rolls back an applied
version, removes prepared history, or chooses an arbitrary side of a mismatch.
Ordinary configuration recovery retains the forward-only contract above.

Initial setup has the same narrowly scoped journaled cancellation exception,
approved September 12, 2026. An immutable setup abort binds the original setup
attempt, its exact configuration request, the still-applied bootstrap predecessor,
and the selected-but-unapplied candidate. Before restoring that predecessor's
manifest, the installer must prove the candidate was never activated, serialize
against final activation, and verify the original attempt's cancellation or
expiry. Replaying the journal never restores an arbitrary version or rewinds a
later coherent configuration. Final database activation, source selection,
and the configured marker commit atomically (setup creates no campaign, so no
Family codes, #142); there is no applied-configuration
interval in which setup cancellation is still allowed. Abort recovery precedes
ordinary forward recovery, and cleanup cannot finish until selected YAML and
the applied bootstrap digest agree. Safe journal/checkpoint history is retained;
wizard-only values/files are scrubbed by their owning cleanup services.

Configuration requests identify their authority as authenticated Admin
(`admin`), the explicit
[offline operator-recovery workflow](../operations/spec.md#offline-admin-access-recovery)
(`operator_recovery`), or an offline conversion made by a release upgrade
(`operator_upgrade`: the
[users upgrade](../operations/spec.md#users-upgrade-from-sign-in-rules) and
the report email conversion). An upgrade request stores its operator, reason
and confirmed deployment, and no portal actor or recovery target.
Operator recovery stores a named operator, reason, confirmed deployment/target, and
stable recovery-operation ID rather than fabricating a PortalUser. Enforce
operation-ID uniqueness and the permitted Administrator-user-only patch in
that dedicated service; web/caller-supplied authority fields cannot select it.
Normal configuration APIs retain current-Admin and CSRF checks. Recovery uses
the same installer checkpoints and atomically records its required session
revocation, parish-owned audit, and security-event/notification intents with
matching database activation.

A configuration request stores a client idempotency key and canonical
payload/base-digest fingerprint. Enforce uniqueness per actor/key: identical
retries return the same request/status, while key reuse with a different
payload is rejected. Status responses include the request's applied-version
ID/digest only after matching YAML/database activation. Lookup and retry
require current authorization; idempotency is not a bypass of role, CSRF, or
activation guards. A retry by the same Administrator with the same capability
returns its original request even when the confirming page's own scope check
would now refuse a new one (for example, Create the campaign once its campaign
exists, or an editor whose settings changed since the review), because no
second change is recorded (#142). [User changes](../admin-portal/spec.md#portal-user-management)
are ordinary requests made by Review and Apply; the user-management autosave
queue this paragraph once served is retired (#952).

There is exactly one materialized `Parish` row for each applied configuration
version containing the display name, main website URL, IANA timezone, valid US
main phone number, optional HTTPS online giving URL and date format, and
branding references. The chosen
[palette](../ui/spec.md#accent-and-identity) is in the version's document
only, where a check admits the six codes (#3012). Public origin remains solely
authoritative in deployment configuration and is not duplicated as an editable
Parish value. Logo uploads produce normalized favicon, icon, menu, and large
variants. Accepted inputs are PNG, JPEG, or WebP; files are decoded and re-
encoded before use. A campaign's optional `artwork` value (absent when
empty) holds its theme artwork: `images` maps the `banner`, `welcome`,
`member`, `financial` and `closing` slots to single-image branding bundles (a
`banner` image, or a `section` icon for the page slots), and `hide_banner`
lists, in canonical order, the Family emails that skip the banner. Selected
images are pinned against staging cleanup like the logos, and `artwork` is
exempt from the live-campaign structural lock.

A campaign's optional `reminder_workgroup` value (absent when unset; #861)
is the name, trimmed text of at most 200 characters, of the ParishSoft Family
WorkGroup whose Families get no Reminders. It is exempt from the live-campaign
structural lock too (Python admission and the configuration pointer guard,
frozen migration 0015), so it can change while the campaign runs, and needs
no configuration schema version: like `artwork`, documents without it stay
valid. Each source refresh records what it read in its snapshot cursor's
load evidence, `cursor.load.reminder_workgroup = {name, found,
family_duids}`; when `found` is false, `family_duids` is the set the
snapshot before it applied, kept until a refresh finds the named WorkGroup
(#1305), not a membership ParishSoft reported. Nothing else stores the membership, and no Family row,
eligibility flag, code or link changes because of it. The current snapshot's
record applies while the campaign names any WorkGroup, even one whose `name`
differs from the record's until a refresh reads it, and never while the
setting is cleared (see
[background processing](../background-processing/spec.md#family-invitations-and-reminders)).

One versioned `SystemConfiguration` holds the global `testing` or `production`
mode, single valid Testing recipient, current campaign pointer and durable
`restore_review_required` gate. Each change of mode, campaign pointer or
restore gate is one immutable `RuntimeTransition`, audited as
`runtime_transition` (a restore review's start and release have audit types of
their own, `restore_review_started` and `restore_review_released`). The system
starts in Testing. Mode is not historical campaign data: deliveries/submissions snapshot
the mode in which they occurred so old records retain their meaning after a
later global transition. The restore gate is an independent fail-closed state;
Testing-mode Family access does not override it. The gate also carries restore
ID, backup snapshot instant, and activation and release times. It is cleared
only by the state-aware release transaction defined in
operations, which updates current Campaign state and global mode atomically.

Applied integration records materialize non-secret YAML settings and credential
fingerprints: the expected ParishSoft organization
(`parishsoft.organization_id`), the Google sign-in client
(`google_oauth.client_id`) and Workspace delegated identity
(`google_workspace.delegated_email`), the outgoing sender, reply address and
optional sender name (`email.sender`, `email.reply_to`, `email.sender_name`),
the optional Slack channel (`slack.channel_id`), the backup's Google Drive
folder link (`backup.target`), and the public backup encryption key
(`backup_key.public_key`). Secret values remain in credential files.

`SecretReplacementRequest` records target type, sealed-staging reference and
expiry, actor and the acting session's sign-in instant, expected prior fingerprint, validation/test and
installer checkpoints, resulting safe fingerprint, consumer acknowledgement,
and terminal outcome. It never stores plaintext. A target-specific uniqueness
constraint permits only one nonterminal request per credential target; only the
matching installer identity may claim it. Expiry/failure cleanup removes the
sealed payload while preserving non-secret audit metadata.

### Retired Ministry activity

The parish-wide Ministry activity override is gone (Administrator decision,
2026-10-13, [#1267](https://github.com/epiphany40223/parishkit/issues/1267)):
a Ministry is offered when it is in the promoted catalog and the campaign's
Ministry selections (see the
[Ministries page](../admin-portal/spec.md#ministries-page)). Its
configuration section, `ministries` (records of a stable UUID, ParishSoft
organization ID, Ministry DUID and an explicit `active` flag), is retired:

- A new or changed configuration (YAML installation, setup, an Admin or
  command-line request, operator recovery) that holds any `ministries`
  record is refused with a validation error naming the section and saying
  to delete its records, as a configuration with a record in a section it
  does not accept is refused. An empty section is accepted. SQL refuses
  such a version too (`stewardship_ministry_complete_v1`).
- Applied history keeps what it recorded: its schema discriminators
  (`ministry-activity-v4` and its request formats) keep their meaning, and a
  stored version with records still verifies, its shape checked as before,
  from the document itself.
- A configuration whose applied version still holds records can change only
  by a request that removes them; any other change carrying them forward is
  refused.

The `stewardship_ministry_activity` table, which projected the section per
applied version, and its trigger functions are dropped by a forward
migration ([post-launch schema policy](../operations/spec.md#post-launch-schema-policy)).
That migration refuses to run while the active configuration still marks a
Ministry inactive, so a hidden Ministry never reappears unannounced;
Production had none.

### Campaign

A `Campaign` includes:

- UUID, unique human name, optional stewardship year label, and lifecycle state;
- an IANA campaign-timezone snapshot, chosen at creation (any catalog zone);
- local start/end dates and their resolved UTC boundary instants;
- enabled census, Ministry, and financial modules;
- references to the global mode transitions under which it was exercised;
- first-live-delivery and first-live-submission timestamps;
- live-delivery-pause flag/version, actor, reason, start/resume times, and
  post-close resolution metadata;
- initial/reminder mail schedules and template versions;
- campaign-owned content versions;
- the selected set of Ministry DUIDs, the
  [Ministry leader](#ministry-leaders) roles (`ministry_leader_roles`) and the
  roles that are not [active](#active-ministry-roles)
  (`ministry_inactive_roles`);
- the [Families rule](#campaign-families) (`campaign_families`), fixed at
  creation;
- [commitment period](#commitment-period), comparison period, and mapped
  fund DUIDs;
- configurable share-option versions;
- additional-information enabled flag;
- the Family form's pages (`family_pages`) and its three "cannot" boxes
  (`family_boxes`), each absent for the usual ones, and the parish's own questions
  (`family_questions`), absent if there never was one
  ([stored design](../family-page-designer/spec.md#stored-design));
- [report email](../report-emails/spec.md) schedules (which replaced the
  daily/weekly Admin digest schedules); and
- theme `artwork` and `reminder_workgroup` (described under
  [Parish and integrations](#parish-and-integrations)).

An older campaign may also hold an optional `talent_options` list. The Family
form stopped offering talents
([#970](https://github.com/epiphany40223/parishkit/issues/970)), so the value
is inert history: it is still validated when present and still part of the
Family form's definition digest, so forms issued earlier still verify, but
nothing offers or edits it. The database no longer reads it: migration 0056
dropped the built-in talent defaults function, and the response guard
accepts only an empty `talents` map on each new response's Member entries.
Submitted responses keep whatever talents they recorded.

Every configurable Campaign field above is materialized from and references the
exact `AppliedConfigurationVersion` that defined it. Lifecycle state, global
mode references, delivery/workflow state, and other runtime facts remain
PostgreSQL-authoritative and are not written back into YAML. A configuration
change creates a new applied version and normalized Campaign configuration while
preserving prior versions for submissions, messages, reports, and audit.

Database constraints allow one campaign at a time that is not archived, and
ensure at least one module is enabled. The
commitment period has an inclusive end equal to the day before its first
anniversary. The immediately preceding equivalent period is the default
comparison period, but fund mappings are explicit.

#### Commitment period

The **commitment period** is the one period a campaign asks Families to
commit to: pledges are commitments of treasure, and Ministry joins and
leaves are commitments of time and talent, so both apply to it (the
Administrator,
[#2293](https://github.com/epiphany40223/parishkit/issues/2293),
2026-10-27). For Stewardship 2027 it runs from January 1 to December 31,
2027. Every page, help text and review calls it that:
**Commitment period start** and **Commitment period end**, with **Pledge
funds** for the funds pledges are matched on. It was called the "upcoming
financial period"; "stewardship year" was rejected because the period need
not be a calendar year, and "financial period" because it reads as pledges
only. The comparison period keeps its name.

The stored configuration keeps its keys: the period is still
`values["financial"]` (`start`, `end`, `fund_duids`), so renaming it
rewrote no data and every emailed Family code and link keeps working. The
period still exists only while Financial stewardship is enabled.

- **Validation.** The commitment period is exactly one year long, and it may
  start before, during or after the campaign (the Administrator,
  [#3256](https://github.com/epiphany40223/parishkit/issues/3256),
  2026-12-15): a parish that pledges for calendar 2027 may ask in January
  and February 2027. Nothing compares the two, on any page, from the
  command line or in the database (migration 0241). This replaced the rule
  that the period starts after the campaign ends (#2293), which had
  replaced an overlap confirmation. The stored `overlap_confirmed` key
  stays and is read by nothing: a saved value is kept and new saves store
  `false`; the deprecated commands' documents that still carry the retired
  member are accepted and it is ignored.
- **Suggested dates.** Create the campaign suggests a calendar year by the
  campaign's start date, with the year before as the comparison period
  ([first page](../admin-portal/spec.md#create-the-campaign)).
- **Pledges** are matched by `pledgeStartDate` inside the commitment
  period, as before ([Financial stream](../review-pipeline/spec.md#financial-stream)).
- **Giving history** is the comparison period's alone: the Family form,
  Financial stewardship and the statistics each total only records dated in
  it. A refresh asks ParishSoft for the gifts of the comparison period only,
  also once the commitment period has begun, so that an odd gift no figure
  counts can't stop it
  ([#4211](https://github.com/epiphany40223/parishkit/issues/4211)). Pledges
  are read for both periods. A gift dated in both, when the periods overlap,
  is one of the comparison period.
- **Ministry hand-entry checks** read ParishSoft's Ministry memberships as
  of the later of the refresh's own date and the commitment period start
  ([Ministry roster date](../review-pipeline/spec.md#ministry-roster-date)).
- **The Family form's current Ministries** stay today's roster, as of the
  refresh date: what the Family sees is what ParishSoft holds now, by the
  [roles that count](#active-ministry-roles).

The campaign-creation service and a transactional database guard permit at most
one current campaign across `draft`, `scheduled`, `active`, and `closed`. An
installation runs one campaign
([One campaign per installation](../spec.md#one-campaign-per-installation)),
so in practice the guard admits a new draft only while the deployment has
never had a campaign (the checks are listed below).
The only backward transition among these current-campaign states is the
guarded, pre-start `scheduled` to `draft` Production withdrawal defined by the
[campaign lifecycle](../spec.md#campaign-lifecycle). It changes global mode to
Testing and invalidates readiness in the same transaction; database guards
reject it after the campaign has become `active`.

Initial Production readiness may move `draft` to `scheduled` before the
resolved start or directly to `active` within the half-open interval. The
transaction rejects a commit at/after close and locks structural settings in
either successful state, including the campaign-timezone snapshot. Every
campaign boundary, schedule occurrence, digest day, report bucket, and
campaign-local rendering thereafter uses that immutable snapshot rather than
the mutable Parish default. Direct activation creates already-due live work
under the ordinary stable idempotency and fulfillment keys.

The guarded reopen transition moves `closed` directly to `active` only when its
proposed extended closing instant is after the transaction time. The end-date,
Campaign/global-mode updates, and activation of the prepared access-token
generation commit atomically; token generation/encryption/insertion finishes
asynchronously before confirmation. The final transaction changes a generation
pointer rather than rewriting every Family token;
failure preserves the prior end date and mode. Original start and structural
settings remain locked.

v1 does not build reopen
([v1 launch scope](../../../plans/stewardship/v1-launch.md#cut-from-v1),
item 2; [#527](https://github.com/epiphany40223/parishkit/issues/527)).
Archive, unarchive, Return to Testing and purge are retired by the
single-campaign decision. Their lifecycle registry entries
(`campaigns/lifecycle.py`) and some storage primitives exist, but no Admin
page or command calls them, and #145 PRs C and D remove them after the current
campaign. There is no `PurgeRequest`. Draft creation checks the mode, the
pointer, that every existing campaign is archived or purged (in practice, that
no campaign exists), that no restore review is pending, and that no
`CampaignWorkGate` (the purge reservation) is preparing or running.

A post-go-live end-date edit
([#912](https://github.com/epiphany40223/parishkit/issues/912); pages and
command in the
[Admin portal spec](../admin-portal/spec.md#campaign-configuration)) binds
its `edit_end` `CampaignConfigurationIntent` in the same durable transaction
that records its configuration request, at the campaign and runtime versions
the confirmation rechecked under the work-order lock, so the installer never
selects the request without it. The configuration installer service passes
the owning admission for `edit_end` (`campaigns/live_end_date.py`); a
`reopen` intent has no owner until
[#527](https://github.com/epiphany40223/parishkit/issues/527), so it would
stay staged. The intent binds no token generation, so Family credentials are
untouched and keep working until the new closing instant; activation retires
the pending close occurrence and allocates one at the new instant.

The installer refuses an end edit that can no longer apply, rather than
retrying it ahead of every later request
([#944](https://github.com/epiphany40223/parishkit/pull/944)): the campaign
or runtime version changed, a restore review began, the campaign closed or
its previous end passed, the new end passed, its close work is claimed, or a
`CampaignWorkGate` is preparing or running. It judges these first in
preflight (the request fails, `stale_base` for a version change and
`invalid_candidate` otherwise, with no file written), again once the
candidate is prepared but before the YAML switch, and last inside the
activation transaction, where a refusal by the activation trigger itself
rolls back to a savepoint. After preparation, the refusal is recorded as the
abort journal above, attributed to the request's actor with a fixed reason,
and its restoration follows, so the request ends failed with
`invalid_candidate` and its predecessor selected, and an interrupted
restoration resumes from the journal. The configuration installer inserts
that journal only for these refusals, but the database does not enforce the
reason: the journal's trigger admits a row only for an unapplied request,
past staging, whose candidate is prepared on the base that is still applied.
An Administrator's cancellation of a
stuck change uses the same journal, through Change status's
[Cancel this change](../admin-portal/spec.md#cancelling-a-stuck-end-date-change),
which an automation session reaches through `pk-admin post` (the
`config request cancel` command was retired by #2780); it is the only way
to cancel an unapplied candidate. Any Administrator may cancel another
Administrator's change (#2874): the journal is attributed to the one who
cancelled, and its request keeps the one who made it, whom the
cancellation's audit context names as `author_id` (#2919).

`CampaignBoundaryOccurrence` stores campaign, kind (`start` or `close`),
resolved UTC boundary, immutable execution revision, state (`pending`,
`succeeded` or `skipped`), completion time, reason, and its `campaign_boundary`
task and fence; attempts and leases are that task's. A successful one links to
the immutable `CampaignTransition` that holds the states before and after. Its
end is audited as `campaign_boundary_completed` or
`campaign_boundary_skipped`. Execution revisions are positive, monotonically
increasing integers per campaign and boundary kind, allocated under the
Campaign/global locks. A unique constraint on campaign, kind, and execution
revision makes scheduler insertion and recovery idempotent: repeated scans
reuse the current revision, not a previously replaced occurrence for that date.
The transition and successful occurrence state commit
in one transaction under Campaign/global locks; obsolete occurrences terminate
with a structured reason rather than rewriting campaign history.
Changing an end date A to B and back to A is supported. Every replacement gets
a fresh occurrence/revision and task root; prior terminal occurrences, task
outcomes and replacement audit remain immutable. Only the current revision
may execute lifecycle effects. Replaying an obsolete hint may acknowledge its
cancellation, but cannot revive it or affect the replacement.

Live delivery pause is orthogonal to lifecycle and global mode. It never changes
an `active` Campaign to Testing, never changes live Submission classification,
and never reroutes a `production` OutboxMessage. Outbox rows held by it remain
in their ordinary nonterminal state with a structured pause-hold reference;
the dispatch claim must check both state and current pause version.

`CampaignSetupReview` (`stewardship_campaign_setup_review`, frozen migration
0105, [#1404](https://github.com/epiphany40223/parishkit/issues/1404)) records a
[Campaign setup step](../admin-portal/spec.md#create-the-campaign) an
Administrator kept as is: campaign, step key (`settings`, `share_options`,
`content`, `schedules` or `images`), item key (empty for the whole step, or,
for `content`, one Pages and emails item: its kind and slot and, when it has
saved text, that revision's id without hyphens, such as
`page:welcome_<32 hex digits>`, or `page:census` for an empty page; #1404
PR 6b), actor and time, unique on
campaign, step and item. It is insert-only: the web role holds SELECT and
INSERT only, and its guard admits an INSERT only from a current Administrator,
for the current campaign while the system is in Testing mode, the campaign is
a draft and no go-live has started, and requires the
`campaign_setup_step_reviewed` audit event in the same transaction. Rows are
retained with their campaign: the guard refuses every DELETE.

`CampaignSetupUpload` (`stewardship_campaign_setup_file`, frozen migration 0281,
[#527](https://github.com/epiphany40223/parishkit/issues/527)) keeps
[last year's starting file](../campaign-setup-file/spec.md#a-new-sites-upload) on a
new site: at most one row (`id` is 1) with the file's bytes, name and SHA-256, a
version, the uploader and the time. Its guard admits an INSERT or UPDATE only from a
current Administrator, in Testing mode, outside a restore review and while no
campaign exists. It checks the size (28 MiB) and the digest, and sets the version and
time itself. A row may be deleted at any time: Start fresh does it, and
[going live](../campaign-setup-file/spec.md#a-new-sites-upload). Only the web role has
rights.

Deleting a Campaign through ordinary CRUD is impossible. Closing retains all
relationships, and there is no campaign purge: an installation is taken down
after its archive workbook is downloaded
([One campaign per installation](../spec.md#one-campaign-per-installation)).

### Campaign Families

Status: built
([#1393](https://github.com/epiphany40223/parishkit/issues/1393),
Administrator redesign 2026-10-24): the rule's storage, its configuration
guard (frozen migration 0175), refreshes that apply it and the choice on
Create the campaign. Every campaign created before it keeps the
[legacy rule](#the-existing-campaigns-rule).

A campaign is sent to its **campaign Families** ("Families in this
campaign"): the Families its **Families rule** selects from the promoted
ParishSoft data. They are the Families a campaign targets, who may or may not
be what anyone would call active parishioners, so nothing calls them "active
parishioners" any more; the [wording
convention](../ui-conventions/spec.md#campaign-families-wording) lists the
words pages, downloads, the CLI and the specs use. A campaign Family is what
the code and the rest of this specification call *Portal-eligible*
(`portal_eligible`): it gets a Family code and link, the Family form and the
Family email, and it is counted in every campaign population. Nothing else
changes meaning: email eligibility, deliverability, Testing rehearsals, the
[drop check](../background-processing/spec.md#full-cycle) and the
[refresh reconciliation](#parishsoft-refresh-reconciliation) all read the
same flag.

The Administrator chooses the rule on [Create the
campaign](../admin-portal/spec.md#families-in-this-campaign), and it can
never be changed after the campaign is created: a campaign never gains or
loses Families because its rule changed, so no emailed code or link is ever
affected by a rule change. Families still enter and leave the campaign when
their ParishSoft data changes, exactly as Families became and stopped being
active registered Families before (below).

**The rules.** Every rule is three conditions joined by AND:

| Rule | Registered to this parish | Family group | At least one Member whose Status is |
| --- | --- | --- | --- |
| **Active parishioners** (preset) | yes | the group named exactly "Active" | Active |
| **Active parishioners and Staff** (preset) | yes | the group named exactly "Active" or exactly "Staff" | Active |
| **Advanced** | yes, or not required | any of the chosen groups (one or more), where "(No Family Group)" means a Family with no group | any of the chosen statuses (one or more of Active, ActOther, Unknown) |
| **Legacy** (only campaigns created before this rule existed) | yes | any group except the one named exactly "Inactive", or no group | anything except Inactive or Deceased (an empty status counts) |

- *Registered to this parish* is today's `family_is_parishioner`: the
  Family's `registeredOrganizationID` equals the configured ParishSoft
  organization. Advanced's "not required" admits Families registered
  elsewhere or nowhere; it never means "only Families registered elsewhere".
- A Member's Status is ParishSoft's `memberStatus`, compared exactly. A
  Deceased or Inactive Member never satisfies a preset or Advanced rule, since
  neither status can be chosen.
- ParishSoft's Family groups are a fixed list: a parish cannot rename, add
  or delete them (Administrator, 2026-10-24). So preset groups match by exact
  name, as the legacy rule's "Inactive" always has, the presets mean the same
  thing in every parish's data, and nothing handles a renamed group.
- Advanced groups are chosen from the group lookup the latest promoted
  snapshot recorded: every group, including groups no Family is in, the
  "Inactive" group and oddly named ones such as "(blank)" (a real group,
  not the absence of one), each stored by `famGroupID` with its name. Lookup
  IDs are positive integers.
- A Family with no group has `famGroupID` 0 or none, which the snapshot
  already records as no `family_group`. No preset selects it. Advanced
  offers it once, as the choice **(No Family Group)**, stored as
  `{"id": 0, "name": "(No Family Group)"}`, which matches exactly the
  Families with no group. "No Family Group" is only ParishSoft's own screen
  label for such a Family, not an entry in the group lookup: a read-only
  check against real ParishSoft on 2026-10-24 found 18 lookup groups, none
  of them "No Family Group", and a Family set to "No Family Group" in
  ParishSoft returned `famGroupID` 0
  ([#1393](https://github.com/epiphany40223/parishkit/issues/1393)). Should
  a lookup ever hold a group named exactly "No Family Group", Advanced still
  shows one such choice: (No Family Group) then also matches that group, and
  the group is not listed again.
- A chosen group (preset name or Advanced ID) that a later refresh no longer
  finds is not expected, since the list is fixed, but is still safe: it
  matches no Family. The refresh records the missing group in its load
  evidence and raises an Admin alert naming it; the drop check stops a refresh
  that would lose many Families that way, and the Administrator decides with
  [accept a large ParishSoft change once](../admin-portal/spec.md#accept-a-large-parishsoft-change-once).
  Until the Admin alert is built, the refresh logs a WARNING with the
  failure category `campaign_family_group_missing` (never the name).

One parish-neutral predicate in `parishkit/parishsoft.py` (for example
`family_matches_rule(family, rule, organization_id)`) evaluates every rule,
the legacy one by calling today's `family_is_active` and
`family_is_parishioner`, which other ParishKit tools keep using unchanged.

**What each flag means.** The snapshot's Family row keeps `active` and
`parishioner` with today's meanings (the legacy rule's group and Member test,
and registration). `active` stays the flag [Ministry leader](#ministry-leaders)
sign-in reads (Administrator decision, 2026-10-15): the Families rule decides
only which Families get the Family form and email. `portal_eligible` becomes
"matches the campaign's Families rule". `email_eligible` is
`portal_eligible` and at least one head (Head, Husband or Wife) whose Member
Status is one of the rule's statuses (Active for both presets; the chosen
statuses for Advanced), who is not Deceased, and who has a valid email
address (Administrator decision, 2026-10-24). So a campaign Family is never
emailed through a head whose status the rule does not accept; such a Family
is reached by postal mail, as a Family with no email is today. The legacy
rule keeps today's email test exactly (any head not Inactive or Deceased,
with a valid email address), so nothing changes for the
[existing campaign](#the-existing-campaigns-rule). The snapshot's
`active_head_duids` lists the heads the email test accepts: under the
legacy rule exactly today's list, and under a preset or Advanced rule only
the heads whose status the rule accepts, so every reader that reaches a
Family through its heads (the SQL that chooses the email addresses, mail
names, the directory and reports) follows the rule with no change of its
own. Under a preset or Advanced rule each Family row also carries the rule's
digest (`campaign_families`), which the Families check compares with the
rule its load recorded; a legacy row carries none, so it is byte for byte
the row it was before rules existed.

Under an Advanced rule a Family can be a campaign Family while the
snapshot's `active` is false (for example one in a chosen "Inactive"
group). Its `FamilyCampaign` row then records `active` true: on the
campaign's own row `active` means active in this campaign, ParishSoft's flag
or a campaign Family, because delivery reads that row's `active` with its
eligibility. Under the legacy rule every campaign Family is active, so the
row's flag is ParishSoft's, as before; the status reason reads as a campaign
Family, not as inactive.

**Storage.** The rule is a campaign configuration value,
`values.campaign_families`, materialized and versioned like the campaign's
other configurable fields ([Campaign](#campaign)):

- `{"rule": "active_parishioners"}`
- `{"rule": "active_parishioners_and_staff"}`
- `{"rule": "advanced", "registered": true, "family_groups": [{"id": 0,
  "name": "(No Family Group)"}, {"id": 12, "name": "Active"}],
  "member_statuses": ["Active", "ActOther"]}`
  (`registered` is a boolean; both lists are non-empty, without duplicates, in
  a canonical order; group IDs are non-negative, 0 meaning no group;
  statuses are a subset of the three).

A configuration with no `campaign_families` value means the legacy rule;
that value is never written. Applied configuration versions are immutable and
digested, so the existing campaign's versions are not rewritten to add one.

One frozen forward migration (number assigned centrally) per the
[post-launch schema policy](../operations/spec.md#post-launch-schema-policy):

Frozen migration 0175 replaces the configuration pointer guard
(`stewardship_campaign_pointer_v1`) with 0166's body plus two checks: a
configuration for a campaign that already exists must carry exactly the
value that campaign's current configuration carries, absent staying absent,
in every campaign state, so the rule is fixed from creation for the
existing campaign and every later one; and a configuration that creates a
campaign may carry a `campaign_families` value only in one of the canonical
shapes above. `campaign_families` is not added to the live structural
exemptions. The function stays an invoker function and the file ends with a
self-verifying `DO` block. The Admin portal and the CLI always write a rule
when they create a campaign; the guard does not require one, because a
campaign created without one simply keeps the legacy rule, and the
disposable test campaigns that prove the legacy behaviour are created that
way. The `family_eligible_has_code_cohort` check is unchanged: a campaign
Family's row is always `active` (above), so the check still holds.

The same file replaces four functions in place, none of them `SECURITY
DEFINER`, keeping their grants, owners and settings, and its `DO` block
checks each. The campaign's exact source scope
(`stewardship_source_current_window_v1`) names the campaign's
`campaign_families` value when it has one, exactly as `source/windows.py`
writes a refresh request's window, because the request guard requires the
two to be equal; without one its text, and so the legacy campaign's window
digest, is unchanged. The Financial stewardship selection (which pledge
review also reads) and both Additional information selections (the page's,
and the one older export captures use) give a Family
row's `active`, which draws its
[No longer in this campaign](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft)
badge and the Financial Active filter, from the row's `portal_eligible`
when the row was loaded under a rule (it carries `campaign_families`), and
from ParishSoft's `active` otherwise, so the legacy campaign's rows read
exactly as before.

Setup completion's check for a setup that also created its campaign (an
attempt confirmed before
[#142](https://github.com/epiphany40223/parishkit/issues/142)) still
compares each `FamilyCampaign` row's `active` with the snapshot's. Only a
campaign with a rule can differ (an Advanced Family in a chosen "Inactive"
group, above), and such a campaign is only ever created on Create the
campaign, after setup, so the check is unchanged.

It rewrites no rows: no `FamilyCampaign`, code, link token, lookup digest,
schedule occurrence or outbox message changes.

**How refreshes apply it.** The rule travels in the refresh's campaign
window (`source/windows.py`, and SQL's exact scope, above), whose document
names it only when the campaign has one, so a legacy campaign's window
digest is unchanged. A refresh reads the current campaign's rule when
it is requested, as it reads the giving window, and records it in its
snapshot cursor's load evidence, `cursor.load.campaign_families = {rule,
digest, missing_groups}`, beside the Family group lookup it read
(`cursor.load.family_groups`, every `{id, name}`), which the Advanced choice
and the [count preview](../admin-portal/spec.md#families-in-this-campaign)
read. With no current campaign the snapshot uses the legacy rule. The
Families check (`source/families.py`) evaluates the recorded rule against the
row's own facts, as it cross-checks today's flags. The [drop
check](../background-processing/spec.md#full-cycle) compares the
Portal-eligible, email-eligible and active-head counts only with snapshots
recorded under the same rule digest (legacy snapshots record none); the first load after creation, whose rule the
Administrator approved with its count, starts their trend again (the other
counts keep theirs).

**Families whose data changes mid-campaign.** A Family that stops matching
the rule (it leaves the "Active" group, its last Active Member becomes
Inactive, it registers elsewhere) leaves the campaign at the next promotion
and one that starts matching joins it, exactly as [refresh
reconciliation](#parishsoft-refresh-reconciliation) describes: access is
revoked without deleting history, the existing code and link are restored if
it matches again, its unsent follow-ups are cancelled as `family_ineligible`,
a returning responder gets no new invitation, and a joining Family gets its
code and link and is planned by the Family schedule sweep.

#### The existing campaign's rule

The Production campaign was created before campaigns had a rule, and its
Families were emailed codes and links that must never be invalidated
(Administrator's hard rule). It keeps exactly the Families it has. Its
configuration has no `campaign_families` value, which means the legacy rule:
today's code path, evaluated by today's functions, so every refresh selects
the same Families it would have selected before this change, and emails
them through exactly the heads today's email test accepts, and the
migration's guard keeps it that way for the rest of the campaign (no
configuration version may add a rule to it). Campaign settings shows the
rule as "Chosen before this choice existed: Families registered to this
parish, not in the Inactive Family group, with at least one Member who is not
Inactive or Deceased." The new framing applies to its wording too: its pages
say "campaign Families", not "active parishioners". A later campaign is a
fresh installation
([One campaign per installation](../spec.md#one-campaign-per-installation)),
which chooses a preset or Advanced rule at creation.

### Schedule revisions and fulfillment

`ActivationCatchUpDemand` is campaign-owned and unique by its activating
`CampaignTransition`, which the Production confirmation creates only when it
moves the campaign straight to `active`. It records activation/due cutoff, the
applied configuration and pinned source snapshot, linked `activation_catchup`
TaskRun/retry chain, current phase, cursor, counts, completion time, and a coded
failure; its append-only `CatchUpCheckpoint` rows hold the per-group checkpoints
and `CatchUpFailure` rows the failed attempts, each audited as
`catchup_failed`. Completion is independent of the current task's
terminal state. Its existence without completion supplies the durable
scheduled-mail preparation hold; no rows need to be allocated per Family in
the activation transaction. The
[background workflow](../background-processing/spec.md#activation-catch-up)
owns batching, claim/dispatch guards, completion, and recovery semantics.

`ScheduleDefinition` gives each initial, reminder, or report email schedule
(kind `report`; see
[report email definition](../report-emails/spec.md#report-email-definition)) a stable
logical UUID and campaign/type, and points at its current revision or records
its removal time; exactly one revision is current unless the definition was
removed. Each applied configuration version materializes immutable
`ScheduleRevision` rows holding the schedule's values (local date/time and
template references) and, for Family mail, the resolved due instant. An
immutable
`ScheduleSelection` row records each replacement or removal: the
configuration version, the previous and newly selected revision (none for a
removal), and a per-definition sequence number.

`ScheduleOccurrence` stores campaign, schedule definition/revision, immutable
mode/routing class, semantic target and slot, resolved UTC due instant,
occurrence key, outcome, attempts/lease/heartbeat, TaskRun and OutboxMessage
references, structured terminal reason, pause-hold reference/version, and any
selected replacement occurrence. Outcome is `pending`, `running`,
`delivery_unknown`, `succeeded`, `skipped`, `coalesced`, or `failed`, with the
terminal and reconciliation meanings defined by
[background processing](../background-processing/spec.md#durable-scheduling-and-task-execution).
The occurrence key is unique. That database constraint, rather than scheduler
timing alone, makes insertion/recovery idempotent and prevents two revisions or
workers from creating the same revision-specific work.

Production occurrence identity also includes a campaign execution cycle. A
successful pre-start withdrawal advances that cycle atomically; reactivation
can allocate fresh work even if the schedule revision is unchanged. Retired
occurrences and delivery history remain immutable and cannot be retried into
the new cycle. Testing uses cycle zero. This execution identity is separate
from deliverability-recovery generations and from semantic fulfillment below:
withdrawal never makes an already covered semantic slot deliverable again.

`FamilySendStop` records that an Administrator stopped one Family send
([#531](https://github.com/epiphany40223/parishkit/issues/531); see
[Stopping a Family send](../background-processing/spec.md#stopping-a-family-send)).
It is immutable and unique by schedule definition, revision, mode,
Production cycle (0 in Testing) and `rehearsal_epoch`: in Testing the
campaign's rehearsal it was made in, in Production always null. A Testing
stop is in force only during its rehearsal. It holds the campaign, the actor and the
live session and sign-in instant the stop was made from, the preview's time
and expiry, the runtime version the preview read, and `impact`: the counts
the stop applied (emails cancelled and occurrences skipped now, and those
left in flight to their owners) and the Families planning had not reached.
A stopped send's skipped occurrences carry the reason `send_stopped`, and its
cancelled emails the same reason. A stop covers no semantic slot: it writes
no `ScheduleFulfillment`, so a later revision of the schedule is owed to the
Families it skipped: the one
[Send to the rest](../background-processing/spec.md#sending-a-stopped-send-to-the-rest)
makes, or that of any other change that moves the stopped schedule (see
[Stopping a Family send](../background-processing/spec.md#stopping-a-family-send)).

A change that gives a stopped revision's schedule a new revision differing
only in its email carries the stop to it
([#2553](https://github.com/epiphany40223/parishkit/issues/2553); see
[Keeping a stop across an email change](../background-processing/spec.md#keeping-a-stop-across-an-email-change)).
The carried stop is a `FamilySendStop` row of the new revision. It copies the
stop it carries: actor, creation time, mode, Production cycle, rehearsal,
session, sign-in instant, preview times and runtime version. Its correlation is
the change's activation's, which names the change that carried it. Its
`impact` holds the counts its effect applied (all zero), an unknown `unreached`
count (null), `carried_from` (the stop it was copied from) and
`stopped_revision` (the revision first stopped, the one that sent).

`ScheduleFulfillment` records that a semantic slot is covered independently of
revision. Its disposition is `delivered`, `coalesced`, or `empty`. An `empty`
report email row requires an audited successful occurrence whose entire
original recipient cohort was safely cancelled after failing its recheck, or
that sent nothing because the report had nothing to report
([sending only when there is content](../report-emails/spec.md#sending-only-when-there-is-content));
it does not represent provider acceptance. Its unique key combines
schedule UUID, mode, semantic recipient or audience, and occurrence slot (for
example Family DUID for a one-time Family mail or a campaign-local date, its
[slot key](../report-emails/spec.md#slot-keys), for a report email). A delivered row references the successful occurrence; a
coalesced row references the selected replacement occurrence that covers it
without masquerading as provider success. Thus changing a time or template
never makes a recipient whose slot is already covered in that mode eligible for
the same logical schedule again. Schedule replacement and removal follow the
atomic cancellation policy in the
[background-processing specification](../background-processing/spec.md#schedule-replacement-and-removal).

For activation preparation interrupted by a schedule revision, an append-only
`ScheduleRecoveryReplacement` links a safely cancelled selection to its current
replacement occurrence under the same demand. It is coverage lineage, not a
new delivery identity or a success record. Each predecessor has at most one
successor; links must move to the current revision and cannot cycle. Original
occurrences and fulfillment rows remain unchanged. After activation preparation
has completed, an ordinary report email preparation may own these same forward
edges under its exact task claim instead of reopening the completed demand.
Each edge has exactly one preparation owner; Testing edges are removed only by
the journaled Testing cleanup with their occurrence inventory.
Family preparation must also
forward coalesced reminder coverage when a replacement initial invitation is
selected. Removing all Family schedules preserves history without reviving mail;
configuration continues to forbid reminders without an initial invitation.
Report email generation and post-close obligation resolution must follow this lineage
to include every original covered date, including dates covered before the
configuration edit. Removal without a replacement preserves unresolved history
for the ordinary explicit post-close resolution workflow; it does not claim
delivery.

`PostCloseMailResolution` stores Campaign, immutable mode, semantic obligation
key (receipt submission identity or report email schedule UUID/slot), exact
covered submission versions or report-day range, resolving Admin, UTC time,
required reason, and linked skipped occurrence/cancelled work. Its unique key
combines campaign, mode, obligation key, and coverage digest, making repeated
confirmation idempotent without covering later inputs. It is a durable explicit
skip, separate from delivered/coalesced/empty `ScheduleFulfillment`; it survives
schedule revision for the campaign's life. See
[post-close reporting obligations](../background-processing/spec.md#post-close-reporting-obligations)
for transactional application and admission checks.

`RestoreDeliveryHold` records restore identifier, campaign/schedule semantic
key, target/slot, backup-snapshot and release-window instants, discovery source,
state, resolution actor/time, evidence note, and linked recovery occurrence.
State is `unreviewed`, `assumed_delivered`, `resend_authorized`, or
`not_applicable`. A unique semantic key makes inventory recomputation
idempotent. Unreviewed and assumed-delivered rows suppress only their referenced
occurrence; they are not `ScheduleFulfillment` and never count as provider
success. Resolution transitions and resend creation follow the
[restore workflow](../operations/spec.md#restore).

A **remembered reminder series**
([#469](https://github.com/epiphany40223/parishkit/issues/469), migration 0075)
records the repeat rule that some of a campaign's reminders came from. It
lives in the configuration's optional `schedule_series` section, under the
document schema `campaign-series-v11`: every rule of `users-v10` plus that
section. A users-form configuration that has the section uses this schema,
even when the section is empty, so the schema never flips back. Each record is
`{id, values: {campaign_id, rule, schedules}}`. `rule` is the repeat rule in
its canonical form (`campaigns/recurrence.py`). `schedules` lists the sorted,
distinct IDs of one or more reminders of that campaign, each dated on a day
the rule gives. A reminder belongs to at most one series, and a series never
moves to another campaign. Each member keeps its own send time and email. A
series is an authoring record only: each member stays an ordinary reminder
with its own definition and revisions, and nothing that plans, coalesces or
sends mail reads it. Because the rule is kept outside the reminders' values,
editing a series never replaces an unchanged reminder's revision or prepared
work. The section has no SQL projection. SQL admits the schema name and treats
it as the users form: the projection and completeness checks handle it as
they handle `users-v10`. A configuration with series follows only a users-form
configuration and never returns to sign-in rules or to `users-v10`: SQL's
users-form activation guard holds the schema as sticky as its selection is.
A configuration that holds a [report email](../report-emails/spec.md#report-send-records)
uses `campaign-series-v12` instead: every rule of `campaign-series-v11`, with
the series section still optional, and no daily or weekly digest schedule.
The users request formats
([operations](../operations/spec.md#users-upgrade-from-sign-in-rules)) build
its candidates. An ordinary schedule edit keeps each series valid in the same
signed intent (`series_schema.upkeep`):

- a deleted reminder leaves its series;
- a reminder moved to a date its rule does not give leaves its series;
- a series left with no reminder is removed; and
- a changed time or email keeps the reminder in its series.

A series is created when a schedule change adds a repeat and asks to
remember it: the same signed intent adds the series record, holding exactly
the reminders that repeat adds (`schedule_changes.build_preview`'s
`series`). A schedule change's `series` entries edit a series "this and following" or
as a whole, or delete it, in one signed intent that adds and removes
ordinary reminders and updates, adds or removes series records
(`accounts.series_edits.plan`); a reminder that has sent is never changed.

### Source snapshot

`SourceSnapshot` records form an ordered history. Each stores type (`full` or
`delta`), state (`staging`, `ready`, `rejected`, `promoted` or `unchanged`),
the refresh task and source fence that wrote it, the snapshot it was based
on, start/completion/promotion times, the source generation it received when
promoted, ParishSoft organization ID, collection counts, validation result,
source watermark/change cursor, and a content digest. These lightweight
manifests remain indefinitely and record
whether their complete corpus is still reconstructable or has been compacted.
A snapshot's cursor may also carry display-only comparisons with its base: the
changed-record counts and the Ministry catalog differences described in
[ParishSoft Ministry catalog changes](../admin-portal/spec.md#parishsoft-ministry-catalog-changes).

Normalized versioned tables store canonical Family, Member, contact, address,
Ministry, roster, fund, pledge, and contribution payloads, and the
[giving attached to no current Family](#giving-attached-to-no-current-family),
by content digest. Content-addressed
deduplication is mandatory: a snapshot-to-version membership map reuses the
same immutable version whenever identity and canonical payload are unchanged.
No refresh may duplicate unchanged entity payload rows. The `delta` type
and the `unchanged` state remain for historic rows: quick updates (delta
refreshes) were removed in
[#1147](https://github.com/epiphany40223/parishkit/issues/1147) (see
[quick updates removed](../background-processing/spec.md#quick-updates-removed)),
and no new snapshot is a delta or ends `unchanged`.
Querying an uncompacted snapshot must reproduce one coherent corpus. Short-
lived HTTP cache files are operational artifacts, not durable snapshots, and
may be expired normally.

Exactly one promoted snapshot is current. Promotion changes that pointer and
all derived current indexes in one database transaction. A failed or rejected
load never exposes a partial corpus.

The database recomputes a snapshot's evidence when it becomes `ready` or
`unchanged`, and refuses it unless every relationship and contact or address
owner resolves inside that snapshot. That check reads only the snapshot's own
rows, so its cost follows the size of one corpus, not how many snapshots are
retained, and a collection with no rows has nothing to check
([#629](https://github.com/epiphany40223/parishkit/issues/629)).

Until #1147, a quick update whose corpus equalled the current snapshot's was
not staged or promoted
([#630](https://github.com/epiphany40223/parishkit/issues/630)); the rest of
this section records how those historic `unchanged` rows were made and are
read. Promoting it would add no ParishSoft data, yet it would write a full copy
of
the membership rows, rewrite every Family row with a new generation, and leave
the old copy for compaction. Instead its snapshot ends in the terminal state
`unchanged`. It has no membership rows, carries the current snapshot's counts
and content digest, and its cursor counts no change. It never becomes
current. This applies only when promotion would also change nothing outside
the corpus:

- every Family row already holds the current generation and exactly the
  status that today's mail suppressions give it, so a new bounce still
  promotes;
- no eligible Family lacks its code or, under an active link generation,
  its link, and the Family population evidence is clean;
- reconciling open proposals and Ministry requests against the current
  corpus would change none of them, with the same decision promotion makes,
  so a new submission, a staff review edit or a row the last promotion
  itself reconciled does not force another promotion;
- no added Member link (see [Proposed changes](#proposed-changes)) is
  waiting to be recorded;
- an active Family link generation is still current (a stale one fails the
  refresh, as promotion would).

Otherwise, and whenever the corpus differs in any way (compared by canonical
payload digest, including a roster's "current" flag on a new day), the quick
update stages and promotes as before.
An `unchanged` snapshot completes its refresh run, counts as a successful
ParishSoft answer for the
[connection line](../operations/spec.md#parishsoft-data-age-and-connection)
and for recovering refresh-failure alarms, and never moves "data as of". The
next quick update read the change list from its watermark, so the window
did not grow while nothing changed. Its manifest is kept like every other;
with no membership rows, there is nothing for compaction to remove.

Source compaction uses UTC cutoff instants and never compacts the current
snapshot, a snapshot still named by live campaign, credential, activation,
recipient, fact-demand or setup state, or a snapshot protected by a submission baseline/effective version,
pinned report or digest, unexpired Family form baseline, reconciliation/publication record, audit reference,
campaign boundary anchor, restore/delivery hold, or explicit operator hold.
Those snapshots and their membership/payload rows remain fully reconstructable
for the lifetime of the protecting record. Among otherwise unprotected
promoted snapshots, the system retains:

- every reconstructable snapshot for six hours after promotion, except one
  whose content is identical to the current snapshot's, which the current
  snapshot already reproduces and which may be compacted at once;
- after six hours through one year, the content the latest promoted snapshot
  in each UTC calendar day ended in; and
- after one year, the content the latest promoted snapshot in each UTC
  calendar month ended in, indefinitely.

These day and month anchors are chosen over every promoted snapshot. When an
anchor was itself compacted because its content repeated, the latest
uncompacted snapshot with the same content digest is kept in its place. That
is at worst the last snapshot of the unchanged run, so a day or weekend that
ends in content which then stays unchanged still keeps that final content.

Compaction keeps every manifest, including its immutable source generation and
promotion UTC instant used as a historical fact cutoff watermark, but may remove
membership rows for redundant unprotected snapshots and mark those manifests
compacted. Historical cohort reconstruction uses durable first-eligibility
provenance rather than those removed membership rows, so UTC day/month anchor
selection cannot change campaign-local denominators. Compaction removes a
payload version only when no retained reconstructable snapshot or other
protected record references it. Anchor selection is deterministic, and a late
protection reference wins over cleanup under row locks. Cleanup is idempotent,
bounded, audited by counts/cutoffs rather than values, and cannot run while a
source promotion owns the mutation lease.

**Email fields.** A ParishSoft email field may hold several addresses separated by `;`, with any spacing. A load splits it with ParishKit's shared `split_email_addresses` parser (the one the ParishSoft tools also use), so each address becomes its own lowercased contact fragment, with blanks and repeats dropped, and each fragment carries its own validity flag. Only valid fragments are recipients or count toward email eligibility; an invalid one is kept only so it can be shown for correction ([#2260](https://github.com/epiphany40223/parishkit/issues/2260)). A comma never separates addresses: a value containing one (`john,doe@example.org`, or two addresses joined by a comma) stays one fragment, is flagged invalid and is never sent to; the fix is in ParishSoft. The census email baseline is the sorted fragments joined by `", "`, the same form the Family form saves, so an untouched field is never a change.

#### ParishSoft organization scope

A deployment loads exactly one ParishSoft organization, the configured
organization ID, and never stores another organization's data
([#1554](https://github.com/epiphany40223/parishkit/issues/1554); the
Administrator decided on 2026-10-23 that a key may return data for several
organizations and that ParishKit drops all but the configured one). The rules:

- **The organization check.** Before any other read, an uncached
  `organizations/search` must answer with a bounded list (at most 10,000) of
  well-formed organization records, a positive integer `organizationID`
  each and none repeated, exactly one of which is the configured
  organization. A key that also reaches other organizations is accepted; a
  key that does not reach the configured one is the permanent tenant
  mismatch. A configured expected organization name is compared with the
  configured organization's record only.
- **Requests stay scoped.** Every request that takes an organization still
  carries only the configured one, and a caller cannot replace or add to it.
- **Records are filtered by their own organization field**, but only when
  the key reaches more than one organization. A key that reaches only the
  configured organization is answered for that organization alone, so its
  collections are read exactly as before, with no new requirement on their
  fields. With a key that reaches several, each record of these collections
  is kept only when its field names the configured organization; the others
  are dropped and counted per collection, and a record whose field is
  missing, null or not a positive integer fails the load as incomplete
  data, since it cannot be shown to belong to the parish:

  | Collection | Field |
  | --- | --- |
  | Members (`members/search`) | `organizationID` |
  | Ministry types (`ministry/type/list`) | `organizationId` |
  | Member WorkGroups (`members/workgroup/lookup/list`) | `ownerOrganizationId` |
  | Family WorkGroups (`families/workgroup/list`) | `ownerOrganizationID` |
  | Pledges (`offering/pledge/list`) | `organizationID` |
  | Contributions (`offering/contributiondetail/list`) | `organizationId` |

  The contribution summary's rows (`offering/{id}/contribution/summary/list`,
  read only for the Registration date) are kept on `organizationID` too, but
  are not counted, and one without the field is only dropped: that read is
  [optional](../background-processing/spec.md#parishsoft-refresh).

  Members are kept on `organizationID`, never `ownerOrganizationID` or
  `registeredOrganizationID`: on a real key `organizationID` matched the
  requested organization on every Member, while the other two name other
  parishes for some of the parish's own Members (the issue's real-key probe).
  That `organizationID` names the organization a Member was returned for under
  a key that reaches several organizations is an assumption a
  single-organization key cannot confirm; a human-run check with such a key
  should confirm it if one ever becomes available. A Family WorkGroup is kept
  only when its owner is the configured organization, so a shared diocesan
  WorkGroup another organization owns is not read.
- **Member contact rows** are not filtered on their own owner field. They
  are kept only for the Members the search kept, so with such a key Members
  must be read first, and a load that reads contact rows before them fails.
  A kept contact row must name the configured organization as
  `ownerOrganizationID`, else the load fails.
- **No other organization's record is cached.** The shared tools' response
  cache is written after the filter, never before it.
- **Collections with no organization field rely on the request scope**, with
  cross-checks that fail the load on a dangling reference: Families
  (`families/search`; their `registeredOrganizationID` is where a Family is
  registered, not whose record it is, and must not be used to filter), Family
  groups (used only through IDs loaded Families reference), Ministry rosters
  (read only for kept Ministry types; every roster Member must be loaded),
  WorkGroup memberships (read only for kept WorkGroups; with a key that
  reaches several organizations every No-reminders WorkGroup Family must be
  in the full load's Families), and giving (with such a key every giving
  Family and Member must be loaded, as before; with a key that reaches one
  organization see
  [Giving that names an unlisted Family](#giving-that-names-an-unlisted-family)).
  Every kept Member's Family must be loaded. A loaded
  Family whose Members were all another organization's is kept, as the
  request returned it, and only counted in the log.
- **People in more than one parish** appear only through the configured
  organization's own records; another organization's copy is never merged
  or looked up. Family and Member identities do not depend on the
  organization, so nothing already loaded, and no emailed Family code or
  link, changes.
- **Evidence and logs, counts only.** A load with such a key records, in its
  snapshot's load evidence under `other_organizations`, how many
  organizations the key reaches, the records dropped per collection and the
  number of Families left without Members, and logs exactly that, once, with
  its task, after its last read (a refresh's WorkGroup list included), so the
  log and the snapshot agree. No other organization's ID or name, and no
  parish data, is logged or stored. A key that reaches one organization
  records nothing new. No schema change: the evidence is part of the
  existing cursor. The one exception is the setup wizard's
  [organization choice](../admin-portal/spec.md#parishsoft-organization-choice),
  which shows the setup Administrator every organization the key reaches,
  by name and ID, and scrubs that list as soon as one is chosen.

#### ParishSoft organization name

The configured organization's name is shown wherever the portal names the
organization, as "Name (ID)"
([ParishSoft organization names](../ui-conventions/spec.md#parishsoft-organization-names),
[#1554](https://github.com/epiphany40223/parishkit/issues/1554)). The ID
stays the identity: every request, check, snapshot and versioned record keys
on the integer organization ID, and the name is display text only, never
compared, matched or used to choose an organization.

- **Source.** The name is the `organizationReportName` of the configured
  organization's record in the uncached `organizations/search` answer that
  the [organization check](#parishsoft-organization-scope) already reads, so
  it costs no extra request.
- **Cleaning.** The name is trimmed, runs of white space become one space,
  control characters are removed, and it is cut to at most 200 characters.
  A name that is missing, not text or empty after cleaning is no name: it
  does not fail the load (only a configured expected organization name,
  when one is set, is compared, as before), and the portal then names the
  organization by its ID alone.
- **Stored with each full load.** A full load records the cleaned name in
  its snapshot's load evidence as `organization` (`{"name": "…"}`, or
  `{"name": null}` for no name). A snapshot that is not a full load carries
  its base's value forward. Pages read the current snapshot's value, so a
  name changed in ParishSoft shows after the next full load, and nothing
  else stores it. No schema change: the evidence is part of the existing
  cursor.
- **Before the first load.** The setup wizard shows the name its
  [organization lookup](../admin-portal/spec.md#parishsoft-organization-choice)
  read, held with the lookup, until the final load at Finish setup records
  its own.
- **Existing installs.** A snapshot recorded before this change has no
  `organization` value, so the portal names the organization by its ID
  alone until the next full load records the name. Nothing is backfilled
  and no re-setup is asked for.
- **A key that stops reaching the organization** fails the load as the
  tenant mismatch the organization check already reports; the name shown
  stays the last one recorded.

#### Doubled Ministry memberships

A roster row's identity is its Member, Ministry, role (its ID, else its
name), event and start date. ParishSoft can hold one such membership twice,
for example after a bulk correction gave two rows the same start date. Two
rows with one identity are joined into one membership; they never fail the
load ([#4157](https://github.com/epiphany40223/parishkit/issues/4157)).
Before, every refresh failed on them, so no Family's data came in.

- **Which row is kept.** The one that ends last, where no end date is last.
  Rows that end on the same day are compared by their canonical JSON text
  and the greatest is kept, so the result never depends on the order in
  which ParishSoft sends them. The kept row is kept whole: no field is taken
  from another one. Rows without a start date have one exception: a current
  row is kept before one that has no date at all, which counts as not
  current. So a current membership is never lost to one that is not.
- **Counts.** The load's roster count is the number of memberships after
  joining, which is what is stored, what the snapshot's guards count and
  what the [drop check](../background-processing/spec.md#full-cycle)
  compares.
- **Unchanged.** Every other repeated identity (a Family, Member, contact,
  address, Ministry, fund or gift) still fails the load. So does a membership
  repeated on *another page* of a roster, as a
  [shifted scan](../background-processing/spec.md#full-cycle): ParishSoft
  pages by position, so there a repeat can mean that another row was missed.
  A page holds 500 rows, so this concerns only a roster longer than that.

**Evidence.** The load's evidence records them under `doubled_memberships`,
only when there is at least one (a load with none records nothing new):
`count`, how many Members and Ministries, each pair counted once, and
`records`, the first 20 by Ministry ID and Member DUID, each with the
Member's DUID and the Ministry's ID and name. No schema change: the evidence
is part of the existing cursor.

**Log.** The worker logs one WARNING `task_started` line per load carrying
`source_doubled_memberships`: the count and, for each described record, the
Member's DUID and the Ministry's ID. Numbers only, never a name. No System
log entry is written.

**Page.** System health's
[ParishSoft refresh panel](../admin-portal/spec.md#parishsoft-refresh-panel)
says how many and lists the described ones, read from the current snapshot's
evidence, so that staff can delete the extra rows.

#### Giving that names an unlisted Family

A full load reads the campaign's in-period pledges and contributions after
its Families and Members. A pledge or contribution that names a Family or
Member the load does not hold is handled by how many organizations the
ParishSoft key reaches
([#2921](https://github.com/epiphany40223/parishkit/issues/2921)):

- **A key that reaches one organization.** The record is most likely a gift
  from a Family that has left the parish and was removed from ParishSoft's
  Family list (or a Family merged into another). It is still parish income,
  but it is attached to no Family: like an anonymous gift (one that names
  no Family or Member), it is not stored as any Family's giving, and the
  load goes on. Before #2921 such a record failed every refresh as a
  dangling reference (a `shifted_scan`, retried until the retries ran out),
  so one long-standing gift blocked all ParishSoft data, the setup wizard's
  load included. A Family created between the Family read and the giving
  read is handled the same way for one refresh, and its gift is attached on
  the next. Parish-wide totals count it as
  [giving attached to no current Family](#giving-attached-to-no-current-family)
  ([#2922](https://github.com/epiphany40223/parishkit/issues/2922)).
  A record that names a listed Family and a Member ParishSoft no longer
  lists stays that Family's: the record's own Family DUID is the household,
  so a removed Member does not take the Family's gift out of its totals.
- **A key that reaches several organizations.** The record fails the load
  as a dangling reference, as before: it could be another parish's
  ([ParishSoft organization scope](#parishsoft-organization-scope)).
- **Either way.** A record whose Family and Member are both loaded, but the
  Member in another Family, is the named Family's
  ([Odd gifts and pledges](#odd-gifts-and-pledges)). Malformed references
  still fail the load as invalid data.

**Evidence.** The load's evidence records these records under
`unlisted_giving`, only when there is at least one (a load with none
records nothing new): per kind (`pledge`, `contribution`) how many, and the
first 20 described, each by its ParishSoft record id, its date (a pledge's
start date), its fund ID and name, the Family and Member DUIDs it names
(either may be absent) and, for a contribution, its amount. No schema
change: the evidence is part of the existing cursor. The evidence only
describes; every such record, not just the first 20, is also stored with the
snapshot as
[giving attached to no current Family](#giving-attached-to-no-current-family).

**Log.** The worker logs one WARNING `task_started` line per load carrying
`source_unlisted_giving`: the counts and, for each described record, its
record id, date, fund ID and DUIDs. Numbers and dates only: never a fund
name or an amount. No System log entry is written.

**Page.** Staff cannot see ParishSoft's record ids, so System health's
[ParishSoft refresh panel](../admin-portal/spec.md#parishsoft-refresh-panel)
names each described record in staff terms (a gift's amount, fund and
date, a pledge's fund and start date, and the Family or Member DUID it
names), read from the current snapshot's evidence.

#### Odd gifts and pledges

One in-period gift or pledge that ParishSoft holds in an odd form must not
stop every refresh
([#4166](https://github.com/epiphany40223/parishkit/issues/4166)). Two forms
are kept:

- **The Member is in another Family now.** A record that names a loaded
  Family and a loaded Member of another Family belongs to the Family it
  names. The Member may have moved since, for example to a record of their
  own. Giving the record to the Member's present Family would move money
  between households in a past year, and leaving it out would lose income
  with a known Family. This holds for a key that reaches several
  organizations too: each gift and pledge carries its own organization, and
  one of any other than the configured organization fails the load.
- **A pledge with fractions of a cent.** A pledge's amount is rounded to the
  cent, half up: an annual amount can be an installment times a number
  (12 × 83.333 = 999.996, stored as 1000.00). Every later comparison, such as
  the confirmation of an entered pledge, reads the stored amount. A Family's
  total adds the rounded pledges. A contribution's amount is money received:
  it stays exact, and one with fractions of a cent is refused. The checks of
  an amount's type and range are the same for both.

**Evidence and log.** The load's evidence records them under
`adjusted_giving`, only when there is at least one: per form
(`member_elsewhere_pledge`, `member_elsewhere_contribution`,
`rounded_pledge`) how many, and the first 20 ParishSoft record ids. The
worker logs the same on one WARNING `task_started` line per load carrying
`source_adjusted_giving`: numbers only, never a name or an amount. No System
log entry is written and no page shows them, since they normally need no
correction. No schema change: the evidence is part of the existing cursor.

**Too many Members in another Family.** A moved Member is an exception. If
many records disagree, ParishSoft has most likely filled their Family field
with the parish-local Family number, which can equal another Family's DUID,
and money would go to the wrong Families. So the load fails as invalid data
when more than 20 in-period records, and more than a quarter of those that
name both a loaded Family and a loaded Member, name a Member of another
Family. This is decided at the end of the load, over all funds and over gifts
and pledges together. The
worker's CRITICAL `source_refresh_invalid` line then carries
`source_giving_disagreement`: `records`, how many disagree, and `of`, how many
name both.

**Still refused.** Any other malformed in-scope record (a wrong type, an
amount out of range, a contribution with fractions of a cent, a date that
can't be read) fails the load as invalid data. The worker's log then names it
on a CRITICAL `source_refresh_invalid` line carrying `source_refused_record`:
`record_kind` (`pledge` or `contribution`), `record` (its ParishSoft record
id), `fund` (the fund's ParishSoft ID) and `date` (a pledge's start date, a
contribution's date; null if it can't be read). Staff can't see record ids in
ParishSoft, so they find the record by fund and date. A record without a
usable id isn't named. Neither is one that shows that ParishSoft's answer
doesn't fit the query (another organization or fund, or a contribution outside
the dates asked for): correcting that record would not help. The System log
entry doesn't name the record: its stored form admits one only for a dangling
reference.

#### Giving attached to no current Family

Some in-period giving is parish income that no current Family holds
([#2922](https://github.com/epiphany40223/parishkit/issues/2922)): an
anonymous pledge or contribution (one that names no Family and no Member)
and, with a key that reaches one organization, one that names a Family or
Member ParishSoft no longer lists
([Giving that names an unlisted Family](#giving-that-names-an-unlisted-family)).
No Family's figures can include it, so each parish-wide figure shows it on
a line of its own (Administrator, 2026-12-09).

**Storage.** Every full load stores each such record, all of them, in the
snapshot's `unattributed` collection beside the Family pledges and
contributions: staged, checked, promoted, compacted and discarded with the
snapshot as they are (forward migration 0223). It is read in the same scope
as Family giving: a pledge by its start date in the commitment or the
comparison period and its funds, a contribution in the comparison period
alone ([Commitment period](#commitment-period)) and its funds, through the
load's giving date. A record's identity is its kind and ParishSoft record id
(`pledge:<id>` or `contribution:<id>`). Its payload names no Family and no
Family or Member DUID; it holds:

- `kind`: `pledge` or `contribution`;
- `fund_key`: its fund, which must be one of the snapshot's funds (the
  snapshot's relationship check refuses it otherwise);
- `amount`: a pledge's current pledge amount
  ([rounded to the cent](#odd-gifts-and-pledges)) or a contribution's exact
  amount, possibly negative, as for Family giving;
- `effective_date`: a pledge's start date or a contribution's date;
- `reason`: `anonymous` (it names no Family or Member) or `unlisted` (it
  names a Family or Member the load does not hold: one removed from
  ParishSoft, a gift naming only a removed Member, or a Family created
  between the load's Family read and its giving read).

The collection is part of the snapshot's collection counts and content
digest like every other, so two snapshots that differ only in this giving
differ. Like all giving it is not checked for a fall in its count (the
[drop check](../background-processing/spec.md#full-cycle)). A refresh's task
page counts its changes as "gifts or pledges not attached to a current
Family". A snapshot promoted before migration 0223 has no such collection:
its totals are unavailable, never zero. The next full refresh's snapshot
has it, but a report that stays pinned to the older snapshot (an archived
campaign's retained one) stays unavailable for good.

**Totals.** Each parish-wide figure of ParishSoft giving gets one line
beside it, "Not attached to a current Family", totalled over the same funds
and period with the same date rules. The line's detail breaks it down into
anonymous giving and giving naming a Family or Member that ParishSoft's
lists no longer include, which pages and downloads word
[Not in ParishSoft](../ui-conventions/spec.md#members-and-families-no-longer-in-parishsoft).
It is never
added into the figure beside it, and it is unavailable whenever that figure
is. The figures are:

- the Response dashboard's parish totals: beside
  [Last year's pledges (all Families)](../reports/spec.md#campaign-statistics),
  the pledges in the campaign's comparison funds and period that no current
  Family holds;
- the Campaign comparison's fund totals, one line per fund. The page shows
  no ParishSoft giving by fund today (its pledge figures are campaign
  responses and imported archives), so the line comes with the first such
  total;
- the exports: a download that carries one of these figures (today the
  Response dashboard export's Summary) carries its line, with the
  breakdown, as a row of its own.

No Family's own figures change: each Family's giving (Financial
stewardship's rows, the Family form), the participation facts and the
Annual pledges total count only the giving attached to a current Family,
as before.

`reports/unattributed_giving.py` is the read model: for one snapshot and one
window (funds, start and end dates, and the giving date that ends a
contribution period), per kind, the overall and per-fund totals, each with
its anonymous and no-longer-listed amounts and record counts, or
unavailable. The Response dashboard and its export draw the line from the
campaign statistics' one-statement capture, which carries the comparison
pledges' records and the collection's count, totalled by the read model's
`summarize` (see the
[campaign statistics](../reports/spec.md#campaign-statistics)).

### Campaign daily report facts

`CampaignFactRebuildDemand` has a unique `(campaign, population scope)` key and
stores requested source/submission/pledge-review watermarks, pending first/last-event and due
UTC instants, pending revision, and the claimed generation/TaskRun reference.
Event transactions atomically advance this row; claims freeze a coherent input
tuple and consume only the claimed pending revision under its row lock. Events
after a claim create a new pending revision independently of the running one.
Completion/recovery cannot clear that newer revision. The debounce, priority,
and exact-input request behavior is authoritative in
[participation fact materialization](../reports/spec.md#participation-fact-materialization).

`CampaignDailyFactSet` records one immutable, complete graph-calculation
generation for a Campaign, population scope, promoted-source generation cutoff,
submission-version cutoff, pledge-review watermark, campaign-timezone
version, and the last campaign-local date it covers (so midnight calls for a
new generation). It also stores the pledge Edits in force that the database recorded
when it was created
([pledge values in the participation facts](../reports/spec.md#pledge-values-in-the-participation-facts));
a verification request names its generation by id, so it records no
watermark of its own (its `report_fact_verification` task audits the result as
`facts_verified`). A fact set's state is
`building`, `ready`, or `failed`; at most one generation for an exact input key
may become ready. Child `CampaignDailyFact` rows hold one campaign-local date's
first-response count, cumulative response count, cohort denominator, percentage
inputs, effective pledge total/availability, and source-as-of metadata. A fact-
set pointer changes only after all expected dates validate and commit, so
readers never combine generations. For historical scope, the source cutoff
selects durable `FamilyCampaign` first-eligibility provenance rather than
requiring every earlier SourceSnapshot membership set. For current scope, it
selects the exact current population from that promoted snapshot. Facts are
derived, rebuildable data; pinned digests/reports protect the precise ready
generation and any reconstructable source input it uses from compaction until
their parent retention ends.

`SourceMutationLease` is the singleton durable exclusion record defined by
[background processing](../background-processing/spec.md#parishsoft-refresh).
It stores owner TaskRun, monotonically increasing fencing token, phase,
acquired/heartbeat/expiry times, and the external-request deadline used for
safe takeover. Task claims and snapshot promotion record and transactionally
verify the expected fencing token.

If the server's clock is set back, times stored before lie ahead of it until it
has caught up. The site goes on meanwhile
([#4106](https://github.com/epiphany40223/parishkit/issues/4106)). Every rule
below holds only while the clock reads earlier than the stored time:

- An open Family form ends (submitted, replaced or cancelled) at the time it was
  opened.
- A Family's session whose sign-in lies ahead goes on, and its last activity
  stays as stored. Its limits are judged by the clock as it reads, as ever.
- An Admin session whose sign-in lies ahead ends, and the person signs in again.
  Its limits can't be judged, and the guards of privileged actions refuse it.
- A verified Google sign-in replaces a verification dated later. It must be
  stamped in its own transaction, as always.
- A running task renews its lease, and a running ParishSoft refresh finishes: it
  is recorded as completed when it began and promoted when it was completed.
- The times of `SourceMutationLease` move back together by the step, measured
  from its last write. So the next refresh, update of ParishSoft, final setup
  load or setup cleanup waits as long as was left at that write, and never
  overlaps an earlier request.
- Housekeeping leaves a snapshot promoted at a later time until that time.
- A Family's last visit, the change of its eligibility and the report totals'
  pending request keep the later time or date.
- Pause and Resume of campaign mail go on, and each is dated by the clock as it
  reads ([#4453](https://github.com/epiphany40223/parishkit/issues/4453)). In
  Production only the [sender check](../admin-portal/spec.md#live-delivery-pause)
  still goes by the stored time of the pause: a needed one can't pass until the
  clock has caught up, since a test email sent now looks older than the pause.

Work that waits for a stored time still waits until the clock has reached it:
a task queued or put off before the step, a task whose worker was lost, and the
report totals ([#4141](https://github.com/epiphany40223/parishkit/issues/4141)).
The Administrators are
[told of the step](../background-processing/spec.md#the-servers-clock-was-set-back).

#### Derived fact retention

Superseded, unpinned ready fact generations are disposable derived data, not
indefinitely retained campaign answers. There is no separate compaction job:
each ParishSoft refresh first removes their `CampaignDailyFact` rows and
unreferenced `CampaignDailyFactSet` records, then superseded source snapshots,
in bounded, idempotent batches. The order, time limits, restore hold and
failure handling are in
[housekeeping](../operations/spec.md#temporary-retention-and-housekeeping).
The immutable `FactCompactionRecord` and
`SourceCompactionBatch` rows say what was removed, audited as
`facts_compacted` and `source_compacted`. A ready generation becomes eligible when a
newer complete generation replaces it for the same campaign/population scope
and all protections below have ended; no additional age-based retention is
required. Preserve existing task/audit history and its generation-key metadata,
not duplicate calculated daily rows solely for operational history.

Protect the interactive pointer's generation, including a stale generation
displayed while its replacement builds; every generation/input set pinned by
an export that has not ended (one preparing, downloadable, or failed and
still retryable), a digest occurrence, or other retained pinned report;
building or recoverable failed generations and generations needed by
queued/retrying work; and generations actively read, rendered, or verified.
An export's pins are released when it ends, with its saved capture (see
[point-in-time exports](../operations/spec.md#point-in-time-exports)).
Compaction never changes parent retention or discards a pin to reclaim space.

Selecting a generation and acquiring its read/use protection must be atomic
with respect to compaction, as must adding a durable pin, publishing a pointer,
or claiming build/recovery work. Hold transient protection through every lazy
query and fact-dependent serialization/rendering operation. The compactor
rechecks all protections under the same generation/reference guards before
deleting; if a reference or reader wins, skip that generation. If deletion
wins, a subsequent selector retries current selection or schedules an exact
rebuild only when its required inputs remain available. It never substitutes
another cutoff for a pinned request or exposes a partial generation. A mere
expired reader heartbeat is not proof that its protection has ended.

Fact compaction obeys campaign restore work gates and deletes no submissions,
source snapshots, provenance, audit records, or protected inputs. Only the
separate source-compaction policy may reclaim source inputs after their final
protection ends. Historical inputs that are no longer protected may cease to
be reconstructable under that existing policy; arbitrary unpinned intermediate
fact generations are not promised permanent replay. Scheduling and operational
monitoring are owned by [housekeeping](../operations/spec.md#temporary-retention-and-housekeeping).

### Family campaign identity

`FamilyCampaign` joins a ParishSoft Family DUID to a Campaign and stores:

- portal eligibility, syntactic email eligibility, current email deliverability
  and its reason, and active status;
- immutable first Portal-eligible UTC timestamp and promoted-source generation,
  plus last eligibility-change timestamp and current status reason;
- encrypted eight-letter display code plus the versioned canonical HMAC lookup
  rows defined by the
  [credential specification](../architecture/spec.md#family-credential-security);
- association with generation-scoped email-link token records containing
  versioned ciphertext, domain-separated SHA-256 lookup digest and
  destruction time;
- first live submission and current effective submission IDs; and
- the instant of the Family's latest session activity (`last_activity_at`).
  The Admin "Families on the form now" indicator reads the Family session
  rows, not this column.

Invitation and reminder state is kept in the schedule occurrences and outbox
messages, not on this row (#472 removed an unused per-Family invitation state
column).

Each campaign also has one credential row (`CampaignCredentialState`). It
holds the current rehearsal pointer, the go-live gate, and the Family
population the codes and links were last built for: its source snapshot and
generation and an eligibility digest and count. Inserting a Family row, or
changing one's Portal eligibility or source generation, marks that population
dirty (a statement trigger) until source reconciliation records the new
population. While the population is dirty, Family sign-in, Family mail and
link preparation are refused; while the go-live gate is held, Family sign-in
and Family mail are.

The first-eligibility timestamp/generation pair is set atomically when source
promotion first makes the Family Portal-eligible in the Campaign and is never
rewritten by later inactivation, reactivation, source compaction, or refresh.
Historical fact reconstruction includes the Family only when this generation
is at or before the fact set's source cutoff and the timestamp is at or before
the resolved campaign-local day boundary. `FamilyCampaign` is retained with its
Campaign for the installation's life, so this cohort provenance does not protect every
intermediate SourceSnapshot from compaction.

Codes are generated for every newly Portal-eligible ([campaign](#campaign-families)) Family during initial
campaign population or snapshot promotion, even if the Family lacks eligible
email. A code is never changed during that campaign. A non-null access-token
lookup digest is unique within its campaign and backed by a database unique
index; close-time destruction sets both token ciphertext and digest null
without weakening retained audit metadata.

`FamilyAccessTokenGeneration` groups a Campaign's Family links, the same ones
in Testing and Production. It stores the Campaign, initiating operation/Admin,
TaskRun, deployment Family-link credential epoch, optional restore-instance
reference, preparation revision, pinned source snapshot and eligibility coverage
digest/count, proposed-end/configuration version, encryption-key ID,
checkpoint/progress, completion time, and state (`building`, `ready`, `active`,
`failed`, `cancelled`, or `superseded`). The Campaign has one nullable active
generation pointer. Every token belongs to one generation and FamilyCampaign;
uniqueness permits at most one token per generation/Family, and non-null token
digests remain unique across the entire Campaign. Initial population also uses
this representation, so authentication has one generation-selection rule.

Every token-generation admission and activation also checks the deployment's
current Family-link credential epoch. A restore keeps the restored epoch,
generations and tokens: it never creates, replaces or cancels a Family code
or link (the Administrator's hard rule; see
[operations](../operations/spec.md#restore)). Population and later
reactivation generate missing tokens only in a current-epoch generation. Confirm
Production likewise requires a current-epoch generation covering every
Portal-eligible Family before going live. All
credential-bearing OutboxMessages capture the generation/epoch used for their
sealed substitutions so dispatch can reject stale material independently of
their delivery state.

Since [#205](../architecture/spec.md#real-credential-lifecycle)'s first
code change, the population owner creates, fills and activates the
campaign's generation in the transaction that records the Testing draft's
current population (in a savepoint, through the `SECURITY DEFINER`
function `stewardship_draft_links_v1`), with no preparation task, and that
same generation stays active through go-live, Stop go-live and Cancel
go-live, until close. Promotion then adds missing tokens to it in Testing
as in Production. Confirm Production requires that active generation to
cover every Portal-eligible Family, instead of a separately prepared one,
so a `ProductionConfirmation` names no preparation (earlier rows keep
theirs) and going live again after Cancel go-live confirms the same
generation. Testing Family mail captures it as Production mail does
([real credentials in Testing](../architecture/spec.md#real-family-credentials-in-testing)).

A prepared generation grants no access until the Campaign points to it and all
ordinary campaign/mode/Family admission checks pass. Lookup and mail dispatch
select only that generation, regardless of whether staged digests are present
in the database. Readiness freezes a complete coverage manifest; final reopen
locks/checks its preparation revision, source/configuration/key versions, and
Campaign state before changing the pointer. Any changed input invalidates
readiness; no per-Family token generation or bulk row rewrite occurs in the
confirmation transaction. Failed or cancelled preparation is never selected;
its ciphertext/digests are scrubbed asynchronously and cannot be resurrected
by a stale task. Retry uses the same preparation revision/checkpoints only
while its pinned inputs remain valid; replacement supersedes the old revision.
Preparation is audited as `family_tokens_preparing`, `family_tokens_ready` and
`family_tokens_cancelled`.

`RehearsalEpoch` stores campaign, random immutable epoch ID, creation/invalidation
times, and state; the Campaign has at most one current rehearsal pointer. It
scopes only Testing data: sessions, submissions, engagement rows, Testing
occurrences, digests and exports. It holds no credential: Testing uses each
Family's real code and link
([real credentials in Testing](../architecture/spec.md#real-family-credentials-in-testing)),
and the former rehearsal credential records are
[retired](../architecture/spec.md#retired-rehearsal-credentials). Testing
mail records its epoch beside the link generation and credential epoch that
Production mail also records.

Testing Family sessions store their epoch and mode. Gate acquisition clears
the current pointer and invalidates the epoch transactionally (audited as
`rehearsal_invalidated`); cleanup deletes
its sessions in bounded batches while retaining only non-sensitive
invalidation evidence. Cancelling the go-live request releases the gate
(`rehearsal_gate_released`). A fresh epoch never reuses a prior ID.

`FamilyCodeFingerprint` stores FamilyCampaign, campaign, MAC key ID/algorithm,
and the canonical digest. Constraints allow at most one row per Family/key and
one digest per campaign/key. Generation and migration use the cross-key
collision protocol defined by the credential specification. Bulk population
uses the surrounding `READ COMMITTED` transaction, campaign generation lock,
set-based collision query, and bounded batch-level retry, so all Family
identities promote atomically without creating one subtransaction per Family.
No view performs decryption scans.

### Family engagement

`FamilyEngagement` keeps, per FamilyCampaign and mode (`live` or `test`, as a
[Submission](#submission) spells it), the response-funnel instants that no
retained record otherwise preserves. A Family session ends 60 minutes after
its last activity, four hours after sign-in or at sign-out, under the
[session policy](../architecture/spec.md#identity-and-session-security), and
its row is deleted within about an hour after it ends, by the hourly
[maintenance task](../admin-automation/spec.md#maintenance-task)
([#2362](https://github.com/epiphany40223/parishkit/issues/2362)). Its
presence column is the current form step, not the furthest one reached.
The row stores:

- the first sign-in instant (`first_link_at`, "link followed"; this includes a
  sign-in by typing the Family code and a mail scanner following a personal
  link, but not a Staff sign-in for the
  Family through [Open form](../reports/spec.md#open-form), which is
  not the Family following its link);
- the first form issuance instant (`first_form_at`, "form opened");
- the first instant a form step past the first one was reported
  (`first_progress_at`);
- the furthest form step reached and when it was first reached
  (`furthest_section`, `furthest_at`), ranked by the presence section order of
  the [parishioner portal](../parishioner-portal/spec.md#form-state-and-navigation),
  with a parish's [own pages](../family-page-designer/spec.md#own-pages) as one step
  after Welcome;
- the latest instant any of these paths saw the Family (`last_seen_at`); and
- for a `test` row, the rehearsal epoch it belongs to; a `live` row has none.
  One row exists per Family, mode and epoch.

Three existing paths maintain it inside their own transaction with one
monotonic upsert: Family sign-in (every one except an Open form sign-in by
Staff), form issuance, and the presence heartbeat,
which is already bounded to one per 30 seconds per session. A write may move a
`first_*` instant only earlier (never later and never back to unknown), the
furthest step only forward, and `last_seen_at` only later; every `first_*`
instant and `furthest_at` is at or before `last_seen_at`; an update that would
change nothing is skipped. SQL guards refuse anything else, refuse an instant
in the future, and admit writes only from the Family web login (the schema
owner, which migrations and the disposable test schema use, is exempt, as it
is for the cleanup command guard). Reporting data never costs a Family its
access: sign-in and form issuance write the record in a savepoint with its
foreign key checked immediately, so a refusal is rolled back alone, kept as a
durable `family_engagement_failed` operational event, and the request goes
ahead. The heartbeat, which carries nothing but presence, writes directly and
a refusal is its ordinary temporary denial. Rows hold no answers, names or
credentials; they are behavioural evidence about a Family, read only by the
Admin and Staff [response funnel](../reports/spec.md#response-funnel), the
Administrator's [Timeline](../reports/spec.md#timeline) and
the background worker that compiles a Production report email's funnel (its
first instants only).

Retention follows the mode. `test` rows are Testing detail: the
Production-transition cleanup inventories and deletes them with the other
[Testing records](#retention-and-deletion), and invalidated-epoch response
cleanup deletes the rest of a rehearsal's rows. `live` rows are retained with
their campaign; no path deletes a row, and there is no campaign purge
([One campaign per installation](../spec.md#one-campaign-per-installation)).
A one-time backfill, `pk-stewardship engagement-backfill`, fills
`first_link_at` from the retained `family_login` audit events since Production
activation (skipping Open form sign-ins, whose session is also the subject of
a `family_assisted_login` event) and `first_form_at` from live form baselines through the same
upsert, in bounded batches, writing one audit event
(`family_engagement_backfilled`) with its counts; repeating
it writes nothing but that event. Progress before the record existed is not
recoverable and is not invented.

### Administration user and policy

`PortalUser` links a Google `sub` and current normalized verified email to the
login/audit history, including the validated Google hosted-domain claim when
present, which is recorded evidence only: authorization never reads it. It is
runtime identity state. A SQL guard (#389) admits an insert
only from the web login, with `verified_at` inside the inserting transaction
(as the sign-in stamps it), and only for an enabled, unattributed, version-1
row with a non-empty subject and email. SQL cannot see the Google sign-in
itself, and it does not check email or hosted-domain normalization.
Every Google-verified Admin sign-in attempt under the current recovery epoch
that passes the per-identity rate limit creates or refreshes its `PortalUser`
before policy decides, whether or not policy then admits it, so a named refusal
([sign-in activity](../admin-portal/spec.md#sign-in-activity)) can show the
address.

Authorization policy materialized from the active YAML version is one list of
**users** (Administrator decisions of 2026-10-10,
[#952](https://github.com/epiphany40223/parishkit/issues/952); the
[Users page](../admin-portal/spec.md#portal-user-management) edits it). The
`login_rules` section, under a new configuration schema version
(`users-v10`, which keeps every other rule of the version before it), holds
only entries of the form `{kind: "user", id, email, name, role}`:

- `id`: a stable opaque UUID assigned when the user is created, kept across
  configuration versions and never reused; the Edit page's address uses it;
- `email`: the normalized address (trimmed and lowercased, with no Gmail dot or
  plus folding), a valid address, unique within the configuration;
- `name`: plain text of 1 to 200 characters after trimming, with no control
  characters; it is a label, not a link to a ParishSoft Member; and
- `role`: exactly one of `ministry_leader`, `staff` and `administrator`. There
  is no empty role, no explicit deny, no domain and no grant provenance.
- `pledges`: optional, and only `true` on a `staff` user: the
  [Family pledges designation](../spec.md#family-pledges-designation)
  ([#3018](https://github.com/epiphany40223/parishkit/issues/3018)). A user
  without it has no `pledges` key, so the schema keeps one form per user and
  configurations written before it stay valid under the same `users-v10`
  name. An Administrator holds the designation by role and a Ministry leader
  never does, so the key is refused on either; changing a designated user's
  role away from Staff removes the key in the same change, on the Users page
  as in [offline recovery](../operations/spec.md#offline-admin-access-recovery).

Activation materializes each user as one row of the `AddressRule` projection
(`stewardship_address_rule`), which gains `name` and `role` columns. Its
`roles` jsonb column holds the **cumulative** set, sorted by name:
`administrator` is `["administrator", "ministry_leader", "staff"]`, `staff` is
`["ministry_leader", "staff"]` and `ministry_leader` is
`["ministry_leader"]`. A check constraint ties `roles` to `role`, so the two
never disagree, and every SQL check that tests `roles` with `?` or `?|` keeps
its meaning without restating the ladder. A `pledges` boolean column
(frozen migration 0228, default false) holds the designation; the policy
projection trigger (`stewardship_policy_projection_v1`) requires it to match
the YAML entry's key, and a check constraint (`address_rule_pledges`) allows
it only on a `staff` row. `stewardship_pledges_authorized_v1(user)` answers
whether a current, enabled portal user holds the designation now (an
Administrator, or a designated Staff user) from this projection, and the
SQL rechecks the designation names use it. Python resolves an address to its
one user's role, or to nothing, and treats the roles as levels. The session
admission, Ministry scope, export authorization and policy projection and
completeness functions read only this projection.

Users carry their applied-configuration version and cannot be edited
independently: every change is a `ConfigurationChangeRequest` and takes effect
on activation. Activation refuses a version with no Administrator user (the
last-Administrator guard), and immutable configuration and audit history keep
every earlier version. A Ministry leader's Ministries come only from
ParishSoft roles ([#922](https://github.com/epiphany40223/parishkit/issues/922));
a user of Ministry leader or higher is what lets the person sign in, and Staff
and Administrators see every Ministry.

Retired by the users model, after #922 retired Ministry assignments: the
`DomainRule` (`stewardship_domain_rule`) and `AddressRoleGrant`
(`stewardship_address_grant`) records, rule creation and grant origins
(`manual` and `chair-seed`), empty-role denial rules, the chair-seed
suppression predicate, Chairperson suggestions and their seeded assignments,
and `MinistryAssignment` with its overlay. After the
[users upgrade](../operations/spec.md#users-upgrade-from-sign-in-rules)
nothing writes or reads them; their tables stay, unread, until a later cleanup
migration drops them, and older configuration versions and the audit log keep
their history. Their earlier behavior is in this file's git history from
before #952.

Retired with sign-in through another verified address
([#2343](https://github.com/epiphany40223/parishkit/issues/2343), removed by
[#2387](https://github.com/epiphany40223/parishkit/issues/2387); see the
[rejected note](../admin-portal/spec.md#login-and-denial-behavior)), which
Production never turned on: the verified-address match table
(`stewardship_address_match`, model `AddressMatch`, frozen migration 0200)
and its guards, the security event's `address_matched` kind and match
columns (0200), `PortalUser.sign_in_email` (0200), the `address_check` and
`match_id` audit context keys (0203), and the `stewardship_grant_match_v1`
trigger, which named a grant target's matched account (0204). Frozen
migration 0206 drops all of them: a security event comes from an
activation again, a portal user has one address, `email`, and the portal
user guards and the security alert content are as they were before 0200,
except that the update guard keeps the fixed `search_path` 0200 gave it,
as a deliberate hardening. The migration refuses to run, and drops
nothing, while any match, match column value, account acting as another
address than its sign-in address, or audit context with either key
exists; none can, since no release that wrote them had the setting on in
Production. Their earlier design is in
this file's git history from before #2387.

### Ministry leaders

Signing in to the Admin portal needs a user of Ministry leader, Staff or
Administrator (Administrator decision, 2026-10-10, made with the Portal Users
revamp); a ParishSoft role alone admits no one. ParishSoft decides only which Ministries such a
person leads: a person leads a Ministry for the current campaign when an active
Member of an active Family holds one of the campaign's Ministry leader roles on
that Ministry's current roster in the promoted ParishSoft data, and the person
signs in with a valid email address on that Member's ParishSoft contact record
(#922). A person whose highest role is Ministry leader and who leads no
Ministry can sign in but sees no Ministry. Both flags are the promoted source's
own: a Member is active unless ParishSoft marks them Inactive or Deceased, and
a Family is active unless it is in ParishSoft's "Inactive" Family group or has
no active Member, the same flag the [legacy Families rule](#the-existing-campaigns-rule) uses; a campaign's Families rule does not change it (Administrator decision, 2026-10-15). The Family
need not be registered at the parish: a non-parishioner can lead a Ministry, an
inactive Member cannot (Administrator decision, 2026-10-10). The Ministry must
be catalog-present and selected in the current campaign, which asks about
Ministries; there is no local inactive state
([retired](#retired-ministry-activity)). The current campaign may still be a
draft. Role labels match with each run of whitespace (any Unicode whitespace,
the no-break space included) read as one space, the ends trimmed and ASCII
letters case-insensitive, otherwise exactly
(`stewardship_ministry_leader_role_key_v1`; Python's `leader_role_key` is the
same rule). Addresses match case-insensitively, with no Gmail dot or plus
folding, whatever the contact's publication flag says. An address that several
leader Members list gets the union of their Ministries. No current campaign, or
a campaign without Ministry stewardship, means no Ministry leaders. An
address's one user gives its role ([Portal user
management](../admin-portal/spec.md#portal-user-management)); since the users
swap (#952 slice 4) SQL reads only that user, never a hosted-domain rule.
Ministry assignments grant no Ministry.

The campaign's `ministry_leader_roles` value lists the role names: one to 50
distinct trimmed names, none repeated once compared as above. Campaign
settings offers the current roster's role labels with their whitespace
collapsed, leaving out any label that could not be saved, such as one over
200 characters. A campaign without the
value uses the default, `["Chairperson", "Staff"]`, which only SQL's
`stewardship_ministry_leader_roles_v1` writes down; Python reads it there. The
value stays editable while the campaign is live (the structural lock exempts
it in Python and SQL).

`stewardship_ministry_leaders_v1()` is the one definition of who leads what.
It is a SECURITY DEFINER function no login may execute directly. It runs with
JIT off, as the report functions do (frozen migration 0254,
[#3373](https://github.com/epiphany40223/parishkit/issues/3373)): its query
reads the two single-row tables `stewardship_system_configuration` and
`stewardship_source_current`, and while those have no statistics the planner's
estimate passes the JIT thresholds (inlining and optimization too), so each
call compiled the query, 60 to 70 ms for a read of a few rows, on every Admin
request (through the leader scope below), on a user's Timeline and in every
other caller. A new installation starts that way, and those tables change
rarely, so autovacuum may leave them unanalyzed for a long time.
`stewardship_ministry_leader_scope_v1(user)`, also a definer, returns one
portal user's Ministries, empty unless the user's role is Ministry leader or
higher; database-grants lets the web, worker and download logins
execute it. `stewardship_address_leader_scope_v1(address, actor)` (frozen
migration 0167, [#1925](https://github.com/epiphany40223/parishkit/issues/1925))
returns the same answer for an address, compared in lower case, so a
user's [Timeline](../admin-portal/spec.md#user-timeline) can show the
Ministries of a user who never signed in and so has no portal user row. It
is read-only (STABLE, no audit of its own; the page's view event names the
reader), admits only the web login (or the schema owner) and an actor who is
an enabled Administrator (`stewardship_export_authorized_v1(actor, true)`),
refusing anything else with SQLSTATE 42501 and a malformed address with
22023, and returns only Ministry DUIDs; database-grants lets only the web
login execute it. `stewardship_ministry_scope_v1` and Python's
`current_principal()` read the per-user scope, so Python never restates the
rule and can never grant more than SQL. The Admin session guard (#306) admits by the
user's role alone. Every role comes only from users, never from ParishSoft;
Staff and Administrators see every Ministry. Scope is recomputed on every request,
so a full refresh that removes a role or an address takes effect on the next
request. Nothing is cached
between requests: the web opens a new database connection for each request,
and an Admin page reads the scope at least twice (the principal, and the
menu's follow-up count, which derives the scope in SQL from the actor). The
function therefore reads the current snapshot first and then parses only
that snapshot's roster rows, never the other retained snapshots'. With 3,000
Members, 72 Ministries, 300 leaders and three retained snapshots, the first
read on a fresh connection takes a few tens of milliseconds, and a test
bounds it. The guard of a Ministry decision therefore reads its actor's scope
once for each row it checks, and not at all for Staff and Administrators, whose
role alone decides
([#4243](https://github.com/epiphany40223/parishkit/issues/4243), frozen
migration 0298). It keeps nothing from one row to the next, so a role taken
away between two decisions of one action refuses the second.

`stewardship_ministry_leader_coverage_v1(session, correlation)` (migration
0169, [#1594](https://github.com/epiphany40223/parishkit/issues/1594)) is a
definer the web login may execute that reads this definition for Staff and
Administrators: for each Ministry with a leader, only the number of leader
addresses, how many of them are users and how many of those users have
signed in. It answers only a live Staff or Administrator Admin session and
audits each read; the Ministry requests page's
[Leaders column](../reports/spec.md#ministry-change-summary) shows it.

`stewardship_ministry_leader_list_v1(session, correlation)` (frozen
migration 0207, [#2418](https://github.com/epiphany40223/parishkit/issues/2418))
is a definer the web login may execute that reads this definition whole for
an Administrator: one row per leader address, with the Name and Member DUID
of the leader Member the Name default order puts first and the ascending
DUIDs of the Ministries the address leads, plus one row per leader Member
whose contact record lists no usable address (the leaders
`stewardship_leaders_without_user_v1` counts as unreachable), with that
Member's Name, Member DUID and the ascending DUIDs of the Ministries they
lead. It answers only a live Administrator Admin session, takes no
address and audits each read (`ministry_leaders_listed`, a count only).
The Ministries page's [Leaders tabs](../admin-portal/spec.md#ministry-leaders-tabs) show it, their
downloads read through it, and New user's confirmation asks it whether a new
Ministry leader's address [leads anything](../admin-portal/spec.md#new-and-edit-user).

[Home's](../admin-portal/spec.md#home-page) count of the campaign's
Ministries with no leader and the review of changed
[Ministry leader roles](../admin-portal/spec.md#ministry-leader-roles)
([#3801](https://github.com/epiphany40223/parishkit/issues/3801)) share one
query, the one place the web application repeats this definition's conditions,
without the email address. Home's count of new leaders without a user
([#4064](https://github.com/epiphany40223/parishkit/issues/4064)) adds the
address to it, as `stewardship_leaders_without_user_v1` reads it. A change to
who leads a Ministry changes `accounts/ministries_without_leader.py` too. The
review can't call the definition, which reads a stored configuration, since
the roles under review are not stored. The query returns only numbers, and
tests hold it to the definition.

#### Ministry leader changes

Because Ministry scope is derived on every request, a full refresh or a
settings change can widen or narrow what a signed-in Ministry leader sees with
no other record. Each change that can move it records a count-only audit event
instead (#1034). A source promotion, and a configuration activation (a change
to the campaign's leader roles or its Ministries),
reads the current source snapshot, configuration and campaign just before its
change and, just after it in the same transaction, calls the SECURITY DEFINER
`stewardship_ministry_leader_changes_v1`. That function compares the
(address, Ministry) pairs sign-in grants now with those at the earlier
pointers and, when any differ, writes one `ministry_leaders_changed` audit
event itself: `count` is the pairs gained and `matching_count` the pairs lost,
so a leader's changed address counts once each way. A promotion's event also
carries the promoted `snapshot_id`; its subject is the refresh task, and an
activation's is the configuration request. The event commits or rolls back
with the change. A refresh or activation that changes no pair records
nothing.

The function returns nothing: no address, name, Member DUID or count reaches
the calling login, so a login that stages changes and rolls them back learns
nothing from it, and the configuration installer cannot read the audit log.
Which people gained or lost a Ministry is in the retained ParishSoft snapshots
while they exist. Since migration 0070 the definition of who leads what is
`stewardship_ministry_leaders_at_v1(configuration, campaign, snapshot)`, which
no login may execute; `stewardship_ministry_leaders_v1()` is a thin wrapper
over it at the current pointers, so the earlier and current sides cannot
drift. The recorder refuses every session but the worker's (promotion and
setup completion), the configuration installer's and the schema owner's, and
`database-grants` gives EXECUTE to those two logins alone. Other logins that
activate a configuration (bootstrap, offline Admin-access recovery) record
nothing. Recording is best-effort: a failure is logged and the promotion or
activation goes on, except a SQL time limit, which fails the attempt like any
other statement in it. Inside a promotion the count is one more statement
under the promotion's own statement limit (`PROMOTION_STATEMENT_SECONDS`, 120
seconds), so a pathologically slow count fails that promotion attempt, which
retries; a normal count takes tens of milliseconds. System logs list the event
in the [ParishSoft refreshes](../admin-portal/spec.md#activity-groups)
Activity group.

#### Person identity reads

A user's [Timeline](../admin-portal/spec.md#user-timeline-family-part)
shows the ParishSoft Family the user belongs to, and a Family's Timeline
names its users ([#1867](https://github.com/epiphany40223/parishkit/issues/1867)).
Both need to match an address against Family and Member contact records,
which the web login cannot read, so frozen migration 0157 adds two
`SECURITY DEFINER` reads with a fixed search path:

- `stewardship_address_people_v1(address, actor)` returns `(family_duid,
  member_duid)` for each Family contact (`member_duid` null) and each Member
  contact (with the Member's Family) in the current ParishSoft snapshot
  holding `address` as a valid email, compared in lower case; only Families
  present in that snapshot are returned.
- `stewardship_family_users_v1(family_duid, actor)` returns the user record
  IDs (`stewardship_address_rule.record_id`) of the active configuration's
  users (rows with a role) whose address, in lower case, is a valid email of
  that Family's contact or one of its Members' contacts in the current
  snapshot.

Both return identifiers only, never an address, name or other contact
field, and nothing before the first promoted snapshot. Like the
[Sent mail reads](#outbox-recipient-reads) they refuse (SQLSTATE `42501`)
any session login but the web login and the schema owner, and any actor
`stewardship_export_authorized_v1(actor, true)` does not admit as an enabled
Administrator; malformed input is refused with `22023`. PUBLIC has no
EXECUTE and `database-grants` grants it only to the web login. The pages'
own view audit (`user_timeline_viewed`, `family_timeline_viewed`) names the
actor and subject, so the reads add no audit of their own. Each reads the
current snapshot's contacts through the snapshot's `(snapshot, source_key)`
key; the address read parses every contact of that snapshot (a few
thousand at parish scale), so it needs no new index.

### Active Ministry roles

ParishSoft lists people in a Ministry who aren't active in it, with a role such
as "Inactive". A campaign says which roles don't count
([#3369](https://github.com/epiphany40223/parishkit/issues/3369)),
and a Member is **in a Ministry** when one of their current memberships there
has a role that counts. One is enough, whatever their other roles there.

- **What is saved.** `ministry_inactive_roles` lists the role names that don't
  count: distinct trimmed names, with `null` for **No role given**. An absent or
  empty list means every role counts, as in every campaign before this setting.
  Because the list holds what doesn't count, a role new in ParishSoft counts
  until an Administrator unticks it.
- **No role given** is a membership whose role is `null`, missing, not a text,
  empty or only whitespace. It is never a role that somebody named "No role
  given". Other names compare as the [leader roles](#ministry-leaders) do.
- **A leader role always counts.** The configuration check, the installer and
  SQL's `stewardship_campaign_pointer_v1` each refuse a list that names one of
  the campaign's leader roles, the default ones included.
- **While the campaign is live** the list stays editable, as the leader roles
  do.

A roster row's stored `current` says only that its dates make it current on the
day of the refresh. The role is judged each time the roster is read, so a change
of the setting works at once on the data already there, with no refresh. The
rule is written down twice, as twins: `role_counts` in Python
(`campaigns/active_roles.py`) and `stewardship_ministry_role_counts_v1` in SQL
(frozen migration 0253). Everything that asks whether a Member is in a Ministry
goes through one of them: the Family form, the database's check of its answers,
the [refresh checks](../review-pipeline/spec.md#refresh-checks), "ParishSoft
already holds this value.", and the current role By Ministry and its exports
name for a request to stop. Tests hold the twins together and fail on any
reader of the roster, in Python or SQL, that goes around them. The counts of
what a refresh loaded stay counts of ParishSoft's own rows.

**When the setting changes while Families answer**, nothing a Family sent is
deleted or decided:

- A form open now can still be submitted ([last Submit wins](#last-submit-wins)).
  A new choice to join or stop a Ministry that the change moves the Member into
  or out of, or to take such a request back, is left out, and the Family is told.
- An earlier **All correct** is asked again only if the Member's Ministries
  differ from those the Family confirmed.
- A request to stop or join stays with the stage it had. One that the setting
  makes already so says "ParishSoft already holds this value." and waits for
  Staff. A later response that isn't shown it leaves it alone.
- A request Staff entered in ParishSoft is confirmed by the next refresh, by the
  roles that count then: a join once the Member has one there, a stop once they
  have none. A request already confirmed stays so.

### Submission

Every final click creates an immutable `Submission` version containing:

- campaign, Family DUID, monotonically increasing Family version, and mode
  (`test` or `live`);
- reviewed baseline source snapshot, source snapshot used for final validation,
  form-baseline/projection version, and prior effective submission, if any;
- submitted UTC time and date derived from the Campaign's immutable timezone;
- complete normalized answers for all enabled sections;
- validation/content/schema versions;
- request/session correlation without storing credentials;
- `entered_by_id`, the portal user who entered it for the Family through
  [Open form](../reports/spec.md#open-form), or null when the Family
  entered it (a soft reference with no foreign key, added by frozen migration
  0065; the Family session such a response is submitted in records the same
  user in `assisted_by_id`, added by frozen migration 0188, which admits it
  after the campaign closes, see
  [Open form after the campaign closes](../reports/spec.md#open-form-after-the-campaign-closes));
  and
- `upcoming_pledge`, ParishSoft's pledge for the campaign's
  [commitment period](#commitment-period) in the validation snapshot,
  recorded only for a response
  that answers the financial questions and only when that snapshot's giving
  read is proven complete, else null (frozen migration 0136, provisional
  number; the review pipeline's A for the pledge,
  [Financial stream](../review-pipeline/spec.md#financial-stream)); and
- `reviewed_view` and `shown_items`, what the response's form showed, copied
  unchanged from its form baseline
  ([shown items](../review-pipeline/spec.md#shown-items); added by frozen
  migration 0143); and
- `card_answers`, how each existing Member's cards and the household's were
  answered
  ([Answering each card](../parishioner-portal/spec.md#answering-each-card)):
  `{"members": {DUID: "ok" | "edit"}, "ministries": {DUID: "ok" | "edit"},
  "household": "ok" | "edit"}`, without `household` from a form that has no such
  card or is older than
  [#3376](https://github.com/epiphany40223/parishkit/issues/3376),
  or null from a form that did not send it (added by frozen migration 0247,
  which checks only that it is null or an object). It is kept apart from the
  normalized answers because it changes none of them: only the Family's next
  form reads the cards' answers, and no report, export or worklist does. The
  server adds two more keys, which it refuses from a browser
  ([Last Submit wins](#last-submit-wins)): `"unseen": [DUID, ...]`, the Members
  the response names whom the Family never saw
  ([#3483](https://github.com/epiphany40223/parishkit/issues/3483)), and
  `"not_asked": [DUID or local id, ...]`, everybody it has a Ministry answer for
  that nobody was asked for
  ([#3490](https://github.com/epiphany40223/parishkit/issues/3490)). Each is left
  out when there are none, so an older response has neither, and they stand alone
  when the form sent no card answers. Only the
  [Family's page](../admin-portal/spec.md#family-and-member-tabs) reads them both.
  The Family's next form
  ([#3491](https://github.com/epiphany40223/parishkit/issues/3491)), the
  [Ministry leader contact rule](../reports/spec.md#ministry-change-summary)
  and the rules of [which Limitations answers count](../reports/spec.md#limitations)
  and when a decision on one ends read `not_asked`.

The current effective live response points to the latest accepted live version.
Test versions are isolated from live calculations, response prefilling,
workflows, mail eligibility, and reports. Production transition permanently
deletes test submissions and their sensitive audit payloads, retaining only a
non-sensitive count/timestamp event.

The submission schema stores Family census answers, existing Member answers,
proposed Members with local UUIDs, Ministry join/leave choices, annual pledge,
frequency, share-option stable IDs and optional Other text, additional
information, and the answers to the parish's
[own questions](../family-page-designer/spec.md#stored-answers), if it asks any.
Share-option labels are snapshotted so later edits cannot change
the meaning of prior answers.

The submission guard (`stewardship_submission_guard_v1`), a trigger, checks
each response again in SQL. It holds who may submit, on which form and when,
and the response's numbers. `stewardship_answer_sections_guard_v1`, which it
calls, holds the closed list of answers and calls one function for each
section: financial, household, Ministries and "cannot participate"
([#3904](https://github.com/epiphany40223/parishkit/issues/3904)). A new kind
of answer gets a function of its own and a call there. After them,
`stewardship_box_answers_guard_v1` refuses a Yes to a "cannot" box that the
campaign [switched off](../family-page-designer/spec.md#switches-for-the-three-boxes),
and `stewardship_question_answers_guard_v1` checks the answers to the parish's own
questions.

`stewardship_household_answers_guard_v1` checks a Member's answers, for
existing and proposed Members alike. First name,
last name and gender are never blank, but for a Member whom ParishSoft listed
without them while the form was open ([below](#last-submit-wins)). Every other
Member field may be:
`null` where the parish record holds no value, `""` where it holds one that
is blank or that the Family cleared (a birth date of Unknown is always
`null`). The primary spoken language joined them with forward migration 0240
([#3258](https://github.com/epiphany40223/parishkit/issues/3258)), which only
widens the rule, so responses stored before it stay valid.

### Proposed changes

After submission, reconciliation derives one `ProposedChange` per atomic field
or semantic request. It records entity type/identifier, field, baseline,
submitted, current, Admin-edited proposed value, writability classification,
and provenance.

The trigger `stewardship_response_derived_guard_v1`, called the derived guard or
the census guard, checks in SQL each change that is stored, updated or deleted,
and each receipt and request for information. It holds what every row needs,
the rules of those two, and which updates of a change are allowed at all. It
calls a function for each kind of change
([#3904](https://github.com/epiphany40223/parishkit/issues/3904), forward
migration 0308), so a later rule replaces only the function it belongs to:

- `stewardship_new_change_guard_v1`: a new change against its answer. It calls
  `stewardship_new_change_merge_guard_v1`, which compares the change with the
  one before it and with ParishSoft's value;
- `stewardship_change_publication_guard_v1`: an update by the worker that
  publishes to ParishSoft;
- `stewardship_change_reconciliation_guard_v1`: an update by the worker after a
  refresh;
- `stewardship_change_web_guard_v1`: a decision, or the replacement by the
  Family's later answer.

A home address's baseline is ParishSoft's primary address
([#3257](https://github.com/epiphany40223/parishkit/issues/3257)), tidied as the
[Family form](../parishioner-portal/spec.md#family-census) draws it. Its
`country` is always `""`, since ParishSoft gives none. The census comparison
reads an address with no country, a US region and a ZIP code as a United
States one, so the Family's unchanged answer, which names the United States,
equals it. Python (`responses/census.py`, `source_address`) and SQL
(`stewardship_response_source_address_v1`, forward migration 0242) each read
ParishSoft's record, and the derived guard refuses any other old value. A
Family with no address record has an unavailable baseline, as every home
address answered before 0242 does. Those keep it: a refresh stores
ParishSoft's address beside the answer and never makes such a change a
conflict, since nobody knows what the address was when the Family answered.
The [refresh checks](../review-pipeline/spec.md#refresh-checks) say how an open
home address change compares with ParishSoft's.
A form opened before the upgrade is refused at Submit with
`reload_required`, and the page shows the current form
([last Submit wins](#last-submit-wins)).

The email opt-out's baseline is the Family's ParishSoft `sendNoMail` flag
([#3273](https://github.com/epiphany40223/parishkit/issues/3273); Python
`census.source_opt_out`, SQL `stewardship_response_household_source_v1`,
forward migration 0243), under the same rules. A record without the flag, or
with a null one, has an unavailable baseline, never "no". An open opt-out
change is never a conflict: the answer and the old value are the only two
there are, and an answer from before 0243 has no old value to have changed.

The flag says whether the Family opted out of **regular parish emails**, such
as the weekly bulletin (Administrator, 2026-12-15). It is not a
[campaign email](../background-processing/spec.md#family-invitations-and-reminders)
opt-out: the invitation and reminders still go to a Family that has it, and no
eligibility or deliverability rule reads it. That is deliberate, not an
oversight.

Decision and execution are orthogonal:

- decision: `unreviewed`, `approved`, or `ignored`;
- execution: `pending`, `conflict`, `queued`, `published`, `resolved_upstream`,
  `resolved_external`, `failed`, `superseded`, or `cancelled`.

Ignored decisions remain searchable and may return to unreviewed/approved.
Published or resolved records are outcomes no worker changes; only Back to
review on Census changes, a paired `reopened` resolution with its required
note, returns one to `pending` with its decision kept
([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage)).
A later response creates new proposed-change records where necessary. A later census response that
gives the same answer again for an ordinary field already *published* or
*resolved_external* (not yet in the promoted download) creates none: the
entered change stays as it is
([resubmission rule](../review-pipeline/spec.md#resubmission-before-the-reviewed-form),
[#1683](https://github.com/epiphany40223/parishkit/issues/1683)). The
submission's completeness check admits that absence, and the effective-value
index keeps that change for the next response while each census response
answers it the same way. A terminal request (moved, deceased, a death date)
asked for again after it was entered is a new request, since an entered one
is no longer presented. The same answer again for an open change that
ParishSoft already holds (the answer equals ParishSoft's value) also
creates none: the change keeps its stage and decision on its earlier
response, and the completeness check, the effective-value index and the
census guard's predecessor lookup find it there the same way, so a later
different answer replaces it
([#1895](https://github.com/epiphany40223/parishkit/issues/1895)). An answer equal to ParishSoft's known value
creates a By hand record only when it takes back a value entered there since
ParishSoft was read
([Taken back after it was entered](../review-pipeline/spec.md#taken-back-after-it-was-entered)),
or turns down a change the parish added. A report about a Member that the
response leaves out creates one, with No or no value, only when it takes back an
entered report
([Reports taken back after they were entered](../review-pipeline/spec.md#reports-taken-back-after-they-were-entered)). A Family response never
resolves a census change upstream.

A Member the Family added on the form has only the form's local UUID, and
the form drops that entry once its New Member change is Entered by hand;
from then on the Family answers for the person under the new ParishSoft
Member, once a refresh shows them. Each promotion
records an added Member link (`stewardship_added_member_link`, one
immutable row per Family campaign and added Member: the local UUID, the
ParishSoft Member DUID, the Entered by hand New Member change it rests on
and the snapshot that showed the Member;
[#1670](https://github.com/epiphany40223/parishkit/issues/1670)) when the
evidence is causal and unique, never by matching names, email or birth
dates:

- the added Member's New Member change is Entered by hand (Staff created
  the person in ParishSoft);
- it is the Family's only Entered by hand New Member without a link; and
- the promoted snapshot has exactly one active, living Member of the Family
  who was not in the Family's ParishSoft household on any live response up
  to the one that first added the person (its `members` answers) and who has
  no link yet.

Anything ambiguous records nothing, and a recorded link never changes. Only
the promoting source worker may insert a link, and its guard checks the
change, the snapshot's Member and the earlier responses again. The Ministry
leader contact rule reads the link
([cannot participate](../reports/spec.md#ministry-change-summary)), and so do
the [refresh checks](../review-pipeline/spec.md#refresh-checks) of the person's
Ministry requests.

Writability is `api`, `manual`, or `report-only`. It is derived from a shared
ParishSoft capability registry, not guessed in views. The initial registry is:

| Change | Handling |
| --- | --- |
| Family home/mailing contact/address fields | Manual: the v2 Family contact PUT accepts them, but no read returns the mailing address (the primary address, always the Home address, is the only one read) ([Review and publication](#review-and-publication)) |
| Member first/middle/last/nickname/maiden names | ParishSoft v2 Member contact PUT |
| Member birth date, language | ParishSoft v2 Member contact PUT where semantically sufficient |
| Member gender | Manual: the v2 Member contact PUT accepts a one-character `gender` but the write never changes the Member ([#1603](https://github.com/epiphany40223/parishkit/issues/1603)) |
| Member death date | Manual, with the deceased-status request: writing `dateOfDeath` leaves the Member Active |
| Member email and home/mobile/work phone | ParishSoft v2 Member contact PUT |
| Any answer that removes a recorded value | Manual: the API cannot clear a field |
| Prefix, suffix, marital status | Manual unless a verified API capability is added |
| Deceased-status or moved-household semantic request | Manual; writing a death date alone does not complete the semantic request |
| Proposed Member/Family structure | Manual |
| Regular parish email opt-out (`sendNoMail`) | Manual: no API write; a refresh confirms it |
| Ministry join/leave | Ministry workflow/report only |
| New pledge/share method | Financial report/export only |

The capability registry must be covered by tests against recorded, redacted API
shapes and updated when ParishSoft support changes.

The registry follows the live v2 write test of October 17, 2026
([#528](https://github.com/epiphany40223/parishkit/issues/528),
[#1596](https://github.com/epiphany40223/parishkit/issues/1596)). Both contact
PUTs are partial updates: a field left out of the body is left unchanged. The
API cannot clear a value: `null` is ignored and `""` is refused. Setting
`dateOfDeath` stores the date but leaves the Member's status Active. The
Family PUT's `primaryPhone` writes what a Family read returns as
`familyHomePhone`, so publication maps each written field to the field it is
read back from rather than assuming the names match. Family address blocks
cannot be read back at all.

A second live test the same day
([#1603](https://github.com/epiphany40223/parishkit/issues/1603)) sent a
Member contact PUT holding only `gender` and read the Member back from every
v2 read that returns it (as `sex`). A one-character code (`F`, `U`) or `""`
was accepted with HTTP 200 but left the Member's value unchanged in every
read, also ten seconds later; an unknown code (`X`) gave HTTP 500 and a
whole word (`Female`) HTTP 400. Reads return the one-character code (`M`),
not the census word. Gender therefore cannot be published, and is `manual`
like prefix, suffix and marital status; a forward migration re-marks the
open gender changes recorded before it in the same way, with the same
count-only `census_handling_corrected` audit event.

Handling is therefore decided per value, not only per field: a change to an
API-writable field is `manual` when the Family's answer removes the value (a
blank answer, or a birth date of Unknown, over a recorded value). The SQL
proposal guard derives the same handling, so a proposal cannot be stored as
`api` when publication could not carry it. Changes recorded before this
correction that are still open (`pending` or `conflict`) are re-marked
`manual` once by a forward migration, which records one
`census_handling_corrected` audit event with only their count. Their
decision, edited value and execution are kept, so an ignored change stays
ignored and every other one appears in Staff's *By hand* work as *To do*
(or *Conflict* if ParishSoft changed since the Family answered); every other
row (queued, published, resolved, superseded or cancelled) is
left as it is.

A submission that marks a Member deceased and supplies a death date creates two
distinct proposals: a manual `death_date` field proposal and a manual
`deceased_status` semantic request, both entered by hand together. Their
decisions and execution states are independent, and neither queue may collapse
or silently discard the other.

### Follow-up records

An `AdditionalInformationItem` is created only when a submission's
nonblank text differs from the Family's prior effective text: a live
submission's, or a Testing one's among its own rehearsal's
([Testing answers on a worklist](../review-pipeline/spec.md#testing-answers-on-a-worklist)).
It retains the
submitted text, submission reference, disposition (`current_actionable`,
`superseded`, or `withdrawn`), `follow_up_needed`, `followed_up_at`, and
versioned Staff notes. In the submission transaction, replacement text marks
the prior current item `superseded` and links the replacement; clearing text
marks it `withdrawn` without deleting history. Default Staff queues include only items still `current_actionable`; a report
email's
[open additional information requests block](../report-emails/spec.md#open-additional-information-requests-block)
lists every such item submitted by its as-of moment and not yet Handled or
Ignored (To review or To handle), on every send, and keeps no state between
sends. History views expose every
disposition.
Each Staff revision also records its review decision (`accepted`, `ignored`
or `none`; empty on revisions saved before schema migration 0126), from which
the [review pipeline](../review-pipeline/spec.md#additional-information-stream)
derives the item's stage.

A cannot-participate or cannot-attend answer stores nothing beyond the
response. Each review decision on one is an immutable
`stewardship_limitation_review` row naming the Family campaign record, the
answer (a Member's key, or the Family itself), the live response (or the one
of the current Testing rehearsal) that
[gives the answer](../reports/spec.md#limitations),
a per-answer sequence, the decision, the note, the actor
and the time ([Limitations](../reports/spec.md#limitations)).

A `MinistryRequest` represents one Member/Ministry requested action (`join` or
`leave`). Latest effective submissions may create, cancel, or supersede a
request but do not erase its history. Workflow state is `new`, `assigned`,
`in_progress`, `resolved`, `closed_no_response`, `cancelled`, or `superseded`.
Resolution outcome is `joined`, `leave_confirmed`, `declined`, `no_response`,
`duplicate`, or `other`. Contact attempts record time, channel, actor, and
notes. Follow-up has no assignment
([Follow-up workflows](../admin-portal/spec.md#follow-up-workflows)): Staff
edits store no assignee and never choose `assigned`. The `assignee_id` column,
the `assigned` state and their database rules remain, unused, for requests
assigned before that decision, until the next Staff edit clears them. A Family's
new request carries none.

The review pipeline adds three request fields
([#1684](https://github.com/epiphany40223/parishkit/issues/1684), one
additive forward migration; no existing row or value changes):
`reviewed_ministry_duid`, the Ministry an Edit carries forward (set only on a
request resolved as joined or leave confirmed, never its own Ministry, and
cleared by Back to review), which every revision also records;
`parish_added`, true for a request Staff added with no Family answer behind
it, attached to the Family's latest live response (in Testing, its latest in
the current rehearsal); and
`added_in_place_of`, the Ignored request of the same Member it was added
in place of. Each revision also keeps its decision's note
(`decision_note`). The SQL guards admit, besides today's edits: a revision
that sends a resolved or closed request back to In progress (reopening an
ignored one takes an optional note since forward migration 0158,
[#1889](https://github.com/epiphany40223/parishkit/issues/1889)), one that undoes a terminal step (the Entered in
ParishSoft tick, a Confirmed refresh check or a refresh resolution; with a
required note,
[undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage));
a request the parish added goes back to In progress like any other, and
no revision withdraws (cancels) one since forward migration 0180
([#2173](https://github.com/epiphany40223/parishkit/issues/2173));
an Edit only by someone who may follow up both the request's Ministry and
the one chosen, which must be another of the campaign's Ministries; and an
added request only from a current Staff member or Administrator, for a
Member of that Family's response and a campaign Ministry. Which requests a
Family's response makes and ends is the application's rule alone
([Ministry requests at a submit](../review-pipeline/spec.md#ministry-requests-at-a-submit)).
Authority for a request is checked against its current Ministry: the edited one
once edited. Each Entered in ParishSoft tick, set or cleared, is an immutable
`MinistryRosterEntry` audited as `ministry_roster_entered`. `RefreshCheckStart`
is one row, written once by migration 0132: the instant from which full
refreshes count toward Not seen in ParishSoft, and how many it takes
([refresh checks](../review-pipeline/spec.md#refresh-checks)). An upgrade of a
database that already held live responses audited it as
`refresh_checks_started`; a fresh install writes no event.

Manual census work uses proposed-change execution state rather than a separate
workflow; each resolution's note, actor and time are an immutable resolution
row ([Manual census resolution](../reports/spec.md#manual-census-resolution)).
Admin and Staff review every census change (Accept, Edit, Ignore, Back to
review), each decision an immutable review row
([Automatic census review](../reports/spec.md#automatic-census-review)), and
mark By hand items resolved externally; only an Administrator publishes
([role-specific actions](../review-pipeline/spec.md#role-specific-actions)).

### Content and email templates

Named campaign content slots have immutable versions. The page slots are the
Welcome page,
Family sign-in help, pre-start, post-end, Family census introduction, Member
census introduction, Ministry introduction, financial introduction, closing,
additional-information prompt, review/attestation introduction, Thank You page
and access-denied contact help. Empty optional
slots render nothing. The optional `closing` slot is a content-only Family page
between Financial stewardship and Additional information; a campaign without
closing content, or whose closing content has no visible text, has no closing
step. Each of a parish's
[own pages](../family-page-designer/spec.md#stored-design) has a slot too, named from
its ID.

The receipt email is the confirmation email template alone (see
[submission confirmation](../background-processing/spec.md#submission-confirmation)),
not a second Thank You page; the Family browser uses the separate `thank_you`
slot. The former `submission_confirmation` page slot, a closing note appended
to the receipt, is retired (#260): no new revision may use it, but an applied
configuration that already carries one stays valid and its receipts keep
appending it. The confirmation email editor opens with that note folded into
the email body, and saving the email stores the
folded body and removes the note in the same request. Receipts render an
email and note exactly as that folded body: the HTML joined, and the plain
text generated from the joined HTML when both parts' plain text was generated,
or otherwise joined after a blank line. The slot and its setup
step name stay allowed in the database schema only so applied history keeps
verifying.

The former `critical_alert` email slot is retired the same way (#913):
operational alerts are sent with fixed text (see
[mode routing](../background-processing/spec.md#mode-routing)), so a template
in that slot was never sent. No new revision may use it, and the content list,
setup content step, defaults and editor no longer offer it. An applied
configuration that already carries one stays valid and the record is inert;
configuration history still labels it. Finishing a setup whose draft saved
one leaves it behind. The slot and its setup step
name stay allowed in the database schema only so applied history keeps
verifying.

Built-in default text can improve between releases. A change affects only
slots filled or reset afterwards; saved content keeps its text. Content saved
unmodified from an earlier default still counts as default rather than
edited. For example, the confirmation email's online-giving sentence no
longer mentions a pledge (a campaign without the Financial module has none),
and a slot that still holds the earlier sentence still reads as default (#385).
One page is also drawn anew: a Ministry introduction that is exactly its
default from before the Ministry participation card
([#2998](https://github.com/epiphany40223/parishkit/issues/2998)), which
names controls the card now keeps behind Change details, is drawn as the
default that replaced it wherever it is shown: the Family form, the Admin
previews, the content review and history samples (but for an earlier
version's, which keeps its words), and the editor, which
opens on that text. The stored copy is never rewritten and still reads
as Default text; an edited copy keeps its words, so an Administrator who
edited the Ministry introduction reviews it
([Ministry stewardship](../parishioner-portal/spec.md#ministry-stewardship)).
The Ministry default changed again for a Member in no Ministry
([#3090](https://github.com/epiphany40223/parishkit/issues/3090)): it still
opens "Every talent is a gift from God." (Administrator, 2026-12-18) and now
also names **Join a ministry** and **Not now**. A campaign that already
exists keeps the text it shows, even a copy that was never edited
(Administrator, 2026-12-17), and that copy, as well as one drawn anew from
the text before #2998, still reads as Default text; a campaign created
afterwards, or a page reset to the default text, gets the new one.
Two more pages are drawn anew the same way
([#3089](https://github.com/epiphany40223/parishkit/issues/3089)): the
access-denied text that is exactly its earlier default, which read "the
*parish name* parish office", and the Family sign-in instructions that are
exactly their earlier default, which repeated the sign-in page's fixed
"Can't find your code?" line. A page is drawn anew only when its untouched
earlier default contradicts or repeats what the Family pages now show.
A default that only became shorter or better is not a reason: the Welcome
and Financial defaults were shortened
([#3091](https://github.com/epiphany40223/parishkit/issues/3091)), and a
campaign that already exists keeps the text it has, even a copy that was
never edited (Administrator). That copy still reads as Default text; a
campaign created afterwards, or a page the Administrator resets to the
default text, gets the shorter one.
The Thank You text is not drawn anew
([#3092](https://github.com/epiphany40223/parishkit/issues/3092)): a
campaign that already exists keeps the text it has, even a copy that was
never edited (Administrator), and that copy still reads as Default text.
The earlier default repeats the page's "Thank you!" heading, says the
Family may close the page, and always promises the confirmation email, which
not every Family gets. The page itself says nothing of that email
([Thank You page](../parishioner-portal/spec.md#review-and-submission)), so
the text is the place to mention it. An Administrator whose campaign was
created before that change reviews its Thank You text, edited or not: drops
the heading, which the page shows itself, and drops the promise of an email or
words it so that it is true for a Family without an email address (the note
above the text in the editor says both), or resets it to the default text.

The access-denied and "Before the campaign" defaults no longer say that every
invitation is an email, since a Family without email gets a letter
([#4383](https://github.com/epiphany40223/parishkit/issues/4383)). Neither is
drawn anew: a campaign that already exists keeps the text it shows, even a copy
that was never edited, and that copy still reads as Default text. An
access-denied text from before #3089 is still drawn as the one that replaced
it.

The invitation, reminder and confirmation defaults were made clearer
([#4071](https://github.com/epiphany40223/parishkit/issues/4071)). The
invitation opens with what is asked and by when, then the button, and the
letter after it. The invitation and the reminder say that the link and code are
for one household only and ask not to forward the email, and their sign-in
address is a link. The confirmation says how to change an answer, until when,
and whom to ask. An email is never drawn anew: every campaign stores its own
copy when it is created, and mail is sent from that copy. So a campaign that
already exists keeps every word, even in an email that was never edited
(Administrator, 2026-12-27), through an update, going live and any other save,
and that copy still reads as Default text. The new words reach a campaign
created afterwards, and an email for which an Administrator chooses the default
text, which is reviewed or saved like any other edit.

Initial, reminder and confirmation templates, and report email subjects and
introductions (report values, not templates; the retired daily and weekly
digest templates are kept for the saved copies that name them), have separate subject, sanitized HTML, and generated/edited plain-text
versions. Sanitizing keeps the author's structure: the line `<div>` wrappers
that browser editors write become paragraphs, `<b>`/`<i>` become
`<strong>`/`<em>`, and markup-free text keeps blank-line paragraphs and line
breaks; already-sanitized content is unchanged. A table is not allowed and is
named as removed, but its words stay: they become a paragraph with a space
after each cell and a line break after each row, and a cell that holds
paragraphs, headings or lists keeps those
([#4304](https://github.com/epiphany40223/parishkit/issues/4304)). The visual editor starts new
paragraphs as `<p>`, Shift+Enter inserts a line break (`<br>`) on every
platform, and the editor keeps the line breaks of pasted plain text; its tools
are [the content editor's](../admin-portal/spec.md#the-content-editor). While the
Admin edits the HTML source, the visual editor stays visible: after a short
pause the source is sent to the server's sanitizer, and the editor is redrawn
only from the sanitized result (never from the raw source), dimmed and
read-only until it answers. A notice names the markup sanitizing removed
(elements, attributes, unsafe link targets, comments). The same passive
request, which never renews the idle session, also returns the generated
plain text. Generated
plain text separates paragraphs with a blank line, starts list items with a
hyphen (or a number), writes each link as `label: URL` and each
[described image](../hosted-files/spec.md#inline-images) as
`[Image: description]`, and drops lines that
hold only spaces or tabs (such as those left by indented HTML source). While
"Make the plain text from the email text" is checked, the editor shows the
server's generated plain text read-only; editing it (or, on New and Edit
scheduled email, "Edit plain text") unchecks the box and keeps the text, a saved revision whose plain text was edited
opens unchecked, and the server refuses typed plain text that differs from
the generated text while the box is checked instead of silently dropping it. Previews and
setup email tests fill Family placeholders with realistic but plainly
fictional values (the "Sample" household, "Alex and Sam Sample", a code in the
live format and links on the reserved `.invalid` domain). Every outgoing
email's HTML alternative is wrapped, when the message is built, in one shared
email-client-safe layout (a readable sans-serif font and a centered column of
at most 600px, on a phone as wide as its window); test messages show one small
notice line instead of a large TEST heading. Administrator report emails use a wider desktop column instead (see
[shared email layout](../report-emails/spec.md#shared-email-layout)).
The layout's colours and shapes follow the
[shared visual style](../ui-conventions/spec.md#shared-visual-style).
Retained content and the plain-text alternative are unchanged.
Content text rules (the sanitizer's canonical form and the placeholder
contracts) apply to content being authored or changed. Revisions already in
an applied configuration version were validated under the rules in force when
they were applied and are integrity-checked by digest, so verifying applied
history, and carrying an unchanged revision into a new candidate, never re-run
today's text rules; a sanitizer improvement therefore cannot block later
configuration changes. Rendering likewise re-sanitizes retained HTML with
today's sanitizer instead of refusing it; plain text stays as stored, and the
placeholder and credential rules still refuse. The Pages and emails list
marks a retained page or email whose HTML today's sanitizer would change as
"Re-save recommended", and its editor names the markup that is removed
whenever it is shown or sent and any placeholder found only inside it. An invitation or reminder
whose Family code or link is only inside removed markup is marked "Can't be
sent until fixed" instead, because sending refuses it. Previewing and applying
the form stores the cleaned version through the normal configuration change
(after putting back any lost placeholder); nothing rewrites applied history
automatically. [Go live](../admin-portal/spec.md#go-live-page)
and the [System health page](../admin-portal/spec.md#system-health-page) list
the same flagged content.
A configuration request that can never verify against
the applied history fails with a visible reason instead of waiting forever.
The direct submission confirmation selects at most one email template
per campaign; editing replaces its immutable revision, not an arbitrary member
of a template list. Without a selected template, use the built-in non-sensitive
confirmation subject/body. A retired closing note, when an applied
configuration still carries one, is appended as described above, and required
receipt facts always appear independently of the optional authored body. The
receipt template accepts no access-code or secure-link placeholders. Scheduled email templates retain
their explicit per-schedule revision selection.
Family templates support only documented placeholders, including
Family names, code, secure link, generic URL, parish fields, dates, and
campaign fields. A name placeholder means the same people in a Family email
and on a Family page, in the same
[household order](../ui-conventions/spec.md#order-of-a-familys-members):
`head_salutation` is the Family's active heads of
household (every one of them, not only those with an eligible email address),
grouped by surname as a salutation ("Andrew and Betty Test"), the heads of
the Family's surname first ("Maureen Kelly and Linda Thieneman" for the Kelly
Family, #2320);
`all_family_member_names` is every active, listed Member, grouped the same
way ("Andrew, Betty and Cy Test"); `family_member_names` is the older name
for `head_salutation`, kept because stored templates use it; and
`family_name` is the Family's display name, which the other three fall back
to when they have no usable name (for the salutations, no usable head
name). The email worker reads these names from
the current source snapshot, never from a proposed census value; a Family
page fills them from the same effective projection as the rest of the page.
`parish_email` is the configured outgoing-mail Reply-to
address, and `online_giving_url` is the Parish profile's optional HTTPS online
giving page, falling back to the parish website when none is configured.
`families_responded` ([#3261](https://github.com/epiphany40223/parishkit/issues/3261))
is how many campaign Families had responded at
[one instant of the email's send](../background-processing/spec.md#the-count-of-families-responded),
its due time or when its first email was planned if that is later, the same for
every email of the send. It is a whole number with thousands separators and
never who they are. Its rule is the Response dashboard's default one, the
campaign Families of today with an answer that counts ([reports](../reports/spec.md#response-dashboard)), from
the one definition in `reports/responded.py`: a Family that left is out, a
response Staff entered counts, and Testing mail counts the rehearsal's Testing
answers. Only an invitation or reminder belongs to a send, so only they offer
it: a Family page, the confirmation email and report emails refuse it at the
field that uses it, saying so. Fictional samples show the count now and say
that they do, since it is their one value read from the campaign's Families.
The number can be 0 or 1, and an Initial invitation's is normally 0, which its
editor warns of and does not refuse.
Unknown placeholders are validation failures, not empty text.
Page and email bodies may also link to files in the deployment's hosted
file library (`stewardship_hosted_file`) with `{{ file.<slug> }}` and show
hosted images inline; that placeholder family, its sanitizer and delivery-
check rules, and the record itself are defined by
[hosted files](../hosted-files/spec.md).
Initial invitations and reminders require the code and secure-link placeholders
in each body alternative, including generated plaintext. Those credential
placeholders are not allowed in subjects. Authoring, configuration validation
and background preparation enforce the same rule, and the editors name which
version (subject, HTML, typed or generated plain text) lacks or wrongly holds
which placeholder or reserved marker; generated plaintext keeps the
secure link as `label: URL`, and an author can still edit it. Testing subject
presentation reserves its mandatory mode prefix and shortens only
non-credential content.

The length of a filled-in subject, or a line break in it, never keeps an email
from being prepared ([#4180](https://github.com/epiphany40223/parishkit/issues/4180)). In an
invitation, a reminder, the confirmation and a report email, every run of
control characters and line breaks (a name in ParishSoft may hold one) becomes
one space, and a finished subject over 254 characters is shortened with "…",
between two characters as a reader sees them (`web/content.py`,
`subject_line`). The outbox and the delivery still refuse any subject with a
line break or over the limit. An authored subject over 254 characters is
refused as before.

### Job, outbox, and audit records

`TaskRun` stores task type, optional execution idempotency key, logical-operation
identity, retry-root/parent references and retry sequence, state, progress phase/
counts, append-only attempt/transition history (`TaskRunEvent`), timestamps,
initiator, and heartbeat. It stores no summary or error text: failures are
coded operational log entries. The heartbeat and progress events of a run
that finished more than 30 days ago are pruned by the
[maintenance task](../admin-automation/spec.md#maintenance-task); every other
event is kept. A partial unique constraint on
`(task type, idempotency key)` applies whenever the key is present. Automatic
retry/recovery claims the existing nonterminal row. Explicit authorized retry
of a terminal failed run allocates a new linked row and derived execution key,
preserving the logical operation, domain checkpoints, and semantic delivery key.
Enforce unique retry sequence within a chain and at most one nonterminal run
per chain under its lock. Retry-command deduplication returns the allocated run
instead of allocating another. State sets, fencing, and allowed transitions are
owned by [background processing](../background-processing/spec.md#durable-scheduling-and-task-execution).
`ProductionTransitionRequest` stores campaign/Admin, state, gate version,
inventory digest and counts, non-sensitive Testing aggregate reference, cleanup
TaskRun, batch checkpoints/counts, acknowledgement time and the acting session's sign-in instant,
readiness evidence, activation result, and sanitized failure. Its states are
`cleanup_queued`, `cleanup_running`, `cleanup_retry_wait`, `cleanup_complete`,
`cleanup_failed`, `activated`, and `cancelled`. `cleanup_failed` means automatic
retries were exhausted; it retains checkpoints and the go-live gate and exposes
explicit retry/cancel recovery with CRITICAL escalation. An Administrator's
cancellation is first recorded (`production_cancel_requested`). It takes effect
at once unless a cleanup run is in progress: that run stops between batches,
or its recovery ends it if its worker was lost. Every state except the
last two owns the Campaign's go-live gate; a constraint permits at most one
gate-owning request. Cleanup
checkpoints and deletions commit together, while final campaign/mode activation
and gate release commit together. No transition restores a deleted Testing row.

`OutboxMessage` stores its purpose (such as `initial`, `receipt` for a Family's
confirmation, or `security_event` for a security alert to Administrators),
exact intended/routed recipients, redacted rendered
content, template version, reason, campaign/Family links, mode, immutable routing
class (`testing_override`, `production`, or `operational`), delivery attempts,
credential namespace and rehearsal epoch when credential-bearing,
nullable delivery-pause hold reference and captured pause version,
non-null idempotency scope, stable semantic idempotency key, provider-key/
message-ID fingerprints,
reconciliation evidence, resolution actor/time, and provider result. Its state
is `pending`, `submitting`, `retry_wait`, `delivery_unknown`, `delivered`,
`permanent_failure`, or `cancelled`; only the final three are terminal.
`delivery_unknown` follows the provider-acceptance workflow in the
[background-processing specification](../background-processing/spec.md#family-invitations-and-reminders).
Until a terminal state, credential substitutions needed for retry are
separately sealed with application-level encryption and a versioned key ID;
only the dispatch worker may decrypt them. Terminal handling scrubs the sealed
values. Provider acceptance means sent; the system does not read bounces, but
an Administrator can report one (see `RecipientRefusal` below).

`AddressRetry` (`stewardship_outbox_address_retry`, frozen migration 0077,
[#806](https://github.com/epiphany40223/parishkit/issues/806)) is a delivered
Production invitation's or reminder's follow-up to the addresses one accepted
attempt refused only for now (see
[background processing](../background-processing/spec.md#addresses-refused-for-now)).
It references the message, that attempt's event (unique, so at most one
follow-up per attempt) and rendering, and its own `family_address_retry` task.
It stores positions in that rendering's routed envelope, never addresses:
`positions` (fixed: the attempt's refused-for-now positions), `remaining`
(still to send) and `refused` (refused permanently), with the latest
follow-up outcome as a status and positions. Its state is `waiting`,
`submitting`, `finished`, `unknown`, `failed` or `cancelled`; the last four
are terminal. Its `reason` says why it ended; for `family_mail_halted` a
trigger writes the log entry that raises
[the alert](../background-processing/spec.md#addresses-refused-for-now), and
the email's page says some of the others
([outbox recipient reads](#outbox-recipient-reads)). The
worker reads only that and when it ended, to tell when the alert
is repeated and when it may end.
Like the message, it keeps a copy of the message's sealed
code-and-link reference (taken before the acceptance scrubbed the message's)
until it ends, and the credential generation and link epoch it was sealed
for. Only `stewardship_address_retry_open_v1`, a `SECURITY DEFINER` function
mail dispatch calls under its live delivery claim, inserts a row and its task
(no login may insert that task type). The guard
`stewardship_address_retry_guard_v1` admits a change only from mail dispatch
under the work-order lock and a live claim of the row's own task (or the
recovery of an abandoned task after its provider deadline, which records
`unknown`), keeps `remaining` shrinking and `refused` growing inside
`positions`, checks each outcome against its move, and never deletes a row
or changes an ended one. It admits "submitting" only in the scope the
message itself would need to be sent, never for a row created at or before
the runtime's `restore_activated_at` (a restore keeps credentials, so a
restored follow-up may already have been sent), and never once a later
invitation or reminder to the Family has been accepted. Mail dispatch reads the Family's link token for a
waiting follow-up only through `stewardship_address_retry_token_v1`, bound to
the same claim. A follow-up's permanent refusal of an address is a
`RecipientRefusal` naming the accepted attempt's event; the refusal guard
(frozen migration 0079) admits it only when that attempt's follow-up, for
the same message and rendering, lists the address's position as refused
permanently in its latest outcome, recorded by the refusal's own worker and
task run.

An Administrator's report that a delivered email bounced at one address
([#806](https://github.com/epiphany40223/parishkit/issues/806) slice 4,
frozen migration 0081) is a `RecipientRefusal` too, so it sets the address
aside for that Family exactly as a provider refusal does. The refusal's
`kind` is `provider` (every refusal mail dispatch records, and every row
before 0081) or `reported_bounce`, and its `evidence_note` is empty for a
provider refusal and, for a report, the Administrator's note (more than
spaces, at most 2000 characters); the `recipient_refusal_kind` check ties
them together. A report names the email's newest delivered event and is
written only by `stewardship_report_recipient_bounce_v1`, a `SECURITY
DEFINER` function only the web login may execute (web keeps SELECT only on
the table). It records the refusal and a `recipient_bounce_reported` audit
event in one transaction. The refusal guard admits a report only from the
web login, for an enabled Administrator actor, with a note, naming a
`delivered` event of a Production-routed email of a Family in the current
campaign (not archived and admitting Admin changes), for an address in that
event's routed and intended recipients that the Family has no unresolved
refusal of. Clearing and ParishSoft-correction resolution work as for any
refusal; a cleared report cannot be filed again against the same email
(one refusal per email and address). No code, link, token or rendering
changes.

The OutboxMessage pause hold records a pause independently of schedule
membership, including directly created submission receipts. Held messages keep
their ordinary pending/retry state; the hold is a separate dispatch-admission
condition. Pause, resume, close resolution, and pre-provider rechecks update
or release it under the Campaign/outbox locks without overwriting delivery
outcomes. ScheduleOccurrence holds and related outbox holds are reconciled
together; a stale dispatch hint cannot bypass either.

The unique `(idempotency scope, mode, semantic idempotency key)` constraint
applies to every OutboxMessage, including operational messages whose scope is
the deployment rather than a Campaign. Provider attempts update the one row;
concurrent producers cannot create duplicate semantic mail.

A [Ministry leader email](../background-processing/spec.md#ministry-leader-emails)
(purpose `leader_email`,
[#1592](https://github.com/epiphany40223/parishkit/issues/1592)) is the only
Testing-routed message that belongs to no Campaign: its scope is the parish,
its Campaign and Family are empty, and its routing is `testing_override` in
Testing and `production` in Production. Three immutable records own it:
`LeaderEmailRequest` (one Administrator's Apply: its actor, configuration,
mode, Testing recipient, the chosen addresses and, filled in by its database
guard, each leader's Ministries with their open join and leave counts),
`LeaderEmailCohort` (the request's addresses frozen by its fenced preparation
Task) and `LeaderEmailRecipient` (one address, its outbox message and the
compiled subject and bodies it sends). None holds a parishioner's name or
contact.

Terminal outbox outcomes stop automatic scheduling. The sole explicit retry
exception is a still-applicable `permanent_failure` returning to `pending`
under the [background retry contract](../background-processing/spec.md#durable-scheduling-and-task-execution).
Preserve immutable numbered delivery-attempt outcomes and the same outbox row/
semantic key; `delivered` and `cancelled` cannot be reopened. Coordinate that
exception atomically with any linked occurrence and TaskRun retry chain, and
repeat credential/admission checks before creating fresh sealed substitutions.
The same contract applies to direct receipts without an occurrence.

`AuditEvent` is append-only and stores event type, subject ID, ownership scope
(deployment, or parish with an optional campaign reference), actor ID, UTC
time, and request/task correlation. An optional one-to-one `AuditContext`
adds the actor kind and structured context validated against a closed schema
(before/after states or versions where an event has them, and identifiers
of other records, such as `author_id`, the author of a cancelled live
end-date change, whose actor is the Administrator who cancelled it,
[#2919](https://github.com/epiphany40223/parishkit/issues/2919)).
`update_settings_changed` (*Proposed*,
[#3214](https://github.com/epiphany40223/parishkit/issues/3214)), whose actor
is the Administrator who saved the
[update settings](../../host-tooling/spec.md#timer-and-policy), has no
subject. `update_settings` holds the settings saved and
`previous_update_settings` those before, left out when the file could not be
used. Each is one line of closed words, such as `check=on install=on
cadence=weekly day=sunday window=02:00-05:00 zone=America/New_York wait=2
hold=off`. SQL and Python hold the same pattern (`update_policy.LINE`), and
Python also takes only a time zone of the portal's list.
The six `server_update_*` events (*Proposed*, #3214), whose actor is the system,
say [what the server's updater did](../background-processing/spec.md#the-servers-updates).
Their subject is the run, an identifier made from its time and version. Their
context has `update_from` and `update_to` (version numbers), `update_step` and
`update_time` (UTC, to the second), each left out when the updater's file has no
usable value, and each held to one pattern in SQL and Python
(`update_status.RUN_FIELDS`). The database mirrors each schema's keys in `stewardship_safe_context_v1`, which
the context's check constraint calls. The schemas `action`, `failure`,
`timeout` and `refusal` have their keys and rules in a function of their own
(`stewardship_context_action_v1` and so on), so a change replaces only the
function it is in
([#3904](https://github.com/epiphany40223/parishkit/issues/3904)). The other
schemas' keys are listed in `stewardship_safe_context_v1`.
`stewardship_context_value_v1` holds the rules of the keys that schemas share
and of those other schemas' own keys. A rule there applies to a key of that
name in every schema except `refusal`, unless the schema's own function has a
rule for it. A key without a rule must be a whole number. Neither stores a
source IP address, free text, URL, session key, submitted values, or viewed
report data. `OperationalLog` stores
the five standard levels and structured context. The Admin log view queries both
without pretending DEBUG diagnostics are domain audit events. The campaign
reference is always a plain UUID rather than a campaign-owned foreign key, so
audit history never depends on a campaign row. Read-only report access is
audited this way too; the event contains no viewed report data.

#### Outbox recipient reads

An email's intended and routed recipient lists are stored with its rendering
(`stewardship_outbox_render`), beside its subject and body. The web login has
no grant on that table, so no Admin page reads an email's content. The one
exception is the [Mail message page](../admin-portal/spec.md#mail-message-page),
which shows whom the email was for
([#1024](https://github.com/epiphany40223/parishkit/issues/1024)). It reads
them through `stewardship_delivery_recipients_v1(message, actor)`, a
`SECURITY DEFINER` function with a fixed search path (frozen migration 0058).
The function returns only the addresses of the message's newest rendering,
one row each, with kind `intended` or `routed`, in stored order, and no other
column of the rendering. It refuses (SQLSTATE `42501`) any session login but
the web login, the schema owner, or a member of the schema owner role, and
any actor that
`stewardship_export_authorized_v1(actor, true)` does not admit as an enabled
Administrator, which is the same SQL check the page's resolution commands
make. PUBLIC has no EXECUTE; `database-grants` grants it only to the web
login. The page's `delivery_viewed` audit record names the actor and the
email, so the read needs no audit of its own. The table grant is unchanged:
the web login still cannot `SELECT` any rendering column.

[Sent mail](../admin-portal/spec.md#sent-mail) adds two reads of the same
kind, with the same caller and actor checks, fixed search path and grants
(frozen migration 0116,
[#1562](https://github.com/epiphany40223/parishkit/issues/1562)).
`stewardship_delivery_ids_for_address_v1(address, actor)` returns only the
ids of the emails any of whose renderings has `address` among its intended
recipients, compared in lower case; the expression GIN index
`outbox_render_intended_lower` (over
`lower(intended_recipients::text)::jsonb`, operator class `jsonb_path_ops`,
since the read uses only containment) answers it
without reading every rendering. `stewardship_delivery_page_recipients_v1(messages, actor)` returns
`(message, address)` for the intended addresses of the current rendering of
each given email that has no Family (an Administrator report or notice), at
most 500 ids per call, so the list can name each such email's
Administrator; a Family email's addresses never leave it. Neither returns any
other column of the rendering.

It names those people with a third read of the same kind (frozen migration
0145, [#1562](https://github.com/epiphany40223/parishkit/issues/1562)):
`stewardship_delivery_page_member_names_v1(messages, actor)` returns, for
each given email with no Family (at most 500 ids) whose current rendering's
first intended address a ParishSoft Member's contact record in the current
snapshot lists (matched trimmed and case-insensitively), the single best
name, ranked as `stewardship_member_names_v1` ranks the Users page's default
Name. It returns only `(message, name)`, never an address, another contact
field, a DUID or a Family, and only to the web login for an enabled
Administrator. It takes email ids rather than addresses, so it cannot name
an arbitrary address.

The same page says what the latest attempt recorded for each address
([#806](https://github.com/epiphany40223/parishkit/issues/806)). An attempt's
evidence (`stewardship_outbox_event.evidence_note`, outside the web login's
grants) lists only which positions of its rendering's routed envelope the
provider refused for now or for good.
`stewardship_delivery_recipient_outcomes_v1(message, actor)` (frozen
migration 0068), a `SECURITY DEFINER` function with the same fixed search
path, caller checks, grants and audit as the recipients read, returns for the
same newest rendering one row per routed address in stored order: the address
and an outcome, `refused_permanently` or `refused_for_now` for a listed
position, else `delivered` if that rendering's latest finished attempt was
accepted, `unknown` if the provider could not say, and `not_delivered`
otherwise. It reads the evidence only through
`stewardship_family_smtp_result_v1`, which validates it against its own
rendering, and returns no rows when there is no rendering, no finished
attempt on it, or no valid evidence. No evidence, status or provider text
leaves it, and every address it returns is one the recipients read already
returns to the same caller. The page uses the outcomes only when their
addresses are exactly the routed list it read, since the two reads are
separate statements.

When an address was refused for now, the page also reads what that attempt's
follow-up did (#806, frozen migration 0077):
`stewardship_delivery_address_retries_v1(message, actor)`, with the same
fixed search path, caller checks, grants and audit, returns for the same
attempt one row per followed-up position: the position and `delivered`,
`refused_permanently`, `retrying` (still being tried), `retry_unknown` (a try
whose outcome is unknown) or `refused_for_now` (the follow-up ended without
reaching it). It returns no address and no rows when the attempt opened no
follow-up; the page replaces those positions' outcomes with these. For
`refused_for_now` it also reads the follow-up's `reason`, to say when the
Family's answer, the No-reminders WorkGroup, a stopped send or the campaign's
close ended it
([#4136](https://github.com/epiphany40223/parishkit/issues/4136)); for `retrying`,
whether its `state` is waiting in a campaign that has closed
([#4439](https://github.com/epiphany40223/parishkit/issues/4439)). For
[Stop this send](../admin-portal/spec.md#stop-this-send) it counts those still
going on by their `state`
([#4139](https://github.com/epiphany40223/parishkit/issues/4139)). The web
login reads only these two columns, `message_id` and `created_at` of
`AddressRetry`, never the sealed reference.

### Campaign read guards

Every campaign-detail read, report query, partial response, and generated-file
download uses the shared campaign read-guard service, including internal
callers. It acquires a shared PostgreSQL advisory transaction lock keyed by a
stable, namespaced campaign identifier before querying campaign-owned data or
opening an export file. After acquiring the guard, it checks current admission
and authorization using a fresh `READ COMMITTED` query. A `purging`,
`purge_cleanup_failed`, or `purged` Campaign admits no sensitive reads;
non-sensitive purge status/tombstone views do not need this guard. Preparation
alone does not close read admission.

The guard remains held on the same pinned database connection through all
queries, lazy evaluation, serialization, and response/file streaming. Explicit
response-lifetime management must cover streaming beyond ordinary Django view
transaction scope. Exceptions, disconnects, and timeout cancel outstanding work
and close the response/transaction; loss of the guard connection aborts the
read without reconnecting or continuing unguarded. Multi-campaign responses
acquire all guards in stable identifier order before reading any campaign.
Use bounded lock acquisition, a 60-second total interactive-read deadline, and
a five-minute total download deadline, configurable with finite maxima.
Background guarded reads (report verification and export rendering) serve no
waiting browser and use a five-minute deadline. A read-only background read
that reaches its deadline has its SQL cancelled and its task fails; only a
read that writes files (an export) also stops its worker process, so no write
outlives its guard. Every deadline stop first writes a
`task_timed_out` operational log entry on its own short-lived connection,
naming the task, the limit and the elapsed time.
Database/proxy/application timeouts must enforce these lifetimes; inactivity
timeouts alone do not bound a slow continuous transfer.

A guarded report page's own access audit (started, then succeeded or failed)
is an append-only record that takes no row locks, so it commits in its own
short transaction outside the common work-order lock; a writer holding that
lock, such as a source promotion or an installer, therefore never delays a
report page.

Downloads of stored export files use a dedicated bounded connection pool and
admission limit, defaulting to four simultaneous downloads across the entire deployment,
not four per process or replica. Acquire capacity before opening a guarded
transaction or export file; do not queue waiting downloads indefinitely or
borrow interactive/background connection capacity. A multi-campaign download
uses one admitted slot and one pinned connection for all its guards. Capacity
exhaustion returns HTTP 503 with `Retry-After: 5` and an accessible busy/retry
message before any file bytes are sent. It does not invalidate the export or
bypass authorization; retries repeat authorization and admission checks.
Release capacity only after the stream and guard transaction close, including
disconnect, timeout, exception, and worker loss. Coordination across processes
must not reissue capacity merely because a lease expired while its connection
or stream is still alive. Downloads never fall back to an unguarded transfer.
A small download rendered on request in memory from the same rows as its
page ([Limitations](../reports/spec.md#limitations) after
[#557](https://github.com/epiphany40223/parishkit/issues/557)) is not a stored
export file: it is read under the interactive campaign read guard, with its
60-second deadline, on the web connection, as the page itself is. A PDF drawn this way
stops [earlier](../reports/spec.md#shared-report-behavior), with a reason.

The connection budget and timeout relationships are deployment invariants
defined by [operations](../operations/spec.md#download-capacity-and-timeouts).
The guard was also designed as the campaign purge's reader-drain barrier;
that purge is retired
([One campaign per installation](../spec.md#one-campaign-per-installation)),
and the guard's own admission still refuses sensitive reads of a `purging`,
`purge_cleanup_failed` or `purged` Campaign while the database admits those
states (#145).

### Admin page snapshots

The common work-order lock orders writers so that lifecycle, task, source and
configuration transactions cannot deadlock. A plain Admin page read (GET or
HEAD) takes no row locks and does not join that order: it observes one
`REPEATABLE READ READ ONLY` snapshot, so configuration, policy projections and
the promoted source pointer are seen together as their writers committed them,
and a long writer such as a source promotion or an installer never blocks an
Admin page. Any write inside the snapshot fails closed. Previews that sign a
request, confirmations and mutations keep the work-order lock; access audits
of page views do not, and commit in their own short transaction after the
snapshot. Campaign-detail reads still use the
[campaign read guards](#campaign-read-guards) above; the snapshot replaces
neither. A read whose helpers require the work order keeps the lock. Access
is rechecked after the snapshot ends, so the snapshot cannot hide a revocation
committed while the page was read.

Readers take no shared mode of the work-order lock either. A shared lock would
still wait behind every exclusive writer, which is the delay the snapshot
removes, and it cannot stand in for the writers' order: the Python admission
check and the SQL guards on writer tables require the exclusive mode. So the
Family form's issue and submit requests keep the exclusive lock. Issuing a
form writes a baseline and pins its source snapshot, and submitting writes the
submission and its derived rows, and SQL refuses both without the exclusive
lock.

### Export admission order

Export admission (queueing a report export: its request and snapshot capture)
does not join the work-order lock. It takes only its campaign's exclusive
export lock, so it never waits behind a source promotion, installer or task
transition. A transition that changes what export admission reads for a
campaign takes that campaign's export lock after the work-order lock and
before it locks the campaign row or any row admission uses: the lifecycle and
control transaction owner, configuration activation (an end-date edit or
reopen of the current campaign), the work gate that closes admission for
purge, and closing the go-live gate for Production cleanup. (Go-live intake
may already hold its Admin session row; admission never locks that row.) So such a transition waits for every export already
admitted in that campaign, and an admission that waits for it then sees its
effect and is refused. The request and capture triggers take the campaign
lock themselves, and so do the work gate, lifecycle transition, end-date
admission and go-live gate triggers, so the order holds without the
application helpers. Inside a
transaction that already holds the work-order lock, admission takes nothing
more, since that lock already excludes every transition.

No other transition needs the campaign lock. The restore review flag is set
only by a restore, never by a running transaction. A configuration activation
reads no export, so an export bound to the configuration that was active when
it was admitted is simply ordered before the activation, and the worker
rechecks current policy before it renders. A fact generation that admission
pins is protected by that generation's row lock, which fact compaction also
takes, and each report capture reads one statement snapshot. Export
cancellation and the worker's attempt, publication and cleanup keep the
work-order lock: cancellation and publication each check that the other has
not happened.

## Effective-value merge

On a repeat Family visit, every form issued now, live or Testing (from its own
rehearsal's items), shows the
[reviewed Family form](../review-pipeline/spec.md#reviewed-family-form)
([Families see reviewed changes](../review-pipeline/spec.md#families-see-reviewed-changes)),
drawn by the rules after this list. The numbered rules compute a value from
the immutable Family-submitted value, never an Admin review edit. The reviewed
form uses them for the Family's own answers; a form issued before
[#1705](https://github.com/epiphany40223/parishkit/issues/1705) turned it on
uses them for every field:

1. Start with the current ParishSoft value.
2. If there is no prior effective response change, use current.
3. If current now equals the prior Family-submitted value, ParishSoft
   already holds the change (which keeps its stage until its step,
   [#1890](https://github.com/epiphany40223/parishkit/issues/1890)) and
   current is used without a change marker.
4. If a published/resolved ProposedChange has an Admin-edited value and current
   equals that edit, use current without attributing the edit to the Family.
5. If current still equals the prior baseline, overlay the prior Family-
   submitted value and mark it changed.
6. If current differs from baseline, Family-submitted value, and any resolved
   Admin edit, preserve the Family-submitted value, mark a source conflict, and
   say only that the Family's previously supplied value remains new; never show
   or attribute the Admin edit and never mention ParishSoft.

A form drawn as the reviewed form, live or Testing, draws each census field
from the item its baseline's [shown items](../review-pipeline/spec.md#shown-items)
name instead: the Family's own answer by the rules above (so its change
and conflict markers are these), a reviewer's value marked changed when it
differs from the current ParishSoft value, and an Ignored item's current
ParishSoft value unmarked; a field with no shown item (none in force, or
Confirmed) shows the current ParishSoft value; and a Confirmed or Ignored home
address can keep its change's country, which ParishSoft cannot hold
([What the reviewed form shows](../review-pipeline/spec.md#what-the-reviewed-form-shows)).

Every equality test uses the field type's canonical comparison value, not its
display or raw upstream representation. Email is Unicode/case normalized;
phones use normalized dialable components; ordinary text applies the specified
Unicode and whitespace normalization; dates, enums, booleans, identifiers, and
money compare in their typed canonical forms; and addresses compare normalized
components. A value a Family removed is one value, whether it is stored as a blank
or as null ([refresh checks](../review-pipeline/spec.md#refresh-checks), #3327).
So is a gender, whether it is stored as ParishSoft's code or as the word (#3717).
The same comparison registry is used for portal change markers,
snapshot reconciliation, and publication preflight. Display forms remain
unchanged unless an accepted proposal changes them.

Terminal Member states (deceased or no longer in household) and proposed
Members follow the prior effective response until cancelled by a new
submission or resolved by current source structure.

An incoming snapshot reruns this merge for all unresolved proposals. It does
not mutate an immutable submission; it updates derived current/reconciliation
records.

## Submission concurrency

The Family form receives the current effective submission version, source
snapshot ID, and an opaque server-issued `FamilyFormBaseline` reference bound
to its session, Family, Campaign, and live/test namespace. The baseline records
those version references, form schema/content/configuration versions, canonical
dependency-projection version/digest, and expiry bounded by the session's
absolute deadline. It contains no in-progress answers. It protects the source
snapshot and other immutable inputs needed to reconstruct the reviewed form
until replaced, submitted, cancelled, or expired. Baseline creation and source
pinning are atomic with compaction; housekeeping releases expired pins without
saving drafts or extending a session.

Final submission compares the effective Family submission version and the
canonical inputs relevant to this form, not equality of global source-snapshot
IDs. Build the versioned dependency projection from source values displayed or
used for prefilling/validation in enabled sections: Family fields, household
Member identities/composition and relevant Member fields, current Ministry
memberships and offered Ministry choices/eligibility, and applicable financial
fund/period/pledge/contribution values. Include relevant membership additions,
removals, and option availability, not merely IDs of entities present at form
load. Exclude other Families' values, unrelated source metadata, and data in
disabled sections that neither affects the form nor its validation. Canonical
comparisons use the shared typed normalization registry. Tests enumerate these
dependencies so new form fields cannot omit their concurrency protection.
Relevant form-definition/schema/configuration changes make a form out of date
too; unrelated configuration-version changes do not. The parish name in
the definitive live Submit action is a relevant definition dependency for all
module combinations, even when financial stewardship is disabled. Transfer required
baseline pins to the immutable Submission atomically on successful submit;
releasing a form pin cannot remove a submission's retention protection.

For financial forms, a newer giving-observation timestamp or through-date alone
does not make the form out of date when the scoped amounts, availability and
mapped funds/periods are unchanged. The displayed as-of remains the truthful
context of the retained reviewed snapshot; accepting against a newer validation
snapshot does not relabel that older observation. Changed amounts or
availability make it out of date. Rendered share wording, including the parish
name, is a relevant definition dependency.

The server reconstructs the baseline projection from trusted pinned inputs and
compares it with the same projection from one current promoted snapshot. A
client-supplied digest, field list, or snapshot ID is not proof of equivalence.
If only unrelated inputs changed, accept against current source after complete
validation while retaining both the reviewed baseline and validation snapshot
references in the immutable Submission. Never attribute an unseen source
change to the Family or discard an existing proposal merely because the global
snapshot advanced.

### Last Submit wins

The last page a Family submits wins, and it is never asked a question about a
change made meanwhile (Administrator, 2026-12-17 and 2026-12-18,
[#3371](https://github.com/epiphany40223/parishkit/issues/3371)). If relevant
inputs or the effective Family submission version changed while a form was open,
the form is out of date: another device of the Family submitted, Staff submitted
for the Family, or ParishSoft, Staff or the campaign changed something the form
shows. The Submit is still accepted. The server issues a fresh baseline of the
current values (replacing the old one) and puts the Submit onto it
(`responses/stale.py`):

- **What the Family answers comes from the last submitted page as a whole**,
  also where that page did not change it: the pledge (amount, frequency, how
  they give, "cannot contribute"), each person's Ministry choices and "cannot
  participate", "cannot attend", the additional information, and how the cards
  were answered. Answers of two devices are never joined. The parish's own questions
  [follow this rule](../family-page-designer/spec.md#stored-answers) for each question
  that the page asked.
- **The parish's records keep their newer value** (ParishSoft's, Staff's
  correction, or a change another device submitted), unless the Family changed
  that very item on the page it submitted: each household field, each Member
  field, whether a Member moved or died, each field of a New Member, and who
  the New Members are. So an old value nobody touched never undoes a newer
  record, and is never attributed to the Family as a change (but for a newer
  value that no response can hold, below).

| What happened | Stored |
| --- | --- |
| The phone raises the pledge from $100 to $1,200; then the laptop, opened earlier, changes only the frequency to monthly | $100 monthly |
| The phone joins Choir; then the laptop joins Altar servers | Altar servers only |
| The phone answers All correct for a person; then the laptop picks Change details | Change details |
| The phone changes the address; then the laptop changes only the pledge | The phone's address, the laptop's pledge |
| One device, and a ParishSoft refresh or a Staff correction while the form is open | Untouched records keep the newer value; what the Family changed is theirs |

"Changed on the page" compares the Submit with what that page showed (the old
baseline, drawn as it was drawn), never with the current record or with what
the browser says it showed.

A decision of Staff on an answer is not another answer. The response always
holds what the page itself says, never a figure or a Ministry that Staff
corrected; the decision stays in the
[review pipeline](../review-pipeline/spec.md#reviewed-form-concurrency), and
stands while the Family's answer is the one Staff decided on:

- **The pledge** is the page's own. Staff's Ignore or Edit stands while it is
  the pledge they decided on, unless the Family put it back over an Edit that its
  form showed ([shown items](../review-pipeline/spec.md#shown-items)); a changed
  pledge is To review.
- **Each Ministry choice** is judged by its own request. One that the page only
  repeats stays as Staff decided it (ignored, edited or entered): a request
  Staff ignored while the page was open stays ignored, and is not To review
  again (Administrator, 2026-12-19). One it takes
  back is withdrawn, with Staff's Edit of it. Only a choice the Family had not
  asked for before is new, and To review. The same choice made on two devices is
  one request. A request the parish added after the page was drawn stays.

A join that the page repeated is stored although Staff ignored the request,
which stays Ignored, and the next form shows Staff's decision (the Ministry
unticked).

What can't be answered any more goes, without a question. The Family is told
in one line for each on the
[Thank You page](../parishioner-portal/spec.md#review-and-submission), which then
says whom to call, so nothing it typed or chose for the parish is dropped silently:

- **A Ministry no longer offered**, or a way to give, a note on one, the pledge,
  the household's details or another question taken off the form, is left out and
  named. (A live campaign locks all but the Ministries, so only Testing meets the
  others.) So is a way to give that has come to need a note the page had no field
  for ([#3501](https://github.com/epiphany40223/parishkit/issues/3501)): none is
  stored without a note it needs. On a page that had the field, the note stays
  required. A Ministry request the Family had made earlier stays with Staff as it
  is; asking for a stop, or taking a request back, that the form no longer offers
  is named.
- **A join or a stop the parish has made meanwhile** in ParishSoft has nothing
  left to ask, so it goes without a line.
- **A join or a stop that only the setting makes so.** A change of the
  [roles that count](#active-ministry-roles) can move a Member into or out of a
  Ministry while ParishSoft lists them as before
  ([#3771](https://github.com/epiphany40223/parishkit/issues/3771)). A new choice
  to join or stop that Ministry, or to take such a request back, is left out and
  a line names the Member and the Ministry.
  To tell the two apart, the server reads the current ParishSoft data by the
  roles that counted when the page was drawn: a Member who is in the Ministry by
  those roles and not by the current ones, or the reverse, was moved by the
  setting. A choice the page drew as made already had its request then, so it
  gets no line. Nor do the stops of a "Cannot participate" that was checked
  before, even one that has no request yet; that answer itself is kept.
- **"Cannot participate"** stops every Ministry the person is in now, also one
  the page did not list. Checked on this page, a Ministry it was to stop that is
  no longer offered, or that the setting took the person out of, is named. So is
  one whose stop the Family had asked for, when the answer is unchecked on this
  page: that request stays with Staff
  ([#3777](https://github.com/epiphany40223/parishkit/issues/3777)). A join drawn
  under a checked answer, which the page hides, gets no line.
- **A Member gone from the household**, or reported moved or deceased on
  another device, stays so. A line names them, and says which, when the page had
  changes for them. The page's own report counts over anything else.
- **A New Member** another device added stays, with their Ministries. One
  another device removed goes, unless this page changed that person, who is
  then the Family's latest word. One Staff have entered in ParishSoft is never
  proposed a second time; a line names them when the page had changes. Taking
  one off the page after Staff entered them is a change To review, as on a form
  that is not out of date. Once a refresh lists the person there is no change
  left to make, so a line says that taking them off isn't in the response.
- **A Member ParishSoft listed while the page was open** is stored as ParishSoft
  has them, since a response covers the whole household, and is named in
  `card_answers` under `unseen`, so Staff see that the Family did not answer for
  them ([#3483](https://github.com/epiphany40223/parishkit/issues/3483)). One whose
  details the Family's earlier response gives, perhaps from another device, is not:
  the values stored are that answer's. Nor is one whom the Family reported moved or
  deceased, while that report stands: it is what is stored. Once it does not, for
  example because Staff ignored it, the values are ParishSoft's and the Member is
  named. A Submit from a page that shows the Member names them no more.
- **Ministries the page did not ask about.** The response holds an answer for
  everybody who has a Ministry page now. A person who had none on the submitted
  page, because it did not have them or had them as moved or deceased, takes
  the choices the current form shows, and "Cannot participate" from the Family's
  latest response. Where that one does not itself answer for the person, No is
  stored, nobody gave it, and `card_answers` names them under `not_asked`
  ([#3490](https://github.com/epiphany40223/parishkit/issues/3490)). A Yes in an
  older response is not copied, since it would stop each current Ministry without
  anybody asking. The next form
  [shows it again](../review-pipeline/spec.md#what-the-reviewed-form-shows)
  ([#3491](https://github.com/epiphany40223/parishkit/issues/3491)).
- **All correct** over facts that are not the ones stored (the Member's details,
  the household's or the Ministries changed meanwhile) confirmed something
  else, so it is not stored and the next form asks again. Change details is
  always kept.

A record the Family left alone never makes its Submit fail. ParishSoft's newer
value is stored as it is, also an email address that is not valid or a birth
date it doesn't have. A response cannot hold a part of an address, or a blank
first or last name or gender for a Member the page showed. In place of those it
keeps what the page showed, and where that differs from ParishSoft, Staff see
both as a change To review.

A Member new in ParishSoft, whom the page did not show, is stored as ParishSoft
has them, also without a first name, last name or gender
([#3472](https://github.com/epiphany40223/parishkit/issues/3472)). The page could
not ask for it, so nothing is proposed, Staff have nothing To review, and the
next form asks for it as for any blank required field. Staff screens name such a
Member by what there is, or say "Name not recorded in ParishSoft".

The submission guard (forward migration 0256) allows that blank only where it can
see for itself that ParishSoft's value is blank, in the snapshot the response is
checked against, and that the form this Submit replaced did not list the Member.
That form is the one of the same session that ended in the same transaction.
Which form was submitted is the application's word, as it is for every response.

The result is then validated completely against the fresh baseline, as any
Submit is. A value the Family entered that is not valid is marked at its field,
and the page's form stays open. Two Submits at the same moment from two
devices are taken one after the other: both are accepted, and the one committed
last counts. From two tabs of one browser the second finds the session ended
(below).

A Submit is refused, saving nothing, only when:

- a release changed the form's schema, projection version or definition, or
  its baseline is missing, ended or for another session (`reload_required`,
  below), or the session or campaign has ended;
- the current form needs an answer the page did not ask for
  (`review_required`, with the current form). For example: Testing turned on a
  question, added the first ways to give while the page had a pledge above zero
  ([#3503](https://github.com/epiphany40223/parishkit/issues/3503)), or took
  away the only way to give the Family chose or made it need a note; a Member
  the page showed as moved or deceased is asked about again and has no gender in
  ParishSoft; or a new Member's birth date there is in the future.

On a refusal the page shows the current form and says why; the Family's unsent
changes are lost. No server draft or browser-persistent storage holds them.
These refusals are rare, and the Family fills in the form again. The
Administrator chose on 2026-12-20 to keep this simple: no page keeps refused
answers, and the warning says plainly that nothing was saved, why, and to fill
in the form again
([#3464](https://github.com/epiphany40223/parishkit/issues/3464)); the
[Family portal](../parishioner-portal/spec.md#review-and-submission) has each
message. A Submit from another tab or device is still accepted, as below.
A deploy that changes the form schema or projection version invalidates an
open baseline; after such a refusal the tab fetches a fresh authorized form
itself.

Two devices follow "last Submit wins". Two tabs of one browser share one
sign-in, so they follow it only until a Submit is accepted (Administrator,
2026-12-19; an accepted Submit still signs the browser out):

- Loading the form again in the same session (a refresh, or a duplicated tab)
  issues a new baseline and leaves the session's earlier ones open, each with
  its own pin. A Submit from either tab, the older one too, is taken as
  another device's would be: out of date only if something changed meanwhile,
  and then put onto the current form as above. Only a stale Submit replaces a
  baseline: its own, by the one it is put onto. A refused Submit leaves the
  other tabs' forms open.
- An accepted Submit ends the session
  ([Review and submission](../parishioner-portal/spec.md#review-and-submission))
  and cancels every baseline still open in it. The browser is then signed out:
  the other tab's unsent changes are not saved, and its next request (its
  Submit, or the presence check it sends about every 30 seconds while shown)
  finds the session ended and shows the ended screen. Signing in again shows
  the stored answers. So in one browser the first accepted Submit counts, not
  the last.
- Opening the form again from the invitation link or with the Family code in
  the same browser is a new sign-in: it revokes the browser's session and
  replaces its token, so the tab already open is signed out at once, before
  anything is submitted, and shows the ended screen at its next request.

So a session can hold several open baselines and pins: one for each load or
refresh of the form, and an out-of-date one a release refused. There is no cap
for each session; the session bounds them. A Submit or sign-out cancels them
all, the session ends after an hour idle or four hours at most, and the hourly
session purge cancels the open baselines of an ended session and releases
their pins.

A form whose definition has changed under it is out of date in the same way,
even when the release did not raise the projection version
([#3265](https://github.com/epiphany40223/parishkit/issues/3265)). The
definition digest covers what the form takes from the code (the telephone
library's version, the version of the comparison rules, and each field's label,
choices, limit and whether it is required) as well as the campaign's
configuration, so a release that only upgrades that library changes it. Submit
rebuilds the form's inputs from its own retained snapshot and configuration and
compares both stored digests. The projection digest includes the definition
digest, so a real change of definition moves both: Submit answers 409
`reload_required`, stores nothing, and leaves the baseline open until the
session ends. Retained inputs the new release can no longer read are out of
date too. These are the refusals a release still needs: the old form can no
longer be drawn as it was drawn, so its Submit cannot be put onto the current
form by the rule above.

A release that reads or compares values differently under an unchanged
definition must still raise a version: the comparison version, which is part of
the definition, for a comparison rule, and the projection version for anything
else. A unit test pins the projection of fixed inputs to both versions. One
digest that differs alone is a fault, either in the stored baseline or in a
release that raised neither version, and stays an internal error that stores
nothing.

A response accepted before the upgrade is not affected: its session ended with
it, so a retry gets the signed-out answer, not a reload.

Under the shared source-promotion and Family submission locks, repeat the
effective-version comparison, relevant-source comparison, complete validation,
and current session/eligibility/campaign/mode/admission checks before commit.
Use the common lock order and keep this transaction limited to local,
Family-scoped work; no provider calls or whole-corpus reload occur in Submit.
A relevant promotion or another Family session's submission racing validation
must either precede these checks or wait until commit, never slip between check
and write. Loss of access or campaign closure rejects submission and follows
the normal session/form cleanup policy, rather than exposing refreshed data.
Multiple read sessions are otherwise allowed.

Within a successful transaction, the system writes the immutable submission,
sets it effective, derives proposals/workflows, records audit events, creates an
idempotent participation-fact rebuild hint, and either inserts the confirmation-
email outbox row or, when no deliverable eligible-head address exists, records
the non-error audit action `submission_receipt_skipped` with reason
`no_deliverable_recipient`. Either all commit or none do.
Only the asynchronous materializer may validate and atomically publish a new
immutable `CampaignDailyFactSet`; submission never mutates published facts.

## ParishSoft refresh reconciliation

Snapshot promotion performs these effects transactionally:

- recompute each Family's match with the campaign's [Families rule](#campaign-families), and active Members, using shared ParishKit
  predicates;
- generate campaign identities for newly Portal-eligible Families, regardless
  of email eligibility;
- revoke access for Families that no longer match the rule without deleting
  prior history;
- restore the existing code if a Family matches the rule again;
- recompute eligible head email addresses and current deliverability after
  applying provider-suppression records;
- store ParishSoft's new value on each open proposal; one that now matches
  upstream keeps its stage, To review, Ready or To enter by hand
  ([#1890](https://github.com/epiphany40223/parishkit/issues/1890): the review pipeline's
  [rule 1](../review-pipeline/spec.md#baseline-refresh-re-evaluation); until
  then it was resolved upstream), except one queued for an update run,
  which is still resolved upstream;
- mark three-way conflicts;
- keep, unchanged, an open census change whose Member is no longer an
  active, living Member of its Family (the review pipeline's
  [rule 4](../review-pipeline/spec.md#refresh-checks)), since publication
  refuses such a Member ([review and publication](#review-and-publication));
- nothing for an open Ministry request whose requested roster state is
  now current (as of the
  [commitment period](#commitment-period) start): it keeps its stage
  (#1890; until then it was resolved);
- re-evaluate final census changes and decided Ministry requests against
  the new data, recording a refresh check for each whose outcome changed
  ([refresh checks](../review-pipeline/spec.md#refresh-checks)).

Promotion plans no mail itself. A Family that becomes active, eligible or
deliverable changes its row's planning columns, which the
[Family schedule sweep](../background-processing/spec.md#family-schedule-sweep)
sees and plans again under the
[invitation rules](../background-processing/spec.md#family-invitations-and-reminders).
An Administrator who clears a recipient refusal outside promotion
(`jobs/delivery_admin.py`) changes deliverability the same way, and the
sweep picks it up. Stable occurrence and semantic-fulfillment keys make
repeated planning harmless.

When `restore_review_required` is active, that request is durable deferred
intent only: promotion does not materialize or dispatch an ordinary invitation.
The restore release is refused while any such Family's already-due invitation
still needs a hold, so it is held, and can be decided, before normal work
admission opens.

If a reactivated Family already has a live submission, it remains a responder
and does not receive a new initial invitation. Current metrics exclude Families no longer in the campaign;
historical activity retains submissions made while eligible.

## Review and publication

The Admin review UI is field-oriented and defaults to unreviewed changes. It
supports stable sorting, filters, pagination, row selection, select-all-current-
filter, bulk approve/ignore/reset, and inline proposed-value edits. Bulk actions
must display exact affected counts and cannot operate on records outside the
current authorization/filter snapshot.

`Update ParishSoft` performs an asynchronous mandatory preflight:

1. In a short transaction, create the preflight record with the configured
   expected-organization and promoted source-version identifiers. Preflight
   does not claim the mutation lease.
2. Validate the upstream organization without cache and fetch uncached current
   contact payloads for every affected entity without holding a database lock.
   A change whose Member the promoted data no longer lists as an active,
   living Member of the change's Family (moved to another Family, inactive,
   deceased or gone) is left out of the plan: it stays open and unplanned,
   and the Member is not read for it, so a change a Family made is never
   written to a Member of another household
   ([#1738](https://github.com/epiphany40223/parishkit/issues/1738)). A
   Member with changes from two Families plans only those of the Family
   they are in now.
3. Re-evaluate each approved field against baseline/proposed/current. After
   an Administrator resolved a conflict with *Use the Family's value anyway*
   ([reports](../reports/spec.md#automatic-census-review), ADM-09.03), the
   ParishSoft value they accepted takes the baseline's place. That accepted
   base is recorded on the immutable review row with the source snapshot it
   came from, and counts only while that snapshot is still the proposal's
   comparison source and no later decision review (Back to To review or
   Ignore, which also returns the change to `conflict`) has undone it; a
   later edit keeps it. Reconciliation moves the comparison source whenever,
   and only when, ParishSoft's value changes, so the base goes stale by
   itself. An approval resting on a stale base returns to `unreviewed` while
   the change stays open (a queued change keeps it, and its plan meets a
   conflict), and a same-intent Family resubmission carries neither the base
   nor such an approval.
4. Mark already-matching fields Updated in ParishSoft: in the transaction
   that records a Production-mode plan, each approved change whose field
   row says `already_in_parishsoft` moves from `pending` or `failed` to
   `published` at the next version, its decision and values unchanged, and
   nothing is written for it. Until [#1890](https://github.com/epiphany40223/parishkit/issues/1890) (forward migration 0159,
   provisional number) it moved to `resolved_upstream`, Confirmed at once;
   now the refresh confirms it after the step, as it does every update
   ([rule 1](../review-pipeline/spec.md#baseline-refresh-re-evaluation)). A
   Testing-mode plan marks nothing. This rests on the plan's uncached read
   rather than a promoted snapshot; the plan's field row is its record, and
   the final refresh brings the snapshot level. It is also the only path that
   recognizes an Administrator's edited value already in ParishSoft, which
   reconciliation, comparing with the Family's answer, would call a
   conflict. Back to review on Census changes undoes the mark with a
   required note (#1840,
   [undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage)):
   the derived-proposal guard admits the web role's paired `reopened`
   resolution, which returns the change to `pending` with its decision
   kept; nothing is written to ParishSoft. Because it
   rests on one uncached read whose value decoding is provisional until
   the Member contact round trip is confirmed, it can happen only after
   that confirmation: the switch, which must be on before any check runs,
   is turned on only after the read is confirmed (the
   [publication guide](../../../guides/stewardship-member-requests.md#parishsoft-publication)).
   The derived-proposal guard admits it only from the worker, with the
   comparison source unchanged, for a field row with that outcome at the
   proposal's current version in a non-Testing plan created in the same
   transaction; a PostgreSQL test proves that "same transaction" check
   concretely (the plan row's `xmin` is the current transaction's id, or
   its creation time equals `transaction_timestamp()`), and that a plan
   committed earlier is refused. The confirmation then checks such a row as
   `published` (`resolved_upstream` for a plan marked before #1890) at the
   next version instead of refusing the plan.
   The worker's pre-PUT comparison (`matches_confirmed`) leaves out exactly
   the plan's `already_in_parishsoft` field rows whose proposals this check
   moved to `published` (or, before #1890, `resolved_upstream`) at the
   version after the one the row recorded; any other planned row that left the open states still
   invalidates the entity, without relying on a later step to catch it.
   This ships with a new forward migration, which replaces
   `stewardship_response_derived_guard_v1` and
   `stewardship_publication_confirmation_guard_v1` (neither SECURITY
   DEFINER) with a self-verifying DO block, under the
   [post-launch schema policy](../operations/spec.md#post-launch-schema-policy)
   ([Update ParishSoft](../reports/spec.md#update-parishsoft)).
5. If any field the API would write on an entity is a three-way conflict,
   block all writes to that entity and return it for re-review. A field
   reported *By hand* (step 6) is never evaluated, so it never blocks.
6. Build each entity's PUT body from its approved changes only: each
   approved, Automatic change with a non-blank value the recorded PUT schema
   accepts, under the provider's field name. Fields that are unchanged, not
   approved, by hand or not read are never sent, so ParishSoft keeps their
   current values. The live write test observed partial updates on both v2
   contact PUTs (`nickName` on a Member, `primaryPhone` on a Family: a field
   left out of the body was left unchanged) and, on `dateOfDeath`, `null`
   ignored and `""` refused with HTTP 400; the API is taken to be unable to
   clear any field. So a blank value (empty, or only whitespace) is
   reported *By hand* and never planned, and so is a value the recorded
   schema would refuse (a phone under ten characters, an over-long name),
   since the API would reject the PUT
   ([#528](https://github.com/epiphany40223/parishkit/issues/528),
   [#1600](https://github.com/epiphany40223/parishkit/issues/1600)). As
   defence in depth for the [handling registry](#proposed-changes), a change
   the registry no longer marks API-writable is reported *By hand* and never
   planned too, whatever its stored handling says, so a gender change is
   never planned and its read is never compared, whatever code ParishSoft
   returns ([#1603](https://github.com/epiphany40223/parishkit/issues/1603)).
   Only `approved` decisions are planned. An approved proposal that
   reconciliation already holds in `conflict` counts as a conflict until it
   is re-reviewed, and one whose field the fresh read lacks cannot be
   checked, which blocks its entity; a read that lacks only other fields
   does not. The plan also records the record expected after the PUT: the
   fresh read with the written fields applied, each under the field it is
   read back from. A Member contact read uses the request's names; the
   Family PUT's `primaryPhone` reads back as `familyHomePhone`, so Family
   fields need an explicit read-back map before any is planned.
7. Persist the plan with the recorded source version and source-payload digests,
   present counts and conflicts, and require final confirmation before
   queueing writes. The plan also records each
   planned proposal's version, which any decision or Administrator edit
   changes; confirmation requires every version unchanged and the counts
   shown equal to the plan's, and a Testing-mode plan is never confirmed.

Execution claims `SourceMutationLease` and, immediately before each entity PUT,
revalidates its fencing token, confirms the system is still in Production mode
(a switch to Testing after confirmation stops every remaining write; the
database also refuses to queue an entity's changes outside Production mode,
though no guard can refuse the PUT itself),
fetches the uncached contact record, and repeats
canonical merge/conflict evaluation against the confirmed plan digest. As it
queues the entity's changes it also confirms the current promoted data still
lists the Member, active and living, in each written change's Family (a
refresh may have promoted since the preflight); an entity none of whose
changes it has queued yet is checked before its read, so such a Member is
not read either. Any
difference invalidates that entity without writing and returns it for
confirmation; a conditional-write primitive is used when ParishSoft exposes
one. Publication then groups fields by entity and uses idempotent v2 `PUT`
operations with bounded shared retries. Each entity is verified by an uncached
read after write, which must equal the plan's expected record, so the fields
the PUT left out are checked as well as the written ones. Success marks its
fields published/resolved; failure records a sanitized error and leaves the
entity retryable without replaying successful entities. Only a failure where
the PUT may not have landed (a failed read, a refused, timed-out or
unavailable write, or a failed read back) is retried within the run. A read
back that answers with anything other than the expected record
(`verify_mismatch`) ends the entity's attempts: ParishSoft accepted the PUT
but did not apply it as planned (as it ignores `null`), so another attempt
would only send the same body again. The entity is then closed like any
other unfinished one, and its change goes back to `failed`
([#1604](https://github.com/epiphany40223/parishkit/issues/1604)). A resumed
run (a crash or retry before that closing read) sends no further PUT for an
entity that already has a `verify_mismatch` outcome: it goes straight to the
closing read. An entity's written proposals are `queued` from just before
its PUT until its outcome: `published` when verified, or, when the entity is
invalidated, back to `failed` (an attempt failed) or `pending`. Every entity a
run leaves without a published or invalidated outcome, and any left by a
crashed run once its plan's execution window has passed, is closed, so a
new preflight can plan it and it never blocks a later confirmation. One whose
changes the plan queued (its PUT may have landed) is read back first and
recorded published when ParishSoft holds the planned record; any other is
invalidated. A crash after a PUT is recovered by the next run's read, without
a second PUT. If the system switches to Testing mode or the
`parishsoft_publication` setting goes off after such a crash, the next run
refuses before any read or lease, so the crashed entity's proposals stay
`queued`. They stay that way until a run in Production mode with the setting
on (a recovery retry or an Administrator's rerun) reads them back and closes
them. This is safe: a `queued` proposal refuses every review and resolution
and no preflight plans it, so nothing can change it or plan a second write
while its PUT may have landed. Turning publication off never needs them
cleared first. After releasing the lease, a run that published at least one
entity requests one full refresh through the shared refresh request path,
as a manual refresh attributed to the Administrator who confirmed the plan,
carrying the run's correlation id and audited as following an update
(`census_publication_refresh_requested`), which coalesces with a full
refresh already waiting; it reconciles the
promoted snapshot under a new lease claim. A failed request leaves the
run's outcomes as they are and logs a WARNING, and the next scheduled
refresh catches up. Publication ships switched off;
the [publication guide](../../../guides/stewardship-member-requests.md#parishsoft-publication)
says what must happen before it is switched on.

Admins may publish during or after an active campaign. There is no choice of
a subset: each check takes every Ready to update change, but for those that
[checking ParishSoft](../reports/spec.md#checking-parishsoft) leaves out. They
need not finish review in one session. Later Family submissions supersede
unpublished proposals as appropriate but never rewrite publication history.

Only an Administrator publishes. Staff and Administrators record the
per-change decisions on the worklist
([Automatic census review](../reports/spec.md#automatic-census-review)). Only changes the
[handling registry](#proposed-changes) marks API-writable are ever written;
staff enter every other census change by hand from the
[Census changes](../reports/spec.md#pending-census-changes) worklist, and
these too while [updating is switched off](../reports/spec.md#updating-switched-off).
Pledges and share methods have no proposed changes: they reach ParishSoft
through the
[Financial stewardship detail](../reports/spec.md#financial-stewardship-detail)
report, and Ministry rosters through the
[Ministry follow-up](../admin-portal/spec.md#follow-up-workflows) requests.
Family home and mailing addresses are not written: no read returns the
mailing address, and the one it returns, the primary address, is always the
Home address
([Family addresses](../review-pipeline/spec.md#family-addresses)), so
publication could not confirm a mailing write; they are worked by
hand. Every entity written records an audit event naming the fields, never
their values: the event's subject is the attempt's outcome row, whose
immutable plan rows name the fields. In Testing mode publication stops after preflight and writes
nothing. Before the first real write, a human-run smoke tool (outside CI,
reading credentials at runtime) writes one chosen test Member and reads it
back, and before the first Family address write it does the same for one
chosen test Family's address (the Family contact PUT); CI uses only
recorded request fixtures.

Publication and the refresh after it never touch Family codes or links: no
publish, refresh or email change revokes, rotates, reissues or re-sends a
Family's code or link. A changed email changes only where later mail goes.

## Retention and deletion

Live submissions, protected and policy-anchor normalized snapshot history,
lightweight source manifests, workflow history, email metadata/content, and
audit events are retained indefinitely by default. Unprotected redundant source
corpora follow the compaction policy in
[Source snapshot](#source-snapshot). Operational HTTP caches, export files
and their saved captures, and transient task payloads have bounded cleanup
policies defined by operations (for exports,
[point-in-time exports](../operations/spec.md#point-in-time-exports)).

The two exceptions are:

- test responses, every record made from one
  ([Testing records deleted at go-live](#testing-records-deleted-at-go-live)),
  Testing [Family engagement](#family-engagement) rows and
  their sensitive audit payloads are deleted in bounded batches during the
  gated Production-transition cleanup phase; and
- `testing_override` outbox rows and sensitive delivery audit payloads are
  deleted during that cleanup together with their Testing-only
  ScheduleOccurrence and ScheduleFulfillment rows after producing the non-
  sensitive aggregate defined by the
  [Admin readiness workflow](../admin-portal/spec.md#production-transition);
  `operational` rows are retained under normal policy even when created while
  the global mode was Testing.

There is no campaign purge: an installation runs one campaign and is taken
down after its archive workbook is downloaded
([One campaign per installation](../spec.md#one-campaign-per-installation)).

Imported past-campaign records (the aggregates of each archive workbook and,
optionally, the identifiers the renewal figure needs) are parish records,
kept until an Administrator removes the
year; removal keeps a non-sensitive tombstone (see
[campaign history](../campaign-history/spec.md#what-is-stored)).

No foreign-key cascade may accidentally remove shared parish/integration
configuration, another campaign, current Portal users, or backup metadata.

### Testing records deleted at go-live

In Testing, staff review Testing answers as they would live ones
([which, and when](../review-pipeline/spec.md#testing-answers-on-a-worklist),
[#3151](https://github.com/epiphany40223/parishkit/issues/3151)). Every
record a review, follow-up or ParishSoft update could make from a Testing
answer is therefore Testing detail, and the go-live cleanup inventories and
deletes it with the answer it came from, so nothing made in Testing
reaches Production. It is selected through what it was made from:

- **From a Testing submission:** its census changes and Ministry requests
  (as before), its pledge reviews and their refresh checks, its pledge
  open checks, its Limitations reviews, and its Additional information item
  with that item's follow-up history.
- **From a Testing census change:** its reviews and resolutions, an added
  Member's ParishSoft link, a refresh's checks, the fields of a ParishSoft
  update plan that name it, and a parish-added change made in its place.
- **From a Testing Ministry request:** its follow-up history, roster entries
  and a refresh's checks, and a Ministry request added in its place.
- **Records with no answer of their own:** a parish-added census change
  (and its later steps) is Testing while its Family has no live submission,
  because SQL admits a live one only beside a live submission; a ParishSoft
  update plan made in Testing mode (it records the mode and is never
  confirmed) goes with its entities and fields; and a review wizard run of
  the campaign goes too, since only a Testing draft is ever cleaned up and a
  draft has no live answer to start one on.

A live record never hangs off a Testing one, so the selection never reaches
a live, operational or other-campaign row. The cleanup deletes each record
before what it was made from. These records are append-only: only the
cleanup worker's checkpoint may delete one, and only a record its batch
planned from this inventory; every other delete is refused as before.
Python's inventory and SQL's (`stewardship_cleanup_inventory_v1`) are the
same selection, compared exactly when the manifest is sealed. Cleanup
completes only when SQL's selection is empty, and Confirm Production asks
again whether a Testing answer or any record made from one is left
([Go live page](../admin-portal/spec.md#go-live-page)), so one made after
cleanup refuses Production until a new go-live deletes it. None should be:
every review guard, the refresh checks' guard and the review run's refuse a
Testing record while the go-live gate is closed, under the work order Start
go-live takes, and a ParishSoft refresh promoted beside the cleanup skips
the Testing answers.

A report email counts its rehearsal's answers in Testing
([Testing figures](../report-emails/spec.md#testing-figures)). Its figures
are stored nowhere but in the send's snapshot, which the cleanup has always
deleted with its recipients, and in the email a Send a test to me kept
(`ReportEmailTest`, whose `mode` says it was made in Testing), which it
deletes too (frozen migration 0236). The final check asks for both. Start
go-live waits for a test still being made, as for any unfinished Testing
mail, and a new test or Send now is refused from then until go-live finishes
or is stopped ([Send a test to me](../report-emails/spec.md#send-a-test-to-me)),
so none is made after the inventory is sealed.

A Ministry leader email made in Testing is kept, as before. Its
`LeaderEmailRequest` records its campaign and its mode, though its message
names no campaign, so it could be told apart; it is kept because it holds
only how many requests each Ministry had, never who made them, and because
Sent mail and the user's timeline are the record of what was sent, where it
is marked Testing. In Production the Users page's
[Last emailed](../admin-portal/spec.md#email-ministry-leaders) does not count
it.

An export made from Testing answers is found by the rehearsal its
parameters name
([Testing answers in an export](../reports/spec.md#testing-answers-in-an-export)),
whatever its download window
([point-in-time exports](../operations/spec.md#point-in-time-exports)), and
is one cleanup category, its request
(frozen migration 0237). Deleting the request deletes in the same step its
attempts, its file's receipt, its download grants and their uses, its
cancellation, its discard record and its capture (a capture two requests
share goes with the last). They are one unit rather than a category each
because a download can still add a grant, and the discard of an ended export
its record, after the inventory is sealed. The worker removes the files
first (`campaigns/cleanup_tasks.py`), so no file outlives its record; a file
it cannot remove stops the cleanup, which is tried again like a failed
batch.

Start go-live never waits for an export still being made, since one might
never finish: a requester who lost access is refused at every try, and an
ended rehearsal's export can't be cancelled on its own page. It cancels
each in its own transaction, as the export's Cancel does and with the same
audit entry, and exports are held from then on. The cleanup ends the
waiting ones' tasks before it removes a file or deletes a record. One being
rendered at that moment finds the cancellation at its next step and
publishes nothing; the cleanup is tried again until it has, which its
five-minute [read guard](#campaign-read-guards) (or its
lease, if its worker died) bounds. Start waits only for an ended export's
file being removed ("Wait a few minutes: the file of an ended Testing export
is being deleted.", with a link to Background work), which always ends by
itself.

The final check asks for the requests, and for a capture left without one.
The export's task runs stay, as every task's do: they name no Family and no
answer. This replaced letting such a file end with its download window. An
export of live answers made while the site was in Testing is not selected.
