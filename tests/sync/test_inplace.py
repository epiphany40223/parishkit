"""The server side of the in-place helper: regions, passive reads, refusals.

Sync UI spec, "The in-place helper"; UI-R-010, UI-R-012, UI-S-003.
"""

import hashlib
import re

import pytest
from django.conf import settings as django_settings
from django.test import Client, RequestFactory, override_settings

from parishkit.sync import inplace

PASSIVE = {"X-ParishKit-Read": "passive"}


def request(method, **headers):
    """Build a bare request with the given headers."""
    return getattr(RequestFactory(), method)("/x", headers=headers)


def test_a_passive_read_is_a_get_or_head_with_the_header():
    """UI-S-003: GET or HEAD with ``X-ParishKit-Read: passive`` is passive."""
    assert inplace.is_passive(request("get", **PASSIVE))
    assert inplace.is_passive(request("head", **PASSIVE))
    assert not inplace.is_passive(request("get"))
    assert not inplace.is_passive(request("get", **{"X-ParishKit-Read": "active"}))


def test_a_post_is_never_passive():
    """UI-S-003: the header on a POST changes nothing."""
    assert not inplace.is_passive(request("post", **PASSIVE))
    assert not inplace.is_passive(request("post", **{"X-ParishKit-Region": "r"}))


def test_script_requests_carry_the_region_or_read_header():
    """The helper's requests, and only those, are script requests: a passive
    re-check (read header), a region update, or a regionless submission (the
    in-place marker alone)."""
    assert inplace.is_script_request(request("post", **{"X-ParishKit-Inplace": "1"}))
    assert inplace.is_script_request(request("get", **PASSIVE))
    assert inplace.is_script_request(request("post", **{"X-ParishKit-Region": "r"}))
    assert not inplace.is_script_request(request("get"))
    assert inplace.region(request("post", **{"X-ParishKit-Region": "saved"})) == "saved"
    assert inplace.region(request("post")) is None


@pytest.mark.django_db
def test_the_page_renders_whole_for_the_browser(signed_in, fixture_urls):
    """Without the region header, the whole page comes back, no echo."""
    response = signed_in.get("/fixture/")
    assert response.status_code == 200
    body = response.content.decode()
    assert "<h1>Fixture</h1>" in body and 'id="saved"' in body and 'id="clock"' in body
    assert "Saved 0 notes" in body
    assert "X-ParishKit-Region" not in response


@pytest.mark.django_db
def test_a_region_request_gets_only_the_region(signed_in, fixture_urls):
    """UI-R-010: the server answers with the region's HTML, id echoed."""
    response = signed_in.get(
        "/fixture/", headers={"X-ParishKit-Region": "clock", **PASSIVE}
    )
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "clock"
    body = response.content.decode()
    assert '<p id="tick">' in body
    assert "<html" not in body and "<h1" not in body


@pytest.mark.django_db
def test_an_unknown_region_gets_the_whole_page_without_an_echo(signed_in, fixture_urls):
    """The helper swaps only when the id is echoed, so a page never lands
    inside a region."""
    response = signed_in.get("/fixture/", headers={"X-ParishKit-Region": "nope"})
    assert response.status_code == 200
    assert "X-ParishKit-Region" not in response
    assert "<html" in response.content.decode()


@pytest.mark.django_db
def test_an_in_place_save_answers_the_region_and_a_status(signed_in, fixture_urls):
    """A save returns the fresh region and words for the status line."""
    response = signed_in.post(
        "/fixture/", {"note": "hello"}, headers={"X-ParishKit-Region": "saved"}
    )
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "saved"
    assert response["X-ParishKit-Status"] == "Saved."
    assert "Saved 1 notes" in response.content.decode()
    assert fixture_urls.STATE["notes"] == ["hello"]


@pytest.mark.django_db
def test_the_status_header_carries_any_words_percent_encoded(signed_in, fixture_urls):
    """Headers carry only Latin-1, so the status words are percent-encoded
    (the helper decodes them): "Saved… it’s done." travels intact."""
    response = signed_in.post(
        "/fixture/", {"note": "fancy"}, headers={"X-ParishKit-Region": "saved"}
    )
    assert response["X-ParishKit-Status"] == "Saved%E2%80%A6%20it%E2%80%99s%20done."
    assert inplace.encode_status("Saved.") == "Saved."


@pytest.mark.django_db
def test_a_refused_save_can_re_render_the_region(signed_in, fixture_urls):
    """UI-R-004: an out-of-date save is refused with 409 and the region's
    HTML, which carries the error summary the helper focuses."""
    response = signed_in.post(
        "/fixture/", {"note": "conflict"}, headers={"X-ParishKit-Region": "saved"}
    )
    assert response.status_code == 409
    assert response["X-ParishKit-Region"] == "saved"
    assert 'class="notice notice-danger error-summary"' in response.content.decode()
    assert fixture_urls.STATE["notes"] == []


@pytest.mark.django_db
def test_a_json_refusal_names_its_error(signed_in, fixture_urls):
    """A refusal without a region to show is JSON with a code and words."""
    response = signed_in.post(
        "/fixture/", {"note": "refuse"}, headers={"X-ParishKit-Region": "saved"}
    )
    assert response.status_code == 409
    assert response.json() == {"error": "out_of_date", "message": "Someone else saved."}


@pytest.mark.django_db
def test_a_passive_read_does_not_renew_the_session(signed_in, fixture_urls):
    """UI-S-003: a passive read sends no session cookie back, and sessions
    are not saved on every request."""
    assert django_settings.SESSION_SAVE_EVERY_REQUEST is False
    response = signed_in.get(
        "/fixture/", headers={"X-ParishKit-Region": "clock", **PASSIVE}
    )
    assert response.status_code == 200
    assert django_settings.SESSION_COOKIE_NAME not in response.cookies


@pytest.mark.django_db
def test_a_signed_out_passive_read_gets_401_json(client, fixture_urls):
    """UI-S-003: never a redirect; the page stops reading and says so."""
    response = client.get(
        "/fixture/", headers={"X-ParishKit-Region": "clock", **PASSIVE}
    )
    assert response.status_code == 401
    assert response.json() == {
        "error": "signed_out",
        "message": "Your session ended. Sign in again to continue.",
    }


@pytest.mark.django_db
def test_a_signed_out_in_place_save_gets_401_json(client, fixture_urls):
    """A save after the session ended is told so, not redirected."""
    response = client.post(
        "/fixture/", {"note": "x"}, headers={"X-ParishKit-Region": "saved"}
    )
    assert response.status_code == 401
    assert response.json()["error"] == "signed_out"
    assert fixture_urls.STATE["notes"] == []


@pytest.mark.django_db
@pytest.mark.django_db
def test_a_regionless_signed_out_submission_gets_401_json(client, fixture_urls):
    """A regionless in-place action (a 204 case) is still a script request,
    so an ended session answers JSON, not a redirect."""
    response = client.post("/fixture/ping/", {}, headers={"X-ParishKit-Inplace": "1"})
    assert response.status_code == 401
    assert response.json()["error"] == "signed_out"
    assert fixture_urls.STATE["pings"] == 0


@pytest.mark.django_db
def test_a_regionless_submission_answers_204_with_a_status(signed_in, fixture_urls):
    """The regionless action itself: nothing to swap, words for the line."""
    response = signed_in.post(
        "/fixture/ping/", {}, headers={"X-ParishKit-Inplace": "1"}
    )
    assert response.status_code == 204
    assert response["X-ParishKit-Status"] == "Pinged."


@pytest.mark.django_db
def test_a_fresh_csrf_token_is_given_to_a_signed_in_page(signed_in):
    """After signing in again the helper refreshes its token here: JSON,
    never cached, no CORS, 64 characters that pass the CSRF check."""
    from django.conf import settings
    from django.middleware.csrf import CSRF_TOKEN_LENGTH

    response = signed_in.get(
        "/session/csrf-token", headers={"X-ParishKit-Inplace": "1"}
    )
    assert response.status_code == 200
    token = response.json()["token"]
    assert len(token) == CSRF_TOKEN_LENGTH
    assert "no-store" in response["Cache-Control"]
    assert "Access-Control-Allow-Origin" not in response
    assert settings.CSRF_COOKIE_NAME in response.cookies
    # The token works: a strict client with this cookie and token is admitted.
    strict = Client(enforce_csrf_checks=True)
    strict.cookies = signed_in.cookies
    strict.cookies[settings.CSRF_COOKIE_NAME] = response.cookies[
        settings.CSRF_COOKIE_NAME
    ].value
    assert strict.post("/settings/", {"csrfmiddlewaretoken": token}).status_code in (
        405,  # the placeholder page accepts no POST; the CSRF check passed
    )


@pytest.mark.django_db
def test_the_csrf_token_endpoint_needs_a_session_and_a_get(signed_in):
    """Signed out it is the 401 refusal (or the redirect for a browser); a
    POST is refused."""
    anonymous = Client()
    response = anonymous.get(
        "/session/csrf-token", headers={"X-ParishKit-Inplace": "1"}
    )
    assert response.status_code == 401
    assert response.json()["error"] == "signed_out"
    assert anonymous.get("/session/csrf-token").status_code == 302
    assert signed_in.post("/session/csrf-token").status_code == 405


@pytest.mark.django_db
def test_the_state_endpoint_reports_the_barrier(signed_in, settings, tmp_path):
    """UI-R-013 re-checks: ``maintenance`` is the refusal sentence while the
    barrier is up, else null; passive, uncached, 401 when signed out."""
    url = "/session/state"
    response = signed_in.get(url, headers=PASSIVE)
    assert response.status_code == 200
    assert response.json() == {"maintenance": None}
    assert "no-store" in response["Cache-Control"]
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    assert signed_in.get(url, headers=PASSIVE).json() == {
        "maintenance": {
            "refusal": (
                "Changes are paused while Sync is being updated or repaired "
                "(Updating to 1.4.0)."
            ),
            "message": (
                "Sync is being updated or repaired. "
                "Changes are paused until that is finished."
            ),
            "reason": "Updating to 1.4.0",
        }
    }
    assert Client().get(url, headers=PASSIVE).status_code == 401


MARK = "X-ParishKit-Account"
SCRIPT = {"X-ParishKit-Inplace": "1"}


@pytest.mark.django_db
def test_every_answer_to_a_script_carries_the_pages_mark(signed_in, fixture_urls):
    """A page and each kind of answer a script gets name their account
    alike: a region, a refusal, no content, the state, a token, and the
    Sign out that ends the session. A browser's own request gets none."""
    page = signed_in.get("/fixture/")
    mark = re.search(r'data-account="([0-9a-f]{64})"', page.content.decode())[1]
    assert MARK not in page
    region = SCRIPT | {"X-ParishKit-Region": "saved"}
    for answer in (
        signed_in.get("/fixture/", headers=region),
        signed_in.post("/fixture/", {"note": "conflict"}, headers=region),
        signed_in.post("/fixture/", {"note": "refuse"}, headers=SCRIPT),
        signed_in.post("/fixture/ping/", headers=SCRIPT),
        signed_in.get("/logs/", headers=SCRIPT | {"X-ParishKit-Region": "logs-view"}),
        signed_in.get("/session/state", headers=PASSIVE),
        signed_in.get(
            "/fixture/poll/", headers=PASSIVE | {"X-ParishKit-Region": "live"}
        ),
        signed_in.get("/session/csrf-token", headers=SCRIPT),
        signed_in.post("/sign-out/", headers=SCRIPT),
    ):
        assert answer[MARK] == mark
    signed_out = signed_in.get("/session/state", headers=PASSIVE)
    assert signed_out.status_code == 401 and MARK not in signed_out


@pytest.mark.django_db
def test_a_post_from_another_accounts_page_does_nothing(signed_in, fixture_urls):
    """A script's POST that names another account, or has an empty mark, is
    refused before the view runs, with the signed-in account's mark; one
    that names its own, or has no mark (a page from before the marks), is
    not. A GET is answered: the page doesn't draw it."""
    mark = signed_in.get("/session/state", headers=PASSIVE)[MARK]
    other = SCRIPT | {MARK: "0" * 64}
    for page in (other, SCRIPT | {MARK: ""}):
        refused = signed_in.post("/fixture/", {"note": "theirs"}, headers=page)
        assert refused.status_code == 409 and refused[MARK] == mark
        assert refused.json()["error"] == "other_account"
    assert fixture_urls.STATE["notes"] == []
    assert signed_in.get("/session/csrf-token", headers=other).status_code == 200
    for own in (SCRIPT, SCRIPT | {MARK: mark}):
        signed_in.post("/fixture/", {"note": "mine"}, headers=own)
    assert fixture_urls.STATE["notes"] == ["mine", "mine"]


@pytest.mark.django_db
def test_the_mark_is_opaque_and_keyed(signed_in, django_user_model):
    """Another account, or another site's secret, has another mark; the
    account's id can't be guessed from it."""
    other = RequestFactory().get("/")
    other.user = user = django_user_model.objects.get()
    mark = inplace.account_mark(other)
    assert mark == inplace.account_mark(other)
    assert mark != hashlib.sha256(str(user.pk).encode()).hexdigest()
    with override_settings(SECRET_KEY="another"):
        assert inplace.account_mark(other) != mark
    other.user = django_user_model(pk=user.pk + 1)
    assert inplace.account_mark(other) != mark


@pytest.mark.django_db
def test_a_signed_out_browser_is_still_redirected(client, fixture_urls):
    """A person (no helper headers) is sent to sign in as before."""
    response = client.get("/fixture/")
    assert response.status_code == 302
    assert response["Location"].startswith("/sign-in/?next=")
