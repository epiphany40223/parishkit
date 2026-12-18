"""Settings pages reviewed in the review dialog (#750), as fixture pages.

Every page draws the Make changes / Review / Apply indicator at its step.
Parish settings: ``PARISH`` is the page at version ``"a" * 64``,
posting to itself; a test answers its Review with ``PARISH_REVIEW`` (the
real review fragment of a renamed parish with a new timezone) or
``PARISH_REFUSED`` (the page drawn again with a telephone's error, status
400). Its Apply is redirected by the fixture server to ``PARISH_APPLIED``,
the change's status page, Applied; the form's region is then redrawn from
``PARISH_SETTLED``, the renamed parish at version ``"b" * 64``.
``PARISH_CLASSIC`` is its form alone on the classic base (admin-base.html,
``CLASSIC_FORM``), a classic form for tests of the classic body since the
page converted (#3072). Share
options: ``SHARE`` is the page at
version ``"a" * 64``, posting to itself; a test answers its Review with
``SHARE_REVIEW`` (the real review fragment of a renamed first option) or
``SHARE_REFUSED`` (the page drawn again with a row's error, status 400).
Its Apply is redirected by the fixture server to ``SHARE_APPLIED``, the
change's status page, Applied; the form's region is then redrawn from
``SHARE_SETTLED``, the applied list at version ``"b" * 64``.
Campaign settings reviews in the review dialog (#1119) and is served by
``campaign_settings_components``; the live end date's check (#944) there is
answered, by date, with one of ``END_CHECKS``' answers (the real check
fragment): none, a past date, a date before the start, or mail the date
would strand.
"""

from types import SimpleNamespace
from uuid import UUID

from django.template import engines
from django.template.loader import render_to_string

from parishkit.stewardship.accounts.admin_editing import summary_errors
from parishkit.stewardship.accounts.option_editing import (
    label_words,
    option_changes,
    preview_words,
)
from parishkit.stewardship.accounts.parish_views import TIMEZONE_NOTE, ParishForm
from parishkit.stewardship.accounts.share_forms import (
    OPTION_LIMIT,
    ShareOptions,
    default_share_options,
)

# The sample campaign's id.
REQUEST = UUID("53200000-0000-4000-8000-000000000532")
PARISH = "/parish-dialog"
PARISH_REVIEW = "/parish-dialog-review"
PARISH_REFUSED = "/parish-dialog-refused"
PARISH_APPLIED = "/parish-dialog-applied"
PARISH_SETTLED = "/parish-dialog-settled"
PARISH_CLASSIC = "/parish-dialog-classic"
# The settings form in a panel on admin-base.html, as the classic page drew
# it (a Django tag stays on one line).
CLASSIC_FORM = (
    "{% extends 'stewardship/admin-base.html' %}{% load stewardship %}"
    "{% block title %}Parish settings{% endblock %}{% block content %}"
    "<h1>Parish settings</h1>"
    '<form method="post" class="panel">{% csrf_token %}{{ form.as_div }}'
    '{% button type="submit" %}Review changes{% endbutton %}</form>'
    "{% endblock %}"
)
SHARE = "/share-in-place"
SHARE_REVIEW = "/share-in-place-review"
SHARE_REFUSED = "/share-in-place-refused"
SHARE_APPLIED = "/share-in-place-applied"
SHARE_SETTLED = "/share-in-place-settled"
# A locked campaign's Share options: only the short labels open (#1569).
SHARE_LIVE = "/share-in-place-live"
# Share options drawn again with Option 2's short label refused as another's
# (#1569): the server marks both options that have it.
SHARE_DUPLICATE = "/share-in-place-duplicate"
# The table editor (#2995) with made-up options, one of them long, open and
# on a locked campaign; with none at all; and at its 100-option limit.
SHARE_TABLE = "/share-table"
SHARE_TABLE_LOCKED = "/share-table-locked"
SHARE_EMPTY = "/share-table-empty"
SHARE_FULL = "/share-table-full"
# The live check's answers (#944), by the end date the browser test types.
STRANDING = "Some scheduled emails would no longer fit the campaign."
PASSED = "Choose an end date that has not already passed."
BEFORE_START = "Choose an end date after the campaign's start date, October 1, 2054."
END_CHECKS = {
    "2054-11-15": "/campaign-end-check-clear",
    "2026-10-05": "/campaign-end-check-passed",
    "2054-09-30": "/campaign-end-check-before-start",
    "2054-10-20": "/campaign-end-check-stranding",
}
# Where a refused shortening sends the Administrator (#912).
COMBINED_REVIEW = "/admin/campaign/schedules/?end_date=2054-10-20"
# The confirmation's answer: back to this page, naming the change.
POSTS = {
    PARISH: (303, PARISH_APPLIED, ""),
    SHARE: (303, SHARE_APPLIED, ""),
}
# The sample campaign's commitment period, for the words a label may hold.
PERIOD = {"financial": {"start": "2055-01-01", "end": "2055-12-31"}}
TABLE = (
    (
        "{{ pronoun }} will have a bank send a check (or this is already set up)",
        "Bank check",
    ),
    (
        "{{ pronoun }} will use {{ parish_name }}'s online giving. For "
        "{{ financial_period }} the parish may change the amount, the day or the "
        "account of a gift that already repeats, so that it matches this pledge, "
        "and the parish office will telephone before the first changed gift if "
        "anything about it is unclear.",
        "Online",
    ),
    (
        "{{ pronoun }} will start to use {{ parish_name }}'s electronic giving",
        "New e-giving",
    ),
    ("A stock gift to {{ parish_name }}", "Stock gift"),
    ("An IRA distribution sent directly to {{ parish_name }}", "IRA"),
    ("Offertory envelopes (the parish will have these sent to you)", "Envelopes"),
    ("Other", "Other"),
)
STEPS = ("Make changes", "Review", "Apply")
VALUES = {
    "name": "Sample Parish",
    "website": "https://example.org",
    "timezone": "America/New_York",
    "phone": "+12125551234",
}


def _steps(current):
    """The flow indicator with ``current`` (0-based) as the current step."""
    return [
        {
            "label": label,
            "state": "done"
            if index < current
            else "current"
            if index == current
            else "upcoming",
        }
        for index, label in enumerate(STEPS)
    ]


def share_preview_words():
    """The sample campaign's words, as any page that draws Share options
    gives them to What Families will see (#2995)."""
    return preview_words(label_words("Sample Parish", PERIOD))


def components(context, admin):
    """Every page above, keyed by the exact path and query it is fetched at."""

    def parish(form):
        """Parish settings (#750) with ``form``, at its ``base_digest``.

        A bound form is a refused Review's page, with its errors' summary.
        Review and Apply post to ``PARISH``; the form's region is redrawn
        from ``PARISH_SETTLED``.
        """
        return (
            "text/html",
            render_to_string(
                "stewardship/parish-settings.html",
                context
                | {
                    "admin_chrome": admin | {"flow_steps": _steps(0)},
                    "configuration": {
                        "mode": "testing",
                        "testing_recipient": "testing@example.org",
                    },
                    "form": form,
                    "page_url": PARISH,
                    "refresh_url": PARISH_SETTLED,
                    "errors": summary_errors(form) if form.is_bound else [],
                },
            ),
        )

    renamed_parish = VALUES | {"name": "Renamed Parish", "base_digest": "a" * 64}
    refused_parish = ParishForm(data=renamed_parish | {"phone": "123"})
    refused_parish.is_valid()

    options = default_share_options()
    words = label_words("Sample Parish", PERIOD)
    table = [
        {
            "id": str(UUID(int=2995 + number)),
            "label": label,
            "short_label": short,
            "free_text": short == "Other",
        }
        for number, (label, short) in enumerate(TABLE)
    ]

    def share(data=None, previous=None, digest="a" * 64, short_only=False):
        """Share options, its formset bound to ``data`` if given.

        ``previous`` (default the stock options) is the saved list, at
        version ``digest``. A bound formset is a refused Review's page, with
        its errors' summary. Review and Apply post to ``SHARE``; the form's
        region is redrawn from ``SHARE_SETTLED``. ``short_only`` draws a
        locked campaign's form (#1569).
        """
        formset = ShareOptions(
            data,
            prefix="options",
            previous=options if previous is None else previous,
            short_only=short_only,
        )
        return (
            "text/html",
            render_to_string(
                "stewardship/share-settings.html",
                context
                | {
                    "admin_chrome": admin | {"flow_steps": _steps(0)},
                    "campaign": {
                        "pk": REQUEST,
                        "active_configuration": {"name": "Sample campaign"},
                    },
                    "formset": formset,
                    "short_only": short_only,
                    "words": words,
                    "preview_words": share_preview_words(),
                    "base_digest": digest,
                    "page_url": SHARE,
                    "refresh_url": SHARE_SETTLED,
                    "errors": summary_errors(formset) if data else [],
                },
            ),
        )

    # The formset as the browser posts it, with the first label renamed.
    sent = {
        "options-TOTAL_FORMS": str(len(options) + 1),
        "options-INITIAL_FORMS": str(len(options)),
        "options-MIN_NUM_FORMS": "0",
        "options-MAX_NUM_FORMS": "1000",
    }
    for index, option in enumerate(options):
        sent[f"options-{index}-id"] = option["id"]
        sent[f"options-{index}-label"] = option["label"]
        sent[f"options-{index}-ORDER"] = str(index + 1)
        if option["free_text"]:
            sent[f"options-{index}-free_text"] = "on"
    sent["options-0-label"] = "Renamed option"
    renamed = [dict(options[0], label="Renamed option"), *options[1:]]

    def check(message=None, link=None):
        """The live end-date check's answer: ``message`` blocks Review."""
        return (
            "text/html",
            render_to_string(
                "stewardship/campaign-end-check.html",
                {"message": message, "link": link},
            ),
        )

    applied = SimpleNamespace(state="applied", request_id=REQUEST, failure_code="")
    return {
        PARISH: parish(ParishForm(initial=VALUES | {"base_digest": "a" * 64})),
        PARISH_CLASSIC: (
            "text/html",
            engines["django"]
            .from_string(CLASSIC_FORM)
            .render(
                context
                | {
                    "admin_chrome": admin,
                    "form": ParishForm(initial=VALUES | {"base_digest": "a" * 64}),
                }
            ),
        ),
        PARISH_REVIEW: (
            "text/html",
            render_to_string(
                "stewardship/parish-settings-review.html",
                {
                    "review": {
                        "changes": [
                            {
                                "label": "Parish name",
                                "before": "Sample Parish",
                                "after": "Renamed Parish",
                            },
                            {
                                "label": "Parish time zone",
                                "before": "America/New_York",
                                "after": "America/Chicago",
                            },
                        ],
                        "notes": [TIMEZONE_NOTE],
                        "preview": "synthetic-signed-intent",
                    }
                },
            ),
        ),
        PARISH_REFUSED: parish(refused_parish),
        PARISH_APPLIED: (
            "text/html",
            render_to_string(
                "stewardship/configuration-request.html",
                context | {"admin_chrome": admin, "receipt": applied},
            ),
        ),
        PARISH_SETTLED: parish(
            ParishForm(
                initial=VALUES | {"name": "Renamed Parish", "base_digest": "b" * 64}
            ),
        ),
        SHARE: share(),
        SHARE_TABLE: share(previous=table),
        SHARE_TABLE_LOCKED: share(previous=table, short_only=True),
        SHARE_EMPTY: share(previous=[]),
        SHARE_FULL: share(
            previous=[
                {
                    "id": str(UUID(int=number)),
                    "label": f"Made-up option {number}",
                    "free_text": False,
                }
                for number in range(1, OPTION_LIMIT + 1)
            ]
        ),
        SHARE_LIVE: share(short_only=True),
        SHARE_REVIEW: (
            "text/html",
            render_to_string(
                "stewardship/share-options-review.html",
                {
                    "review": {
                        "changes": option_changes(options, renamed),
                        "preview": "synthetic-signed-intent",
                    }
                },
            ),
        ),
        SHARE_REFUSED: share(sent | {"options-0-label": "{{ family_code }}"}),
        SHARE_DUPLICATE: share(
            sent
            | {
                f"options-{index}-short_label": option["short_label"]
                for index, option in enumerate(options)
            }
            | {"options-1-short_label": "bank CHECK"}
        ),
        SHARE_APPLIED: (
            "text/html",
            render_to_string(
                "stewardship/configuration-request.html",
                context
                | {
                    "admin_chrome": admin,
                    "receipt": applied,
                },
            ),
        ),
        SHARE_SETTLED: share(previous=renamed, digest="b" * 64),
        END_CHECKS["2054-11-15"]: check(),
        END_CHECKS["2026-10-05"]: check(PASSED),
        END_CHECKS["2054-09-30"]: check(BEFORE_START),
        END_CHECKS["2054-10-20"]: check(
            STRANDING,
            {"url": COMBINED_REVIEW, "label": "Change the end date and its mailings"},
        ),
    }
