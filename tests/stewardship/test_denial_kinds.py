"""Sign-in denials name a fixed category, never the reason within it."""

from types import SimpleNamespace

import pytest

from parishkit.stewardship.web.security import login_denial

TEXTS = {
    "": b"Sign-in is unavailable. Please try again.",
    "code": b"This Family code cannot be found or used.",
    "link": b"This secure Family link cannot be found or used.",
    "wrong_codes": b"Too many wrong codes were entered from this network, "
    b"perhaps by other people. We didn't check your code.",
    "unavailable": b"Sign-in is temporarily unavailable. Please try again later.",
    "unchecked": b"Sign-in is temporarily unavailable, so we couldn't check your code.",
    "unchecked_link": b"Sign-in is temporarily unavailable, so we couldn't check "
    b"your link.",
    "unfinished": b"Signing in with Google didn't complete.",
    "clock": b"The date and time on this site's server don't match Google's, so "
    b"signing in with Google didn't complete.",
    "busy": b"Sign-in is busy right now. Wait a few seconds, then try again.",
    "rate_limited": b"Too many sign-in attempts. Wait ten minutes, then try again.",
}


@pytest.mark.parametrize("kind", sorted(TEXTS))
def test_each_kind_renders_only_its_fixed_text(kind):
    """Every kind keeps no-store, a fixed retry route and exactly one message."""
    response = login_denial(status=403, kind=kind)
    assert response.stewardship_safe_error
    assert response["Cache-Control"] == "no-store"
    assert b'href="/"' in response.content
    assert [text for text in TEXTS.values() if text in response.content] == [
        TEXTS[kind]
    ]


def test_a_denial_shows_only_the_branding_its_caller_passes():
    """The header is neutral unless the caller looked up the parish (#2597)."""
    plain = login_denial(kind="code")
    branded = login_denial(
        kind="code",
        branding={
            "name": "Sample <Parish>",
            "menu": "/branding/logo",
            "menu_width": 64,
            "menu_height": 32,
            "favicon": None,
        },
    )
    assert b'<p class="brand">Parish campaign</p>' in plain.content
    assert b"Parish campaign" not in branded.content
    assert b"Sample &lt;Parish&gt;</p>" in branded.content
    assert (
        b'<img src="/branding/logo" alt="" width="64" height="32">' in branded.content
    )
    assert TEXTS["code"] in branded.content


def test_admin_default_text_and_retry_route_are_unchanged():
    """An Admin refusal that is not a rate limit or outage keeps the old text."""
    response = login_denial(admin=True, status=403)
    assert response.status_code == 403
    assert TEXTS[""] in response.content
    assert b'href="/admin/login"' in response.content


@pytest.mark.parametrize(
    "kind,level",
    [
        ("", ("danger", "alert", "error")),
        ("no_access", ("danger", "alert", "error")),
        ("unfinished", ("danger", "alert", "error")),
        ("clock", ("danger", "alert", "error")),
        ("unavailable", ("warning", "status", "warning")),
        ("busy", ("warning", "status", "warning")),
        ("rate_limited", ("warning", "status", "warning")),
    ],
)
def test_an_admin_refusal_is_one_notice_at_its_level(kind, level):
    """What happened is the page's one notice, with its icon (#3076): a
    warning when only waiting helps, otherwise an error (#3100)."""
    named = {"account": "a@example.org", "csrf_token": "x" * 64}
    extra = named if kind == "no_access" else {}
    html = login_denial(admin=True, kind=kind, **extra).content.decode()
    tone, role, icon = level
    assert html.count('class="notice ') == 1
    _, notice = html.split(f'<div class="notice notice-{tone}" role="{role}">')
    assert notice.startswith('<svg class="icon" aria-hidden="true">')
    assert notice.index(f"icons.svg#i-{icon}") < notice.index('class="notice-body"')


def test_unknown_kind_fails_closed():
    """A misspelled kind is a programming error, not a silent fallback."""
    with pytest.raises(ValueError):
        login_denial(kind="expired")


@pytest.mark.parametrize(
    "status,text",
    [
        (429, TEXTS["busy"]),
        (503, b"Sign-in is temporarily unavailable. Please try again later."),
        (403, b"Sign-in is unavailable. Please try again."),
    ],
)
def test_admin_rate_limits_and_outages_read_as_temporary(status, text):
    """An Admin rate limit says so (#2116); an outage reads as temporary."""
    from parishkit.stewardship.accounts.authentication import denial

    response = denial(status=status, retry=5 if status != 403 else None)
    assert response.status_code == status and text in response.content
    # A busy page's link is its own address (#4017).
    way = b'href=""' if status == 429 else b'href="/admin/login"'
    assert way in response.content
    # Retry-After accompanies only the retryable statuses, as before.
    assert (response.get("Retry-After") == "5") is (status != 403)


@pytest.mark.parametrize("status", [429, 503])
def test_access_gate_rate_limits_and_outages_use_the_family_route(status):
    """The /access/ middleware path renders the temporary text, retrying at /."""
    from parishkit.stewardship.accounts.authentication import denial

    response = denial(status=status, retry=5, admin=False)
    assert response.status_code == status and response["Retry-After"] == "5"
    assert TEXTS["unavailable"] in response.content
    assert b'href="/"' in response.content


BUSY_LINK = (
    b"<p>Many people are signing in at once. Wait a few seconds, then choose "
    b"Try again.</p>"
)


class _LinkBudget:
    """A limiter whose every source has ``delay`` seconds left to wait."""

    def __init__(self, delay):
        self.delay, self.failures = delay, 0

    def bucket(self, kind, source):
        """The link budget's answer, which is never given the address."""
        assert kind == "access"
        return self.delay

    def failed(self, kind, source):
        """Count the refusal, as the real detector does."""
        self.failures += 1


def _button_address(html):
    """The address of the page's one Try again button, as written."""
    import re

    (address,) = re.findall(r'<a href="([^"]*)"[^>]*>Try again</a>', html)
    return address


def _open_link(rf, monkeypatch, delay, path):
    """The real middleware's refusal of ``path``, and its limiter."""
    from parishkit.stewardship.accounts import authentication

    limiter = _LinkBudget(delay)
    monkeypatch.setattr(
        authentication, "runtime", lambda: SimpleNamespace(limiter=limiter)
    )
    request = rf.get(path)
    request.client_address = "192.0.2.1"

    def view(request):
        """A refused link never gets as far as the page that reads its token."""
        raise AssertionError("the link's view ran")

    return authentication.AuthLimitMiddleware(view)(request), limiter


@pytest.mark.parametrize("delay", [1, 5])
def test_a_link_refused_for_seconds_says_so_and_opens_itself_again(
    rf, monkeypatch, delay
):
    """#3802: the wait is seconds, so the button is the same link, once, and
    neither the Family code page nor anything automatic."""
    path = "/access/Abc_def-123?from=mail&x=1"
    response, limiter = _open_link(rf, monkeypatch, delay, path)
    html = response.content.decode()
    assert response.status_code == 429 and response["Retry-After"] == str(delay)
    assert response["Cache-Control"] == "no-store" and limiter.failures == 1
    assert BUSY_LINK in response.content
    assert not any(text in response.content for text in TEXTS.values())
    assert html.count("<h1>") == 1 and "<h1>Sign-in is busy right now</h1>" in html
    assert html.count("Abc_def-123") == 1
    assert _button_address(html) == "/access/Abc_def-123?from=mail&amp;x=1"
    assert 'href="/"' not in html
    assert "<script" not in html and "http-equiv" not in html
    # Never in a header, which a proxy may log.
    assert "Abc_def-123" not in str(dict(response.items()))


def test_a_busy_links_page_is_the_same_for_every_link(rf, monkeypatch):
    """The page differs only by the address asked for, valid link or not."""
    pages = set()
    for token in ("Abc_def-123", "never-issued", "x"):
        response, _ = _open_link(rf, monkeypatch, 1, f"/access/{token}")
        address = f'href="/access/{token}"'.encode()
        assert response.content.count(address) == 1
        pages.add(response.content.replace(address, b""))
    assert len(pages) == 1


@pytest.mark.parametrize("delay", [6, 30, 60])
def test_a_link_refused_for_longer_keeps_the_general_words(rf, monkeypatch, delay):
    """ "A few seconds" is never said of a longer wait (a lowered budget, or
    the in-memory fallback with no room for a new address)."""
    response, _ = _open_link(rf, monkeypatch, delay, "/access/Abc_def-123")
    assert response.status_code == 429 and response["Retry-After"] == str(delay)
    assert TEXTS["unavailable"] in response.content
    assert BUSY_LINK not in response.content
    assert b'href="/"' in response.content and b"Abc_def" not in response.content


def test_the_default_link_budget_is_a_wait_of_seconds():
    """The words are true of the shipped limits: the 31st link of one moment
    waits 1 second, and works after it."""
    from parishkit.stewardship.accounts.authentication import BUSY_LINK_SECONDS
    from parishkit.stewardship.accounts.limiting import LocalBuckets
    from parishkit.stewardship.authentication_policy import AuthenticationLimits

    limits, now = AuthenticationLimits(), [0]
    budget = {"rate": limits.access_per_minute / 60, "burst": limits.access_burst}
    buckets = LocalBuckets(clock=lambda: now[0])
    opened = [buckets.consume("a", **budget) for _ in range(limits.access_burst + 1)]
    assert opened == [0] * limits.access_burst + [1]
    assert opened[-1] <= BUSY_LINK_SECONDS
    now[0] += 1
    assert buckets.consume("a", **budget) == 0


@pytest.mark.parametrize(
    "path",
    [
        "/access/",
        "/access/.",
        "/access/..",
        "/access/%2E%2E",
        "/access/.%2e",
        "/access/%252E%252E",
        "/access/Abc.def",
        "/access/Abc/",
        "/access/Abc/../../admin/logout",
        "/access/x%2F..%2F..%2Fadmin%2Flogout",
        "/access/x%2F%2E%2E%2F%2E%2E%2Fabout%2F",
        "/access/x%2F..%2F..%2F%2Fevil.test",
        "/access//evil.test/x",
        "/access/%2F%2Fevil.test",
        "/access/..%5C..%5Cadmin",
        "/access/%5C%5Cevil.test",
        "/access/Abc%0A",
        "/access/%09..",
        "/access/Abc%00",
        "/access/%20Abc",
        "/access/Abc%3Fx",
        "/access/Abc%23x",
        "/access/Abc%3Bx",
        "/access/%22%3E%3Cb%3E",
        "/access/javascript%3Aalert(1)",
        "/access/%C3%A9",
        "/access/%EF%BC%8E%EF%BC%8E",
        "/access/%FF",
    ],
)
def test_an_address_that_is_not_one_link_is_never_offered_again(rf, monkeypatch, path):
    """SEC-R-002: a browser may resolve such an address to another page, and
    it can't be a link, so the general page, the same for all, answers it."""
    response, limiter = _open_link(rf, monkeypatch, 1, path)
    general = _open_link(rf, monkeypatch, 60, "/access/Abc")[0]
    assert response.status_code == 429 and response["Retry-After"] == "1"
    assert limiter.failures == 1
    assert TEXTS["unavailable"] in response.content
    assert response.content == general.content
    assert b'href="/"' in response.content and b"/access/" not in response.content


@pytest.mark.parametrize(
    "query",
    ["next=//evil.test", "a=/../../admin/", "a=%22%3E%3Cb%3E", 'a="><b>', "a=\\\\x"],
)
def test_a_busy_links_query_cannot_change_where_its_button_leads(
    rf, monkeypatch, query
):
    """SEC-R-002: the query stays a query, escaped, on the link's own path."""
    from urllib.parse import urljoin, urlsplit

    response, _ = _open_link(rf, monkeypatch, 1, "/access/Abc_def-123?" + query)
    html = response.content.decode()
    address = _button_address(html)
    assert address.startswith("/access/Abc_def-123?") and "\\" not in address
    target = urlsplit(urljoin("https://parish.test/access/x", address))
    assert (target.netloc, target.path) == ("parish.test", "/access/Abc_def-123")
    assert "<b>" not in html


def test_every_emailed_link_has_the_shape_that_is_offered_again():
    """No real token falls outside the check, whatever its 32 bytes are."""
    from parishkit.stewardship.accounts.authentication import LINK_PATH
    from parishkit.stewardship.accounts.cryptography import encode

    for byte in range(256):
        assert LINK_PATH.fullmatch("/access/" + encode(bytes([byte]) * 32))


def test_only_a_busy_link_denial_takes_an_address():
    """No other refusal, and no Admin page, can be given a way back."""
    with pytest.raises(ValueError):
        login_denial(kind="busy_link")
    with pytest.raises(ValueError):
        login_denial(kind="link", link_address="/access/x")
    with pytest.raises(ValueError):
        login_denial(admin=True, kind="busy_link", link_address="/access/x")


# A current Admin session whose role lacks the page (#1924): one wording per
# role level, never the sign-in prompt.
ROLE_TEXTS = {
    "administrator": "This page is for Administrators. Your access doesn't include it.",
    "staff": (
        "This page is for Administrators and Staff. Your access doesn't include it."
    ),
    # The Family pledges designation's capabilities name it (#3018).
    "pledges": (
        "This page is for people designated to see individual Family pledges. "
        "Your access doesn't include it."
    ),
}


@pytest.mark.parametrize(
    "capability,level",
    [
        ("configure", "administrator"),
        ("manage_users", "administrator"),
        ("system_logs", "administrator"),
        ("background_work", "administrator"),
        ("publish_census", "administrator"),
        ("campaign_report", "staff"),
        ("family_directory", "staff"),
        ("financial_detail", "pledges"),
        ("family_codes", "pledges"),
    ],
)
def test_a_role_refusal_names_the_roles_that_hold_the_page(capability, level):
    """The refusal names the page's roles and links home, as a closed 403."""
    from parishkit.stewardship.accounts.policy import Capability
    from parishkit.stewardship.accounts.role_refusal import RoleDenied, role_denied

    error = role_denied(Capability(capability))
    assert isinstance(error, RoleDenied) and isinstance(error, PermissionError)
    assert str(error.refusal.message) == ROLE_TEXTS[level]
    assert error.refusal.link == "/admin/" and error.reason == "denied"


@pytest.mark.parametrize(
    "capability", ["ministry_report", "ministry_followup", "report_export"]
)
def test_a_leader_capability_keeps_the_generic_denial(capability):
    """A Ministry leader's refusals are about scope, so no role wording."""
    from parishkit.stewardship.accounts.policy import Capability
    from parishkit.stewardship.accounts.role_refusal import role_denied
    from parishkit.stewardship.web.refusals import AccessDenied

    error = role_denied(Capability(capability))
    assert type(error) is AccessDenied and getattr(error, "refusal", None) is None


def test_require_tells_an_ended_session_apart_from_a_role():
    """No current session gets the signed-out refusal (#2058); a role its own."""
    from uuid import uuid4

    from parishkit.stewardship.accounts.policy import Capability, Principal
    from parishkit.stewardship.accounts.role_refusal import RoleDenied, require
    from parishkit.stewardship.web.refusals import UserFacingSignedOut

    with pytest.raises(UserFacingSignedOut) as ended:
        require(None, Capability.SYSTEM_LOGS)
    assert ended.value.refusal.signed_out is True
    staff = Principal(uuid4(), frozenset({"staff"}))
    with pytest.raises(RoleDenied):
        require(staff, Capability.SYSTEM_LOGS)
    assert require(staff, Capability.CAMPAIGN_REPORT) is staff


@pytest.mark.parametrize("level", ["administrator", "staff"])
def test_a_role_level_refusal_names_that_level(level):
    """``role_denied_for`` serves pages gated by role, not one capability."""
    from parishkit.stewardship.accounts.role_refusal import RoleDenied, role_denied_for

    error = role_denied_for(level)
    assert type(error) is RoleDenied and str(error.refusal.message) == ROLE_TEXTS[level]
    assert error.refusal.sign_in is False
    with pytest.raises(ValueError):
        role_denied_for("ministry_leader")


def test_require_role_admits_the_level_and_those_above_it():
    """Administrators pass both levels; Staff only ``staff``; ``None`` is signed out."""
    from uuid import uuid4

    from parishkit.stewardship.accounts.policy import Principal
    from parishkit.stewardship.accounts.role_refusal import RoleDenied, require_role
    from parishkit.stewardship.web.refusals import UserFacingSignedOut

    admin = Principal(uuid4(), frozenset({"administrator"}))
    staff = Principal(uuid4(), frozenset({"staff"}))
    leader = Principal(uuid4(), frozenset({"ministry_leader"}))
    assert require_role(admin, "administrator") is admin
    assert require_role(admin, "staff") is admin
    assert require_role(staff, "staff") is staff
    with pytest.raises(RoleDenied):
        require_role(staff, "administrator")
    with pytest.raises(RoleDenied):
        require_role(leader, "staff")
    with pytest.raises(UserFacingSignedOut):
        require_role(None, "staff")


def test_no_denial_page_carries_the_google_account_guidance():
    """The shared guidance is for the leader email and the Users help topic
    only (#2116, #3196).

    The no-access page has its own wording with the verified address.
    """
    marker = b"Sign in with the email address the parish gave access to"
    for kind in set(TEXTS) - {"busy", "rate_limited", "unfinished", "clock"}:
        assert marker not in login_denial(status=403, kind=kind).content
    for kind in ("unfinished", "clock", "busy", "rate_limited", "unavailable", ""):
        assert marker not in login_denial(admin=True, kind=kind).content


def test_each_sign_in_refusal_says_which_kind_it_is():
    """Sign-in refusals say why; a signed-in refusal keeps the generic text.

    A report view's ``denial()`` reaches a person who is already signed in;
    every unfinished sign-in renders byte-identical content (#2116).
    """
    from parishkit.stewardship.accounts.authentication import denial

    try:
        raise PermissionError
    except PermissionError:
        report_refusal = denial()
        unfinished = [
            denial(sign_in=True),
            denial(status=403, retry=0, sign_in=True),
            login_denial(admin=True, status=403, kind="unfinished"),
        ]
    assert TEXTS[""] in report_refusal.content
    assert len({r.content for r in unfinished}) == 1
    assert b"<h1>Sign-in didn't finish</h1>" in unfinished[0].content
    assert b'<a href="/admin/login">Try signing in again</a>' in unfinished[0].content


# The refusals that a reload can't help, or would count again (#4017).
SPENT = ("no_access", "unfinished", "clock", "rate_limited")
FIFTEEN = b"Too many sign-in attempts. Wait fifteen minutes, then try again."


@pytest.mark.parametrize(
    "retry,limit,text",
    [
        (1, False, TEXTS["busy"]),
        (5, False, TEXTS["busy"]),
        (6, False, TEXTS["rate_limited"]),
        (3600, False, TEXTS["rate_limited"]),
        (30, True, FIFTEEN),
    ],
)
def test_an_admin_rate_limit_says_how_long_to_wait(retry, limit, text):
    """#4011: seconds for the bucket, else the whole window of the limit in
    force, a network's or a verified account's, not what is left of it."""
    from parishkit.stewardship.accounts.authentication import denial

    limited = denial(status=429, retry=retry, sign_in=True, account_limit=limit)
    assert limited.status_code == 429 and limited["Retry-After"] == str(retry)
    said = [t for t in (*TEXTS.values(), FIFTEEN) if t in limited.content]
    assert said == [text]


class _SignInLimits:
    """A limiter whose bucket and failure window answer as told."""

    def __init__(self, busy, blocked):
        self.busy, self.blocked = busy, blocked
        self.counted, self.detected = 0, []
        self.limits = SimpleNamespace(admin_callbacks=10)

    def fingerprint(self, kind, value):
        """Any key of the right shape."""
        return "0" * 64

    def bucket(self, kind, source):
        """The per-minute limit's wait."""
        assert kind == "admin"
        return self.busy

    def counters(self, counters, *, failure=False):
        """The address's failures: asked for, or one more."""
        self.counted += failure
        return self.blocked

    def failed(self, kind, source, *, identity=""):
        """The deployment-wide detector."""
        self.detected.append(kind)

    def elevated(self, kind):
        """No burst elsewhere."""
        return False


@pytest.mark.parametrize(
    "path,busy,blocked,counted,detected,text",
    [
        ("/admin/oauth/callback", 1, 0, 0, ["admin"], TEXTS["busy"]),
        ("/admin/oauth/callback", 60, 0, 0, ["admin"], TEXTS["rate_limited"]),
        ("/admin/oauth/callback", 0, 30, 1, ["admin"], TEXTS["rate_limited"]),
        ("/admin/login", 1, 0, 0, [], TEXTS["busy"]),
    ],
)
def test_only_a_failure_counts_against_its_address(
    rf, monkeypatch, path, busy, blocked, counted, detected, text
):
    """#4011: what the per-minute limit alone refuses is no failed sign-in."""
    from parishkit.stewardship.accounts import authentication

    limiter = _SignInLimits(busy, blocked)
    monkeypatch.setattr(
        authentication, "runtime", lambda: SimpleNamespace(limiter=limiter)
    )
    monkeypatch.setattr(authentication, "record_login_rejection", lambda kind: None)
    request = rf.get(path)
    request.client_address = "192.0.2.1"
    response = authentication.AuthLimitMiddleware(None)(request)
    assert response.status_code == 429 and text in response.content
    assert (limiter.counted, limiter.detected) == (counted, detected)


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("path", ["/admin/login", "/admin/oauth/callback"])
def test_a_busy_page_offers_its_own_address_and_repeats_none_of_it(
    rf, monkeypatch, path, method
):
    """#4017, SEC-R-002: an empty link, so no input reaches the page, and the
    address stays what it was."""
    from parishkit.stewardship.accounts import authentication

    monkeypatch.setattr(
        authentication, "runtime", lambda: SimpleNamespace(limiter=_SignInLimits(1, 0))
    )
    request = getattr(rf, method)(path + "?next=/admin/users&state=synthetic-state")
    request.client_address = "192.0.2.1"
    html = authentication.AuthLimitMiddleware(None)(request).content.decode()
    assert '<a href="">Try signing in again</a>' in html
    assert "synthetic-state" not in html and "/admin/users" not in html
    assert "sign-in-refused-v1.js" not in html


@pytest.mark.parametrize("kind", ["", "unavailable", "busy", *SPENT])
def test_only_a_page_whose_address_is_spent_leaves_it(kind):
    """#4017: a reload of these would send Google's callback again."""
    extra = {"account": "a@example.org", "csrf_token": "x"}
    page = login_denial(admin=True, kind=kind, **(extra if kind == "no_access" else {}))
    assert (b"sign-in-refused-v1.js" in page.content) == (kind in SPENT)


@pytest.mark.parametrize("verified", [False, True])
def test_a_verified_account_counts_only_against_itself(rf, monkeypatch, verified):
    """#4017: a network counts what proves nothing; the detector counts both."""
    from parishkit.stewardship.accounts import authentication
    from parishkit.stewardship.accounts.limiting import Counter

    limiter, counted = _SignInLimits(0, 0), []
    monkeypatch.setattr(
        limiter, "counters", lambda batch, *, failure: counted.extend(batch) or 0
    )
    monkeypatch.setattr(
        authentication, "runtime", lambda: SimpleNamespace(limiter=limiter)
    )
    monkeypatch.setattr(authentication, "record_login_rejection", lambda kind: None)
    request = rf.get("/admin/oauth/callback")
    request.client_address = "192.0.2.1"
    own = Counter("admin_identity_1", "1" * 64, 5, 900) if verified else None
    authentication.record_failure(request, counter=own)
    assert [c.name for c in counted] == [
        "admin_identity_1" if verified else "admin_callback"
    ]
    assert limiter.detected == ["admin"]


def test_no_access_names_only_the_verified_address(rf):
    """The address is escaped into the body; the form carries a CSRF token."""
    from parishkit.stewardship.accounts.authentication import denial

    request = rf.post("/admin/oauth/callback")
    response = denial(sign_in=True, account=(request, "a<b>@example.org"))
    body = response.content.decode()
    assert response.status_code == 403
    assert "<h1>No access with this account</h1>" in body
    assert "<strong>a&lt;b&gt;@example.org</strong>" in body
    assert 'name="csrfmiddlewaretoken"' in body
    assert '<form method="post" action="/admin/login" autocomplete="off">' in body
    assert "Sign in with a different account" in body
    # What to pass on, after whom to ask (#4330).
    assert "access to this portal. Tell them the address above.</p>" in body
    assert '<a href="/">Family campaign portal</a>' in body
    assert "Try signing in again" not in body
    assert "a<b>" not in str(dict(response.items()))
    # A rate limit wins over the address: the 429 page names no one.
    limited = denial(
        status=429, retry=5, sign_in=True, account=(request, "a@example.org")
    )
    assert b"a@example.org" not in limited.content


def test_only_a_sign_in_refusal_may_name_an_address(rf):
    """A signed-in refusal passing ``account`` is refused, not rendered."""
    from parishkit.stewardship.accounts.authentication import denial

    request = rf.post("/admin/reports/weekly")
    for status in (403, 429, 503):
        with pytest.raises(ValueError):
            denial(status=status, account=(request, "a@example.org"))


def test_no_access_without_its_account_fails_closed():
    """No caller can render the no-access page without a verified address."""
    with pytest.raises(ValueError):
        login_denial(admin=True, kind="no_access")
    with pytest.raises(ValueError):
        login_denial(kind="no_access", account="a@example.org", csrf_token="x")
