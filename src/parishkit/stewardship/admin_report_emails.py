"""The ``report-email`` commands of the Admin command line (#1786, item 5).

Each reaches one action of Mail › Report emails through the page's own
functions, admission, checks and audit (report-emails spec, "Command
line"; admin-automation, "Rules for new Admin actions"):

#2780 retired ``report-email list``, ``show``, ``sends``, ``copy`` and
``render``: ``pk-admin get report_emails``, ``report_email_edit``,
``report_email_send`` (and the older digests' snapshot pages) and the
list's Preview form read the same. These remain until the list's row
actions and New's choices can be posted without a script:

- ``report-email send-test REPORT`` is the row's Send a test to me (#2036),
  keyed by its request key: the report drawn now, sent only to the
  Administrator (the Testing recipient in Testing); it records the page's
  ``report_email_test_sent``.
- ``report-email send-now REPORT`` is the row's Send now, keyed by its
  request key, with the dialog's words asked at the prompt (or ``--yes``).
- ``report-email preview`` and ``confirm`` are the row's Pause, Resume and
  Delete and the editor's Skip and Send selected sends (``skip`` and
  ``unskip``, ``report_email_changes``): the
  change is built, validated and signed as the page builds it, and the
  token is confirmed under the work lock as every schedule change is.
"""

from dataclasses import dataclass
from uuid import UUID

from django.db import DatabaseError

from .admin_reads import NotAvailable, ReadModel, _held, _recheck
from .admin_report_reads import _admit


@dataclass(frozen=True)
class ReportEmailSendTest(ReadModel):
    """The Send a test to me a ``report-email send-test`` made or found (#2036).

    ``id`` is the test's request key; ``created`` is false for a repeated
    key, which returns the original test (``subject`` and ``updating`` are
    then None: the email is not drawn again). ``subject`` is the test's
    labeled subject; ``updating`` says its figures were not the newest.
    ``recipient`` is ``self`` (the Administrator's own address) or
    ``testing`` (the Testing recipient). Follow ``task``, which makes the
    test's message, with ``pk-admin get background_task_page task_id=ID``;
    the message is then on ``pk-admin get deliveries
    purpose=admin_report_test``.
    """

    id: UUID
    report_id: UUID
    created: bool
    subject: str | None
    updating: bool | None
    recipient: str
    task: dict


@dataclass(frozen=True)
class ReportEmailSendNow(ReadModel):
    """The Send now a ``report-email send-now`` made or found.

    ``created`` is false for a repeated key, which returns the original
    request's task unchanged. Read ``task`` with ``pk-admin get
    background_task_page task_id=ID``; ``pk-admin get report_emails`` lists
    the send once it is made.
    """

    created: bool
    request_key: UUID
    report_id: UUID
    task: dict


@dataclass(frozen=True)
class ReportEmailPreview(ReadModel):
    """A reviewed change of report emails and the token that confirms it.

    ``changes`` names each report changed (``id``, ``operation``, ``name``
    and, for a skip or unskip, its ``sends``, each a ``send`` slot key and
    its ``due_at``, earliest first; a ``create`` or
    ``edit`` its ``before`` and ``after`` values, the ``dropped_skips`` and
    its first send after the campaign's last day, ``after_campaign``).
    ``after_campaign`` says the change makes a report send after the
    campaign ends, which ``confirm`` asks about (decision 9). While ``blocking``
    is above zero (a send in progress or uncertain), as on the page, there
    is no ``preview``; otherwise ``preview.token`` is valid for fifteen
    minutes.
    """

    campaign_id: UUID
    version: str
    changes: list
    blocking: int
    after_campaign: bool
    preview: dict | None


@dataclass(frozen=True)
class ReportEmailConfirm(ReadModel):
    """The configuration request a confirmation recorded, as its status reads.

    ``created`` is false when this token's request already existed.
    """

    created: bool
    request: dict


def _report_principal(caller, store, *, read_only=False):
    """The page's admission: Administrators and Staff."""
    from .reports.export_views import _principal

    return _principal(caller, store, read_only=read_only)


def _system(campaign_id):
    """The configuration row and the campaign a command names, or refuse.

    ``campaign_id`` None names the current campaign; none at all, or an
    unknown one, is ``not_available``. Only the current campaign is listed
    by the page, so another one is ``not_available`` too.
    """
    from .accounts.runtime_models import SystemConfiguration

    system = SystemConfiguration.objects.select_related(
        "active_configuration", "current_campaign__active_configuration"
    ).get()
    campaign = system.current_campaign
    if campaign is None or (campaign_id is not None and campaign.pk != campaign_id):
        raise NotAvailable("There is no such current campaign.")
    return system, campaign


def _administrator(actor):
    """Whether the reader holds the Administrator's capability."""
    from .accounts.policy import Capability, allows

    return allows(actor, Capability.CONFIGURE)


def _send(send):
    """A past send for ``sends`` and ``list``'s deleted reports."""
    return {
        "send_id": send["id"],
        "kind": send["kind"],
        "made_at": send["made_at"],
        "how": send["how"],
        "as_of": send["as_of"],
        "recipients": send["recipients"],
        "result": send["result"],
        "count": send["count"],
    }


def _record(system, campaign_id, report_id):
    """One saved report's ``{"id", "values"}``, or ``not_available``."""
    from .reports.report_email_list import report_records

    found = next(
        (
            row
            for row in report_records(system, campaign_id)
            if row["id"] == str(report_id)
        ),
        None,
    )
    if found is None:
        raise NotAvailable("No such report email.")
    return found


def _recipients(values, system):
    """Each recipient entry by kind, a user with its name (Administrators only)."""
    from .reports.report_email_list import user_names

    names = user_names(system)
    result = []
    for entry in values["recipients"]:
        ((kind, value),) = entry.items()
        if kind == "user":
            result.append({"kind": "user", "user": value, "name": names.get(value)})
        else:
            result.append({"kind": kind, kind: value})
    return result


def send_test(caller, service, report_id, *, campaign_id, request_key, context):
    """``report-email send-test REPORT``: the row's Send a test to me (#2036).

    Admits as the page's post does (recording activity, so a full-scope
    session), for an Administrator and the current campaign's report, then
    draws and queues the test through the page's own function, in the
    page's command scope. A pending test of the report is ``stale_version``;
    no ParishSoft data, busy figures, a chart that cannot be drawn,
    Production mail paused or an archived campaign is ``not_available``.
    ``context["committed"]`` is set once the test may have committed.
    """
    from .admin_operations import _admit as admit_form
    from .admin_operations import _ended_or_raise, task_retry_model
    from .jobs.task_retries import command_scope
    from .reports.report_email_changes import refuse_archived
    from .reports.report_email_test import request_test, task_of
    from .web.refusals import UserFacingUnavailable

    actor = admit_form(caller, service)
    context["request_id"] = str(request_key)
    written = []

    def step():
        """Draw the report and queue its test inside the page's command scope."""
        written.clear()
        if not _administrator(actor):
            raise PermissionError("Only Administrators send report email tests.")
        system, campaign = _system(campaign_id)
        try:
            refuse_archived(campaign)
        except PermissionError as error:
            raise NotAvailable(str(error)) from None
        values = _record(system, campaign.pk, report_id)["values"]
        try:
            row, preview, created = request_test(
                actor.identity,
                values,
                definition_id=report_id,
                request_id=request_key,
                scope=command_scope(caller, service, actor),
            )
        except (LookupError, UserFacingUnavailable) as error:
            raise NotAvailable(str(error)) from None
        written.append(True)
        retry = task_retry_model(task_of(row), created=created, request_key=request_key)
        return ReportEmailSendTest(
            id=row.pk,
            report_id=report_id,
            created=created,
            subject=None if preview is None else "[TEST] " + preview.subject,
            updating=None if preview is None else preview.updating,
            recipient="testing" if row.mode == "testing" else "self",
            task=retry.task,
        )

    try:
        model = _held(step)
    except DatabaseError:
        # Only once the test was recorded may it have committed (exit 6).
        if written:
            context["committed"] = True
        raise
    except (NotAvailable, PermissionError) as error:
        _ended_or_raise(caller, service, actor, error)
    context["committed"] = True
    return model


def send_now_lines(caller, service, report_id, *, campaign_id):
    """The Send now dialog's words for the prompt, and the revision they show.

    Admits as the page's read does; ``not_available`` for a report that is
    not one of the campaign's. Returns ``(lines, revision)``: ``send_now``
    is bound to that revision, so a report changed between the prompt and
    the answer is refused as stale, as the page's dialog is.
    """
    from django.utils import timezone

    from .reports.report_email_list import listing

    def step():
        """Read the row whose dialog the prompt repeats."""
        actor = _admit(caller, service, _report_principal)
        system, campaign = _system(campaign_id)
        rows = listing(
            system, campaign, system.mode, timezone.now(), administrator=True
        )["rows"]
        row = next((row for row in rows if row["id"] == str(report_id)), None)
        if row is None:
            raise NotAvailable("No such report email.")
        _recheck(caller, service.store, actor)
        if not row["send_with"]:
            # A report with no current revision has nothing to send.
            raise NotAvailable("No such report email.")
        revision = UUID(row["send_with"].removeprefix("revision="))
        return (f"Send {row['name']} now.", row["send_body"]), revision

    return _held(step)


def send_now(
    caller, service, report_id, *, campaign_id, request_key, context, revision=None
):
    """``report-email send-now REPORT``: the row's Send now, as its post does.

    Admits as the page's post does (recording activity, so a full-scope
    session), for the current campaign's report, bound to its current
    revision and the applied configuration, in the page's command scope.
    Records ``admin_cmd_report_email_send_now`` only when it created the
    request. The database guard's refusal (the report changed, or another
    send of it is open) is ``stale_version``; a key bound to another
    request is ``invalid``. ``revision`` is the revision the prompt showed
    (``send_now_lines``); a report changed since then is ``stale_version``.
    ``context["committed"]`` is set once the request may have committed
    (exit 6 then names the key).
    """
    from .admin_operations import _admit as admit_form
    from .admin_operations import (
        _ended_or_raise,
        _raise_stale_on_conflict,
        task_retry_model,
    )
    from .audit.schemas import Action, ActorKind, Outcome
    from .audit.services import record_action
    from .campaigns.schedule_models import ScheduleDefinition
    from .jobs.task_retries import command_scope
    from .observability import _guard_refusal
    from .reports.report_email_changes import refuse_archived
    from .reports.report_email_manual import request_send_now
    from .reports.report_email_models import ReportEmailManualRequest

    actor = admit_form(caller, service)
    context["request_id"] = str(request_key)
    written = []

    def step():
        """Request the send inside the page's command scope."""
        written.clear()
        system, campaign = _system(campaign_id)
        refuse_archived(campaign)
        _record(system, campaign.pk, report_id)
        current = (
            ScheduleDefinition.objects.filter(pk=report_id)
            .values_list("current_revision_id", flat=True)
            .first()
        )
        if current is None:
            raise NotAvailable("No such report email.")
        with command_scope(caller, service, actor):
            repeat = ReportEmailManualRequest.objects.filter(pk=request_key).exists()
            task = request_send_now(
                service.store,
                actor.identity,
                campaign.pk,
                report_id,
                # The revision the prompt showed; the guard refuses it once
                # the report has changed.
                revision or current,
                command_id=request_key,
                configuration_id=system.active_configuration_id,
            )
            if not repeat:
                record_action(
                    Action.ADMIN_CMD_REPORT_EMAIL_SEND_NOW,
                    actor_kind=ActorKind.PORTAL_USER,
                    actor_id=actor.identity,
                    subject_id=caller.automation_session_id,
                    context={"outcome": Outcome.SUCCEEDED},
                )
                written.append(True)
        retry = task_retry_model(task, created=not repeat, request_key=request_key)
        return ReportEmailSendNow(
            created=retry.created,
            request_key=request_key,
            report_id=report_id,
            task=retry.task,
        )

    try:
        model = _held(step)
    except DatabaseError as error:
        if written and not _guard_refusal(error):
            context["committed"] = True
        # The page's 409: the report changed, or another send of it is open.
        _raise_stale_on_conflict(error)
        raise
    except (NotAvailable, PermissionError) as error:
        _ended_or_raise(caller, service, actor, error)
    context["committed"] = True
    return model


# The longest change document ``report-email preview`` reads, and token.
CHANGES_LIMIT = 64_000
TOKEN_LIMIT = 256_000


def parse_document(text):
    """The entries of a ``report-email preview`` change document.

    ``{"changes": [ENTRY, ...]}``, each entry as ``report_email_changes.
    parse_entries`` takes them. Anything else is ``invalid``.
    """
    import json

    from .reports.report_email_changes import parse_entries

    try:
        document = json.loads(text)
    except ValueError:
        raise ValueError("The change document is not JSON.") from None
    if type(document) is not dict or set(document) != {"changes"}:
        raise ValueError('The change document must be {"changes": [...]}.')
    return parse_entries(document["changes"])


def preview(caller, service, campaign_id, *, expected_version, changes):
    """``report-email preview``: review New, Edit, Pause, Resume, Delete or Skip.

    Admits as the page's post does, then, in one work transaction, finds
    the campaign as the page does (one that is not current, or that work
    holds, is ``stale_version``) and builds the page's change. A base other
    than ``expected_version`` is ``stale_version``. Changes nothing.
    """
    from .accounts.policy import Capability
    from .admin_changes import _admit_change
    from .admin_changes import _ended_or_raise as ended_or_raise
    from .campaigns.work_locks import work_transaction
    from .reports.report_email_changes import build_review, change_state

    actor = _admit_change(caller, service)
    entries = parse_document(changes)

    def step():
        """Build the change in one work transaction, as the page's post does."""
        with work_transaction():
            system, campaign = _system(campaign_id)
            try:
                state, campaign = change_state(service, campaign.pk)
            except LookupError:
                raise NotAvailable("No such campaign.") from None
            reviewed = build_review(
                service,
                actor,
                state,
                campaign,
                entries,
                base_digest=expected_version,
            )
            return ReportEmailPreview(
                campaign_id=campaign.pk,
                version=expected_version,
                changes=reviewed["changes"],
                blocking=reviewed["blocking"],
                after_campaign=reviewed["after_campaign"],
                preview=None
                if reviewed["preview"] is None
                else {"token": reviewed["preview"]},
            )

    try:
        model = _held(step)
    except (NotAvailable, PermissionError) as error:
        ended_or_raise(caller, service, actor, error)
    _recheck(caller, service.store, actor, Capability.CONFIGURE)
    return model


def confirm(caller, service, campaign_id, *, token, context, ask=None):
    """``report-email confirm``: apply a reviewed change of report emails.

    As ``schedule confirm`` (``admin_changes.confirm_schedule``), with this
    page's salt and recheck: an expired or out-of-date token is
    ``stale_version``, an altered one or another campaign's ``invalid``,
    another Administrator's ``denied``. A change that makes a report send
    after the campaign ends is asked about first (``ask(lines)``, the
    prompt or ``--yes``), as the page's tick asks. Records
    ``admin_cmd_report_email_confirm`` with the request it created.
    """
    from django.core import signing

    from .accounts.admin_editing import confirm_intent
    from .accounts.configuration_requests import policy_operation_id
    from .admin_changes import _admit_change
    from .admin_changes import _ended_or_raise as ended_or_raise
    from .admin_reads import config_request
    from .audit.schemas import Action, ActorKind, Outcome
    from .audit.services import record_action
    from .observability import _guard_refusal
    from .reports.report_email_changes import confirm_scope, preview_salt

    actor = _admit_change(caller, service)
    try:
        target = _held(lambda: _system(campaign_id)[1].pk)
    except NotAvailable as error:
        ended_or_raise(caller, service, actor, error)
    try:
        # The request's id is derived from the signed key, before intake;
        # confirm_intent verifies the token properly (expiry included).
        key = UUID(signing.loads(token, salt=preview_salt(target))["key"])
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        key = None
    if key is not None:
        context["request_id"] = str(policy_operation_id(actor.identity, key))
    from .reports.report_email_changes import needs_after_campaign

    if ask is not None and needs_after_campaign(token, target):
        ask(
            (
                "This change makes a report email send after the campaign ends.",
                "Send after the campaign ends.",
            )
        )
    created = []

    def attach(request, extra):
        """Record the command's event with the request it created."""
        record_action(
            Action.ADMIN_CMD_REPORT_EMAIL_CONFIRM,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=actor.identity,
            subject_id=caller.automation_session_id,
            context={"outcome": Outcome.SUCCEEDED},
        )
        created.append(request.pk)

    try:
        receipt = confirm_intent(
            caller,
            service,
            actor,
            token=token,
            salt=preview_salt(target),
            link=None,
            current_scope=lambda service: confirm_scope(service, target),
            attach=attach,
        )
    except signing.BadSignature:
        raise ValueError("The preview token is not valid.") from None
    except PermissionError as error:
        ended_or_raise(caller, service, actor, error)
    except DatabaseError as error:
        if created and not _guard_refusal(error):
            context["committed"] = True
        raise
    context["committed"] = True
    return ReportEmailConfirm(
        created=bool(created), request=config_request(receipt).to_document()
    )
