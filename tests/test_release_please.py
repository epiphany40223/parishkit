"""Releases through Release Please (#3241; docs/specs/intro/spec.md,
"Versioning and releases").

Release Please and GitHub cannot run here, so these tests pin what the release
tools rely on: each product's configuration and version files, which release
evidence ignores (release_evidence.py), so they must hold nothing but
versions; the workflow that holds the App's token, and its check that Release
Please reads far enough back; and the steps of the release workflows that
judge the tag, start the full CI run, publish the draft and explain a failure,
run here against stand-ins. test_commitlint.py has the title check.

release_evidence.py's DOCS_TESTS names this file, so both release workflows
run it on the tagged tree.
"""

import ast
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / ".release-please-manifest.json").read_text())
WORKFLOWS = ROOT / ".github" / "workflows"
# Each product's package in its configuration. "." is special: it alone can
# take changes from anywhere in the repository.
PACKAGES = {
    "stewardship": ".",
    "sync": "src/parishkit",
    "statements": "src/parishkit/statements",
}
CONFIGS = {
    product: json.loads(
        (ROOT / ".github" / "release-please" / f"{product}.json").read_text()
    )
    for product in PACKAGES
}
PACKAGE = {
    product: CONFIGS[product]["packages"][PACKAGES[product]] for product in PACKAGES
}
SPEC = importlib.util.spec_from_file_location(
    "ci_release_please", ROOT / "tools" / "ci" / "release_please.py"
)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)
VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")


# The workflow each product's tag starts, whose only push is that tag.
# Statements' workflow also builds pull requests, so the Statements tests pin
# its triggers instead (#3414).
RELEASE_WORKFLOWS = {"stewardship": "release.yml", "sync": "sync-release.yml"}


def version_file(product):
    """The path of a product's version file, relative to the repository."""
    return f"src/parishkit/{product}/version.py"


def committed_version(product):
    """The version a product's version file holds, which must hold no more.

    A docstring and one assignment, in plain ASCII, in an ordinary file:
    release evidence ignores any change to this file, so a change of anything
    but the number must fail here. That includes another mode, a symbolic link,
    and a coding line, which could make Python read the bytes as other text.
    """
    path = ROOT / version_file(product)
    mode = path.lstat().st_mode
    assert stat.S_ISREG(mode) and not mode & 0o111, oct(mode)
    text = path.read_bytes().decode("ascii")
    assert text.count("#") == 1
    docstring, assignment = ast.parse(text).body
    assert isinstance(docstring, ast.Expr)
    assert isinstance(ast.literal_eval(docstring.value), str)
    assert ast.unparse(assignment.targets[0]) == "VERSION"
    version = ast.literal_eval(assignment.value)
    assert VERSION.fullmatch(version)
    # Release Please changes the line this comment marks, and no other.
    assert text.endswith(f'\nVERSION = "{version}"  # x-release-please-version\n')
    assert text.count("x-release-please") == 1
    return version


@pytest.mark.parametrize("product", PACKAGES)
def test_the_manifest_and_the_version_file_name_the_last_release(product):
    """Both change only in a release pull request, so they always agree. A
    product never released has 0.0.0 in the manifest, and its version file
    the first version it will release."""
    manifest = ROOT / ".release-please-manifest.json"
    assert stat.S_ISREG(manifest.lstat().st_mode)
    assert not manifest.lstat().st_mode & 0o111
    assert set(MANIFEST) == set(PACKAGES.values())
    recorded = MANIFEST[PACKAGES[product]]
    if recorded == "0.0.0":
        recorded = PACKAGE[product]["initial-version"]
    assert committed_version(product) == recorded


def test_the_configurations_differ_only_where_the_products_do():
    """Each product has its own, so a Stewardship build never reads back to
    Sync's last release; what they share stays the same, and each build makes
    its pull request anew on main's head (always-update), which release.sh
    relies on. The depths keep the App within its calls (the intro spec's
    "What Release Please reads")."""
    own = {"packages", "bootstrap-sha", "commit-search-depth"}
    shared = [
        {key: value for key, value in config.items() if key not in own}
        for config in CONFIGS.values()
    ]
    assert all(each == shared[0] for each in shared)
    assert shared[0]["always-update"] is True
    for product, config in CONFIGS.items():
        assert list(config["packages"]) == [PACKAGES[product]]
        assert re.fullmatch("[0-9a-f]{40}", config["bootstrap-sha"])
    # A build makes at most about 0.906 REST calls a commit (453 for 500),
    # and the App gets 5,000 an hour. Stewardship's build runs hourly, Sync's
    # daily at 05:47 UTC and Statements' only when dispatched, never between
    # 04:00 and 07:00 UTC (#3413): so an hour holds Stewardship's build and
    # at most one other. A dispatch that lands beside another build anyway
    # may hit the limit; it then fails, and is dispatched again. The margin,
    # about 470 calls, is not to be spent: keep it.
    depths = {
        product: config["commit-search-depth"] for product, config in CONFIGS.items()
    }
    others = max(depth for product, depth in depths.items() if product != "stewardship")
    assert (depths["stewardship"] + others) * 0.906 < 5000
    # Statements releases rarely; its depth is raised for one release only
    # when the depth check asks for it.
    assert depths["statements"] == 500


def test_the_tags_are_the_ones_the_release_workflows_start_on():
    """COMPONENT-vVERSION, so stewardship-vX.Y.Z, sync-vX.Y.Z and
    statements-vX.Y.Z; each is created with its draft release (a draft alone
    has no tag), and only Stewardship's is ever the latest release."""
    for product, config in CONFIGS.items():
        assert config["include-component-in-tag"] is True
        assert "tag-separator" not in config and "include-v-in-tag" not in config
        assert config["draft"] is True and config["force-tag-creation"] is True
        assert PACKAGE[product]["component"] == product
    for product, name in RELEASE_WORKFLOWS.items():
        workflow = yaml.safe_load((WORKFLOWS / name).read_text())
        # PyYAML reads the bare `on:` key as the boolean true.
        assert workflow[True]["push"] == {"tags": [f"{product}-v*"]}
    assert "make-latest" not in PACKAGE["stewardship"]
    assert PACKAGE["sync"]["make-latest"] is False
    assert PACKAGE["statements"]["make-latest"] is False


def starts_on_tag(on, tag):
    """Whether a workflow's ``on`` starts it for a push of tag, as GitHub
    reads it: a push with no branch or tag filter starts for every tag, and
    one with only branch filters for none."""
    from fnmatch import fnmatchcase

    if isinstance(on, str):
        on = [on]
    if isinstance(on, list):
        return "push" in on
    if "push" not in on:
        return False
    push = on["push"] or {}
    if "tags" in push:
        return any(fnmatchcase(tag, pattern) for pattern in push["tags"])
    if "tags-ignore" in push:
        return not any(fnmatchcase(tag, p) for p in push["tags-ignore"])
    return not ({"branches", "branches-ignore"} & push.keys())


@pytest.mark.parametrize(
    ("on", "starts"),
    [
        ("push", True),
        (["push", "pull_request"], True),
        ({"push": None}, True),
        ({"push": {"paths": ["src/**"]}}, True),
        ({"push": {"branches": ["main"]}}, False),
        ({"push": {"tags": ["v*"]}}, False),
        ({"push": {"tags": ["statements-v*"]}}, True),
        ({"push": {"tags-ignore": ["sync-v*"]}}, True),
        ({"pull_request": None}, False),
    ],
)
def test_starts_on_tag(on, starts):
    assert starts_on_tag(on, "statements-v1.2.3") is starts


def test_no_other_release_starts_on_a_statements_tag():
    """A statements-vX.Y.Z tag (#3413) starts no Stewardship or Sync release
    job, and no other workflow, and Stewardship's tools never read it as one
    of theirs."""
    tag = "statements-v1.2.3"
    for path in sorted(WORKFLOWS.glob("*.yml")):
        if path.name == "statements.yml":
            continue
        on = yaml.safe_load(path.read_text())[True]
        assert not starts_on_tag(on, tag), path
    spec = importlib.util.spec_from_file_location(
        "release_tags", ROOT / "tools" / "release_tags.py"
    )
    tags = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tags)
    assert tags.STATEMENTS_TAG_PREFIX == "statements-v"
    assert tags.STATEMENTS_TAG_PREFIX not in tags.PREFIXES
    assert not tags.TAG_RE.match(tag)
    assert tool.tag_prefixes("statements") == (tags.STATEMENTS_TAG_PREFIX,)


# The one way to write a ``uses:`` line: another repository's action by commit,
# with the release that commit is; or an action or workflow under this
# repository's .github, where the test below reads it too.
PINNED_USE = re.compile(
    r"\s*(?:- )?uses: (?:\./\.github/(?!\S*\.\.)\S+"
    r"|[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+)"
)


def unpinned_uses(folder):
    """The lines with a ``uses`` not written that way, by file, in the
    workflows and composite actions under a folder. The YAML scanner finds
    them, so a comment or a script's text is none, and an unusual layout is
    refused, not missed."""
    unpinned = {}
    for path in sorted(folder.rglob("*.y*ml")):
        text = path.read_text()
        lines = text.splitlines()
        uses = [
            lines[token.start_mark.line].strip()
            for token in yaml.scan(text)
            if getattr(token, "value", None) == "uses"
        ]
        bad = [line for line in uses if not PINNED_USE.fullmatch(line)]
        if bad:
            unpinned[str(path.relative_to(folder))] = bad
    return unpinned


SHA = "0123456789abcdef0123456789abcdef01234567"
PIN = f"uses: actions/cache@{SHA} # v6.1.0"


@pytest.mark.parametrize(
    ("line", "pinned"),
    [
        # Dependabot rewrites a pin in this form too, the commit and the
        # comment's version together (#3475).
        (PIN, True),
        (f"uses: actions/cache/restore@{SHA} # v6.1.0", True),
        ("uses: ./.github/actions/setup", True),
        ("uses: ./.github/workflows/shared.yml", True),
        ("# uses: actions/cache@v6", True),
        ("uses: actions/cache@v6", False),
        ("uses: actions/cache@v6.1.0 # v6.1.0", False),
        ("uses: actions/cache@main", False),
        (f"uses: actions/cache@{SHA[:12]} # v6.1.0", False),
        (f"uses: actions/cache@{SHA}", False),
        (f"uses: actions/cache@{SHA} # v6", False),
        (f"uses: actions/cache@{SHA} # the newest", False),
        # Quotes are refused even around a pin: one way to write it.
        ('uses: "actions/cache@v6"', False),
        (f'uses: "actions/cache@{SHA}" # v6.1.0', False),
        ('"uses": actions/cache@v6', False),
        ("uses: docker://alpine:3 # v3.0.0", False),
        ("uses: someone/else/.github/workflows/shared.yml@main", False),
        # This repository's, but where nothing reads the action's own uses.
        ("uses: ./tools/act", False),
        ("uses: ./.github/../tools/act", False),
        # Layouts a search for "uses:" would miss.
        ("? uses\n        : actions/cache@v6", False),
        ('"\\x75ses": actions/cache@v6', False),
    ],
)
def test_unpinned_uses(tmp_path, line, pinned):
    """In a step, in a workflow with either ending."""
    for name in ("a.yml", "b.yaml"):
        (tmp_path / name).write_text(
            f"jobs:\n  a:\n    steps:\n      - name: A\n        {line}\n"
        )
    bad = [line.splitlines()[0]]
    assert unpinned_uses(tmp_path) == ({} if pinned else {"a.yml": bad, "b.yaml": bad})


def test_unpinned_uses_tells_composite_actions_apart(tmp_path):
    """Each one's file is called action.yml."""
    for name, line in (("a", "uses: actions/cache@v6"), ("b", PIN)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "action.yml").write_text(f"runs:\n  steps:\n    - {line}\n")
    assert unpinned_uses(tmp_path) == {"a/action.yml": ["- uses: actions/cache@v6"]}


def test_every_action_is_pinned_by_commit():
    """Every workflow and composite action, the other products' too (#3438):
    a tag can be moved to other code, and a floating major hides which
    release ran. In this file because its tests run whichever workflow a
    pull request changes, statements.yml alone included."""
    assert not unpinned_uses(ROOT / ".github"), (
        "write each as: uses: OWNER/NAME@<40-character commit> # vX.Y.Z"
    )


def test_dependabot_proposes_new_pins_once_a_month_in_one_pull_request():
    """The Administrator's decision (#3475): GitHub Actions alone, monthly,
    every action in one group, at most one open pull request that is never
    rebased, outside the nightly release's hours (04:00-07:00 UTC), with a
    header prefix the commit rules accept. The intro spec's "Updating GitHub
    Actions" says what happens to the pull request."""
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    assert config == {
        "version": 2,
        "updates": [
            {
                "package-ecosystem": "github-actions",
                "directory": "/",
                "schedule": {
                    "interval": "monthly",
                    "time": "14:00",
                    "timezone": "Etc/UTC",
                },
                "groups": {"actions": {"patterns": ["*"]}},
                "open-pull-requests-limit": 1,
                "rebase-strategy": "disabled",
                "commit-message": {"prefix": "ci(deps)"},
            }
        ],
    }
    # Dependabot adds ": " after a prefix that ends in ")", so its headers
    # start "ci(deps): ", a listed type and scope.
    conventions = json.loads(
        (ROOT / "tools" / "ci" / "commitlint" / "conventions.json").read_text()
    )
    assert "ci" in conventions["types"] and "deps" in conventions["scopes"]


def test_a_release_pull_request_changes_only_what_evidence_ignores():
    """Each product's pull request changes its version file, its changelog
    under docs/ and the manifest; release_evidence.py ignores exactly the
    first and last of those by name, and the changelog as documentation."""
    for product, path in PACKAGES.items():
        package = PACKAGE[product]
        prefix = "" if path == "." else "/"
        assert package["extra-files"] == [
            {"type": "generic", "path": prefix + version_file(product)}
        ]
        assert package["changelog-path"] == f"{prefix}docs/changelog/{product}.md"
        # "simple" would also write a version.txt, if one existed.
        assert CONFIGS[product]["release-type"] == "simple"
    assert not (ROOT / "version.txt").exists()
    assert not (ROOT / "src/parishkit/version.txt").exists()


def test_shared_code_counts_for_both_server_products():
    """Neither server product's package leaves out the shared code under
    src/parishkit, and each leaves out the other products'. Statements' is
    its own directory alone: it uses no shared code (#3413)."""
    stewardship = PACKAGE["stewardship"]["exclude-paths"]
    sync = PACKAGE["sync"]["exclude-paths"]
    assert sync == ["src/parishkit/statements", "src/parishkit/stewardship"]
    assert {
        "src/parishkit/statements",
        "src/parishkit/sync",
        "deploy/sync",
    } <= set(stewardship)
    assert "exclude-paths" not in PACKAGE["statements"]
    for path in (*stewardship, *sync):
        assert (ROOT / path).is_dir(), path
    for shared in ("src", "src/parishkit", "src/parishkit/ui"):
        assert shared not in (*stewardship, *sync)


@pytest.mark.parametrize(
    ("path", "products"),
    [
        ("src/parishkit/stewardship/cli.py", ["stewardship"]),
        ("src/parishkit/sync/views.py", ["sync"]),
        ("src/parishkit/statements/pdf.py", ["statements"]),
        ("src/parishkit/statementsy/a.py", ["stewardship", "sync"]),
        ("src/parishkit/ui/a.css", ["stewardship", "sync"]),
        ("pyproject.toml", ["stewardship"]),
        # Sync's locks lie outside its package (the intro spec says what to do).
        ("requirements/sync.txt", ["stewardship"]),
        ("deploy/sync/Dockerfile", []),
        ("docs/a.md", []),
        ("docsy/a.md", ["stewardship"]),
    ],
)
def test_a_path_counts_for_the_products_release_please_counts_it_for(path, products):
    """release_please.py's reading of exclude-paths, which the title check
    uses for a breaking change, is Release Please's."""
    assert [p for p in PACKAGES if tool.counts_for(p, path)] == products


@pytest.mark.parametrize("product", PACKAGES)
def test_each_changelog_keeps_its_lint_pragma_first(product):
    """Release Please adds each entry above the first version heading and
    keeps what is before it. Its entries break three Markdown rules, which
    the pragma there turns off; without it every release pull request would
    fail the Markdown lint."""
    text = (ROOT / f"docs/changelog/{product}.md").read_text()
    before, entry, _ = re.split(r"\n(###? v?[0-9[])", text, maxsplit=1)
    assert "<!-- pyml disable-num-lines 1000000 md012,md022,md024-->" in before
    assert entry


def test_the_release_commits_pass_the_commit_message_check():
    """The title is a chore(release) header, and the commit is signed off as
    the App that writes it."""
    config = CONFIGS["stewardship"]
    pattern = config["pull-request-title-pattern"]
    assert pattern == "chore(release): release${component} ${version}"
    conventions = json.loads(
        (ROOT / "tools/ci/commitlint/conventions.json").read_text()
    )
    assert "release" in conventions["scopes"] and "chore" in conventions["types"]
    assert re.fullmatch(
        r"parishkit-release-please\[bot\] "
        r"<\d+\+parishkit-release-please\[bot\]@users\.noreply\.github\.com>",
        config["signoff"],
    )
    # One pull request per product, so merging one releases only that one,
    # and its branch names the product.
    assert config["separate-pull-requests"] is True


def release_please():
    """release-please.yml, and its tag and build jobs."""
    workflow = yaml.safe_load((WORKFLOWS / "release-please.yml").read_text())
    assert list(workflow["jobs"]) == ["tag", "build"]
    return workflow, workflow["jobs"]["tag"], workflow["jobs"]["build"]


ACTION = "googleapis/release-please-action@"
# The product a build is of, in release-please.yml's expressions.
BUILT = (
    "inputs.product || "
    "(github.event.schedule == '47 5 * * *' && 'sync' || 'stewardship')"
)


def test_a_push_only_tags_and_a_build_follows_the_tagging():
    """Building reads every commit since the last release, so it runs on the
    schedule and on demand, never on a push (the App's hourly calls); tagging
    runs on both and comes first, since Release Please builds nothing while a
    merged release pull request is untagged."""
    workflow, tag, build = release_please()
    on = workflow[True]
    assert on["push"] == {"branches": ["main"]}
    # Stewardship's hourly, Sync's daily; what is built is told by the cron
    # line, so every copy of the expression must match it.
    assert [entry["cron"] for entry in on["schedule"]] == ["17 * * * *", "47 5 * * *"]
    product = on["workflow_dispatch"]["inputs"]["product"]
    assert product["options"] == ["stewardship", "sync", "statements"]
    assert product["default"] == "stewardship"
    assert build["env"] == {"PRODUCT": "${{ " + BUILT + " }}"}
    assert tag["if"] == "${{ github.ref == 'refs/heads/main' }}"
    assert tag["outputs"] == {"ready": "${{ steps.start.outputs.ready }}"}
    assert build["needs"] == "tag"
    assert build["if"] == (
        "${{ github.event_name != 'push' && needs.tag.outputs.ready == 'true' }}"
    )
    tagged = []
    for step in tag["steps"]:
        if ACTION in step.get("uses", ""):
            product = step["name"].split()[-2].lower()
            assert step["name"] == f"Tag a merged {product.title()} release"
            tagged.append(product)
            assert step["with"] == {
                "token": "${{ steps.token.outputs.token }}",
                "config-file": f".github/release-please/{product}.json",
                "skip-github-pull-request": True,
            }
    assert tagged == list(PACKAGES)
    *_, once, rebuild, warn = build["steps"]
    assert rebuild["with"] == {
        "token": "${{ steps.token.outputs.token }}",
        "config-file": ".github/release-please/${{ env.PRODUCT }}.json",
        "skip-github-release": True,
    }
    # The depth is checked before Release Please reads anything.
    _, fresh, depth, *rest, _ = build["steps"]
    assert depth["run"] == 'python3 tools/ci/release_please.py depth "$PRODUCT"'
    # A scheduled build leaves a current pull request, and its checks, alone.
    assert fresh["if"] == "${{ github.event_name == 'schedule' }}"
    for step in (depth, *rest):
        assert step["if"] == "${{ steps.fresh.outputs.fresh != 'true' }}"
    # The pinned action runs as it is, with the changelog's clean-up loaded
    # into it (#3444). A build without it still succeeds, which release.sh
    # needs, and warns.
    assert once["id"] == "once"
    assert "/tools/ci/changelog-once.cjs" in once["run"]
    assert (ROOT / "tools/ci/changelog-once.cjs").is_file()
    assert rebuild["env"] == {"NODE_OPTIONS": "${{ steps.once.outputs.option }}"}
    assert rebuild["id"] == "rebuild"
    assert warn["if"] == (
        "${{ steps.rebuild.outputs.prs_created == 'true' && "
        "steps.rebuild.outputs.changelog_once != 'true' }}"
    )
    assert warn["run"].startswith('echo "::warning::${PRODUCT}')
    checkout = build["steps"][0]["with"]
    assert checkout["fetch-depth"] == 0 and checkout["persist-credentials"] is False
    # main now, with its manifest, never behind the tags fetched with it.
    assert checkout["ref"] == "main"


def test_no_job_is_cancelled_or_run_twice_at_once():
    """A run may be between tagging a release and drafting it."""
    workflow, tag, build = release_please()
    assert "concurrency" not in workflow
    for job, group in (
        (tag, "release-please-tag"),
        (build, "release-please-build-${{ " + BUILT + " }}"),
    ):
        assert job["concurrency"] == {"group": group, "cancel-in-progress": False}
    assert tag["timeout-minutes"] <= 10 and build["timeout-minutes"] <= 45


def test_a_run_says_by_its_name_what_it_did():
    """release.sh merges only after a build on main's head, which it tells
    from a push's run, and from Sync's build, by the name
    (test_ops_scripts.py)."""
    workflow, _, _ = release_please()
    assert workflow["run-name"] == (
        "Release Please (${{ github.event_name == 'push' && 'tag' || "
        "format('build: {0}', " + BUILT + ") }})"
    )


@pytest.mark.parametrize("state", ["built", "behind", "missing"])
def test_the_schedule_leaves_a_current_pull_request_alone(tmp_path, state):
    """Only one built on main's head as it is now counts as current."""
    _, _, build = release_please()
    branch = "origin/release-please--branches--main--components--stewardship^"
    answer = {"built": "echo main", "behind": "echo old", "missing": "return 1"}
    git = (
        'git() { if [ "$*" = "rev-parse HEAD" ]; then echo main; '
        f'elif [ "${{!#}}" = "refs/remotes/{branch}" ]; then {answer[state]}; '
        "else exit 9; fi; }"
    )
    (tmp_path / "output").touch()
    result = run_step(tmp_path, build["steps"][1]["run"], git, PRODUCT="stewardship")
    assert result.returncode == 0, result.stderr
    written = (tmp_path / "output").read_text()
    assert written == ("fresh=true\n" if state == "built" else "")


def test_the_apps_token_is_narrow_and_reaches_only_pinned_actions():
    """github.token gets nothing but the build's read of the repository. The
    App's token is for this repository alone, with the three permissions
    Release Please uses, and only the pinned Release Please action receives
    it."""
    workflow, tag, build = release_please()
    assert workflow["permissions"] == {} and "permissions" not in tag
    assert build["permissions"] == {"contents": "read"}
    minted = 0
    for job in (tag, build):
        for step in job["steps"]:
            if "create-github-app-token@" in step.get("uses", ""):
                minted += 1
                assert step["with"] == {
                    # client-id, not app-id: the action deprecated app-id
                    # in v3.4.0 (#3481).
                    "client-id": "${{ vars.RELEASE_PLEASE_CLIENT_ID }}",
                    "private-key": "${{ secrets.RELEASE_PLEASE_APP_PRIVATE_KEY }}",
                    "permission-contents": "write",
                    "permission-pull-requests": "write",
                    "permission-issues": "write",
                }
            elif "outputs.token" in json.dumps(step):
                assert step["uses"].startswith(ACTION)
    text = (WORKFLOWS / "release-please.yml").read_text()
    assert minted == text.count("secrets.") == 2
    pinned = re.findall(r"uses: (\S+?)@[0-9a-f]{40} # v\d+\.\d+\.\d+\n", text)
    steps = [step for job in (tag, build) for step in job["steps"]]
    assert len(pinned) == sum("uses" in step for step in steps) == 7
    assert set(pinned) == {
        "actions/checkout",
        "actions/create-github-app-token",
        "googleapis/release-please-action",
    }
    ready = "${{ steps.start.outputs.ready == 'true' }}"
    start, mint, first, *others = tag["steps"]
    assert start["id"] == "start" and "uses" not in start
    assert mint["if"] == first["if"] == ready
    for other in others:
        assert other["if"] == (
            "${{ !cancelled() && steps.token.outcome == 'success' }}"
        )


@pytest.mark.parametrize(
    ("listed", "code", "ready"),
    [(0, 0, True), (2, 0, False), (128, 1, False), (124, 1, False)],
)
def test_nothing_happens_before_the_last_hand_made_tag(tmp_path, listed, code, ready):
    """git ls-remote --exit-code answers 2 when no ref matches: do nothing.
    Any other failure, the limit included, fails the run."""
    _, tag, _ = release_please()
    output = tmp_path / "output"
    output.touch()
    result = subprocess.run(
        # A function stands in for timeout and the git call it would run.
        [
            "bash",
            "-e",
            "-c",
            f"timeout() {{ return {listed}; }}\n{tag['steps'][0]['run']}",
        ],
        env={
            "PATH": os.environ["PATH"],
            "GITHUB_OUTPUT": str(output),
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "o/r",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert output.read_text() == ("ready=true\n" if ready else "")


def history(tmp_path, monkeypatch, product, changes, tagged):
    """A repository in tmp_path whose main has one commit per entry of
    changes (the path each commit changes, oldest first) after a start, a
    configuration for product that reads 3 commits, and the manifest; the
    start is product's release tag when tagged, else bootstrap-sha."""

    def git(*args):
        identity = ("-c", "user.name=T", "-c", "user.email=t@example.org")
        return subprocess.run(
            ["git", *identity, *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    # Each commit a minute after the one before, as dated() makes them.
    monkeypatch.setenv("GIT_COMMITTER_DATE", "@1700000000 +0000")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "start")
    path, version = PACKAGES[product], "1.0.0"
    start = git("rev-parse", "HEAD")
    if tagged:
        git("tag", f"{product}-v{version}")
        start = f"refs/tags/{product}-v{version}"
    for number, change in enumerate(changes):
        (tmp_path / change).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / change).write_text(f"{number}\n")
        git("add", change)
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{1700000060 * (number + 2)} +0000")
        git("commit", "-q", "-m", f"fix: change {number}")
    config = {
        **CONFIGS[product],
        "bootstrap-sha": git("rev-parse", "HEAD~" + str(len(changes))),
        "commit-search-depth": 3,
    }
    directory = tmp_path / ".github" / "release-please"
    directory.mkdir(parents=True)
    (directory / f"{product}.json").write_text(json.dumps(config))
    (tmp_path / tool.MANIFEST).write_text(json.dumps({path: version}))
    return start


OWN = {
    "stewardship": "src/parishkit/stewardship/a.py",
    "sync": "src/parishkit/sync/a.py",
    "statements": "src/parishkit/statements/a.py",
}
# A path that counts for none of them.
ELSEWHERE = "docs/a.md"


@pytest.mark.parametrize("product", PACKAGES)
@pytest.mark.parametrize("tagged", [True, False])
@pytest.mark.parametrize(
    ("changes", "lost"),
    [
        # Fewer commits than the depth, or the product's own among the
        # newest three: nothing is lost, however far main has moved.
        (["own", "else"], None),
        (["else", "else", "else", "own", "else", "else"], None),
        (["own", "else", "else"], None),
        # The product's own change is the fourth newest, beyond the depth.
        (["own", "else", "else", "else"], 4),
        (["own", "else", "own", "else", "else", "else"], 6),
    ],
)
def test_a_build_fails_only_when_release_please_would_lose_a_change(
    tmp_path, monkeypatch, capsys, product, tagged, changes, lost
):
    """Release Please reads commit-search-depth commits, newest first, and
    keeps those that change the product's files; it starts from the tag the
    manifest names, or from bootstrap-sha without one (a product never
    released, or a failed release's tag that an administrator deleted after
    all). So a build fails only when one of the product's own changes lies
    beyond the depth, and says how deep it must read (#3413)."""
    paths = [OWN[product] if change == "own" else ELSEWHERE for change in changes]
    start = history(tmp_path, monkeypatch, product, paths, tagged)
    assert tool.main(["depth", product]) == (1 if lost else 0)
    out = capsys.readouterr().out
    assert f"{len(changes)} commits since {start}" in out
    assert ("::error::" in out) == bool(lost)
    if lost:
        assert f"it is commit {lost} counting back" in out
        assert f"commit-search-depth in .github/release-please/{product}.json" in out
        assert f"to at least {lost} for this release" in out


def dated(tmp_path, minutes, *args):
    """Run a git command in tmp_path that commits at that many minutes after
    history()'s first commit."""
    when = f"@{1700000000 + 60 * minutes} +0000"
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.org", *args],
        cwd=tmp_path,
        env={**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when},
        check=True,
        capture_output=True,
    )


def change(tmp_path, path, minutes, text):
    """Commit a change to path at that many minutes, with message text."""
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text(f"{minutes}\n")
    dated(tmp_path, minutes, "add", path)
    dated(tmp_path, minutes, "commit", "-q", "-m", text)


@pytest.mark.parametrize(
    ("text", "lost"),
    [
        ("fix(sync): a", True),
        ("feat: a", True),
        ("refactor!: a", True),
        ("chore: a\n\nBREAKING CHANGE: b", True),
        # Neither the version nor the changelog would show these.
        ("ci(sync): a", False),
        ("docs: a", False),
        ("Not a conventional header", False),
    ],
)
def test_a_lost_commit_matters_only_if_it_changes_the_release(
    tmp_path, monkeypatch, text, lost
):
    history(tmp_path, monkeypatch, "sync", [], tagged=True)
    change(tmp_path, OWN["sync"], 10, text)
    for minutes in (11, 12, 13):
        change(tmp_path, ELSEWHERE, minutes, f"fix: elsewhere {minutes}")
    assert bool(tool.check_depth("sync")) is lost


def merged_branch(tmp_path, branch_minutes, main_minutes, merge_minutes, title):
    """A branch commit changing Sync's files at branch_minutes, main
    commits elsewhere at main_minutes, then the branch merged at
    merge_minutes, as GitHub merges a pull request."""
    dated(tmp_path, 0, "switch", "-q", "-c", "topic")
    change(tmp_path, OWN["sync"], branch_minutes, "fix(sync): a")
    dated(tmp_path, 0, "switch", "-q", "main")
    for minutes in main_minutes:
        change(tmp_path, ELSEWHERE, minutes, f"fix: elsewhere {minutes}")
    message = f"Merge pull request #1 from o/topic\n\n{title}"
    dated(tmp_path, merge_minutes, "merge", "-q", "--no-ff", "-m", message, "topic")


def test_an_old_branch_commit_is_carried_by_its_merge(tmp_path, monkeypatch):
    """The branch commit, dated before four of main's, is fifth in Release
    Please's order, beyond the depth of 3; the merge, first, carries it."""
    history(tmp_path, monkeypatch, "sync", [], tagged=True)
    merged_branch(tmp_path, 5, (6, 7, 8, 9), 10, "fix(sync): a")
    assert tool.check_depth("sync") == []


def test_a_branch_commit_dated_before_the_release_is_never_read(tmp_path, monkeypatch):
    """Release Please stops at the release; the commit is after it in its
    order, so no depth would reach it, and its merge carries it."""
    history(tmp_path, monkeypatch, "sync", [], tagged=True)
    merged_branch(tmp_path, -5, (6, 7, 8, 9), 10, "fix(sync): a")
    sha = git_out(tmp_path, "rev-parse", "topic")
    assert sha not in dict(tool.read_commits("refs/tags/sync-v1.0.0"))
    assert tool.check_depth("sync") == []


def test_a_merge_beyond_the_depth_is_lost(tmp_path, monkeypatch):
    history(tmp_path, monkeypatch, "sync", [], tagged=True)
    merged_branch(tmp_path, 5, (), 6, "fix(sync): a")
    for minutes in (7, 8, 9):
        change(tmp_path, ELSEWHERE, minutes, f"fix: elsewhere {minutes}")
    (problem,) = tool.check_depth("sync")
    merge = git_out(tmp_path, "rev-parse", "HEAD~3")
    assert problem.startswith(f"{merge} changes sync's files")
    assert "to at least 4 " in problem


def git_out(tmp_path, *args):
    """A git command's output in tmp_path."""
    return subprocess.run(
        ["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_a_merge_counts_its_changes_against_its_first_parent(tmp_path, monkeypatch):
    """A merge commit changes what its branch brought to main, as check_missed
    reads it; the branch's own commits count too, as Release Please lists
    them."""
    history(tmp_path, monkeypatch, "sync", [], tagged=False)
    identity = ("-c", "user.name=T", "-c", "user.email=t@example.org")

    def git(*args):
        subprocess.run(["git", *identity, *args], check=True, capture_output=True)

    git("switch", "-q", "-c", "topic")
    (tmp_path / OWN["sync"]).parent.mkdir(parents=True)
    (tmp_path / OWN["sync"]).write_text("x\n")
    git("add", OWN["sync"])
    git("commit", "-q", "-m", "feat(sync): a")
    git("switch", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "Merge pull request #1", "topic")
    commits = tool.commit_files(git_head(tmp_path))
    assert [files for _, files in commits] == [[OWN["sync"]]] * 2


def git_head(tmp_path):
    """The first commit of the repository in tmp_path."""
    return subprocess.run(
        ["git", "rev-list", "--max-parents=0", "HEAD"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.mark.parametrize(
    ("product", "recorded", "tags", "behind"),
    [
        # 1.49.0 was released the old way, and the manifest still says 1.48.0.
        ("stewardship", "1.48.0", "stewardship-v1.48.0 stewardship-v1.49.0", "1.49.0"),
        ("stewardship", "1.49.0", "stewardship-v1.48.0 stewardship-v1.49.0", None),
        # Compared as numbers, not as text, under either form of the tag.
        ("stewardship", "1.9.0", "v1.9.0 v1.10.0", "1.10.0"),
        ("stewardship", "1.10.0", "v1.9.0 v1.10.0", None),
        ("stewardship", "1.23.0", "v1.23.0 stewardship-v1.24.0", "1.24.0"),
        # A failed release keeps its tag, and its number is used either way.
        ("stewardship", "1.50.0", "stewardship-v1.49.0 stewardship-v1.50.0", None),
        ("stewardship", "1.50.0", "stewardship-v1.49.0", None),
        # Another product's tag, or one that is no release, says nothing.
        ("stewardship", "1.49.0", "sync-v2.0.0 stewardship-v2 vnext", None),
        # A product never released, and one whose manifest missed it.
        ("sync", "0.0.0", "stewardship-v1.49.0 v1.23.0", None),
        ("sync", "0.0.0", "sync-v0.1.0", "0.1.0"),
        ("statements", "0.0.0", "stewardship-v2.0.0 sync-v3.0.0", None),
        ("statements", "0.0.0", "statements-v1.0.0", "1.0.0"),
        ("statements", "1.0.0", "statements-v1.0.0 statements-v1.1.0", "1.1.0"),
    ],
)
def test_a_build_fails_when_a_release_is_newer_than_the_manifest(
    tmp_path, monkeypatch, capsys, product, recorded, tags, behind
):
    """Release Please counts up from the manifest, so behind the last release
    it would open a pull request for a version that already shipped."""

    def git(*args):
        identity = ("-c", "user.name=T", "-c", "user.email=t@example.org")
        return subprocess.run(
            ["git", *identity, *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    path = PACKAGES[product]
    config = {
        **CONFIGS[product],
        "packages": {path: PACKAGE[product]},
    }
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "start")
    config["bootstrap-sha"] = git("rev-parse", "HEAD")
    for tag in tags.split():
        git("tag", tag)
    directory = tmp_path / ".github" / "release-please"
    directory.mkdir(parents=True)
    (directory / f"{product}.json").write_text(json.dumps(config))
    (tmp_path / tool.MANIFEST).write_text(json.dumps({path: recorded}))
    assert tool.main(["depth", product]) == (1 if behind else 0)
    out = capsys.readouterr().out
    assert ("::error::" in out) == bool(behind)
    if behind:
        # It says what to set, and where.
        assert f'set "{path}" to {behind} in .release-please-manifest.json' in out
        assert f"VERSION to {behind} in {version_file(product)}" in out


def release_step(name):
    """One named step of release.yml's check-tag job."""
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
    steps = workflow["jobs"]["check-tag"]["steps"]
    (step,) = [step for step in steps if step.get("name") == name]
    return step["run"]


def run_step(tmp_path, script, stand_ins, **env):
    """Run a workflow step's script with stand-in functions in tmp_path."""
    return subprocess.run(
        ["bash", "-e", "-c", f"{stand_ins}\n{script}"],
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "GITHUB_REF_NAME": "stewardship-v1.2.3",
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_OUTPUT": str(tmp_path / "output"),
            "RELEASE_COMMIT": "abc",
            **env,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize(
    ("version", "manifest", "held", "error"),
    [
        ("1.2.3", "1.2.3", True, None),
        ("1.2.4", "1.2.4", True, "is not the version of its commit"),
        # A version file alone is not a release: only a release pull request
        # changes the manifest with it.
        ("1.2.3", "1.2.2", True, "manifest: 1.2.2"),
        ("1.2.3", "1.2.3", False, "main does not hold"),
    ],
)
def test_only_a_merged_release_pull_request_makes_a_release_tag(
    tmp_path, version, manifest, held, error
):
    """main holds the commit, and its version file and manifest name the tag."""
    source = tmp_path / "src/parishkit/stewardship"
    source.mkdir(parents=True)
    (source / "version.py").write_text(f'VERSION = "{version}"\n')
    (tmp_path / ".release-please-manifest.json").write_text(f'{{".": "{manifest}"}}')
    git = f'git() {{ [ "$1" = merge-base ] && return {int(not held)}; echo abc; }}'
    result = run_step(tmp_path, release_step("Validate release tag"), git)
    assert result.returncode == (1 if error else 0), result.stderr
    if error:
        assert "::error::" in result.stdout and error in result.stdout
    else:
        assert (tmp_path / "output").read_text() == "commit=abc\n"


@pytest.mark.parametrize("status", [0, 1, 3])
def test_the_release_order_is_checked_without_its_own_tag(tmp_path, status):
    """A pull request merged on GitHub skips release.sh's check (#1834)."""
    python = f'python3() {{ echo "$*" >calls; return {status}; }}'
    result = run_step(tmp_path, release_step("Check the release order"), python)
    assert result.returncode == min(status, 1)
    assert ("::error::" in result.stdout) == bool(status)
    assert (tmp_path / "calls").read_text().split() == [
        "tools/stewardship-ops/release_evidence.py",
        "release-order",
        "--commit",
        "abc",
        "--releasing",
        "stewardship-v1.2.3",
    ]


@pytest.mark.parametrize(
    ("selection", "lookup", "starts"),
    [
        ("", 0, True),
        ("77\\tcompleted\\tsuccess\\tabc\\t0\\t1", 0, False),
        ("77\\tin_progress\\t-\\tabc\\t0\\t1", 0, False),
        # Never papered over by a second try.
        ("77\\tcompleted\\tfailure\\tabc\\t0\\t1", 0, False),
        ("77\\tunreadable\\tsuccess\\tabc\\t0\\t1", 0, False),
        ("", 1, False),
    ],
)
def test_a_release_starts_its_own_full_run_unless_one_covers_it(
    tmp_path, selection, lookup, starts
):
    """Merge first, then test (#3241): the run is dispatched on the tag, so
    main can move on, and only when no run decides for the tagged tree. A
    failed lookup fails the step rather than start one."""
    stand_ins = (
        f"python3() {{ printf '{selection}'; return {lookup}; }}\n"
        'gh() { echo "$*" >>calls; }'
    )
    script = release_step("Start a full CI run unless one covers the release")
    result = run_step(tmp_path, script, stand_ins)
    assert result.returncode == lookup, result.stderr
    calls = tmp_path / "calls"
    assert (calls.read_text() if calls.exists() else None) == (
        "workflow run ci.yml --repo o/r --ref stewardship-v1.2.3 -f jobs=all\n"
        if starts
        else None
    )


def test_what_a_stale_changelog_misses_reaches_the_release_notes(
    tmp_path, monkeypatch, capsys
):
    """A release pull request may be merged before it is rebuilt for main's
    newest changes. The release has them, so its notes list them, as Release
    Please would; a breaking one, hidden under this version, refuses it."""

    def git(*args):
        identity = ("-c", "user.name=T", "-c", "user.email=t@example.org")
        return subprocess.run(
            ["git", *identity, *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def land(number, title, path, commit="test: a"):
        git("checkout", "-q", "-b", f"p{number}", "main")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(f"{number}\n")
        git("add", "-A")
        git("commit", "-q", "-m", commit)
        git("checkout", "-q", "main")
        message = f"Merge pull request #{number} from o/p\n\n{title}"
        git("merge", "-q", "--no-ff", "-m", message, f"p{number}")
        return git("rev-parse", "HEAD")

    def release():
        git("checkout", "-q", "-B", "released", "main")
        git("merge", "-q", "--no-ff", "-m", "Merge the release", "release")
        return git("rev-parse", "HEAD")

    monkeypatch.chdir(tmp_path)
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "start")
    land(1, "feat(stewardship): in the changelog", "src/parishkit/stewardship/a.py")
    git("checkout", "-q", "-b", "release")
    git("commit", "-q", "--allow-empty", "-m", "chore(release): release")
    git("checkout", "-q", "main")
    # Built on main's head: nothing is missing, and nothing is printed.
    assert tool.main(["missed", "stewardship", release()]) == 0
    assert capsys.readouterr().out == ""
    git("checkout", "-q", "main")
    fixed = land(2, "fix(ui): the menu", "src/parishkit/ui/a.css")
    land(3, "refactor: hidden, as in a changelog", "src/parishkit/ui/b.css")
    land(4, "feat(sync): another product's", "src/parishkit/sync/a.py")
    assert tool.main(["missed", "stewardship", release()]) == 0
    out = capsys.readouterr().out
    assert out.startswith("\n### Also in this release\n\n")
    assert [line for line in out.splitlines() if line.startswith("* ")] == [
        f"* fix(ui): the menu ({fixed})"
    ]
    git("checkout", "-q", "main")
    path = "src/parishkit/stewardship/b.py"
    broke = land(5, "fix(stewardship): b", path, commit="fix!: need PostgreSQL 19")
    assert tool.main(["missed", "stewardship", release()]) == 1
    assert f"::error::This release: {broke} is a breaking" in capsys.readouterr().out
    # The same one after a major version's pull request is only listed.
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    Path(".release-please-manifest.json").write_text('{".": "2.0.0"}')
    monkeypatch.setattr(
        tool, "package", lambda product: ({}, ".", {"exclude-paths": []})
    )
    assert tool.main(["missed", "stewardship", release()]) == 0
    assert f"* fix(stewardship): b ({broke})" in capsys.readouterr().out


def test_both_uses_of_the_missed_changes_name_the_release_commit():
    """check-tag refuses before the full run starts; validate puts the list
    first in what is added to the notes."""
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
    command = 'tools/ci/release_please.py missed stewardship "${RELEASE_COMMIT}"'
    names = [step.get("name") for step in workflow["jobs"]["check-tag"]["steps"]]
    assert names.index("Check the changes its changelog misses") < names.index(
        "Start a full CI run unless one covers the release"
    )
    assert command in release_step("Check the changes its changelog misses")
    (notes,) = [
        step
        for step in workflow["jobs"]["validate"]["steps"]
        if step.get("name") == "Generate release notes"
    ]
    assert f"python {command} > release-notes.md" in notes["run"]
    assert notes["env"]["RELEASE_COMMIT"] == "${{ needs.check-tag.outputs.commit }}"


def test_only_the_first_job_can_start_runs_and_everything_waits_for_it():
    """validate installs packages, so it only reads; and a failure
    anywhere ends in the job that says how to recover."""
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
    jobs = workflow["jobs"]
    for name, job in jobs.items():
        writes = job["permissions"].get("actions") == "write"
        assert writes == (name == "check-tag"), name
    assert jobs["validate"]["needs"] == "check-tag"
    recovery = jobs["recovery"]
    assert set(recovery["needs"]) == set(jobs) - {"recovery"}
    assert recovery["if"] == "${{ failure() || cancelled() }}"
    assert recovery["permissions"] == {"contents": "read"}


# GitHub's answers about a release by its tag, which it gives for a published
# one only, and what release-unpublished.sh makes of each: its exit status.
NOT_FOUND = 'echo \'{"status":"404"}gh: Not Found (HTTP 404)\' >&2; return 1'
RELEASE_ANSWERS = [
    ("echo false", 3),
    (NOT_FOUND, 0),
    ("echo 'gh: Server Error (HTTP 502)' >&2; return 1", 1),
    ("return 124", 1),
    ("echo", 1),
]


def asking(answer):
    """Stand-ins for what release-unpublished.sh runs, from the repository."""
    return (
        f'cd "{ROOT}"\n'
        f'gh() {{ echo "$*" >>"$GH_CALLS"; {answer}; }}\n'
        'timeout() { shift; "$@"; }\n'
        "sleep() { :; }\n"
        "export -f gh timeout sleep"
    )


@pytest.mark.parametrize(("answer", "status"), RELEASE_ANSWERS)
@pytest.mark.parametrize("job", ["check-tag", "publish-image", "sign-release"])
def test_a_re_run_of_a_published_release_stops(tmp_path, job, answer, status):
    """It starts no test run, builds and pushes no image, which would carry
    the published version's image tag, and signs nothing (#3216). A failed
    release, whose draft
    GitHub does not find by tag, goes on; no answer stops it, after three
    tries."""
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
    steps = workflow["jobs"][job]["steps"]
    names = [step.get("name") for step in steps]
    step = steps[names.index("Refuse a published release")]
    # Nothing but the checkout and the tag's own checks may come before it.
    assert names.index(step["name"]) <= 2 and "if" not in step
    assert not any(
        word in json.dumps(steps[: names.index(step["name"])])
        for word in ("docker", "workflow run")
    )
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert workflow["jobs"][job]["permissions"]["contents"] == "read"
    calls = tmp_path / "calls"
    result = run_step(tmp_path, step["run"], asking(answer), GH_CALLS=str(calls))
    assert result.returncode == status, result.stdout + result.stderr
    call = "api repos/o/r/releases/tags/stewardship-v1.2.3 --jq .draft"
    assert calls.read_text().splitlines() == [call] * (3 if status == 1 else 1)
    assert ("::error::" in result.stdout) == bool(status)
    assert ("is already published" in result.stdout) == (status == 3)
    assert ("Cannot tell whether" in result.stdout) == (status == 1)


@pytest.mark.parametrize(("answer", "status"), [*RELEASE_ANSWERS, (None, 1)])
def test_a_failed_run_says_how_to_recover(tmp_path, answer, status):
    """Only a release GitHub says is unpublished is spent, and even that keeps
    its draft and tag. A published one stands, and without an answer (or
    without the script, when the checkout failed) nothing is deleted."""
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
    checkout, step = workflow["jobs"]["recovery"]["steps"]
    assert checkout["continue-on-error"] is True
    summary = tmp_path / "summary"
    result = run_step(
        tmp_path,
        step["run"],
        asking(answer) if answer else "",
        GITHUB_STEP_SUMMARY=str(summary),
        GITHUB_RUN_ID="99",
        GH_CALLS=str(tmp_path / "calls"),
    )
    assert result.returncode == 0, result.stderr
    text = summary.read_text()
    if status:
        assert "release delete" not in text and "bootstrap-sha" not in text
        assert "is not published" not in result.stdout + text
        assert "never use its version number again" in text
        assert ("the release stands. Delete neither" in text) == (status == 3)
        assert ("Delete nothing until you know" in text) == (status == 1)
        assert ("`gh run rerun 99 --failed`" in text) == (status == 1)
        return
    assert "::error::stewardship-v1.2.3 is not published" in result.stdout
    assert "`gh run rerun 99 --failed`" in text
    assert "Never use this number again" in text
    # The tag ruleset refuses everyone but the release App, so the draft and
    # the tag stay (#3339), and the next release is told to look past them.
    assert "Leave the draft and its tag" in text
    assert "release delete" not in text and "bootstrap-sha" not in text
    assert "never re-run this run or publish the draft" in text
    assert (
        "adds `stewardship-v1.2.3` to `UNPUBLISHED_TAGS` in `tools/release_tags.py`"
        in text
    )
    assert "\nUNPUBLISHED_TAGS = (" in (ROOT / "tools/release_tags.py").read_text()
    # First, since the parity test is blind to the failure without the entry.
    assert text.index("UNPUBLISHED_TAGS") < text.index("Never edit a migration")
    (header,) = re.findall("`(fix.*?)`", text)
    assert header == (
        "fix(stewardship): also ship 1.2.3 (docs/changelog/stewardship.md)"
    )
    assert tool.rank(header) == 1


# Stands in for gh: records each call, answers `release view` from DRAFT,
# BODY and ASSETS (the names of the draft's finished uploads, which the
# step's --jq selects), downloads an asset from the directory EARLIER, and
# fails an upload when FAIL_UPLOAD is set and a download when FAIL_DOWNLOAD
# is.
FAKE_GH = """
gh() {
    echo "$*" >>gh.calls
    case "$*" in
        *"--json isDraft"*) [ -n "$DRAFT" ] || return 1; echo "$DRAFT" ;;
        *"--json body"*) echo "$BODY" ;;
        *"--json assets"*) printf '%s' "${ASSETS-}" ;;
        "release upload"*) [ -z "${FAIL_UPLOAD-}" ] || return 1 ;;
        "release download"*)
            [ -z "${FAIL_DOWNLOAD-}" ] || return 1
            mkdir -p "$7"; cp "$EARLIER/$5" "$7/" ;;
    esac
}
"""
# Stewardship's release record (#3216), installer (#3689) and one-command
# script (#3215), as the publish job downloads them.
INSTALLER = "parishkit-stewardship-install-1.2.3.pyz"
SCRIPT = "parishkit-stewardship-install-1.2.3.sh"
RECORD = (
    "release.json",
    "schema-fingerprint.json",
    INSTALLER,
    SCRIPT,
    "SHA256SUMS",
    "release.json.sigstore.json",
    "schema-fingerprint.json.sigstore.json",
    f"{INSTALLER}.sigstore.json",
    f"{SCRIPT}.sigstore.json",
    "SHA256SUMS.sigstore.json",
)


# Sync's own (task 15.2 of docs/specs/sync/deployment/tasks.md), which has no
# schema fingerprint yet.
SYNC_INSTALLER = "parishkit-sync-install-1.2.3.pyz"
SYNC_SCRIPT = "parishkit-sync-install-1.2.3.sh"
SYNC_FILES = (
    "release.json",
    SYNC_INSTALLER,
    SYNC_SCRIPT,
    "SHA256SUMS",
    "release.json.sigstore.json",
    f"{SYNC_INSTALLER}.sigstore.json",
    f"{SYNC_SCRIPT}.sigstore.json",
    "SHA256SUMS.sigstore.json",
)


def sync_file(asset, image="x"):
    """As record_file, for a file of Sync's release."""
    if asset == "release.json":
        return json.dumps({"sync_image": image, "caddy_image": "c"}) + "\n"
    return f"{asset}\n"


def sync_sums(image="x"):
    """The sign job's output: each file's sha256, as sha256sum prints them."""
    return "\n".join(
        f"{hashlib.sha256(sync_file(asset, image).encode()).hexdigest()}  {asset}"
        for asset in sorted(SYNC_FILES)
    )


def record_file(asset, image="x"):
    """The bytes of a record asset in these tests: release.json names image
    (the publish step compares it with the notes' line), the rest their name."""
    if asset == "release.json":
        return json.dumps({"stewardship_image": image}) + "\n"
    return f"{asset}\n"


NOTES = "\nEvidence.\n"


def publish(tmp_path, product, recorded="x", **env):
    """Run a release workflow's publish step, with a record naming the image
    recorded, the pushed image x and the notes', the installer's and the
    script's own checksums as Stewardship's job outputs (env may replace them); return
    its result and gh calls."""
    name, job = ("release.yml", "publish")
    if product == "sync":
        name, job = ("sync-release.yml", "release")
    workflow = yaml.safe_load((WORKFLOWS / name).read_text())
    step = workflow["jobs"][job]["steps"][-1]
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "release-notes.md").write_text(NOTES)
    (tmp_path / "release-record").mkdir()
    files, text = (
        (SYNC_FILES, sync_file) if product == "sync" else (RECORD, record_file)
    )
    for asset in files:
        (tmp_path / "release-record" / asset).write_text(text(asset, recorded))
    values = dict.fromkeys((step.get("env") or {}), "value")
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", FAKE_GH + step["run"]],
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "SIGNER": "signer",
            "OIDC_ISSUER": "issuer",
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "o/r",
            **values,
            "GITHUB_REF_NAME": f"{product}-v1.2.3",
            "VERSION": "1.2.3",
            "DRAFT": "true",
            "BODY": "## [1.2.3] The changelog",
            "REFERENCE": "x",
            "NOTES_SHA256": hashlib.sha256(NOTES.encode()).hexdigest(),
            "INSTALLER_SHA256": hashlib.sha256(
                record_file(INSTALLER).encode()
            ).hexdigest(),
            "SCRIPT_SHA256": hashlib.sha256(record_file(SCRIPT).encode()).hexdigest(),
            "FILES": sync_sums(recorded),
            **env,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result, (tmp_path / "gh.calls").read_text().splitlines()


@pytest.mark.parametrize(
    ("product", "assets", "publishes"),
    [
        # The record, its checksums and their provenance bundles (#3216).
        (
            "stewardship",
            [f"release-record/{asset}" for asset in RECORD],
            "--title stewardship-v1.2.3 {} --latest",
        ),
        (
            "sync",
            [f"release-record/{asset}" for asset in SYNC_FILES],
            "--title Sync 1.2.3 {} --latest=false",
        ),
    ],
)
def test_a_release_is_published_last_and_whole(tmp_path, product, assets, publishes):
    """The draft gets its assets, then its complete notes and its
    publication in one call; nothing is replaced (HT-R-007), and only
    Stewardship's is marked latest."""
    result, calls = publish(tmp_path, product)
    assert result.returncode == 0, result.stderr
    tag = f"{product}-v1.2.3"
    done = publishes.format("--notes-file notes.md --draft=false")
    writes = [call for call in calls if not call.startswith("release view")]
    assert writes == [
        *(f"release upload {tag} {asset}" for asset in assets),
        f"release edit {tag} {done}",
    ]
    assert calls[-1] == writes[-1]
    notes = (tmp_path / "notes.md").read_text()
    assert notes.startswith("## [1.2.3] The changelog\n\n")
    assert ("Application image: `x`" in notes) == (product == "stewardship")
    if product == "sync":
        # How a person checks the image: by the one workflow and this tag.
        signer = "--certificate-identity signer@refs/tags/sync-v1.2.3"
        assert f"cosign verify {signer} --certificate-oidc-issuer issuer x\n" in notes


@pytest.mark.parametrize("product", PACKAGES)
def test_only_a_draft_is_ever_changed(tmp_path, product):
    """A published release, or none at all, is refused untouched; a failed
    upload leaves the draft unpublished with its notes as they were."""
    for name, draft in (("published", "false"), ("missing", "")):
        result, calls = publish(tmp_path / name, product, DRAFT=draft)
        assert result.returncode == 1, name
        out = (product, draft) == ("sync", "false")
        said = "is published already" if out else "has no draft release to publish"
        assert said in result.stdout, name
        assert calls == [f"release view {product}-v1.2.3 --json isDraft --jq .isDraft"]
    result, calls = publish(tmp_path / "upload", product, FAIL_UPLOAD="1")
    assert result.returncode != 0
    assert not any(call.startswith("release edit") for call in calls)
    if product == "stewardship":
        # A failed upload may leave a broken asset on the draft: the same way
        # out as for a different file (#3216 review).
        assert "Uploading release.json failed." in result.stdout
        assert "gh release delete-asset stewardship-v1.2.3 NAME" in result.stdout


@pytest.mark.parametrize(
    ("change", "error"),
    [
        # A record from another attempt, or one replaced through the
        # artifact service, names another image than publish-image pushed.
        ({"recorded": "y"}, "The release record names y, but publish-image pushed x."),
        # Notes that are not the bytes validate wrote.
        (
            {"NOTES_SHA256": "0" * 64},
            "The release notes are not the ones the validate job wrote",
        ),
        # An installer that is not the one sign-release built (#3689), or no
        # checksum to hold it to.
        ({"INSTALLER_SHA256": "0" * 64}, "is not the one the sign-release job built"),
        ({"INSTALLER_SHA256": ""}, "is not the one the sign-release job built"),
        # The same of the one-command script (#3215).
        ({"SCRIPT_SHA256": "0" * 64}, "is not the one the sign-release job made"),
        ({"SCRIPT_SHA256": ""}, "is not the one the sign-release job made"),
    ],
)
def test_the_artifacts_must_match_the_job_outputs(tmp_path, change, error):
    """The notes and the record come through the artifact service, which
    describe-image's third-party code could write to; the image and the
    notes' checksum come from job outputs, which it cannot change. Any
    mismatch stops the job before anything is uploaded, with the draft
    unpublished (#3216 review)."""
    result, calls = publish(tmp_path, "stewardship", **change)
    assert result.returncode == 1
    assert error in result.stdout
    assert "stewardship-v1.2.3 stays unpublished" in result.stdout
    assert calls == ["release view stewardship-v1.2.3 --json isDraft --jq .isDraft"]


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (
            {"recorded": "y"},
            "The release record names y, but the publish job pushed x.",
        ),
        ({"FILES": ""}, "are not the ones the sign job made"),
        # One file more, one fewer, and one with another content.
        (
            {"FILES": f"{sync_sums()}\n{'0' * 64}  more"},
            "are not the ones the sign job",
        ),
        ({"FILES": sync_sums().partition("\n")[2]}, "are not the ones the sign job"),
        ({"FILES": sync_sums("y")}, "are not the ones the sign job made"),
    ],
)
def test_syncs_files_must_match_the_sign_jobs_output(tmp_path, change, error):
    """They come through the artifact service, and the output can't be changed. Any
    mismatch stops the job before anything is uploaded."""
    result, calls = publish(tmp_path, "sync", **change)
    assert result.returncode == 1
    assert error in result.stdout and "sync-v1.2.3 stays unpublished" in result.stdout
    assert calls == ["release view sync-v1.2.3 --json isDraft --jq .isDraft"]


@pytest.mark.parametrize("files", [SYNC_FILES[1:], (*SYNC_FILES, "more")])
def test_a_sync_release_has_exactly_its_files(tmp_path, monkeypatch, files):
    """Even if the sign job itself made one fewer or one more."""
    monkeypatch.setitem(globals(), "SYNC_FILES", files)
    result, calls = publish(tmp_path, "sync")
    assert result.returncode == 1
    assert "are not the ones the sign job made" in result.stdout
    assert calls == ["release view sync-v1.2.3 --json isDraft --jq .isDraft"]


def test_syncs_release_that_is_out_is_said_to_be_out(tmp_path):
    """GitHub may have published it and then reported an error, so the job is run
    again. It must not say that the draft is missing, or to make one."""
    result, calls = publish(tmp_path, "sync", DRAFT="false")
    assert result.returncode == 1 and len(calls) == 1
    assert "sync-v1.2.3 is published already, and it stands" in result.stdout
    assert "no draft" not in result.stdout


def test_a_re_run_finishes_syncs_draft_without_replacing_a_file(tmp_path):
    """As Stewardship's, below."""
    earlier = tmp_path / "earlier-assets"
    earlier.mkdir()
    for asset in SYNC_FILES[:3]:
        (earlier / asset).write_text(sync_file(asset))
    given = {"ASSETS": "\n".join(SYNC_FILES[:3]), "EARLIER": str(earlier)}
    result, calls = publish(tmp_path / "same", "sync", **given)
    assert result.returncode == 0, result.stdout + result.stderr
    uploads = [call for call in calls if call.startswith("release upload")]
    assert uploads == [
        f"release upload sync-v1.2.3 release-record/{asset}" for asset in SYNC_FILES[3:]
    ]
    (earlier / SYNC_SCRIPT).write_text("another\n")
    result, calls = publish(tmp_path / "other", "sync", **given)
    assert result.returncode == 1
    assert f"already has another {SYNC_SCRIPT}" in result.stdout
    assert not any(call.startswith(("release up", "release edit")) for call in calls)


def test_the_notes_name_the_pushed_image_from_the_job_output(tmp_path):
    """The Application image line is written from publish-image's output,
    the one the record was checked against."""
    ref = "ghcr.io/o/r/stewardship@sha256:" + "a" * 64
    result, _ = publish(tmp_path, "stewardship", recorded=ref, REFERENCE=ref)
    assert result.returncode == 0, result.stdout + result.stderr
    notes = (tmp_path / "notes.md").read_text()
    assert notes.endswith(f"{NOTES}\nApplication image: `{ref}`\n")


def test_the_notes_have_the_finished_one_command(tmp_path):
    """The line that a person copies (HT-R-009, #3215): the spec's own, with
    this release's number in it and nothing left to fill in."""
    result, _ = publish(
        tmp_path, "stewardship", GITHUB_REPOSITORY="epiphany40223/parishkit"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    notes = (tmp_path / "notes.md").read_text()
    (line,) = re.findall(r"^```sh\n(curl .*)\n```$", notes, re.M)
    spec = (ROOT / "docs/specs/host-tooling/spec.md").read_text()
    (decided,) = re.findall(r"^ *(curl .* \| sudo bash)$", spec, re.M)
    assert line == decided.replace("X.Y.Z", "1.2.3")
    guide = "blob/stewardship-v1.2.3/docs/guides/stewardship-install.md"
    assert f"(https://github.com/epiphany40223/parishkit/{guide})" in notes


def test_a_re_run_finishes_the_draft_without_replacing_an_asset(tmp_path):
    """Stewardship's publish job, run again after it uploaded part of the
    record: what the draft has must be the very same file, and is not
    uploaded again; anything else leaves the draft unpublished (HT-R-007)."""
    earlier = tmp_path / "earlier-assets"
    earlier.mkdir()
    for asset in RECORD[:5]:
        (earlier / asset).write_text(record_file(asset))
    on_draft = "\n".join(RECORD[:5])
    result, calls = publish(
        tmp_path / "same", "stewardship", ASSETS=on_draft, EARLIER=str(earlier)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    tag = "stewardship-v1.2.3"
    # Only finished uploads count: a broken one is no asset to compare.
    assert (
        f"release view {tag} --json assets "
        '--jq .assets[] | select(.state == "uploaded") | .name'
    ) in calls
    writes = [
        call for call in calls if call.startswith(("release upload", "release edit"))
    ]
    assert writes == [
        *(f"release upload {tag} release-record/{asset}" for asset in RECORD[5:]),
        f"release edit {tag} --title {tag} --notes-file notes.md "
        "--draft=false --latest",
    ]
    assert f"release download {tag} --pattern release.json --dir earlier" in calls
    (earlier / "SHA256SUMS").write_text("another\n")
    result, calls = publish(
        tmp_path / "other", "stewardship", ASSETS=on_draft, EARLIER=str(earlier)
    )
    assert result.returncode == 1
    assert "already has another SHA256SUMS" in result.stdout
    assert not any(
        call.startswith(("release upload", "release edit")) for call in calls
    )
    # A download that fails gets the same way out, not gh's bare error.
    result, calls = publish(
        tmp_path / "failed",
        "stewardship",
        ASSETS=on_draft,
        EARLIER=str(earlier),
        FAIL_DOWNLOAD="1",
    )
    assert result.returncode == 1
    assert "Downloading the draft's release.json to compare it failed." in (
        result.stdout
    )
    assert "gh release delete-asset stewardship-v1.2.3 NAME" in result.stdout
    assert not any(
        call.startswith(("release upload", "release edit")) for call in calls
    )
