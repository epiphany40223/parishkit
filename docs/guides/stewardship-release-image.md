# Stewardship release image and image retargeting

This guide records the first production-deployment slice of the
[v1 launch scope](../plans/stewardship/v1-launch.md#launch-critical-remaining-work)
(item 3): the release workflow publishes the immutable application image the
[operational runtime](stewardship-runtime.md) requires, a provisioned
deployment can be pointed at a newer image, and the pre-production Compose
scaffold that could never start is retired. It contributes to OPS-01.02 and
supplies the single-architecture tagged image the launch scope substitutes
for the [cut](../plans/stewardship/v1-launch.md#cut-from-v1) OPS-09.06, under
the [operations specification](../specs/stewardship/operations/spec.md#compose-files-and-images),
and follows the [pre-production development policy](../specs/stewardship/operations/spec.md#pre-production-development-policy).

## Scope

A release tag builds the single-architecture `linux/amd64`
application image from the tagged commit, pushes it to GHCR as
`ghcr.io/<owner>/<repository>/stewardship:<version>` and `:<commit>` (the
commit the tag points to), and
records the pushed digest in the GitHub Release, so the operator copies the
exact `ghcr.io/…/stewardship@sha256:…` reference into the deployment YAML.
Merging a release pull request makes the tag
([Versioning and releases](../specs/intro/spec.md#versioning-and-releases)).
A new command,
`pk-stewardship retarget-image --config CONFIG --image IMAGE`, points a
provisioned deployment at a newer approved image, re-rendering its generated
documents and nothing else.
The `compose.production.yaml` scaffold, whose service commands refused to
start, is removed in favour of the provisioner's rendered topologies.

Multi-architecture images, SBOM and provenance attestations (OPS-09.03's
release extras) and key rotation are cut from v1 by the launch scope.
Provenance attestation was added after the launch (#392), with a smoke run
of the pushed image, and then (#3216) a keyless signature, the SBOM
attestation and the release record that the shared updater reads; see
[below](#the-pushed-digest-is-smoke-tested-and-attested). The weekly
Security scan workflow checks the application image, the pinned PostgreSQL,
Valkey and Caddy images and the dependency locks for published vulnerabilities
(#2427; see
[Supported dependency lines](../development/stewardship.md#supported-dependency-lines)).
The deployment runbook is the next slice.

## Design

### The image is published by the release tag, and only then

The release workflow refuses a tag that is not on `main` or whose version
does not match `src/parishkit/stewardship/version.py`, then requires a
successful full CI run on the tagged tree, apart from documentation
([release evidence](stewardship-test-efficiency.md#release-evidence)),
starting one when there is none. The image job runs after that
validation on the same tagged commit, with the workflow's own registry
permission and the repository's package scope; no long-lived registry
credential is stored. The digest, not a tag, is what the runtime admits: the
release notes carry it, so the value the operator deploys is the value the
workflow pushed.

GitHub creates the container package private on its first publication, even
for a public repository, and a repository administrator can change its
visibility under the package's **Package settings**. The package was made
public on 2026-11-29, and an anonymous pull of a release digest now works, so
a host or the backup key machine that pulls the image needs no registry
login. Before that date the package was private (a pull without credentials
on 2026-11-02 was refused as `unauthorized`), and every pull needed a
short-lived login with only the `read:packages` scope. Pushing is unchanged:
only the release workflow, and the pre-launch fast deploy's host with a
`write:packages` login, push to the package.

### The pushed digest is smoke-tested and attested

The image is rebuilt from the tagged commit at release time, so the bytes the
hosts pull are not the image CI tested (#392 L4). After the push, the image
job runs the pushed digest, referenced by digest as a host pulls it, as the
[deployment runbook](stewardship-deployment-runbook.md) runs offline
commands (no network, read-only, every capability dropped, as `10001:10001`):
`--version` must print the tag's version, `collect-static` must fill a
private tmpfs (it configures Django and imports every application, so a
missing module or broken dependency fails here), and the bundled `pg_dump`
must be PostgreSQL 18. It takes seconds and is limited to five minutes. It
needs no secret, database or network service. The runner already holds the
image it built, so pulling the digest only confirms that GHCR serves it; the
bytes run are the pushed bytes either way.

`tools/ci/release_host_files.py` then checks the host files in the pushed
image, as the
[operations spec](../specs/stewardship/operations/spec.md#compose-files-and-images)
requires; `compose-core` runs the same script on the image it builds. It
first rebuilds the updater's zipapp from the checkout, as the Dockerfile
builds it, and holds the image's copy to those bytes. Its error says which it
is: a file that differs, or a `docker` command or the rebuild that failed.
Re-running the failed jobs is fine for a failed `docker` command, and for a
failed rebuild unless the build tool's own message says it refused the
checkout, which a re-run cannot change.

Since #3216 the image job also asks the pushed image which PostgreSQL,
Valkey and Caddy images it pins, then stops: it holds `packages: write` and
nothing that can sign. A `describe-image` job, which can only read the
repository, makes the image's SPDX SBOM with `anchore/sbom-action` (as
Sync's build job does: the syft binary it downloads never runs beside a
signing token). Then the `sign-release` job, the only one with
`id-token: write` and `attestations: write`, signs and attests. Every action
in these jobs is pinned by commit.

Beside it, the `schema-fingerprint` job (#3496) runs
`tools/ci/release_fingerprint.py` on the pushed digest, with throw-away
databases and read access only. It installs the release and prints its
[schema fingerprint](stewardship-schema.md#the-fingerprint-of-a-live-database);
then it installs the previous release from that release's own image, taken by
digest from its `release.json` once cosign has verified the record and the
image's signature, upgrades it with the upgrade script's commands (retarget,
text search extension, connection limits, migrations, grants) and compares. The job takes about four
minutes and lengthens a release by about three, as it runs beside the SBOM.
Nothing is signed or published when it fails, and its last line says what to
do:

- **"Never publish this release"**: the upgraded database differs, and each
  object that does is named above that line. The version is spent: fix
  forward, with a migration or a grant, in the next one.
- **"A release's own command refused or failed"**: a migration that can't run
  on the previous schema, say, or a right that the new grants no longer have
  and no migration revokes. Its output is above. Re-run the failed jobs, once,
  only if that output names Docker or the runner; otherwise the version is
  spent too.
- **"was not made or not compared"**: a download, a registry, cosign or the
  runner failed, or a command passed its limit (named, with the time it ran).
  Re-run the failed jobs; nothing is built again. If the same command fails
  again, its output says what is wrong with the release.

A withdrawn or never published previous release is refused before this, by
`check-tag`; with it in `UNPUBLISHED_TAGS`, the release before it counts.

To try all of it without a release, build the image and name a published one
(both installs are removed at the end, also after Ctrl-C; it needs no login,
and Python 3.10 or newer). Only one run at a time works on one machine, as the
installs' networks are fixed:

```sh
docker build -f deploy/stewardship/Dockerfile -t parishkit-stewardship:development .
python3 tools/ci/release_fingerprint.py --image parishkit-stewardship:development \
  --previous-image ghcr.io/OWNER/REPOSITORY/stewardship@sha256:DIGEST \
  --out schema-fingerprint.json
```

`compose-core` does that on every pull request that runs the container tests,
from the release that `check-tag` would choose: the newest one published and
not in `UNPUBLISHED_TAGS`.

The `sign-release` job signs build provenance for the image's digest with
`actions/attest-build-provenance` (#392 M2): the attestation records the
repository, `release.yml`, the tag ref and commit, and the GitHub-hosted
runner, and is signed through the public-good Sigstore instance because the
repository is public. It is kept in GitHub's attestation store, for
`gh attestation verify` below, and, since #3216, pushed to GHCR beside the
image, for a host's cosign. `release.sh` takes the digest only from the push
step's `Application image:` line, so the attestation's own reference in the
log is never taken for it. Signing normally takes seconds; each signing step
is limited to ten minutes so a stalled one cannot hold the runner.

The signing job also gives the release what the
[host-tooling spec](../specs/host-tooling/spec.md#release-assets) requires
of it (HT-R-007), as
[Sync's release](../specs/sync/deployment/spec.md#release-and-image) does:
a keyless cosign signature of the digest and an attestation of the SBOM,
both in GHCR; then `release.json`
([the release record](../specs/host-tooling/spec.md#the-release-record),
written by `tools/ci/release_record.py`, whose docstring lists its fields),
the schema fingerprint, `schema-fingerprint.json`, *(Proposed, #3689)* the
installer, `parishkit-stewardship-install-X.Y.Z.pyz`, *(Proposed, #3215)* the
one-command script, `parishkit-stewardship-install-X.Y.Z.sh`, and `SHA256SUMS` of
those four, each with its own build-provenance attestation kept as a Sigstore bundle
(the file's name with `.sigstore.json` after it).
The signing job builds the installer itself, from the tagged checkout and before
it signs anything, so no other job can change what it attests. The same tag
always gives the same bytes. It then stamps the script with that installer's
sha256. If either fails, nothing is signed or published.
The record names the image the image job pushed, the PostgreSQL, Valkey and
Caddy images that image pins (asked of it as the upgrade asks it), the
floor as the oldest release it upgrades from, the updater's zipapp that
image carries (#3582): its path there, the sha256 of the copy
`release_host_files.py` took out of it and held to a rebuild, its release
(the record's own) and the hand-off numbers it accepts; and a new major
version's manual prerequisites. The floor is `UPGRADE_FLOOR` in
`tools/release_tags.py`, raised only in the pull request that needs it,
with the reason, and the upgrade-parity test runs from it as well as from
the previous release
([HT-R-015](../specs/host-tooling/spec.md#resolution)); a new major
version's prerequisites, or "none", are its table in
`tools/stewardship-release-prerequisites.toml`
([P-16](../specs/host-tooling/spec.md#resolution)). `check-tag` refuses the
release before anything is built unless the previous release is a lower
version, published and not a prerelease; the floor is no newer than it,
and a release, withdrawn or not, but not a draft; every major version
above the floor's has its table; and no major version with prerequisites
lies between the floor's and the release's (or is the release's own, for a
later release of a major version), since the record can never be
corrected. `release.sh` asks the same, but for the floor's GitHub state,
before it merges
([The floor and manual prerequisites](stewardship-operator-scripts.md#the-floor-and-manual-prerequisites)).
The signing job then checks all of it as a host will
([Verification](../specs/host-tooling/spec.md#verification), steps 3, 4 and
6), for this workflow at this exact tag, and checks that cosign refuses
another release's identity. The publish job checks what it downloads
against job outputs, since the SBOM action's JavaScript environment holds
the run's artifact token and so could replace an artifact, but not a job
output: the release notes must have the checksum the `validate` job
output, the record must name the image the image job output, and the installer
and the script must have the checksums the signing job output. It writes the notes'
`Application image:` line from the image job's output too, and *(Proposed,
#3215)* the finished one-command line for a new server, which the
[install guide](stewardship-install.md) says to copy. (For the same
reason the signing job, before it signs anything, takes only the fingerprint
whose checksum the `schema-fingerprint` job output.) Then the publish job uploads
the ten files to the draft before it publishes it, never replacing one;
when an earlier attempt of that job already uploaded one, it must be the
very same file.

The publish job runs only after all of these jobs pass, so a failed smoke
run, signature, attestation or check leaves no GitHub Release naming the
image; the
pushed `:<version>` and `:<commit>` tags remain in GHCR, unreferenced, as
after any failed release run. Fix the cause and release a new version
([A release that fails after its tag](../specs/intro/spec.md#versioning-and-releases)).
When the failure was transient (a GHCR or Sigstore outage, say), re-running
the failed jobs instead is fine. If the image job is among them, that
rebuilds and pushes a new digest after `release.sh` has already refused:
take that digest from the release notes and run the verification below by
hand before deploying it.

Before deploying, verify the attestation:

```sh
gh attestation verify oci://ghcr.io/OWNER/REPOSITORY/stewardship@sha256:DIGEST \
  --repo OWNER/REPOSITORY \
  --signer-workflow OWNER/REPOSITORY/.github/workflows/release.yml \
  --source-ref refs/tags/stewardship-vX.Y.Z --deny-self-hosted-runners
```

Releases up to 1.23.0 were tagged `vX.Y.Z`, so verify one of those (for a
rollback, say) with `--source-ref refs/tags/vX.Y.Z`. The image tag is the
bare version either way (`stewardship:1.24.0`).

A host, or anyone without `gh`, checks the same release with cosign, as
the release workflow's "Verify as a host will" step does: for `ID`
`https://github.com/OWNER/REPOSITORY/.github/workflows/release.yml@refs/tags/stewardship-vX.Y.Z`
and the issuer `https://token.actions.githubusercontent.com`,
`cosign verify-blob-attestation --bundle release.json.sigstore.json --type
https://slsa.dev/provenance/v1` on `release.json` (and the same for
`schema-fingerprint.json`, `SHA256SUMS`, the installer and the script),
`sha256sum --check SHA256SUMS` (in the workflow,
`tools/ci/release_record.py check`, which also checks the record's fields),
then `cosign verify` and
`cosign verify-attestation` (types `https://slsa.dev/provenance/v1` and
`https://spdx.dev/Document/v2.3`) on the image `release.json` names, each
with `--certificate-identity ID --certificate-oidc-issuer ISSUER`. Releases
before the first one with `release.json` have no signature, record or
attestations in GHCR, so these fail for them; that is expected.

It needs `gh` signed in to GitHub, but needs no registry login of its own;
the repository is public. The
[release helper](stewardship-operator-scripts.md#releases) runs exactly this
before it prints the digest, and refuses if it fails; the
[upgrade](stewardship-deployment-runbook.md#upgrade) runs it for a digest
copied from the release notes. A release published before this change has
no attestation, so the check fails for it; that is expected.

### Retargeting re-renders the generated documents

Provisioning is create-only and records its inputs and image in a completion
marker; a completed root refuses another run. Retargeting re-derives every
generated document, the three rendered Compose topologies, the per-service
configurations and the ingress document, from the recorded inputs with the
new image, by the code that is running, and refuses unless the recorded
deployment inputs are unchanged, the passwords and broker ACL are present
and private, and the image is one the profile admits. Documents that already
match are left alone and the rest are rewritten, so a release whose renderer
changed reaches a deployment through the same command as one that only
changed the image; generated documents are never edited by hand, so a stray
edit is simply replaced. It holds the startup interlock exclusively, so no
online service can observe a half-written document, writes the documents and
then the marker, and changes the marker only when the image changes. So
running the same command again finishes an interrupted retarget, running it
with the recorded image undoes one, and a repeat is no change. It starts
nothing and connects to nothing: migrations, grants and service restarts
stay the operator's separate upgrade steps. It compares the recorded
deployment document after re-reading it through the running loader, in
memory, so a release that only adds a defaulted field is not mistaken for an
operator change; it does not create a password, SQL login or directory a
later release introduces, so a deployment provisioned before such a release
is reinstalled under the pre-production policy. (The first delivery of this
command changed only the topologies and refused any other differing
document; the [v1 backup increment](stewardship-backup.md) widened it as the
deployment runbook required.)

### The image carries the matching PostgreSQL client

The [v1 backup](stewardship-backup.md) dumps the database from inside the
application image, so the image installs `postgresql-client-18` from the
PostgreSQL project's repository, pinned to the exact build that matches the
server image's `postgres:18.7` digest in `runtime_topology.py`. That
repository keeps only the newest build of each major version: when 18.8, or a
rebuild of 18.7, is published, the pinned build disappears and every image
build, the release workflow's included, fails with "version not found" until
the pin is moved. That failure is expected, not a defect. Bump the client pin
and the server digest together, in one change, so `pg_dump` never runs against
a newer server than itself.

### The scaffold is gone, not fixed

The pre-production `compose.production.yaml` described services whose
`service` commands refuse every production role and hid Caddy behind a
pending profile although its hardening is complete. The provisioner has
rendered the complete production topology since Phase 1C, with every online
service on the operational runtime command and Caddy without a profile, so
the scaffold and its tests are removed and the Compose guide says where
production Compose really comes from.

## Schema

No schema change.

## Focused validation

- Database-free: retargeting changes the three topologies and the record to
  the new image while every other document and password stays; a repeat
  changes nothing and provisioning still refuses the completed root; an
  interrupted retarget, topologies written but record not, is finished by
  repeating it and undone by asking for the recorded image; a topology
  naming neither image is refused whichever image is asked; a changed
  deployment input, a hand-edited document, an unapproved image and an
  online service holding the interlock are refused with nothing written; an
  unfinished provisioning and a root never provisioned are refused; the
  console command reports the change as JSON and answers a missing option,
  an unreadable configuration, a configuration whose raw error would name
  its contents and a refused image with one generic message; a production
  root moves from one digest of the repository's image to another with its
  Caddyfile and service documents unchanged and refuses a tag-form or
  development image under the real renderer; the release workflow's image
  job depends on validation, holds only the package scope, tags the
  lowercase repository path with the version and the commit the
  tag points to, and the release notes carry the digest.
- The Compose contract, build contract, provisioning and release workflow
  suites pass with the scaffold removed; the development Compose merge and
  the pinned Caddy template validation pass under the opt-in Compose checks.
- Ruff, formatting, Markdown lint and the migration drift check pass.

## Checkpoint

Implementation, focused validation and the
[review rounds](stewardship-release-image-reviews.md) are complete; full
exact-head CI, DCO and protected delivery remain open. No deployment,
release, live-provider write or database deletion is authorized by this
increment; the first image publication happens only when the human pushes a
release tag.

## Protected delivery

PR #92 delivered candidate `d95a3d29`, three logical commits plus the PR #91
receipt, whose tree `063ca959` is identical to the retained commit-by-commit
review history on `pr/stewardship-release-image-reviewed` (`c73fefe7`) and to
the landed tree. The five
[review/fix rounds](stewardship-release-image-reviews.md), three full rounds
and two correction checks, were single-source under the exemption, with
every accepted finding fixed and the last check validating nothing. The pull
request was marked ready before the candidate was pushed, and the candidate
was pushed once the ready-for-review run for the previous head was in
progress, so that run was cancelled by the candidate's own. Exact-head
ready-candidate CI `35686468593` and DCO passed all 25 checks, from 04:19:48
to 04:38:39 UTC on September 22, 2026 (18 minutes 51 seconds). `origin/main`
had no intervening commits since the candidate's base `09c5b4ac`. Protected
auto-merge landed as `f29f9ef1` at 04:38:57 UTC and was verified on freshly
fetched `origin/main`, whose second parent's tree is the candidate's, before
the next increment started. This used the standing delivery authority,
without deployment or release: no release tag was pushed and no image was
published. The cancelled runs are not counted as acceptance.

The release image and image retargeting increment is delivered. The
production deployment item continues with the
[deployment runbook](stewardship-deployment-runbook.md).
