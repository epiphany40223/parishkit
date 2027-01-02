# Releasing ParishKit Sync

How a Sync image is released, rehearsed and checked. The design is in the
[deployment spec](../specs/sync/deployment/spec.md) ("Release and image",
"Verification"); the workflow is `.github/workflows/sync-release.yml`
([#2209](https://github.com/epiphany40223/parishkit/issues/2209)). Sync
releases are independent of Stewardship's (`release.yml`, `release.sh`).

## Before the first release (one time, by a repository administrator)

1. Create the `sync-release` and `sync-rehearsal` environments (Settings,
   Environments), each with at least one required reviewer. Publishing
   waits for that reviewer, and refuses to start when its environment is
   missing or unprotected: a tag release needs `sync-release`, a rehearsal
   `sync-rehearsal`. In each:
   - leave "Prevent self-review" off while only one person could approve;
   - turn off "Allow administrators to bypass configured protection rules";
   - under "Deployment branches and tags" choose "Selected branches and tags",
     with one rule: the tag `sync-v*` for `sync-release`, and the branch `main`
     for `sync-rehearsal`. A workflow changed on another branch then can't use
     them.
2. Make sure that the organization allows public packages (its Settings,
   Packages, Package creation).
3. Expect the first release to stop in its `release` job: GitHub makes a new
   package private, and no server could pull the image. Then make
   `parishkit-sync` public (the package's settings, "Change visibility"; this
   can't be undone), and re-run that job. Later releases need none of this.

**The first release must have the command `parishkit-sync maintenance reason`** (task
13.5a of the [deployment plan](../specs/sync/deployment/tasks.md)). A server with a release
that lacks it can never be updated by hand: the update would turn maintenance mode on, and
could not tell afterwards that it was its own, so it would stay on. The image's smoke test
(`deploy/sync/smoke.sh`) runs the command, and fails without it.

## A release

Every merge of a Sync release pull request, and every rehearsal, needs the
Administrator's explicit approval, a note to Stewardship first, and must stay out of a
Stewardship release or deployment window.

1. **Rebuild the release pull request** on main's head:
   `gh workflow run release-please.yml -f product=sync`. It is titled
   `chore(release): release sync X.Y.Z` and holds the next version and the
   changelog
   ([Versioning and releases](../specs/intro/spec.md#versioning-and-releases)).
   Read both.
2. **Full CI on main's head:**
   `gh workflow run ci.yml --ref main -f product=sync` (titled
   "CI (sync: all)"), and wait for it to pass. Its `sync` gate, and so
   every Sync job under it (`sync-image` and `sync-process` among them), must
   be green. Dispatch `-f jobs=all` instead only
   when Stewardship also needs a run of that commit, so that a Sync release
   never races Stewardship's own release evidence.
3. **Dry run**, on the pull request's branch, which is main plus the new
   version (on main it would build the last released version):
   `gh workflow run sync-release.yml --ref release-please--branches--main--components--sync -f mode=dry-run`.
   It checks the version, the locks, the evidence and the vulnerability
   gate, builds the image, compares it with the commit, writes its SBOM and
   smoke-tests it. It also makes the release's files for a trial, with the
   image's ID in place of its digest. It signs and publishes nothing. If the
   vulnerability gate refuses, the run still goes through the other steps, and
   is red at its end: a release would stop at the gate.
4. **Merge the pull request**, with the Administrator's approval, while main
   has gained only documentation since step 2: the evidence covers the
   merge, which adds only the version files and the changelog. No script
   checks this one, so check by hand, just before merging, that:
   - it was built on main's head. If main has gained anything since step 1,
     repeat that step, or the newest changes are in no changelog:
     `gh api repos/OWNER/NAME/commits/HEAD_SHA -q '.parents[].sha'` prints
     main's head and nothing else, and the newest `release-please.yml` run
     that built it succeeded;
   - its required checks passed (`gh pr checks N --required`);
   - it merges as checked: `gh pr merge N --merge --match-head-commit HEAD_SHA`.

   Release Please then tags the merge commit and drafts the GitHub Release.
5. **Approve and watch** the "Sync release" run. After its checks and
   build, its `publish` job waits for a `sync-release` reviewer, for at most
   30 days. It is the run's only approval:
   - `publish` pushes the image, pulls it back by digest, compares it with the
     commit and smoke-tests it under Podman;
   - `sign` makes the release's files, signs the image, attests the image and
     each file, and verifies everything as the installer will;
   - `release` adds the files to the draft and publishes it (not marked
     Latest).

   If a job fails, see [below](#when-a-release-run-fails). If a newer release
   comes out while this one waits, refuse the approval: this one would be older.

### What a release publishes

| File | What it is |
| --- | --- |
| `release.json` | The release record: both images by digest, what it upgrades from, its updater |
| `parishkit-sync-install-X.Y.Z.pyz` | The installer |
| `parishkit-sync-install-X.Y.Z.sh` | The one-command script, which fetches and checks that installer |
| `SHA256SUMS` | The checksums of these three |
| `NAME.sigstore.json` beside each of the four | The signed proof of the workflow, tag and commit that made it |

The image goes to `ghcr.io/epiphany40223/parishkit-sync`, with its signature
and its two attestations.

## When a release run fails

First look whether the release is published:
`gh release view TAG --json isDraft`. A published one (`false`) stays as it
is, and any change goes into the next version. The workflow refuses to run
again for it.

Once a newer release is out, `publish`, `sign` and `release` refuse this one. It
stays unpublished.

Otherwise:

| What failed | What to do |
| --- | --- |
| `validate`, `build` or `publish-gate`, for a reason outside the code | Put it right, and re-run the failed jobs |
| `publish`: the approval was refused | To ask for it again, re-run the failed jobs, within 30 days of the run's start. Otherwise release the next version |
| `publish`, at the push | Re-run the failed jobs. An image that is there already is unsigned, and every installer refuses it |
| `sign` | Re-run the failed jobs. It signs the same image again and pushes none |
| Any job: "the release before X is Y, not Z" | Another release was published meanwhile. Re-run all jobs |
| `release`: nobody can pull the image | Make the package public, and re-run the job. The first release always stops here |
| `release`, at an upload | Re-run the job. A file that the draft already has must be the same one; if it isn't, the job stops and says what to delete |
| The code is wrong: the comparison, the smoke test, or any fault that stays | Leave the draft and the tag, and fix forward as [A release that fails after its tag](../specs/intro/spec.md#versioning-and-releases) says |

A run can be re-run for 30 days after it started, and what its jobs hand on
to each other is kept for 35. After that, release the next version instead.

A fix only in `deploy/sync/` or Sync's locks makes no release pull request by
itself
([What Release Please reads](../specs/intro/spec.md#what-release-please-reads)
says what to add).

## When the release refuses

The weekly Security scan (`security-scan.yml`) runs the same check on the
same scan of both images (#2516), so its `sync` or `sync-caddy` job fails,
with the same messages, on anything that would refuse a release: clear it
the same way, before the next release needs to.

- **Lock drift** ("refused: requirements/sync.txt: ..."): Stewardship's
  lock moved (a security bump, say). Regenerate Sync's lock with the
  command the refusal prints, in a pull request, and start again at step 2.
- **A vulnerability** ("refused: caddy: zlib ..."): move
  `deploy/sync/caddy-image` (or the Dockerfile's base, or a lock) to a
  fixed release. If no fix exists and the Administrator accepts the risk,
  add an entry to `deploy/sync/scan-accepted.json` in a pull request:

  ```json
  {
    "image": "caddy",
    "vulnerability": "CVE-2026-4738",
    "package": "zlib",
    "version": "1.3.2-r1",
    "accepted_on": "2026-12-01",
    "review_by": "2027-01-31",
    "reason": "Why the risk is accepted, and what will remove it"
  }
  ```

  Each entry covers one finding in one package at one installed version in
  one image, so a re-pin to a build that is still vulnerable is refused
  again until someone re-checks it. Past its `review_by` date an entry no
  longer accepts its finding: re-check it and move the date, or re-pin. An
  entry that matches no gated finding (a re-pin cleared it) refuses the
  release too ("the acceptance of ... matches no fixable High or Critical
  finding"): remove it. Both dates are UTC dates, as the release reads
  them.
- **No evidence** ("no full CI run for sync exists"): run a full Sync run
  that covers the tagged commit (on main while it differs only in
  documentation), then re-run the release.
- **Evidence across Stewardship's changes** (recheck: "... is no sync
  evidence"): a Stewardship change landed after the evidence run; run a full
  run on the tag (`gh workflow run ci.yml --ref sync-vX.Y.Z -f jobs=all`),
  then re-run the release.

## A rehearsal

A rehearsal proves signing, the registry attestations and the
verification commands without a release tag. It publishes only to
`ghcr.io/epiphany40223/parishkit-sync-rehearsal`, signed with `main`'s
identity, and makes no GitHub Release. It makes, attests and checks the
release's files too, and keeps them with the run. No installer accepts any of
it, since `main` signed it and no tag did. The package, and lines in
Sigstore's public log, stay. With the Administrator's approval:
`gh workflow run sync-release.yml --ref main -f mode=rehearsal`, then
approve the waiting `sync-rehearsal` deployment in the run. The
"Verify as the installer will" step must pass, including its check that
another release's identity is refused. The last step of `sign` warns if nobody
can pull the image, as after the first rehearsal: GitHub makes a new package
private.

## Checking a release by hand

With cosign (the version the workflow pins) and the release's
`release.json`, run the commands in the deployment spec's
[Verification](../specs/sync/deployment/spec.md#verification) section with
`ID` set to the spec's full signing identity ending in that release's exact
tag (`...sync-release.yml@refs/tags/sync-vX.Y.Z`), not the bare tag. The
same identity with a different tag must fail.
