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
   `sync-rehearsal`.
2. After the first push of each package (`parishkit-sync`, and
   `parishkit-sync-rehearsal` after a rehearsal), set its visibility to
   public in the organization's package settings, so VMs can pull without
   a token. GHCR creates packages private.

## A release

Every `sync-v*` tag push, and every rehearsal, needs the Administrator's
explicit approval, a note to Stewardship first, and must stay out of a
Stewardship release or deployment window.

1. **Set the version.** A pull request changes `VERSION` in
   `src/parishkit/sync/version.py` to the new X.Y.Z (semantic versioning;
   never lower than the last `sync-v*` tag).
2. **Full CI on main.** Once it has merged, while it is main's head:
   `gh workflow run ci.yml --ref main -f product=sync` (titled
   "CI (sync: all)"), and wait for it to pass. Its `sync` gate, and so
   every Sync job under it (`sync-image` and `sync-process` among them), must
   be green. Dispatch `-f jobs=all` instead only
   when Stewardship also needs a run of that commit, so that a Sync release
   never races Stewardship's own release evidence.
3. **Dry run.** `gh workflow run sync-release.yml --ref main -f mode=dry-run`.
   It checks the version, the locks, the evidence and the vulnerability
   gate, builds the image, writes its SBOM and smoke-tests it, and
   publishes nothing.
4. **Tag** the commit the dry run checked, with the Administrator's
   approval: `git tag -a sync-vX.Y.Z -m "ParishKit Sync X.Y.Z" COMMIT`, then
   `git push origin sync-vX.Y.Z`.
5. **Approve and watch** the "Sync release" run. After its checks and
   build, the publish job waits for a `sync-release` reviewer. It pushes,
   pulls the image back by digest and smoke-tests it under Podman, signs
   it, attests its provenance and SBOM, verifies all three as the installer
   will, and publishes a GitHub Release (not marked Latest) with
   `release.json`.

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
- **No evidence** ("no full CI run for sync exists"): run step 2 on the
  commit being tagged.
- **Evidence across Stewardship's changes** (recheck: "... is no sync
  evidence"): a Stewardship change landed after the evidence run; run step 2
  again on main's head and tag that commit.

## A rehearsal

A rehearsal proves signing, the registry attestations and the
verification commands without a release tag. It publishes only to
`ghcr.io/epiphany40223/parishkit-sync-rehearsal`, signed with `main`'s
identity. With the Administrator's approval:
`gh workflow run sync-release.yml --ref main -f mode=rehearsal`, then
approve the waiting `sync-rehearsal` deployment in the run. The
"Verify as the installer will" step must pass, including its check that
another release's identity is refused.

## Checking a release by hand

With cosign (the version the workflow pins) and the release's
`release.json`, run the commands in the deployment spec's
[Verification](../specs/sync/deployment/spec.md#verification) section with
`ID` set to the spec's full signing identity ending in that release's exact
tag (`...sync-release.yml@refs/tags/sync-vX.Y.Z`), not the bare tag. The
same identity with a different tag must fail.
