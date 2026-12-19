"""Credential-free Compose contracts; daemon-dependent checks are opt-in."""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import tomllib
import warnings
from collections import Counter
from pathlib import Path
from unittest.mock import MagicMock, Mock
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from parishkit.stewardship import quality_paths, runtime_topology
from parishkit.stewardship.deployment import SECRET_NAMES
from parishkit.stewardship.services import prepare_development
from parishkit.stewardship.urls import internal_patterns

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy/stewardship"
FIXTURES = Path(__file__).with_name("fixtures")
# The few tests that prove something only inside the image, run there by
# the lifecycle check with the development overlay's mounts. The image once
# re-ran the whole default suite here, about 14 of compose-core's minutes,
# though validate and the database shards already run that suite on the
# same tree (#2790); the built-image checks below cover the rest of what
# only the image can show. Add a test here only when it needs the image.
IMAGE_TESTS = (
    # The image under test was built from this checkout's build inputs:
    # every other check here would mean little against a stale image.
    "tests/stewardship/test_build.py::test_image_build_inputs_match_checkout",
    # The operations specification's openssl commands for backup keys
    # agree with the server code. CI's runners have no OpenSSL 3.5 (ML-KEM),
    # so the image's is the only one, and there a missing one fails.
    "tests/stewardship/test_backup_sealing.py"
    "::test_the_openssl_commands_agree_with_the_server",
    # Charts render in a helper process with an empty environment (vl-convert's
    # embedded runtime); the image's fonts decide the output, and nothing
    # else renders a chart in the image.
    "tests/stewardship/test_chart_rendering.py"
    "::test_the_empty_environment_renders_what_vl_convert_renders",
)
# The host files the image ships (#3473) and the mode each has there: the
# scripts may be run, the query is only read, and nobody may write them.
# Naming them here also makes a change to one run compose-core
# (quality_paths.compose_inputs), whose built-image check compares them.
HOST_FILES = {
    "tools/stewardship-upgrade-host.sh": 0o555,
    "tools/stewardship-prune-images.sh": 0o555,
    "tools/stewardship-ops/predeploy.sql": 0o444,
}
# Those tests take seconds; this bounds a hung container, not their pace.
IMAGE_TESTS_TIMEOUT = 300


def collection_manifest(output):
    """Require one nonempty, typed manifest rather than scraping pytest prose."""
    prefix = "PARISHKIT_TEST_NODEIDS="
    manifests = [
        line[len(prefix) :] for line in output.splitlines() if line.startswith(prefix)
    ]
    assert len(manifests) == 1, "Expected exactly one test collection manifest"
    nodes = json.loads(manifests[0])
    assert isinstance(nodes, list) and nodes, "Expected a nonempty node-ID list"
    assert all(isinstance(node, str) and node for node in nodes), "Invalid test node ID"
    return Counter(nodes)


def run_summary(output):
    """Keep success totals without replaying captured, potentially huge test IDs.

    Progress remains in the original captured output for timeout diagnostics.
    Some parameterized IDs contain megabytes of synthetic input; replaying all
    progress to the hosted runner can overwhelm its log processing. The
    collection manifest is checked against the untouched output before
    calling this helper.
    """
    return "\n".join(
        line
        for line in output.splitlines()
        if not line.startswith("PARISHKIT_TEST_NODEIDS=") and "CI_PROGRESS " not in line
    )


@pytest.mark.parametrize(
    "output",
    [
        "10 tests collected",
        "PARISHKIT_TEST_NODEIDS=[]",
        'PARISHKIT_TEST_NODEIDS={"test": 1}',
        "PARISHKIT_TEST_NODEIDS=[1]",
        'PARISHKIT_TEST_NODEIDS=[""]',
        "PARISHKIT_TEST_NODEIDS=not-json",
        'PARISHKIT_TEST_NODEIDS=["a"]\nPARISHKIT_TEST_NODEIDS=["a"]',
    ],
)
def test_collection_manifest_rejects_missing_or_invalid_evidence(output):
    """Empty, malformed, or ambiguous evidence must never look like parity."""
    with pytest.raises((AssertionError, ValueError)):
        collection_manifest(output)


def test_collection_manifest_hook_reports_parameterized_and_skipped_tests(tmp_path):
    """Real collection emits portable node IDs without executing test bodies."""
    shutil.copyfile(ROOT / "tests/conftest.py", tmp_path / "conftest.py")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_sample.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', ['alpha', 'beta'])\n"
        "def test_case(value):\n"
        "    raise AssertionError('collection must not execute tests')\n"
        "@pytest.mark.skip(reason='synthetic skip')\n"
        "def test_skipped():\n"
        "    pass\n"
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("PYTEST_") and key != "DJANGO_SETTINGS_MODULE"
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "--collection-manifest",
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert collection_manifest(result.stdout) == Counter(
        [
            "test_sample.py::test_case[alpha]",
            "test_sample.py::test_case[beta]",
            "test_sample.py::test_skipped",
        ]
    )


def definition(name):
    """Read a committed Compose input without needing a Docker installation."""
    return yaml.safe_load((DEPLOY / name).read_text())


def test_scaffold_roles_have_no_accidental_authority():
    """Pending identities are distinct, unprivileged, and hold no live secrets."""
    base = definition("compose.yaml")
    app_services = {
        name: service
        for name, service in base["services"].items()
        if name not in {"postgres", "valkey"}
    }
    targets = SECRET_NAMES - {"handoff_private"}
    expected = {
        "credential-installer-" + target.replace("_", "-") for target in targets
    }
    assert expected <= app_services.keys()
    installers = [app_services[name] for name in sorted(expected)]
    assert len({service["user"] for service in installers}) == len(targets)
    for name, service in app_services.items():
        uid = service["user"].split(":")[0]
        assert uid.isascii() and uid.isdecimal() and int(uid) > 0
        assert service["read_only"] and service["init"]
        assert service["cap_drop"] == ["ALL"]
        assert service["security_opt"] == ["no-new-privileges:true"]
        assert not service.get("volumes") and not service.get("ports")
        if name != "web":
            assert service["profiles"]
            assert service["healthcheck"]["disable"]
    assert base["services"]["bootstrap"]["profiles"] == ["bootstrap"]
    assert base["networks"]["backend"]["internal"]
    for name in ("postgres", "valkey"):
        service = base["services"][name]
        assert "@sha256:" in service["image"]
        assert not service.get("ports")
        for mount in service["volumes"]:
            assert not mount["bind"]["create_host_path"]
            assert "PARISHKIT_ROOT:-/opt/parishkit" in mount["source"]


def test_development_overlay():
    """Live code is read-only in development; production has no overlay file."""
    development = definition("compose.development.yaml")
    web = development["services"]["web"]
    assert web["ports"] == ["127.0.0.1:${STEWARDSHIP_HTTP_PORT:-8000}:8000"]
    assert web["volumes"][0]["target"] == "/app/src"
    assert web["volumes"][0]["read_only"]
    assert web["command"] == [
        "service",
        "--profile",
        "development",
        "--service-role",
        "web",
        "--bind-all-interfaces",
    ]
    # Production Compose is rendered by the provisioner from the deployment
    # configuration, never checked in; a stale overlay must not reappear.
    assert not (DEPLOY / "compose.production.yaml").exists()


def test_test_fixture_mounts_require_existing_read_only_sources():
    """A missing checkout fixture must fail mounting, never create a directory."""
    mounts = definition("compose.development.yaml")["services"]["tests"]["volumes"]
    build_inputs = {
        "README.md",
        "pyproject.toml",
        "requirements/stewardship.txt",
        "requirements/stewardship-build.txt",
        "requirements/dev.txt",
    }
    recipe_inputs = {
        ".dockerignore",
        "deploy/stewardship/Dockerfile",
        "deploy/stewardship/Dockerfile.dockerignore",
    }
    targets = set()
    for mount in mounts:
        assert isinstance(mount, dict), "Test mounts must use explicit long syntax"
        assert mount["type"] == "bind" and mount["read_only"] is True
        assert mount["bind"]["create_host_path"] is False
        source = (DEPLOY / mount["source"]).resolve()
        assert source.exists()
        relative = source.relative_to(ROOT).as_posix()
        reference = relative in build_inputs or (
            relative in recipe_inputs
            and mount["target"].startswith("/app/checkout-build-inputs/")
        )
        prefix = "/app/checkout-build-inputs/" if reference else "/app/"
        assert mount["target"] == prefix + relative
        assert mount["target"] not in targets
        targets.add(mount["target"])
    assert {
        "/app/checkout-build-inputs/" + name for name in build_inputs | recipe_inputs
    } <= targets
    assert not any(target.startswith("/app/baked-build-inputs") for target in targets)
    environment = definition("compose.development.yaml")["services"]["tests"][
        "environment"
    ]
    assert environment["PARISHKIT_TEST_CHECKOUT_ROOT"] == "/app/checkout-build-inputs"


def test_test_mounts_cover_what_the_image_tests_import():
    """The tests service mounts test files one by one (#2800): every module
    IMAGE_TESTS and the shared conftests import from tests/, and each one's
    package, must be mounted, or the in-image run cannot even collect.

    Mounting more than needed only costs compose-core runs, because CI's
    path classifier runs compose-core for any change under a mount.
    """
    mounts = quality_paths.compose_mounts(ROOT)
    start = {node.split("::", 1)[0] for node in IMAGE_TESTS}
    start |= {"tests/conftest.py", "tests/stewardship/conftest.py"}
    modules = quality_paths.import_closure(
        ROOT, [ROOT / name for name in start], ("tests",)
    )
    needed = {path.relative_to(ROOT).as_posix() for path in modules}
    needed |= {
        package.relative_to(ROOT).as_posix()
        for path in modules
        if (package := path.parent / "__init__.py").is_file()
    }
    assert sorted(needed - set(mounts)) == []


def compose_environment(root):
    """Isolate tests from local operator Compose/deployment configuration."""
    return {
        **{
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("STEWARDSHIP_", "COMPOSE_", "PARISHKIT_"))
        },
        "PARISHKIT_ROOT": str(root),
    }


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for pinned Caddy validation",
)
def test_caddy_template_denies_internal_paths_before_proxy():
    """Validate the real template without serving traffic or requesting TLS.

    Pass only committed template text and a synthetic hostname to the pinned
    image. No host configuration, credentials, ports, or networks are attached.
    Exact route assertions intentionally require review of matcher/order changes.
    """
    hostname = "stewardship.example.invalid"
    image = runtime_topology.CADDY_IMAGE
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--interactive",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/config",
            "--tmpfs",
            "/data",
            "--env",
            f"STEWARDSHIP_HOSTNAME={hostname}",
            image,
            "caddy",
            "adapt",
            "--config",
            "-",
            "--adapter",
            "caddyfile",
            "--validate",
        ],
        input=(DEPLOY / "Caddyfile").read_text(),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    # Show Docker's own error (a refused pull, say), not only its exit code.
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    (server,) = config["apps"]["http"]["servers"].values()
    # Guard every enclosing route too: a correct denial hidden behind another
    # matcher or a preceding catch-all would not protect the internal endpoints.
    # Derive paths from the application so adding an internal route cannot
    # silently leave the ingress deny-list and this test's expectations stale.
    internal = {
        "match": [{"path": ["/" + str(route.pattern) for route in internal_patterns]}],
        "handle": [{"handler": "static_response", "status_code": 404}],
    }
    proxy = {
        "handle": [{"handler": "reverse_proxy", "upstreams": [{"dial": "web:8000"}]}]
    }
    ordered = {"handler": "subroute", "routes": [internal, proxy]}
    site = {"handler": "subroute", "routes": [{"handle": [ordered]}]}
    assert server["routes"] == [
        {"match": [{"host": [hostname]}], "handle": [site], "terminal": True}
    ]


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for pinned Caddy validation",
)
def test_local_caddyfile_golden_adapts_and_validates():
    """The LOCAL golden Caddyfile (#476) is valid for the pinned Caddy image.

    Adapt and validate the committed fixture only: no host configuration,
    credentials, ports or networks, as the production template check above.
    The adapted JSON must show what the local environment specification
    requires: one HTTPS server on 8443 and nothing else listening, the
    ``localhost`` site, redirects (and so the HTTP listener) disabled, and an
    internal issuer in place of ACME. Caddy writes its own log lines to
    stdout here (the Caddyfile says ``output stdout``), so only the first line
    is the adapted document.
    """
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--interactive",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/config",
            "--tmpfs",
            "/data",
            runtime_topology.CADDY_IMAGE,
            "caddy",
            "adapt",
            "--config",
            "-",
            "--adapter",
            "caddyfile",
            "--validate",
        ],
        input=(FIXTURES / "local-Caddyfile.golden").read_text(),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    # Show Docker's own error (a refused pull, say), not only its exit code.
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout.splitlines()[0])
    assert config["admin"] == {"disabled": True}
    http = config["apps"]["http"]
    assert http["https_port"] == 8443
    (server,) = http["servers"].values()
    assert server["listen"] == [":8443"]
    assert server["automatic_https"] == {"disable_redirects": True}
    assert server["routes"][0]["match"] == [{"host": ["localhost"]}]
    (policy,) = config["apps"]["tls"]["automation"]["policies"]
    assert policy["subjects"] == ["localhost"]
    assert policy["issuers"] == [{"module": "internal"}]
    assert "acme" not in json.dumps(config)


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for Docker build-context checks",
)
@pytest.mark.parametrize("ignore_kind", ["root", "dockerfile"])
def test_build_context_excludes_synthetic_private_files(tmp_path, ignore_kind):
    """Exercise each ignore file alone using only a synthetic scratch context.

    COPY of the entire filtered context makes missed exclusions observable.
    Export locally without publishing or loading an image, pulling a base, or
    submitting any real checkout configuration/credentials to the builder.
    """
    context = tmp_path / "context"
    dockerfile = context / "deploy/stewardship/Dockerfile"
    dockerfile.parent.mkdir(parents=True)
    dockerfile.write_text("FROM scratch\nCOPY . /\n")
    if ignore_kind == "root":
        shutil.copyfile(ROOT / ".dockerignore", context / ".dockerignore")
    else:
        shutil.copyfile(
            DEPLOY / "Dockerfile.dockerignore",
            dockerfile.with_name("Dockerfile.dockerignore"),
        )
    assets = tuple((ROOT / "src/parishkit/stewardship/schema").glob("*.sql"))
    assert {"functions.sql", "exports.sql"} <= {asset.name for asset in assets}
    allowed = {
        "README.md",
        "pyproject.toml",
        "requirements/stewardship.txt",
        "requirements/stewardship-build.txt",
        "requirements/dev.txt",
        "src/parishkit/app.py",
        "src/parishkit/static/logo.svg",
        "src/parishkit/templates/page.html",
        "src/parishkit/stewardship/accounts/timezone_names_v1.txt",
        "src/parishkit/stewardship/help/en/users.md",
        *(asset.relative_to(ROOT).as_posix() for asset in assets),
        *HOST_FILES,
    }
    denied = {
        ".git/config",
        ".venv/credentials",
        ".coverage",
        ".env",
        "config/parish.yaml",
        "credentials/token",
        "opt/parishkit/credentials/key",
        "src/parishkit/private.yaml",
        "src/parishkit/stewardship/private.md",
        "src/parishkit/stewardship/accounts/private.txt",
        "src/parishkit/stewardship/schema/private.sql",
        "src/parishkit/private.sql",
        "src/parishkit/__pycache__/app.pyc",
        "requirements/local.txt",
        "new-unlisted-directory/private.py",
        "deploy/stewardship/private.yaml",
        # Beside the host files (synthetic names: compose_inputs would take
        # a real tool named here for something compose-core reads).
        "tools/private.sh",
        "tools/stewardship-ops/private.sql",
        # Sync ships in its own image, never Stewardship's (#2208).
        "src/parishkit/sync/__init__.py",
        "src/parishkit/sync/settings/test.py",
        "src/parishkit/sync/templates/sync/page.html",
        "src/parishkit/sync/static/sync/app.css",
    }
    for relative in allowed | denied:
        path = context / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic fixture\n")
    output = tmp_path / "export"
    subprocess.run(
        [
            "docker",
            "buildx",
            "build",
            "--file",
            str(dockerfile),
            "--output",
            f"type=local,dest={output}",
            str(context),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    exported = {
        path.relative_to(output).as_posix()
        for path in output.rglob("*")
        if path.is_file()
    }
    recipe_files = {"deploy/stewardship/Dockerfile"}
    recipe_files.add(
        ".dockerignore"
        if ignore_kind == "root"
        else "deploy/stewardship/Dockerfile.dockerignore"
    )
    assert exported == allowed | recipe_files


def ignore_pattern(pattern):
    """Translate one Docker ignore pattern (without any `!`) into a path regex.

    The ignore files use only literal file paths, `*` (within one segment),
    `**/` (zero or more directories) and a trailing or lone `**` (anything).
    A literal directory is deliberately NOT treated as covering its files:
    Docker does not exclude files an earlier `!` rule re-included that way
    (image_source_expected refuses a re-included directory instead).
    """
    # Anything else (`!`, `?`, `[...]`, escapes, a leading `/` or `./`) would
    # be read literally here, so the simulation would diverge from Docker.
    assert re.fullmatch(r"(?!\.?/)[\w.*/-]+", pattern), f"unsupported rule: {pattern}"
    text = re.escape(pattern)
    text = text.replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*")
    return re.compile(text.replace(r"\*", "[^/]*"))


def image_source_expected():
    """List the checkout's `src/` files the Stewardship build context admits.

    Walks the working tree, as `docker build` does, skipping bytecode caches.
    Docker applies ignore rules in order and the last match wins; the file is
    default-deny, so a path is admitted when its last matching rule is a
    re-include (`!`).
    """
    rules = [
        line
        for line in (DEPLOY / "Dockerfile.dockerignore").read_text().splitlines()
        if line and not line.startswith("#")
    ]
    compiled = []
    for rule in rules:
        keep = rule.startswith("!")
        pattern = rule.removeprefix("!")
        # Docker re-includes a whole directory's files under `!dir`, which
        # this simulation does not model, so such a rule must fail loudly.
        assert not (keep and (ROOT / pattern).is_dir()), f"re-included dir: {rule}"
        compiled.append((keep, ignore_pattern(pattern)))
    admitted = set()
    for file in (ROOT / "src").rglob("*"):
        if not file.is_file() or "__pycache__" in file.parts:
            continue
        path = file.relative_to(ROOT).as_posix()
        verdicts = [keep for keep, regex in compiled if regex.fullmatch(path)]
        if verdicts and verdicts[-1]:
            admitted.add(path)
    return admitted


def test_ignore_pattern_translation():
    """The ignore-pattern translation matches Docker's semantics for our rules."""
    assert ignore_pattern("src/**/*.py").fullmatch("src/parishkit/app.py")
    assert ignore_pattern("src/**/*.py").fullmatch("src/app.py")
    assert not ignore_pattern("src/**/*.py").fullmatch("src/parishkit/app.pyc")
    sync = ignore_pattern("src/parishkit/sync/**")
    assert sync.fullmatch("src/parishkit/sync/__init__.py")
    assert sync.fullmatch("src/parishkit/sync/settings/test.py")
    assert not sync.fullmatch("src/parishkit/syncx.py")
    assert ignore_pattern("**").fullmatch("anything/at/all")
    assert not ignore_pattern("README.md").fullmatch("README.mdx")
    for unsupported in (
        "!src/a.py",
        "src/?.py",
        "src/[ab].py",
        "/src/app.py",
        "./src/a.py",
    ):
        with pytest.raises(AssertionError, match="unsupported rule"):
            ignore_pattern(unsupported)


def test_the_image_takes_exactly_the_upgrades_host_files():
    """The ignore files (test_build.py holds them equal) name three files of
    tools/, and the application stage copies just those, with their modes
    (#3473). The copies come after the source's slow layers, so changing a
    host file keeps them cached, and no command runs after them, so nothing
    an earlier step installed can change them. This is the quick check; the
    build-context and built-image tests prove what the image gets."""
    rules = (ROOT / ".dockerignore").read_text().splitlines()
    admitted = [rule for rule in rules if "tools" in rule and rule[:1] != "#"]
    assert admitted == [f"!{name}" for name in HOST_FILES]
    dockerfile = (ROOT / "deploy/stewardship/Dockerfile").read_text()
    application = dockerfile[: dockerfile.index("\nFROM application AS tests\n")]
    # " tools/", not the bare directory: compose_inputs would take that name
    # for something compose-core reads, and run it for every tool's change.
    copies = [
        line.split()[1:]
        for line in dockerfile.splitlines()
        if line.startswith(("COPY ", "ADD ")) and " tools/" in line
    ]
    directory = "/usr/local/share/parishkit-stewardship/host/"
    assert all(copy[-1] == directory for copy in copies)
    modes = {
        name: int(copy[0].removeprefix("--chmod="), 8)
        for copy in copies
        for name in copy[1:-1]
    }
    assert modes == HOST_FILES
    first = application.index("\nCOPY --chmod=0555 tools/")
    assert application.index("--no-build-isolation -e .") < first
    after = re.findall(r"^[A-Z]+(?= )", application[first:], re.MULTILINE)
    assert after == ["COPY", "COPY", "USER", "EXPOSE", "ENTRYPOINT", "CMD"]


# Every built-image check below runs the application stage (the image
# releases ship) by the tag Compose builds, with no mounts and no network,
# so it sees only what the image itself ships. Together they are the image
# smoke that replaced the in-image rerun of the whole unit suite (#2790):
# the host jobs already run that suite on the same tree.
APPLICATION_IMAGE = "parishkit-stewardship:development"
REBUILD = "Rebuild the development image"


def run_in_image(script, timeout=60):
    """Run ``script`` with the application image's Python; return its stdout.

    A failure shows Docker's own error (a missing image, a failed script),
    not only its exit code.
    """
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--entrypoint",
            "python",
            APPLICATION_IMAGE,
            "-c",
            script,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    assert result.returncode == 0, f"{REBUILD} if it is missing: {result.stderr}"
    return result.stdout


# Prints every installed distribution's version and the marker environment
# the locks' lines are evaluated in (packaging is in the build lock).
IMAGE_DISTRIBUTIONS = """\
import importlib.metadata as m, json
from packaging.markers import default_environment
print(json.dumps({
    "installed": {d.metadata["Name"]: d.version for d in m.distributions()},
    "environment": default_environment(),
}))
"""


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for built-image checks",
)
def test_built_image_installs_exactly_the_application_lock():
    """The application image (the Dockerfile's default stage, which releases
    ship) installs exactly what its two locks pin, at the pinned versions,
    plus parishkit itself and the base image's pip (#2790). So it has no
    development, Sync or Slack packages (#2494): nothing only
    requirements/dev.txt pins. The tests stage adds those for the image's
    test subset; nothing here sees it."""
    image = json.loads(run_in_image(IMAGE_DISTRIBUTIONS))
    installed = {
        canonicalize_name(name): str(Version(version))
        for name, version in image["installed"].items()
    }
    environment = image["environment"]
    pinned = locked_pins("stewardship.txt", environment)
    build = locked_pins("stewardship-build.txt", environment)
    # The two locks agree wherever they overlap (packaging, for one).
    differ = sorted(n for n in pinned.keys() & build.keys() if pinned[n] != build[n])
    assert not differ, f"the two locks pin different versions: {differ}"
    pinned |= build
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    expected = {**pinned, "parishkit": str(Version(project["version"]))}
    # pip comes with the pinned base image; no lock pins it.
    pip = installed.pop("pip", None)
    assert pip and "pip" not in expected
    assert installed == expected, f"{REBUILD} if a lock changed"
    development_only = locked_names("dev.txt") - pinned.keys()
    assert {"pytest", "ruff", "pydantic", "slack-sdk"} <= development_only
    assert {"django", "google-auth", "gunicorn"} <= pinned.keys()


def locked_pins(name, environment):
    """``{name: version}`` for each requirements/ lock line whose marker
    holds in ``environment`` (a universal lock may pin a package per
    platform, but never twice for one)."""
    pins = {}
    for line in (ROOT / "requirements" / name).read_text().splitlines():
        if not line[:1].isalnum():
            continue
        requirement = Requirement(line)
        if requirement.marker and not requirement.marker.evaluate(environment):
            continue
        (specifier,) = requirement.specifier
        assert specifier.operator == "==", line
        package = canonicalize_name(requirement.name)
        assert package not in pins, f"{name} pins {package} twice"
        pins[package] = str(Version(specifier.version))
    return pins


# Imports every non-Sync parishkit module in the image after django.setup()
# and prints how many imported and which failed, with why. __main__ modules
# would run a command, so they are left out.
IMAGE_IMPORT_SWEEP = """\
import importlib, json, os, pathlib
os.environ["DJANGO_SETTINGS_MODULE"] = "parishkit.stewardship.settings.test"
import django
django.setup()
import parishkit
root = pathlib.Path(parishkit.__file__).parent
names, failed = [], {}
for path in sorted(root.rglob("*.py")):
    parts = path.relative_to(root.parent).with_suffix("").parts
    if parts[1:2] == ("sync",) or parts[-1] == "__main__":
        continue
    name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
    names.append(name)
    try:
        importlib.import_module(name)
    except BaseException as error:
        failed[name] = f"{type(error).__name__}: {error}"
print(json.dumps({"imported": len(names) - len(failed), "failed": failed}))
"""


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for built-image checks",
)
def test_built_image_imports_every_shipped_module():
    """Every parishkit module the application image ships imports there.

    test_build.py proves statically that Stewardship never reaches a package
    the image lock leaves out (#2494); this proves it in the built image,
    shared helpers included. Only the CI-host modules (coverage and pytest
    tools) and settings.production, which refuses standalone use, may fail.
    """
    from .test_build import CI_HOST_MODULES

    sweep = json.loads(run_in_image(IMAGE_IMPORT_SWEEP, timeout=300).splitlines()[-1])
    expected = CI_HOST_MODULES | {"parishkit.stewardship.settings.production"}
    assert sweep["failed"].keys() == expected, sweep["failed"]
    assert (
        "Standalone production settings"
        in (sweep["failed"]["parishkit.stewardship.settings.production"])
    )
    # A real sweep, not an empty package.
    assert sweep["imported"] > 1000


# Runs each of parishkit's installed console scripts with --help and prints
# its exit code and output. Sync's own script is installed metadata too (one
# pyproject), but Sync is not in this image (#2208), so it is left out.
IMAGE_ENTRY_POINTS = """\
import importlib.metadata as m, json, subprocess
results = {}
for entry in m.distribution("parishkit").entry_points:
    if entry.group != "console_scripts" or entry.value.startswith("parishkit.sync."):
        continue
    ran = subprocess.run([entry.name, "--help"], capture_output=True, text=True,
                         timeout=60)
    results[entry.name] = [ran.returncode, ran.stdout, ran.stderr[-2000:]]
print(json.dumps(results))
"""


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for built-image checks",
)
def test_built_image_console_scripts_answer_help():
    """Every console script pyproject.toml declares (but Sync's) is installed
    in the application image and starts there: ``--help`` exits 0 with its
    usage, so its module, argument parser and imports load (#2790)."""
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    expected = {
        name
        for name, target in scripts.items()
        if not target.startswith("parishkit.sync.")
    }
    assert "pk-stewardship" in expected
    results = json.loads(run_in_image(IMAGE_ENTRY_POINTS, timeout=300))
    assert results.keys() == expected, f"{REBUILD} if pyproject.toml changed"
    for name, (code, output, error) in results.items():
        assert code == 0 and output.startswith(f"usage: {name}"), (name, error)


# Django's system checks and the migration check (validate runs only the
# latter, on the host), against the code and migrations the image ships.
IMAGE_DJANGO_CHECKS = """\
import json, os, subprocess, sys
os.environ["DJANGO_SETTINGS_MODULE"] = "parishkit.stewardship.settings.test"
results = {}
for command in (["check", "--fail-level", "WARNING"],
                ["makemigrations", "--check", "--dry-run"]):
    ran = subprocess.run([sys.executable, "-m", "django", *command],
                         capture_output=True, text=True, timeout=120)
    results[" ".join(command)] = [ran.returncode, ran.stdout + ran.stderr]
print(json.dumps(results))
"""


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for built-image checks",
)
def test_built_image_passes_django_checks_and_ships_every_migration():
    """The image's Django configuration passes its system checks, warnings
    included, and the migrations it ships match its models: a migration the
    build context left out would show as a pending change here (#2790).

    No ``--deploy``: production settings refuse standalone use, and the
    operational scenarios migrate and start this image's production profile
    against PostgreSQL with a real deployment configuration.
    """
    results = json.loads(run_in_image(IMAGE_DJANGO_CHECKS, timeout=300))
    for command, (code, output) in results.items():
        assert code == 0, (command, output)
    assert "no issues" in results["check --fail-level WARNING"][1]
    assert "No changes detected" in results["makemigrations --check --dry-run"][1]


# The PostgreSQL client programs Stewardship runs (backups dump with
# pg_dump; restore checks read sets with pg_restore) and their versions.
IMAGE_DATABASE_CLIENTS = """\
import json, subprocess
print(json.dumps({
    name: subprocess.run([name, "--version"], capture_output=True, text=True,
                         timeout=30).stdout
    for name in ("pg_dump", "pg_restore")
}))
"""


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for built-image checks",
)
def test_built_image_database_clients_match_the_server():
    """The image's pg_dump and pg_restore are the PostgreSQL server's major
    version (runtime_topology.POSTGRES_IMAGE), as the Dockerfile's pinned
    client must be: an older pg_dump refuses a newer server (#2790)."""
    server = re.match(r"postgres:(\d+)\.", runtime_topology.POSTGRES_IMAGE)
    assert server, runtime_topology.POSTGRES_IMAGE
    clients = json.loads(run_in_image(IMAGE_DATABASE_CLIENTS))
    for name, version in clients.items():
        assert re.match(rf"{name} \(PostgreSQL\) {server[1]}\.\d+", version), (
            name,
            version,
        )


def locked_names(name):
    """Normalized package names a requirements/ lock pins."""
    lines = (ROOT / "requirements" / name).read_text().splitlines()
    return {
        canonicalize_name(re.match(r"[A-Za-z0-9._-]+", line).group(0))
        for line in lines
        if line[:1].isalnum()
    }


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for built-image checks",
)
def test_built_image_ships_stewardship_source_without_sync():
    """Inspect the BUILT image's own /app/src, never a development overlay.

    The development Compose overlay bind-mounts the checkout's `src/` over
    `/app/src`, so pk-local containers see Sync's code; this runs the image
    directly with no mounts and no network. Sync is a separate product with
    its own image (#2208): no `parishkit/sync` file is in Stewardship's image
    and `parishkit.sync` does not import there. Every file the ignore file
    re-includes for Stewardship (templates, static assets, schema SQL, the
    timezone list, vendor licences) is still present. The tag is the one
    every check here uses: compose_environment drops STEWARDSHIP_IMAGE. An
    image built before this rule still has Sync, hence the rebuild hints.
    """
    script = (
        "import importlib.util, json, pathlib\n"
        "root = pathlib.Path('/app')\n"
        "files = sorted(p.relative_to(root).as_posix()"
        " for p in (root / 'src').rglob('*') if p.is_file())\n"
        "print(json.dumps({'files': files,"
        " 'sync': importlib.util.find_spec('parishkit.sync') is not None,"
        " 'stewardship': importlib.util.find_spec('parishkit.stewardship')"
        " is not None}))\n"
    )
    image = json.loads(run_in_image(script))
    shipped = set(image["files"])
    assert not image["sync"], f"parishkit.sync imports in the image; {REBUILD}"
    assert image["stewardship"]
    stale = [path for path in shipped if path.startswith("src/parishkit/sync/")]
    assert not stale, f"Sync files in the image; {REBUILD}: {stale}"
    expected = image_source_expected()
    # The checkout still has Sync; only the image leaves it out.
    assert not [path for path in expected if path.startswith("src/parishkit/sync/")]
    for required in (
        "src/parishkit/stewardship/accounts/timezone_names_v1.txt",
        "src/parishkit/stewardship/schema/functions.sql",
        "src/parishkit/stewardship/accounts/static/stewardship/vendor/LICENSES.txt",
    ):
        assert required in expected, required
    missing = sorted(expected - shipped)
    assert not missing, f"{REBUILD}; missing: {missing}"


# Prints everything under the image's host-file directory: owner, group, type
# and mode, and each regular file's digest. It runs as the image's own user,
# so a file only root could read would fail here.
IMAGE_HOST_FILES = """\
import hashlib, json, pathlib, stat
root = pathlib.Path("/usr/local/share/parishkit-stewardship")
found = {}
for path in [root, *root.rglob("*")]:
    info = path.lstat()
    regular = stat.S_ISREG(info.st_mode)
    digest = hashlib.sha256(path.read_bytes()).hexdigest() if regular else None
    found[str(path.relative_to(root))] = [
        info.st_uid, info.st_gid, info.st_mode, digest]
print(json.dumps(found))
"""


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for built-image checks",
)
def test_built_image_ships_the_host_files():
    """The image holds exactly the upgrade's host files (#3473), byte for byte
    the checkout's, root's and writable by nobody, in directories only root
    can write to."""
    directory = [0, 0, stat.S_IFDIR | 0o755, None]
    expected = {".": directory, "host": directory}
    for name, mode in HOST_FILES.items():
        digest = hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        expected[f"host/{Path(name).name}"] = [0, 0, stat.S_IFREG | mode, digest]
    shipped = json.loads(run_in_image(IMAGE_HOST_FILES))
    assert shipped == expected, f"{REBUILD} if a host file changed"


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for Docker Compose checks",
)
def test_rendered_compose_contract(tmp_path):
    """Check the actual development Compose merge without starting anything.

    Production Compose is rendered by the provisioner and validated by
    `test_operational_compose.py`; there is no checked-in production overlay.
    """
    profile = "development"
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--profile",
            "*",
            "--env-file",
            os.devnull,
            "-f",
            str(DEPLOY / "compose.yaml"),
            "-f",
            str(DEPLOY / f"compose.{profile}.yaml"),
            "config",
            "--format",
            "json",
        ],
        env=compose_environment(tmp_path),
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    config = json.loads(result.stdout)
    expected_services = set(definition("compose.yaml")["services"]) | set(
        definition(f"compose.{profile}.yaml")["services"]
    )
    assert set(config["services"]) == expected_services
    assert (
        config["services"]["tests"]["environment"]["PARISHKIT_TEST_CHECKOUT_ROOT"]
        == "/app/checkout-build-inputs"
    )
    web = config["services"]["web"]
    assert "--bind-all-interfaces" in web["command"]
    assert len(web["ports"]) == 1
    assert web["ports"][0]["host_ip"] == "127.0.0.1"
    assert web["ports"][0]["target"] == 8000
    fixtures = definition("compose.development.yaml")["services"]["tests"]["volumes"]
    expected_mounts = {
        mount["target"]: str((DEPLOY / mount["source"]).resolve()) for mount in fixtures
    }
    mounts = config["services"]["tests"]["volumes"]
    assert {mount["target"]: mount["source"] for mount in mounts} == expected_mounts
    for mount in mounts:
        assert mount["type"] == "bind" and mount["read_only"] is True
        # Compose may omit a false boolean when serializing normalized JSON.
        assert mount.get("bind", {}).get("create_host_path", False) is False
    for name, service in config["services"].items():
        if name not in {"web", "caddy"}:
            assert not service.get("ports")
    for service, target in [("postgres", "/var/lib/postgresql"), ("valkey", "/data")]:
        mounts = config["services"][service]["volumes"]
        mount = next(item for item in mounts if item["target"] == target)
        directory = "postgresql" if service == "postgres" else service
        assert mount["source"] == str(tmp_path / "run/persistent" / directory)


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for image freshness validation",
)
@pytest.mark.parametrize(
    "name",
    [
        "README.md",
        "deploy/stewardship/Dockerfile",
        ".dockerignore",
        "deploy/stewardship/Dockerfile.dockerignore",
    ],
)
def test_image_build_inputs_detect_stale_checkout(tmp_path, name):
    """Exercise matching and stale reference mounts without changing the checkout."""
    reference = tmp_path / "reference"
    reference.write_bytes((ROOT / name).read_bytes())
    override = tmp_path / "freshness.yaml"
    override.write_text(
        yaml.safe_dump(
            {
                "services": {
                    "tests": {
                        "volumes": [
                            {
                                "type": "bind",
                                "source": str(reference),
                                "target": "/app/checkout-build-inputs/" + name,
                                "read_only": True,
                                "bind": {"create_host_path": False},
                            }
                        ]
                    }
                }
            }
        )
        # Clear the inherited backend network using Compose's reset tag.
        + "    networks: !reset []\n    network_mode: none\n"
    )
    project = "pk-stewardship-freshness-" + uuid4().hex[:12]
    for stale in (False, True):
        if stale:
            reference.write_bytes(reference.read_bytes() + b"synthetic-stale-input\n")
        result = subprocess.run(
            [
                "docker",
                "compose",
                "--env-file",
                os.devnull,
                "-p",
                project,
                "-f",
                str(DEPLOY / "compose.yaml"),
                "-f",
                str(DEPLOY / "compose.development.yaml"),
                "-f",
                str(override),
                "run",
                "--rm",
                "--no-deps",
                # No application/provider services or project networks needed.
                "tests",
                "tests/stewardship/test_build.py::test_image_build_inputs_match_checkout",
                "-q",
                "--tb=short",
                "-p",
                "no:cacheprovider",
            ],
            env=compose_environment(tmp_path),
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert result.returncode == int(stale), result.stdout + result.stderr
        if stale:
            assert "Rebuild the development image" in result.stdout
            assert "synthetic-stale-input" not in result.stdout + result.stderr


def wait_http(origin, path, status, body=None, *, touch_on_retry=None):
    """Poll boundedly; re-touch a copied source fixture across watcher startup.

    HTTP serving can precede the restarted reloader's first mtime snapshot.
    Retouching the fixture while pending prevents that snapshot swallowing an
    edit. Never touch the checkout or extend the deadline on retries.
    """
    deadline = time.monotonic() + 30
    opener = build_opener(ProxyHandler({}))
    while time.monotonic() < deadline:
        try:
            try:
                response = opener.open(origin + path, timeout=2)
            except HTTPError as error:
                response = error
            with response:
                if response.status == status and (
                    body is None or response.read() == body
                ):
                    return
        except (URLError, OSError):
            pass
        if touch_on_retry is not None:
            os.utime(touch_on_retry, None)
        time.sleep(0.2)
    pytest.fail(f"Scaffold endpoint did not reach expected status {status}")


def wait_internal_live(compose, body, *, touch_on_retry=None):
    """Probe inside the web network namespace; never expose health for reload tests."""
    script = (
        "from urllib.request import build_opener, ProxyHandler; "
        "import sys; "
        "response=build_opener(ProxyHandler({})).open("
        "'http://127.0.0.1:8000/health/live',timeout=2); "
        "sys.stdout.buffer.write(response.read(128)); response.close()"
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            result = compose(
                "exec", "-T", "web", "python", "-c", script, check=False, timeout=5
            )
            if result.returncode == 0 and result.stdout.encode() == body:
                return
        except subprocess.TimeoutExpired:
            pass
        if touch_on_retry is not None:
            os.utime(touch_on_retry, None)
        time.sleep(0.2)
    pytest.fail("Internal liveness did not reach the expected body")


@pytest.mark.parametrize("pending", ["body", "status", "unavailable"])
def test_http_wait_retouches_fixture_only_while_pending(tmp_path, monkeypatch, pending):
    """A startup race retries the copied fixture, then stops when content matches."""
    response = MagicMock(status=200)
    response.__enter__.return_value = response
    response.read.return_value = b"ok\n"
    old = MagicMock(status=503 if pending == "status" else 200)
    old.__enter__.return_value = old
    old.read.return_value = b"old\n"
    opener = Mock()
    opener.open.side_effect = [
        URLError("synthetic-offline") if pending == "unavailable" else old,
        response,
    ]
    monkeypatch.setattr(
        sys.modules[__name__], "build_opener", Mock(return_value=opener)
    )
    touch = Mock()
    monkeypatch.setattr(os, "utime", touch)
    monkeypatch.setattr(time, "sleep", Mock())
    fixture = tmp_path / "copied-views.py"
    wait_http("http://localhost", "/health/live", 200, b"ok\n", touch_on_retry=fixture)
    touch.assert_called_once_with(fixture, None)
    assert opener.open.call_count == 2


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_TESTS") != "1",
    reason="explicit opt-in required for PostgreSQL volume permission checks",
)
@pytest.mark.parametrize("restrict_parent", [False, True])
def test_postgres_volume_traversal_after_privilege_drop(tmp_path, restrict_parent):
    """Linux tmpfs exposes permissions that Desktop bind mounts can mask."""
    runtime = tmp_path / "runtime"
    prepare_development(runtime)
    mode = (runtime / "run/persistent/postgresql").stat().st_mode & 0o777
    if restrict_parent:
        mode = 0o700
    image = yaml.safe_load((DEPLOY / "compose.yaml").read_text())["services"][
        "postgres"
    ]["image"]
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--tmpfs",
            f"/var/lib/postgresql:rw,mode={mode:o},uid=10001,gid=10001",
            "--entrypoint",
            "bash",
            image,
            "-ec",
            "source /usr/local/bin/docker-entrypoint.sh; "
            "docker_create_db_directories; "
            "exec gosu postgres bash -ec '"
            'if test -x "$PGDATA"; then echo POSTGRES_TRAVERSAL_ALLOWED; '
            "else echo POSTGRES_TRAVERSAL_DENIED; fi'",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    expected = (
        "POSTGRES_TRAVERSAL_DENIED" if restrict_parent else "POSTGRES_TRAVERSAL_ALLOWED"
    )
    assert result.stdout.strip() == expected


@pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_COMPOSE_SMOKE") != "1",
    reason="explicit opt-in required for disposable local Docker services",
)
def test_development_container_lifecycle(tmp_path):
    """Run IMAGE_TESTS in the image, then start isolated services; verify
    reload, private ports, and replacement.

    Use a copied source tree so no test mutates the developer's live checkout.
    Cleanup removes only this UUID-named project's containers/networks, never
    volumes or host data. Synthetic durable files remain under pytest's temp
    directory for inspection. No production Compose or provider is invoked.
    """
    runtime = tmp_path / "runtime"
    prepare_development(runtime)
    source = tmp_path / "source"
    shutil.copytree(ROOT / "src", source, ignore=shutil.ignore_patterns("__pycache__"))
    override = tmp_path / "source.yaml"
    override.write_text(
        yaml.safe_dump(
            {
                "services": {
                    "web": {
                        "volumes": [
                            {
                                "type": "bind",
                                "source": str(source),
                                "target": "/app/src",
                                "read_only": True,
                            }
                        ]
                    }
                }
            }
        )
    )
    environment = compose_environment(runtime)
    environment["STEWARDSHIP_HTTP_PORT"] = "0"
    project = "pk-stewardship-smoke-" + uuid4().hex[:12]
    prefix = [
        "docker",
        "compose",
        "--env-file",
        os.devnull,
        "-p",
        project,
        "-f",
        str(DEPLOY / "compose.yaml"),
        "-f",
        str(DEPLOY / "compose.development.yaml"),
        "-f",
        str(override),
    ]

    def compose(*arguments, check=True, timeout=120, diagnose_timeout=False):
        """Run only against the fresh disposable project, preserving error output."""
        started = time.monotonic()
        try:
            result = subprocess.run(
                [*prefix, *arguments],
                env=environment,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            if not diagnose_timeout:
                raise
            # These UUID-owned fixtures contain synthetic data only. Retain the
            # last progress lines rather than losing them behind a large manifest.
            output = error.stdout or b""
            if isinstance(output, bytes):
                output = output.decode("utf-8", errors="replace")
            # Say what was killed, its limit and how long it ran, so a slow
            # runner is distinguishable from a hang in the job log.
            pytest.fail(
                f"Disposable Compose command exceeded {timeout}s limit after "
                f"{time.monotonic() - started:.0f}s: {arguments!r}\n"
                + "\n".join(output.splitlines()[-40:])[-8000:],
                pytrace=False,
            )
        if check and result.returncode:
            # This UUID project contains synthetic data only. Capture bounded
            # service diagnostics before teardown so CI startup failures retain
            # their cause, not just Compose's "container exited" summary.
            diagnostics = subprocess.run(
                [*prefix, "logs", "--no-color", "--tail", "100"],
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if diagnose_timeout:
                output = (
                    run_summary(result.stdout)
                    + result.stderr
                    + diagnostics.stdout
                    + diagnostics.stderr
                )
                pytest.fail(
                    f"Disposable Compose image tests exited {result.returncode}:\n"
                    + "\n".join(output.splitlines()[-40:])[-8000:],
                    pytrace=False,
                )
            pytest.fail(
                result.stdout + result.stderr + diagnostics.stdout + diagnostics.stderr
            )
        return result

    native_volume = None
    try:
        if os.environ.get("PARISHKIT_COMPOSE_NATIVE_POSTGRES") == "1":
            # Docker Desktop file shares can report initdb's directory as owned
            # by a different UID when PostgreSQL drops privileges. This explicit
            # test-only option keeps real durable Linux inodes, not tmpfs, while
            # CI continues to exercise the default host bind. No live volume is
            # discovered or adopted; this UUID project owns the entire fixture.
            candidate_volume = project + "-postgres-fixture"
            subprocess.run(
                [
                    "docker",
                    "volume",
                    "create",
                    "--label",
                    "parishkit.test=" + project,
                    candidate_volume,
                ],
                check=True,
                capture_output=True,
                timeout=15,
            )
            native_volume = candidate_volume
            inspected = subprocess.run(
                ["docker", "volume", "inspect", native_volume],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
            volume = json.loads(inspected.stdout)[0]
            assert volume["Name"] == native_volume
            assert volume["Labels"]["parishkit.test"] == project
            environment["STEWARDSHIP_POSTGRES_PATH"] = volume["Mountpoint"]
        # Run only the tests that need the image (IMAGE_TESTS), each by its
        # node ID: --require-no-skips makes a skip fail, and the manifest
        # proves exactly those ran, so none can silently drop out.
        started = time.monotonic()
        image_tests = compose(
            "run",
            "--rm",
            "--no-deps",
            "tests",
            *IMAGE_TESTS,
            "--collection-manifest",
            "--require-no-skips",
            "-q",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            timeout=IMAGE_TESTS_TIMEOUT,
            diagnose_timeout=True,
        )
        ran = collection_manifest(image_tests.stdout)
        assert ran == Counter(IMAGE_TESTS), f"Image ran other than IMAGE_TESTS: {ran}"
        print(run_summary(image_tests.stdout))
        # Show drift toward the limit in ordinary logs, before it fails a run.
        print(
            f"In-image tests took {time.monotonic() - started:.0f}s "
            f"of its {IMAGE_TESTS_TIMEOUT}s limit"
        )
        compose("up", "--wait", "--wait-timeout", "90", "web", "postgres", "valkey")
        assert compose("exec", "-T", "web", "id", "-u").stdout.strip() == "10001"
        origin = "http://" + compose("port", "web", "8000").stdout.strip()
        wait_internal_live(compose, b"ok\n")
        for path in ("/health/live", "/health/ready"):
            wait_http(origin, path, 404)
        for path in ("/", "/admin/", "/family/"):
            wait_http(origin, path, 503)
        wait_http(origin, "/metrics", 404)
        sentinel = "synthetic-private-access-sentinel"
        wait_http(origin, "/access/" + sentinel + "?code=synthetic-private-query", 503)
        logs = compose("logs", "--no-color", "web").stdout
        assert sentinel not in logs and "synthetic-private-query" not in logs

        # A Python-only source change must be visible without image rebuild or
        # container replacement. Re-touch only this copied fixture while waiting
        # so startup of the new watcher's mtime snapshot cannot swallow an edit.
        views = source / "parishkit/stewardship/views.py"
        original = views.read_text()
        assert '"ok\\n"' in original
        views.write_text(original.replace('"ok\\n"', '"reloaded\\n"'))
        wait_internal_live(compose, b"reloaded\n", touch_on_retry=views)
        views.write_text(original)
        wait_internal_live(compose, b"ok\n", touch_on_retry=views)

        config = json.loads(compose("config", "--format", "json").stdout)
        for name in ("postgres", "valkey"):
            assert not config["services"][name].get("ports")
        compose(
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "stewardship",
            "-c",
            "CREATE TABLE scaffold_probe (value text); "
            "INSERT INTO scaffold_probe VALUES ('synthetic-persistent-value');",
        )
        compose(
            "exec", "-T", "valkey", "valkey-cli", "SET", "scaffold-probe", "durable"
        )
        compose(
            "up",
            "--force-recreate",
            "--wait",
            "--wait-timeout",
            "90",
            "postgres",
            "valkey",
        )
        result = compose(
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "stewardship",
            "-Atc",
            "SELECT value FROM scaffold_probe",
        )
        assert result.stdout.strip() == "synthetic-persistent-value"
        assert (
            compose(
                "exec", "-T", "valkey", "valkey-cli", "GET", "scaffold-probe"
            ).stdout.strip()
            == "durable"
        )

        refusal = compose(
            "run",
            "--rm",
            "--no-deps",
            "web",
            "service",
            "--profile",
            "production",
            "--service-role",
            "web",
            check=False,
        )
        assert refusal.returncode == 2 and "startup refused" in refusal.stderr
        compose("stop", "--timeout", "10", "web")
        stopped = json.loads(compose("ps", "--all", "--format", "json", "web").stdout)
        assert stopped["State"] == "exited" and stopped["ExitCode"] != 137
        compose("up", "--wait", "--wait-timeout", "30", "web")
        origin = "http://" + compose("port", "web", "8000").stdout.strip()
        wait_internal_live(compose, b"ok\n")
    finally:
        failed = sys.exc_info()[0] is not None
        try:
            compose(
                "down", "--timeout", "10", timeout=60, check=False
            ).check_returncode()
            if native_volume is not None:
                subprocess.run(
                    ["docker", "volume", "rm", native_volume],
                    check=True,
                    capture_output=True,
                    timeout=15,
                )
        except (subprocess.SubprocessError, OSError):
            if not failed:
                raise
            # Retain the original assertion/startup failure; leftover UUID-owned
            # fixtures remain inspectable rather than hiding that first cause.
            warnings.warn("Disposable Compose fixture cleanup failed.", stacklevel=2)
