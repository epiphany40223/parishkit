"""Census changes and Update ParishSoft through ``pk-admin get``/``post``
(#2780).

#2780 retires ``census review``, ``census edit``, ``census
resolve-conflict``, ``census resolve`` and ``census update-*``: their
decisions are the Census changes worklist's, which the generic interface
(#2779) reaches as drawn, and Update ParishSoft's steps are its page's
(Check ParishSoft and Update's confirmation are proved in
test_admin_generic_reviews_postgresql.py; Run again here).
Each row's decisions are a complete form of its own (the row's item,
version and request key, drawn on the server; AUTO-R-016), and Edit's,
Entered by hand's, Add's and the bulk bar's forms hold their decision
fields as drawn, so ``post`` records exactly what the page's dialogs do.
The page shows personal data, so it is read and posted only with
``--out``. Process admission is replaced by the test's own Django
assembly; everything after it is real.
"""

from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.responses.models import (
    CensusAddition,
    ProposalResolution,
    ProposalReview,
)

from .admin_cli_helpers.census import approved
from .admin_cli_helpers.generic import form, from_browser, generic, out
from .auth_builders import signed_in
from .credential_builders import keys
from .test_census_additions_postgresql import member_form
from .test_census_pipeline_review_postgresql import prepared, state
from .test_publication_plans_postgresql import owner, ready  # noqa: F401
from .test_publication_tasks_postgresql import world  # noqa: F401

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

pytestmark = pytest.mark.django_db(transaction=True)


def page(run, secret, **choices):
    """Census changes, read with ``--out``, filtered by ``choices`` when given.

    Returns the page document; a filter is the page's own Apply filters.
    """
    code, document, summary = out(run, "get", "census_changes", secret=secret)
    assert code == 0, summary
    if not choices:
        return document
    fields = [f"{name}={value}" for name, value in choices.items()]
    code, document, summary = posted(run, secret, document, "table-filters", *fields)
    assert code == 0, summary
    return document


def posted(run, secret, document, form_id, *fields):
    """Post a saved page's form with ``--out -``: (exit, document, summary)."""
    return out(
        run,
        "post",
        "--from",
        run.save(document, "census"),
        "--form",
        form_id,
        *fields,
        secret=secret,
    )


def decision_form(document, proposal):
    """The row's own decision form for ``proposal``."""
    return form(document, f"census-decide-{proposal.pk}")


def test_each_row_s_decisions_are_its_own_complete_form(
    response_service, google, monkeypatch, tmp_path
):
    """A row's own form holds its item, version and request key and offers
    the decisions its icons do; posting one records it as the page's
    dialog does, with the note, and answers with the page and its notice,
    marked saved. The same drawn form again replays its key."""
    _, _, _, rows = prepared(response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    document = page(run, secret)
    name = rows["first_name"]
    found = decision_form(document, name)
    assert found["method"] == "post" and found["target"]["page"] == "census_changes"
    assert {"item", "version", "request_key"} <= set(found["hidden"])
    assert found["hidden"]["item"] == str(name.pk)
    assert found["hidden"]["version"] == str(name.version)
    assert [field["name"] for field in found["fields"]] == ["note"]
    offered = {item["value"] for item in found["submitters"]}
    assert {"accept", "ignore"} <= offered and "edit" not in offered
    assert found["confirm"] is None

    saved = run.save(document, "census")
    code, answer, summary = out(
        run,
        "post",
        "--from",
        saved,
        "--form",
        found["id"],
        "--submit",
        "decide=accept",
        "note= Checked ",
        secret=secret,
    )
    assert code == 0, summary
    assert state(name)[:2] == ("approved", "pending")
    assert ProposalReview.objects.get().note == "Checked"
    # Answered in place with 200, its notice line marked saved (AUTO-R-018).
    assert summary["outcome"]["result"] == "saved", summary
    assert "accepted." in answer["outcome"]["message"]
    # The same drawn form again is a replay of its key: the first receipt,
    # saved, with nothing more recorded (AUTO-R-011); another decision on
    # that key is the page's 409, as a second tab's would be.
    for decide, result in (("accept", "saved"), ("ignore", "refused")):
        code, answer, summary = out(
            run,
            "post",
            "--from",
            saved,
            "--form",
            found["id"],
            "--submit",
            f"decide={decide}",
            "note=Checked",
            secret=secret,
        )
        assert summary["outcome"]["result"] == result, summary
    assert summary["outcome"]["reason"] == "stale_version"
    assert ProposalReview.objects.count() == 1
    assert state(name)[0] == "approved"

    # The answer's row now offers its undo, Back to review, on its form.
    found = decision_form(page(run, secret, stage="all"), name)
    assert "back_to_review" in {item["value"] for item in found["submitters"]}


def test_edit_entered_by_hand_and_bulk_post_their_own_forms(
    response_service, google, monkeypatch, tmp_path
):
    """Edit's form takes the reviewer's value; the bulk bar's takes its
    decision as a choice beside the ticked rows; Entered by hand then marks
    an accepted By hand change; Back to review of the mark needs its note,
    as the page refuses a missing one."""
    _, _, _, rows = prepared(response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    document = page(run, secret)
    name = rows["first_name"]
    edit = form(document, f"census-edit-{name.pk}")
    assert edit["hidden"]["decide"] == "edit"
    assert edit["hidden"]["item"] == str(name.pk)
    code, _, summary = posted(
        run, secret, document, edit["id"], "value=Mary  Ann", "note=Two  words"
    )
    assert code == 0, summary
    # Typed spaces become single in the value (#3717), not in the note.
    assert state(name) == ("approved", "pending", True, "Mary Ann")
    assert ProposalReview.objects.get().note == "Two  words"

    # Bulk: Accept the two By hand changes at the versions and the stage that
    # their rows show (#4406).
    document = page(run, secret)
    bulk = form(document, "census-bulk")
    [choice] = [item for item in bulk["fields"] if item["name"] == "bulk"]
    assert choice["value"] == "" and {"accept", "ignore"} <= {
        item["value"] for item in choice["choices"]
    }
    ticked = [rows["prefix"], rows["email_opt_out"]]
    [boxes] = [item for item in bulk["fields"] if item["name"] == "item"]
    values = {item["value"] for item in boxes["choices"]}
    picks = [f"{row.pk}:{row.version}:to_review" for row in ticked]
    assert set(picks) <= values
    code, _, summary = posted(
        run,
        secret,
        document,
        "census-bulk",
        "bulk=accept",
        *(f"item={pick}" for pick in picks),
    )
    assert code == 0, summary
    assert {state(row)[:2] for row in ticked} == {("approved", "pending")}
    # Without a decision chosen, the bulk form is malformed: nothing more.
    reviews = ProposalReview.objects.count()
    document = page(run, secret, stage="all")
    fields = form(document, "census-bulk")["fields"]
    [boxes] = [item for item in fields if item["name"] == "item"]
    [pick] = [
        item["value"]
        for item in boxes["choices"]
        if item["value"].startswith(f"{rows['home_address'].pk}:")
    ]
    code, _, summary = posted(run, secret, document, "census-bulk", f"item={pick}")
    assert code == 1, summary
    assert ProposalReview.objects.count() == reviews

    # Entered by hand on the accepted By hand opt-out, then its undo.
    opt_out = rows["email_opt_out"]
    document = page(run, secret, stage="all")
    code, _, summary = posted(
        run,
        secret,
        document,
        f"census-decide-{opt_out.pk}",
        "--submit",
        "decide=entered_by_hand",
    )
    assert code == 0, summary
    assert state(opt_out)[1] == "resolved_external"
    assert ProposalResolution.objects.count() == 1
    document = page(run, secret, stage="all")
    undo = decision_form(document, opt_out)
    assert {item["value"] for item in undo["submitters"]} == {"back_to_review"}
    code, _, summary = posted(
        run, secret, document, undo["id"], "--submit", "decide=back_to_review"
    )
    assert code == 1, summary
    assert state(opt_out)[1] == "resolved_external"
    code, _, summary = posted(
        run,
        secret,
        document,
        undo["id"],
        "--submit",
        "decide=back_to_review",
        "note=Not typed in yet",
    )
    assert code == 0, summary
    assert state(opt_out)[:2] == ("approved", "pending")


def test_add_posts_its_own_form_and_the_shared_dialog_s_records_nothing(
    response_service, google, monkeypatch, tmp_path
):
    """Add's form holds decide=add and its request key, so a change no Family
    asked for is added by post as the page's Add dialog adds it; the shared
    decision dialog's form, which holds no decision of its own (its script
    sends the row's), is refused as drawn, with nothing recorded."""
    _, _, _, rows = prepared(response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    document = page(run, secret)
    shared = form(document, "census-decide")
    assert "decide" not in shared["hidden"] and "item" not in shared["hidden"]
    code, _, summary = posted(run, secret, document, "census-decide")
    assert code == 1 and summary["outcome"]["result"] == "invalid", summary
    assert not ProposalReview.objects.exists()

    add = form(document, "census-add")
    assert add["hidden"]["decide"] == "add" and add["hidden"]["request_key"]
    code, _, summary = posted(
        run,
        secret,
        document,
        "census-add",
        *(
            f"{name}={values[0]}"
            for name, values in member_form(rows, "nickname", "Bo").items()
            if values[0]
        ),
    )
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    [addition] = CensusAddition.objects.all()
    assert str(addition.request_key) == add["hidden"]["request_key"]


def test_run_again_reviews_and_retries_a_run_that_did_not_finish(
    world, google, settings, monkeypatch, tmp_path
):
    """A run refused by Testing mode leaves its Member unfinished; Update
    ParishSoft then offers Run again, whose review offers its Apply; posting
    it retries the plan's own run, marked saved, and the same Apply again
    returns that retry. Nothing reaches ParishSoft: the tasks run against
    the in-memory fake gateway."""
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    signed_in()
    service = settings.STEWARDSHIP_AUTH_RUNTIME
    run = generic(service, monkeypatch, tmp_path, keys())
    browser = (
        PortalSession.objects.filter(revoked_at__isnull=True)
        .exclude(pk=world.session.pk)
        .get()
    )
    secret = approved(service, browser)
    plan = world.planned(uuid4())
    _, first = world.confirm(plan)
    owner("UPDATE stewardship_system_configuration SET mode='testing'")
    assert world.execute(first.run_id)
    owner("UPDATE stewardship_system_configuration SET mode='production'")

    code, page, summary = out(run, "get", "update_parishsoft", secret=secret)
    assert code == 0, summary
    offer = form(page, "rerun-offer")
    assert offer["target"]["page"] == "update_parishsoft_retries"
    code, review, summary = posted(run, secret, page, "rerun-offer")
    assert code == 0 and summary["outcome"]["result"] == "none", summary
    apply = form(review, "rerun-review-apply")
    assert apply["hidden"]["plan"] == str(plan.pk) and apply["hidden"]["command_key"]
    saved = run.save(review, "rerun-review")
    for _ in range(2):
        code, _, summary = out(
            run, "post", "--from", saved, "--form", "rerun-review-apply", secret=secret
        )
        assert code == 0 and summary["outcome"]["result"] == "saved", summary
    # One retry of the plan's own run, however often the Apply was posted.
    [retry] = TaskRun.objects.filter(root_id=first.root_id).exclude(
        pk__in=[first.root_id, first.run_id]
    )
    assert retry.pk != first.run_id
    requested = AuditEvent.objects.filter(
        event_type="census_publication_rerun_requested"
    )
    assert requested.count() == 1


def test_the_download_is_the_list_the_filters_show(
    response_service, google, monkeypatch, tmp_path
):
    """Census changes' export pane, posted as CSV with ``--out``, writes the
    list the page's filters show, with the page's audit event (#2780 retired
    ``export census`` and ``report census``, whose submitted-date filters
    and JSON Lines no page offers)."""
    _, _, _, rows = prepared(response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    document = page(run, secret, stage="all")
    assert len(document["tables"][0]["rows"]) == len(rows)
    code, body, err = run.raw(
        "post",
        "--from",
        run.save(document, "census"),
        "--form",
        "table-export",
        "--submit",
        "format=csv",
        "--out",
        "-",
        secret=secret,
    )
    assert code == 0, err
    # A header line, then one line a change.
    assert body.count(b"\r\n") == len(rows) + 1, body
    assert b"Requested" in body
    assert AuditEvent.objects.filter(event_type="census_changes_exported").exists()
