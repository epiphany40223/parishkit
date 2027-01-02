"""The Administrator's acceptances of Caddy findings for Sync's release gate
(deploy/sync/scan-accepted.json, #2209, each reviewed by its own review_by
date under #2497: 2027-01-15 or 2027-01-31; each entry goes when Sync
re-pins to a fixed Caddy image, #2516).

An acceptance either waits for an upstream release by the Administrator's
decision and says only that (WAITS below), or its reason rests on how Sync
configures and runs Caddy, not on
Stewardship's configuration: Sync's own Caddyfile (admin off; no encode,
log, templates or acme_server, and no import or environment placeholder
that could bring one in) and Sync's own Caddy
runtime (the image's own ``caddy run``, and a health check that runs only
busybox's sh, nc and grep over plain HTTP, so nothing that links OpenSSL or
zlib ever runs there). These tests fail if
either changes; re-check every reason in scan-accepted.json before changing
them. The accepted set must also be exactly what the gate refuses for the
pinned Caddy image: the release gate enforces that at release time, and the
fixture test here pins it for the scan the acceptances were made against.
"""

import datetime
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "sync_release_check_accepted", ROOT / "deploy" / "sync" / "release_check.py"
)
check = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(check)
CADDYFILE = ROOT / "deploy/sync/Caddyfile"
SMOKE = ROOT / "deploy/sync/smoke.sh"
FIXTURE = Path(__file__).with_name("fixtures") / "caddy-scan.json"
# Directives whose code paths the acceptances' reasons depend on Sync's
# Caddyfile never using: encode (zstd), log (timberjack file logs, zstd),
# acme_server (badger storage, zstd) and templates (HTML processing).
# tracing and metrics (OpenTelemetry) are kept out as a precaution: the
# image's OpenTelemetry findings are below the gate, and no acceptance
# depends on them. import is kept out because Caddy expands it before
# parsing, so an imported file could bring any of these in unseen.
EXCLUDED_DIRECTIVES = {
    "encode",
    "log",
    "acme_server",
    "templates",
    "tracing",
    "metrics",
    "import",
}
# The only environment placeholders Sync's Caddyfile may use: Caddy
# substitutes {$VAR} before parsing, so any other could bring in a
# directive through the environment.
PLACEHOLDERS = ["{$SYNC_HOST}", "{$SYNC_UPSTREAM}"]


def tokens(text):
    """The Caddyfile's tokens as Caddy's lexer reads them: split on
    whitespace, a comment only where a token starts with #, and quotes or
    backticks removed from a quoted token. A quoted token that runs past
    its line, or a heredoc, fails the test rather than being read wrong."""
    out = []
    for line in text.splitlines():
        i = 0
        while i < len(line):
            if line[i].isspace():
                i += 1
            elif line[i] == "#":
                break
            elif line[i] in '"`':
                end = line.find(line[i], i + 1)
                while end > 0 and line[i] == '"' and line[end - 1] == "\\":
                    end = line.find('"', end + 1)
                assert end > 0, f"quoted token runs past its line: {line!r}"
                out.append(line[i + 1 : end])
                i = end + 1
            else:
                end = i
                while end < len(line) and not line[end].isspace():
                    end += 1
                out.append(line[i:end])
                i = end
    assert not [word for word in out if word.startswith("<<")], "heredoc"
    return out


def test_tokens_reads_quotes_and_comments_as_caddy_does():
    """A quoted directive is still that directive, # inside a token is not
    a comment, and a # that starts a token is."""
    assert tokens('"encode" zstd') == ["encode", "zstd"]
    assert tokens("`log` x") == ["log", "x"]
    assert tokens("a#b log # encode") == ["a#b", "log"]
    assert tokens(r'header X "a \"b\" c"') == ["header", "X", r"a \"b\" c"]


GLOBAL_BLOCK = ["admin", "off", "servers", "{", "protocols", "h1", "h2", "}"]


def caddyfile_problems(text):
    """What in a Caddyfile breaks an acceptance's reason: an excluded
    directive (or import), an environment placeholder other than the two
    Sync sets, or a global block other than admin off and HTTP/1.1 and
    HTTP/2 only (no QUIC)."""
    problems = sorted(EXCLUDED_DIRECTIVES & set(tokens(text)))
    if sorted(set(re.findall(r"\{\$[^}]*\}", text))) != PLACEHOLDERS:
        problems.append("placeholders")
    block = re.search(r"^\{\n(.*?)^\}", text, re.M | re.S)
    if not block or tokens(block.group(1)) != GLOBAL_BLOCK:
        problems.append("global block")
    return problems


def test_sync_caddyfile_keeps_out_what_the_acceptances_assume():
    """Sync's Caddyfile uses none of the directives an accepted finding is
    reachable through, imports nothing, takes nothing from the environment
    but the portal's name and Sync's address, and its global block is
    exactly admin off and HTTP/1.1 and HTTP/2 only."""
    assert caddyfile_problems(CADDYFILE.read_text()) == []


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        ("\thandle {", '\t"encode" zstd\n\thandle {'),
        ("\thandle {", "\tlog\n\thandle {"),
        ("\thandle {", "\timport /etc/parishkit-sync/site.d/*\n\thandle {"),
        ("\thandle {", "\theader X {$EXTRA}\n\thandle {"),
        ("\tadmin off", "\tadmin off\n\tdebug"),
        ("protocols h1 h2", "protocols h1 h2 h3"),
    ],
)
def test_the_caddyfile_check_refuses_each_way_around_it(edit, problem):
    """A quoted directive, an excluded one, an import, a new placeholder
    and any change to the global block are each refused."""
    text = CADDYFILE.read_text()
    assert text.count(edit) == 1
    assert caddyfile_problems(text.replace(edit, problem)) != []


# The Caddy quadlet's health check (#2225): busybox's sh, nc and grep over
# plain HTTP. In the pinned image all three are /bin/busybox, which links
# only musl, so the check runs nothing that links OpenSSL or zlib.
CADDY_HEALTH_CMD = "(echo GET / HTTP/1.0; echo) | nc -w 3 127.0.0.1 80 | grep -q ^HTTP/"


def test_sync_runs_caddy_with_its_own_command_and_the_plain_health_check():
    """Caddy runs only the image's own command (``caddy run``) and the Caddy
    quadlet's health check, pinned here. smoke.sh starts Caddy with no
    healthcheck or entrypoint override, and execs into it only to run that
    check (``sh -c "$check"``). No other committed file under deploy/sync
    defines a health check.
    Changing any of this means re-checking scan-accepted.json's reasons."""
    script = SMOKE.read_text()
    start = script.index('run -d --name "$TAG-caddy"')
    command = script[start : script.index("\n", script.index('"$CADDY"', start))]
    assert command.rstrip().endswith('"$CADDY" >/dev/null')
    assert "--health" not in command and "--entrypoint" not in command
    assert smoke_execs(script) == [
        "exec 3>&2",
        '"$RT" exec "$TAG-caddy" sh -c "$check" || status=$?',
        '"$RT" exec "${pair#*:}" sh -c "$check"',
        # The image's commands for the host, in Sync's container: nothing
        # more runs in Caddy's, which is what the reasons rest on.
        'got=$(limited "$what" "$CALL_LIMIT" "$RT" exec "$TAG-sync" "${WORDS[@]}")',
        'limited "reading /health" "$CALL_LIMIT" "$RT" exec "$TAG-sync" '
        '"${WORDS[@]}" \\',
        'until quietly --show "idle" "$CALL_LIMIT" "$RT" exec "$TAG-sync" '
        '"${WORDS[@]}"; do',
    ]
    caddy = (ROOT / "deploy/sync/host/parishkit-sync-caddy.container").read_text()
    lines = caddy.splitlines()
    health = [line for line in lines if re.match(r"Health\w*Cmd=", line)]
    assert health == [f"HealthCmd={CADDY_HEALTH_CMD}"]
    assert not [
        line
        for line in lines
        if line.startswith(("Exec=", "Entrypoint=", "PodmanArgs="))
    ]
    # Only the two quadlets define a health check; smoke.sh reads theirs
    # (unit_value) and runs it as above, and no committed file under
    # deploy/sync passes a health or startup command another way.
    for path in committed("deploy/sync"):
        text = (ROOT / path).read_text(errors="replace")
        assert not re.search(r"--health(-startup)?-cmd|HealthStartupCmd", text), path
        if "HealthCmd" in text:
            assert path.name in {
                "parishkit-sync.container",
                "parishkit-sync-caddy.container",
                "smoke.sh",
            }, path


def smoke_execs(script):
    """Every line of SCRIPT that runs exec, whatever its options, spacing
    or spelling (podman container exec too); comment lines aside."""
    return [
        line.strip()
        for line in script.splitlines()
        if re.search(r"\bexec\b", line) and not line.lstrip().startswith("#")
    ]


def test_smoke_execs_finds_every_form():
    """Options, extra spaces and the container spelling are all found."""
    for line in [
        '"$RT" exec -i "$TAG-caddy" curl -I https://example.org',
        '"$RT"  exec  "$TAG-caddy" sh',
        '"$RT" container exec "$TAG-caddy" sh',
    ]:
        assert smoke_execs(line) == [line]


def committed(directory):
    """The committed (or staged) files under DIRECTORY: what a clean
    checkout has, never an untracked editor backup or merge leftover."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "-z", directory],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [Path(path) for path in out.split("\0") if path]


def fixture_report():
    """The trimmed grype report of the pinned Caddy image."""
    return json.loads(FIXTURE.read_text())


def last_accepting_day():
    """The last day every acceptance still accepts (the earliest review_by):
    the check below runs on it, so it never depends on the real date."""
    data = json.loads((ROOT / check.ACCEPTED).read_text())
    return min(
        datetime.date.fromisoformat(entry["review_by"]) for entry in data["accepted"]
    )


def test_the_fixture_is_a_scan_of_the_pinned_caddy_image():
    """A re-pin must come with a fresh scan (and fresh acceptances): the
    fixture keeps grype's own record of what it scanned and how."""
    pinned = (ROOT / "deploy/sync/caddy-image").read_text().strip()
    report = fixture_report()
    assert report["source"]["target"]["userInput"] == pinned
    assert report["descriptor"]["name"] == "grype"
    assert report["descriptor"]["configuration"]["only-fixed"] is True


def test_the_acceptances_are_exactly_what_the_gate_refuses(tmp_path):
    """With the committed acceptances the pinned Caddy image passes, and
    dropping any one of them refuses again: no entry is missing, none is
    extra. No acceptance covers the Sync image."""
    today = last_accepting_day()
    accepted = ROOT / check.ACCEPTED
    report = tmp_path / "caddy.json"
    report.write_text(json.dumps(fixture_report()))
    assert check.check_scan("caddy", report, accepted, today) == 0
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"matches": []}))
    assert check.check_scan("sync", empty, accepted, today) == 0
    entries = json.loads(accepted.read_text())["accepted"]
    gated = {
        (vid, package, version)
        for vid, package, version, *_ in check.gated(fixture_report())
    }
    assert {(e["vulnerability"], e["package"], e["version"]) for e in entries} == gated
    for number in range(len(entries)):
        fewer = tmp_path / f"without-{number}.json"
        fewer.write_text(
            json.dumps({"accepted": entries[:number] + entries[number + 1 :]})
        )
        assert check.check_scan("caddy", report, fewer, today) == 1


# The whole reason of an acceptance that rests on the Administrator's decision
# alone. Its review_by and the scan's fixed version say the rest.
WAITS = (
    "Waits for a fixed upstream release; accepted by the Administrator's "
    "decision of 2027-01-02 (#2516)."
)


def test_every_acceptance_names_its_review_by_date_and_issue():
    """Each reason names the review-by date the gate enforces, the issue
    that owns the review, and the fixed version whose re-pin (#2516)
    removes it; or it is WAITS, word for word, with a review within two
    weeks of its acceptance."""
    fixed = {
        (m["vulnerability"]["id"], m["artifact"]["name"], m["artifact"]["version"]): m[
            "vulnerability"
        ]["fix"]["versions"]
        for m in fixture_report()["matches"]
    }
    for entry in json.loads((ROOT / check.ACCEPTED).read_text())["accepted"]:
        if entry["reason"] == WAITS:
            accepted_on, review_by = (
                datetime.date.fromisoformat(entry[key])
                for key in ("accepted_on", "review_by")
            )
            assert review_by - accepted_on <= datetime.timedelta(days=14)
            continue
        assert entry["review_by"] in entry["reason"]
        assert "#2497" in entry["reason"]
        assert "#2516" in entry["reason"]
        key = (entry["vulnerability"], entry["package"], entry["version"])
        assert f"{entry['package']} {fixed[key][0]} or later" in entry["reason"]
