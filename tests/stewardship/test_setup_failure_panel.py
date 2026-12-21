"""Finishing setup's failures: a short reason in the box, the rest below (#3420).

A failed step's box keeps its name, the word Failed and one short reason;
its explanation, Load again and how many of its runs are used are in one
panel below the boxes, which the page-level error names and links. Every
failure the code can produce has a reason of its own, read here from where
each is produced, so a new one cannot be missed. How the panel behaves in a
browser is in browser/test_setup_failure_panel.py.
"""

import inspect
import re
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.template.loader import render_to_string
from django.utils.html import escape

from parishkit.stewardship.accounts import setup_finishing
from parishkit.stewardship.accounts.request_models import (
    ConfigurationRequestCheckpoint,
)
from parishkit.stewardship.accounts.secret_models import SECRET_PENDING, SECRET_STATES
from parishkit.stewardship.accounts.setup_finishing import (
    LINES,
    SOURCE_FAILURES,
    finishing,
    source_failure,
)
from parishkit.stewardship.audit.schemas import FAILURES
from parishkit.stewardship.source.failures import classify_read_failure
from parishkit.stewardship.source.outcomes import failure_action

from .test_setup_finishing import by_key, credential, status
from .test_setup_load_again import failed
from .test_source_changed_notice import REFERENCE_RETRYING, RETRYING

HEADING = "What happened and what to do"
CLASSIFIER = inspect.getsource(classify_read_failure)
# The words of a read held by other work (contention), which is always
# retried, so it never ends a load (source.outcomes.failure_action).
HELD = set(re.findall(r'ReadFailure\(True, True, [\w.]+, "([a-z_]+)"', CLASSIFIER))
# Every other closed word a failed ParishSoft read can log, read from the one
# function that gives them.
READ_FAILURES = sorted((FAILURES & set(re.findall(r'"([a-z_]+)"', CLASSIFIER))) - HELD)
# The kinds of shifted read and of ParishSoft error answer with their own.
SPLIT = [
    {"failure": "shifted_scan", "failure_shift": "contact_list_short"},
    {"failure": "shifted_scan", "failure_shift": "dangling_reference"},
    {"failure": "provider_status", "failure_status": 401},
    {"failure": "provider_status", "failure_status": 429},
]


def checkpoint_codes():
    """The failure codes a configuration checkpoint's own constraint allows."""
    (constraint,) = (
        item
        for item in ConfigurationRequestCheckpoint._meta.constraints
        if item.name == "config_checkpoint_failure_code"
    )
    return dict(constraint.condition.children[0].children)["failure_code__in"]


def region(result, **context):
    """The status region drawn for ``result``, as a poll reads it."""
    facts = {"attempt": SimpleNamespace(attempt_id=uuid4(), state="frozen")}
    return render_to_string(
        "stewardship/setup-finishing-status.html", facts | result | context
    )


def panel(html):
    """The failure panel as drawn, or None."""
    found = re.search(
        r'<section class="panel setup-finishing-failure".*?</section>', html, re.S
    )
    return found and found[0]


def line(html):
    """The words the line above the boxes shows, without its invisible copies."""
    place = html.split('class="setup-finishing-notice"')[1].split("<section")[0]
    shown = re.findall(r'<div class="notice notice-([a-z]+)">.*?<p>(.*?)</p>', place)
    return [(tone, re.sub(r"<[^>]+>", "", words)) for tone, words in shown]


def test_every_final_load_failure_has_its_own_reason_and_sentence():
    """Each word a load can fail for good with, each kind told apart within
    one, and each state a load can end in without a word, has a short reason
    and a sentence of its own, and none is kept that cannot come."""
    assert sorted(HELD) == ["configuration_activating", "lease_unavailable"]
    assert failure_action(99, retry=True, contention=True) == "retryable_failure"
    assert len(READ_FAILURES) == 12, READ_FAILURES
    sources = [
        *({"failure": word} for word in READ_FAILURES),
        *SPLIT,
        *({"state": state} for state in setup_finishing.SOURCE_ENDED),
    ]
    keys = [source_failure({"state": "failed"} | source) for source in sources]
    assert len(set(keys)) == len(keys) and set(keys) == set(SOURCE_FAILURES)
    pairs = [*SOURCE_FAILURES.values(), setup_finishing.START_FAILURE]
    for words in zip(*pairs, strict=True):
        assert len({str(one) for one in words}) == len(pairs)
    for _reason, sentence in pairs:
        assert re.fullmatch(r"[A-Z][^.]+\.", str(sentence)), sentence
    # An unknown word gets the general one.
    assert source_failure({"state": "failed", "failure": "report_facts"}) == "failed"


def test_each_final_load_sentence_says_what_its_reason_says():
    """The box and the panel name the same thing, so neither is vaguer
    (#3420 review): a key is a key, ParishSoft's data its data."""
    same = {
        "organization_mismatch": "does not reach",
        "invalid_payload": "could not be read",
        "invalid_response": "could not be read",
        "incomplete_collection": "incomplete",
        "destructive_change": "much less parish data than expected",
        "shifted_scan": "data changed",
        "contact_list_short": "Members' contact details were missing",
        "dangling_reference": "ParishSoft record points to a",
        "provider_timeout": "ParishSoft did not answer in time",
        "provider_unreachable": "ParishSoft could not be reached",
        "key_refused": "ParishSoft did not accept the",
        "busy": "ParishSoft was busy or unavailable",
        "provider_status": "ParishSoft answered with an error",
        "scope_changed": "configuration changed",
        "credential_changed": "ParishSoft key changed",
        "credential_unreadable": "saved ParishSoft key could not be read",
        "cancelled": "was cancelled",
        "abandoned": "stopped before it finished",
        "failed": "did not finish",
    }
    assert same.keys() == SOURCE_FAILURES.keys()
    for key, words in same.items():
        for text in SOURCE_FAILURES[key]:
            assert words in str(text), key
    for text in setup_finishing.START_FAILURE:
        assert "did not start" in str(text)


# Each end state of a credential, with its box's reason and words only its
# explanation has.
ENDED = [
    (
        "parishsoft",
        "failed",
        "Failed: the key did not pass ParishSoft's check",
        "ParishSoft did not accept the key, or the key does not reach the "
        "chosen organization. Check the key",
    ),
    (
        "google_workspace",
        "failed",
        "Failed: the key or mail relay did not pass the check",
        "or the Google Workspace SMTP relay refused it.",
    ),
    (
        "slack",
        "failed",
        "Failed: Slack did not accept the bot token",
        "Slack did not accept the new bot token",
    ),
    (
        "slack",
        "expired",
        "Failed: it was not installed in time",
        "The credential was not installed in time",
    ),
    (
        "google_workspace",
        "cancelled",
        "Failed: the installation was cancelled",
        "The credential installation was cancelled.",
    ),
    (
        "parishsoft",
        "surprise",
        "Failed: the credential was not installed",
        "The credential was not installed. Cancel",
    ),
]


@pytest.mark.parametrize("target,state,reason,words", ENDED)
def test_a_credentials_reason_and_explanation_fit_how_it_ended(
    target, state, reason, words
):
    """Each service's refusal covers every cause it stands for, and each
    other end its own, in the box and in the panel alike, the same while
    the installer still cleans up."""
    for item in (
        credential(target, state),
        credential(target, "cleanup_pending", reason=state),
    ):
        row = by_key(finishing(status(targets=[target], credentials=[item])))[target]
        assert str(row["status"]) == reason
        assert words in str(row["explanation"])


def test_every_credential_and_configuration_failure_has_its_own_short_reason():
    """Each state a credential can end in but applied, each code a
    configuration can fail with, and a general one for each."""
    ended = set(SECRET_STATES) - set(SECRET_PENDING) - {"applied"}
    assert ended == {"failed", *setup_finishing.CREDENTIAL_REASONS}
    assert set(setup_finishing.REJECTED_REASONS) == set(setup_finishing.TARGET_LABELS)
    assert set(checkpoint_codes()) == set(setup_finishing.CHECKPOINT_REASONS)
    reasons = [
        *setup_finishing.REJECTED_REASONS.values(),
        *setup_finishing.CREDENTIAL_REASONS.values(),
        setup_finishing.FALLBACK_REASON,
        *setup_finishing.CHECKPOINT_REASONS.values(),
        setup_finishing.CHECKPOINT_FALLBACK_REASON,
        setup_finishing.START_FAILURE[0],
    ]
    assert len({str(reason) for reason in reasons}) == len(reasons)


# Every stage that can fail, with each of its failures.
CASES = [
    *(
        (target, {"targets": [target], "credentials": [credential(target, state)]})
        for target in ("parishsoft", "google_workspace", "slack")
        for state in ("failed", "expired", "cancelled")
    ),
    *(
        ("configuration", {"checkpoint": "failed", "failure_code": code})
        for code in (*checkpoint_codes(), "")
    ),
    *(
        ("start", {"prepared": True, "source": failed(None, phase="", state=state)})
        for state in sorted(setup_finishing.SOURCE_ENDED)
    ),
    *(
        ("source", {"prepared": True, "source": failed(**facts)})
        for facts in (*({"failure": word} for word in READ_FAILURES), *SPLIT)
    ),
    *(
        ("source", {"prepared": True, "source": failed(None, state=s, failure=None)})
        for s in ("cancelled", "abandoned")
    ),
]


@pytest.mark.parametrize("key,facts", CASES)
def test_each_failure_is_short_in_its_box_and_explained_in_the_panel(key, facts):
    """The box says Failed and one short reason it also reserves, so it keeps
    its height; the panel alone has the explanation."""
    result = finishing(status(**facts))
    row = by_key(result)[key]
    assert (row["state"], result["overall"]) == ("failed", "failed")
    reason, explanation = str(row["status"]), str(row["explanation"])
    assert re.fullmatch(r"Failed: .{10,50}[^.]", reason)
    assert row["text"] == ""
    assert reason in {str(form["status"]) for form in row["reserve"]}
    assert result["failures"] == [row]
    html = region(result)
    boxes = re.search(r'<ol class="stage-boxes".*?</ol>', html, re.S)[0]
    box = re.search(
        rf'<li class="stage-failed" data-finishing-step="{key}".*?</li>', boxes, re.S
    )
    shown = box[0].split("reserve-ghost")[0]
    escaped = render_to_string(
        "stewardship/components/stage-box-body.html", {"stage": row}
    )
    assert re.search(r"data-load-status>(.*?)<", escaped)[1] in shown
    assert "<p>" not in shown and "<button" not in boxes
    below = panel(html)
    assert f">{HEADING}</h2>" in below
    # A load that can load again needs no name above its sentence: the name
    # would push its button down (below).
    named = [] if row.get("load_again") else [str(row["label"])]
    assert re.findall("<h3>(.*?)</h3>", below) == named
    assert f"<p>{escape(explanation)}</p>" in below
    # Every failure says what to do: to cancel this setup and start again.
    assert "ancel this setup" in below


def final_load(state, phase="fetching", **facts):
    """A final load that has not ended, as the page reads it."""
    return failed(None, state=state, phase=phase, failure=None, **facts)


AGAIN = "The final parish data load failed. It is running again."
OVERDUE = credential("parishsoft", "awaiting_ack", installed=timedelta(minutes=11))


@pytest.mark.parametrize(
    "facts,shown",
    [
        ({}, []),
        ({"credentials": [credential("parishsoft", "testing")]}, []),
        ({"prepared": True, "source": final_load("running")}, []),
        (
            {"credentials": [OVERDUE]},
            [("warning", str(setup_finishing.OPERATOR_REQUEST))],
        ),
        (
            {"prepared": True, "source": final_load("running", retry_sequence=1)},
            [("info", AGAIN)],
        ),
        *(
            (
                {
                    "prepared": True,
                    "source": final_load(
                        "retry_wait", notice=notice, retry_sequence=runs
                    ),
                },
                [("warning", escape(notice.cause))],
            )
            for notice in (RETRYING, REFERENCE_RETRYING)
            for runs in (0, 1)
        ),
        (
            {"prepared": True, "source": failed(retry_sequence=1)},
            [
                (
                    "danger",
                    "Setup could not finish. What happened and what to do is "
                    "below the steps.",
                )
            ],
        ),
    ],
)
def test_the_line_above_the_boxes_says_only_what_matters_now(facts, shown):
    """What to ask the operator, why the load waits to retry (even a load run
    again), that it runs again, or the failure, one at a time; nothing while
    setup simply runs. Its place always holds every one of them (UI-R-011)."""
    html = region(finishing(status(**facts)))
    assert line(html) == shown
    place = html.split('class="setup-finishing-notice"')[1].split("<section")[0]
    assert place.count('class="notice notice-') == 1 + len(LINES) == 5
    assert place.count('reserve-ghost" aria-hidden="true"') == 5 - len(shown)
    for _tone, words in LINES:
        assert f"<p>{escape(words)}</p>" in place


def test_an_ended_setups_line_is_the_error_alone():
    """The final load was still waiting to retry when the setup ended: the
    line doesn't say it will."""
    facts = {
        "attempt": SimpleNamespace(state="expired"),
        "prepared": True,
        "source": final_load("retry_wait", notice=RETRYING),
    }
    assert [tone for tone, _ in line(region(finishing(status(**facts))))] == ["danger"]


def test_only_the_page_draws_load_agains_token():
    """A poll's copy leaves the form's token empty, so it stays the same from
    poll to poll; the page (status_url) draws it."""
    result = finishing(status(prepared=True, source=failed()))
    token = 'name="csrfmiddlewaretoken" value="{}"'
    assert token.format("") in panel(region(result, csrf_token="synthetic"))
    drawn = region(result, csrf_token="synthetic", status_url="/status")
    assert token.format("synthetic") in panel(drawn)


def test_a_running_setup_draws_no_panel():
    """Nothing failed, so nothing is below the boxes but Cancel setup."""
    assert panel(region(finishing(status()))) is None


def test_the_page_level_error_names_and_links_the_panels_heading():
    """Its link's words are the panel's heading, whose id it leads to and
    which can take focus."""
    html = region(finishing(status(prepared=True, source=failed())))
    link = re.search(r'<a href="#([a-z-]+)">([^<]+)</a> is below the steps\.', html)
    assert link and link[2] == HEADING
    assert f'<h2 id="{link[1]}" tabindex="-1">{HEADING}</h2>' in html
    assert html.count(f'id="{link[1]}"') == 1


def test_two_failed_steps_are_both_explained():
    """Two keys refused at once: one panel, a heading for each."""
    both = [credential(t, "failed") for t in ("parishsoft", "google_workspace")]
    below = panel(region(finishing(status(credentials=both))))
    assert below.count("<h3>") == 2
    assert "ParishSoft did not accept" in below and "Google did not accept" in below
    # A final load that can load again is named too when it is not alone.
    facts = {"credentials": both[:1], "prepared": True, "source": failed()}
    below = panel(region(finishing(status(**facts))))
    assert below.count("<h3>") == 2 and "<h3>Final parish data load</h3>" in below


def test_the_panel_stays_while_the_final_load_runs_again():
    """It says so and how many runs are used, its heading takes focus after
    the button's answer, and no form is left in it."""
    source = failed(None, state="running", retry_sequence=2, failure=None)
    html = region(finishing(status(prepared=True, source=source)))
    below = panel(html)
    assert "It is running again." in below
    assert "Load again has been used 2 of 3 times." in below
    assert "data-in-place-focus" in below and "<form" not in html.split("<template")[0]
    assert html.count("data-in-place-focus") == 1


def test_a_setup_that_ended_while_the_page_was_open_says_so():
    """Cancelled in another tab or out of time: no step failed, or the steps
    failed only because it ended, so no step's advice is given."""
    for credentials in ([], [credential("parishsoft", "cancelled")]):
        result = finishing(
            status(attempt=SimpleNamespace(state="expired"), credentials=credentials)
        )
        assert result["overall"] == "failed" and result["failures"] == []
        below = panel(region(result))
        assert "This setup was cancelled, or it ran out of time." in below
        assert 'href="/admin/setup"' in below and "<h3>" not in below


def test_an_ended_setup_offers_no_load_again_and_no_cancel():
    """The final load had failed and had run again before the setup ended:
    the panel has no button that would be refused, and the status read takes
    Cancel setup away, which would end nothing."""
    source = failed() | {"retry_sequence": 1}
    ended = SimpleNamespace(state="expired")
    result = finishing(status(attempt=ended, prepared=True, source=source))
    assert result["ended"] and result["failures"] == []
    html = region(result)
    assert "Load again" not in panel(html)
    assert html.count('<template data-live-mirror="setup-cancel"></template>') == 1
    live = region(finishing(status(prepared=True, source=source)))
    assert "Cancel initial setup" in live.split("<template")[1]


def test_the_panel_is_as_tall_as_its_words_and_never_shrinks():
    """No invisible copy, so no blank room when a failure is first shown; it
    is grow-only, with an id, in every answer that draws it (ui-v1.js and
    live-status-v1.js hold its height)."""
    for source in (failed(), final_load("running", retry_sequence=1)):
        below = panel(region(finishing(status(prepared=True, source=source))))
        assert "reserve-ghost" not in below and "aria-hidden" not in below
        assert below.count('id="setup-finishing-failures" data-grow-only>') == 1


def test_load_again_follows_what_happened_and_comes_before_the_advice():
    """The button is right after the one sentence, which keeps it clear of
    the spot Cancel initial setup had; the rest comes after it. Its count, or
    why it is unavailable, describes it, and the running line the heading."""
    for offered in ("ready", "limit", "changed"):
        source = failed(offered, failure="shifted_scan", failure_attempts=5)
        result = finishing(status(prepared=True, source=source))
        row = by_key(result)["source"]
        below = panel(region(result))
        parts = [
            below.index(f"<p>{escape(row['explanation'])}</p>"),
            below.index("<form"),
            below.index("Load again</button>"),
            below.index(f'<p id="setup-load-again-note">{row["note"]}</p>'),
            below.index("<p>All 5 attempts failed;"),
        ]
        assert parts == sorted(parts)
        button = re.search(r"<button[^>]*>", below)[0]
        assert 'aria-describedby="setup-load-again-note"' in button
        assert ("disabled" in button) == (offered != "ready")
    again = panel(
        region(
            finishing(
                status(prepared=True, source=final_load("running", retry_sequence=1))
            )
        )
    )
    assert 'aria-describedby="setup-finishing-rerunning">What happened' in again
    assert f'<p id="setup-finishing-rerunning" data-load-again-notice>{AGAIN}' in again
