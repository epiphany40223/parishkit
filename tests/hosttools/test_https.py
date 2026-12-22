"""The site's check through HTTPS, against the fake curl (tier L).

HT-R-027, #3661: the call's argument list, what counts as an answer, each
failure in its own words, and the tries, the waits between them and their
limit. A signal in a wait is ``test_engine``'s; that the real curl reaches
a real proxy by this call is a server's to show.
"""

import pytest

from parishkit.hosttools import download, https
from parishkit.hosttools.supervise import Supervisor

from .fakecurl import scripted
from .fakehost import FakeHost
from .test_supervise import START, Fake

URL = "https://www.example.org/sign-in"
OK, DOWN = scripted(), scripted(code=b"503")


class Site:
    """A site that answers ``answers`` in turn, then ``last``; ``check``
    asks it on a fake clock, on which each try takes ``takes`` seconds, and
    keeps when each try started (``tries``) and what was said while
    waiting (``said``)."""

    def __init__(self, *answers, last=OK, takes=0):
        self.host, self.fake, self.takes = FakeHost(), Fake(), takes
        self.host.curl.scripted.extend(answers)
        self.host.curl.defaults[URL] = last
        self.tries, self.said = [], []

    def run(self, call):
        """One try, noted."""
        self.tries.append(self.fake.clock - START)
        self.fake.clock += self.takes
        return self.host.run(call)

    def check(self, wait=60, gap=5):
        """What the check says."""
        supervisor = Supervisor(self.fake, None, held=())
        supervisor.prepare()
        return https.check(self.run, supervisor, URL, wait, gap, self.said.append)


@pytest.mark.parametrize(
    ("url", "resolved"),
    [
        ("https://give.example.org/admin/login", "give.example.org:443:127.0.0.1"),
        ("https://give.example.org:443/", "give.example.org:443:127.0.0.1"),
        ("https://xn--a.example.org:8443/x", "xn--a.example.org:8443:127.0.0.1"),
    ],
)
def test_the_call_asks_this_host_by_the_sites_public_name(url, resolved):
    # The certificate checked, no redirect followed, and no --fail, so the
    # code can be said; never -k, and no --retry, which would obey a
    # maintenance page's Retry-After.
    call = https.page_call("asking", url)
    assert call.argv == (
        *("/usr/bin/curl", "-q", "--noproxy", "*", "--proto", "=https"),
        *("--globoff", "--disallow-username-in-url", "--resolve", resolved),
        *("--max-time", "20", "--connect-timeout", "10"),
        *("--cacert", "/etc/ssl/certs/ca-certificates.crt"),
        *("--capath", "/dev/null/nonexistent"),
        *("--silent", "--show-error", "-o", "/dev/null", "-w", "%{http_code}", url),
    )
    assert (call.limit, call.grace, call.env) == (30, 10.0, ())


def test_only_the_whole_call_is_told_as_the_one_that_asks_a_page():
    call = https.page_call("asking", URL).argv
    assert https.asks_page(call) and https.asks_page(list(call))
    at = call.index("--resolve") + 1
    other = "www.example.org:443:192.0.2.1"
    for argv in (
        *((), call[:-1], (*call, URL), ("/usr/bin/wget", *call[1:])),
        (*call[:at], other, *call[at + 1 :]),
        (*call[:-1], "https://other.example.org/sign-in"),
        (*call[:-1], "http://www.example.org/sign-in"),
        (call[0], "--insecure", *call[1:]),
        download.reach_call("reaching", URL).argv,
    ):
        assert not https.asks_page(argv), argv


@pytest.mark.parametrize(
    "url",
    [
        *(None, "http://give.example.org/", "https://give.example.org"),
        # A name is ``names.public``'s to judge, by its own tests.
        *("https://site.internal/", "https://me@give.example.org/"),
        *("https://give.example.org:0/", "https://give.example.org:65536/"),
    ],
)
def test_nothing_but_a_page_by_a_public_name_is_ever_asked(url):
    site = Site()
    with pytest.raises(ValueError, match="not a page of a site by its public name"):
        https.check(site.run, None, url, 60, 5, site.said.append)
    assert site.tries == []


@pytest.mark.parametrize(
    ("answers", "tries"),
    [
        ((), [0]),
        ((DOWN, scripted(7, said=b"curl: (7) refused\n", code=b"000")), [0, 5, 10]),
    ],
    ids=["at once", "after a moment"],
)
def test_a_site_that_answers_200_passes(answers, tries):
    site = Site(*answers)
    assert site.check() is None and site.tries == tries
    # What it waited for is said before each wait.
    assert len(site.said) == len(answers)
    for text in site.said:
        assert text.startswith(f"{URL} is not ready yet: ")
        assert text.endswith("Trying again in 5 s.")


@pytest.mark.parametrize(
    ("wait", "takes", "tries"),
    [
        (60, 0, [5.0 * n for n in range(13)]),
        # A slow try counts: none starts once the wait is over.
        (60, 20, [0, 25, 50]),
        (0, 0, [0]),
    ],
)
def test_no_try_starts_after_the_wait(wait, takes, tries):
    site = Site(last=DOWN, takes=takes)
    said = site.check(wait)
    assert site.tries == tries and len(site.said) == len(tries) - 1
    assert said.endswith(f". Tries: {len(tries)}, in {tries[-1] + takes:.0f} s.")


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (DOWN, "it answered HTTP 503, not 200 (a maintenance page, or an"),
        (scripted(code=b"302"), "it answered HTTP 302, not 200."),
        (scripted(7), "nothing on this server accepts HTTPS connections; its web"),
        (scripted(28), "it did not answer within 20 s"),
        (
            scripted(60, said=b"curl: (60) certificate has expired\n", code=b"000"),
            "or not one this server trusts (curl exited with status 60: curl: (60) "
            "certificate has expired",
        ),
        # A 200 that curl then failed on, or in any other form, is none.
        (scripted(56), "it gave no answer (curl exited with status 56: 200)"),
        (scripted(said=b"warning\n"), "it gave no answer (curl exited with status 0"),
        (scripted(code=b""), "it gave no answer (curl exited with status 0)"),
        (scripted(timed_out=True), "it did not finish within its limit"),
        (scripted(raises=FileNotFoundError(2, "No such file")), "curl could not be"),
    ],
)
def test_each_failure_is_said_in_its_own_words(answer, why):
    said = Site(last=answer).check(wait=0)
    assert said.startswith(f"{URL} failed the check: ") and why in said
