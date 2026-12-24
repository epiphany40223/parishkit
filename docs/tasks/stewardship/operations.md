# Operations and quality tasks

[Task index](README.md) · [Implementation plan](../../plans/stewardship/operations.md) ·
[Normative specification](../../specs/stewardship/operations/spec.md) · [Milestones](milestones.md)

Each task maps to the same numbered item in its linked work package. Read that
item in full: the short label below does not replace its requirements or tests.
Follow the [execution and completion rules](README.md#execution-and-completion).

## OPS-01: Development and production Compose topology

Scope and dependencies: [OPS-01 work package](../../plans/stewardship/operations.md#ops-01-development-and-production-compose-topology).

- [x] OPS-01.01 — Create development and production Compose definitions.
- [ ] OPS-01.02 — Build one non-root image with explicit service commands.
- [x] OPS-01.03 — Implement cross-platform bind-mounted development reload.
- [x] OPS-01.04 — Restrict service ports to the intended networks.
- [x] OPS-01.05 — Test and document Compose startup.

Evidence: Phase 0 Compose scaffold commit `72f31f3` on
`pr/stewardship-implementation`. See the
[Compose guide](../../development/stewardship-compose.md),
[`deploy/stewardship`](../../../deploy/stewardship/),
[`test_services.py`](../../../tests/stewardship/test_services.py), and
[`test_compose.py`](../../../tests/stewardship/test_compose.py).
The counts below describe that historical implementation run. Subsequent
corrections and current host/image/Compose validation are recorded in the
[M0 review evidence](milestones.md#phase-0-skeleton).
September 7, 2026: application image built on macOS/arm64 with Docker 29.7.2 and
Compose 5.3.1. Host and in-image baseline each passed 570 tests (3 explicitly
opt-in Docker checks skipped). The separately enabled Compose suite passed
5 tests, including both rendered overlays, real source reload, localhost/internal
route checks, no token-bearing access logs, non-root web execution, synthetic
PostgreSQL/Valkey persistence across replacement, production startup refusal,
and graceful web stop/restart. Ruff and Markdown checks passed. Both architecture
manifests are pinned; native Windows/Linux-host and amd64 execution are not yet
claimed and will receive CI/runtime evidence in OPS-09.

OPS-01.02 is partial: one non-root image provides the working development web
entry point, init/signal handling, read-only root, and local liveness probe.
Reserved worker/installer/operator identities have no credential/data mounts
and explicitly refuse startup; they do not pretend to process work or pass
health checks. Their concrete commands/mounts/readiness arrive with the owning
ARC-06, background, and OPS-02/04 packages. Production remains fail-closed.
OPS-02 still owns CLI/YAML-to-Compose path integration, full provisioning, and
mount/queue isolation. No review gate, deployment, or release is claimed.

The Phase 4 [service/queue handoff](../../guides/stewardship-delivery-pause.md#phase-4-service-and-milestone-handoff)
supersedes the historical reserved-worker status: worker, scheduler and mail
commands now have actual registry, SQL and container integration evidence.
OPS-01.02 stays open for remaining later-phase/offline commands. Existing OPS-02
isolation is rechecked without broadening mounts or sharing provider credentials.

Under the [v1 launch scope](../../plans/stewardship/v1-launch.md), the
[release image increment](../../guides/stewardship-release-image.md) publishes
the single-architecture application image from a release tag, adds the
`retarget-image` upgrade command for a provisioned deployment and removes the
checked-in production overlay whose commands could never start; production
Compose is the provisioner's rendered topology only. The
[deployment runbook](../../guides/stewardship-deployment-runbook.md) orders
the first installation and the upgrade from those commands. OPS-01.02 stays
open for the offline commands later phases still need.

## OPS-02: Durable runtime paths and least-privilege secrets

Scope and dependencies: [OPS-02 work package](../../plans/stewardship/operations.md#ops-02-durable-runtime-paths-and-least-privilege-secrets).

- [x] OPS-02.01 — Configure durable runtime paths and overrides.
- [x] OPS-02.02 — Isolate online and offline-bootstrap configuration/credential mounts.
- [x] OPS-02.03 — Enforce secret and service-mount boundaries.
- [x] OPS-02.04 — Configure safe temporary storage and file permissions.
- [x] OPS-02.05 — Test topology, identity, isolation, and durable replacement.

Current evidence: [Phase 1C runtime](../../guides/stewardship-runtime.md) and
[review ledger](../../guides/stewardship-phase-1c-reviews.md). Real native-volume
provisioning, exact individual mounts, restricted SQL identities, independent
overrides, ownership, path/symlink refusal, shared/exclusive startup leases and
durability across consumer/proxy replacement pass the 48-check container suite.
Linux containers run on Docker Desktop; native Linux-host CI is still required
at PR handoff, and native Windows execution is not claimed. Reserved later
services remain denied until their owners land. No production approval is implied.

Phase 1C completes the legacy-emitter prerequisite identified by the
[audit-ownership review](milestones.md#audit-ownership-increment).
Forward migration `0033_trusted_trigger_paths` pins eleven named legacy
checkpoint/activation/secret emitters. Temporary-shadow/inventory tests and the
existing PostgreSQL integration suite verify their real effects. The generic
mutable/immutable guards do not access application relations; their only
unqualified call is PostgreSQL's built-in statement clock. Runtime roles cannot
create schemas or temporary objects. This is not a claim that migration 0033
changes those generic guards. Runtime grants and OPS-02 implementation are
complete; final review/CI and human Gate 1 release remain separate requirements.

## OPS-03: Production ingress, TLS, and network security

Scope and dependencies: [OPS-03 work package](../../plans/stewardship/operations.md#ops-03-production-ingress-tls-and-network-security).

- [x] OPS-03.01 — Configure persistent Caddy TLS, trusted forwarding, and ingress hardening prerequisites.
- [x] OPS-03.02 — Redact credentials from access logs.
- [x] OPS-03.03 — Deny internal health and metrics paths at public ingress.
- [x] OPS-03.04 — Document DNS, firewall, OAuth, and certificate recovery.
- [x] OPS-03.05 — Validate Caddy hardening, writable-state limits, and network/route boundaries before enabling ingress.

Current evidence: the [operator guide](../../guides/stewardship-runtime.md) and
real production-shaped Compose regression cover standard-port HTTPS redirects,
forged forwarding-header normalization, private-route denial, redacted successful
and failed proxy logs, non-root/restricted-capability execution, writable-state
limits, certificate persistence and backend-network denial. Tests use a local CA,
not real ACME issuance. Native Linux Compose CI passes at `243782d` in
[run 34599854275](https://github.com/epiphany40223/parishkit/actions/runs/34599854275),
closing OPS-03.05's technical validation. Human Gate 1/merge approval remains
separate; production deployment/issuance is not authorized.

## OPS-04: Bootstrap, migrations, startup, and upgrades

Scope and dependencies: [OPS-04 work package](../../plans/stewardship/operations.md#ops-04-bootstrap-migrations-startup-and-upgrades).

- [x] OPS-04.01 — Integrate bootstrap, offline Admin recovery, startup exclusion, health, and budget validation.
- [x] OPS-04.02 — Run migrations once before service rollout.
- [ ] OPS-04.03 — Backup-aware image upgrades and upgrade readiness checks; the readiness checks stay deferred under the [post-launch schema policy](../../specs/stewardship/operations/spec.md#post-launch-schema-policy).
- [x] OPS-04.04 — Document schema evolution and recovery procedures.
- [ ] OPS-04.05 — Test bootstrap isolation, startup races, mismatch and crash; the upgrade-parity test the [post-launch schema policy](../../specs/stewardship/operations/spec.md#post-launch-schema-policy) requires exists, broader upgrade-path tests remain open.

Current evidence: [runtime startup and recovery](../../guides/stewardship-runtime.md)
and the [review ledger](../../guides/stewardship-phase-1c-reviews.md). Development
and production-shaped tests perform role provisioning, key/bootstrap preparation,
schema-owner migration, restricted grants, bootstrap activation, configured
restart, offline recovery preview/confirmation, mutual exclusion and supervisor
crash recovery. Negative tests cover drift, mismatches, partial provisioning,
mounts and process/SQL budgets. Initial-install/restart scope is complete.
Under the [v1 launch scope](../../plans/stewardship/v1-launch.md), the
[v1 backup increment](../../guides/stewardship-backup.md) supplies the reduced
form of OPS-04.03: the migration profile and `database-grants` admit a
configured deployment when a backup completed within the last 24 hours is
recorded, and `retarget-image` re-renders every generated document for the new
release. Automated upgrade readiness checks remain deferred; of .05's
upgrade-path tests, the post-launch policy's upgrade-parity test exists.

## OPS-05: Backup service and purge-triggered backup

Scope and dependencies: [OPS-05 work package](../../plans/stewardship/operations.md#ops-05-backup-service-and-purge-triggered-backup).

- [ ] OPS-05.01 — Implement consistent data/config/media backup manifests.
- [ ] OPS-05.02 — Encrypt, transfer, verify, and retain complete backups.
- [ ] OPS-05.03 — Route backup creation and revalidation through the isolated backup worker.
- [ ] OPS-05.04 — Implement operator-only secret escrow and off-host recovery verification.
- [ ] OPS-05.05 — Test backup failures, revalidation, retention, RPO alerts, and restore evidence.

Evidence: the [v1 backup increment](../../guides/stewardship-backup.md)
delivers the [v1 launch scope's reduced item 6](../../plans/stewardship/v1-launch.md#reduced-for-v1):
a sealed nightly `pg_dump` plus the configuration, credentials and media trees under
the `backup-worker` profile and its own SQL identity, a human-held key (since
[#2548](https://github.com/epiphany40223/parishkit/issues/2548) an ML-KEM-1024
pair the parish makes with `openssl`) used by `backup-open`, one append-only record per
completed run, the `backup_rpo_breach` incident after 24 hours without one,
host retention of thirty sets, and the
[backup runbook](../../guides/stewardship-backup-runbook.md) for the nightly
run, the off-host copy and the restore drill. The task IDs stay unchecked:
consistent manifests, transfer, revalidation, isolated routing, escrow and the
full failure/RPO test matrix are the deferred remainder.

## OPS-06: Restore and state-aware release

Scope and dependencies: [OPS-06 work package](../../plans/stewardship/operations.md#ops-06-restore-and-state-aware-release).

- [ ] OPS-06.01 — Implement validated empty-target and disaster-recovery restore.
- [ ] OPS-06.02 — Restore data, invalidate sessions/link generations, and set maintenance gates.
- [ ] OPS-06.03 — Implement restricted maintenance queues and controls.
- [ ] OPS-06.04 — Inventory uncertain deliveries and durable holds.
- [ ] OPS-06.05 — Integrate atomic lifecycle-aware release with fresh link-token activation.
- [ ] OPS-06.06 — Test every restore state, uncertainty window, and resend case.

Evidence: Not started.

## OPS-07: Housekeeping and retention jobs

Scope and dependencies: [OPS-07 work package](../../plans/stewardship/operations.md#ops-07-housekeeping-and-retention-jobs).

- [ ] OPS-07.01 — Implement temporary retention and owner-only export storage.
- [ ] OPS-07.02 — Implement separate protected source-snapshot and derived-fact compactors.
- [ ] OPS-07.03 — Constrain cleanup to safe owned records and paths.
- [ ] OPS-07.04 — Integrate gated Testing and exceptional purge cleanup. (The purge part is retired: one campaign per installation, #145.)
- [ ] OPS-07.05 — Test retention boundaries, permissions, paths, and races.

Evidence: Not started.

## OPS-08: Observability, health, and operational runbooks

Scope and dependencies: [OPS-08 work package](../../plans/stewardship/operations.md#ops-08-observability-health-and-operational-runbooks).

- [ ] OPS-08.01 — Implement structured operational and audit logging.
- [ ] OPS-08.02 — Implement internal authenticated metrics and credential rotation.
- [x] OPS-08.03 — Implement minimal health and detailed CLI diagnostics.
- [ ] OPS-08.04 — Integrate deduplicated alerts and recovery status.
- [ ] OPS-08.05 — Write operational failure and recovery runbooks.
- [ ] OPS-08.06 — Exercise runbooks using controlled failure injection.

Foundation evidence: [runtime guide](../../guides/stewardship-runtime.md) and
[review ledger](../../guides/stewardship-phase-1c-reviews.md). Structured redacted
runtime/audit events, request-linked installer diagnostics, bounded internal
dependency metrics, bearer protection, minimal health and protected CLI diagnosis
are implemented. Real composed metrics replacement verifies old-inode refusal,
whole-worker-cohort recreation/acknowledgement and final applied state. Controlled
database/broker, worker-crash, lease and filesystem failures exercise the baseline
runbooks. Broader feature metrics, durable log ingestion/viewing, Admin/Slack
delivery and backup/source/mail/purge runbooks retain their later owners; mixed
tasks .01/.02/.04/.05/.06 therefore remain unchecked.

Under the [v1 launch scope](../../plans/stewardship/v1-launch.md), the launch
portion of OPS-08.05 is the
[deployment runbook](../../guides/stewardship-deployment-runbook.md), the
[backup runbook](../../guides/stewardship-backup-runbook.md) and the
[launch runbooks](../../guides/stewardship-launch-runbooks.md) for alert
routing, mail-provider and ParishSoft outages, delivery pause and resume and
`delivery_unknown` messages. External monitoring, OPS-08's part of what the
site cannot report itself, is
[`/status`](../../specs/stewardship/operations/spec.md#status-for-an-outside-monitor)
(#3764). OPS-08.05 stays unchecked for the purge,
restore-release and retention runbooks the launch scope defers, and OPS-08.06's
failure-injection exercises remain later work.

## OPS-09: CI, coverage, browser, acceptance, and release pipeline

Scope and dependencies: [OPS-09 work package](../../plans/stewardship/operations.md#ops-09-ci-coverage-browser-acceptance-and-release-pipeline).

- [ ] OPS-09.01 — Build repository lint, test, migration, and frontend CI.
- [x] OPS-09.02 — Enforce separate scoped line and branch coverage floors.
- [ ] OPS-09.03 — Build integration, browser, Compose, and image validation jobs.
- [ ] OPS-09.04 — Provide credential-free CI and human-run smoke tools.
- [ ] OPS-09.05 — Complete required suites, saturated-download load tests, and acceptance traceability.
- [ ] OPS-09.06 — Publish release artifacts only after the authorized final gate.

Evidence: Initial Phase 0 coverage/CI commit `8557a78` on
`pr/stewardship-implementation`. The mandatory package plus exact shared CLI/config/path modules
are declared in [`coverage-stewardship.toml`](../../../coverage-stewardship.toml).
The [coverage runner](../../../src/parishkit/stewardship/quality.py) derives its
pytest-cov source arguments from the validated manifest and rejects incomplete
or non-branch reports before evaluating independent floors. The initial 33
regression tests included invalid-manifest categories and either-floor failures;
subsequent corrections, expanded coverage, and current validation are recorded
in the [M0 review evidence](milestones.md#phase-0-skeleton).
September 7, 2026: the complete host runner passed 603 tests (3 opt-in Docker
checks skipped), with 96.91% lines and 95.22% branches. Migration drift reported
no changes. Ruff and Markdown checks passed.

Under the [v1 launch scope](../../plans/stewardship/v1-launch.md), the
[smoke tools increment](../../guides/stewardship-smoke-tools.md) delivers the
human-run smoke portion of OPS-09.04: `pk-stewardship smoke`, run inside the
deployed consumer that holds each credential, reuses the credential
installers' checks for ParishSoft, the Google Workspace mailbox and Slack,
validates the Google OAuth client document, and optionally sends one fixed
message; normal CI stays fake-backed. OPS-09.04 stays unchecked for the rest
of its scope.

OPS-09.01 is partial: required lint/format/Markdown, manifest-derived coverage,
and scaffold migration drift are in CI; database-backed migration and frontend
checks follow their implementation. OPS-09.03 now defines a Linux CI image-build
and isolated Compose smoke job; remote execution is not yet claimed. The earlier
macOS/arm64 smoke evidence remains under OPS-01. Browser/accessibility, full
database integrations, multi-architecture release/SBOM/scanning/provenance, all
acceptance/load suites, and real-provider human-run smoke tools remain open.
All current tests are fake-backed. No release tag has been pushed; the
[release image increment](../../guides/stewardship-release-image.md) makes the
tag publish the single-architecture application image the v1 launch scope
substitutes for OPS-09.06, and only the human pushes a tag.

September 14, 2026: the later delivery ledgers supersede the initial remote-CI
status above. PR #27 passed full Linux container, 2,418 PostgreSQL and 639
browser checks. The [browser-CI maintenance increment](../../guides/stewardship-browser-ci.md)
now partitions the measured browser critical path while preserving complete
validation and the required gate. It completes only that OPS-09.01/.03
maintenance scope; later image/release/load-test acceptance remains open.
Its local acceptance now passes 5,136 default tests, all 30 Compose checks and
all 639 browser cases through three independently receipt-verified engine
runners. Five dual-source review/fix rounds, including the container-baseline
timeout and oversized-log corrections, are complete with no unresolved accepted
Medium+ findings. PR #28 passed final-head CI `34819275741` and complete
merge-group CI `34820311292`; its protected merge
`c0ab9a1259c6a2c459b6568917e2da56278f061b` is verified on `origin/main`.

## OPS-10: Local laptop environment

Scope and dependencies: [OPS-10 work package](../../plans/stewardship/operations.md#ops-10-local-laptop-environment).
Specification: [local laptop environment](../../specs/stewardship/local-environment/spec.md).

- [x] OPS-10.01 — PR 0: specify the local environment and record the Lima VM spike.
- [x] OPS-10.02 — PR 1: add the LOCAL profile and LOCAL behaviour at every existing profile branch.
- [x] OPS-10.03 — PR 2: render the local ingress and topology with Production golden files unchanged.
- [x] OPS-10.04 — PR 3: admit the localhost origin for go-live in LOCAL and refuse smoke.
- [x] OPS-10.05 — PR 4: add the mail catcher and two-way credential refusals.
- [x] OPS-10.06 — PR 5a: add the fake ParishSoft service and the scalable synthetic parish.
- [x] OPS-10.07 — PR 5b: add the fake clock and the time-travel campaign and response seeder.
- [x] OPS-10.08 — PR 6: add the local test sign-in through the shared identity core.
- [x] OPS-10.09 — PR 7a: add the Lima VM operator script, seeded snapshots and developer guide.
- [x] OPS-10.10 — PR 7b: add the local deploy mode of the scripted upgrade.

Evidence: OPS-10.01 is complete in
[PR #479](https://github.com/epiphany40223/parishkit/pull/479), which added the
[local environment specification](../../specs/stewardship/local-environment/spec.md),
this package and its checklist, and recorded the Lima VM spike. On its final
head `ef458b25` the CI `validate` job (Ruff, Markdown lint and the fast
contracts including `test_traceability.py`) passed in
[run 37156380899](https://github.com/epiphany40223/parishkit/actions/runs/37156380899/job/111300525759);
the previous head `5b455860` passed every job in
[run 37153822037](https://github.com/epiphany40223/parishkit/actions/runs/37153822037).
OPS-10.02 is complete in
[PR #481](https://github.com/epiphany40223/parishkit/pull/481), which added
`DeploymentProfile.LOCAL` and `behind_proxy`, gave every existing profile
branch its LOCAL behaviour and pinned the Production golden files; every CI
job passed in
[run 37158085479](https://github.com/epiphany40223/parishkit/actions/runs/37158085479).
OPS-10.03 is complete in
[PR #486](https://github.com/epiphany40223/parishkit/pull/486), which rendered
the local ingress and topology with the Production golden files unchanged;
every CI job passed on its head `2944dcc8` in
[run 37160960646](https://github.com/epiphany40223/parishkit/actions/runs/37160960646).
OPS-10.04 is complete in two halves:
[PR #490](https://github.com/epiphany40223/parishkit/pull/490) admits the
localhost origin for go-live (every job passed on `a6be0717` in
[run 37163391463](https://github.com/epiphany40223/parishkit/actions/runs/37163391463)),
and [PR #491](https://github.com/epiphany40223/parishkit/pull/491) makes smoke
refuse LOCAL.
OPS-10.06 is complete in
[PR #491](https://github.com/epiphany40223/parishkit/pull/491), which added the
fake ParishSoft service, the synthetic parish generator and the per-profile
ParishSoft base URL; every job passed on `7cdb917b` in
[run 37171147286](https://github.com/epiphany40223/parishkit/actions/runs/37171147286).
OPS-10.08, OPS-10.05 and the operator script of OPS-10.09 landed as one
stacked train: [PR #493](https://github.com/epiphany40223/parishkit/pull/493)
(local test sign-in), [PR #494](https://github.com/epiphany40223/parishkit/pull/494)
(operator script and developer guide) and
[PR #495](https://github.com/epiphany40223/parishkit/pull/495) (mail catcher,
two-way credential refusals and the fake ParishSoft Compose service). Every
job passed on the stack's top `d0fe6b18` in
[run 37177151726](https://github.com/epiphany40223/parishkit/actions/runs/37177151726),
and `main` after the three merges has exactly that tree.
OPS-10.07, the rest of OPS-10.09 and OPS-10.10 landed as a second stacked
train: [PR #497](https://github.com/epiphany40223/parishkit/pull/497) (the
fake clock, the time-travel seeder, seeded snapshots and the unattended
wizard) and [PR #506](https://github.com/epiphany40223/parishkit/pull/506)
(the local deploy mode through the scripted upgrade's shared host half).
Every job passed on the stack's top `76323d5d` in
[run 37193227986](https://github.com/epiphany40223/parishkit/actions/runs/37193227986),
and `main` after both merges (`4a3610ec`) is that tree plus #504's report
files, verified in
[run 37194422251](https://github.com/epiphany40223/parishkit/actions/runs/37194422251).
The seeding, deploy and rollback rehearsals on the Lima VM are recorded on
[#476](https://github.com/epiphany40223/parishkit/issues/476).
