"""Static checks of Sync's image definition (#2209; deployment spec).

These read the repository only, so they run in every Sync run. The built
image itself is checked by tests/sync/image (collected only where an image
was built) and by deploy/sync/smoke.sh.
"""

import difflib
import importlib.util
import re
import stat
import subprocess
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
GRYPE_CONFIG = "deploy/sync/grype.yaml"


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
    pip removed, a non-root user, and parishkit-sync as the entry point."""
    final = stages()[-1]
    text = "\n".join(final)
    assert "apt-get" not in text and "hatchling" not in text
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
    which is what Sync's tests run on. #2494 will point it at a separate
    dev/CI lock; Sync's lock follows it rather than naming a file."""
    lines = (ROOT / "requirements.txt").read_text().splitlines()
    constraints = [line.split()[1] for line in lines if line.startswith("-c ")]
    assert len(constraints) == 1, constraints
    return constraints[0]


# The build backend lock CI installs before requirements.txt (sync-tests'
# install step); #2494 updates it with the constraint above.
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
    ignores (#2450). Without --config grype reads any .grype.yaml in the
    checkout root, so Stewardship's accepted risks would apply to Sync; a
    Sync acceptance is the Administrator's, in scan-accepted.json."""
    assert yaml.safe_load((ROOT / GRYPE_CONFIG).read_text()) == {"ignore": []}
    job = yaml.safe_load(SCAN.read_text())["jobs"]["images"]
    entries = job["strategy"]["matrix"]["image"]
    assert {"sync", "sync-caddy"} <= set(entries)
    (step,) = [step for step in job["steps"] if step.get("name") == "Scan the image"]
    script = step["run"]
    for image in ("sync", "sync-caddy"):
        assert scan_configuration(script, image) == ["--config", GRYPE_CONFIG]
    for image in set(entries) - {"sync", "sync-caddy"}:
        assert scan_configuration(script, image) == ["--config", ".grype.yaml"]
    scans = [
        line.strip()
        for line in script.splitlines()
        if line.strip().startswith("grype ") and line.strip() != "grype db update"
    ]
    assert len(scans) == 2
    for scan in scans:
        assert scan.startswith('grype "docker:${REFERENCE}" "${config[@]}" ')
