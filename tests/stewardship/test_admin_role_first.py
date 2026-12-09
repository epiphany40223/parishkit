"""No ``pk-admin`` command prompts any more (#1339, #1341, #2780).

A prompting command had to check its action's capability first, before it
read an input, looked anything up or prompted, so a session whose user no
longer held it (an Administrator who is now Staff) was ``denied`` and saw
no prompt. #2780 retired the last prompting commands (``census resolve``,
``census update-confirm`` and ``update-rerun``, ``followup bulk`` and
``roster-bulk``, the worklist and Pledges decisions) for ``pk-admin post``,
whose forms marked ``confirm`` need ``--yes`` and whose pages admit the
reader before anything else. The per-page command line takes no new
command, so none may prompt again.
"""

from parishkit.stewardship import admin_cli


def test_no_command_prompts_or_is_fresh_gated():
    """No catalog command prompts or is fresh-gated: the pages' forms are
    where ``--yes`` and the recent sign-in apply now."""
    assert not [spec.name for spec in admin_cli.COMMANDS if spec.prompts]
    assert not [spec.name for spec in admin_cli.COMMANDS if spec.fresh_gated]
