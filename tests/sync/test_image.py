"""Static checks of Sync's image definition (#2209; deployment spec).

These read the repository only, so they run in every Sync run. The built
image itself is checked by tests/sync/image (collected only where an image
was built) and by deploy/sync/smoke.sh.
"""

import difflib
import importlib.util
import json
import re
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy" / "sync"
DOCKERFILE = DEPLOY / "Dockerfile"
IGNORE = DEPLOY / "Dockerfile.dockerignore"
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
STEWARDSHIP = "src/parishkit/stewardship/"
SCAN = ROOT / ".github" / "workflows" / "security-scan.yml"
RELEASE = ROOT / ".github" / "workflows" / "sync-release.yml"
GRYPE_CONFIG = "deploy/sync/grype.yaml"
CADDY_SCAN = Path(__file__).with_name("fixtures") / "caddy-scan.json"


def load_affected():
    """tools/ci/affected.py, loaded by path as CI and release_evidence.py
    load it: its image_ships is the one reading of the ignore file, which
    CI's sync_image output and these tests share (#2209)."""
    spec = importlib.util.spec_from_file_location(
        "sync_image_affected", ROOT / "tools" / "ci" / "affected.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


affected = load_affected()


def ignore_lines():
    """The Sync ignore file's rules as written, comments and blanks dropped."""
    return [
        line
        for line in IGNORE.read_text().splitlines()
        if line and not line.startswith("#")
    ]


def admitted(path, rules=None):
    """Whether Docker's build context admits ``path`` (affected.image_ships
    under the Sync ignore file's rules, or the given ones)."""
    if rules is None:
        rules = affected.image_rules(ROOT)
    return affected.image_ships(path, rules)


def test_the_ignore_file_uses_only_syntax_the_simulation_follows():
    """Every rule is one image_rules understands; otherwise it would count
    every path as shipped, and these checks would test nothing."""
    assert affected.image_rules(ROOT) is not None
    assert len(affected.image_rules(ROOT)) == len(ignore_lines())


@pytest.fixture(scope="module")
def tracked():
    """The checkout's files that git does not ignore: a clean CI checkout's
    tracked files, plus new ones in a working tree not yet committed."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line]


@pytest.fixture(scope="module")
def context(tracked):
    """The tracked files Sync's build context admits."""
    rules = affected.image_rules(ROOT)
    return {path for path in tracked if admitted(path, rules)}


def test_the_ignore_file_denies_by_default_and_stewardship_last():
    """Default-deny first; Stewardship's package excluded after every rule
    that re-includes source, so no later rule can let it back in."""
    lines = ignore_lines()
    assert lines[0] == "**"
    assert lines[-1] == "src/parishkit/stewardship/**"


def test_the_context_holds_no_stewardship_file_and_nothing_unexpected(context):
    """Only packaging metadata, Sync's locks, package source and the host
    files the installer copies out (#2225) reach the build, and none of
    Stewardship's package (the Administrator's rule, #2208): never
    credentials, local configuration, tests or tools."""
    assert not [path for path in context if path.startswith(STEWARDSHIP)]
    allowed = {
        "pyproject.toml",
        "README.md",
        "requirements/sync.txt",
        "requirements/sync-build.txt",
        # The host files the installer copies out of the image (#2225).
        "deploy/sync/Caddyfile",
    }
    allowed |= {p for p in context if p.startswith("deploy/sync/host/")}
    stray = [p for p in context if p not in allowed and not p.startswith("src/")]
    assert not stray


def test_the_context_holds_every_sync_and_shared_package_file(tracked, context):
    """Every tracked file of the package outside Stewardship is in the
    build; a new kind of file (a data file, an image) fails here until the
    ignore file admits it, rather than going missing from the image."""
    package = [
        path
        for path in tracked
        if path.startswith("src/parishkit/") and not path.startswith(STEWARDSHIP)
    ]
    assert any(path.startswith("src/parishkit/sync/") for path in package)
    assert not [path for path in package if path not in context]


def test_every_host_file_is_in_the_context(tracked, context):
    """Every file under deploy/sync/host/ and the Caddyfile reach the
    build, so the image's COPY ships all of them (#2225); and nothing
    else of deploy/ does."""
    # The committed (or staged) host files: an untracked stray left in
    # host/ is not one, and the build rightly leaves it out.
    committed = subprocess.run(
        ["git", "ls-files", "--cached", "deploy/sync/host"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    host = [p for p in tracked if p in committed]
    assert host
    assert not [p for p in [*host, "deploy/sync/Caddyfile"] if p not in context]
    deploy = {p for p in context if p.startswith("deploy/")}
    assert deploy == {*host, "deploy/sync/Caddyfile"}


@pytest.mark.parametrize(
    "path",
    [
        "deploy/sync/host/.env",
        "deploy/sync/host/sub/x",
        "deploy/sync/host/sub/x.container",
        "deploy/sync/host/parishkit-sync.container.orig",
        "deploy/sync/host/parishkit-sync.container~",
        "deploy/sync/host/notes.txt",
        # A directory named like a shipped kind: Docker admits a directory's
        # contents when an admit rule matches the directory itself.
        "deploy/sync/host/x.container/secret.env",
        "deploy/sync/host/x.volume/x",
    ],
)
def test_a_stray_file_in_host_stays_out_of_the_build(path):
    """Only the shipped kinds of host file (quadlets: .container, .volume,
    .network) reach a build. A stray file left in host/ (a filled-in unit,
    a .env, an editor backup, a subdirectory) never does, even in a local
    build from a working tree, where untracked files are in the context."""
    rules = affected.image_rules(ROOT)
    assert rules is not None
    assert not admitted(path, rules)
    assert admitted("deploy/sync/host/parishkit-sync.container", rules)


def test_the_ignore_simulation_follows_docker(tmp_path):
    """The simulation's last-match-wins and parent-directory rules, and
    Docker's default: a path no rule matches is in the context."""

    def parsed(text):
        """affected.image_rules with ``text`` as the ignore file."""
        ignore = tmp_path / affected.SYNC_IMAGE_IGNORE
        ignore.parent.mkdir(parents=True, exist_ok=True)
        ignore.write_text(text)
        return affected.image_rules(tmp_path)

    rules = parsed("**\n!src/**/*.py\nsrc/a/**\n")
    assert admitted("src/b/c.py", rules)
    assert not admitted("src/b/c.pyc", rules)
    assert not admitted("src/a/c.py", rules)
    assert not admitted("README.md", rules)
    assert admitted("README.md", parsed("src/**\n"))
    # A rule may match only a parent directory of the path.
    assert admitted("src/b/c.py", parsed("**\n!src\n"))
    assert not admitted("src/a/c.py", parsed("**\n!src\nsrc/a\n"))
    # A one-segment "*" rule (as the host files' rule once was, #2225):
    # "*" stays within one segment, but a match on a parent directory
    # admits what is under it, as Docker does (checked with a BuildKit
    # build on 2026-12-01: deploy/sync/host/sub/b was in the context),
    # which is why the real rule names file kinds. A later rule still wins.
    host = parsed("**\n!deploy/sync/host/*\ndeploy/sync/host/b\n")
    assert admitted("deploy/sync/host/a.container", host)
    assert admitted("deploy/sync/host/sub/b", host)
    assert not admitted("deploy/sync/host/b", host)
    assert not admitted("deploy/sync/host", host)
    assert not admitted("deploy/sync/smoke.sh", host)
    # Syntax beyond the simulation ships everything, as does a missing
    # ignore file: CI then runs the image job. Docker would clean the
    # unclean forms first, or read "**" inside a segment differently.
    for unknown in (
        "[ab].py",
        "!src/",
        "/src",
        "src//a",
        "./src",
        "src/./a",
        "src/../a",
        ".",
        "src/**.pyc",
        "**a",
        " src",
    ):
        assert parsed(f"**\n{unknown}\n") is None, unknown
    assert affected.image_rules(tmp_path / "missing") is None
    assert affected.image_ships("anything", None)


def stages():
    """Split the Dockerfile into its stages, each a list of instructions.

    Continuation lines are joined, comments dropped.
    """
    text = re.sub(r"\\\n", " ", DOCKERFILE.read_text())
    result = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("FROM "):
            result.append([])
        result[-1].append(line)
    return result


def test_every_base_image_is_pinned_by_digest():
    """Both stages start from a digest, never a mutable tag."""
    bases = [stage[0].split()[1] for stage in stages()]
    assert len(bases) == 2
    for base in bases:
        assert base.startswith("python:3.12") and DIGEST.search(base), base


def test_the_final_stage_is_slim_locked_and_unprivileged():
    """No package manager installs or build tools, hash-locked dependencies,
    pip removed, a non-root user, and parishkit-sync as the entry point.

    The one apt use is the security upgrade (#2692): it only moves packages
    the base already has, removes its lists, and runs before the user
    switch."""
    final = stages()[-1]
    text = "\n".join(final)
    apt = [" ".join(line.split()) for line in final if "apt-get" in line]
    assert apt == [
        "RUN apt-get -o Acquire::Retries=5 update"
        " && apt-get -o Acquire::Retries=5 upgrade -y --no-install-recommends"
        " && rm -rf /var/lib/apt/lists/*"
    ], apt
    assert text.index("upgrade -y") < text.index("USER ")
    assert "hatchling" not in text
    assert "--require-hashes -r /tmp/sync.txt" in text
    assert "--no-deps /tmp/wheels/" in text
    # pip check reconciles the wheel's own requirements with the lock
    # before pip goes; then the other tools' console scripts go too.
    assert text.index("pip check") < text.index("pip uninstall --yes pip")
    assert "find /usr/local/bin -name 'pk-*' -delete" in text
    assert final[-3:] == [
        "EXPOSE 8000",
        'ENTRYPOINT ["parishkit-sync"]',
        'CMD ["serve"]',
    ]
    users = [line for line in final if line.startswith("USER ")]
    assert users == ["USER 10001:10001"]
    # Only the wheel comes from the builder stage.
    froms = [line for line in final if "--from=" in line]
    assert froms == ["COPY --from=build /wheels/ /tmp/wheels/"]


def test_the_build_refuses_a_version_other_than_syncs():
    """VERSION has no default and the builder stage checks it against
    version.py, so the version label always matches --version."""
    build, final = stages()
    assert "ARG VERSION" in final and "ARG VERSION" in build
    check = next(line for line in build if "version.py" in line)
    assert 'runpy.run_path("src/parishkit/sync/version.py")["VERSION"]' in check
    assert '"${VERSION}" != "${found}"' in check and "exit 1" in check


def test_the_caddy_pairing_is_a_required_digest_label():
    """The label the installer and updater read names a digest, and the
    build refuses to run without one."""
    text = "\n".join(stages()[-1])
    assert 'io.parishkit.sync.caddy-image="${CADDY_IMAGE}"' in text
    assert 'test -n "${CADDY_IMAGE}"' in text
    assert "*@sha256:*" in text


def test_every_copied_source_is_in_the_context(context):
    """Each COPY source exists in the build context the ignore file leaves."""
    for stage in stages():
        for line in stage:
            if not line.startswith("COPY ") or "--from=" in line:
                continue
            # Flags (any --word) are not sources.
            words = [w for w in line.split()[1:-1] if not w.startswith("--")]
            for source in words:
                prefix = source.rstrip("/")
                assert any(
                    p == prefix or p.startswith(prefix + "/") for p in context
                ), source


def test_the_caddy_pin_is_one_digest_reference():
    """deploy/sync/caddy-image is one line: Caddy 2, by digest."""
    text = (DEPLOY / "caddy-image").read_text()
    assert text.endswith("\n") and text.count("\n") == 1
    assert re.fullmatch(
        r"docker\.io/library/caddy:2\.\d+\.\d+@sha256:[0-9a-f]{64}", text.strip()
    )


def caddy_global_block(text):
    """The Caddyfile's global options block: the lines from its opening
    bare ``{`` to the first line that is a bare ``}``."""
    lines = text.splitlines()
    start = lines.index("{")
    return lines[start : lines.index("}", start) + 1]


GLOBAL_BLOCK = ["{", "\tadmin off", "\tservers {", "\t\tprotocols h1 h2", "\t}", "}"]


def test_production_caddy_takes_no_global_option_from_the_environment():
    """The global block is exactly admin off and HTTP/3 off (#2225: TCP
    only, no Alt-Svc): no {$...} placeholder, so no environment variable
    can add a global option (metrics, say) to the production
    configuration."""
    text = (DEPLOY / "Caddyfile").read_text()
    assert caddy_global_block(text) == GLOBAL_BLOCK


def test_the_smoke_tests_caddyfile_differs_only_by_local_certs(tmp_path):
    """smoke.sh runs the production Caddyfile with exactly one line added,
    local_certs in the global block, and mounts that copy, not the file."""
    smoke = (DEPLOY / "smoke.sh").read_text()
    (program,) = re.findall(r"^SMOKE_CADDYFILE_AWK='([^']*)'$", smoke, re.MULTILINE)
    production = (DEPLOY / "Caddyfile").read_text()
    copy = subprocess.run(
        ["awk", program, str(DEPLOY / "Caddyfile")],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    added = [
        line
        for line in difflib.ndiff(production.splitlines(), copy.splitlines())
        if not line.startswith("  ") and not line.startswith("? ")
    ]
    assert added == ["+ \tlocal_certs"]
    assert caddy_global_block(copy) == [
        *GLOBAL_BLOCK[:2],
        "\tlocal_certs",
        *GLOBAL_BLOCK[2:],
    ]
    assert '-v "$WORK/Caddyfile:/etc/caddy/Caddyfile:ro"' in smoke
    assert "$HERE/Caddyfile:/etc/caddy" not in smoke
    assert "SYNC_CADDY_TEST_OPTIONS" not in smoke
    # Without an admin off line the copy fails rather than run unchanged.
    plain = tmp_path / "Caddyfile"
    plain.write_text("{\n}\n")
    refused = subprocess.run(
        ["awk", program, str(plain)], capture_output=True, timeout=30
    )
    assert refused.returncode != 0


def test_the_caddyfile_terminates_tls_and_proxies_to_sync():
    """Caddy gets real certificates for the portal's name (no internal TLS),
    sends HSTS, serves static files and proxies everything else to Sync; its
    admin API is off."""
    text = (DEPLOY / "Caddyfile").read_text()
    code = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    assert "admin off" in code
    assert "tls internal" not in code and "local_certs" not in code
    assert "{$SYNC_HOST} {" in code
    assert 'header Strict-Transport-Security "max-age=31536000"' in code
    assert "reverse_proxy {$SYNC_UPSTREAM}" in code
    static = code[code.index("handle /static/* {") : code.index("handle {")]
    assert "root * /srv" in static and "file_server" in static
    # Only hashed copies are immutable; unhashed originals change per release.
    assert "@hashed path_regexp \\.[0-9a-f]{12}\\.[A-Za-z0-9]+$" in static
    assert (
        'header @hashed Cache-Control "public, max-age=31536000, immutable"' in static
    )
    assert static.count("immutable") == 1


def requirement_names(lines):
    """Normalized distribution names from requirement strings."""
    names = set()
    for line in lines:
        match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
        if match:
            names.add(re.sub(r"[-_.]+", "-", match.group(1)).lower())
    return names


def locked(name):
    """Map each pin in a requirements/ lock to whether every pin has hashes."""
    text = (ROOT / "requirements" / name).read_text()
    entries = re.split(r"\n(?=[A-Za-z0-9])", text.split("\n", 2)[2])
    pins = {}
    for entry in entries:
        match = re.match(r"([A-Za-z0-9._-]+)==\S+", entry)
        if match:
            pins[re.sub(r"[-_.]+", "-", match.group(1)).lower()] = (
                "--hash=sha256:" in entry
            )
    return text, pins


def test_the_runtime_lock_is_hashed_and_holds_only_syncs_dependencies():
    """requirements/sync.txt is compiled from the base dependencies and the
    sync extra alone, every pin hashed, and holds no dependency that only
    Stewardship's (or another) extra names."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    text, pins = locked("sync.txt")
    command = text.splitlines()[1].split()
    # The sync extra alone, never --all-extras (Stewardship's condition):
    # one --extra, and it is sync.
    assert command.count("--extra") == 1
    assert command[command.index("--extra") + 1] == "sync"
    assert "--all-extras" not in text and "--generate-hashes" in command
    assert pins and all(pins.values())
    wanted = requirement_names(
        project["dependencies"] + project["optional-dependencies"]["sync"]
    )
    assert wanted <= pins.keys()
    others = set()
    for extra, requirements in project["optional-dependencies"].items():
        if extra not in ("sync", "dev"):
            others |= requirement_names(requirements)
    assert not (others - wanted) & pins.keys()


def test_the_runtime_lock_satisfies_pyprojects_specifiers():
    """Each locked version is inside pyproject's specifier for it (the base
    dependencies and the sync extra, on the image's Linux and Python 3.12),
    so a raised floor in pyproject that the lock missed fails here, not in
    the image, where the wheel is installed with --no-deps."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    environment = {"sys_platform": "linux", "python_version": "3.12"}
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    pinned = {
        canonicalize_name(match[1]): match[2]
        for match in re.finditer(
            r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)",
            (ROOT / "requirements" / "sync.txt").read_text(),
            re.M,
        )
    }
    for value in project["dependencies"] + project["optional-dependencies"]["sync"]:
        requirement = Requirement(value)
        if requirement.marker and not requirement.marker.evaluate(environment):
            continue
        version = pinned[canonicalize_name(requirement.name)]
        assert requirement.specifier.contains(version, prereleases=True), (
            f"{requirement} but requirements/sync.txt pins {version}"
        )


def test_the_build_lock_holds_the_build_backend_hashed():
    """The builder stage installs exactly pyproject's build requirements,
    hashed."""
    build = tomllib.loads((ROOT / "pyproject.toml").read_text())["build-system"]
    source = (ROOT / "requirements" / "sync-build.in").read_text().splitlines()
    assert requirement_names(
        [line for line in source if not line.startswith("#")]
    ) == requirement_names(build["requires"])
    _, pins = locked("sync-build.txt")
    assert requirement_names(build["requires"]) <= pins.keys()
    assert all(pins.values())


def ci_constraint():
    """The lock CI's requirements.txt is constrained by (its ``-c`` line),
    which is what Sync's tests run on: requirements/dev.txt since #2494.
    Sync's lock follows it rather than naming a file."""
    lines = (ROOT / "requirements.txt").read_text().splitlines()
    constraints = [line.split()[1] for line in lines if line.startswith("-c ")]
    assert len(constraints) == 1, constraints
    return constraints[0]


# The build backend lock CI installs before requirements.txt (sync-tests'
# install step); #2494 left it shared.
CI_BUILD_LOCK = "requirements/stewardship-build.txt"


@pytest.mark.parametrize(
    "sync,constraint",
    [("sync.txt", ci_constraint), ("sync-build.txt", lambda: CI_BUILD_LOCK)],
)
def test_the_image_locks_are_constrained_to_what_syncs_ci_installs(sync, constraint):
    """Sync's CI installs requirements.txt (and the build lock), so each
    Sync lock is compiled with ``-c`` on the same lock, and the image ships
    the versions Sync was tested with. Equal pins are checked when a release
    is cut, not here, so a Stewardship lock bump never fails on a Sync file
    (#2209)."""
    command = (ROOT / "requirements" / sync).read_text().splitlines()[1].split()
    assert command[command.index("-c") + 1] == constraint()


def run_smoke(*args):
    """Run smoke.sh with arguments it must refuse before touching a runtime."""
    return subprocess.run(
        ["bash", str(DEPLOY / "smoke.sh"), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        # No container runtime is reachable: a refusal must come first.
        env={"PATH": "/usr/bin:/bin", "SYNC_IMAGE_RUNTIME": "false"},
    )


def test_the_smoke_test_is_executable_strict_and_refuses_tags():
    """The smoke test runs an image only by digest or ID, never a tag."""
    script = DEPLOY / "smoke.sh"
    assert script.stat().st_mode & stat.S_IXUSR
    lines = script.read_text().splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    assert "set -euo pipefail" in lines
    refused = run_smoke("ghcr.io/epiphany40223/parishkit-sync:latest", "0.1.0")
    assert refused.returncode == 2
    assert "not a digest reference" in refused.stderr
    # Too few arguments is a usage error.
    usage = run_smoke("sha256:" + "0" * 64)
    assert usage.returncode == 2 and "usage:" in usage.stderr
    # A digest reference or an image ID gets past validation, to the first
    # runtime call (here a runtime that always fails).
    for image in ("ghcr.io/epiphany40223/parishkit-sync@sha256:" + "0" * 64,
                  "sha256:" + "0" * 64):  # fmt: skip
        accepted = run_smoke(image, "0.1.0")
        assert accepted.returncode == 1, accepted.stderr
        assert "--version exited with status 1" in accepted.stderr


def test_the_smoke_cleanup_removes_each_container_and_volume_alone(tmp_path):
    """A failed run still removes everything it may have created, one
    runtime call per object: Podman 4.9 refuses a whole ``rm`` when one name
    in it is missing, and then removes none (#2225 found the servers, their
    volumes and network left running). The stand-in runtime here behaves
    that way, refusing any rm of more than one name."""
    calls = tmp_path / "calls"
    runtime = tmp_path / "runtime"
    runtime.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {calls}\n'
        'case "$1 $2" in run\\ *) exit 1 ;; esac\n'
        '[ "$1" = rm ] && [ $# -gt 3 ] && exit 1\n'
        "exit 0\n"
    )
    runtime.chmod(0o755)
    done = subprocess.run(
        ["bash", str(DEPLOY / "smoke.sh"), "sha256:" + "0" * 64, "0.1.0"],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "SYNC_IMAGE_RUNTIME": str(runtime)},
    )
    assert done.returncode == 1 and "--version exited" in done.stderr
    made = calls.read_text().splitlines()
    tag = re.search(r"--name (pk-sync-smoke-\d+)-version", made[0]).group(1)
    removed = [line for line in made if line.startswith(("rm ", "volume rm "))]
    containers = ["version", "create-key", "migrate", "collectstatic", "sync", "caddy"]
    volumes = ["data", "static", "keys", "caddy-data", "caddy-config"]
    assert removed == [f"rm -fv {tag}-{name}" for name in containers] + [
        f"volume rm {tag}-{name}" for name in volumes
    ]
    assert f"network rm {tag}-net" in made


def test_every_smoke_runtime_call_is_bounded_and_logged():
    """Every container-runtime call runs under a time limit with a kill
    after it (``limited``, or ``quietly`` for best-effort calls), and each
    limit's expiry reports what, the limit and the time spent (the
    timeout-logging rule), so a wedged runtime cannot hang the job."""
    text = (DEPLOY / "smoke.sh").read_text()
    logical = re.sub(r"\\\n\s*", " ", text).splitlines()
    # Lines that run the runtime ("$RT" followed by a subcommand).
    calls = [line for line in logical if re.search(r'"\$RT" [a-z]', line)]
    assert calls
    unbounded = [
        line
        for line in calls
        if not re.search(r"\b(limited|quietly) ", line)
        and not line.lstrip().startswith("#")
    ]
    assert not unbounded
    assert 'timed out (limit ${limit}s, elapsed $((SECONDS - start))s)"' in text
    assert 'echo "smoke: $what timed out (limit ${limit}s, elapsed' in text
    assert re.search(
        r"limit \$\{HEALTH_LIMIT\}s, elapsed \$\(\(SECONDS - start\)\)s", text
    )


def smoke_function(name):
    """A shell function's definition from smoke.sh, as text."""
    text = (DEPLOY / "smoke.sh").read_text()
    (body,) = re.findall(rf"^{name}\(\) {{\n.*?^}}\n", text, re.M | re.S)
    return body


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("sleep 30", "smoke: FAIL: reading it timed out (limit 1s, elapsed"),
        ("false", "smoke: FAIL: reading it exited with status 1"),
    ],
)
def test_a_redirected_call_still_reports_its_failure(tmp_path, command, expected):
    """A bounded call whose output goes to a file (the log read) still says
    what failed, or what timed out with its limit and the time spent, on
    the script's stderr: fail writes to fd 3, saved at the start, not into
    the file that cleanup deletes."""
    assert "\nexec 3>&2\n" in (DEPLOY / "smoke.sh").read_text()
    script = "\n".join(
        [
            "set -euo pipefail",
            "exec 3>&2",
            "KILL_GRACE=1",
            smoke_function("fail"),
            smoke_function("timed_out"),
            smoke_function("limited"),
            f'limited "reading it" 1 {command} >"{tmp_path}/out" 2>&1',
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 1
    assert expected in done.stderr


@pytest.mark.parametrize(
    ("exec_status", "expected"),
    [
        ("exit 1", None),
        # Podman's non-fatal warning, as it prints it on a terminal and to a
        # file or pipe (a real rootless Podman 4.9 warning).
        (
            "echo 'WARN[0000] The cgroupv2 manager is set to systemd but there is"
            " no systemd user session available' >&2; exit 1",
            None,
        ),
        (
            'echo \'time="2026-12-01T16:00:00Z" level=warning msg="The cgroupv2'
            " manager is set to systemd but there is no systemd user session"
            " available\"' >&2; exit 1",
            None,
        ),
        # A warning cannot hide a real error after it.
        (
            "echo 'WARN[0000] cgroup notice' >&2;"
            " echo 'Error response from daemon: x' >&2; exit 1",
            "did not run: WARN[0000] cgroup notice",
        ),
        (
            "echo 'Error response from daemon: x' >&2; exit 1",
            "did not run: Error response from daemon: x",
        ),
        ("exit 0", "smoke: FAIL: Caddy's health check passed with Caddy stopped"),
        ("exit 125", "exited with status 125, not the check's own failure (1)"),
        ("exec sleep 30", "exited with status 124, not the check's own failure"),
    ],
)
def test_caddys_check_must_fail_on_its_own_against_a_stopped_caddy(
    tmp_path, exec_status, expected
):
    """smoke.sh's stopped-Caddy step passes only when the check itself fails
    (status 1, nothing on stderr): a check that passes, a runtime that
    cannot run it (125, or docker's status 1 with an error) or a check that
    outlasts the unit's HealthTimeout (124, reported with its limit) fails
    the run. Caddy is resumed in every case."""
    (tmp_path / "host").mkdir()
    (tmp_path / "work").mkdir()
    unit = "host/parishkit-sync-caddy.container"
    (tmp_path / unit).write_text(
        re.sub(
            r"^HealthTimeout=.*$",
            "HealthTimeout=1s",
            (DEPLOY / unit).read_text(),
            flags=re.M,
        )
    )
    calls = tmp_path / "calls"
    runtime = tmp_path / "runtime"
    runtime.write_text(
        "#!/bin/sh\n"
        f'echo "$1 $2 $3 $4" >> {calls}\n'
        f'[ "$1" = exec ] && {{ {exec_status}; }}\n'
        "exit 0\n"
    )
    runtime.chmod(0o755)
    script = "\n".join(
        [
            "set -euo pipefail",
            "exec 3>&2",
            f"KILL_GRACE=1 CALL_LIMIT=10 RT={runtime} TAG=t HERE={tmp_path}"
            f" WORK={tmp_path}/work",
            *(
                smoke_function(name)
                for name in (
                    "fail",
                    "timed_out",
                    "limited",
                    "quietly",
                    "unit_value",
                    "caddy_check_fails_when_stopped",
                )
            ),
            "caddy_check_fails_when_stopped",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60
    )
    made = calls.read_text().splitlines()
    assert made[0] == "kill --signal STOP t-caddy"
    assert made[1].startswith("exec t-caddy sh -c")
    assert made[2] == "kill --signal CONT t-caddy"
    if expected is None:
        assert done.returncode == 0, done.stderr
    else:
        assert done.returncode == 1
        assert expected in done.stderr
    if "sleep" in exec_status:
        assert "against a stopped Caddy timed out (limit 1s, elapsed" in done.stderr


def scan_configuration(script, image):
    """The grype options the Security scan's step chooses for one matrix
    entry, by running the step's own selection (its case statement) in bash."""
    lines = script.splitlines()
    start = next(
        i for i, line in enumerate(lines) if line.strip() == 'case "${IMAGE}" in'
    )
    end = next(i for i, line in enumerate(lines) if line.strip() == "esac")
    selection = "\n".join(lines[start : end + 1])
    result = subprocess.run(
        ["bash", "-c", selection + '\nprintf "%s\\n" "${config[@]}"'],
        env={"IMAGE": image, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return result.stdout.split()


def test_syncs_scans_read_only_syncs_grype_configuration():
    """Every matrix entry passes its product's grype configuration
    explicitly: Sync's two entries deploy/sync/grype.yaml, which ignores
    nothing, and every Stewardship entry .grype.yaml, its own justified
    ignores (#2450), plus the postgres entry's own file (#2692). Without
    --config grype reads any .grype.yaml in the checkout root, so
    Stewardship's accepted risks would apply to Sync; a Sync acceptance is
    the Administrator's, in scan-accepted.json, which the Sync entries'
    acceptance check reads (#2516; tested below)."""
    assert yaml.safe_load((ROOT / GRYPE_CONFIG).read_text()) == {"ignore": []}
    job = yaml.safe_load(SCAN.read_text())["jobs"]["images"]
    entries = job["strategy"]["matrix"]["image"]
    assert {"sync", "sync-caddy"} <= set(entries)
    (step,) = [step for step in job["steps"] if step.get("name") == "Scan the image"]
    script = step["run"]
    for image in ("sync", "sync-caddy"):
        assert scan_configuration(script, image) == ["--config", GRYPE_CONFIG]
    for image in set(entries) - {"sync", "sync-caddy"}:
        assert scan_configuration(script, image) == stewardship_config(image)
    scans = [
        line.strip()
        for line in script.splitlines()
        if line.strip().startswith("grype ") and line.strip() != "grype db update"
    ]
    # The summary's full report, Sync's JSON report for the acceptance
    # check, and Stewardship's table gate (#2516).
    assert len(scans) == 3
    for scan in scans:
        assert scan.startswith('grype "docker:${REFERENCE}" "${config[@]}" ')


# ---------------------------------------------------------------------------
# The Security scan's step, run as GitHub runs it, against a fake grype (#2516).

REFERENCE = "registry.test/image@sha256:" + "0" * 64
# Stewardship's per-image grype files, read after .grype.yaml by that image's
# entry alone (#2692).
STEWARDSHIP_IMAGE_CONFIG = {"postgres": "deploy/stewardship/grype-postgres.yaml"}


def stewardship_config(image):
    """The grype options a Stewardship entry passes: .grype.yaml, then the
    image's own file if it has one."""
    extra = STEWARDSHIP_IMAGE_CONFIG.get(image)
    return ["--config", ".grype.yaml", *(["--config", extra] if extra else [])]


def stewardship_calls(image):
    """What a Stewardship entry's step runs, unchanged by #2516: the
    summary's full report, then grype's own gate on fixable High and
    Critical findings, both with Stewardship's configuration."""
    config = " ".join(stewardship_config(image))
    return [
        "grype db update",
        f"grype docker:{REFERENCE} {config} --show-suppressed --output table",
        f"grype docker:{REFERENCE} {config} --only-fixed --fail-on high --output table",
    ]


FAKE_GRYPE = """#!/bin/sh
# Records each call, then answers as grype would: the JSON report for
# --output json, a table otherwise, and FAKE_GATE_STATUS for a --fail-on gate.
# FAKE_JSON_MODE makes the JSON scan fail (exit 3, no output), print nothing,
# print malformed JSON, or print JSON with no matches list.
printf 'grype %s\\n' "$*" >> "$FAKE_CALLS"
case "$*" in
  *"--output json"*)
    case "${FAKE_JSON_MODE:-report}" in
      fail) exit 3 ;;
      empty) ;;
      malformed) echo "{not json" ;;
      nomatches) echo "{}" ;;
      *) cat "$FAKE_REPORT" ;;
    esac
    ;;
  *--fail-on*) echo "table gate"; exit "${FAKE_GATE_STATUS:-0}" ;;
  *) echo "full table" ;;
esac
"""


def scan_step():
    """The Security scan's "Scan the image" step."""
    job = yaml.safe_load(SCAN.read_text())["jobs"]["images"]
    (step,) = [step for step in job["steps"] if step.get("name") == "Scan the image"]
    return step


def run_scan_step(
    tmp_path, image, report=None, accepted=None, gate_status=0, json_mode="report"
):
    """Run the Security scan's "Scan the image" step for one matrix entry
    exactly as GitHub runs it (its own script, under ``bash -e``), in a copy
    of the files it reads, with a fake grype that records its calls and
    prints REPORT (grype JSON) for a JSON scan, and a python3 that records
    its call and runs the real interpreter. The step's own command lines
    run unchanged: release_check.py's default acceptance file is the copy's
    deploy/sync/scan-accepted.json, the committed one unless ACCEPTED (a
    replacement {"accepted": [...]} document) is given. JSON_MODE is the
    fake grype's FAKE_JSON_MODE (see FAKE_GRYPE).

    Returns (completed process, calls in order, the run summary).
    """
    tree = tmp_path / "checkout"
    (tree / "deploy" / "sync").mkdir(parents=True)
    for name in ("release_check.py", "grype.yaml", "scan-accepted.json"):
        shutil.copy(DEPLOY / name, tree / "deploy" / "sync" / name)
    if accepted is not None:
        (tree / "deploy" / "sync" / "scan-accepted.json").write_text(
            json.dumps(accepted)
        )
    reports = tmp_path / "report.json"
    reports.write_text(json.dumps({"matches": []} if report is None else report))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "grype").write_text(FAKE_GRYPE)
    (bin_dir / "python3").write_text(
        "#!/bin/sh\n"
        'printf \'python3 %s\\n\' "$*" >> "$FAKE_CALLS"\n'
        f'exec "{sys.executable}" -I "$@"\n'
    )
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(scan_step()["run"])
    (tmp_path / "runner").mkdir()
    calls, summary = tmp_path / "calls.txt", tmp_path / "summary.md"
    calls.touch()
    summary.touch()
    done = subprocess.run(
        ["bash", "-e", str(script)],
        cwd=tree,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "IMAGE": image,
            "REFERENCE": REFERENCE,
            "RUNNER_TEMP": str(tmp_path / "runner"),
            "GITHUB_STEP_SUMMARY": str(summary),
            "FAKE_CALLS": str(calls),
            "FAKE_REPORT": str(reports),
            "FAKE_GATE_STATUS": str(gate_status),
            "FAKE_JSON_MODE": json_mode,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done, calls.read_text().splitlines(), summary.read_text()


def caddy_report():
    """The committed grype JSON scan of Sync's pinned Caddy image, whose 24
    fixable High and Critical findings scan-accepted.json accepts."""
    return json.loads(CADDY_SCAN.read_text())


def committed_acceptances(**changes):
    """scan-accepted.json's entries, each with CHANGES applied: review_by
    moved past any real date keeps these tests independent of the day they
    run (the committed entries are due for review on a fixed date)."""
    entries = json.loads((DEPLOY / "scan-accepted.json").read_text())["accepted"]
    return [{**entry, **changes} for entry in entries]


STILL_ACCEPTED = {"review_by": "2999-12-31"}


def test_the_step_is_the_same_for_every_event():
    """The weekly scheduled run, a manual run and a pull request's run all
    run the same job and step, with nothing that depends on the event, so
    the tests below show what the Monday run does."""
    workflow = yaml.safe_load(SCAN.read_text())
    triggers = workflow[True]  # PyYAML reads the bare key "on" as True.
    assert set(triggers) == {"schedule", "workflow_dispatch", "pull_request"}
    job = workflow["jobs"]["images"]
    assert "if" not in job
    for step in job["steps"]:
        # A step may depend on the matrix entry (Sync's Python), never on
        # the event or anything else in the github context.
        assert "github." not in step.get("if", "")
        assert "github.event" not in json.dumps(step)
    # A change to the check or to the acceptances runs the scan.
    paths = triggers["pull_request"]["paths"]
    assert {"deploy/sync/release_check.py", "deploy/sync/scan-accepted.json"} <= set(
        paths
    )


def test_stewardships_scan_entries_are_unchanged(tmp_path):
    """Each Stewardship entry still runs only grype, with .grype.yaml, and
    grype's own --fail-on gate decides the step; the acceptance check is
    Sync's alone."""
    job = yaml.safe_load(SCAN.read_text())["jobs"]["images"]
    stewardship = set(job["strategy"]["matrix"]["image"]) - {"sync", "sync-caddy"}
    assert stewardship == {"application", "postgres", "valkey", "caddy"}
    # Their steps are the ones they had before #2516: the Python set-up is
    # Sync's alone (test_python_is_pinned_for_syncs_entries_only).
    assert [step["name"] for step in job["steps"] if "if" not in step] == [
        "Check out repository",
        "Install grype",
        "Pull Docker Hub images through a mirror",
        "Build or pull the image",
        "Scan the image",
    ]
    for image in sorted(stewardship):
        for gate_status in (0, 1):
            done, calls, summary = run_scan_step(
                tmp_path / f"{image}-{gate_status}", image, gate_status=gate_status
            )
            assert done.returncode == gate_status, done.stderr
            assert calls == stewardship_calls(image)
            assert summary.startswith(f"### {image}: `{REFERENCE}`")
            assert "Acceptance check" not in summary


def test_python_is_pinned_for_syncs_entries_only():
    """Sync's two entries run the acceptance check on Python 3.12 from the
    same setup-python pin as sync-release.yml, not on the runner image's
    python3; the step's condition leaves Stewardship's entries out."""
    job = yaml.safe_load(SCAN.read_text())["jobs"]["images"]
    (step,) = [step for step in job["steps"] if "if" in step]
    assert step["name"] == "Set up Python"
    assert set(re.findall(r"matrix\.image == '([\w-]+)'", step["if"])) == {
        "sync",
        "sync-caddy",
    }
    assert step["if"] == "matrix.image == 'sync' || matrix.image == 'sync-caddy'"
    assert step["with"] == {"python-version": "3.12"}
    release = [
        s["uses"]
        for job in yaml.safe_load(RELEASE.read_text())["jobs"].values()
        for s in job["steps"]
        if s.get("uses", "").startswith("actions/setup-python@")
    ]
    assert release and set(release) == {step["uses"]}
    names = [s["name"] for s in job["steps"]]
    assert names.index("Set up Python") < names.index("Scan the image")


@pytest.mark.parametrize("image", ["sync", "sync-caddy"])
@pytest.mark.parametrize("json_mode", ["fail", "empty", "malformed", "nomatches"])
def test_syncs_scan_entries_fail_closed(tmp_path, image, json_mode):
    """A JSON scan that fails stops the step before the acceptance check
    runs; an empty or malformed report, or one with no matches list, is
    refused. None of them may read as a clean scan."""
    done, calls, _summary = run_scan_step(
        tmp_path,
        image,
        accepted={"accepted": committed_acceptances(**STILL_ACCEPTED)},
        json_mode=json_mode,
    )
    assert done.returncode != 0
    ran_check = any(call.startswith("python3 ") for call in calls)
    if json_mode == "fail":
        assert done.returncode == 3
        assert not ran_check
    else:
        assert done.returncode == 1
        assert ran_check
        assert "refused: cannot read the scan inputs" in done.stderr
        if json_mode == "nomatches":
            assert "the report has no matches list" in done.stderr


def test_an_empty_matches_list_passes_the_sync_image(tmp_path):
    """The limit inherited from the release gate, pinned so a change to it
    is deliberate: a well-formed report with an empty matches list passes
    the Sync image, which has no acceptances, because the check cannot tell
    a clean image from a scan that saw nothing. It relies on grype exiting
    non-zero when it cannot scan (test_syncs_scan_entries_fail_closed)."""
    done, _calls, _summary = run_scan_step(tmp_path, "sync", {"matches": []})
    assert done.returncode == 0, done.stderr


def release_gate_scans():
    """sync-release.yml's grype calls, each as (target, options), and its
    acceptance checks' --image values, from its gate step."""
    jobs = yaml.safe_load(RELEASE.read_text())["jobs"]
    (step,) = [
        step
        for step in jobs["build"]["steps"]
        if step.get("name") == "Refuse fixable High or Critical findings"
    ]
    script = step["run"].replace("\\\n", " ")
    # Each call's words after "grype", up to its output redirection.
    scans = [
        line.split(">")[0].split()[1:]
        for line in script.splitlines()
        if line.strip().startswith("grype ") and line.strip() != "grype db update"
    ]
    images = re.findall(r"release_check\.py scan --image (\w+)", script)
    return scans, images


@pytest.mark.parametrize(
    ("image", "accepted_as"), [("sync", "sync"), ("sync-caddy", "caddy")]
)
def test_syncs_scan_entries_run_the_release_gate(tmp_path, image, accepted_as):
    """Sync's two entries run sync-release.yml's gate: grype with the same
    options writes a JSON report, and release_check.py scan judges it
    against scan-accepted.json under the image's name there (sync-caddy is
    "caddy"). grype's own --fail-on gate is not used for them."""
    scans, images = release_gate_scans()
    assert images == ["sync", "caddy"]
    options = {" ".join(scan[1:]) for scan in scans}
    assert options == {f"--config {GRYPE_CONFIG} --only-fixed --output json"}
    report = caddy_report() if image == "sync-caddy" else None
    done, calls, summary = run_scan_step(
        tmp_path, image, report, {"accepted": committed_acceptances(**STILL_ACCEPTED)}
    )
    assert done.returncode == 0, done.stderr
    assert calls == [
        "grype db update",
        f"grype docker:{REFERENCE} --config {GRYPE_CONFIG} --show-suppressed "
        "--output table",
        f"grype docker:{REFERENCE} {options.pop()}",
        "python3 deploy/sync/release_check.py scan "
        f"--image {accepted_as} --report {tmp_path}/runner/gate.json",
    ]
    assert "Acceptance check (deploy/sync/scan-accepted.json):" in summary
    assert f"{accepted_as}: no unaccepted fixable High or Critical finding" in summary


def test_the_caddy_entry_lists_each_accepted_finding(tmp_path):
    """The log and the run summary name every finding the check passed,
    with the date and reason it was accepted."""
    entries = committed_acceptances(**STILL_ACCEPTED)
    done, _calls, summary = run_scan_step(
        tmp_path, "sync-caddy", caddy_report(), {"accepted": entries}
    )
    assert done.returncode == 0, done.stderr
    assert len(entries) == 24
    for entry in entries:
        line = (
            f"accepted on {entry['accepted_on']}: caddy: {entry['package']} "
            f"{entry['version']} {entry['vulnerability']}"
        )
        assert line in done.stderr
        assert line in summary


@pytest.mark.parametrize("dropped", range(24))
def test_the_caddy_entry_fails_on_an_unaccepted_finding(tmp_path, dropped):
    """With any one acceptance missing, the finding it covered fails the
    step, which names it: a new finding is never hidden by the others."""
    entries = committed_acceptances(**STILL_ACCEPTED)
    gone = entries.pop(dropped)
    done, _calls, summary = run_scan_step(
        tmp_path, "sync-caddy", caddy_report(), {"accepted": entries}
    )
    assert done.returncode == 1
    refused = (
        f"refused: caddy: {gone['package']} {gone['version']} {gone['vulnerability']}"
    )
    assert refused in done.stderr
    assert refused in summary
    assert done.stderr.count("refused:") == 1
    assert "::error::sync-caddy:" in done.stdout


def test_the_caddy_entry_fails_on_an_expired_acceptance(tmp_path):
    """An acceptance past its review_by date no longer accepts: the step
    fails and says when it was due."""
    entries = committed_acceptances(**STILL_ACCEPTED)
    entries[0] = {**entries[0], "accepted_on": "2020-01-01", "review_by": "2020-06-30"}
    done, _calls, _summary = run_scan_step(
        tmp_path, "sync-caddy", caddy_report(), {"accepted": entries}
    )
    assert done.returncode == 1
    assert "its acceptance was due for review by 2020-06-30" in done.stderr
    assert done.stderr.count("refused:") == 1


def test_the_entries_fail_on_a_stale_acceptance_or_a_new_sync_finding(tmp_path):
    """An acceptance that matches nothing the scan gates fails the step (it
    must be removed), and the Sync image, which has no acceptances, fails on
    any fixable High or Critical finding."""
    done, _calls, _summary = run_scan_step(
        tmp_path / "stale",
        "sync-caddy",
        {"matches": []},
        {"accepted": committed_acceptances(**STILL_ACCEPTED)},
    )
    assert done.returncode == 1
    assert "matches no fixable High or Critical finding" in done.stderr
    done, _calls, _summary = run_scan_step(tmp_path / "sync", "sync", caddy_report())
    assert done.returncode == 1
    assert "refused: sync: zlib" in done.stderr
