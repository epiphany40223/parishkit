"""Finishing setup says why the final parish data load failed (#2201).

Since the quick parish data check replaced the setup load, the final load is
setup's only full load, so problems a first load used to find show there:
the failed step says what happened, from the load's closed failure word
(#3420), and gives the way back to the ParishSoft connection.
"""

import pytest


@pytest.mark.parametrize(
    "facts,sentence",
    [
        (
            {"failure": "organization_mismatch"},
            "The saved ParishSoft key does not reach the chosen organization.",
        ),
        *(
            (
                {"failure": "provider_status", "failure_status": status},
                "ParishSoft did not accept the saved key.",
            )
            for status in (401, 403)
        ),
        *(
            (
                {"failure": "provider_status", "failure_status": status},
                "ParishSoft was busy or unavailable.",
            )
            for status in (429, 502, 503, 504)
        ),
        # Another error answer: ParishSoft did answer, so no "in time".
        *(
            (
                {"failure": "provider_status", "failure_status": status},
                "ParishSoft answered with an error.",
            )
            for status in (404, 500, None)
        ),
        (
            {"failure": "destructive_change"},
            "ParishSoft sent much less parish data than expected.",
        ),
        (
            {"failure": "invalid_payload"},
            "ParishSoft sent parish data that could not be read.",
        ),
        # ParishSoft's data changed mid-download is its own cause (#2911),
        # not unusable data.
        (
            {"failure": "shifted_scan", "failure_attempts": 5},
            "ParishSoft's data changed while it was being downloaded, so this "
            "download was not used.",
        ),
        ({"failure": "provider_timeout"}, "ParishSoft did not answer in time."),
        ({"state": "cancelled"}, "The final parish data load was cancelled."),
        ({}, "The final parish data load did not finish."),
    ],
)
def test_a_failed_final_load_says_what_went_wrong_and_the_way_back(facts, sentence):
    """One sentence for what happened, then the way to ParishSoft connection."""
    from parishkit.stewardship.accounts.setup_finishing import finishing

    from .test_setup_finishing import by_key, status
    from .test_setup_load_again import failed

    source = failed(None, failure=None) | facts
    row = by_key(finishing(status(prepared=True, source=source)))["source"]
    assert str(row["explanation"]) == sentence
    advice = str(row["advice"])
    assert "Cancel this setup, then start a new setup. At its ParishSoft" in advice
    assert "check the parish data again before you finish" in advice
