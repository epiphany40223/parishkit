# Data and reconciliation tasks

[Task index](README.md) · [Implementation plan](../../plans/stewardship/data.md) ·
[Normative specification](../../specs/stewardship/data/spec.md) · [Milestones](milestones.md)

Each task maps to the same numbered item in its linked work package. Read that
item in full: the short label below does not replace its requirements or tests.
Follow the [execution and completion rules](README.md#execution-and-completion).

Apply the [current migration policy](../../plans/stewardship/data.md#migration-policy)
to remaining work. References to legacy upgrade or migration reversal below are
historical evidence, not a requirement to retain obsolete compatibility tests.

## DAT-01: Storage conventions and base records

Scope and dependencies: [DAT-01 work package](../../plans/stewardship/data.md#dat-01-storage-conventions-and-base-records).

- [x] DAT-01.01 — Implement durable record and ownership conventions.
- [x] DAT-01.02 — Implement configuration, parish, and secret-request records.
- [x] DAT-01.03 — Enforce YAML-version, singleton, and installer constraints.
- [x] DAT-01.04 — Configure durable sessions and audit correlation.
- [x] DAT-01.05 — Implement TaskRun claims, retry-chain constraints, and attempt history.
- [x] DAT-01.06 — Test base constraints, recovery, and privacy.

Evidence: Phase 1 storage increment, September 8, 2026. `storage.py` defines
UUID/UTC/actor/correlation records, row-lock plus expected-version mutation,
and immutable ORM helpers. The parish-owned AuditEvent envelope has a reversible
PostgreSQL append-only trigger and soft UUID subject/actor references, so session
deletion cannot cascade into history. PortalSession is expiring metadata over
Django's database-backed sessions, not a new authentication implementation.
It retains no raw credential in audit; ARC-04 owns login, revocation, cleanup,
and security policy, while ARC-07 owns validated event-specific payloads.

Storage verification covers UTC/queryset validation, SQL constraints/raw mutation
denial, session reconnect
durability, migration reversal/reapplication, transactional rollback, and two
independent concurrent connections with exactly one successful version update.
See the [database test guide](../../guides/stewardship-database-tests.md) for
repeatable commands and CI isolation. DAT-01.05 is delivered by the seventh increment;
DAT-01.01's explicit ownership integration is delivered by the sixth increment
below; the original storage increment had deployment-level ownership only.
DAT-01.06 is partial pending their constraints/recovery/privacy scenarios.
DAT-01.04's PostgreSQL-backed session configuration is delivered and verified
solely in the disposable database test profile. Non-test PostgreSQL connection
and startup integration remain ARC-02/OPS-04 prerequisites; production still
refuses startup. Review-specific test counts and CI evidence are tracked in the
[Phase 1 milestone](milestones.md#phase-1-secure-foundation).

Second increment: DAT-01.02/.03 preparation portions now include immutable
AppliedConfigurationVersion, Parish, and AppliedIntegration records, strict
non-secret schema validation, atomic/idempotent PostgreSQL preparation,
singleton-root constraints, and exact stored-projection verification. The
[preparation boundary guide](../../guides/stewardship-configuration-preparation.md)
defines the supported subset and integration handoff. At that checkpoint,
DAT-01.01/.02/.03/.06 remained incomplete: active-version/runtime state, request idempotency/status,
operator recovery, secret replacement, complete materializer/installer effects,
and historical audit ownership integration are not implemented by preparation.
Schema constraints, rollback, migration reversal, mismatches, reconnect
durability, and independent-connection preparation races are verified in the
PostgreSQL suite; review-specific results belong to the milestone evidence.

Third increment: immutable configuration request intents now bind actor-scoped
keys to canonical patch/base fingerprints and fixed candidate identities.
Versioned patch builders preserve retry semantics; append-only intake/cancellation
checkpoints and safe audits commit together under PostgreSQL guards. Tests cover
retries, independent-connection races, rollback, status ownership, and raw-SQL
constraints. See the [intake integration boundary](../../guides/stewardship-configuration-requests.md).
DAT-01.02/.03 remain partial: current-Admin/CSRF admission, installer activation/
failure checkpoints, active/runtime state, secret requests, operator recovery,
and applied-version status effects are not implemented by this storage increment.

Fourth increment: internal activation adds the singleton Testing runtime,
protected active pointer, immutable activation ledger, complete ordinary request
checkpoints, historical applied receipts/affected values, and the PostgreSQL
Materializer. See the [activation boundary](../../guides/stewardship-configuration-activation.md).
DAT-01.02/.03/.06 remain partial pending secret requests, full runtime mode/
campaign/restore state, offline recovery, authorization/service integration,
credential evidence, and remaining recovery/privacy verification. This does not
enable production or release Gate 1.

Fifth increment: secret-request storage adds immutable intent bindings,
target reservation, actor-scoped receipts, expiry/cancellation, append-only
checkpoints and audit, and retryable external-staging cleanup acknowledgement.
See the [secret-request storage boundary](../../guides/stewardship-secret-requests.md).
The payload store, sealing and installer identity are not implemented or exposed;
installation/consumer acknowledgement and the remaining DAT-01 work remain open.

Sixth increment: DAT-01.01 now integrates explicit Parish audit ownership with
immutable configuration profiles, retaining deployment ownership for pre-upgrade
history and context-free pre-bootstrap events. Database insertion guards cover
all current emitters, reject conflicting attribution, and preserve plain campaign
UUIDs without deletion cascades. See the
[ownership boundary](../../guides/stewardship-audit-ownership.md).
PostgreSQL tests cover profile changes, concurrent activation, legacy upgrade,
refused populated downgrade, raw writes and rollback. DAT-01.02/.03/.05/.06 remain
open for their remaining work; this does not enable the future ARC-07 payload
services, production startup, or Gate 1. TaskRun chains are the next ready task.

Seventh increment: DAT-01.05 adds self-rooted logical task operations, optional
execution keys, protected retry parents and deduplicated retry commands, live
lease/heartbeat/fencing metadata, per-attempt monotonic progress and immutable per-version
attempt/transition evidence. PostgreSQL guards enforce canonical state edges,
terminality, chain uniqueness, immutable intent and atomic history/audit writes.
Internal transaction primitives require explicit domain admission callbacks;
they expose no operational queue, worker or provider action. See the
[storage boundary](../../guides/stewardship-taskrun-storage.md).
Tests cover raw writes, genuine expiry, stale owners, independent-connection
claim/retry races, rollback, privacy and migrations. BG-01 still owns actual
scheduling, service identity/admission, task-specific phases/retry budgets and
reconciliation. DAT-01.02/.03/.06 retain their remaining integration work.

The Phase 1A policy batch adds tagged operator-recovery requests, an additive
manual Admin patch format, bound operation replay, and the ordinary installer
checkpoint protocol without impersonating a portal actor. Activation atomically
revokes administration-session metadata and records revocation/audit/security
intents. The [foundation boundary](../../guides/stewardship-authorization-foundation.md)
identifies the still-required OPS-04 offline interlock/command, ARC-04 pending
OAuth revocation and session enforcement, notification delivery, and remaining
runtime/secret integration. DAT-01.02/.03/.06 therefore remain partial.

Phase 1A completion batch: the remaining campaign/mode runtime schema, durable
transition effects and exceptional configuration recovery are implemented. All
Phase 1A portions of DAT-01 are now present and tested; these mixed-phase task
checkboxes remain open only for ARC-04/ARC-06 session/secret consumer enforcement
and ARC-02/OPS-04 operational installation/startup. They do not block Phase 1B.
See the [completion evidence and integration contracts](../../guides/stewardship-phase-1a-completion.md).

Phase 1C integration completes DAT-01's remaining foundation contracts: durable
operational SQL sessions, guarded authority installation/recovery, actual isolated
credential queues, private staging/consumer evidence and coherent startup. Forward
guards and real restricted-login tests cover invoker privileges, sealed-intake
admission, downgrade search-path preservation and empty bootstrap isolation.
Full lineage/projection verification now loads bounded document batches before
writer admission. Product wizard fields, provider validation and operational
backup/restore remain their later owners, not missing DAT-01 records. See the
[runtime guide](../../guides/stewardship-runtime.md) and
[integrated review evidence](../../guides/stewardship-phase-1c-reviews.md).

## DAT-02: Campaign lifecycle and schedule schema

Scope and dependencies: [DAT-02 work package](../../plans/stewardship/data.md#dat-02-campaign-lifecycle-and-schedule-schema).

- [x] DAT-02.01 — Implement Campaign structure and immutable timezone snapshot.
- [x] DAT-02.02 — Enforce campaign constraints, read guards, and bounded download admission.
- [x] DAT-02.03 — Implement lifecycle records and durable activation catch-up demands.
- [x] DAT-02.04 — Implement schedules, fulfillment, holds, and post-close resolutions.
- [x] DAT-02.05 — Test campaign and schedule transition races.

Evidence: September 10, 2026 campaign batch adds immutable v3 CampaignConfiguration
and ScheduleRevision projections, module-dependent validation, periods/mappings,
share/content references, resolved boundaries and atomic Testing draft activation.
Historical schemas and additive recovery remain supported. Tests cover competing
requests, rollback, raw-write denial, timezone independence, removal history and
migrations. See the [integration boundary](../../guides/stewardship-campaign-foundation.md).
The completion batch now supplies live structural/lifecycle state, pinned
response-lifetime reads, deployment-wide download capacity, ordered boundaries,
fenced catch-up checkpoints/failures, schedule history/fulfillment, restore holds
and exact post-close coverage. PostgreSQL regressions exercise every lifecycle
race named in DAT-02.05, raw-write denial, replay, rollback and migration reversal.
See [validation and review evidence](../../guides/stewardship-phase-1a-completion.md#validation-and-reviews).
Storage task completion does not expose operational endpoints: DAT-04/06/07,
BG-01/02/04, ADM-05/06, OPS-04/06 and DAT-09/BG-11 retain the linked concrete
credential, submission/outbox, readiness, restore and purge integration.

## DAT-03: Versioned ParishSoft source corpus

Scope and dependencies: [DAT-03 work package](../../plans/stewardship/data.md#dat-03-versioned-parishsoft-source-corpus).

- [x] DAT-03.01 — Implement normalized source snapshot records.
- [x] DAT-03.02 — Implement immutable payload digests and deduplication.
- [x] DAT-03.03 — Implement atomic source promotion and current indexes.
- [x] DAT-03.04 — Implement fenced SourceMutationLease.
- [x] DAT-03.05 — Implement compaction metadata and retention anchors.
- [x] DAT-03.06 — Implement daily facts, rebuild-demand constraints, and compaction guards.
- [x] DAT-03.07 — Test staging, promotion, facts, references, and compaction.

Evidence: the [Phase 2 internal checkpoints](../../guides/stewardship-phase-2.md)
implement typed immutable payload/membership tables, SQL-verified digests and
relationships, atomic current-pointer promotion, task/source fencing and
protected retention primitives. All 63 source PostgreSQL tests and 44 pure
source tests pass, including migration reversal and both pin/compaction race
orders; the final audit integration repeat passes 34 PostgreSQL cases. The
latest baseline passes 2,788 tests. Daily-fact storage adds 38 PostgreSQL tests
for complete immutable graphs, exact inputs, demand/recovery fencing, source
input protection, compaction and both late-pin race orders. The final combined
source, fact and TaskRun regression pass covers 165 cases; pure fact/lease input
validation passes 47 cases. DAT-03 is complete for its storage scope.
BG-05 owns provider completeness/threshold checks and actual refresh;
DAT-04/DAT-05 retain concrete Family/chair promotion integration. Later retained
parents must register their input pins through the tested shared guard. No
runtime refresh, destructive job scheduling, or later-phase report capability
is enabled by this storage checkpoint.

## DAT-04: Family campaign identity and credentials

Scope and dependencies: [DAT-04 work package](../../plans/stewardship/data.md#dat-04-family-campaign-identity-and-credentials).

- [ ] DAT-04.01 — Implement FamilyCampaign state and first-eligibility provenance.
- [ ] DAT-04.02 — Enforce code-fingerprint and token-digest uniqueness.
- [ ] DAT-04.03 — Implement atomic Family population and reconciliation.
- [ ] DAT-04.04 — Implement token generations, credential epochs, reservation records, and cleanup.
- [ ] DAT-04.05 — Test generation, rotation, and reactivation races.

Evidence: Phase 1B implements Family identities and eligibility/cohort provenance,
stable encrypted manual codes, versioned MAC lookup/collision constraints,
population reconciliation, sealed token generations, rehearsal epochs/reservations
and isolated sessions. Phase 2 now connects normalized promoted source data to
the Family allocator in the same transaction, with explicit suppression inputs,
stable reactivation codes, rollback and rotation-contention tests. The complete
BG-05 runtime promotion handler and initial configured-marker transaction now
consume that allocator. Submission/mail-state pointers remain with DAT-06/DAT-07;
do not fabricate those later tables. Additional
credential lifecycle/reactivation and retirement cases now pass; invitation
evaluation and backup-catalog integration retain their named later owners. See
[Phase 1B evidence](../../guides/stewardship-phase-1b.md); the mixed-phase tasks stay
unchecked rather than claiming completion of later consumers. The source-owned
Family effect is recorded in [Phase 2 evidence](../../guides/stewardship-phase-2.md).

## DAT-05: Portal users and authorization policy records

Scope and dependencies: [DAT-05 work package](../../plans/stewardship/data.md#dat-05-portal-users-and-authorization-policy-records).

- [ ] DAT-05.01 — Implement portal users, login rules, and assignments.
- [x] DAT-05.02 — Materialize policy from applied YAML versions.
- [x] DAT-05.03 — Enforce rule precedence and last-Administrator guards.
- [ ] DAT-05.04 — Implement Ministry activity policy, provenance-aware chair seeds, and runtime suspension overlays.
- [x] DAT-05.05 — Index login and Ministry authorization queries.
- [ ] DAT-05.06 — Test policy activation, source transitions, and idempotent autosave races.

Phase 2 Ministry activity storage is implemented: v4 YAML/patch and recovery
formats, exact immutable PostgreSQL projections, retained tenant/DUID/record-ID
bindings, current-catalog activity selection and narrow runtime grants. The
source suggestion calculator groups exact Member relationships and flags shared
email ambiguity without granting access. Exact retained Member selections,
source-promotion/configuration reconciliation receipts, suspension overlays and
durable review episodes now have owning services and PostgreSQL guards. Activity
activation uses the restricted installer and the same source predicate; missing
source still holds seeded activity edits. The Admin Ministry activity screen and
complete refresh-worker wiring now consume these services. The Admin-confirmed
seed creator/autosave workflow remains with ADM-07 in Phase 5; Family submission
enforcement remains with Phase 3.
See the [Phase 2 checkpoint](../../guides/stewardship-phase-2.md).

Evidence: The Phase 1A policy batch adds immutable normalized rule/grant/
assignment projections, explicit provenance, verified identity metadata, runtime
overlays, lookup indexes, strict v2 schema/patch dispatch, last-Admin protection
and immediate exact-address/hosted-domain decisions. High-impact activation
commits security-notification intent and denial-namespace evidence atomically.
See the [foundation boundary](../../guides/stewardship-authorization-foundation.md).
DAT-05.01/.04/.06 remain partial for the Admin-confirmed seed creator, user-rule
UI and end-to-end autosave/source races owned by ADM-07, not missing Phase 2
activity editing or refresh integration.
Phase 1B supplies actual login/audit/session enforcement; Phase 2 supplies the
source-backed reconciliation services described above.
The Phase 1A policy-schema portion is complete; these mixed-phase checkboxes
do not represent additional Phase 1A PRs.

## DAT-06: Immutable submissions and proposal overlay

Scope and dependencies: [DAT-06 work package](../../plans/stewardship/data.md#dat-06-immutable-submissions-and-proposal-overlay).

- [x] DAT-06.01 — Implement immutable complete submission versions.
- [x] DAT-06.02 — Persist submission baselines, cutoffs, and provenance.
- [x] DAT-06.03 — Implement atomic validation and final submission.
- [x] DAT-06.04 — Implement proposal states, writability, and supersession.
- [x] DAT-06.05 — Test response variants, stale writes, and rollback.

Evidence: In progress in the
[Phase 3A implementation record](../../guides/stewardship-phase-3a.md).
Typed comparisons/capabilities, source-backed answer-free baselines, immutable
final responses, proposal supersession, and atomic local effects are implemented
for the minimal census schema. Tests include exact web/source-worker grants,
two-session stale review and late-owner rollback. Remaining enabled-module
schemas and the review gate keep this mixed-phase package open.

The [financial-response increment](../../guides/stewardship-financial-responses.md)
extends that owner to complete financial answers and annual pledge scalars,
with Family/fund/period-scoped inputs, independent SQL module enforcement,
test/live replacement, relevant-source refresh and late-failure rollback tests.
Integrated Gate 2 acceptance and later publication/review consumers remain
open; this evidence does not mark the entire package complete.

Completion: the [integrated Family acceptance](../../guides/stewardship-family-acceptance.md)
now completes DAT-06's storage/service/test scope for all modules, terminal and
proposed Members, independent derived-work completeness, exact follow-up chains,
no-op/late failures and source/baseline races. Five successful dual-source rounds
and full 2,536-case PostgreSQL coverage validate the current owners. The earlier
open checkpoints above are superseded for DAT-06; Admin review/publication UI and
external writes remain their separate DAT-09/Phase 6 consumers.

## DAT-07: Follow-up, content, templates, jobs, and audit

Scope and dependencies: [DAT-07 work package](../../plans/stewardship/data.md#dat-07-follow-up-content-templates-jobs-and-audit).

- [ ] DAT-07.01 — Implement follow-up, Ministry, content, and template records.
- [ ] DAT-07.02 — Implement outbox, audit, logs, and semantic uniqueness.
- [ ] DAT-07.03 — Implement transition, hold, export, and publication records.
- [ ] DAT-07.04 — Enforce append-only history and terminal secret scrubbing.
- [ ] DAT-07.05 — Test corrections, terminal states, and audit privacy.

Current Staff-note evidence: the [additional-information increment](../../guides/stewardship-additional-followup.md)
adds immutable note/workflow revisions, database-owned completion attribution,
replay uniqueness, paired projection/audit enforcement and narrow web grants.
Its fresh-baseline audit, focused tests and three dual-source rounds pass;
protected delivery remains open.
Other follow-up and later-phase consumers keep DAT-07 unchecked.

Evidence: The [Phase 3A record](../../guides/stewardship-phase-3a.md) implements
live additional-information replacement/withdrawal, immutable confirmation
intent stubs, response audit, and bounded invalidated-Testing detail cleanup.
The [Ministry increment](../../guides/stewardship-ministry-responses.md) adds
response-derived requests, visible-choice supersession/withdrawal, hidden
history, fenced roster resolution and exact-role SQL constraints. Staff
assignment/contact editing, Staff note versions, real delivery/outbox and later-phase
transition/export/publication owners remain incomplete; the package stays open.

The integrated acceptance additionally proves complete follow-up derivation,
exact supersession/replacement chains and rejection of attempted live question
hiding. This closes its Phase 3 submission/follow-up slice, not the remaining
records and consumers above.

Phase 4's [delivery journal slice](../../guides/stewardship-delivery-journal.md)
implements the outbox, render/hold and Production-transition/checkpoint records,
guarded replay/recovery, append-only history and terminal secret scrubbing.
Three successful dual-source review/fix rounds and all 200 final focused
PostgreSQL/schema regressions pass; the
[review ledger](../../guides/stewardship-delivery-reviews.md#third-correction-review)
retains endpoints, rejected/deferred findings and full earlier-head coverage.
Final-head CI and protected delivery subsequently passed in PR #31; see its
[merge evidence](../../guides/stewardship-delivery-reviews.md#protected-delivery).
OperationalLog's shared schema already exists; later event/report integration,
compiled cleanup/dispatch owners, Staff follow-up and export/publication scope
remain incomplete, so DAT-07.01–.05 are not marked wholly complete.

## DAT-08: Merge and source reconciliation services

Scope and dependencies: [DAT-08 work package](../../plans/stewardship/data.md#dat-08-merge-and-source-reconciliation-services).

- [x] DAT-08.01 — Implement effective source/Family/Admin value merging.
- [x] DAT-08.02 — Classify every merge and upstream catch-up outcome.
- [x] DAT-08.03 — Preserve Family-submitted provenance through Admin edits.
- [x] DAT-08.04 — Reconcile source promotions into derived workflows.
- [x] DAT-08.05 — Test all merge branches and downstream effects.

Evidence: In progress in the
[Phase 3A implementation record](../../guides/stewardship-phase-3a.md).
The pure three-way merge has 32 passing branch/provenance/typed-comparison
tests. The census slice also integrates source promotion, caught-up/conflicting
proposals, source pins and effective revisit under actual restricted roles.
The [Ministry increment](../../guides/stewardship-ministry-responses.md) implements
current-roster catch-up and retained hidden requests without provider writes.
Financial and publication workflow integrations remain incomplete;
the package stays open pending those phases and integrated review.

Completion: financial and integrated Family acceptance now complete the merge
service and its branch/provenance/promotion tests. G2-I2/I3/I4 review current
source fencing, effective overlays, terminal/proposed/hidden Ministry intent and
Admin-resolved values. The current 2,536-case database run passes. This closes
DAT-08's merge service, not the later UI/provider operations that create Admin
publication outcomes; the earlier open checkpoint is superseded for this scope.

## DAT-09: Publication, retention, and purge schema behavior

Scope and dependencies: [DAT-09 work package](../../plans/stewardship/data.md#dat-09-publication-retention-and-purge-schema-behavior).

- [ ] DAT-09.01 — Implement immutable publication plans and entity outcomes.
- [ ] DAT-09.02 — Implement purge requests, backup/recovery evidence, gates, and checkpoints. (Retired: one campaign per installation, #145.)
- [ ] DAT-09.03 — Implement source, Testing, and campaign retention services.
- [ ] DAT-09.04 — Test publication/purge races, fencing, and recovery.

Evidence: Not started.
