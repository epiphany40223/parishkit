# Stewardship Phase 1B: web and identity security

PR #19 merged as `6fd21eb586a635333be9f55fc7db9caa39284e60`.
Branch `pr/stewardship-phase-1b` starts at that updated `origin/main`.
This batch implements the complete Phase 1B assignment in the
[controlling plan](../plans/stewardship/overall.md#1b-web-and-identity-security),
not a sequence of individual foundation PRs.

## Internal execution checkpoints

1. ARC-03: request security, ingress separation, content/image/export safety
   and response-lifetime guard integration, with negative tests.
2. ARC-04 and ADM-01: Google-only authentication, current policy enforcement,
   durable sessions, denial/setup routing and Valkey abuse controls.
3. DAT-04 and ARC-05: Family identity/credential storage, code and token
   exchange, isolated sessions, epochs, key migration and guessing defenses.
4. ARC-06: enforceable keyring and isolated installer/service boundaries,
   building on the merged configuration and sealed-replacement protocols.
5. ARC-07, DOM-04 and the initial ARC-08 scope: shared audit/privacy/error
   contracts, responsive accessible components, formatting and baseline tests.
6. Full local validation; at least three independent full-branch dual-model
   review/fix rounds, with no validated High/Critical in the final round;
   one signed/pushed PR and green CI before human merge approval.

Dependencies may require a keyring primitive before its Family consumer; these
are internal checkpoints, not new phase boundaries. Source-promotion integration,
full source/submission/outbox scale fixtures and operational workflow consumers
remain with their existing later owners. Phase 1C completes production
startup, offline operator commands, credential/mount provisioning and the
integrated Gate 1 demonstration. No production startup, external provider
mutation, deployment, release or gate approval is implied by this batch.

## Status and evidence

The Phase 1B foundation and three rounds of code corrections are implemented.
Final integrated validation passes. The owner approved the secure-link
audit-retention clarification in round-three X1, closing the three-round review
exit. PR CI and human-approved merge remain required; the integrated Gate 1 is
not released. The per-package checklists remain authoritative.

The dated/internal checkpoints below are historical measurements, not current
suite counts. The [review ledger](stewardship-phase-1b-reviews.md) owns the latest
validation and correction evidence; current browser coverage is 66 cases.

Internal checkpoint (September 10, 2026): trusted ingress/content/export
primitives and the WSGI response-lifetime adapter are implemented. The targeted
pure security/content/cryptography/scaffold run passes 121 tests, and seven
PostgreSQL response/transport tests pass. Google-only HTTP login passes 19
PostgreSQL tests using signed synthetic Google tokens; ten real-Valkey tests
cover admission, outage fallback, aggregate detection and durable incident
intent. Eight Family population tests pass for stable codes, cohort provenance,
cross-key collisions, rollback and bounded batch savepoints. Family token,
rehearsal/session, isolated installer, shared UI and review work remains in
progress; these are not completion claims for their larger work packages.

The PostgreSQL integration job now also requires the pinned disposable Valkey
service on loopback port `56379`; no real provider credentials are used.

The first complete PostgreSQL pass exercised 697 tests and found one missing
immutable-guard registration, since corrected. The strengthened token activation
and reopening path passes 77 lifecycle/storage regressions using actual prepared
generations. The responsive component suite passes 36 cases across Chromium,
Firefox and WebKit, including 320-pixel layouts, axe WCAG checks, keyboard focus,
browser-local timestamps, no-JavaScript fallbacks and session activity/expiry.
The shared formatter and CI-service-parity check passes 32 tests. These are
intermediate results, not the final full-suite or peer-review evidence.

Subsequent integrated checkpoint: all 712 PostgreSQL tests pass, the baseline
passes 2,113 tests, and 39 browser checks pass. Audit schema/storage tests pass
52 cases; Admin/Staff code-report, Family and Google HTTP integration passes
31 cases. Owner-only key-file primitives pass 15 tests, and the pure service
mount-policy matrix passes 16 tests. Isolated installer execution, rotation
completion and actual mount/DB-role proof remain unfinished. No peer-review
round or Phase 1B completion is claimed by the intermediate backup commit.

Latest integrated checkpoint: 730 PostgreSQL tests pass; the ordinary suite
passes 2,163 tests. Session privilege changes rotate the cookie and CSRF token
without extending Google freshness or absolute lifetime. Ordered cleanup removes
expired anonymous, administration and Family sessions without bypassing their
protected metadata. Real-Valkey health observation detects server restart,
eviction and marker loss against a durable non-identifying baseline and records
critical notification intent. The authentication suite passes 49 tests.

General-code and private-token re-encryption is bounded and transactional,
preserves the original credential/digest, and independently verifies retained
ciphertexts. Tests cover corruption rollback and cross-purpose key reuse during
isolated inventory installation. The combined rotation/Family-identity suite
passes 16 tests. This does not yet claim backup-aware retirement, complete
installer orchestration or service/queue admission.

The application image builds successfully. Twelve real-container tests pass for
kernel-visible mount access, owner-only files, configuration/credential target
writes and token-private-key separation. These tests use a disposable native
Docker volume: this Docker Desktop file-sharing configuration reports host bind
files as Linux-root-owned across container starts, even after chown. Native
volume-backed file binds preserve the required ownership without relaxing modes.
The bootstrap fixture has only synthetic inputs and its own temporary volume;
online probes are non-root, network-disabled and capability-free. Actual
deployment provisioning and production startup remain Phase 1C work.

Run the container checks after building the application image with
`PARISHKIT_RUN_ISOLATION_TESTS=1 python -m pytest
tests/stewardship/test_container_isolation.py -q`. The CI Compose job and release
validation explicitly run them. Application service database/queue isolation is
separate remaining evidence, not implied by successful mount checks.

The complete Compose validation passes 30 tests, including image/host collection
parity, in-image tests, reload, restart and durable storage. Reload probes now
reach liveness from inside the web container; external health requests must
return 404 rather than weakening internal-route isolation for the test harness.

Later Docker Desktop validation reproduced incorrect PostgreSQL data-directory
ownership on host file sharing after the entrypoint dropped privileges. The
disposable Compose smoke fixture now offers explicit
`PARISHKIT_COMPOSE_NATIVE_POSTGRES=1`: it binds the daemon mountpoint of its own
UUID-named native volume, verifies database persistence across recreation, and
removes only that synthetic volume after teardown. This is not tmpfs or a
permission relaxation. Linux CI keeps the default host-bind test; production
topology is unchanged. Actual developer native-volume provisioning remains
OPS-02's runtime integration, not an implicit change to an existing database.

The integrated scoped coverage runner passes with 95.19% lines and 86.75%
branches, including 731 PostgreSQL tests. Browser revalidation passes all 39
checks. Signed commit `0f569ca` records the session/limiter lifecycle checkpoint;
this remains intermediate evidence, not the final Phase 1B review or handoff.

Health observation uses only the documented server incarnation and eviction
counters from [Valkey INFO](https://valkey.io/commands/info/), plus an opaque
per-namespace marker. No address, attempted code or token enters that baseline.

The [credential installer protocol](stewardship-credential-installers.md) now
combines target-key-sealed intake, crash-reconcilable private files and actual
restricted PostgreSQL identities. Ten queue/file/role integration cases pass,
including cross-target denial, denied web ciphertext reads, candidate-test
failure, cancellation, expiry rollback and replay after durable acknowledgement.
The pure file/handoff/key suite passes 44 cases. The ordinary baseline passes
2,177 tests; the subsequent full PostgreSQL run found two schema/test-fixture
issues. Both are corrected, and 84 installer/storage/audit/recovery regressions
pass, including Google HTTP checks across offline recovery. These are intermediate results,
not a final validation or review claim. Production provisioning and whole-service
consumer recreation remain with OPS-02/OPS-04.

The initial rehearsal identity-scale benchmark creates 5,000 real Family identity
overlays and 100 unexpired rehearsal sessions. Its rehearsal index contains one
credential; it does not demonstrate a 5,000-row Production MAC lookup.
Rehearsal lookup uses 22 queries with either 1 or 5,000 Family overlays;
the Family page uses 25 and the Admin shell 23. On this development host, observed
p95 timings were below 0.03 seconds. Tests enforce a 64-query ceiling and a
2-second p95 budget rather than those machine-specific observations. This is
not a 100-concurrent-request load test; complete source, submissions, task/report
fixtures and mixed-worker load remain with their later phase owners.

## Identity gate checkpoint

September 10 integrated identity checkpoint: 2,246 ordinary tests and all 762
PostgreSQL tests pass. Deployment-configurable authentication thresholds retain
fixed windows and bounded stores, including a regression proving stricter refill
rates cannot regain their full burst through premature expiry. Setup/restore
admission now gates resolved HTML and POST routes; ADM-02 still owns the durable
configured marker and wizard, so a missing marker provider fails closed.
Active-generation population reconciliation issues links for newly eligible
Families atomically with the population, preserves existing links, and rejects
issuance across the restore credential fence. These results precede the remaining
installer/retirement changes and do not count as peer-review rounds.

## Installer and retirement handoff

The configuration service checks the actual non-superuser SQL identity and a
closed grant registry before each request. It cannot stage configuration intent,
read Families/tokens/sessions or access sealed-credential staging. Its admitted
store uses the explicit authority-path override. The existing durable engine
still owns serialization, prepared snapshots, exact-digest activation and crash
reconciliation. Four restricted-role integration cases pass.

Shared privileged-action adapters now check current Google-session authority,
CSRF processing, setup/restore admission and (for secret replacement/destructive
confirmation) fresh Google authentication inside the durable intent transaction.
They pin current configuration, user and session authority through commit.
Configuration and sealed-secret request SQL retains atomic audit ownership.
Ten integration cases pass, including stale Admin-cookie denial after a verified
account changes to a Staff-only address and seeded secret exclusion from receipts,
responses and durable audit/operational records. Future feature forms still own
confirmation UX and must use these admission hooks, not internal attribution-only
storage calls. No new public configuration or secret-edit endpoint is enabled.

Inventory retirement rechecks all online ciphertexts or active-key MAC coverage
under an exclusive key lock. Anonymous rehearsal reservations keep their MAC key
operational until campaign purge; they cannot be rekeyed from their digest alone.
Signing retirement needs the last possible old-key credential expiry, not a file
installation timestamp. Fourteen retirement tests pass.

The required retirement dependency context must hold backup/escrow and consumer
evidence stable through commit, binding exact old/new inventory digests. Every
retained backup must be migrated or paired with tested recoverable escrow;
consumer evidence must prove old-key issuance has stopped. Missing evidence has
no permissive default. The service never deletes key files or escrow. OPS-02/
OPS-04 own process provisioning, command assembly and whole-consumer recreation;
OPS backup owners supply actual catalog/escrow evidence when their records land.
Tests use an explicitly synthetic locked owner port, not a shadow backup catalog.

## Pre-review validation checkpoint

The complete scoped run passes 2,247 ordinary tests and 790 PostgreSQL tests,
with 94.78% line coverage and 85.53% branch coverage. The rebuilt image passes
all 30 Compose checks with the explicit native PostgreSQL fixture above, all
12 real-container isolation checks, and all 39 browser checks. Ruff, Markdown
lint and migration-drift checks pass. After this full run, a focused correction
made privileged admission read-only with respect to cookie rotation inside the
intent transaction; all ten affected PostgreSQL cases pass again. The normal
page admission still owns privilege-transition cookie rotation.

This is implementation/validation evidence before the required independent
review rounds, not a Phase 1B approval or Gate 1 release. Production startup
remains disabled until the Phase 1C operational owners are integrated.

## Independent review and correction

[Review dispositions and regression evidence](stewardship-phase-1b-reviews.md)
track the complete branch review loop. Round one reviewed `324a10c` with both
vendors and returned one High and 46 Medium consolidated findings. Its corrections
and applicable post-fix validation are complete. Round two reviewed `6b4f720`
and returned 30 Medium findings with no High/Critical findings. Its accepted
corrections and integrated validation also pass. Round three reviewed `92e259f`
and returned 30 Medium findings with no High/Critical findings; both vendors
completed without degradation. Its code corrections and full integrated
validation pass. The linked ledger tracks final results and the remaining
audit-contract decision. No final review approval or PR completion is claimed yet.

Google callbacks request and verify signed `auth_time`, retaining that verified
instant instead of assigning callback time. Ordinary SSO can use an older Google
session, but privileged operations still require provider authentication within
five minutes. The local session's twelve-hour lifetime starts at login, not the
older provider instant; rotation preserves both deadlines. The nonce binds the
one-use OAuth exchange. Deployment must enable the optional authentication-time
claim in its Google OAuth client settings; missing or invalid evidence fails
closed. Account selection and ID-token issuance alone are not freshness proof.
This follows Google's documented
[authentication-time claim request](https://developers.google.com/identity/openid-connect/openid-connect#authenticationuriparameters);
the real-provider smoke check remains an explicit human-run operational check.
The `max_age=0` request is advisory: Google's documented parameter list does not
promise that it forces reauthentication. The smoke check must verify the actual
provider sign-in/reauthentication path and optional-claim settings; an old signed
claim never grants privileged access merely because that parameter was sent.

Invalid opaque links contribute to the existing ephemeral Family abuse detector.
Permanent invalid-link audit is sampled to one deployment-wide signal per five
minutes, without source/candidate fingerprints or attempted values; it is not an
exact attempt count. This bound also holds during Valkey outages. Distributed
threshold incidents retain their existing deduplicated counts and notifications.
The same five-minute sampling bound now applies independently to failed Admin
callbacks and manual Family-code submissions, including already-throttled public
callbacks. This is sampled audit evidence, not a permanent record per attempt.

Code-report audit records distinguish the initial request from server-side stream
completion or failure and retain the prepared row count without codes. Terminal
audit runs after the read guard closes. Successful producer exhaustion is not
proof that a remote browser displayed every byte; interrupted streams are failures.
Full source/filter/export audit integration remains with RPT-01/RPT-05.

OPS-03/OPS-04 must assemble both the validated proxy-hop count and actual trusted
proxy networks before enabling production; browser transport settings alone do
not configure ingress trust. OPS-02/OPS-04 must also call the web staging-grant
assertion using the real web SQL login, alongside complete runtime grant checks.
Its consumer-acknowledgement integration already rejects ciphertext SELECT grants.

## Browser component validation

Install test-only Python inputs from `requirements/stewardship-browser.txt`, run
`npm ci --ignore-scripts --prefix tests/stewardship/browser`, then
`python -m playwright install chromium firefox webkit` (on Linux, include
`--with-deps`). Run `PARISHKIT_RUN_BROWSER_TESTS=1 python -m pytest
tests/stewardship/browser -q`. CI and release validation explicitly enable this
job; absent browser tooling is a failure there, not a silent skip. The ordinary
credential-free unit suite skips browser cases unless explicitly enabled.

The matrix exercises the three current browser engines on mobile/desktop sizes.
Actual current/previous branded Chrome, Edge, Firefox and Safari plus manual
screen-reader evaluation remain the OPS-09 release compatibility checklist;
engine automation alone does not claim those human checks complete. Assets are
self-hosted and versioned under `stewardship/ui-v1.*`; change that version when
the client contract changes. No scanner or browser-test dependency ships as a
user-facing asset, and no form answers enter browser storage.

Test-clock behavior follows [Playwright clock](https://playwright.dev/python/docs/clock)
and automated accessibility checks use the [axe API](https://www.deque.com/axe/core-documentation/api-documentation/).

## Dependency references

Google integration follows the maintained
[django-allauth Google provider](https://docs.allauth.org/en/latest/socialaccount/providers/google.html).
Content safety uses [nh3's allowlist sanitizer](https://nh3.readthedocs.io/en/stable/index.html)
and [Pillow's image validation/decompression protections](https://pillow.readthedocs.io/en/stable/reference/Image.html).
Pinned installation inputs are recorded in `requirements/stewardship.txt` (the
application image) and `requirements/dev.txt` (development and CI).
