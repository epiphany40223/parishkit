"""A per-page command's own audit event (ADM-11 PR 10).

Only ``_command_event`` is left: the Integrations pages' small actions
(``integration backup-probe`` and ``integration dismiss``) are retired in
favour of ``pk-admin post`` (#2780), and the per-page commands that still
record an ``admin_cmd_*`` event of their own share this helper until #2780
retires them too.
"""


def _command_event(action, caller, actor):
    """Record the command's own event, attributed to the automation session."""
    from .audit.schemas import ActorKind, Outcome
    from .audit.services import record_action

    record_action(
        action,
        actor_kind=ActorKind.PORTAL_USER,
        actor_id=actor.identity,
        subject_id=caller.automation_session_id,
        context={"outcome": Outcome.SUCCEEDED},
    )
