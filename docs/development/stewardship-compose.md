# Stewardship Compose scaffold

[Developer overview](stewardship.md) ·
[Operations tasks](../tasks/stewardship/operations.md#ops-01-development-and-production-compose-topology)

This is the Phase 0 scaffold, not a usable campaign system or an approved
production deployment. HTTP serves intentional unavailable pages and liveness.
Readiness remains `503`. PostgreSQL and Valkey run independently; application
database/broker integration follows in Phase 1.

This scaffold is superseded for running the real application on a laptop: use
the [local laptop environment](../specs/stewardship/local-environment/spec.md)
instead, which runs the production-shaped deployment in a Linux VM.

## Local development

Install current maintained Docker Engine/Desktop with BuildKit enabled, the
Buildx plugin, current Docker Compose, Python 3.12+, and the
[development environment](stewardship.md). Run from the repository root. The same
Linux image runs on Linux hosts and Docker Desktop for macOS/Windows. Docker
must be allowed to share the checkout and runtime directory.

BuildKit is the supported build path; do not set `DOCKER_BUILDKIT=0` or rely on
the [deprecated legacy builder](https://docs.docker.com/engine/deprecated/#legacy-builder-for-linux-images).
The Dockerfile deliberately has no `# syntax=` directive: it uses only
instructions BuildKit's built-in frontend supports, so a build never pulls a
frontend image from Docker Hub (one fewer network and rate-limit dependency on
the production host). Add a pinned directive only if a future instruction
needs a newer frontend.
The checked baseline uses Docker 29.7.2, Buildx 0.36.0-desktop.1, and Compose
5.3.1. Compatibility with older Docker/Compose versions is not a project
requirement; no legacy JSON-output adapters are provided. Update tooling to
the validated baseline when older tooling fails these checks. The root ignore
policy below is defense in depth, not a promise of legacy-builder support.
The repository-root `.dockerignore`
provides a default-deny fallback when Dockerfile-specific exclusions are not
recognized. Its contents must stay synchronized with
`deploy/stewardship/Dockerfile.dockerignore`; normal tests enforce that equality.
Dockerfile-specific exclusions take
[precedence over root exclusions](https://docs.docker.com/build/concepts/context/#filename-and-location).
The root policy also applies to future builds from this checkout unless they
explicitly override it. Keep credentials out of allowlisted source/build inputs;
filename exclusions cannot recognize secrets embedded in those files.

The policy's last rule, `src/parishkit/sync/**`, keeps ParishKit Sync, a
separate product with its own image, out of the Stewardship image
([#2208](https://github.com/epiphany40223/parishkit/issues/2208)). It needs
the `/**`: a bare directory rule does not exclude files an earlier `!` rule
re-included. The development overlay bind-mounts the whole checkout `src/`
over `/app/src`, so pk-local containers still see `sync/`; the built image
does not, which `test_built_image_ships_stewardship_source_without_sync`
checks by running the image with no mounts.

Choose a new runtime directory outside the checkout whose parent already exists.
On Linux/macOS:

```sh
export PARISHKIT_ROOT=/absolute/path/to/new-stewardship-runtime
pk-stewardship prepare-development --runtime-root "$PARISHKIT_ROOT"
docker compose -f deploy/stewardship/compose.yaml -f deploy/stewardship/compose.development.yaml build web
docker compose -f deploy/stewardship/compose.yaml -f deploy/stewardship/compose.development.yaml up --wait web postgres valkey
```

In PowerShell, substitute these first two commands, followed by the same Compose
commands:

```powershell
$env:PARISHKIT_ROOT = 'C:/absolute/path/to/new-stewardship-runtime'
pk-stewardship prepare-development --runtime-root $env:PARISHKIT_ROOT
```

Provisioning refuses an existing target and generates a synthetic PostgreSQL
password file. With POSIX modes, directories are owner-only except the PostgreSQL
mount root, which allows traversal (0711), not listing or writing, by the
container's database UID. PostgreSQL 18 makes its nested database directory
owner-only; its vendor entrypoint does not change the mount root's ownership.
The enclosing host runtime tree remains owner-only (0700).
It creates no parish configuration, application keys, or provider credentials.
Protect the runtime directory with equivalent Windows ACLs. After partial
failure, inspect the newly created tree and choose another new target; the
command never deletes or replaces files.

Open `http://localhost:8000/`. `/admin/` and `/family/` return `503` until their
workflows exist. `/health/live` returns `200`; `/health/ready` returns `503`;
`/metrics` returns `404`. No login, provider calls, or application database writes
occur. Production ingress will deny these internal health/metrics URLs.

Web mounts only `src/` read-only at `/app/src`. Python changes trigger Django's
development reload; packaged template/static changes are visible to subsequent
reads. There is no whole-checkout mount. Dependencies/image instructions require
a rebuild. Never place credentials in package source files.

Set `STEWARDSHIP_HTTP_PORT` to change the localhost port (default `8000`). No
database or broker port is published. Application containers use non-root
numeric identities, an init process for signals, a read-only filesystem,
temporary `/tmp`, dropped capabilities, and no-new-privileges.
The development web command explicitly opts into `--bind-all-interfaces` inside
the container; the host port remains localhost-only. Direct host launches
without that flag listen only on `127.0.0.1:8000`. See the
[service command warning](../../scripts/pk-stewardship/README.md) before using
the opt-in outside Compose.

Stop without deleting durable data:

```sh
docker compose -f deploy/stewardship/compose.yaml -f deploy/stewardship/compose.development.yaml down
```

Restart with the same `PARISHKIT_ROOT`. Database/broker state survives container
replacement. Never use `run/persistent` for generic cleanup.

## Configuration and unfinished boundaries

All base stores default under `PARISHKIT_ROOT`, falling back to `/opt/parishkit`.
Paths must exist; Compose does not silently create missing bind-mount targets.
The scaffold offers explicit Compose inputs:

| Variable | Meaning |
| --- | --- |
| `STEWARDSHIP_POSTGRES_PATH` | PostgreSQL durable directory |
| `STEWARDSHIP_VALKEY_PATH` | Valkey durable directory |
| `STEWARDSHIP_CADDY_PATH` | Parent of Caddy `data/` and `config/` |
| `STEWARDSHIP_POSTGRES_PASSWORD_FILE` | Local PostgreSQL password file |
| `STEWARDSHIP_HTTP_PORT` | Localhost HTTP port |

These inputs are not a second parish configuration authority. OPS-02 will
connect the [typed CLI/YAML path model](stewardship-deployment.md) to Compose
rendering/provisioning, including media/config/export overrides, optional named
volumes, and service ownership validation. The development helper currently
provisions only the standard layout.

The topology reserves general worker, scheduler, configuration installer, one
credential-installer identity per secret target, isolated mail/backup workers,
token rotation, bootstrap, and migration. Only development web is implemented.
Pending identities have no data, authority, or secret mounts and exit `2` even
when explicitly invoked; they never claim jobs or report healthy. Ordinary
startup excludes `pending`, `bootstrap`, `migration`, and `token-key-rotation`
profiles. Valkey keeps protected mode enabled, with no application clients
until authenticated role-specific queue access exists.

ARC-06/OPS-02 will attach narrow mounts and queues alongside their enforcement.
OPS-04 owns bootstrap/online exclusion, migrations, and production validation.
Do not enable these profiles to bypass unfinished prerequisites.

## Production Compose is rendered, not checked in

There is no production overlay in `deploy/stewardship`. The
[operational runtime guide](../guides/stewardship-runtime.md) provisions a
production deployment from its typed YAML configuration, rendering the
complete topology (online services, offline bootstrap/migration profiles and
Caddy) into `config/services/compose*.json` under the runtime root, with
every application role on one immutable image
`ghcr.io/<owner>/<repository>/stewardship@sha256:<hex>`, as the
[release specification](../specs/stewardship/operations/spec.md#compose-files-and-images)
requires. For repository `example/parishkit`, the suffix is
`/parishkit/stewardship`: the first component is the GitHub repository (the
whole ParishKit suite) and the second is its stewardship application image. The release workflow publishes that image
from a tagged commit and records its digest in the GitHub Release; a
provisioned deployment moves to a newer digest with `retarget-image`, as the
[release image guide](../guides/stewardship-release-image.md) describes. The
`docker compose` command is never pointed at the checked-in files for
production. The checked-in [Caddyfile](../../deploy/stewardship/Caddyfile) is
the reference the rendered ingress follows; the runtime's own ingress tests
validate the rendered configuration.

Python, PostgreSQL, Valkey, and Caddy use multi-architecture image digests.
PostgreSQL 18 persists at `/var/lib/postgresql`, following its
[version-specific volume layout](https://hub.docker.com/_/postgres).
Build tools are pinned in `requirements/stewardship-build.txt`; the
application's dependencies use `requirements/stewardship.txt`, which holds no
test tools. The Dockerfile's `tests` stage adds `requirements/dev.txt` on top
of the application image for the in-image tests below; a build without
`--target` (every release, scan and deployment build) produces the application
image, its last stage (#2494). The application image is single-architecture
(`linux/amd64`) for v1; provenance, SBOM and multi-architecture publication
were [cut from v1](../plans/stewardship/v1-launch.md#cut-from-v1). Provenance
was added after launch (#392), and the weekly Security scan workflow checks
the images and locks for published vulnerabilities (#2427; see
[Supported dependency lines](stewardship.md#supported-dependency-lines)).

## Validation

Normal `python -m pytest` tests topology contracts without Docker or providers.
The host suite (the database shards in CI, or `validate` and
`stewardship-baseline` when the shards skip) is the unit suite's
only full run. The built image gets a smoke instead
([#2790](https://github.com/epiphany40223/parishkit/issues/2790)) of what only
the image can show; the opt-in checks below run it. They run the application
image (the image releases ship) directly, with no mounts and no network, and
check that:

- it installs exactly the packages and versions its two locks pin, plus
  parishkit and the base image's pip, so no development, Sync or Slack
  package (#2494);
- every shipped parishkit module (but Sync's) imports, except the CI-host
  tools and the standalone production settings, which must refuse;
- every console script `pyproject.toml` declares (but Sync's) answers
  `--help`;
- Django's system checks pass, warnings included, and
  `makemigrations --check` finds the shipped migrations complete;
- every source file the ignore policy admits is present, and Sync is absent;
- the upgrade's
  [host files](../specs/stewardship/operations/spec.md#compose-files-and-images) are the
  checkout's, byte for byte, root's and read-only, and the updater's zipapp
  beside them is a rebuild from the checkout, byte for byte (#3582);
- `pg_dump` and `pg_restore` are the PostgreSQL server's major version.

The lifecycle check runs `test_compose.IMAGE_TESTS` in the image's `tests`
stage: the few tests that need the image itself (the build-input freshness
test below, and the backup-key OpenSSL interoperability test, which needs the
image's OpenSSL 3.5, and chart rendering, whose output depends on the
image's fonts). Add a test there only when it needs the image. The
operational scenarios migrate and start the image's production profile
against PostgreSQL. To run the image tests by hand (Compose builds the
`tests` stage when it is missing; rebuild it after changing a build input):

```sh
docker compose -f deploy/stewardship/compose.yaml -f deploy/stewardship/compose.development.yaml build web tests
docker compose -f deploy/stewardship/compose.yaml -f deploy/stewardship/compose.development.yaml run --rm --no-deps tests <each IMAGE_TESTS node ID> --require-no-skips
```

The test-only profile mounts, read-only and file by file, only what
`IMAGE_TESTS` read: the shared conftests, those test modules and the test
modules they import, and the fixtures and the specification they read (a
structural test checks the import closure is covered), never credentials or
the Docker socket. CI's path classifier runs compose-core for any change
under these mounts, so keep them narrow
([#2800](https://github.com/epiphany40223/parishkit/issues/2800)); a test added
to `IMAGE_TESTS` brings its own mounts. It does not inherit host Compose-smoke flags, preventing
recursive orchestration. Every test bind explicitly disables host-path creation;
a missing source fails mounting instead of leaving an empty directory in the
checkout. Structural and all-profile rendering tests enforce this invariant.

The test service also mounts read-only checkout reference copies of `README.md`,
`pyproject.toml`, `requirements/stewardship.txt`,
`requirements/stewardship-build.txt`, `requirements/dev.txt`, `.dockerignore`,
`deploy/stewardship/Dockerfile`, and its `Dockerfile.dockerignore` under
`/app/checkout-build-inputs`.
`PARISHKIT_TEST_CHECKOUT_ROOT` enables a freshness test comparing those copies
byte-for-byte with immutable copies under `/app/baked-build-inputs`, which no
test mount overlays. Missing, unreadable, or different inputs
fail with a request to rebuild the development image; compared contents are not
printed. The original image metadata and installed dependencies stay intact.
Rebuild after changing any of these eight inputs, including documentation-only
README edits, before running the in-image tests. Host-only runs have no image
to compare; synthetic tests exercise both matching and stale/missing inputs.

Fixture files in mixed-use `scripts/` and `tools/` directories are enumerated
individually to exclude local operational artifacts. Dedicated specification,
plan, and deployment fixture trees are mounted as directories; never store
credentials or operational output in those trees.

The opt-in lifecycle check below passes each image test by its node ID with
`--require-no-skips` and compares the run's collection manifest with
`IMAGE_TESTS`, so a skipped, missing, extra or repeated test fails. Collection
errors, missing manifests, and empty collections fail closed. The run has its
own time limit, a guard against a hung container; a passing run prints its
elapsed time against that limit, and a timeout reports both.

Opt-in host checks render the development overlay and exercise a disposable
development project (build the image first); the rendered production topology
is validated by `test_operational_compose.py` under the runtime tests:

```sh
PARISHKIT_RUN_COMPOSE_TESTS=1 PARISHKIT_RUN_COMPOSE_SMOKE=1 python -m pytest tests/stewardship/test_compose.py -q -s
```

In PowerShell, set both variables through `$env:` before invoking pytest.

The `PARISHKIT_RUN_COMPOSE_TESTS` checks also validate the committed Caddy
template using the runtime renderer's pinned Caddy image
(`runtime_topology.CADDY_IMAGE`) and a synthetic hostname.
They run `caddy adapt --validate` and assert that all three internal-path 404
rules precede the catch-all proxy. The validation container has no network or
published ports, receives the template through stdin, and uses temporary Caddy
storage. This does not enable ingress or replace OPS-03's live boundary tests.
Image-freshness checks run the test service with temporary README, Dockerfile,
and both ignore-policy references, first matching and then deliberately stale,
and verify the rebuild diagnostic.
It never changes the checkout or starts application/provider services.
PostgreSQL traversal checks use Linux tmpfs with a different owner's UID to
exercise the pinned entrypoint's privilege drop, independent of Docker Desktop's
host bind-mount permission translation. They verify both the provisioned mode
and a deliberately inaccessible parent; no database or host mount is used.
Two additional build checks exercise the root and Dockerfile-specific ignore
files independently against synthetic allowed/private fixtures. They export a
scratch filesystem under pytest's temporary directory, without using real
credentials, pulling a base image, or publishing/loading an image.
The test uses a new UUID-named project and copied source tree, runs the in-image
tests, checks routes/log suppression, verifies reload without rebuilding,
recreates PostgreSQL/Valkey with synthetic records, verifies persistence,
rejects production web startup, and restarts web. It tears down only its own
containers/networks; synthetic host data remains under pytest's temporary
directory. It never prunes volumes, deletes host data, starts production Caddy,
requests a certificate, or contacts a provider.

The runtime container tests (each test file that skips unless
`PARISHKIT_RUN_RUNTIME_TESTS=1`) start real PostgreSQL, Valkey and Caddy
containers and Compose projects. The operational scenarios and the egress
probe run in the `stewardship-operational` job; compose-core's "Validate
operational runtime and provisioning" step runs the other six in two lanes
at once
([#3334](https://github.com/epiphany40223/parishkit/issues/3334)): the
database provisioning tests in one, the database layout, runtime
provisioning, ingress and broker tests and the release's upgrade proof
([#3496](https://github.com/epiphany40223/parishkit/issues/3496)) in the
other. Some pull requests
[leave that step out](../guides/stewardship-test-efficiency.md#compose-cores-two-long-steps-on-pull-requests).
Each lane is its own
pytest with its own temporary directory and time limit, its output lines
start with the lane's name, and the step fails if either lane fails. The
tests name their containers, volumes and Compose projects by UUID and
publish only ephemeral host ports, so two lanes on one Docker daemon do not
collide. Docker networks are the exception: all are created in the second
lane. The ingress and upgrade tests' subnets are fixed, and the layout tests
pick free subnets at run time by checking the networks that exist then, so a network
created in the other lane at the same moment (Compose and a plain
`docker network create` draw from Docker's default pools, which hold the
ingress test's) could take either. Keep any test that creates a Docker
network, itself or through Compose, in that lane. `test_database_gate.py`
checks that the lanes run every such file exactly once and that the
network-creating files share a lane. Locally, run them one
after another with `PARISHKIT_RUN_RUNTIME_TESTS=1 python -m pytest` and the
files' paths (build the development image first).
