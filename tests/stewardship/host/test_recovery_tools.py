"""What the scripted rollback, the restore, the scripted upgrade and the image
clean-up know of the updater (HT-R-033, #3550, #3556).

They are shell, so they name the updater's files and locks and read its
records for themselves. Here they are held to the updater's own code, so a
change on either side fails; the scripts run in
`tests/stewardship/test_updater_recovery.py`, in a container.
"""

import json
import re
from types import SimpleNamespace

from hosttools.fakeproduct import FILES, Machine
from hosttools.neutral import EXAMPLE

from parishkit.hosttools import engine, layout, locks, records, statefiles
from parishkit.stewardship.host import docker, paths

from .. import updater_state
from ..updater_state import HOST, PRUNE, RESTORE, block


def test_the_scripts_carry_the_same_block_and_use_it():
    """The rollback, the restore and the image clean-up (#3556) meet the
    updater alike. The development deploy sends the host half's block."""
    assert block(HOST) == block(RESTORE) == block(PRUNE)
    for script in (HOST, RESTORE, PRUNE):
        rest = script.read_text().split(updater_state.END)[1]
        assert "updater_here; then\n" in rest and "    updater_hold " in rest


def test_each_script_the_updater_starts_is_told_that_the_locks_are_held():
    """A script that took them in an update would wait for the very run that
    started it, and every update would be refused (#3828). What the updater
    has bash run besides is short, and takes no lock. All of it runs beside
    held locks in `tests/stewardship/test_upgrade_host_progress.py`."""
    started = [
        argv[1:3] for argv in docker.CALLS.values() if argv[0] == str(paths.BASH)
    ]
    scripts = {first for first, _ in started if first != "-c"}
    assert scripts == set(docker.SCRIPT_ENV)
    for path in scripts:
        assert docker.RUN_ID in docker.SCRIPT_ENV[path]
        script = updater_state.TOOLS / path.rpartition("/")[2].partition("-")[2]
        assert f"${{{docker.RUN_ID}" in script.read_text()
    for first, program in started:
        assert first != "-c" or not re.search("flock|updater_|/run/", program)


def test_the_clean_up_knows_the_updater_by_the_locks_its_holder_keeps():
    """The run ID alone, in a person's shell, spares it no lock (#3828): its
    parent must have open the two that a held call's holder is given."""
    text = PRUNE.read_text()
    assert '\n    for path in "${updater_locks[0]}" "${updater_locks[2]}"; do\n' in text
    assert (
        'if [ "$dry_run" = 0 ] && under_updater; then\n'
        "    in_group=(--foreground)\n"
        'elif [ "$dry_run" = 0 ] && updater_here; then\n'
    ) in text
    # Only then do the calls stay in the holder's group, which it waits for.
    assert re.findall(r"^ *in_group=.*$", text, re.M) == [
        "in_group=()",
        "    in_group=(--foreground)",
    ]
    assert '"$timeout_cmd" ${in_group[@]+"${in_group[@]}"} --kill-after=10 ' in text
    named = re.search(r"^updater_locks=\(([^)]*)\)$", block(PRUNE), re.M)[1].split()

    files = paths.LAYOUT.locks
    held = (layout.SERVER_LOCK, files.intent, files.deployment)
    kept = engine.Update.holder_keeps(SimpleNamespace(held=held))
    assert {str(path) for path in kept} == {named[0], named[2]}


def test_every_timed_call_leaves_the_locks_with_its_timeout():
    """A call's `timeout` is what keeps the locks if the script is killed, and
    its command gets none (#3555). Nothing stands between the two on a server
    without the updater, but what closes the restore's own locks (#3983)."""
    assert "\nwithout_locks=()\n" in block(HOST)
    through = '${without_locks[@]+"${without_locks[@]}"} '
    for script in (HOST, RESTORE):
        text = script.read_text()
        calls = re.findall(
            r'"\$timeout_cmd" --kill-after=\d+ (?:\d+|"[^"]*") (.*)', text
        )
        assert len(calls) == len(re.findall(r" --kill-after=\d", text)) > 1
        assert [call for call in calls if not call.startswith(through)] == []
        assert "4<&-" not in text.replace(block(script), "")


def test_each_script_prefers_gnus_timeout():
    """GNU's `gnutimeout` where there is one, else `timeout` (#3563). Read as
    text, never run. Every line that names the variable other than to use it
    is listed, so nothing can set it again later."""
    line = "timeout_cmd=$(command -v gnutimeout || echo timeout)"
    loop = (
        "\nfor t in gnutimeout timeout gtimeout; do\n"
        '    if command -v "$t" >/dev/null 2>&1; then\n'
        "        timeout_cmd=$t\n"
        "        break\n"
        "    fi\n"
        "done\n"
    )
    assert loop in PRUNE.read_text()
    for script, choice in (
        (HOST, [line]),
        (RESTORE, [line]),
        (PRUNE, ['timeout_cmd=""', "        timeout_cmd=$t"]),
    ):
        named = re.findall(r"^.*(?<!\$)\btimeout_cmd\b.*$", script.read_text(), re.M)
        assert named == choice


def test_every_command_of_the_host_half_has_the_waiting_shells_pipe():
    """Under the updater that shell keeps the holder's group from emptying
    while a call goes on (#3561): nothing but the script's end closes it."""
    assert re.findall(r"(?<!\d)7[<>]\S*", HOST.read_text()) == ["7>", "7>&-"]


def test_no_call_of_the_host_half_outlasts_the_updaters_grace():
    """The updater's KILL ends the waiting shell and the lock holder too, so
    each call must have ended by then: one whose script is dead or stuck, by
    its own limit, and every one of the longest clean-up after a TERM. 3,600 s
    is the least grace that HT-R-047 allows. What `finish` calls is listed
    here by hand: its comment says so."""
    text = HOST.read_text()
    limits = dict(re.findall(r"^(\w+_(?:limit|timeout|window))=(.*)$", text, re.M))

    def most(name):
        """A call's limit, a number or a sum, and the 30 s `timeout` adds."""
        return 30 + total(limits[name])

    def total(value):
        """What a number, or a sum of numbers and other limits, comes to."""
        words = re.findall(r"\w+", value)
        return sum(int(w) if w.isdigit() else total(limits[w]) for w in words)

    question, flush = most("query_limit"), most("progress_limit")
    # Under the updater nothing is pulled, and copy_window takes the place of
    # the backup's and the uploader's own limits.
    unused = {"pull_limit", "backup_limit", "uploader_limit"}
    assert unused < set(limits)
    longest = [most(name) for name in limits.keys() - unused]
    plain = re.findall(r"(?:limited| --kill-after=\d+) (\d+) ", text)
    assert max([*longest, *(30 + int(number) for number in plain)]) <= 3600
    assert set(re.findall(r" --kill-after=(\d+)", text)) == {"10", "30"}
    # The one-off killed and removed, its client stopped (5 s), the services
    # started again, two lines or a question and one, and the log's tee (5 s).
    clean_up = 2 * question + 5 + most("up_limit") + 2 * flush + 5
    assert question <= flush and clean_up <= 3600


def test_the_scripts_name_the_updaters_state():
    """Its directory, and every file it writes there but the status file,
    the update policy's last good copy, the notice it keeps (#3590) and the
    installer's saved answers (#3653), which say nothing that a tool must
    wait for."""
    shell = block(HOST)
    assert f"\nupdater_dir={paths.STATE_DIR}\n" in shell
    files = paths.FILES
    quiet = (files.status, files.policy, files.notice, files.answers)
    state = [path.name for path in files.written if path not in quiet]
    assert f"for name in {' '.join(state)}; do" in shell


def test_the_scripts_take_the_locks_a_run_of_the_engine_takes(monkeypatch):
    """The same locks, order and mode (`flock` without ``-s`` is exclusive),
    with a wait like the engine's own."""
    taken = []
    take = locks.Locks.take_within

    def noted(self, path, exclusive, limit):
        """Note each lock as the engine asks for it."""
        taken.append((path, exclusive))
        return take(self, path, exclusive, limit)

    monkeypatch.setattr(locks.Locks, "take_within", noted)
    assert Machine().update()[1] == 0
    # The engine ran over the example product; Stewardship's names for those.
    ours = {
        layout.SERVER_LOCK: layout.SERVER_LOCK,
        EXAMPLE.locks.intent: paths.LAYOUT.locks.intent,
        EXAMPLE.locks.deployment: paths.LAYOUT.locks.deployment,
    }
    shell = block(HOST)
    named = re.search(r"^updater_locks=\(([^)]*)\)$", shell, re.M)[1].split()
    assert [(name, True) for name in named] == [(str(ours[p]), x) for p, x in taken]
    (call,) = re.findall(r"^ *flock (.*) \|\|", shell, re.M)
    assert call == '-E 75 -w "$updater_wait" "$fd"'
    wait = int(re.search(r"^updater_wait=(\d+)$", shell, re.M)[1])
    assert wait == engine.SERVER_WAIT == locks.PROBE_WAIT


def test_the_scripts_read_the_fields_the_engine_writes():
    """The names and the failed mark, as a change that the engine could not
    undo leaves them; and the sample files of the scripts' own tests."""
    machine = Machine()
    machine.product.raises["change"] = engine.HookFailed("half done")
    machine.update(without=("rollback",))
    state, changing = (
        json.loads(machine.host.read(path)) for path in (FILES.state, FILES.changing)
    )
    programs = dict(re.findall(r"updater_json ([a-z.]+) '([^']*)'", block(HOST)))
    read = {
        name: set(re.findall(r"(?<!\w)\.([a-z_]+)", program))
        for name, program in programs.items()
    }
    fields = {"failed", "to_release", "stage"}
    assert read == {"state.json": {"release"}, "changing": fields}
    assert "release" in state and fields <= set(changing)
    # The mark is what jq prints first, and any other word refuses.
    assert '"\\(.failed) ' in programs["changing"]
    mark = json.dumps(changing["failed"])
    assert f'if [ "${{change%% *}}" != {mark} ]; then\n' in block(HOST)
    # The samples: the engine's fields, its readers' checks, its very bytes.
    assert set(updater_state.CHANGING) == set(changing)
    for content, checked in (
        (updater_state.CHANGING, statefiles._changing_problem),
        (updater_state.STATE, statefiles._state_problem),
    ):
        written = records.dumped(content, checked)
        assert written.decode() == updater_state.whole(content)
